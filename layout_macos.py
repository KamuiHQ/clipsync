"""System Accessibility, CoreFoundation and Text Input Sources; no extra dependencies."""

import ctypes as c
import os
from contextlib import ExitStack, contextmanager
from layout_tools import LIMIT, Unavailable, sound_file

P, I, J = c.c_void_p, c.c_long, c.c_int32


class Range(c.Structure):
    _fields_ = [("location", I), ("length", I)]


class Mac:
    def __init__(self):
        def lib(n):
            return c.CDLL("/System/Library/Frameworks/" + n + ".framework/" + n)

        cf, ax, ti = lib("CoreFoundation"), lib("ApplicationServices"), lib("Carbon")

        def f(l, n, restype, *args):
            fn = getattr(l, n)
            fn.restype, fn.argtypes = restype, args
            return fn

        self.release = f(cf, "CFRelease", None, P)
        self.equal = f(cf, "CFEqual", c.c_ubyte, P, P)
        self.typeof = f(cf, "CFGetTypeID", c.c_ulong, P)
        self.st = f(cf, "CFStringGetTypeID", c.c_ulong)()
        self.bt = f(cf, "CFBooleanGetTypeID", c.c_ulong)()
        self.truth = f(cf, "CFBooleanGetValue", c.c_ubyte, P)
        self.newstr = f(
            cf, "CFStringCreateWithBytes", P, P, c.c_char_p, I, c.c_uint32, c.c_ubyte
        )
        self.nt = f(cf, "CFNumberGetTypeID", c.c_ulong)()
        self.num = f(cf, "CFNumberGetValue", c.c_ubyte, P, c.c_int, P)
        self.length = f(cf, "CFStringGetLength", I, P)
        self.chars = f(cf, "CFStringGetCharacters", None, P, Range, P)
        self.count = f(cf, "CFArrayGetCount", I, P)
        self.at = f(cf, "CFArrayGetValueAtIndex", P, P, I)
        self.system = f(ax, "AXUIElementCreateSystemWide", P)
        self.trusted = f(ax, "AXIsProcessTrusted", c.c_ubyte)
        self.pid = f(ax, "AXUIElementGetPid", J, P, c.POINTER(c.c_int))
        self.timeout = f(ax, "AXUIElementSetMessagingTimeout", J, P, c.c_float)
        self.attr = f(ax, "AXUIElementCopyAttributeValue", J, P, P, c.POINTER(P))
        self.param = f(
            ax, "AXUIElementCopyParameterizedAttributeValue", J, P, P, P, c.POINTER(P)
        )
        self.writable = f(
            ax, "AXUIElementIsAttributeSettable", J, P, P, c.POINTER(c.c_ubyte)
        )
        self.write = f(ax, "AXUIElementSetAttributeValue", J, P, P, P)
        self.pack = f(ax, "AXValueCreate", P, c.c_uint32, P)
        self.unpack = f(ax, "AXValueGetValue", c.c_ubyte, P, c.c_uint32, P)
        self.vt = f(ax, "AXValueGetTypeID", c.c_ulong)()
        self.secure = f(ti, "IsSecureEventInputEnabled", c.c_ubyte)
        self.current = f(ti, "TISCopyCurrentKeyboardInputSource", P)
        self.sources = f(ti, "TISCreateInputSourceList", P, P, c.c_ubyte)
        self.prop = f(ti, "TISGetInputSourceProperty", P, P, P)
        self.choose = f(ti, "TISSelectInputSource", J, P)
        self.ident = P.in_dll(ti, "kTISPropertyInputSourceID")
        self.langs = P.in_dll(ti, "kTISPropertyInputSourceLanguages")
        try:
            self.keydata = P.in_dll(ti, "kTISPropertyUnicodeKeyLayoutData")
            self.data = f(cf, "CFDataGetBytePtr", P, P)
            self.kbtype = f(ti, "LMGetKbdType", c.c_ubyte)
            self.translate = f(
                ti,
                "UCKeyTranslate",
                J,
                P,
                c.c_uint16,
                c.c_uint16,
                c.c_uint32,
                c.c_uint32,
                c.c_uint32,
                c.POINTER(c.c_uint32),
                c.c_uint32,
                c.POINTER(c.c_uint32),
                c.POINTER(c.c_uint16),
            )
        except (AttributeError, ValueError):
            self.translate = None  # optional variant-dependent ё mapping only
        self.names = {
            k: self.string(k)
            for k in (
                "AXFocusedUIElement",
                "AXRole",
                "AXSubrole",
                "AXProtectedContent",
                "AXSelectedText",
                "AXSelectedTextRange",
                "AXStringForRange",
                "AXNumberOfCharacters",
            )
        }

    def string(self, s):
        b = s.encode("utf-8")
        return self.newstr(None, b, len(b), 0x08000100, 0)

    @contextmanager
    def owned(self, v):
        if not v:
            raise Unavailable()
        try:
            yield v
        finally:
            self.release(v)

    def text(self, v, limit):
        if not v or self.typeof(v) != self.st:
            raise Unavailable()
        n = self.length(v)
        if not 0 <= n <= limit:
            raise Unavailable()
        b = (c.c_uint16 * n)()
        if n:
            self.chars(v, Range(0, n), b)
        return bytes(b).decode("utf-16-le")

    def get(self, obj, k, optional=False):
        v = P()
        err = self.attr(obj, self.names[k], c.byref(v))
        if optional and err in (-25205, -25212):
            return None  # unsupported / no value
        if err or not v.value:
            raise Unavailable()
        return v.value

    @staticmethod
    def input_stamp():
        import Quartz as q
        return tuple(q.CGEventSourceCounterForEventType(q.kCGEventSourceStateCombinedSessionState, k)
                     for k in (q.kCGEventKeyDown, q.kCGEventLeftMouseDown, q.kCGEventLeftMouseDragged))

    def foreground_id(self):
        from AppKit import NSWorkspace

        return int(
            NSWorkspace.sharedWorkspace().frontmostApplication().processIdentifier()
        )

    def capture(self):
        if self.secure() or not self.trusted():
            raise Unavailable()
        stack = ExitStack()
        try:
            system = stack.enter_context(self.owned(self.system()))
            self.timeout(system, 0.10)
            obj = stack.enter_context(
                self.owned(self.get(system, "AXFocusedUIElement"))
            )
            self.timeout(obj, 0.10)
            e = Editor(self, obj, system, stack)
            # Called on the background worker, never in the keyboard callback.
            e.initial = e.range()
            return e
        except BaseException:
            stack.close()
            raise

    def yo_key(self):
        if self.translate is None:
            return None
        # Ask the actual enabled Russian layout where ё lives (Apple Russian vs Russian-PC).
        with (
            self.owned(self.current()) as cur,
            self.owned(self.sources(None, 0)) as sources,
        ):
            current = self.sid(cur)
            keys = set()
            for i in range(self.count(sources)):
                src = self.at(sources, i)
                sid = self.sid(src)
                if sid not in self.ru or (current in self.ru and sid != current):
                    continue
                data = self.prop(src, self.keydata)
                addr = self.data(data) if data else None
                if not addr:
                    continue
                for vk, name in ((50, "`"), (42, chr(92))):
                    dead, n = c.c_uint32(), c.c_uint32()
                    out = (c.c_uint16 * 4)()
                    if (
                        not self.translate(
                            addr,
                            vk,
                            0,
                            0,
                            self.kbtype(),
                            1,
                            c.byref(dead),
                            4,
                            c.byref(n),
                            out,
                        )
                        and n.value == 1
                        and out[0] == ord("ё")
                    ):
                        keys.add(name)
            return keys.pop() if len(keys) == 1 else None

    def sid(self, src):
        return self.text(self.prop(src, self.ident), 255)

    en = ("com.apple.keylayout.US", "com.apple.keylayout.ABC")
    ru = ("com.apple.keylayout.Russian", "com.apple.keylayout.RussianWin")

    def switch(self):
        if self.secure():
            return
        with (
            self.owned(self.current()) as cur,
            self.owned(self.sources(None, 0)) as src,
        ):
            now = self.sid(cur)
            for want in (
                self.en if now in self.ru else self.ru if now in self.en else ()
            ):
                for i in range(self.count(src)):
                    it = self.at(src, i)
                    if self.sid(it) == want and not self.choose(it):
                        return

    def sound_state(self):
        with self.owned(self.current()) as cur:
            langs = self.prop(cur, self.langs)
            lang = (
                self.text(self.at(langs, 0), 64).split("-")[0]
                if langs and self.count(langs)
                else ""
            )
            return (
                self.foreground_id(),
                self.sid(cur),
                {"en": "EN", "ru": "RU"}.get(lang),
            )

    def play(self, name="switch"):
        from PyObjCTools.AppHelper import callAfter
        from Foundation import NSThread
        if not NSThread.isMainThread():
            callAfter(self.play, name)
            return
        from AppKit import NSSound
        if not hasattr(self, "_sounds"):
            self._sounds = {}
        if name not in self._sounds:
            self._sounds[name] = NSSound.alloc().initWithContentsOfFile_byReference_(sound_file(name), False)
        snd = self._sounds[name]
        if snd:
            snd.stop()
            snd.play()


class Editor:
    def __init__(self, d, obj, system, stack):
        self.d, self.obj, self.system, self.stack, self.initial = (
            d,
            obj,
            system,
            stack,
            None,
        )

    def close(self):
        self.stack.close()

    def guard(self):
        d, obj = self.d, self.obj
        pid = c.c_int()
        if (
            (hasattr(self, "stamp") and self.stamp != d.input_stamp())
            or d.secure()
            or d.pid(obj, c.byref(pid))
            or pid.value in (0, os.getpid())
            or pid.value != d.foreground_id()
        ):
            raise Unavailable()
        with d.owned(d.get(self.system, "AXFocusedUIElement")) as now:
            if not d.equal(obj, now):
                raise Unavailable()
        # Role and subrole are stable for this single focused element.
        if getattr(self, "checked_role", False):
            self.check_protected()
            return
        with d.owned(d.get(obj, "AXRole")) as v:
            if d.text(v, 64) not in ("AXTextArea", "AXTextField"):
                raise Unavailable()
        v = d.get(obj, "AXSubrole", optional=True)
        if v:
            with d.owned(v):
                if d.text(v, 64) not in (
                    "AXStandardTextField",
                    "AXSearchField",
                    "AXUnknown",
                ):
                    raise Unavailable()
        self.check_protected()
        self.checked_role = True

    def check_protected(self):
        d, obj = self.d, self.obj
        v = d.get(obj, "AXProtectedContent", optional=True)
        if v:
            with d.owned(v):
                if d.typeof(v) != d.bt or d.truth(v):
                    raise Unavailable()
        if not getattr(self, "can_write_text", False):
            self.require_write("AXSelectedText")
            self.can_write_text = True

    def require_write(self, key):
        b = c.c_ubyte()
        if self.d.writable(self.obj, self.d.names[key], c.byref(b)) or not b.value:
            raise Unavailable()

    def size(self):
        self.guard()
        d = self.d
        with d.owned(d.get(self.obj, "AXNumberOfCharacters")) as v:
            n = c.c_int64()
            if d.typeof(v) != d.nt or not d.num(v, 4, c.byref(n)) or n.value < 0:
                raise Unavailable()
            return n.value

    def range(self):
        d = self.d
        with d.owned(d.get(self.obj, "AXSelectedTextRange")) as v:
            r = Range()
            if d.typeof(v) != d.vt or not d.unpack(v, 4, c.byref(r)):
                raise Unavailable()
            return r.location, r.length

    def selection(self):
        self.guard()
        r = self.range()
        if self.initial is not None:
            old, self.initial = self.initial, None
            if old != r:
                raise Unavailable()
        return r

    def read(self, start, length):
        self.guard()
        if start < 0 or not 0 <= length <= LIMIT:
            raise Unavailable()
        d, out = self.d, P()
        # Some editors expose selected text but no parameterized range reads.
        if length and not getattr(self, "moved", False) and self.range() == (start, length):
            v = d.get(self.obj, "AXSelectedText", optional=True)
            if v:
                with d.owned(v):
                    selected = d.text(v, length)
                    if selected:
                        return selected
        with d.owned(d.pack(4, c.byref(Range(start, length)))) as span:
            if d.param(self.obj, d.names["AXStringForRange"], span, c.byref(out)):
                raise Unavailable()
        with d.owned(out.value) as v:
            return d.text(v, length)

    def select(self, span):
        self.guard()
        self.require_write("AXSelectedTextRange")
        self.moved = True
        d = self.d
        with d.owned(d.pack(4, c.byref(Range(*span)))) as v:
            if d.write(self.obj, d.names["AXSelectedTextRange"], v):
                raise Unavailable()

    def restore_selection(self, span, value):
        caret = (sum(span), 0)
        if self.selection() != caret:
            return
        self.require_write("AXSelectedTextRange")
        if self.read(*span) == value and self.selection() == caret:
            self.select(span)

    def replace(self, expected, value):
        if self.selection() != expected:
            raise Unavailable()
        d = self.d
        with d.owned(d.string(value)) as v:
            if d.write(self.obj, d.names["AXSelectedText"], v):
                raise Unavailable()
