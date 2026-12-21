import sys, os, io, time, tempfile, pathlib
sys.path.insert(0, sys.argv[1])
home=tempfile.mkdtemp(); os.environ["HOME"]=home; os.environ["CLIPSYNC_HOME"]=home+"/.clipsync"
import clipsync as cs
from PIL import Image
# картинки из Telegram/«Ножниц» — это картинки, обычные файлы — файлы
assert cs.is_temp_image("/Users/k/Library/Group Containers/6N38VWS5BX.ru.keepcoder.Telegram/stable/account-1/postbox/media/photo_123.jpg")
assert cs.is_temp_image(r"C:\Users\k\AppData\Local\Packages\MicrosoftWindows.Client.CBS_cw5n1h2txyewy\TempState\ScreenClip\{A1}.png")
assert cs.is_temp_image("/var/folders/xy/T/TemporaryItems/photo.jpg")
assert not cs.is_temp_image("/Users/k/Desktop/фото.jpg")
assert not cs.is_temp_image("/Users/k/Library/Docs/отчёт.pdf")
assert cs.looks_like_ref("https://t.me/c/123/456") and cs.looks_like_ref("photo_2026.jpg")
assert not cs.looks_like_ref("Привет, как дела") and not cs.looks_like_ref("")
print("распознавание ok")
# скриншоты: имена и наблюдатель
assert cs.is_screenshot_name("Снимок экрана 2026-12-21 в 14.59.03.png") and cs.is_screenshot_name("Screenshot 2026-12-21 at 14.59.03.png")
assert not cs.is_screenshot_name("отпуск.png") and not cs.is_screenshot_name("Снимок экрана.mov")
d=pathlib.Path(home)/"Desktop"; d.mkdir()
old=d/"Снимок экрана старый.png"; Image.new("RGB",(5,5)).save(old); os.utime(old,(time.time()-3600,)*2)
class S: settings={"screenshots":True}; clip=cs.FakeClipboard()
cs.screenshot_dirs=lambda: [d]
w=cs.ScreenshotWatcher(S); w.started=time.time()-5; w.start()
time.sleep(2); assert S.clip.item is None, "старый скриншот не должен попасть"
new=d/"Снимок экрана 2026-12-21 в 15.00.00.png"; Image.new("RGB",(30,20),(200,0,0)).save(new); os.utime(new,(time.time()-2,)*2)
t=time.time()
while time.time()-t<5 and S.clip.item is None: time.sleep(0.2)
assert S.clip.item and S.clip.item[0]=="image", S.clip.item
im=Image.open(io.BytesIO(S.clip.item[1])); assert im.size==(30,20)
(d/"отпуск.png").write_bytes(b"x"); time.sleep(2); assert Image.open(io.BytesIO(S.clip.item[1])).size==(30,20)
S.settings["screenshots"]=False; n=S.clip.n
new2=d/"Screenshot 2.png"; Image.new("RGB",(8,8)).save(new2); os.utime(new2,(time.time()-2,)*2); time.sleep(2.5); assert S.clip.n==n
print("скриншоты ok")
# превью: битая картинка не пропадает из списка
h=cs.History(); bad=b"\x89PNG\r\n\x1a\nbroken"
h.db.execute("INSERT INTO items(hash,kind,image,created) VALUES('x','image',?,?)",(str(cs.IMG_DIR/"nope.png"),time.time())); h.db.commit()
ctl=cs.UIController(clip=cs.FakeClipboard(), history=h); items=ctl.items_json()
assert len(items)==1 and items[0]["thumb"]==""
print("превью ok\nКАРТИНКИ ВСЁ ОК")
