"""Targeted, system-marshalled messages for foreground Unicode Edit/RichEdit only."""

import ctypes as c
from ctypes import wintypes as w
import os
from layout_tools import LIMIT, Unavailable, sound_file


class GUI(c.Structure):
    _fields_ = (
        [("size", w.DWORD), ("flags", w.DWORD)]
        + [(k, w.HWND) for k in ("active", "focus", "capture", "menu", "move", "caret")]
        + [("rect", w.RECT)]
    )


class Windows:
    def __init__(self):
        dll = c.WinDLL("user32", use_last_error=True)

        def f(n, out, *args):
            fn = getattr(dll, n)
            fn.restype, fn.argtypes = out, args
            return fn

        self.foreground = f("GetForegroundWindow", w.HWND)
        self.thread = f("GetWindowThreadProcessId", w.DWORD, w.HWND, c.POINTER(w.DWORD))
        self.gui = f("GetGUIThreadInfo", w.BOOL, w.DWORD, c.POINTER(GUI))
        self.unicode = f("IsWindowUnicode", w.BOOL, w.HWND)
        self.name = f("GetClassNameW", c.c_int, w.HWND, w.LPWSTR, c.c_int)
        self.style = f("GetWindowLongW", w.LONG, w.HWND, c.c_int)
        self.enabled = f("IsWindowEnabled", w.BOOL, w.HWND)
        self.layout = f("GetKeyboardLayout", c.c_void_p, w.DWORD)
        self.layouts = f("GetKeyboardLayoutList", c.c_int, c.c_int, c.POINTER(c.c_void_p))
        self.post = f("PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
        self.send = f(
            "SendMessageTimeoutW",
            c.c_ssize_t,
            w.HWND,
            w.UINT,
            c.c_size_t,
            c.c_ssize_t,
            w.UINT,
            w.UINT,
            c.POINTER(c.c_size_t),
        )

    def focus(self):
        h = self.foreground()
        pid, g = w.DWORD(), GUI()
        tid = self.thread(h, c.byref(pid)) if h else 0
        g.size = c.sizeof(g)
        if (
            not tid
            or pid.value == os.getpid()
            or not self.gui(tid, c.byref(g))
            or not g.focus
        ):
            raise Unavailable()
        fp = w.DWORD()
        if self.thread(g.focus, c.byref(fp)) != tid or fp.value != pid.value:
            raise Unavailable()
        return h, g.focus, pid.value

    def capture(self):
        e = Edit(self, self.focus())
        e.guard()
        e.initial = e.range()
        return e

    @staticmethod
    def yo_key():
        return "`"

    def sound_state(self):
        h = self.foreground()
        tid = self.thread(h, None) if h else 0
        lang = self.layout(tid) if tid else None
        return (h, lang, {9: "EN", 25: "RU"}.get(lang & 0x3FF)) if lang else None

    def switch(self, initial):
        # Windows may already have handled Ctrl+Shift. Never switch it back.
        if initial != self.sound_state() or initial[2] not in ("RU", "EN"):
            return
        target = 25 if initial[2] == "EN" else 9
        count = self.layouts(0, None)
        if count <= 0:
            return
        installed = (c.c_void_p * count)()
        for handle in installed[:self.layouts(count, installed)]:
            if handle and handle & 0x3ff == target:
                if initial == self.sound_state():
                    self.post(initial[0], 0x0050, 0, handle)
                return

    @staticmethod
    def play(name="switch"):
        import winsound

        winsound.PlaySound(
            sound_file(name),
            winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
        )


class Edit:
    def __init__(self, d, target):
        self.d, self.target, self.h, self.initial = d, target, target[1], None

    def close(self):
        pass

    def msg(self, n, a=0, b=0):
        v = c.c_size_t()
        if not self.d.send(self.h, n, a, b, 0x22, 100, c.byref(v)):
            raise Unavailable()
        return c.c_ssize_t(v.value).value

    def guard(self):
        d = self.d
        if d.focus() != self.target or not d.unicode(self.h) or not d.enabled(self.h):
            raise Unavailable()
        name = c.create_unicode_buffer(64)
        if not d.name(self.h, name, 64) or name.value.lower() not in (
            "edit",
            "richedit20w",
            "richedit50w",
            "richeditd2dpt",
        ):
            raise Unavailable()
        style = d.style(self.h, -16)
        if (
            not style or style & (0x20 | 0x800) or self.msg(0xD2)
        ):  # ES_PASSWORD/READONLY, EM_GETPASSWORDCHAR
            raise Unavailable()

    def range(self):
        a, b = w.DWORD(), w.DWORD()
        self.msg(0xB0, c.addressof(a), c.addressof(b))
        if a.value > b.value:
            raise Unavailable()
        return a.value, b.value - a.value

    def selection(self):
        self.guard()
        r = self.range()
        if self.initial is not None:
            old, self.initial = self.initial, None
            if r != old:
                raise Unavailable()
        return r

    def size(self):
        self.guard()
        return self.msg(0x000E)  # WM_GETTEXTLENGTH, no content

    def line_start(self, start):
        self.guard()
        line = self.msg(0xC9, start)
        base = self.msg(0xBB, line)
        if not 0 <= base <= start or line < 0:
            raise Unavailable()
        return base

    def read(self, start, length):
        self.guard()
        if not 0 <= start <= 65534 or not 0 < length <= LIMIT:
            raise Unavailable()
        line = self.msg(0xC9, start)
        base = self.msg(0xBB, line)
        off = start - base
        n = off + length
        if line < 0 or base < 0 or off < 0 or n > LIMIT:
            raise Unavailable()
        buf = (c.c_uint16 * n)()
        buf[0] = n
        if (
            self.msg(0xC4, line, c.addressof(buf)) != n
        ):  # EM_GETLINE, no whole-field reads
            raise Unavailable()
        return bytes(buf)[off * 2 :].decode("utf-16-le")

    def select(self, span):
        self.guard()
        self.msg(0xB1, span[0], sum(span))

    def replace(self, expected, value):
        if self.selection() != expected:
            raise Unavailable()
        b = c.create_unicode_buffer(value)
        self.msg(
            0xC2, 1, c.addressof(b)
        )  # undoable EM_REPLACESEL only on bound control
