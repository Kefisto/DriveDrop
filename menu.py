import winreg as reg
from pathlib import Path
import sys

exe = Path(sys.executable).with_name("pythonw.exe")
main = Path(__file__).with_name("drive_ui.py").resolve()
icon = str(main.parent / "rclone.exe") + ",0"
for kind in ["*", "Directory"]:
    parent = rf"Software\Classes\{kind}\shell\DriveDrop"
    with reg.CreateKey(reg.HKEY_CURRENT_USER, parent) as key:
        for name, value in [
            ("MUIVerb", "Google Drive • DriveDrop"),
            ("SubCommands", ""),
            ("Icon", icon),
        ]:
            reg.SetValueEx(key, name, 0, reg.REG_SZ, value)
    for n, (name, title) in enumerate(
        [
            ("copy", "Загрузить в облако"),
            ("move", "Переместить после проверки…"),
            ("check", "Проверить размер и MD5"),
            ("show", "Открыть очередь"),
        ]
    ):
        path = parent + rf"\shell\{n}{name}"
        with reg.CreateKey(reg.HKEY_CURRENT_USER, path) as key:
            reg.SetValueEx(key, "MUIVerb", 0, reg.REG_SZ, title)
            reg.SetValueEx(key, "MultiSelectModel", 0, reg.REG_SZ, "Document")
        with reg.CreateKey(reg.HKEY_CURRENT_USER, path + r"\command") as key:
            cmd = f'"{exe}" "{main}" {name}' + (' "%1"' if name != "show" else "")
            reg.SetValueEx(key, "", 0, reg.REG_SZ, cmd)
            assert reg.QueryValueEx(key, "")[0] == cmd
import ctypes

ctypes.windll.shell32.SHChangeNotify(0x8000000, 0, None, None)
