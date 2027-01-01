"""Проверка автообновления: установленный ClipSync находит «версию 99.0» на локальном сервере,
скачивает настоящий установщик, ставит его поверх себя и запускается снова.
python build/update_check.py <исполняемый файл установленной программы> <установщик>"""
import functools
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
exe, setup = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
MAC = sys.platform == "darwin"
www = Path(tempfile.mkdtemp())
shutil.copy(setup, www / setup.name)
subprocess.run([sys.executable, str(Path(__file__).with_name("make_manifest.py")), str(www), "99.0"], check=True)
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 8099),
                                      functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(www)))
threading.Thread(target=srv.serve_forever, daemon=True).start()

home = Path.home() / ".clipsync"
shutil.rmtree(home, ignore_errors=True)
page = next(exe.parents[1 if MAC else 0].rglob("ui.html"))      # портим файл программы: обновление должно его заменить
page.write_text(page.read_text(encoding="utf-8") + "<!-- OLD -->", encoding="utf-8")


def pids():
    if MAC:
        out = subprocess.run(["pgrep", "-f", str(exe)], capture_output=True, text=True).stdout
        return {int(x) for x in out.split()}
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq ClipSync.exe", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True, errors="replace").stdout
    return {int(x.split('","')[1]) for x in out.splitlines() if x.startswith('"ClipSync.exe"')}


env = dict(os.environ, CLIPSYNC_UPDATE_URL="http://127.0.0.1:8099", CLIPSYNC_UPDATE_DELAY="12")
subprocess.Popen([str(exe)], env=env)
time.sleep(9)
before = pids()
print("до обновления:", before)
ok, end = False, time.time() + 150
accepted = False
while time.time() < end and not ok:
    time.sleep(2)
    try:
        replaced = "<!-- OLD -->" not in page.read_text(encoding="utf-8")
        state = json.loads((home / "update.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        continue
    if not accepted and state.get("offer"):
        offer = state["offer"]
        assert offer["version"] == "99.0" and not replaced and not (home / "update" / setup.name).exists()
        tmp = home / "update.reply.tmp"
        tmp.write_text(json.dumps({"id": offer["id"], "action": "install"}), encoding="utf-8")
        os.replace(tmp, home / "update.reply")
        accepted = True
    now = pids()
    ok = accepted and replaced and len(now) >= 2 and not (now & before) and state.get("installing") is False
time.sleep(20)                       # не должен уйти в обновление по кругу
after = pids()
print("после обновления:", after)
for f in ("update.json", "clipsync.log"):
    if (home / f).exists():
        print("---", f)
        print((home / f).read_text(encoding="utf-8"))
installs = (home / "clipsync.log").read_text(encoding="utf-8").count("→ 99.0")
for p in after:
    subprocess.run(["kill", "-9", str(p)] if MAC else ["taskkill", "/F", "/PID", str(p)], capture_output=True)
if not (ok and len(before) >= 2 and len(after) >= 2 and installs == 1):
    sys.exit("АВТООБНОВЛЕНИЕ НЕ СРАБОТАЛО (ok=%s, попыток=%s)" % (ok, installs))
print("OK: автообновление работает")
