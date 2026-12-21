import sys, time, os, tempfile, pathlib, io
sys.path.insert(0, sys.argv[1])
home=tempfile.mkdtemp(); os.environ["HOME"]=home; os.environ["CLIPSYNC_HOME"]=home+"/a"
import clipsync as cs
cs.POLL_SECONDS=0.05
code=cs.generate_code()
# A пишет конфиг в свою папку, B — в свою; переключаем APP_DIR/CONFIG_PATH перед созданием
def mk(name, port):
    d=pathlib.Path(home)/name; d.mkdir(exist_ok=True)
    cs.APP_DIR=d; cs.CONFIG_PATH=d/"config.json"; cs.IMG_DIR=d/"images"
    cfg={"id":name,"code":code,"name":name}; cs.save_config(cfg)
    S=cs.Sync(cfg, cs.FakeClipboard(), history=cs.History(d/"h.db"), data_port=port)
    S._dir=d; return S
A=mk("Mac",48301); B=mk("Win",48302)
A.start(False); B.start(False)
A.add_peer("Win","127.0.0.1",48302,"Win"); B.add_peer("Mac","127.0.0.1",48301,"Mac"); time.sleep(0.2)
def wait(c,t=4):
    e=time.time()+t
    while time.time()<e:
        if c(): return True
        time.sleep(0.05)
    return False
def set_for(S, patch):
    cs.APP_DIR=S._dir; cs.CONFIG_PATH=S._dir/"config.json"
    cs.update_settings(patch); S.reload_config(force=True)

A.clip.write("text","раз"); assert wait(lambda:B.clip.item==("text","раз"))
# B выключает приём картинок
set_for(B, {"sync_images": False})
from PIL import Image
b=io.BytesIO(); Image.new("RGB",(10,10),(1,2,3)).save(b,"PNG")
A.clip.write("image", b.getvalue()); time.sleep(0.6); assert B.clip.item==("text","раз"), "картинка пришла, хотя выключено"
print("выключение картинок ok")
# A выключает синхронизацию целиком
set_for(A, {"sync": False}); assert A.paused
A.clip.write("text","секрет"); time.sleep(0.6); assert B.clip.item==("text","раз")
assert A.history.items()[0]["text"]=="секрет", "в свою историю всё равно пишется"
print("пауза ok, своя история пишется")
set_for(A, {"sync": True})
# A не сохраняет текст в историю
set_for(A, {"save_text": False}); n=len(A.history.items())
A.clip.write("text","не сохранять"); assert wait(lambda:B.clip.item==("text","не сохранять"))
assert len(A.history.items())==n, "текст сохранился, хотя выключено"
print("не сохранять текст ok (но отправлен)")
# смена кода пары: B меняет код — связь рвётся
cs.APP_DIR=B._dir; cs.CONFIG_PATH=B._dir/"config.json"
cfg=cs.load_config(); cfg["code"]="ZZZZ-2222"; cs.save_config(cfg); B.reload_config(force=True)
B.add_peer("Mac","127.0.0.1",48301,"Mac")
set_for(A, {"save_text": True})
A.clip.write("text","после смены кода"); time.sleep(0.8); assert B.clip.item!=("text","после смены кода")
print("смена кода ok")
# лимит истории
set_for(A, {"max_items": 50})
for i in range(60):
    t=f"запись {i}"; A.history.add("text",t,cs.hash_text(t))
A.history.prune(); assert len(A.history.items())==50
print("лимит истории ok")
# статус-файл
st=(A._dir/"status.json").read_text(encoding="utf-8"); assert '"online": true' in st, st
print("статус ok")
print("НАСТРОЙКИ ВСЁ ОК")
