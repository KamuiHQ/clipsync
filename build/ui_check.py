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

exe, out = sys.argv[1], Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
home = out / "home"
os.environ["CLIPSYNC_HOME"] = str(home)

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
    send("show")          # второй раз — скрыть
    time.sleep(1.5)
    shot("2-hidden.png")
    send("settings")
    time.sleep(3)
    shot("3-settings.png")
finally:
    send("quit")
    time.sleep(2)
    if proc.poll() is None:
        proc.kill()
    log = home / "ui.log"
    if log.exists():
        shutil.copy(log, out / "ui.log")
        print(log.read_text(encoding="utf-8"))
    else:
        print("ui.log нет")
