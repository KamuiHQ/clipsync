"""Mac/Windows в GitHub Actions: сокет, привязанный к сетевой карте, действительно идёт мимо чужого маршрута (VPN).
Уводим адрес 1.1.1.1 в «туннель» (loopback) и смотрим: обычное соединение не проходит, привязанное — проходит."""
import logging
import os
import socket
import subprocess
import sys
import tempfile
import time

os.environ["CLIPSYNC_HOME"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")
import clipsync as cs  # noqa: E402

logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(levelname)s %(message)s")
warnings = []
cs.log.addFilter(lambda r: warnings.append(r.getMessage()) or True if r.levelno >= logging.WARNING else True)
HOST = "1.1.1.1"


def plain():
    try:
        socket.create_connection((HOST, 443), timeout=5).close()
        return True
    except OSError as e:
        print("обычное соединение:", e)
        return False


def direct(lan):
    try:
        with cs.lan_socket(lan, socket.SOCK_STREAM) as s:
            s.settimeout(8)
            s.connect((HOST, 443))
        return True
    except OSError as e:
        print("через", lan, ":", e)
        return False


lans, tunnels = cs.networks()
print("сети:", [str(x) for x in lans], "VPN:", tunnels)
assert lans, "домашняя сеть не найдена"
assert plain(), "нет интернета для проверки"
if cs.MAC:
    subprocess.run(["sudo", "route", "-n", "add", "-host", HOST, "127.0.0.1"], check=True)
else:
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    f"New-NetRoute -DestinationPrefix {HOST}/32 -InterfaceIndex 1 -NextHop 0.0.0.0 -PolicyStore ActiveStore"], check=True)
time.sleep(2)
assert not plain(), "маршрут не перехватился, проверка ничего не доказывает"
assert any(direct(x) for x in lans), "привязанный сокет не обошёл туннель"

# объявления уходят, общий и отдельные приёмники уживаются на одном порту
S = cs.Sync({"id": "a", "code": "TEST-2345", "name": "A"}, cs.FakeClipboard(), history=cs.History())
S.start()
time.sleep(5)
B = cs.Sync({"id": "b", "code": "TEST-2345", "name": "B"}, cs.FakeClipboard(), data_port=48555)
B.add_peer("a", lans[0].ip, cs.DATA_PORT, "A")
B.start(discovery=False)
time.sleep(1)
B.clip.write("text", "привет")
time.sleep(7)
assert S.clip.item == ("text", "привет"), S.clip.item
assert not warnings, warnings
print("OK: связь идёт мимо VPN")
os._exit(0)
