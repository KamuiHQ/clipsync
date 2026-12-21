import sys, time, io, os, tempfile, pathlib, logging
sys.path.insert(0, sys.argv[1])
home=tempfile.mkdtemp()
os.environ["HOME"]=home
import clipsync as cs
cs.POLL_SECONDS=0.05
cs.RECV_DIR=pathlib.Path(home)/"Downloads"/"ClipSync"
from PIL import Image
def mk(name, port):
    d=pathlib.Path(home)/name; d.mkdir()
    cs.APP_DIR=d; cs.IMG_DIR=d/"images"
    h=cs.History(d/"h.db")
    return cs.Sync({"id":name,"code":code,"name":name}, cs.FakeClipboard(), history=h, data_port=port)
code=cs.generate_code()
A=mk("Mac",48201); B=mk("Win",48202)
A.start(False); B.start(False)
A.add_peer("Win","127.0.0.1",48202,"Win"); B.add_peer("Mac","127.0.0.1",48201,"Mac")
time.sleep(0.3)
def wait(c,t=5):
    e=time.time()+t
    while time.time()<e:
        if c(): return True
        time.sleep(0.05)
A.clip.write("text","первая\nстрока"); assert wait(lambda:B.clip.item==("text","первая\nстрока"))
B.clip.write("text","ответ"); assert wait(lambda:A.clip.item==("text","ответ"))
im=Image.new("RGB",(80,40),(30,160,90)); b=io.BytesIO(); im.save(b,"PNG")
A.clip.write("image",b.getvalue()); assert wait(lambda:B.clip.item and B.clip.item[0]=="image")
d=pathlib.Path(tempfile.mkdtemp()); (d/"план.pdf").write_bytes(b"x"*1000)
B.clip.write("files",[str(d/"план.pdf")]); assert wait(lambda:A.clip.item and A.clip.item[0]=="files")
time.sleep(0.8)
nA,nB=A.clip.n,B.clip.n; time.sleep(0.8); assert (nA,nB)==(A.clip.n,B.clip.n), "петля"
for S in (A,B):
    items=S.history.items()
    print(S.name, [(i["kind"], (i["text"] or "")[:15], i["source"]) for i in items])
    assert len(items)==4
# повтор того же текста не плодит дубли, а поднимает наверх
A.clip.write("text","первая\nстрока"); time.sleep(0.5)
assert A.history.items()[0]["text"]=="первая\nстрока" and len(A.history.items())==4
# закрепление и удаление
it=A.history.items()[2]; A.history.toggle_pin(it["id"]); assert A.history.items()[0]["id"]==it["id"]
A.history.delete(it["id"]); assert len(A.history.items())==3
print("ВСЁ ОК")
