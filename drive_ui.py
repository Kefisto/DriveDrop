from transfer import *
import tkinter as tk
from tkinter import ttk, messagebox as msg, filedialog as fd
import queue
import mount_drive

modes = {"copy": "Загрузить", "move": "Переместить", "check": "Проверить"}
db = sqlite3.connect(PRIV / "queue.db", timeout=15, isolation_level=None)
db.execute(
    "CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY AUTOINCREMENT,mode TEXT,path TEXT,state TEXT)"
)
mode = sys.argv[1] if len(sys.argv) > 1 else "show"
if mode in modes:
    for arg in sys.argv[2:]:
        db.execute("INSERT INTO jobs(mode,path,state) VALUES(?,?,'В очереди')", (mode, arg))
db.execute("CREATE TABLE IF NOT EXISTS ui(id INTEGER PRIMARY KEY,stamp TEXT)")
db.execute("INSERT OR REPLACE INTO ui VALUES(1,?)", (str(time.time_ns()),))
kernel = ct.WinDLL("kernel32", use_last_error=True)
kernel.CreateMutexW.restype = ct.c_void_p
mutex = kernel.CreateMutexW(None, False, "Local\\DriveDrop_UI_v1")
if ct.get_last_error() == 183:
    sys.exit()
kernel.SetLastError(0)
ct.windll.user32.SetProcessDPIAware()
if mode != "test":
    mount_drive.ensure_monitor()
root = tk.Tk()
root.title("DriveDrop   •   Google Диск")
root.geometry("940x520")
root.minsize(930, 460)
style = ttk.Style()
style.theme_use("vista")
style.configure("Treeview", rowheight=30, font=("Segoe UI", 10))
style.configure("TButton", padding=(7, 5))
frame = ttk.Frame(root, padding=18)
frame.pack(fill="both", expand=True)
frame.columnconfigure(0, weight=1)
frame.rowconfigure(3, weight=1)
header = ttk.Frame(frame)
header.grid(row=0, column=0, sticky="ew")
ttk.Label(header, text="DriveDrop", font=("Segoe UI Semibold", 18)).pack(side="left")
ttk.Label(header, text="   /   Мой диск   /   DriveDrop", font=("Segoe UI", 11)).pack(side="left")
info = tk.StringVar()
ttk.Label(frame, textvariable=info, foreground="#21588c").grid(
    row=1, column=0, sticky="w", pady=(4, 9)
)
buttons = ttk.Frame(frame)
buttons.grid(row=2, column=0, sticky="ew", pady=(0, 10))


def btn(parent, name, fn, side="left"):
    b = ttk.Button(parent, text=name, command=fn)
    b.pack(side=side, padx=(0, 5))
    return b


box = ttk.Frame(frame)
box.grid(row=3, column=0, sticky="nsew")
tree = ttk.Treeview(box, columns=("op", "path", "state"), show="headings", selectmode="browse")
for k, h, n in [("op", "Задача", 126), ("path", "Источник", 425), ("state", "Состояние", 180)]:
    tree.heading(k, text=h)
    tree.column(k, width=n, stretch=k == "path")
scroll = ttk.Scrollbar(box, command=tree.yview)
scroll.pack(side="right", fill="y")
tree.config(yscrollcommand=scroll.set)
tree.pack(fill="both", expand=True)
status = tk.StringVar(value="Добавьте файлы здесь или через контекстное меню Проводника.")
ttk.Label(frame, textvariable=status).grid(row=4, column=0, sticky="w", pady=(12, 5))
bar = ttk.Progressbar(frame, maximum=100)
bar.grid(row=5, column=0, sticky="ew")
bottom = ttk.Frame(frame)
bottom.grid(row=6, column=0, sticky="ew", pady=(12, 0))
stop = th.Event()
events = queue.SimpleQueue()
running = set()
active = None
paused = False
last = None
cleaning = False


def update(i, s):
    with db:
        db.execute("BEGIN")
        db.executemany(
            "UPDATE jobs SET state=? WHERE id=?",
            ((s, k) for k in (i if isinstance(i, tuple) else (i,))),
        )


def add(folder):
    paths = [fd.askdirectory()] if folder else fd.askopenfilenames()
    with db:
        db.execute("BEGIN")
        db.executemany(
            "INSERT INTO jobs(mode,path,state) VALUES('copy',?,'В очереди')",
            ((str(Path(path)),) for path in paths if path),
        )


def guide():
    import webbrowser

    top = tk.Toplevel(root)
    top.title("Подключение Google Диска")
    top.resizable(False, False)
    box = ttk.Frame(top, padding=20)
    box.pack()
    ttk.Label(box, text="Личный клиент Google", font=("Segoe UI Semibold", 15)).pack(anchor="w")
    for title, url in [
        ("1. Создать проект Google Cloud", "https://console.cloud.google.com/projectcreate"),
        (
            "2. Выбрать проект и включить Google Drive API",
            "https://console.cloud.google.com/apis/library/drive.googleapis.com",
        ),
        (
            "3. Настроить Google Auth Platform • External",
            "https://console.cloud.google.com/auth/overview",
        ),
        (
            "4. В Audience → Test users добавить свой аккаунт",
            "https://console.cloud.google.com/auth/audience",
        ),
        ("5. Создать Desktop app и скачать JSON", "https://console.cloud.google.com/auth/clients"),
    ]:
        ttk.Button(box, text=title, command=lambda u=url: webbrowser.open(u)).pack(fill="x", pady=3)
    ttk.Label(
        box,
        text="Храните JSON вне папок отправки. В режиме Testing может понадобиться повторный вход.\nВыберите «Личный JSON» и подтвердите доступ в браузере.\nОбщий вход rclone не требует проекта, но у него есть лимит авторизаций.",
        wraplength=485,
    ).pack(anchor="w", pady=8)
    ttk.Button(box, text="Выбрать личный JSON", command=lambda: (top.destroy(), login(True))).pack(
        anchor="e"
    )


def local_drive():
    def worker():
        try:
            if not mount_drive.present():
                progress("Подключение H:…", 0)
                mount_drive.mount()
            drive = "H:/"
            if not mount_drive.own_volume():
                raise OSError(
                    "Диск H: занят или недоступен. Проверьте подключение и вход в Google."
                )
            os.startfile(drive)
            progress("Диск H: подключён", 0)
        except Exception as e:
            progress(str(e), 0)

    th.Thread(target=worker, daemon=True).start()


def open_folder():
    def worker():
        try:
            import webbrowser

            folders = json.loads(
                Job(lambda *a: None, th.Event()).run("lsjson", "drop:", "--dirs-only")
            )
            ids = [f["ID"] for f in folders if f["Name"] == "DriveDrop"]
            if len(ids) != 1 or not re.fullmatch("[a-zA-Z0-9_-]+", ids[0]):
                raise ValueError("Не найдена единственная папка DriveDrop.")
            webbrowser.open("https://drive.google.com/drive/folders/" + ids[0])
        except Exception as e:
            progress("Папка недоступна. Проверьте вход в Google.", 0)

    th.Thread(target=worker, daemon=True).start()


def login(own):
    global active
    if active is not None:
        return
    if (
        CONF.exists()
        and own != "saved"
        and not msg.askyesno(
            "Вход",
            "Заменить текущее подключение? Другой клиент OAuth может не видеть предыдущие загрузки.",
        )
    ):
        return
    f = None
    if own == "saved":
        f = PRIV / "client.json"
    elif own:
        f = fd.askopenfilename(
            initialdir=Path.home() / "Downloads",
            title="JSON клиента Desktop app",
            filetypes=[("OAuth JSON", "*.json")],
        )
        if not f:
            return
    active = 0
    status.set("Подтвердите доступ в браузере. Ожидание до 4 минут…")

    def connect():
        try:
            auth(f)
            events.put(("login", "Вход выполнен"))
        except Exception as e:
            events.put(("login", str(e)))

    th.Thread(target=connect, daemon=True).start()


def toggle():
    global paused
    if cleaning or active == 0:
        return
    if paused and active is not None:
        return
    paused = not paused
    if paused:
        stop.set()
    pause.config(text="Продолжить" if paused else "Пауза")


def selected(retry):
    s = tree.selection()
    if not s or int(s[0]) in running:
        return
    if retry:
        update(int(s[0]), "В очереди")
    else:
        db.execute("DELETE FROM jobs WHERE id=?", (s[0],))


def progress(s, n):
    events.put(("progress", s, n))


def task(i, m, p, n):
    try:
        job = Job(progress, stop, n)
        verified = job.batch(p) if isinstance(p, list) else job.execute(p, m)
        if stop.is_set():
            raise Paused
        if m == "move" and verified:
            events.put(("confirm", i, p, verified))
        else:
            events.put(("done", i, "Проверено", f"Совпало файлов: {len(verified)}"))
    except Paused:
        events.put(
            (
                "done",
                i,
                "В очереди",
                "Приостановлено. При продолжении совпавшие файлы пропускаются.",
            )
        )
    except Exception as e:
        events.put(("error", i, str(e)))


def clean(i, p, result):
    try:
        recycle(p, result, stop)
        events.put(
            (
                "done",
                i,
                "Перемещено",
                "Проверенные файлы убраны с исходного пути. Пустые папки сохранены.",
            )
        )
    except Exception as e:
        events.put(("error", i, str(e)))


def poll():
    global active, last, cleaning
    stamp_ui = db.execute("SELECT stamp FROM ui").fetchone()[0]
    if last != stamp_ui:
        root.deiconify()
        root.lift()
        last = stamp_ui
    while not events.empty():
        kind, *a = events.get()
        if kind == "progress":
            status.set(a[0])
            bar["value"] = a[1]
        elif kind == "login":
            active = None
            status.set(a[0])
            if a[0] == "Вход выполнен" and not mount_drive.present():
                mount_drive.ensure_monitor()
        elif kind == "confirm":
            i, p, result = a
            cleaning = True
            if not paused and msg.askyesno(
                "Перемещение",
                f"{p}\n\nРазмер и MD5 совпали для {len(result)} файлов в DriveDrop/{p.name}.\n\nУбрать эти файлы с ПК через корзину Windows? Если корзина отключена или переполнена, удаление может быть необратимым.",
                default="no",
            ):
                status.set("Убираю проверенные файлы с ПК…")
                th.Thread(target=clean, args=(i, p, result), daemon=True).start()
            else:
                events.put(("done", i, "Копия сохранена", "Оригиналы оставлены на месте."))
            break
        else:
            active = None
            running.clear()
            cleaning = False
            if kind == "error":
                update(a[0], "Ошибка")
                status.set("Ошибка. Выберите строку и нажмите «Повторить».")
                msg.showerror("DriveDrop", a[1])
            else:
                update(a[0], a[1])
                status.set(a[2])
    connected = CONF.is_file()
    info.set(
        (
            ("H: в системе" if mount_drive.present() else "Подключение H:…")
            + "   •   Без лимита скорости   •   Проверка MD5 после загрузки"
            if connected
            else "Для входа выберите «Личный JSON» или «Общий вход rclone». Доступ только к файлам приложения."
        )
    )
    rows = db.execute("SELECT * FROM jobs ORDER BY id").fetchall()
    ids = {str(i) for i, *_ in rows}
    for old in tree.get_children():
        if old not in ids:
            tree.delete(old)
    for i, m, path, state in rows:
        values = (modes[m], path, state)
        if not tree.exists(str(i)):
            tree.insert("", "end", iid=str(i), values=values)
        elif tuple(tree.item(str(i), "values")) != values:
            tree.item(str(i), values=values)
        if active is None and not paused and connected and state == "В очереди":
            src = Path(path)
            active = i
            if m == "copy" and src.is_file():
                batch = {}
                for k, op, source, phase in rows:
                    if k < i or phase != "В очереди":
                        continue
                    f = Path(source)
                    if (
                        op != "copy"
                        or f.parent != src.parent
                        or not f.is_file()
                        or len(batch) >= 4096
                    ):
                        break
                    batch[k] = f
                if len(batch) > 1:
                    active = tuple(batch)
                    src = list(batch.values())
            running.update(active if isinstance(active, tuple) else (i,))
            stop.clear()
            update(active, "В работе")
            tree.see(str(i))
            th.Thread(target=task, args=(active, m, src, int(count.get())), daemon=True).start()
    root.after(300, poll)


def close():
    if active is not None:
        msg.showinfo("DriveDrop", "Дождитесь окончания операции или поставьте очередь на паузу.")
        return
    root.destroy()


db.execute("UPDATE jobs SET state='В очереди' WHERE state='В работе'")
btn(buttons, "Диск H:", local_drive)
btn(buttons, "Просмотр", lambda: th.Thread(target=mount_drive.open_view, daemon=True).start())
btn(buttons, "В браузере", open_folder)
if (PRIV / "client.json").exists():
    btn(header, "Повторить вход", lambda: login("saved"), "right")
else:
    btn(header, "Как подключить", guide)
    btn(header, "Общий вход rclone", lambda: login(False), "right")
    btn(header, "Личный JSON", lambda: login(True), "right")
btn(buttons, "+ Файлы", lambda: add(False))
btn(buttons, "+ Папка", lambda: add(True))
db.execute("CREATE TABLE IF NOT EXISTS preferences(key TEXT PRIMARY KEY, value INTEGER)")
saved = db.execute("SELECT value FROM preferences WHERE key='transfers'").fetchone()
count = ttk.Combobox(buttons, state="readonly", values=TRANSFER_COUNTS, width=5)
count.set(saved[0] if saved and saved[0] in TRANSFER_COUNTS else DEFAULT_TRANSFERS)


def save_limit(event):
    db.execute("INSERT OR REPLACE INTO preferences VALUES('transfers',?)", (int(count.get()),))


count.bind("<<ComboboxSelected>>", save_limit)
count.pack(side="right")
ttk.Label(buttons, text="Лимит следующей задачи   ").pack(side="right")
pause = btn(bottom, "Пауза", toggle)
btn(bottom, "Повторить", lambda: selected(True))
btn(bottom, "Убрать из списка", lambda: selected(False))
ttk.Label(bottom, text="Пауза прерывает текущий файл. Он начнётся заново.").pack(side="right")
root.protocol("WM_DELETE_WINDOW", close)
root.after(50, poll)
if mode == "setup" and not CONF.exists():
    root.after(400, guide)
if mode == "test":
    root.after(400, guide)
    root.after(1100, root.destroy)
root.mainloop()
