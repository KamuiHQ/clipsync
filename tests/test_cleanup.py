import sys, os, time, tempfile, pathlib
sys.path.insert(0, sys.argv[1])
home = tempfile.mkdtemp(); os.environ["HOME"] = home; os.environ["USERPROFILE"] = home
os.environ["CLIPSYNC_HOME"] = home + "/a"
import clipsync as cs
trashed = []
real = cs.to_trash
def fake(f):
    import shutil
    trashed.append(f.name); shutil.rmtree(f); return True
cs.to_trash = fake
DAY = 86400
H = cs.History()
def recv(name, days=0, edited=False, record=True, pin=False, img=None):
    t = time.time() - days * DAY
    d = cs.RECV_DIR / time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(t))
    while d.exists(): t -= 1; d = cs.RECV_DIR / time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(t))
    d.mkdir(parents=True); f = d / name; f.write_text(name)
    m = time.time() if edited else t; os.utime(f, (m, m))
    if record:
        H.add("files", [str(f)], name)
        H.db.execute("UPDATE items SET created=?, pinned=? WHERE hash=?", (t, int(pin), name)); H.db.commit()
    return d
names = lambda: {i["text"] for i in H.items()}

# срок
old, fresh = recv("old", 40), recv("fresh", 5)
pinned, edited, orphan = recv("pinned", 40, pin=True), recv("edited", 40, edited=True), recv("orphan", 40, record=False)
mine = cs.RECV_DIR / "мои файлы"; mine.mkdir(); (mine / "x").write_text("x"); os.utime(mine / "x", (1, 1)); os.utime(mine, (1, 1))
loose = cs.RECV_DIR / "y.txt"; loose.write_text("y"); os.utime(loose, (1, 1))
cs.clean_up(H, 0); assert not trashed, "без срока ничего не трогаем"
cs.clean_up(H, 30)
assert set(trashed) == {old.name, orphan.name}, trashed
assert names() == {"fresh", "pinned", "edited"}, names()
assert mine.exists() and loose.exists() and pinned.exists() and edited.exists() and fresh.exists()
print("срок ok, закреплённые, изменённые и чужие файлы на месте")

# лимит записей
trashed.clear(); outside = pathlib.Path(home) / "doc.txt"; outside.write_text("d")
H.add("files", [str(outside)], "outside")
H.db.execute("UPDATE items SET created=1 WHERE hash='outside'"); H.db.commit()
two = recv("two", 3); H.add("files", [str(two / "two"), str(outside)], "two-again")     # на папку смотрит ещё одна запись
H.max_items = 2; H.add("text", "новое", "n1")
assert names() >= {"новое", "pinned"} and "fresh" not in names() and "two" not in names()
assert trashed == [fresh.name], trashed
assert two.exists() and outside.exists() and edited.exists() and pinned.exists()
H.add("text", "ещё", "n2"); assert trashed == [fresh.name, two.name], trashed
assert outside.exists()
print("лимит ok, исходные файлы не тронуты")

# превью
p = cs.IMG_DIR / "aa.png"; p.write_bytes(b"1"); t = cs.IMG_DIR / "t_aa.png"; t.write_bytes(b"1")
lost = cs.IMG_DIR / "t_lost.png"; lost.write_bytes(b"1")
cs.clean_up(H, 0); assert t.exists() and not lost.exists()
cs.remove_image(p); assert not p.exists() and not t.exists()

# настоящая корзина
d = recv("bin", 1, record=False); assert real(d) and not d.exists()
print("УБОРКА ВСЁ ОК")
