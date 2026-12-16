"""Per-user Windows mount and recovery monitor for DriveDrop."""

import ctypes as ct
from pathlib import Path
import os, subprocess as sp, sys, time

BASE = Path(__file__).resolve().parent
PRIV = BASE / "private"
CONF = PRIV / "google.conf"
LETTER = "H:"
SHARE = r"\\DriveDrop\DriveDrop"
VIEW = PRIV / "DriveDrop - read only"
SETTING = PRIV / "cache-path.txt"
CACHE = (
    Path(SETTING.read_text(encoding="utf-8-sig").strip()) if SETTING.exists() else PRIV / "cache"
)
LOG = PRIV / "mount.log"
K = ct.WinDLL("kernel32", use_last_error=True)
K.CreateMutexW.restype = ct.c_void_p
K.GetLogicalDrives.restype = ct.c_ulong


def present():
    return bool(K.GetLogicalDrives() & (1 << (ord(LETTER[0]) - 65)))


def own_volume():
    label = ct.create_unicode_buffer(512)
    if K.GetDriveTypeW(LETTER + chr(92)) == 4:
        size = ct.c_ulong(len(label))
        return (
            ct.windll.mpr.WNetGetConnectionW(LETTER, label, ct.byref(size)) == 0
            and label.value.casefold() == SHARE.casefold()
        )
    # Also recognize the fixed volume during an upgrade.
    return bool(
        present()
        and K.GetVolumeInformationW(LETTER + chr(92), label, 256, None, None, None, None, 0)
        and label.value == "DriveDrop"
    )


def lock(name):
    ct.set_last_error(0)
    handle = K.CreateMutexW(None, False, "Local\\DriveDrop_" + name)
    if handle and ct.get_last_error() == 183:
        K.CloseHandle(ct.c_void_p(handle))
        return None
    return handle


def writer_running():
    # Keep one writer for this cache even during a transient drive-letter loss.
    try:
        pid = int((PRIV / "mount.pid").read_text(encoding="ascii"))
    except (OSError, ValueError):
        return False
    if not 0 < pid < 2**32:
        return False
    K.OpenProcess.restype = ct.c_void_p
    h = K.OpenProcess(0x1000, False, pid)
    if not h:
        return False
    try:
        size = ct.c_uint32(32768)
        path = ct.create_unicode_buffer(size.value)
        return bool(
            K.QueryFullProcessImageNameW(ct.c_void_p(h), 0, path, ct.byref(size))
            and Path(path.value) == BASE / "rclone.exe"
        )
    finally:
        K.CloseHandle(ct.c_void_p(h))


def mount(startup=False):
    handle = lock("mount_H_v1")
    if not handle:
        return
    try:
        if present() or writer_running() or not CONF.is_file() or not CACHE.parent.is_dir():
            return
        if LOG.exists() and LOG.stat().st_size > 2097152:
            LOG.replace(PRIV / "mount.previous.log")
        args = [
            BASE / "rclone.exe",
            "mount",
            "drop:DriveDrop",
            LETTER,
            "--config",
            CONF,
            "--network-mode",
            "--volname",
            SHARE,
            "--vfs-cache-mode",
            "full",
            "--cache-dir",
            CACHE,
            "--vfs-cache-max-size",
            "4G",
            "--vfs-cache-max-age",
            "10m",
            "--vfs-cache-poll-interval",
            "30s",
            "--vfs-cache-min-free-space",
            "5G",
            "--vfs-read-ahead",
            "8M",
            "--vfs-read-chunk-size",
            "8M",
            "--vfs-read-chunk-size-limit",
            "64M",
            "--vfs-write-back",
            "2s",
            "--dir-cache-time",
            "10m",
            "--poll-interval",
            "1m",
            "--transfers",
            "128",
            "--checkers",
            "64",
            "--buffer-size",
            "2M",
            "--drive-chunk-size",
            "8M",
            "--drive-pacer-min-sleep",
            "20ms",
            "--bwlimit",
            "off",
            "--file-perms",
            "0600",
            "--dir-perms",
            "0700",
            "--log-file",
            LOG,
            "--log-level",
            "ERROR",
        ]
        with LOG.open("ab") as out:
            proc = sp.Popen(
                args,
                cwd=BASE,
                stdin=sp.DEVNULL,
                stdout=out,
                stderr=out,
                creationflags=sp.CREATE_NO_WINDOW,
            )
        (PRIV / "mount.pid").write_text(str(proc.pid), encoding="ascii")
        # A momentary loss of the drive letter must not start another writer.
        if startup:
            proc.wait()
            return
        while proc.poll() is None and not present():
            time.sleep(0.5)
    finally:
        K.CloseHandle(ct.c_void_p(handle))


def supervise():
    handle = lock("supervisor_H_v2")
    if not handle:
        return
    try:
        delay = 3
        while True:
            try:
                if not present() and CONF.is_file():
                    mount(startup=True)
                if present():
                    delay = 3
                    time.sleep(10)
                else:
                    time.sleep(delay)
                    delay = min(60, delay * 2)
            except OSError:
                time.sleep(30)
    finally:
        K.CloseHandle(ct.c_void_p(handle))


def ensure_monitor():
    sp.Popen(
        [sys.executable, BASE / "mount_drive.py", "startup"],
        cwd=BASE,
        stdin=sp.DEVNULL,
        stdout=sp.DEVNULL,
        stderr=sp.DEVNULL,
        creationflags=sp.CREATE_NO_WINDOW,
    )


def view_folder():
    """Separate, on-demand read-only stream. Never share the writable VFS cache."""
    handle = lock("preview_v1")
    if not handle:
        return None
    try:
        if not CONF.is_file():
            return None
        if not os.path.lexists(VIEW):
            log = PRIV / "preview.log"
            with log.open("ab") as out:
                proc = sp.Popen(
                    [
                        BASE / "rclone.exe",
                        "mount",
                        "drop:DriveDrop",
                        VIEW,
                        "--config",
                        CONF,
                        "--read-only",
                        "--vfs-cache-mode",
                        "off",
                        "--cache-dir",
                        PRIV / "view-cache",
                        "--dir-cache-time",
                        "5m",
                        "--poll-interval",
                        "30s",
                        "--buffer-size",
                        "4M",
                        "--file-perms",
                        "0400",
                        "--dir-perms",
                        "0500",
                        "--log-file",
                        log,
                        "--log-level",
                        "ERROR",
                    ],
                    cwd=BASE,
                    stdin=sp.DEVNULL,
                    stdout=out,
                    stderr=out,
                    creationflags=sp.CREATE_NO_WINDOW,
                )
            for _ in range(120):
                if proc.poll() is not None:
                    return None
                if VIEW.is_dir():
                    break
                time.sleep(0.25)
        if VIEW.is_dir() and VIEW.lstat().st_file_attributes & 1024:
            return VIEW
        return None
    finally:
        K.CloseHandle(ct.c_void_p(handle))


def open_view():
    view = view_folder()
    if view:
        os.startfile(view)
    else:
        ct.windll.user32.MessageBoxW(
            None, "Не удалось открыть просмотр. Проверьте вход в DriveDrop.", "DriveDrop", 48
        )


def open_drive():
    ensure_monitor()
    for _ in range(60):
        if present():
            if own_volume():
                os.startfile(LETTER + chr(92))
                return
            break
        time.sleep(0.5)
    ct.windll.user32.MessageBoxW(
        None, "Проверьте интернет, авторизацию Google и доступность буквы H.", "DriveDrop", 48
    )


if __name__ == "__main__":
    if "startup" in sys.argv:
        supervise()
    elif "view" in sys.argv:
        open_view()
    elif "open" in sys.argv:
        open_drive()
    else:
        mount()
