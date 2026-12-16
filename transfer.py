from collections import deque
from pathlib import Path
from mount_drive import CACHE
import os, sys, subprocess as sp, threading as th, hashlib, json, sqlite3, time, ctypes as ct, re, tempfile

BASE = Path(__file__).resolve().parent
RC = BASE / "rclone.exe"
PRIV = BASE / "private"
CONF = PRIV / "google.conf"
DEST = "drop:DriveDrop"
sys.path.insert(0, str(BASE / "packages"))


class Paused(Exception):
    pass


def auth(client=None):
    text = "[drop]\ntype = drive\nscope = drive.file\n"
    if client:
        j = json.loads(Path(client).read_text(encoding="utf-8-sig"))["installed"]
        for k in ("client_id", "client_secret"):
            v = j[k]
            if not re.fullmatch(r"[\w.\-]+", v) or (
                k == "client_id" and not v.endswith(".apps.googleusercontent.com")
            ):
                raise ValueError("Нужен JSON клиента Google Desktop app")
            text += f"{k} = {v}\n"
    with tempfile.TemporaryDirectory(dir=PRIV) as t:
        cfg = Path(t) / "oauth.conf"
        cfg.write_text(text, encoding="utf8")
        try:
            p = sp.run(
                [
                    RC,
                    "config",
                    "update",
                    "drop",
                    "scope",
                    "drive.file",
                    "--no-output",
                    "--config",
                    cfg,
                ],
                stdin=sp.DEVNULL,
                stdout=sp.DEVNULL,
                stderr=sp.DEVNULL,
                creationflags=sp.CREATE_NO_WINDOW,
                timeout=240,
            )
        except sp.TimeoutExpired:
            raise RuntimeError("Время входа истекло. Повторите вход.")
        if p.returncode or "access_token" not in cfg.read_text():
            raise RuntimeError(
                "Вход не выполнен. Проверьте согласие Google, Drive API и список тестовых пользователей."
            )

        # Bind the mount and any cached writes to the original cloud folder.
        def folders(config):
            raw = sp.check_output(
                [RC, "lsjson", "drop:", "--dirs-only", "--config", config],
                stderr=sp.DEVNULL,
                creationflags=sp.CREATE_NO_WINDOW,
                timeout=60,
            )
            return [x["ID"] for x in json.loads(raw) if x["Name"] == "DriveDrop"]

        ids = folders(cfg)
        marker = PRIV / "folder-id.txt"
        if marker.exists() and ids != [marker.read_text().strip()]:
            raise RuntimeError("Выберите исходный аккаунт и исходный OAuth-клиент DriveDrop.")
        if not ids:
            sp.run(
                [RC, "mkdir", DEST, "--config", cfg],
                check=True,
                stderr=sp.DEVNULL,
                creationflags=sp.CREATE_NO_WINDOW,
                timeout=60,
            )
            ids = folders(cfg)
        if len(ids) != 1:
            raise RuntimeError("Не найдена единственная папка DriveDrop.")
        marker.write_text(ids[0])
        if client and Path(client).resolve() != (PRIV / "client.json").resolve():
            (PRIV / "client.json").write_text(json.dumps({"installed": j}), encoding="utf8")
        os.replace(cfg, CONF)


def stamp(p):
    s = p.lstat()
    if s.st_file_attributes & 1024:
        raise ValueError("Ссылка или облачный файл: " + str(p))
    return (s.st_size, s.st_mtime_ns, s.st_ino, s.st_ctime_ns)


def validate(p):
    if (
        not p.is_absolute()
        or p == Path(p.anchor)
        or p.drive.upper() in ("G:", "H:")
        or ct.windll.kernel32.GetDriveTypeW(p.anchor) != 3
    ):
        raise ValueError("Выберите локальный файл или папку на фиксированном диске.")
    if (
        CACHE.is_relative_to(p)
        or p.is_relative_to(CACHE)
        or BASE.is_relative_to(p)
        or p.is_relative_to(BASE)
        or p.resolve() != p
    ):
        raise ValueError("Нельзя отправить каталог программы или ссылку.")
    stamp(p)


def files(p):
    if p.is_file():
        yield p
        return

    def fail(e):
        raise e

    for root, dirs, names in os.walk(p, onerror=fail):
        for d in dirs:
            stamp(Path(root) / d)
        for f in names:
            yield Path(root) / f


def snapshot(p, stop):
    out = {}
    for f in files(p):
        if stop.is_set():
            raise Paused
        if f.match("client_secret*.json"):
            raise ValueError("В выборе есть OAuth JSON. Уберите его из отправляемой папки.")
        out[f] = stamp(f)
    return out


TRANSFER_COUNTS = (4, 8, 16, 32, 48, 64, 96, 128, 192, 256, 384, 512)
DEFAULT_TRANSFERS = 48


class RateMeter:
    """Track completed files and bytes over the last ten seconds of one copy."""

    def __init__(self, limit):
        self.limit = limit
        self.history = deque([(0.0, 0, 0)])

    def describe(self, stats):
        elapsed = float(stats.get("elapsedTime") or 0)
        files = int(stats.get("transfers") or 0)
        sent = int(stats.get("bytes") or 0)
        total = int(stats.get("totalBytes") or 0)
        busy = len(stats.get("transferring") or [])
        previous = self.history[-1]
        if elapsed < previous[0] or files < previous[1] or sent < previous[2]:
            self.history.clear()
        self.history.append((elapsed, files, sent))
        while len(self.history) > 1 and self.history[1][0] <= elapsed - 10:
            self.history.popleft()
        t0, f0, b0 = self.history[0]
        dt = max(0.001, elapsed - t0)
        eta = stats.get("eta")
        left = (
            f"   •   ~{int(eta) // 60} мин {int(eta) % 60} с"
            if eta is not None and eta >= 0
            else ""
        )
        text = (
            f"Активны {busy}/{self.limit}   •   Отправлено {files}   •   {(files - f0) / dt:.1f} файл/с"
            f"   •   {(sent - b0) / dt / 1048576:.1f} МиБ/с   •   {sent / 1048576:.1f}/{total / 1048576:.1f} МиБ{left}"
        )
        return text, min(100, 100 * sent / max(1, total))


class Job:
    def __init__(self, status, stop, n=DEFAULT_TRANSFERS):
        self.status = status
        self.stop = stop
        self.n = n
        self.tuning = [
            "--transfers",
            str(n),
            "--checkers",
            str(min(64, max(12, n // 2))),
            "--buffer-size",
            "2M",
            "--drive-chunk-size",
            "8M",
            "--drive-pacer-min-sleep",
            "16ms" if n <= 64 else "20ms",
            "--drive-pacer-burst",
            "20" if n <= 64 else "100",
            "--bwlimit",
            "off",
            "--fast-list",
        ]

    def run(self, *args):
        if self.stop.is_set():
            raise Paused
        errors = []
        cmd = [
            RC,
            *args,
            "--config",
            CONF,
            "--use-json-log",
            "--stats",
            "1s",
            "--stats-log-level",
            "NOTICE",
            "--retries",
            "3",
            "--low-level-retries",
            "8",
            "--contimeout",
            "15s",
            "--timeout",
            "2m",
        ]
        with sp.Popen(
            cmd, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE, creationflags=sp.CREATE_NO_WINDOW
        ) as proc:

            def logs():
                meter = RateMeter(self.n)
                for line in proc.stderr:
                    try:
                        j = json.loads(line)
                        if j.get("level") in ("error", "critical", "warning"):
                            errors.append(str(j.get("object", "")) + " " + j.get("msg", ""))
                        s = j.get("stats")
                        if s and args[0] in ("copy", "copyto"):
                            self.status(*meter.describe(s))
                    except Exception:
                        pass

            def watch():
                while proc.poll() is None:
                    if self.stop.wait(0.2):
                        proc.terminate()
                        return

            t = th.Thread(target=logs, daemon=True)
            t.start()
            th.Thread(target=watch, daemon=True).start()
            data = proc.stdout.read()
            proc.wait()
            t.join()
            if self.stop.is_set():
                raise Paused
            if proc.returncode:
                raise RuntimeError(
                    ("\n".join(errors[-3:]) or f"rclone: код {proc.returncode}")[:600]
                )
            return data

    def execute(self, p, mode, dest=DEST):
        validate(p)
        self.status("Подсчёт файлов…", 0)
        before = snapshot(p, self.stop)
        folder = p.is_dir()
        target = dest + "/" + p.name
        if mode != "check":
            self.status(f"Отправка • {len(before)} файлов", 0)
            self.run(
                "copy" if folder else "copyto",
                p,
                target,
                "--immutable",
                "--checksum",
                *self.tuning,
                *(
                    ["--create-empty-src-dirs", "--exclude", "client_secret*.json"]
                    if folder
                    else []
                ),
            )
        self.status("Получение контрольных сумм…", 0)
        raw = json.loads(
            self.run(
                "lsjson",
                target,
                "--hash",
                "--hash-type",
                "MD5",
                *(["-R", "--files-only", "--fast-list"] if folder else ["--stat"]),
            )
        )
        self.verify(p, folder, before, raw)
        if snapshot(p, self.stop) != before:
            raise ValueError("Состав папки изменился. Повторите проверку.")
        return before

    def batch(self, paths, dest=DEST):
        base = paths[0].parent
        before = {}
        for f in paths:
            validate(f)
            if f.parent != base or not f.is_file() or f.name.startswith("﻿"):
                raise ValueError("Выберите файлы одной папки.")
            before.update(snapshot(f, self.stop))
        self.status(f"Отправка • {len(before)} файлов", 0)
        with tempfile.TemporaryDirectory(dir=PRIV) as tmp:
            manifest = Path(tmp) / "selected.txt"
            manifest.write_text("".join(f.name + chr(10) for f in before), encoding="utf8")
            self.run(
                "copy",
                base,
                dest,
                "--files-from-raw",
                manifest,
                "--immutable",
                "--checksum",
                *self.tuning,
            )
        self.status("Получение контрольных сумм…", 0)
        raw = json.loads(self.run("lsjson", dest, "--files-only", "--hash", "--hash-type", "MD5"))
        self.verify(base, True, before, [item for item in raw if base / item["Path"] in before])
        return before

    def verify(self, p, folder, before, raw):
        remote = {}
        for item in raw if folder else [raw]:
            key = item["Path"] if folder else p.name
            if key in remote:
                raise ValueError("Дублирующееся имя в облаке: " + key)
            remote[key] = (item["Size"], item.get("Hashes", {}).get("md5"))
        for i, (f, info) in enumerate(before.items()):
            k = f.relative_to(p).as_posix() if folder else p.name
            if self.stop.is_set():
                raise Paused
            if i % 20 == 0:
                self.status(f"Проверка MD5 • {i + 1} из {len(before)}", 100 * i / len(before))
            if stamp(f) != info or remote.get(k, (None,))[0] != info[0]:
                raise ValueError("Нет совпадения: " + k)
            h = hashlib.md5()
            with f.open("rb") as src:
                while block := src.read(4194304):
                    if self.stop.is_set():
                        raise Paused
                    h.update(block)
            if h.hexdigest() != remote[k][1] or stamp(f) != info:
                raise ValueError("Не совпадает MD5 или файл изменился: " + k)
        self.status(f"Проверено файлов: {len(before)}", 100)
        return before


def recycle(p, verified, stop):
    from send2trash import send2trash

    if not verified or snapshot(p, stop) != verified:
        raise ValueError("Состав изменился или нет проверенных файлов.")
    paths = list(verified)
    for i in range(0, len(paths), 100):
        if stop.is_set():
            raise Paused
        group = paths[i : i + 100]
        if any(stamp(f) != verified[f] for f in group):
            raise ValueError("Файл изменился. Очистка остановлена.")
        send2trash([str(f) for f in group])
        if any(f.exists() for f in group):
            raise RuntimeError("Часть файлов осталась на месте.")
