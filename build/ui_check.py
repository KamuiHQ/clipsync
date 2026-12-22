"""Проверка окна собранного приложения на настоящем Mac/Windows в GitHub Actions.
Запускает окно истории, открывает историю и настройки, делает снимки экрана, сохраняет журнал.

python build/ui_check.py <путь к исполняемому файлу> <папка для результатов>
"""
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
exe, out = sys.argv[1], Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
home = out / "home"
os.environ["CLIPSYNC_HOME"] = str(home)
os.environ["CLIPSYNC_DEBUG"] = "1"

# немного истории, чтобы было что показать
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import clipsync as cs  # noqa: E402

cs.save_config({"id": "ci", "code": "TEST-2345", "name": "CI"})
h = cs.History()
for t in ["Проверка окна ClipSync", "https://workouthome.ru", "Вторая строка\nс переносом"]:
    h.add("text", t, cs.hash_text(t))
    time.sleep(0.05)


def shot(name):
    p = out / name
    if sys.platform == "darwin":
        subprocess.run(["screencapture", "-x", str(p)])
    else:
        from PIL import ImageGrab
        ImageGrab.grab(all_screens=True).save(p)
    print("снимок", p, p.exists())


def windows_on_screen(tag):
    """Какие окна ClipSync система реально показывает (без разрешения на запись экрана)."""
    if sys.platform != "darwin":
        return
    import Quartz
    infos = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID)
    mine = [i for i in infos if "ClipSync" in str(i.get("kCGWindowOwnerName", "")) or "python" in str(i.get("kCGWindowOwnerName", "")).lower()]
    print(f"[{tag}] окон ClipSync на экране: {len(mine)}")
    for i in mine:
        b = i.get("kCGWindowBounds")
        print("   ", i.get("kCGWindowOwnerName"), "слой", i.get("kCGWindowLayer"), "alpha", i.get("kCGWindowAlpha"),
              "x", b.get("X"), "y", b.get("Y"), "w", b.get("Width"), "h", b.get("Height"))


def check_no_jump(pid, cursor):
    """Windows: ловим окно с первого мгновения показа — оно не должно появляться в одном месте и прыгать в другое."""
    import ctypes
    import ctypes.wintypes as wt
    u = ctypes.windll.user32
    u.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    u.IsWindowVisible.argtypes = [wt.HWND]
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _):
        owner = wt.DWORD()
        u.GetWindowThreadProcessId(wt.HWND(hwnd), ctypes.byref(owner))
        buf = ctypes.create_unicode_buffer(64)
        u.GetWindowTextW(wt.HWND(hwnd), buf, 64)
        if owner.value == pid and buf.value == "ClipSync":
            found.append(hwnd)
        return True
    u.EnumWindows(cb, 0)
    if not found:
        print("ПРЫЖОК: окно не найдено, проверить нельзя")
        return
    u.SetCursorPos(*cursor)
    send("show")
    seen, end = [], time.time() + 1.5
    while time.time() < end:
        if u.IsWindowVisible(found[0]):
            rc = wt.RECT()
            u.GetWindowRect(found[0], ctypes.byref(rc))
            if not seen or seen[-1] != (rc.left, rc.top):
                seen.append((rc.left, rc.top))
        time.sleep(0.001)
    print("ПРЫЖОК:", "нет" if len(seen) == 1 else "ЕСТЬ или окно не показалось", "курсор", cursor, "положения окна", seen)
    send("show")          # скрыть
    time.sleep(1)


def send(cmd):
    for _ in range(20):
        try:
            with socket.create_connection(("127.0.0.1", cs.UI_PORT), timeout=2) as s:
                s.sendall(cmd.encode())
            return True
        except OSError:
            time.sleep(0.5)
    print("не удалось отправить", cmd)
    return False


env = dict(os.environ)
proc = subprocess.Popen([exe, "--ui"], env=env)
try:
    time.sleep(6)
    shot("0-start.png")
    send("show")
    time.sleep(3)
    shot("1-history.png")
    windows_on_screen("история")
    send("show")          # второй раз — скрыть
    time.sleep(1.5)
    shot("2-hidden.png")
    windows_on_screen("скрыто")
    if sys.platform == "win32":
        check_no_jump(proc.pid, (300, 60))
        check_no_jump(proc.pid, (40, 120))
    send("settings")
    time.sleep(3)
    shot("3-settings.png")
    windows_on_screen("настройки")
finally:
    send("quit")
    time.sleep(2)
    if proc.poll() is None:
        proc.kill()
    for f in home.glob("snapshot-*.png"):
        shutil.copy(f, out / f.name)
    log = home / "ui.log"
    if log.exists():
        shutil.copy(log, out / "ui.log")
        print(log.read_text(encoding="utf-8"))
    else:
        print("ui.log нет")
