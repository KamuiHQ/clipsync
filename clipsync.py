#!/usr/bin/env python3
"""
ClipSync — история буфера обмена + синхронизация между Mac и Windows.

Одна программа на каждом компьютере:
  • хранит историю всего, что копируешь (текст, картинки, файлы);
  • окно истории по ⇧⌘V (Mac) / Ctrl+Shift+V (Windows) с поиском;
  • по домашнему Wi-Fi передаёт скопированное на второй компьютер,
    всё зашифровано общим кодом пары.

Запуск:
  python clipsync.py --setup [КОД]   первичная настройка + автозапуск
  python clipsync.py                 обычный запуск (значок в трее)
  python clipsync.py --uninstall     убрать автозапуск
"""
import base64
import hashlib
import io
import ipaddress
import json
import logging
import logging.handlers
import os
import re
import secrets
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path

from layout_tools import ModifierTap, LayoutRuntime, clean_bindings, native_action

MAC = sys.platform == "darwin"
WIN = sys.platform.startswith("win")
FROZEN = getattr(sys, "frozen", False)   # True, когда запущено как готовое приложение ClipSync.app / ClipSync.exe


def self_command(*args):
    """Команда, которой можно запустить эту же программу (из приложения или из скрипта)."""
    if FROZEN:
        return [sys.executable, *args]
    exe = sys.executable
    if WIN:
        w = Path(exe).with_name("pythonw.exe")
        exe = str(w) if w.exists() else exe
    return [exe, str(Path(__file__).resolve()), *args]


def resource(name):
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / name

APP_DIR = Path(os.environ.get("CLIPSYNC_HOME", Path.home() / ".clipsync"))
CONFIG_PATH = APP_DIR / "config.json"
DB_PATH = APP_DIR / "history.db"
IMG_DIR = APP_DIR / "images"
RECV_DIR = Path.home() / "Downloads" / "ClipSync"

DISCOVERY_PORT = int(os.environ.get("CLIPSYNC_DISCOVERY_PORT", 47820))
DATA_PORT = int(os.environ.get("CLIPSYNC_DATA_PORT", 47821))
UI_PORT = int(os.environ.get("CLIPSYNC_UI_PORT", 47822))
BROADCAST_ADDR = os.environ.get("CLIPSYNC_BROADCAST", "255.255.255.255")

MAX_BYTES = 100 * 1024 * 1024   # больше 100 МБ не передаём
MAX_HISTORY = 200                # сколько записей хранить (закреплённые не считаются)
POLL_SECONDS = 0.4
ANNOUNCE_SECONDS = 3
PEER_TIMEOUT = 15
MSG_TTL = 300

VERSION = "1.8.4"

DEFAULT_SETTINGS = {
    "autostart": True,
    "hotkey": ({"code": "KeyV", "mods": ["shift", "cmd"], "mac": 9, "win": 0x56, "label": "⇧⌘V"} if MAC else
               {"code": "KeyV", "mods": ["ctrl", "shift"], "mac": 9, "win": 0x56, "label": "Ctrl+Shift+V"}),
    "correct_hotkey": None, "layout_hotkey": None, "layout_sound": False, "layout_indicator": False, "extended_edit": False,
    "position": "cursor",
    "save_text": True, "save_images": True, "save_files": True,
    "max_items": 200,
    "keep_files_days": 30,           # полученные файлы, 0 — без срока
    "sync": True,
    "sync_text": True, "sync_images": True, "sync_files": True,
    "theme": "auto",
    "show_time": True, "show_source": True,
    "skip_passwords": True,
    "screenshots": True,
    "over_fullscreen": True,
    "auto_update": True,
}
# старые варианты горячей клавиши (до своей записи сочетания)
_OLD_HOTKEYS = {"shift+cmd": ["shift", "cmd"], "alt+cmd": ["alt", "cmd"], "ctrl+cmd": ["ctrl", "cmd"],
                "ctrl+shift": ["ctrl", "shift"], "ctrl+alt": ["ctrl", "alt"], "alt": ["alt"]}


def normalize_hotkey(h):
    if isinstance(h, str) and h in _OLD_HOTKEYS:
        return {"code": "KeyV", "mods": _OLD_HOTKEYS[h], "mac": 9, "win": 0x56, "label": h}
    if isinstance(h, dict) and h.get("code") and isinstance(h.get("mods"), list):
        return h
    return dict(DEFAULT_SETTINGS["hotkey"])
KIND_KEY = {"text": "text", "image": "images", "files": "files"}

log = logging.getLogger("clipsync")


# ================================================================ настройки

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def generate_code():
    s = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    return s[:4] + "-" + s[4:]


def normalize_code(code):
    return code.strip().upper().replace("-", "").replace(" ", "")


def make_fernet(code):
    from cryptography.fernet import Fernet
    raw = hashlib.pbkdf2_hmac("sha256", normalize_code(code).encode(), b"clipsync-v1", 200_000)
    return Fernet(base64.urlsafe_b64encode(raw))


def load_config():
    if CONFIG_PATH.exists():
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    return None


def save_config(cfg):
    APP_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)


def get_settings(cfg):
    s = dict(DEFAULT_SETTINGS)
    s.update((cfg or {}).get("settings") or {})
    s["hotkey"] = normalize_hotkey(s.get("hotkey"))
    return clean_bindings(s, "mac" if MAC else "win")


def update_settings(patch):
    cfg = load_config() or {}
    st = cfg.setdefault("settings", {})
    for k, v in patch.items():
        if k in DEFAULT_SETTINGS:
            st[k] = v
    save_config(cfg)
    return get_settings(cfg)


def hotkey_label(settings=None):
    s = settings or get_settings(load_config())
    return s["hotkey"].get("label") or ("⇧⌘V" if MAC else "Ctrl+Shift+V")


def setup(code_arg):
    cfg = load_config() or {}
    code_arg = (code_arg or "").strip()
    if code_arg:
        n = normalize_code(code_arg)
        if len(n) != 8:
            print("Код должен быть из 8 символов, например ABCD-2345. Запусти установку ещё раз.")
            sys.exit(1)
        cfg["code"] = n[:4] + "-" + n[4:]
    elif not cfg.get("code"):
        cfg["code"] = generate_code()
    cfg.setdefault("id", uuid.uuid4().hex)
    cfg["name"] = socket.gethostname().split(".")[0]
    save_config(cfg)
    install_autostart()
    print()
    print("=" * 46)
    print(f"  Код пары: {cfg['code']}")
    print("  Введи этот же код при установке на втором компьютере.")
    print("=" * 46)
    print()


def startup_lnk():
    return (Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu"
            / "Programs" / "Startup" / "ClipSync.lnk")


def mac_plist():
    return Path.home() / "Library" / "LaunchAgents" / "com.clipsync.agent.plist"


def install_autostart():
    if MAC:
        plist = _write_plist()
        subprocess.run(["launchctl", "unload", str(plist)], capture_output=True)
        subprocess.run(["launchctl", "load", str(plist)], capture_output=True)
    elif WIN:
        _write_lnk()
        # если уже запущен — закрываем старую копию и запускаем заново
        subprocess.run(["taskkill", "/F", "/IM", "pythonw.exe"], capture_output=True)
        time.sleep(1)
        subprocess.Popen(self_command(), cwd=str(APP_DIR), creationflags=0x00000008 | 0x00000200)


def _write_plist():
    cmd = "\n".join(f"    <string>{c}</string>" for c in self_command())
    plist = mac_plist()
    plist.parent.mkdir(parents=True, exist_ok=True)
    plist.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.clipsync.agent</string>
  <key>ProgramArguments</key>
  <array>
{cmd}
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>LimitLoadToSessionType</key><string>Aqua</string>
  <key>ProcessType</key><string>Interactive</string>
</dict>
</plist>
""", encoding="utf-8")
    return plist


def _write_lnk():
    import win32com.client  # из pywin32
    cmd = self_command()
    shell = win32com.client.Dispatch("WScript.Shell")
    lnk = shell.CreateShortCut(str(startup_lnk()))
    lnk.TargetPath = cmd[0]
    lnk.Arguments = " ".join(f'"{a}"' for a in cmd[1:])
    lnk.WorkingDirectory = str(Path(cmd[0]).parent)
    lnk.save()


def set_autostart(on):
    """Включает/выключает запуск при входе, не трогая запущенную программу."""
    if on:
        if MAC and not mac_plist().exists():
            _write_plist()
        elif WIN and not startup_lnk().exists():
            _write_lnk()
    else:
        if MAC and mac_plist().exists():
            mac_plist().unlink()
        elif WIN and startup_lnk().exists():
            startup_lnk().unlink()


def uninstall_autostart():
    if MAC:
        plist = mac_plist()
        subprocess.run(["launchctl", "unload", str(plist)], capture_output=True)
        if plist.exists():
            plist.unlink()
    elif WIN:
        if startup_lnk().exists():
            startup_lnk().unlink()
    print("Автозапуск ClipSync убран. Саму папку можно удалить:", APP_DIR)


# ================================================================ содержимое и отпечатки

def hash_text(s):
    s = s.replace("\r\n", "\n")
    return hashlib.sha256(b"text" + s.encode("utf-8")).hexdigest()


def hash_files(paths):
    return hashlib.sha256(("files\n" + "\n".join(str(p) for p in paths)).encode("utf-8")).hexdigest()


def to_png(data):
    from PIL import Image
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return data
    im = Image.open(io.BytesIO(data))
    if im.mode not in ("RGB", "RGBA", "L", "LA", "P"):
        im = im.convert("RGBA")
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


def hash_image(png):
    # по пикселям, а не по байтам: после круга через буфер Windows байты PNG могут отличаться
    from PIL import Image
    im = Image.open(io.BytesIO(png)).convert("RGB")
    return hashlib.sha256(b"image" + str(im.size).encode() + im.tobytes()).hexdigest()


IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".tif", ".tiff", ".bmp", ".heic", ".heif"}
_TEMP_MARKERS = ("/library/", "/private/var/", "/var/folders/", "/tmp/", "\\appdata\\", "\\temp\\",
                 "telegram", "screenclip")


def is_temp_image(path):
    """Картинка из временной/служебной папки программы (Telegram, «Ножницы»…) — это картинка, а не файл."""
    p = str(path).lower()
    return Path(p).suffix in IMAGE_EXT and any(m in p for m in _TEMP_MARKERS)


def load_image_file(path, limit=40 * 1024 * 1024):
    try:
        f = Path(path)
        if f.stat().st_size > limit:
            return None
        return to_png(f.read_bytes())
    except Exception:
        log.warning("не удалось открыть картинку %s", path)
        return None


def looks_like_ref(text):
    """Текст — это просто ссылка или имя файла рядом с картинкой (так кладут браузеры и мессенджеры)."""
    t = (text or "").strip()
    return bool(t) and "\n" not in t and " " not in t and (
        t.startswith(("http://", "https://", "file://")) or Path(t.lower()).suffix in IMAGE_EXT)


def item_hash(kind, data):
    if kind == "text":
        return hash_text(data)
    if kind == "image":
        return hash_image(data)
    return hash_files(data)


def pack_files(paths):
    """Упаковывает файлы/папки в zip. Возвращает (zip_bytes, имена) или None."""
    total = 0
    items = []
    for p in paths:
        p = Path(p)
        if p.is_dir():
            for f in p.rglob("*"):
                if f.is_file():
                    items.append((f, str(Path(p.name) / f.relative_to(p)).replace("\\", "/")))
                    total += f.stat().st_size
        elif p.is_file():
            items.append((p, p.name))
            total += p.stat().st_size
        if total > MAX_BYTES:
            return None
    if not items:
        return None
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        for f, arc in items:
            info = zipfile.ZipInfo(arc, date_time=(2000, 1, 1, 0, 0, 0))
            with open(f, "rb") as fh:
                zf.writestr(info, fh.read())
    return buf.getvalue(), [Path(p).name for p in paths]


def unpack_files(zbytes, names):
    stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
    dest = RECV_DIR / stamp
    i = 1
    while dest.exists():
        dest = RECV_DIR / f"{stamp}_{i}"
        i += 1
    dest.mkdir(parents=True)
    root = dest.resolve()
    with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
        for member in zf.namelist():
            target = (dest / member).resolve()
            if root not in target.parents:
                raise ValueError("подозрительный путь в архиве: " + member)
        zf.extractall(dest)
    return [str(dest / n) for n in names if (dest / n).exists()]


# ================================================================ уборка полученных файлов

RECV_NAME = re.compile(r"(\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d)(_\d+)?")


def received_folder(path):
    """Папка одной передачи (Загрузки/ClipSync/2026-12-22_17-46-00), в которой лежит файл, или None.
    Всё, что ClipSync не создавал сам, сюда не попадает — такие файлы мы не трогаем."""
    try:
        parts = Path(path).relative_to(RECV_DIR).parts
    except ValueError:
        return None
    return RECV_DIR / parts[0] if parts and RECV_NAME.fullmatch(parts[0]) else None


def received_at(folder):
    return time.mktime(time.strptime(RECV_NAME.fullmatch(folder.name).group(1), "%Y-%m-%d_%H-%M-%S"))


def last_touched(folder):
    """Когда файлы получены или в последний раз изменены."""
    times = [received_at(folder)]
    for f in folder.rglob("*"):
        try:
            if f.is_file():
                times.append(f.stat().st_mtime)
        except OSError:
            pass
    return max(times)


def to_trash(folder):
    """Только в корзину: если не вышло, файлы остаются на месте."""
    try:
        from send2trash import send2trash
        send2trash(str(folder))
        log.info("в корзину: %s", folder.name)
        return True
    except Exception as e:
        log.warning("не удалось убрать в корзину %s: %s", folder, e)
        return False


def remove_image(path):
    p = Path(path)
    p.unlink(missing_ok=True)
    p.with_name("t_" + p.stem + ".png").unlink(missing_ok=True)      # маленькая копия для списка


def clean_up(history, days):
    """Полученные файлы старше days дней — в корзину вместе с их записями; лишние превью — удалить."""
    for t in IMG_DIR.glob("t_*.png"):
        if not t.with_name(t.name[2:]).exists():
            t.unlink(missing_ok=True)
    if not days or not RECV_DIR.is_dir():
        return
    limit = time.time() - days * 86400
    for folder in list(RECV_DIR.iterdir()):
        try:
            if not folder.is_dir() or folder.is_symlink() or received_folder(folder) is None:
                continue
            uses = [it for it in history.items() if any(received_folder(f) == folder for f in it["files"])]
            if any(it["pinned"] or it["created"] > limit for it in uses) or last_touched(folder) > limit:
                continue
            if to_trash(folder):
                for it in uses:
                    history.delete(it["id"])
        except (OSError, ValueError) as e:
            log.warning("уборка, пропускаю %s: %s", folder, e)


class Cleaner:
    def __init__(self, sync):
        self.sync = sync

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        time.sleep(120)
        while True:
            try:
                clean_up(self.sync.history, int(self.sync.settings["keep_files_days"]))
            except Exception:
                log.exception("ошибка при уборке")
            time.sleep(6 * 3600)


# ================================================================ история

class History:
    def __init__(self, path=DB_PATH):
        APP_DIR.mkdir(parents=True, exist_ok=True)
        IMG_DIR.mkdir(parents=True, exist_ok=True)
        self.max_items = MAX_HISTORY
        self.db = sqlite3.connect(str(path), timeout=10, check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("""CREATE TABLE IF NOT EXISTS items(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                hash TEXT UNIQUE, kind TEXT, text TEXT, files TEXT, image TEXT,
                source TEXT, created REAL, pinned INTEGER DEFAULT 0)""")
            self.db.commit()

    def add(self, kind, data, h, source=None):
        text = files = image = None
        if kind == "text":
            text = data
        elif kind == "files":
            files = json.dumps([str(p) for p in data], ensure_ascii=False)
            text = "\n".join(Path(p).name for p in data)   # для поиска по имени
        elif kind == "image":
            img = IMG_DIR / (h[:32] + ".png")
            if not img.exists():
                img.write_bytes(data)
            image = str(img)
        with self.lock:
            self.db.execute(
                """INSERT INTO items(hash, kind, text, files, image, source, created)
                   VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(hash) DO UPDATE SET created=excluded.created, source=excluded.source,
                       files=excluded.files""",
                (h, kind, text, files, image, source, time.time()))
            self.db.commit()
        self.prune()

    def items(self):
        with self.lock:
            cur = self.db.execute(
                "SELECT id, kind, text, files, image, source, pinned, created FROM items "
                "ORDER BY pinned DESC, created DESC")
            rows = cur.fetchall()
        out = []
        for r in rows:
            out.append({"id": r[0], "kind": r[1], "text": r[2] or "",
                        "files": json.loads(r[3]) if r[3] else [],
                        "image": r[4], "source": r[5], "pinned": bool(r[6]), "created": r[7]})
        return out

    def delete(self, item_id):
        with self.lock:
            row = self.db.execute("SELECT image FROM items WHERE id=?", (item_id,)).fetchone()
            self.db.execute("DELETE FROM items WHERE id=?", (item_id,))
            self.db.commit()
        if row and row[0]:
            remove_image(row[0])

    def toggle_pin(self, item_id):
        with self.lock:
            self.db.execute("UPDATE items SET pinned = 1 - pinned WHERE id=?", (item_id,))
            self.db.commit()

    def get(self, item_id):
        for it in self.items():
            if it["id"] == item_id:
                return it
        return None

    def clear(self):
        with self.lock:
            rows = self.db.execute("SELECT image FROM items WHERE pinned=0").fetchall()
            self.db.execute("DELETE FROM items WHERE pinned=0")
            self.db.commit()
        for (img,) in rows:
            if img:
                remove_image(img)

    def prune(self):
        with self.lock:
            rows = self.db.execute(
                "SELECT id, image, files FROM items WHERE pinned=0 ORDER BY created DESC LIMIT -1 OFFSET ?",
                (int(self.max_items),)).fetchall()
            for item_id, _, _ in rows:
                self.db.execute("DELETE FROM items WHERE id=?", (item_id,))
            self.db.commit()
        for _, img, _ in rows:
            if img:
                remove_image(img)
        self._trash_received([f for r in rows if r[2] for f in json.loads(r[2])])

    def _trash_received(self, files):
        """Запись вышла за лимит — её полученные файлы больше не нужны."""
        folders = {received_folder(f) for f in files} - {None}
        if not folders:
            return
        used = {received_folder(f) for it in self.items() for f in it["files"]}
        for folder in folders - used:
            # файл правили после получения — значит, с ним работают; он уйдёт позже, по сроку
            if folder.is_dir() and last_touched(folder) < received_at(folder) + 300:
                to_trash(folder)


# ================================================================ буфер обмена: Mac

class MacClipboard:
    SKIP_TYPES = {"org.nspasteboard.ConcealedType", "org.nspasteboard.TransientType",
                  "com.agilebits.onepassword"}

    def __init__(self):
        from AppKit import NSPasteboard
        self.pb = NSPasteboard.generalPasteboard()

    def change_id(self):
        return int(self.pb.changeCount())

    def read(self, skip_secret=True):
        from AppKit import (NSPasteboardTypePNG, NSPasteboardTypeString,
                            NSPasteboardTypeTIFF, NSPasteboardURLReadingFileURLsOnlyKey)
        from Foundation import NSURL
        types = set(str(t) for t in (self.pb.types() or []))
        if skip_secret and types & self.SKIP_TYPES:
            return None   # пароли из менеджеров паролей не сохраняем
        urls = self.pb.readObjectsForClasses_options_([NSURL], {NSPasteboardURLReadingFileURLsOnlyKey: True})
        paths = [str(u.path()) for u in (urls or []) if u.path()]
        img = None
        for t in (NSPasteboardTypePNG, NSPasteboardTypeTIFF, "public.jpeg"):
            d = self.pb.dataForType_(t)
            if d:
                try:
                    img = to_png(bytes(d))
                    break
                except Exception:
                    log.warning("не удалось прочитать картинку типа %s", t)
        if paths:
            if len(paths) == 1 and is_temp_image(paths[0]):      # картинка из Telegram и т.п.
                data = img or load_image_file(paths[0])
                if data:
                    return "image", data
            return "files", paths
        s = self.pb.stringForType_(NSPasteboardTypeString)
        if img and (not s or looks_like_ref(str(s))):
            return "image", img
        if s:
            return "text", str(s)
        if img:
            return "image", img
        return None

    def write(self, kind, data):
        from AppKit import NSImage, NSPasteboardTypePNG, NSPasteboardTypeString, NSPasteboardTypeTIFF
        from Foundation import NSData, NSURL
        self.pb.clearContents()
        if kind == "text":
            self.pb.setString_forType_(data, NSPasteboardTypeString)
        elif kind == "image":
            nsdata = NSData.dataWithBytes_length_(data, len(data))
            self.pb.setData_forType_(nsdata, NSPasteboardTypePNG)
            img = NSImage.alloc().initWithData_(nsdata)
            if img is not None:
                self.pb.setData_forType_(img.TIFFRepresentation(), NSPasteboardTypeTIFF)
        elif kind == "files":
            self.pb.writeObjects_([NSURL.fileURLWithPath_(p) for p in data])


# ================================================================ буфер обмена: Windows

class WinClipboard:
    def __init__(self):
        import ctypes
        import win32clipboard
        import win32con
        self.cb = win32clipboard
        self.con = win32con
        self.user32 = ctypes.windll.user32
        self.skip_fmt = win32clipboard.RegisterClipboardFormat("ExcludeClipboardContentFromMonitorProcessing")

    def change_id(self):
        return int(self.user32.GetClipboardSequenceNumber())

    def _open(self):
        for _ in range(20):
            try:
                self.cb.OpenClipboard()
                return True
            except Exception:
                time.sleep(0.05)
        return False

    def read(self, skip_secret=True):
        if not self._open():
            return None
        files, text, has_image = [], None, False
        try:
            if skip_secret and self.cb.IsClipboardFormatAvailable(self.skip_fmt):
                return None   # менеджеры паролей просят не сохранять
            if self.cb.IsClipboardFormatAvailable(self.con.CF_HDROP):
                files = list(self.cb.GetClipboardData(self.con.CF_HDROP))
            if self.cb.IsClipboardFormatAvailable(self.con.CF_UNICODETEXT):
                text = self.cb.GetClipboardData(self.con.CF_UNICODETEXT)
            has_image = (self.cb.IsClipboardFormatAvailable(self.con.CF_DIB)
                         or self.cb.IsClipboardFormatAvailable(17))  # CF_DIBV5
        finally:
            self.cb.CloseClipboard()
        if files:
            if len(files) == 1 and is_temp_image(files[0]):      # «Ножницы», Telegram и т.п.
                data = (self._grab_image() if has_image else None) or load_image_file(files[0])
                if data:
                    return "image", data
            return "files", files
        if has_image and (not text or looks_like_ref(text)):
            data = self._grab_image()
            if data:
                return "image", data
        if text:
            return "text", text
        if has_image:
            data = self._grab_image()
            if data:
                return "image", data
        return None

    def _grab_image(self):
        try:
            from PIL import Image, ImageGrab
            im = ImageGrab.grabclipboard()
            if isinstance(im, Image.Image):
                out = io.BytesIO()
                im.save(out, "PNG")
                return out.getvalue()
        except Exception:
            log.exception("не удалось прочитать картинку из буфера")
        return None

    def write(self, kind, data):
        payload = fmt = None
        if kind == "image":
            from PIL import Image
            im = Image.open(io.BytesIO(data)).convert("RGB")
            out = io.BytesIO()
            im.save(out, "BMP")
            payload, fmt = out.getvalue()[14:], self.con.CF_DIB
        elif kind == "files":
            header = struct.pack("<IiiII", 20, 0, 0, 0, 1)   # DROPFILES, юникод
            payload = header + ("\0".join(data) + "\0\0").encode("utf-16-le")
            fmt = self.con.CF_HDROP
        if not self._open():
            raise RuntimeError("буфер обмена занят другой программой")
        try:
            self.cb.EmptyClipboard()
            if kind == "text":
                self.cb.SetClipboardText(data.replace("\r\n", "\n").replace("\n", "\r\n"),
                                         self.con.CF_UNICODETEXT)
            else:
                self.cb.SetClipboardData(fmt, payload)
        finally:
            self.cb.CloseClipboard()


class FakeClipboard:
    """Для проверки на Linux."""
    def __init__(self):
        self.n = 0
        self.item = None
        self.lock = threading.Lock()

    def change_id(self):
        return self.n

    def read(self, skip_secret=True):
        return self.item

    def write(self, kind, data):
        with self.lock:
            self.item = (kind, data)
            self.n += 1


def make_clipboard():
    if MAC:
        return MacClipboard()
    if WIN:
        return WinClipboard()
    return FakeClipboard()


# ================================================================ скриншоты

def screenshot_dirs():
    """Папки, куда система сохраняет скриншоты."""
    dirs = []
    if MAC:
        try:
            r = subprocess.run(["defaults", "read", "com.apple.screencapture", "location"],
                               capture_output=True, text=True, timeout=3)
            if r.returncode == 0 and r.stdout.strip():
                dirs.append(Path(os.path.expanduser(r.stdout.strip())))
        except Exception:
            pass
        dirs.append(Path.home() / "Desktop")
    elif WIN:
        home = Path.home()
        for base in (home / "Pictures", home / "OneDrive" / "Pictures", home / "OneDrive" / "Изображения",
                     home / "Изображения"):
            for name in ("Screenshots", "Снимки экрана"):
                dirs.append(base / name)
    seen, out = set(), []
    for d in dirs:
        if d.is_dir() and str(d) not in seen:
            seen.add(str(d))
            out.append(d)
    return out


def is_screenshot_name(name):
    n = name.lower()
    if Path(n).suffix not in (".png", ".jpg", ".jpeg"):
        return False
    if WIN:
        return True   # в папке «Снимки экрана» лежат только скриншоты
    return any(k in n for k in ("снимок экрана", "screenshot", "screen shot", "bildschirmfoto", "capture d"))


class ScreenshotWatcher:
    """Новый скриншот → сразу в буфер обмена (а значит в историю и на второй компьютер)."""

    def __init__(self, sync):
        self.sync = sync
        self.started = time.time()
        self.seen = set()

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        dirs, dirs_at = [], 0
        while True:
            time.sleep(1.5)
            try:
                if not self.sync.settings.get("screenshots", True):
                    continue
                if time.time() - dirs_at > 60:
                    dirs, dirs_at = screenshot_dirs(), time.time()
                for d in dirs:
                    for f in d.iterdir():
                        if f in self.seen or not is_screenshot_name(f.name):
                            continue
                        try:
                            st = f.stat()
                        except OSError:
                            continue
                        if st.st_mtime < self.started:
                            self.seen.add(f)
                            continue
                        if time.time() - st.st_mtime < 1.0:
                            continue      # файл ещё дописывается
                        self.seen.add(f)
                        data = load_image_file(f)
                        if data:
                            log.info("новый скриншот: %s", f.name)
                            self.sync.clip.write("image", data)
            except Exception:
                log.exception("ошибка при поиске скриншотов")


# ================================================================ синхронизация

def recv_exact(sock, n):
    chunks = []
    while n:
        c = sock.recv(min(n, 1 << 20))
        if not c:
            raise ConnectionError("соединение оборвалось")
        chunks.append(c)
        n -= len(c)
    return b"".join(chunks)


# ================================================================ сеть: мимо VPN, прямо в домашний Wi-Fi

TUNNEL_WORDS = ("tun", "tap", "ppp", "wireguard", "wintun", "vpn", "ipsec", "tailscale", "zerotier", "nordlynx",
                "amnezia", "warp", "outline", "xray", "v2ray", "sing-box", "hiddify", "happ", "clash", "mihomo", "meta")


class Lan:
    """Сетевое подключение с адресом IPv4: имя, номер в системе, адрес и подсеть."""
    def __init__(self, name, index, ip, prefix):
        self.name, self.index, self.ip = name, index, ip
        self.net = ipaddress.ip_network("%s/%d" % (ip, prefix), strict=False)

    def __str__(self):
        return "%s %s/%d" % (self.name, self.ip, self.net.prefixlen)


_nets = (0.0, [], [])


def networks():
    """(домашние сети, имена включённых VPN-туннелей). Обновляем не чаще раза в 3 с."""
    global _nets
    if time.time() - _nets[0] < 3:
        return _nets[1], _nets[2]
    lans, tunnels = [], []
    try:
        import ifaddr
        for ad in ifaddr.get_adapters():
            for a in ad.ips:
                if not isinstance(a.ip, str):
                    continue                     # IPv6 не используем
                ip = ipaddress.ip_address(a.ip)
                if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
                    continue
                title = ad.nice_name if WIN else ad.name
                if a.network_prefix >= 30 or any(w in title.lower() for w in TUNNEL_WORDS):
                    tunnels.append(title)
                elif ip.is_private:
                    lans.append(Lan(title, ad.index, a.ip, a.network_prefix))
    except Exception:
        log.exception("не удалось узнать список сетей")
    if [str(x) for x in lans] != [str(x) for x in _nets[1]] or tunnels != _nets[2]:
        log.info("сети: %s; VPN: %s", ", ".join(map(str, lans)) or "нет", ", ".join(tunnels) or "нет")
    _nets = (time.time(), lans, tunnels)
    return lans, tunnels


def share_port(s):
    """Один порт слушают несколько наших сокетов: общий и отдельные для каждой домашней сети."""
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except OSError:
            pass


def lan_socket(lan, kind, port=0):
    """Сокет, привязанный к конкретной сетевой карте: система не уведёт его в туннель VPN."""
    s = socket.socket(socket.AF_INET, kind)
    try:
        if port:
            share_port(s)
        if MAC:
            s.setsockopt(socket.IPPROTO_IP, 25, lan.index)                          # IP_BOUND_IF
        elif WIN:
            s.setsockopt(socket.IPPROTO_IP, 31, struct.pack(">I", lan.index))       # IP_UNICAST_IF
        else:
            s.setsockopt(socket.SOL_SOCKET, 25, lan.name.encode() + b"\0")          # SO_BINDTODEVICE
        s.bind((lan.ip, port))
    except OSError:
        s.close()
        raise
    return s


def dial(ips, port):
    """Соединяемся со вторым компьютером: сначала напрямую через домашнюю сеть, потом — как решит система."""
    lans, _ = networks()
    error = None
    for ip in ips:
        for lan in lans:
            if ipaddress.ip_address(ip) not in lan.net:
                continue
            s = None
            try:
                s = lan_socket(lan, socket.SOCK_STREAM)
                s.settimeout(5)
                s.connect((ip, port))
                return s
            except OSError as e:
                error = e
                if s:
                    s.close()
    for ip in ips:
        try:
            return socket.create_connection((ip, port), timeout=5)
        except OSError as e:
            error = error or e
    raise error or OSError("нет адреса второго компьютера")


class Sync:
    def __init__(self, cfg, clip, history=None, data_port=DATA_PORT):
        self.cfg = cfg
        self.fernet = make_fernet(cfg["code"])
        self.id = cfg["id"]
        self.name = cfg.get("name") or socket.gethostname()
        self.clip = clip
        self.history = history
        self.data_port = data_port
        self.peers = {}
        self.known_file = APP_DIR / "peers.json"      # последние адреса второго компа: стучимся и напрямую
        try:
            self.known = json.loads(self.known_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.known = {}
        self.paused = False
        self.last_hash = None
        self.lock = threading.Lock()
        self.on_status = None
        self._last_status = None
        self._cfg_mtime = None
        self.settings = get_settings(cfg)
        self._apply_settings()

    # --- настройки (их меняет окно настроек, мы перечитываем файл)
    def _apply_settings(self):
        self.paused = not self.settings["sync"]
        if self.history:
            self.history.max_items = int(self.settings["max_items"])

    def reload_config(self, force=False):
        try:
            m = CONFIG_PATH.stat().st_mtime
        except OSError:
            return
        if not force and m == self._cfg_mtime:
            return
        self._cfg_mtime = m
        cfg = load_config()
        if not cfg:
            return
        if cfg.get("code") and cfg["code"] != self.cfg.get("code"):
            self.fernet = make_fernet(cfg["code"])
            self.peers = {}
            log.info("код пары изменён")
        self.cfg = cfg
        self.name = cfg.get("name") or self.name
        self.settings = get_settings(cfg)
        self._apply_settings()
        if self.history:
            self.history.prune()
        self._notify()

    def write_status(self):
        live = self.live_peers()
        st = {"online": bool(live), "paused": self.paused, "vpn": bool(networks()[1]), "peers": [p["name"] for p in live],
              "label": ", ".join(p["name"] for p in live), "time": time.time()}
        try:
            tmp = APP_DIR / "status.tmp"
            tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, APP_DIR / "status.json")
        except OSError:
            pass

    # --- статус
    def live_peers(self):
        now = time.time()
        return [p for p in self.peers.values() if now - p["seen"] < PEER_TIMEOUT]

    def status_text(self):
        if self.paused:
            return "Синхронизация на паузе"
        live = self.live_peers()
        if live:
            return "Подключено: " + ", ".join(p["name"] for p in live)
        return "Ищу второй компьютер…"

    def _notify(self):
        self.write_status()
        st = (self.status_text(), self.paused)
        if st != self._last_status:
            self._last_status = st
            log.info(st[0])
            if self.on_status:
                try:
                    self.on_status()
                except Exception:
                    log.exception("ошибка обновления значка")

    # --- запуск
    def start(self, discovery=True):
        fns = [self._server, self._monitor]
        if discovery:
            fns += [self._announce, self._listen]
        for fn in fns:
            threading.Thread(target=self._guard, args=(fn,), daemon=True).start()

    def _guard(self, fn):
        while True:
            try:
                fn()
            except Exception:
                log.exception("сбой в %s, перезапуск через 3 с", fn.__name__)
                time.sleep(3)

    # --- поиск второго компьютера
    def _announce(self):
        while True:
            self._announce_once()
            self.reload_config()
            self._notify()
            time.sleep(ANNOUNCE_SECONDS)

    def _announce_once(self):
        lans, _ = networks()
        msg = json.dumps({"id": self.id, "name": self.name, "port": self.data_port,
                          "ips": [x.ip for x in lans]}).encode()
        token = self.fernet.encrypt(msg)
        known = {ip for ips in list(self.known.values()) for ip in ips}
        # через каждую домашнюю сеть отдельно, в обход VPN: всем в подсети и лично второму компу
        for lan in lans:
            try:
                s = lan_socket(lan, socket.SOCK_DGRAM)
            except OSError as e:
                log.debug("сеть %s недоступна: %s", lan, e)
                continue
            with s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                near = [ip for ip in known if ipaddress.ip_address(ip) in lan.net]
                for ip in [str(lan.net.broadcast_address), BROADCAST_ADDR, *near]:
                    self._say_hello(s, token, ip)
        # и обычным путём, как решит система
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            for ip in [BROADCAST_ADDR, *known]:
                self._say_hello(s, token, ip)

    @staticmethod
    def _say_hello(s, token, ip):
        try:
            s.sendto(token, (ip, DISCOVERY_PORT))
        except OSError as e:
            log.debug("объявление на %s не ушло: %s", ip, e)

    def _listen(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        s.bind(("", DISCOVERY_PORT))
        try:
            while True:
                data, (ip, _) = s.recvfrom(4096)
                try:
                    info = json.loads(self.fernet.decrypt(data, ttl=MSG_TTL))
                except Exception:
                    continue
                if info.get("id") == self.id:
                    continue
                self.add_peer(info["id"], ip, int(info["port"]), info.get("name", ip), info.get("ips"))
        finally:
            s.close()

    def add_peer(self, pid, ip, port, name, ips=None):
        # адреса из домашней сети — первыми: адрес отправителя мог подмениться туннелем
        ips = [str(ipaddress.IPv4Address(x)) for x in dict.fromkeys([ip, *(ips or [])])][:8]
        lans, _ = networks()
        ips.sort(key=lambda x: not any(ipaddress.ip_address(x) in lan.net for lan in lans))
        self.peers[pid] = {"ips": ips, "port": port, "name": name, "seen": time.time()}
        if self.known.get(pid) != ips:
            self.known = {pid: ips, **{k: v for k, v in self.known.items() if k != pid}}
            self.known = dict(list(self.known.items())[:4])
            log.info("второй компьютер %s: %s", name, ", ".join(ips))
            try:
                self.known_file.write_text(json.dumps(self.known), encoding="utf-8")
            except OSError:
                pass
        self._notify()

    # --- приём
    def _server(self):
        """Общий приём плюс по отдельному сокету на каждую домашнюю сеть:
        ответы с такого сокета тоже идут мимо VPN."""
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        share_port(srv)
        srv.bind(("", self.data_port))
        srv.listen(5)
        srv.settimeout(3)
        active = {}
        while True:
            for lan in networks()[0]:
                key = (lan.ip, lan.index)
                if key not in active or not active[key].is_alive():
                    active[key] = threading.Thread(target=self._serve_lan, args=(lan,), daemon=True)
                    active[key].start()
            self._accept(srv)

    def _serve_lan(self, lan):
        try:
            with lan_socket(lan, socket.SOCK_STREAM, self.data_port) as srv:
                srv.listen(5)
                srv.settimeout(3)
                while any((x.ip, x.index) == (lan.ip, lan.index) for x in networks()[0]):
                    self._accept(srv)
        except OSError as e:
            log.warning("не удалось слушать в сети %s: %s", lan, e)
            time.sleep(60)          # не повторяем каждые 3 секунды, общий приём всё равно работает

    def _accept(self, srv):
        try:
            conn, addr = srv.accept()
        except socket.timeout:
            return
        threading.Thread(target=self._handle, args=(conn, addr), daemon=True).start()

    def _handle(self, conn, addr):
        try:
            conn.settimeout(120)
            (size,) = struct.unpack(">Q", recv_exact(conn, 8))
            if size > MAX_BYTES * 2:
                return
            token = recv_exact(conn, size)
            try:
                raw = self.fernet.decrypt(token, ttl=MSG_TTL)
            except Exception:
                log.warning("отклонены данные от %s: другой код пары", addr[0])
                return
            self.apply(raw)
        except Exception:
            log.exception("не удалось принять данные от %s", addr[0])
        finally:
            conn.close()

    def apply(self, raw):
        head, body = raw.split(b"\n", 1)
        header = json.loads(head)
        kind = header["kind"]
        if self.paused or kind not in KIND_KEY or not self.settings["sync_" + KIND_KEY[kind]]:
            return
        if kind == "text":
            data = body.decode("utf-8")
        elif kind == "image":
            data = body
        elif kind == "files":
            data = unpack_files(body, header["names"])
            if not data:
                return
        else:
            return
        h = item_hash(kind, data)
        with self.lock:
            self.last_hash = h
            self.clip.write(kind, data)
        if self.history and self.settings["save_" + KIND_KEY[kind]]:
            self.history.add(kind, data, h, source=header.get("from"))
        log.info("получено от %s: %s", header.get("from", "?"), kind)

    # --- отправка
    def _monitor(self):
        last_id = self.clip.change_id()
        while True:
            time.sleep(POLL_SECONDS)
            cid = self.clip.change_id()
            if cid == last_id:
                continue
            last_id = cid
            try:
                self.on_local_change()
            except Exception:
                log.exception("не удалось прочитать буфер")

    def on_local_change(self):
        item = self.clip.read(skip_secret=self.settings["skip_passwords"])
        if not item:
            return
        kind, data = item
        h = item_hash(kind, data)
        with self.lock:
            if h == self.last_hash:
                return   # это мы сами только что положили — не гоняем по кругу
        log.info("скопировано: %s%s", kind,
                 " %d КБ" % (len(data) // 1024) if kind == "image" else "")
        with self.lock:
            self.last_hash = h
        if self.history and self.settings["save_" + KIND_KEY[kind]]:
            self.history.add(kind, data, h, source=None)
        if self.paused or not self.settings["sync_" + KIND_KEY[kind]]:
            return
        peers = self.live_peers()
        if not peers:
            return
        header = {"kind": kind, "from": self.name}
        if kind == "text":
            body = data.encode("utf-8")
        elif kind == "image":
            body = data
        else:
            packed = pack_files(data)
            if packed is None:
                log.info("файлы не отправлены: больше %d МБ", MAX_BYTES // (1024 * 1024))
                return
            body, header["names"] = packed
        if len(body) > MAX_BYTES:
            log.info("слишком большое содержимое, не отправляю")
            return
        token = self.fernet.encrypt(json.dumps(header).encode() + b"\n" + body)
        for p in peers:
            threading.Thread(target=self._send, args=(p, token, kind), daemon=True).start()

    def _send(self, peer, token, kind):
        try:
            with dial(peer["ips"], peer["port"]) as s:
                s.settimeout(120)
                s.sendall(struct.pack(">Q", len(token)) + token)
            log.info("отправлено на %s: %s", peer["name"], kind)
        except Exception as e:
            log.warning("не удалось отправить на %s: %s", peer["name"], e)


# ================================================================ окно истории и настроек

WIN_W = 480
WIN_H = 560


ACCESS_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"


def access_ok():
    """Mac: есть ли у ClipSync «Универсальный доступ» (без него не работает горячая клавиша)."""
    if not MAC:
        return True
    try:
        import ctypes
        lib = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        lib.AXIsProcessTrusted.restype = ctypes.c_bool
        return bool(lib.AXIsProcessTrusted())
    except Exception:
        return True


def open_access_settings():
    if MAC:
        subprocess.Popen(["open", ACCESS_URL])


def read_status():
    try:
        st = json.loads((APP_DIR / "status.json").read_text(encoding="utf-8"))
        if time.time() - st.get("time", 0) < 12:
            return st
    except Exception:
        pass
    return {"online": False, "paused": False, "peers": [], "label": ""}


def thumb_url(path):
    """Маленькая копия картинки для списка (кешируется на диске)."""
    import base64 as b64
    from PIL import Image
    p = Path(path)
    t = p.with_name("t_" + p.stem + ".png")
    if not t.exists():
        im = Image.open(p)
        im.thumbnail((400, 92))
        im.save(t, "PNG")
    return "data:image/png;base64," + b64.b64encode(t.read_bytes()).decode()


class UIController:
    """Вся логика окна. Само окно (pywebview) подключается через self.window."""

    def __init__(self, clip=None, history=None):
        self.history = history or History()
        self.clip = clip or make_clipboard()
        self.window = None
        self.visible = False
        self.shown_at = 0
        self.prev_app = None
        self.cfg = load_config() or {}
        self.settings = get_settings(self.cfg)
        self.history.max_items = int(self.settings["max_items"])
        self.recording = False
        self.tap = ModifierTap()
        self.layout = LayoutRuntime(lambda: self.settings, "mac" if MAC else "win")
        self.nswin = None
        self.panel = None

    # ---------- данные для страницы
    def items_json(self):
        out = []
        for it in self.history.items():
            d = {"id": it["id"], "kind": it["kind"], "text": it["text"], "source": it["source"],
                 "pinned": it["pinned"], "created": it["created"]}
            if it["kind"] == "image":
                try:
                    d["thumb"] = thumb_url(it["image"])
                except Exception:
                    log.exception("не удалось сделать превью %s", it["image"])
                    d["thumb"] = ""
            elif it["kind"] == "files":
                d["names"] = [Path(f).name for f in it["files"]]
                d["folder"] = any(Path(f).is_dir() for f in it["files"])
            out.append(d)
        return out

    def state(self, view="history"):
        self.cfg = load_config() or {}
        self.settings = get_settings(self.cfg)
        return {
            "view": view,
            "os": "mac" if MAC else "win",
            "vibrant": MAC,
            "solid": WIN,
            "items": self.items_json(),
            "settings": self.settings,
            "status": dict(read_status(), access=access_ok(), correction=self.layout.result, **update_status()),
            "info": {"code": self.cfg.get("code", ""), "name": self.cfg.get("name", ""), "version": VERSION},
        }

    # ---------- действия со страницы
    def choose(self, item_id, paste=False):
        it = self.history.get(item_id)
        if not it:
            return False
        try:
            if it["kind"] == "text":
                self.clip.write("text", it["text"])
            elif it["kind"] == "image":
                self.clip.write("image", Path(it["image"]).read_bytes())
            else:
                paths = [p for p in it["files"] if Path(p).exists()]
                if not paths:
                    return False
                self.clip.write("files", paths)
        except Exception:
            log.exception("не удалось скопировать запись")
            return False
        # только кладём в буфер и возвращаем фокус туда, где была; вставляет пользователь сам (⌘V / Ctrl+V)
        self.hide()
        if self.panel is None:
            self.restore_prev()
        return True

    def pin(self, item_id):
        self.history.toggle_pin(item_id)
        return True

    def delete(self, item_id):
        self.history.delete(item_id)
        return True

    def clear_history(self):
        self.history.clear()
        return self.items_json()

    def save_settings(self, patch):
        patch = {k: v for k, v in (patch or {}).items() if k in DEFAULT_SETTINGS}
        if "hotkey" in patch:
            patch["hotkey"] = normalize_hotkey(patch["hotkey"])
        self.settings = update_settings(patch)
        if "autostart" in patch:
            try:
                set_autostart(bool(patch["autostart"]))
            except Exception:
                log.exception("не удалось поменять автозапуск")
        if "max_items" in patch:
            self.history.max_items = int(self.settings["max_items"])
            self.history.prune()
        return self.settings

    def set_code(self, code):
        n = normalize_code(code or "")
        if len(n) != 8 or any(c not in CODE_ALPHABET for c in n):
            return {"ok": False, "error": "Код — 8 букв и цифр, например ABCD-2345"}
        cfg = load_config() or {}
        cfg["code"] = n[:4] + "-" + n[4:]
        save_config(cfg)
        return {"ok": True, "code": cfg["code"]}

    def set_name(self, name):
        name = (name or "").strip()[:24]
        if name:
            cfg = load_config() or {}
            cfg["name"] = name
            save_config(cfg)
        return True

    def blurred(self):
        # клик мимо окна — прячем (как Maccy)
        if self.visible and time.time() - self.shown_at > 0.4:
            self.hide()

    # ---------- показ / скрытие
    def toggle(self, view="history"):
        if self.visible and view == "history":
            self.hide()
        else:
            self.show(view)

    def show(self, view="history"):
        if not self.window:
            return
        self.remember_prev()
        if not (MAC and self.nswin is not None) and not WIN:
            x, y = self.position()
            try:
                self.window.move(x, y)
            except Exception:
                log.exception("не удалось сдвинуть окно")
        self.shown_at = time.time()
        self.visible = True
        log.info("показ окна: %s", view)
        state = json.dumps(self.state(view), ensure_ascii=False)
        if MAC and self.panel is not None:
            # плавающая панель: сначала показываем (невидимое окно macOS «усыпляет»), потом отдаём данные
            from PyObjCTools import AppHelper
            AppHelper.callAfter(self._mac_place)
            self._push_state(state, delay=0.05)
            return
        if MAC and self.nswin is not None:
            from PyObjCTools import AppHelper
            AppHelper.callAfter(self._mac_place)      # ставим до показа, чтобы окно не «прыгало»
        if WIN:
            self._win_place(reveal=False)             # тоже до показа: двигаем ещё скрытое окно
        self.window.show()
        if MAC and self.nswin is not None:
            from PyObjCTools import AppHelper
            AppHelper.callAfter(self._mac_place)
        if WIN:
            self._win_place()
            # Windows может сдвинуть окно уже после показа — ставим к курсору ещё раз
            threading.Thread(target=self._win_place_later, daemon=True).start()
        self._push_state(state)
        self.activate()

    def _win_place_later(self):
        for delay in (0.08, 0.25):
            time.sleep(delay)
            if self.visible:
                self._win_place()

    def _push_state(self, state, delay=0.0):
        """Отдаём данные странице в отдельном потоке: если движок задумается, ничего не зависнет."""
        def run():
            if delay:
                time.sleep(delay)
            t = time.time()
            try:
                self.window.evaluate_js("window.app.open(%s)" % state)
                log.info("окно получило данные за %.2f с", time.time() - t)
            except Exception:
                log.exception("не удалось передать данные окну")
        threading.Thread(target=run, daemon=True).start()

    def _mac_place(self):
        """Mac: ставим окно у курсора (или по центру) и показываем поверх всего,
        в том числе поверх программ во весь экран."""
        try:
            from AppKit import NSEvent, NSMakeRect, NSPointInRect, NSScreen
            win = self.nswin
            loc = NSEvent.mouseLocation()
            screens = list(NSScreen.screens())
            scr = next((sc for sc in screens if NSPointInRect(loc, sc.frame())), None) or NSScreen.mainScreen()
            vf = scr.visibleFrame()
            w, h = 480.0, 560.0
            left, right = vf.origin.x, vf.origin.x + vf.size.width
            bottom, top_edge = vf.origin.y, vf.origin.y + vf.size.height
            if self.settings.get("position") == "center":
                x = left + (vf.size.width - w) / 2
                top = top_edge - vf.size.height * 0.15
            else:
                x, top = loc.x + 2, loc.y - 2            # левый верхний угол — у курсора
            x = max(left + 6, min(x, right - w - 6))
            top = min(top, top_edge - 6)
            top = max(top, bottom + h + 6)
            win.setFrame_display_(NSMakeRect(x, top - h, w, h), True)
            win.setCollectionBehavior_((1 << 0) | (1 << 6) | (1 << 8))   # все рабочие столы, поверх полноэкранных
            win.setLevel_(101)                                          # уровень всплывающего меню
            win.setAlphaValue_(1.0)
            win.orderFrontRegardless()
            win.makeKeyWindow()
            wv = find_webview(win.contentView())
            if wv is not None:
                win.makeFirstResponder_(wv)       # чтобы сразу можно было печатать в поиске
            f = win.frame()
            log.info("окно: курсор=%d,%d экран=%dx%d+%d+%d → x=%d y=%d w=%d h=%d видно=%s ключевое=%s webview=%s",
                     loc.x, loc.y, vf.size.width, vf.size.height, vf.origin.x, vf.origin.y,
                     f.origin.x, f.origin.y, f.size.width, f.size.height, bool(win.isVisible()),
                     bool(win.isKeyWindow()), "да" if wv is not None else "нет")
            if os.environ.get("CLIPSYNC_DEBUG") and wv is not None:
                self._mac_snapshot(wv)
        except Exception:
            log.exception("не удалось поставить окно")

    def _mac_snapshot(self, wv):
        """Для проверки в сборке: снимок содержимого окна (без разрешения на запись экрана)."""
        from AppKit import NSBitmapImageRep

        def done(image, error):
            try:
                if image is None:
                    log.info("снимок окна: пусто (%s)", error)
                    return
                rep_ = NSBitmapImageRep.imageRepWithData_(image.TIFFRepresentation())
                data = rep_.representationUsingType_properties_(4, None)   # PNG
                n = len(list(APP_DIR.glob("snapshot-*.png")))
                data.writeToFile_atomically_(str(APP_DIR / f"snapshot-{n}.png"), True)
                log.info("снимок окна сохранён")
            except Exception:
                log.exception("снимок окна не удался")
        wv.takeSnapshotWithConfiguration_completionHandler_(None, done)

    def _win_place(self, reveal=True):
        """Windows: ставим окно в физических пикселях экрана — так не мешает масштаб 125/150%.
        reveal=False — только передвинуть скрытое окно, не показывая и не забирая фокус."""
        try:
            import ctypes
            import ctypes.wintypes as wt
            u = ctypes.windll.user32
            hwnd = self._win_hwnd()
            pt = wt.POINT()
            if getattr(self, "_cursor", None) and time.time() - self.shown_at < 1:
                pt.x, pt.y = self._cursor
            else:
                u.GetCursorPos(ctypes.byref(pt))
                self._cursor = (pt.x, pt.y)

            class MONITORINFO(ctypes.Structure):
                _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            u.GetMonitorInfoW(u.MonitorFromPoint(pt, 2), ctypes.byref(mi))
            u.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
            rc = wt.RECT()
            u.GetWindowRect(wt.HWND(hwnd), ctypes.byref(rc))
            w, h = rc.right - rc.left, rc.bottom - rc.top
            wa = mi.rcWork
            if self.settings.get("position") == "center":
                x = wa.left + (wa.right - wa.left - w) // 2
                y = wa.top + int((wa.bottom - wa.top) * 0.18)
            else:
                x, y = pt.x + 2, pt.y + 2
            x = max(wa.left + 6, min(x, wa.right - w - 6))
            y = max(wa.top + 6, min(y, wa.bottom - h - 6))
            # типы аргументов обязательны: на 64-битной Windows иначе HWND_TOPMOST (-1) передаётся неверно
            u.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
            u.SetWindowPos.restype = wt.BOOL
            flags = 0x0001 | (0x0040 if reveal else 0x0010)   # NOSIZE + SHOWWINDOW либо NOACTIVATE
            ok = u.SetWindowPos(wt.HWND(hwnd), wt.HWND(-1), int(x), int(y), 0, 0, flags)
            if not getattr(self, "_placed_logged", False):
                self._placed_logged = True
                after = wt.RECT()
                u.GetWindowRect(wt.HWND(hwnd), ctypes.byref(after))
                log.info("окно: курсор=%s,%s → %s,%s размер=%sx%s ok=%s стало=%s,%s", pt.x, pt.y, x, y, w, h, ok,
                         after.left, after.top)
        except Exception:
            log.exception("не удалось поставить окно")

    def hide(self):
        if not self.visible:
            return
        self.visible = False
        if MAC and self.panel is not None:
            from PyObjCTools import AppHelper
            AppHelper.callAfter(self.panel.orderOut_, None)
            return
        if self.window:
            self.window.hide()

    # ---------- платформенные мелочи
    def remember_prev(self):
        self._cursor = None
        try:
            if MAC:
                from AppKit import NSWorkspace
                app = NSWorkspace.sharedWorkspace().frontmostApplication()
                if app and app.processIdentifier() != os.getpid():
                    self.prev_app = app
            elif WIN:
                import ctypes
                import ctypes.wintypes as wt
                ctypes.windll.user32.GetForegroundWindow.restype = wt.HWND
                self.prev_app = ctypes.windll.user32.GetForegroundWindow()
        except Exception:
            pass

    def restore_prev(self):
        try:
            if MAC and self.prev_app is not None:
                self.prev_app.activateWithOptions_(1 << 1)
            elif WIN and self.prev_app:
                import ctypes
                import ctypes.wintypes as wt
                ctypes.windll.user32.SetForegroundWindow.argtypes = [wt.HWND]
                ctypes.windll.user32.SetForegroundWindow(wt.HWND(self.prev_app))
        except Exception:
            log.exception("не удалось вернуть фокус")

    def activate(self):
        try:
            if MAC:
                from AppKit import NSApplication
                from PyObjCTools import AppHelper
                AppHelper.callAfter(lambda: NSApplication.sharedApplication().activateIgnoringOtherApps_(True))
            elif WIN:
                import ctypes
                user32 = ctypes.windll.user32
                hwnd = self._win_hwnd()
                if hwnd:
                    import ctypes.wintypes as wt
                    user32.SetForegroundWindow.argtypes = [wt.HWND]
                    user32.keybd_event(0x12, 0, 0, 0)   # короткий Alt разрешает забрать фокус
                    user32.keybd_event(0x12, 0, 2, 0)
                    user32.SetForegroundWindow(wt.HWND(hwnd))
        except Exception:
            log.exception("не удалось активировать окно")

    def _win_hwnd(self):
        """Окно истории — видимое окно верхнего уровня именно этого процесса (у значка в трее то же название)."""
        if getattr(self, "_hwnd", None):
            return self._hwnd
        import ctypes
        import ctypes.wintypes as wt
        u = ctypes.windll.user32
        pid = os.getpid()
        found = []

        @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def cb(hwnd, _):
            owner = wt.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value == pid and not u.GetParent(hwnd):
                buf = ctypes.create_unicode_buffer(64)
                u.GetWindowTextW(hwnd, buf, 64)
                if buf.value == "ClipSync":
                    found.append(hwnd)
            return True
        u.EnumWindows(cb, 0)
        if not found:
            try:
                found.append(int(self.window.native.Handle.ToInt64()))
            except Exception:
                log.exception("не нашла окно истории")
                return 0
        self._hwnd = found[0]
        log.info("окно истории hwnd=%s (найдено %d)", self._hwnd, len(found))
        return self._hwnd

    def position(self):
        """Координаты левого верхнего угла окна: у курсора или по центру экрана."""
        center = self.settings.get("position") == "center"
        try:
            if MAC:
                from AppKit import NSEvent, NSScreen, NSPointInRect
                loc = NSEvent.mouseLocation()
                screens = list(NSScreen.screens())
                main_h = screens[0].frame().size.height
                scr = next((s for s in screens if NSPointInRect(loc, s.frame())), screens[0])
                vf = scr.visibleFrame()
                left, right = vf.origin.x, vf.origin.x + vf.size.width
                top = main_h - (vf.origin.y + vf.size.height)
                bottom = main_h - vf.origin.y
                if center:
                    x = left + (right - left - WIN_W) / 2
                    y = top + (bottom - top) * 0.18
                else:
                    x, y = loc.x, main_h - loc.y
            elif WIN:
                import ctypes
                import ctypes.wintypes as wt
                u = ctypes.windll.user32
                pt = wt.POINT()
                u.GetCursorPos(ctypes.byref(pt))
                mon = u.MonitorFromPoint(pt, 2)

                class MONITORINFO(ctypes.Structure):
                    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]
                mi = MONITORINFO()
                mi.cbSize = ctypes.sizeof(MONITORINFO)
                u.GetMonitorInfoW(mon, ctypes.byref(mi))
                try:
                    scale = u.GetDpiForSystem() / 96.0
                except Exception:
                    scale = 1.0
                left, top = mi.rcWork.left / scale, mi.rcWork.top / scale
                right, bottom = mi.rcWork.right / scale, mi.rcWork.bottom / scale
                if center:
                    x = left + (right - left - WIN_W) / 2
                    y = top + (bottom - top) * 0.18
                else:
                    x, y = pt.x / scale, pt.y / scale
            else:
                return 100, 100
            x = max(left + 8, min(x, right - WIN_W - 8))
            y = max(top + 8, min(y, bottom - WIN_H - 8))
            return int(x), int(y)
        except Exception:
            log.exception("не удалось вычислить позицию окна")
            return 200, 120

    # ---------- горячая клавиша
    def hotkey_action(self, code, pressed):
        if not self.recording:
            return native_action(self.settings, "mac" if MAC else "win", code, pressed)

    def set_recording(self, on):
        # пока в настройках записываем новое сочетание — старое не перехватываем
        self.recording = bool(on)
        self.tap.reset()
        return True

    def start_hotkey(self, on_hotkey):
        from pynput import keyboard
        initial = None
        def modifier(code, name, down):
            nonlocal initial
            if self.recording:
                self.tap.reset()
                return
            if down and not self.tap.down:
                initial = None
                h = self.settings.get("layout_hotkey")
                if not MAC and h and h.get("code") == "Modifiers" and name in h["mods"]:
                    try:
                        initial = self.layout.backend().sound_state()
                    except Exception:
                        pass
            mods = self.tap.change(code, name, down)
            if mods:
                action = self.hotkey_action(-1, mods)
                if action == "hotkey":
                    on_hotkey()
                elif action:
                    self.layout.fire(action, initial)

        if MAC:
            import Quartz

            masks = {"cmd": Quartz.kCGEventFlagMaskCommand, "shift": Quartz.kCGEventFlagMaskShift,
                     "alt": Quartz.kCGEventFlagMaskAlternate, "ctrl": Quartz.kCGEventFlagMaskControl}
            modkeys = {55:"cmd",54:"cmd",56:"shift",60:"shift",58:"alt",61:"alt",59:"ctrl",62:"ctrl"}
            mouse_origin = None
            def intercept(event_type, event):
                nonlocal mouse_origin
                if event_type == Quartz.kCGEventFlagsChanged:
                    code = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
                    name = modkeys.get(code)
                    if name:
                        down = bool(Quartz.CGEventGetFlags(event) & masks[name]) and code not in self.tap.down
                        if down and not self.tap.down:
                            mouse_origin = Quartz.CGEventGetLocation(event)
                        if (not down and mouse_origin != Quartz.CGEventGetLocation(event)) or Quartz.CGEventSourceButtonState(
                                Quartz.kCGEventSourceStateCombinedSessionState, Quartz.kCGMouseButtonLeft):
                            self.tap.cancel()
                            mouse_origin = None
                        modifier(code, name, down)
                    else:
                        self.tap.cancel()
                if event_type == Quartz.kCGEventKeyDown:
                    self.tap.cancel()
                    code = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
                    flags = Quartz.CGEventGetFlags(event)
                    action = self.hotkey_action(code, {m for m, mask in masks.items() if flags & mask})
                    if action == "hotkey":
                        on_hotkey()
                        return None
                    if action:
                        if not Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventAutorepeat):
                            self.layout.fire(action)
                        return None
                return event

            self.listener = keyboard.Listener(darwin_intercept=intercept)
        else:
            import ctypes
            user32 = ctypes.windll.user32

            def down(vk):
                return user32.GetAsyncKeyState(vk) & 0x8000

            # A Ctrl/Shift mouse selection is not a modifier-only gesture.
            from ctypes import wintypes
            def pointer():
                p = wintypes.POINT()
                if not user32.GetCursorPos(ctypes.byref(p)):
                    return None
                return p.x, p.y

            gesture_start = None
            held = set()  # only explicitly assigned chord keys; never typed text
            modkeys = {0x11:"ctrl",0xA2:"ctrl",0xA3:"ctrl",0x10:"shift",0xA0:"shift",0xA1:"shift",
                       0x12:"alt",0xA4:"alt",0xA5:"alt",0x5B:"win",0x5C:"win"}
            def win_filter(msg, data):
                nonlocal gesture_start
                vk = data.vkCode
                # Key-up can arrive under the new layout. Pair it with the
                # physical key-down even when Windows reports another VK.
                scan = getattr(data, "scanCode", 0)
                physical = (scan, getattr(data, "flags", 0) & 1) if scan else (0, vk)
                # Ignore releases and our own Unicode output (VK_PACKET).
                pending = self.layout.cancel_edit
                if (pending is not None and msg in (0x0100, 0x0104) and physical not in held
                        and not (vk == 0xE7 and getattr(data, "flags", 0) & 0x10)):
                    pending.set()
                if vk in modkeys:
                    is_down = msg in (0x0100, 0x0104)
                    if is_down and not self.tap.down:
                        gesture_start = pointer()
                    if (down(1) or down(2) or not gesture_start or
                            (not is_down and pointer() != gesture_start)):
                        gesture_start = None
                        self.tap.cancel()
                    modifier(vk, modkeys[vk], is_down)
                    if gesture_start is None:
                        self.tap.cancel()
                    return False
                if msg in (0x0100, 0x0104):
                    self.tap.cancel()
                if msg in (0x0101, 0x0105):
                    held.discard(physical)
                elif msg in (0x0100, 0x0104):
                    if not any((self.settings.get(k) or {}).get("win") in (vk, 0xC0 if data.scanCode == 0x29 else vk)
                               for k in ("hotkey", "correct_hotkey", "layout_hotkey")):
                        return False
                    pressed = {m for m, on in (("ctrl", down(0x11)), ("shift", down(0x10)),
                               ("alt", down(0x12)), ("win", down(0x5B) or down(0x5C))) if on}
                    # Physical key left of 1, including layouts reporting a different VK.
                    action = self.hotkey_action(vk, pressed)
                    if not action and pressed == {"ctrl"} and data.scanCode == 0x29:
                        action = self.hotkey_action(0xC0, pressed)
                    if action == "hotkey":
                        on_hotkey()
                        self.listener.suppress_event()
                    elif action:
                        if physical not in held:
                            held.add(physical)
                            self.layout.fire(action)
                        self.listener.suppress_event()
                # No pynput translation/callback is needed after filtering.
                return False

            self.listener = keyboard.Listener(win32_event_filter=win_filter)
        self.listener.start()
        if MAC and not getattr(self, "_access_watch", False):
            self._access_watch = True
            threading.Thread(target=self._watch_access, args=(on_hotkey,), daemon=True).start()

    def _watch_access(self, on_hotkey):
        """Доступ дали, пока программа работала, — перезапускаем перехват клавиш, без перезапуска ClipSync."""
        had = access_ok()
        if not had:
            log.warning("нет «Универсального доступа» — горячая клавиша не работает")
        while True:
            time.sleep(3)
            now = access_ok()
            if now and not had:
                log.info("доступ появился — включаю горячую клавишу")
                try:
                    self.listener.stop()
                except Exception:
                    pass
                try:
                    self.start_hotkey(on_hotkey)
                except Exception:
                    log.exception("не удалось перезапустить горячую клавишу")
            had = now


class WebApi:
    """Методы, которые вызывает страница через window.pywebview.api."""

    def __init__(self, ctl):
        self._ctl = ctl

    def get_state(self, view="history"):
        return self._ctl.state(view)

    def get_items(self):
        return self._ctl.items_json()

    def get_status(self):
        return dict(read_status(), access=access_ok(), correction=self._ctl.layout.result, **update_status())

    def open_access(self):
        open_access_settings()
        return True

    def choose(self, item_id, paste=False):
        threading.Thread(target=self._ctl.choose, args=(item_id,), daemon=True).start()
        return True

    def set_recording(self, on):
        return self._ctl.set_recording(on)

    def pin(self, item_id):
        return self._ctl.pin(item_id)

    def delete(self, item_id):
        return self._ctl.delete(item_id)

    def clear_history(self):
        return self._ctl.clear_history()

    def save_settings(self, patch):
        return self._ctl.save_settings(patch)

    def set_code(self, code):
        return self._ctl.set_code(code)

    def set_name(self, name):
        return self._ctl.set_name(name)

    def open_folder(self):
        open_folder(RECV_DIR)
        return True

    def check_update(self):
        request_update()
        return True

    def reply_update(self, token, action):
        if action not in ("install", "later") or not token or token != (read_update().get("offer") or {}).get("id"):
            return False
        tmp = UPDATE_REPLY.with_suffix(".reply.tmp")
        tmp.write_text(json.dumps({"id": token, "action": action}), encoding="utf-8")
        os.replace(tmp, UPDATE_REPLY)
        return True

    def open_logs(self):
        open_folder(APP_DIR)
        return True

    def hide(self):
        self._ctl.hide()
        return True

    def blurred(self):
        self._ctl.blurred()
        return True


_PANEL_CLASS = None


def mac_panel_class():
    """NSPanel, который может принимать клавиатуру, не делая ClipSync активной программой (как у Maccy)."""
    global _PANEL_CLASS
    if _PANEL_CLASS is None:
        import objc
        from AppKit import NSPanel
        try:
            _PANEL_CLASS = objc.lookUpClass("ClipSyncPanel")
        except objc.nosuchclass_error:
            class ClipSyncPanel(NSPanel):
                def initWithContentRect_styleMask_backing_defer_(self, rect, mask, backing, defer):
                    # NSWindowStyleMaskNonactivatingPanel: панель принимает клавиатуру, не активируя ClipSync
                    self = objc.super(ClipSyncPanel, self).initWithContentRect_styleMask_backing_defer_(
                        rect, mask | (1 << 7), backing, defer)
                    return self

                def canBecomeKeyWindow(self):
                    return True

                def canBecomeMainWindow(self):
                    return False
            _PANEL_CLASS = ClipSyncPanel
    return _PANEL_CLASS


def find_webview(view):
    from WebKit import WKWebView
    if view.isKindOfClass_(WKWebView):
        return view
    for sub in view.subviews() or []:
        found = find_webview(sub)
        if found is not None:
            return found
    return None


def _mac_round_corners(nswin, radius=14):
    from AppKit import NSBezierPath, NSColor, NSImage, NSVisualEffectView
    from Foundation import NSEdgeInsetsMake, NSMakeRect, NSMakeSize

    size = radius * 2 + 1
    mask = NSImage.alloc().initWithSize_(NSMakeSize(size, size))
    mask.lockFocus()
    NSColor.blackColor().set()
    NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(NSMakeRect(0, 0, size, size), radius, radius).fill()
    mask.unlockFocus()
    mask.setCapInsets_(NSEdgeInsetsMake(radius, radius, radius, radius))
    mask.setResizingMode_(1)   # растягивать середину

    def walk(view):
        if isinstance(view, NSVisualEffectView):
            view.setMaskImage_(mask)
        for sub in view.subviews() or []:
            walk(sub)

    cv = nswin.contentView()
    walk(cv)
    cv.setWantsLayer_(True)
    cv.layer().setCornerRadius_(radius)
    cv.layer().setMasksToBounds_(True)
    nswin.setOpaque_(False)
    nswin.setBackgroundColor_(NSColor.clearColor())
    nswin.setHasShadow_(True)
    nswin.invalidateShadow()


def run_ui():
    setup_logging("ui.log")
    import webview

    ctl = UIController()
    html = resource("ui.html").read_text(encoding="utf-8")
    html = html.replace('data-theme="auto"', 'data-theme="auto" data-os="%s"' % ("mac" if MAC else "win"), 1)
    kwargs = dict(width=WIN_W, height=WIN_H, frameless=True, easy_drag=False, on_top=True,
                  hidden=True, resizable=False)
    if MAC:
        kwargs.update(transparent=True, vibrancy=True)
    use_panel = MAC and ctl.settings.get("over_fullscreen", True)
    if use_panel:
        try:
            import webview.platforms.cocoa as wcocoa
            wcocoa.BrowserView.WindowHost = mac_panel_class()   # окно сразу создаётся плавающей панелью
        except Exception:
            log.exception("не удалось подменить окно на панель")
            use_panel = False
    window = webview.create_window("ClipSync", html=html, js_api=WebApi(ctl), **kwargs)
    ctl.window = window

    def on_hotkey():
        threading.Thread(target=ctl.toggle, daemon=True).start()

    def ui_server():
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", UI_PORT))
        srv.listen(5)
        while True:
            conn, _ = srv.accept()
            try:
                cmd = conn.recv(64).decode().strip()
            finally:
                conn.close()
            if cmd == "show":
                threading.Thread(target=ctl.toggle, args=("history",), daemon=True).start()
            elif cmd == "update":
                if ctl.visible:
                    try:
                        window.evaluate_js("window.app.offer(" + json.dumps(update_status()["offer"]) + ")")
                    except Exception:
                        log.exception("Не удалось показать обновление")
                else:
                    threading.Thread(target=ctl.show, args=("update",), daemon=True).start()
            elif cmd == "settings":
                threading.Thread(target=ctl.show, args=("settings",), daemon=True).start()
            elif cmd == "quit":
                window.destroy()
                return

    def started():
        threading.Thread(target=ui_server, daemon=True).start()
        try:
            ctl.start_hotkey(on_hotkey)
        except Exception:
            log.exception("не удалось включить горячую клавишу")
        if MAC:
            from AppKit import NSApplication
            from PyObjCTools import AppHelper

            def tweak():
                NSApplication.sharedApplication().setActivationPolicy_(1)   # без значка в Dock
                native = window.native
                nswin = native if hasattr(native, "contentView") else native.window()
                ctl.nswin = nswin
                from AppKit import NSPanel
                if use_panel and nswin.isKindOfClass_(NSPanel):
                    ctl.panel = nswin
                    nswin.setFloatingPanel_(True)
                    nswin.setBecomesKeyOnlyIfNeeded_(False)
                    nswin.setWorksWhenModal_(True)
                    log.info("окно истории — плавающая панель (стиль %s)", nswin.styleMask())
                else:
                    log.info("окно истории — обычное окно")
                nswin.setCollectionBehavior_((1 << 0) | (1 << 6) | (1 << 8))
                nswin.setLevel_(101)
                nswin.setHidesOnDeactivate_(False)
                try:
                    _mac_round_corners(ctl.nswin)
                except Exception:
                    log.exception("не удалось скруглить углы")
            AppHelper.callAfter(tweak)
        elif WIN:
            try:
                import ctypes
                hwnd = ctl._win_hwnd()
                pref = ctypes.c_int(2)   # DWMWCP_ROUND — скруглённые углы в Windows 11
                ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
            except Exception:
                pass

    try:
        webview.start(started)
    except Exception:
        log.exception("окно истории упало")
        raise


def send_ui(cmd):
    try:
        with socket.create_connection(("127.0.0.1", UI_PORT), timeout=1) as s:
            s.sendall(cmd.encode())
        return True
    except OSError:
        return False


# ================================================================ значок в трее

GREEN = (52, 168, 83, 255)
GREY = (150, 150, 150, 255)
ORANGE = (240, 150, 40, 255)


def make_icon(color, badge=None):
    from PIL import Image, ImageDraw
    if badge in ("RU", "EN"):
        # Pixel-hint letters at actual 16px tray size, independent of installed fonts.
        glyphs = {"R": (30,17,17,30,20,18,17), "U": (17,17,17,17,17,17,14),
                  "E": (31,16,16,30,16,16,31), "N": (17,25,25,21,19,19,17)}
        tiny = Image.new("RGBA", (16, 16))
        pen = ImageDraw.Draw(tiny)
        pen.rounded_rectangle((0, 0, 15, 15), radius=3, fill="#24272d", outline="#a7acb3")
        for i, ch in enumerate(badge):
            for y, bits in enumerate(glyphs[ch]):
                for x in range(5):
                    if bits & (16 >> x):
                        pen.point((2 + 7*i + x, 3 + y), fill="white")
        pen.rectangle((3, 12, 12, 13), fill=color)
        return tiny.resize((64, 64), Image.Resampling.NEAREST)
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([10, 10, 54, 60], radius=8, fill=color)
    d.rounded_rectangle([22, 4, 42, 18], radius=4, fill=color)
    d.rounded_rectangle([25, 8, 39, 14], radius=2, fill=(255, 255, 255, 255))
    for y in (26, 36, 46):
        d.rectangle([18, y, 46, y + 4], fill=(255, 255, 255, 230))
    return img


def open_folder(path):
    path.mkdir(parents=True, exist_ok=True)
    if MAC:
        subprocess.Popen(["open", str(path)])
    elif WIN:
        os.startfile(str(path))


class UIProcess:
    """Окно истории живёт в отдельном процессе; если упадёт — перезапускаем."""
    def __init__(self):
        self.proc = None
        self.stopping = False

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while not self.stopping:
            self.proc = subprocess.Popen(self_command("--ui"), cwd=str(APP_DIR))
            self.proc.wait()
            if not self.stopping:
                log.warning("окно истории закрылось (код %s), перезапуск", self.proc.returncode)
                time.sleep(2)

    def restart(self):
        """Окно перестало отвечать — закрываем процесс окна, он поднимется заново сам."""
        send_ui("quit")
        time.sleep(1.5)
        if self.proc and self.proc.poll() is None:
            self.proc.kill()

    def stop(self):
        self.stopping = True
        send_ui("quit")
        time.sleep(0.3)
        if self.proc and self.proc.poll() is None:
            self.proc.kill()


# ================================================================ автообновление

UPDATE_URL = os.environ.get("CLIPSYNC_UPDATE_URL",
                            "https://github.com/KamuiHQ/clipsync/releases/download/latest").rstrip("/")
UPDATE_DELAY = float(os.environ.get("CLIPSYNC_UPDATE_DELAY", 60))   # первая проверка после запуска
UPDATE_EVERY = 6 * 3600
UPDATE_STATE = APP_DIR / "update.json"
UPDATE_REPLY = APP_DIR / "update.reply"
UPDATE_REQUEST = APP_DIR / "update.request"      # окно настроек просит основной процесс проверить сейчас


class UpdateError(Exception):
    """Ошибка, текст которой можно показать в настройках."""


def version_tuple(v):
    return tuple(int(x) for x in str(v).split("."))


def read_update():
    try:
        return json.loads(UPDATE_STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def update_status():
    state = read_update()
    return dict(update=state.get("text", ""), offer=state.get("offer"), busy=state.get("busy", False))


def request_update():
    APP_DIR.mkdir(parents=True, exist_ok=True)
    UPDATE_REQUEST.write_text("1")


def run_quiet(cmd):
    kw = {"creationflags": 0x08000000} if WIN else {}      # без мелькающего чёрного окна
    return subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", stdin=subprocess.DEVNULL, **kw)


def fetch(url, dest):
    """Скачиваем системным curl — он есть и на Mac, и на Windows 10/11 и знает системные сертификаты."""
    curl = (Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe") if WIN else "/usr/bin/curl"
    r = run_quiet([curl, "-fsSL", "--proto-redir", "=https", "--connect-timeout", "20", "--max-time", "1200",
                   "-o", dest, url])
    if r.returncode:
        log.warning("не скачалось %s: %s", url, r.stderr.strip())
        raise UpdateError("Не удалось связаться с сервером обновлений")


def update_asset():
    if WIN:
        return "ClipSync-Setup.exe"
    import platform
    return "ClipSync-Mac-%s.dmg" % ("apple-silicon" if platform.machine() == "arm64" else "intel")


class Updater:
    """Проверяет версию. Загрузка и установка только после подтверждения."""

    def __init__(self, before_exit):
        self.before_exit = before_exit
        self.pending = None

    def start(self):
        if FROZEN:
            threading.Thread(target=self._loop, daemon=True).start()

    def _say(self, text, **extra):
        st = read_update()
        st.update(offer=None, busy=False)
        st.update(extra, text=text, time=time.time())
        tmp = UPDATE_STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, UPDATE_STATE)

    def _loop(self):
        self._after_restart()
        next_check = time.time() + UPDATE_DELAY
        while True:
            time.sleep(1)
            try:
                if UPDATE_REPLY.exists():
                    self.answer()
                    continue
                manual = UPDATE_REQUEST.exists()
                if not manual and time.time() < next_check:
                    continue
                next_check = time.time() + UPDATE_EVERY
                if manual:
                    UPDATE_REQUEST.unlink()
                elif not get_settings(load_config()).get("auto_update", True):
                    continue
                self.check(manual)
            except UpdateError as e:
                self._say(str(e))
            except Exception:
                log.exception("обновление не удалось")
                self._say("Не получилось обновить, подробности в журнале")

    def _after_restart(self):
        """Прошлый запуск закончился установкой — запоминаем, чем она закончилась."""
        try:
            UPDATE_REQUEST.unlink(missing_ok=True)
            UPDATE_REPLY.unlink(missing_ok=True)
            st = read_update()
            if st.get("offer") or st.get("busy"):
                self._say("")
            if st.get("installing"):
                ok = version_tuple(st["tried"]) <= version_tuple(VERSION)
                log.info("обновление до %s: %s", st["tried"], "готово" if ok else "не установилось")
                self._say("Обновлено до %s" % VERSION if ok else "Не получилось установить %s" % st["tried"],
                          installing=False)
            shutil.rmtree(APP_DIR / "update", ignore_errors=True)
        except Exception:
            log.exception("не удалось прочитать состояние обновления")

    def check(self, manual=False):
        self.pending = None
        self._say("Проверка обновлений…", busy=True)
        folder = APP_DIR / "update"
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True, exist_ok=True)
        fetch(UPDATE_URL + "/latest.json", folder / "latest.json")
        info = json.loads((folder / "latest.json").read_text(encoding="utf-8"))
        new = info["version"]
        if not isinstance(new, str) or not re.fullmatch(r"[0-9]{1,6}(?:[.][0-9]{1,6}){1,3}", new):
            raise UpdateError("Сервер вернул неверный номер версии")
        if version_tuple(new) <= version_tuple(VERSION):
            self._say("Установлена последняя версия")
            return
        st = read_update()
        if not manual and st.get("deferred") == new and time.time() < st.get("remind_at", 0):
            self._say("Доступна версия %s" % new)
            return
        if not manual and st.get("tried") == new and time.time() - st.get("tried_at", 0) < 24 * 3600:
            self._say("Версия %s не установилась, попробую позже" % new)     # не перезапускаемся по кругу
            return
        name = update_asset()
        want = (info.get("files") or {}).get(name)
        if not want:
            raise UpdateError("Для этого компьютера версии %s пока нет" % new)
        if not isinstance(want, str) or not re.fullmatch("[0-9a-f]{64}", want):
            raise UpdateError("Не удалось проверить данные обновления")
        token = uuid.uuid4().hex
        self.pending = (token, new, name, want)
        self._say("Доступна версия %s" % new, offer={"version": new, "id": token})
        send_ui("update")

    def answer(self):
        try:
            reply = json.loads(UPDATE_REPLY.read_text(encoding="utf-8"))
        finally:
            UPDATE_REPLY.unlink(missing_ok=True)
        if not self.pending or not isinstance(reply, dict) or reply.get("id") != self.pending[0]:
            return
        _, new, name, want = self.pending
        if reply.get("action") == "later":
            self.pending = None
            self._say("Доступна версия %s" % new, deferred=new, remind_at=time.time()+86400)
            return
        if reply.get("action") != "install":
            return
        self.pending = None
        folder = APP_DIR / "update"
        self._say("Загрузка версии %s…" % new, busy=True)
        log.info("обновление: %s → %s", VERSION, new)
        file = folder / name
        fetch(UPDATE_URL + "/" + name, file)
        if hashlib.sha256(file.read_bytes()).hexdigest() != want:
            raise UpdateError("Файл обновления скачался с ошибкой, попробую позже")
        self._say("Установка версии %s…" % new, busy=True, tried=new, tried_at=time.time())
        if MAC:
            self._install_mac(file, folder)
        else:
            self._install_win(file)

    def _finish(self, cmd):
        """Запускаем отдельный процесс, который доделает обновление, и выходим."""
        self._say(read_update()["text"], installing=True)
        kw = {"creationflags": 0x00000008 | 0x00000200} if WIN else {"start_new_session": True}
        subprocess.Popen([str(c) for c in cmd], cwd=str(Path.home()), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"), **kw)
        self.before_exit()
        os._exit(0)

    def _install_win(self, setup_exe):
        # установщик сам дождётся закрытия ClipSync и в конце запустит новую версию
        self._finish([setup_exe, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/UPDATE=1",
                      "/LOG=%s" % (APP_DIR / "update.log")])

    def _install_mac(self, dmg, folder):
        app = Path(sys.executable).resolve().parents[2]
        if app.suffix != ".app" or str(app).startswith("/Volumes/") or "AppTranslocation" in str(app):
            raise UpdateError("Перетащи ClipSync в «Программы», тогда он сможет обновляться сам")
        new, old = app.with_name(".ClipSync-new.app"), app.with_name(".ClipSync-old.app")
        mount = folder / "dmg"
        mount.mkdir(exist_ok=True)
        try:
            for p in (new, old):
                if p.exists():
                    shutil.rmtree(p)
            self._must(["/usr/bin/hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen",
                        "-mountpoint", mount, dmg])
            try:
                self._must(["/usr/bin/ditto", mount / "ClipSync.app", new])
            finally:
                run_quiet(["/usr/bin/hdiutil", "detach", "-force", mount])
            if self._signer(new) != self._signer(app):
                raise UpdateError("У обновления другая подпись, не ставлю")
            os.rename(app, old)
            try:
                os.rename(new, app)
            except OSError:
                os.rename(old, app)
                raise
        except (OSError, shutil.Error):
            log.exception("нет доступа к папке с программой")
            shutil.rmtree(new, ignore_errors=True)
            raise UpdateError("macOS не разрешил обновить. Включи ClipSync в «Конфиденциальность и безопасность» → «Управление приложениями»")
        except UpdateError:
            shutil.rmtree(new, ignore_errors=True)
            raise
        self._finish(["/bin/sh", "-c",
                      'while kill -0 "$1" 2>/dev/null; do sleep 0.3; done; sleep 1; rm -rf "$2"; open -n "$3"',
                      "sh", os.getpid(), old, app])

    @staticmethod
    def _must(cmd):
        r = run_quiet(cmd)
        if r.returncode:
            log.error("%s: %s", cmd[0], (r.stderr or r.stdout).strip())
            raise OSError("%s завершился с кодом %s" % (cmd[0], r.returncode))

    @staticmethod
    def _signer(app):
        """Требование подписи: пока оно то же, macOS не сбрасывает выданные разрешения."""
        out = run_quiet(["/usr/bin/codesign", "-d", "-r-", app]).stdout
        line = next((x for x in out.splitlines() if "designated =>" in x), "")
        return "без постоянной подписи" if "cdhash" in line or not line else line.split("=>", 1)[1].strip()


def run_tray(sync, ui, first_run=False):
    import pystray

    if MAC:
        from AppKit import NSApplication
        NSApplication.sharedApplication().setActivationPolicy_(1)

    def color():
        if sync.paused:
            return ORANGE
        return GREEN if sync.live_peers() else GREY

    def toggle_pause(icon, item):
        update_settings({"sync": not sync.settings["sync"]})
        sync.reload_config(force=True)

    def check_updates(icon, item):
        request_update()
        send_ui("settings")

    def before_update():
        ui.stop()
        if WIN:
            icon.visible = False      # иначе возле часов останется «призрак» старого значка

    def quit_app(icon, item):
        ui.stop()
        icon.stop()
        os._exit(0)

    menu = pystray.Menu(
        pystray.MenuItem(lambda item: f"Открыть историю  ({hotkey_label(sync.settings)})",
                         lambda: send_ui("show"), default=True),
        pystray.MenuItem("Настройки…", lambda: send_ui("settings")),
        pystray.MenuItem("Проверить обновления", check_updates),
        pystray.MenuItem("Перезапустить окно", lambda: ui.restart()),
        pystray.MenuItem("⚠ Дать доступ к клавиатуре…", lambda: open_access_settings(),
                         visible=lambda item: not access_ok()),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(lambda item: sync.status_text(), lambda: None, enabled=False),
        pystray.MenuItem(lambda item: "Код пары: " + sync.cfg["code"], lambda: None, enabled=False),
        pystray.MenuItem("Пауза синхронизации", toggle_pause, checked=lambda item: sync.paused),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Папка с полученными файлами", lambda: open_folder(RECV_DIR)),
        pystray.MenuItem("Выход", quit_app),
    )
    icon = pystray.Icon("ClipSync", make_icon(GREY), "ClipSync", menu)

    layout = LayoutRuntime(lambda: sync.settings, "mac" if MAC else "win")
    badge = None
    drawn = None
    def paint():
        nonlocal drawn
        state = color(), badge
        if state != drawn:
            icon.icon = make_icon(*state)
            drawn = state
    def refresh():
        def do():
            paint()
            icon.title = "ClipSync — " + sync.status_text()
            icon.update_menu()
        if MAC:
            from PyObjCTools import AppHelper
            AppHelper.callAfter(do)
        else:
            do()

    sync.on_status = refresh

    def track_layout():
        nonlocal badge
        new = layout.tick()
        if new != badge:
            badge = new
            paint()
        if sync.settings.get("layout_sound"):
            return .08 if WIN else .04
        return .35 if sync.settings.get("layout_indicator") else 1.5

    def on_ready(ic):
        ic.visible = True
        if MAC:
            from PyObjCTools.AppHelper import callAfter, callLater
            def timer():
                callLater(track_layout(), timer)
            callAfter(timer)
        else:
            def timer():
                while True:
                    time.sleep(track_layout())
            threading.Thread(target=timer, daemon=True).start()
        sync.start()
        ui.start()
        ScreenshotWatcher(sync).start()
        Cleaner(sync).start()
        Updater(before_update).start()
        if first_run:
            threading.Thread(target=welcome, args=(sync,), daemon=True).start()

    icon.run(setup=on_ready)


# ================================================================ точка входа

def selftest():
    """Проверка собранного приложения: все ли компоненты внутри. Код выхода 0 — всё на месте."""
    report = []
    try:
        import cryptography.fernet  # noqa: F401
        import PIL.Image  # noqa: F401
        import pystray  # noqa: F401
        import webview  # noqa: F401
        from pynput import keyboard  # noqa: F401
        assert resource("ui.html").exists(), "нет ui.html"
        from layout_tools import sound_file
        for name in ("switch", "to_ru", "to_en"):
            assert Path(sound_file(name)).read_bytes()[:4] == b"RIFF", "нет звука " + name
        if MAC:
            import AppKit  # noqa: F401
            import Quartz  # noqa: F401
            from PyObjCTools import AppHelper  # noqa: F401
            import webview.platforms.cocoa  # noqa: F401
            p = mac_panel_class().alloc().initWithContentRect_styleMask_backing_defer_(
                ((0, 0), (300, 200)), 0, 2, False)
            assert p.styleMask() & (1 << 7), "панель активирует программу"
            assert p.canBecomeKeyWindow(), "панель не принимает клавиатуру"
            _mac_round_corners(p)
            report.append("panel ok")
        if WIN:
            import win32clipboard  # noqa: F401
            import win32com.client  # noqa: F401
            import webview.platforms.winforms  # noqa: F401
        import ifaddr  # noqa: F401
        if os.environ.get("CLIPSYNC_SELFTEST_OUT"):
            probe = Path.home() / "clipsync-trash-test"
            probe.mkdir(exist_ok=True)
            (probe / "f.txt").write_text("1")
            assert to_trash(probe) and not probe.exists(), "корзина не работает"
        make_fernet("TEST-2345")
        report.append("ok")
        code = 0
    except Exception as e:
        import traceback
        report.append("FAIL: %r\n%s" % (e, traceback.format_exc()))
        code = 1
    out = os.environ.get("CLIPSYNC_SELFTEST_OUT")
    if out:
        Path(out).write_text("\n".join(report), encoding="utf-8")
    else:
        print("\n".join(report))
    return code


def welcome(sync):
    """Первый запуск: включаем автозапуск и показываем настройки с кодом пары."""
    try:
        if sync.settings["autostart"]:
            set_autostart(True)
    except Exception:
        log.exception("не удалось включить автозапуск")
    for _ in range(40):          # ждём, пока окно поднимется
        time.sleep(0.5)
        if send_ui("settings"):
            return


def setup_logging(name="clipsync.log"):
    APP_DIR.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(APP_DIR / name, maxBytes=500_000,
                                                   backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    if sys.stdout and hasattr(sys.stdout, "isatty") and sys.stdout.isatty():
        log.addHandler(logging.StreamHandler())
    log.setLevel(logging.INFO)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-psn_")]   # macOS иногда добавляет -psn_…
    if args[:1] == ["--setup"]:
        setup(args[1] if len(args) > 1 else "")
        return
    if args[:1] == ["--uninstall"]:
        uninstall_autostart()
        return
    if args[:1] == ["--ui"]:
        run_ui()
        return
    if args[:1] == ["--selftest"]:
        sys.exit(selftest())

    setup_logging()
    if send_ui("show"):
        # ClipSync уже запущен — просто показали окно
        return
    cfg = load_config()
    first_run = not cfg
    if first_run:
        cfg = {"id": uuid.uuid4().hex, "code": generate_code(), "name": socket.gethostname().split(".")[0]}
        save_config(cfg)
    if not (MAC or WIN):
        print("ClipSync работает на Mac и Windows.")
        sys.exit(1)

    log.info("ClipSync запущен на %s", cfg["name"])
    if WIN and FROZEN and not first_run and startup_lnk().exists():
        try:
            _write_lnk()      # ярлык автозапуска мог остаться от старой версии на Python
        except Exception:
            log.exception("не удалось обновить автозапуск")
    sync = Sync(cfg, make_clipboard(), history=History())
    run_tray(sync, UIProcess(), first_run=first_run)


if __name__ == "__main__":
    if WIN:
        from multiprocessing import freeze_support
        freeze_support()
    main()
