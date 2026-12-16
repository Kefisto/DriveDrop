from transfer import *

with tempfile.TemporaryDirectory() as d:
    src = Path(d) / "файлы"
    src.mkdir()
    dest = Path(d) / "cloud"
    dest.mkdir()
    f = src / "проверка.txt"
    f.write_text("data")
    (src / "empty").touch()
    j = Job(print, th.Event())
    for p in (src, f):
        j.execute(p, "copy", dest.as_posix())
        j.execute(p, "check", dest.as_posix())
    f.write_text("test")
    try:
        j.execute(f, "move", dest.as_posix())
    except Exception as e:
        print(e)
    else:
        raise Exception("conflict missed")
    assert (dest / f.name).read_text() == "data"
    j.stop.set()
    try:
        j.execute(src, "copy", dest.as_posix())
    except Paused:
        print("pause OK")
    else:
        raise Exception("missed pause")
    j.stop.clear()
    f.write_text("data")
    verified = j.execute(src, "copy", dest.as_posix())
    f.write_text("edited")
    try:
        recycle(src, verified, j.stop)
    except ValueError:
        print("changed file protected")
    else:
        raise Exception("changed file missed")
    assert f.exists()
    c = src / "client_secret_123.json"
    c.touch()
    try:
        j.execute(src, "copy", dest.as_posix())
    except ValueError:
        print("credential protected")
    else:
        raise Exception("missed client JSON")
    assert not (dest / src.name / c.name).exists()
with tempfile.TemporaryDirectory() as root:
    src = Path(root) / "batch"
    src.mkdir()
    dest = Path(root) / "cloud"
    dest.mkdir()
    selected = [src / f"{i} файл.txt" for i in range(160)]
    for f in selected:
        f.write_bytes(os.urandom(256))
    (src / "not-selected").touch()
    j = Job(lambda *args: None, th.Event())
    assert len(j.batch(selected, dest.as_posix())) == len(selected)
    assert not (dest / "not-selected").exists()
    print("batch OK")

meter = RateMeter(256)
text, pct = meter.describe(
    dict(elapsedTime=10, transfers=120, bytes=10485760, totalBytes=20971520, transferring=[{}, {}])
)
assert "2/256" in text and "12.0 файл/с" in text and "1.0 МиБ/с" in text and pct == 50
text, pct = meter.describe(
    dict(elapsedTime=20, transfers=150, bytes=20971520, totalBytes=20971520, eta=0)
)
assert "3.0 файл/с" in text and pct == 100
text, pct = meter.describe(dict(elapsedTime=1, transfers=0, bytes=0))
assert "0.0 файл/с" in text and pct == 0
print("rate meter OK")


assert DEFAULT_TRANSFERS in TRANSFER_COUNTS
for n, interval, burst in ((48, "16ms", "20"), (256, "20ms", "100")):
    opts = Job(None, th.Event(), n).tuning
    assert opts[opts.index("--transfers") + 1] == str(n)
    assert opts[opts.index("--drive-pacer-min-sleep") + 1] == interval
    assert opts[opts.index("--drive-pacer-burst") + 1] == burst
