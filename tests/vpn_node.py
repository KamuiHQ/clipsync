# python vpn_node.py <папка с clipsync.py> <имя> <код> <домашняя папка>: один «компьютер» для test_vpn.sh
import sys, os, time, pathlib
src, name, code, home = sys.argv[1:5]
sys.path.insert(0, src); os.environ["CLIPSYNC_HOME"] = home
pathlib.Path(home).mkdir(parents=True)
import clipsync as cs
S = cs.Sync({"id": name, "code": code, "name": name}, cs.FakeClipboard(), history=cs.History())
S.start(); time.sleep(8)
if name == "A": S.clip.write("text", "сквозь VPN")
time.sleep(12)
print(name, "видит:", [p["name"] for p in S.live_peers()], "| буфер:", S.clip.item, flush=True)
os._exit(0)
