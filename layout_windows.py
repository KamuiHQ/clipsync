"""Foreground editing via Win32 controls or Windows UI Automation."""

import re
import ctypes as c
from ctypes import wintypes as w
import os
import time
from layout_tools import LIMIT, LOOKBACK, Unavailable, sound_file, units, correction, EditCancellation


class GUI(c.Structure):
    _fields_ = (
        [("size", w.DWORD), ("flags", w.DWORD)]
        + [(k, w.HWND) for k in ("active", "focus", "capture", "menu", "move", "caret")]
        + [("rect", w.RECT)]
    )


class Windows:
    def __init__(self):
        self.worker = None
        dll = c.WinDLL("user32", use_last_error=True)

        def f(n, out, *args):
            fn = getattr(dll, n)
            fn.restype, fn.argtypes = out, args
            return fn

        self.key_state = f("GetAsyncKeyState", c.c_short, c.c_int)
        self.foreground = f("GetForegroundWindow", w.HWND)
        self.thread = f("GetWindowThreadProcessId", w.DWORD, w.HWND, c.POINTER(w.DWORD))
        self.child = f("IsChild", w.BOOL, w.HWND, w.HWND)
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
        if (not self.thread(g.focus, c.byref(fp)) or fp.value in (0, os.getpid())
                or (g.focus != h and not self.child(h, g.focus))
                or self.foreground() != h):
            raise Unavailable()
        # Retain both PIDs so changing a hosted editor invalidates the target.
        return h, g.focus, pid.value, fp.value

    def capture(self):
        target = self.focus()
        name = c.create_unicode_buffer(128)
        if not self.name(target[1], name, len(name)):
            raise Unavailable()
        if name.value.lower() not in NATIVE:
            return AutomationEdit(self, target)
        e = Edit(self, target)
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
                    if self.post(initial[0], 0x0050, 0, handle):
                        return handle
                return

    def follow_word(self, target, value):
        # Choose the destination explicitly. Ctrl+Shift may already have switched it.
        desired = "RU" if re.search("[А-Яа-яЁё]", value) else "EN" if re.search("[A-Za-z]", value) else None
        if not desired:
            return
        try:
            state = self.sound_state()
            if (state and state[0] == target[0] and state[2] in ("RU", "EN")
                    and state[2] != desired and self.focus() == target):
                self.switch(state)
        except Exception:
            pass  # the text has already been committed, never replay it

    @staticmethod
    def play(name="switch"):
        import winsound

        winsound.PlaySound(
            sound_file(name),
            winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
        )


    def mouse_down(self):
        return any(self.key_state(vk) & 0x8000 for vk in (1, 2, 4, 5, 6))

    def correct(self, target, assigned_key, extended=False, cancelled=None):
        """Called outside the hook. A stalled provider must not stall future shortcuts."""
        if cancelled is None:
            cancelled = EditCancellation()
        if cancelled() or self.mouse_down() or self.focus() != target:
            raise Unavailable()
        editor = self.capture()
        if editor.target != target:
            raise Unavailable()
        if isinstance(editor, AutomationEdit):
            if not extended:
                return "Для этого поля нужна поддержка Windows UI Automation", None
            # A suppressed key may not appear in GetAsyncKeyState.
            keys = [16, 17, 18, 91, 92]
            if assigned_key > 0:
                keys.append(assigned_key)
            for _ in range(80):
                if cancelled() or self.mouse_down():
                    return "Нажата другая клавиша или кнопка мыши", None
                if not any(self.key_state(vk) & 0x8000 for vk in keys):
                    break
                time.sleep(.01)
            else:
                return "Отпусти клавиши и повтори", None
            if self.focus() != target or self.key_state(1) & 0x8000:
                raise Unavailable()
            if self.worker is None:
                self.worker = EditWorker()
            return self.worker.run(target, cancelled, self.mouse_down)
        editor.cancelled = cancelled
        return apply_correction(editor)


def apply_correction(editor):
    sounds = []
    try:
        if correction(editor, on_done=sounds.append):
            return "Текст исправлен", sounds[0]
        return "Нет подходящего слова или выделения", None
    except Exception:
        return getattr(editor, "stage", "Поле недоступно или защищено"), None
    finally:
        editor.close()


def _uia_worker(channel, stop):
    """Retain imports only. A fresh editor is bound for each explicit request."""
    import sys
    sys.coinit_flags = 0
    try:
        driver = Windows()
        while channel.poll(45):
            target, expiry = channel.recv()
            result = ("Поле сменилось или недоступно", None)
            try:
                if not stop.value and time.monotonic() < expiry and driver.focus() == target:
                    editor = AutomationEdit(driver, target)
                    editor.expiry, editor.stop = expiry, stop
                    result = apply_correction(editor)
                    del editor
            except Exception:
                pass
            channel.send(result)
    except (EOFError, OSError):
        pass
    finally:
        channel.close()


class EditWorker:
    """One serial caller under LayoutRuntime.lock. No typed text in IPC."""
    def __init__(self, context=None):
        import multiprocessing
        self.ctx = context or multiprocessing.get_context("spawn")
        self.proc = None
        self.last = 0

    def close(self):
        if self.proc is None:
            return
        self.channel.close()
        proc, self.proc = self.proc, None
        proc.join(.08)
        if proc.is_alive():
            proc.terminate()
            proc.join(.25)
        if not proc.is_alive():
            proc.close()

    def run(self, target, cancelled, mouse_down, timeout=2.5):
        expiry = time.monotonic() + timeout
        if self.proc and (not self.proc.is_alive() or time.monotonic() - self.last > 40):
            self.close()
        if self.proc is None:
            self.stop = self.ctx.RawValue("b", 0)
            self.channel, child = self.ctx.Pipe()
            proc = self.ctx.Process(target=_uia_worker, args=(child, self.stop), daemon=True)
            try:
                proc.start()
                self.proc = proc
            except Exception:
                self.channel.close()
                raise
            finally:
                child.close()
        self.stop.value = 0
        cancelled.shared = self.stop
        try:
            if cancelled() or mouse_down():
                self.last = time.monotonic()
                return "Нажата другая клавиша или кнопка мыши", None
            self.channel.send((target, expiry))
            while not self.channel.poll(.008):
                if mouse_down():
                    self.stop.value = 1
                if time.monotonic() >= expiry:
                    self.close()
                    return "Редактор не ответил вовремя", None
            result = self.channel.recv()
            self.last = time.monotonic()
            return result
        except (EOFError, OSError):
            self.close()
            return "Поле сменилось или недоступно", None
        finally:
            cancelled.shared = None


NATIVE = {"edit", "richedit20w", "richedit50w", "richeditd2dpt"}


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
        if hasattr(self, "cancelled") and (self.cancelled() or d.mouse_down()):
            raise Unavailable()
        if d.focus() != self.target or not d.unicode(self.h) or not d.enabled(self.h):
            raise Unavailable()
        name = c.create_unicode_buffer(64)
        if not d.name(self.h, name, 64) or name.value.lower() not in NATIVE:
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


    def finish_word(self, old, target, new):
        if self.read(*target) != new:
            raise Unavailable()
        current = self.selection()
        if current not in (target, (sum(target), 0), old):
            raise Unavailable()
        self.select(old)  # explicitly place the caret, even if the range already collapsed
        if self.selection() != old:
            raise Unavailable()
        self.d.follow_word(self.target, new)


class NativeRanges:
    """Read a single selection; a caret is usable only when active and collapsed."""

    def __init__(self, text, text2, provider_error=OSError):
        self.provider_error = provider_error
        self.text = text
        self.text2 = text2
        self.initial = True

    def GetSelection(self):
        tries = 2 if self.initial else 1
        self.initial = False
        for attempt in range(tries):
            try:
                ranges = self.text.GetSelection()
            except (OSError, self.provider_error):
                ranges = None
            count = ranges.Length if ranges else 0
            if count > 1:
                raise Unavailable("multiple")
            if count == 1:
                return [ranges.GetElement(0)]
            if attempt + 1 < tries:
                time.sleep(.015)
        if self.text2:
            active, caret = self.text2.GetCaretRange()
            if active and caret and caret.CompareEndpoints(0, caret, 1) == 0:
                return [caret]
        return []


class NativeElement:
    def __init__(self, client, raw):
        self.client, self.raw = client, raw

    @property
    def Current(self):
        return self

    def __getattr__(self, name):
        return getattr(self.raw, "Current" + name)

    def Equals(self, other):
        return bool(other and self.client.CompareElements(self.raw, other))

    def GetCurrentPropertyValue(self, key, ignore_default):
        return self.raw.GetCurrentPropertyValueEx(key, ignore_default)

    def GetCurrentPattern(self, key):
        from types import SimpleNamespace
        from comtypes.gen import UIAutomationClient as uia
        value = self.raw.GetCurrentPattern(key).QueryInterface(uia.IUIAutomationValuePattern)
        return SimpleNamespace(Current=SimpleNamespace(IsReadOnly=value.CurrentIsReadOnly))


class NativeClient:
    def __init__(self, uia):
        from comtypes.client import CreateObject
        self.uia = uia
        self.client = CreateObject(uia.CUIAutomation, interface=uia.IUIAutomation)
        self.IsPasswordProperty = getattr(uia, "UIA_IsPasswordPropertyId", 30019)
        self.NotSupported = object()
        self.walker = self.client.RawViewWalker

    @property
    def FocusedElement(self):
        return self.client.GetFocusedElement()

    def GetParent(self, node):
        raw = self.walker.GetParentElement(node.raw)
        return NativeElement(self.client, raw) if raw else None


class AutomationEdit:
    """One UIA selection or a bounded window around a caret. Worker thread only."""

    def __init__(self, driver, target):
        self.d, self.target = driver, target
        self.element = None
        self.stage = "Не удалось подключить Windows UI Automation"

    def close(self):
        self.element = None

    def connect(self):
        from types import SimpleNamespace
        from comtypes import COMError
        from comtypes.client import GetModule
        import sys
        if not getattr(sys, "frozen", False):
            GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as uia

        self.api = NativeClient(uia)
        self.types = SimpleNamespace(Edit=getattr(uia, "UIA_EditControlTypeId", 50004),
            Document=getattr(uia, "UIA_DocumentControlTypeId", 50030), Custom=getattr(uia, "UIA_CustomControlTypeId", 50025),
            ComboBox=getattr(uia, "UIA_ComboBoxControlTypeId", 50003))
        self.pattern = SimpleNamespace(IsReadOnlyAttribute=getattr(uia, "UIA_IsReadOnlyAttributeId", 40015))
        self.start, self.end, self.char = 0, 1, 0  # Start, End, TextUnit_Character
        self.walker, self.value_pattern = self.api, getattr(uia, "UIA_ValuePatternId", 10002)
        self.stage = "Не найдено поле с фокусом"
        raw = self.api.FocusedElement
        if not raw:
            raise Unavailable()
        self.element = NativeElement(self.api.client, raw)
        self.guard()
        self.stage = "Поле не предоставляет доступ к тексту"
        text = raw.GetCurrentPattern(getattr(uia, "UIA_TextPatternId", 10014))
        if not text:
            raise Unavailable()
        text2 = None
        try:
            ext = raw.GetCurrentPattern(getattr(uia, "UIA_TextPattern2Id", 10024))
            if ext:
                text2 = ext.QueryInterface(uia.IUIAutomationTextPattern2)
        except (COMError, AttributeError):
            pass
        self.provider = NativeRanges(text.QueryInterface(uia.IUIAutomationTextPattern), text2, COMError)

    def belongs_to_window(self, pid):
        if pid in (0, os.getpid()):
            return False
        if pid == self.target[2] == self.target[-1]:
            return True
        # A hosted editor can belong to a separate process. The focused child
        # HWND was checked by IsChild. Otherwise require the host in the UIA tree.
        node = self.element
        for _ in range(48):
            if node is None:
                break
            info = node.Current
            hwnd = info.NativeWindowHandle
            if ((hwnd == self.target[0] and info.ProcessId == self.target[2])
                    or (hwnd == self.target[1] and info.ProcessId == self.target[-1])):
                return True
            node = self.walker.GetParent(node)
        return False

    def check_input(self):
        stop = getattr(self, "stop", None)
        if stop is not None and (stop.value or self.d.mouse_down()):
            self.stage = "Нажата другая клавиша или кнопка мыши"
            raise Unavailable()

    def guard(self):
        self.check_input()
        if time.monotonic() >= getattr(self, "expiry", float("inf")):
            self.stage = "Редактор не ответил вовремя"
            raise Unavailable()
        self.stage = "Фокус изменился или поле защищено"
        if (self.d.focus() != self.target or self.element is None
                or not self.element.Equals(self.api.FocusedElement)):
            raise Unavailable()
        info = self.element.Current
        if (not info.HasKeyboardFocus or info.IsPassword or not info.IsEnabled
                or not self.belongs_to_window(info.ProcessId)):
            raise Unavailable()
        if info.ControlType not in (self.types.Edit, self.types.Document):
            self.stage = "Элемент не подтверждён как текстовое поле"
            if info.ControlType not in (self.types.Custom, self.types.ComboBox):
                raise Unavailable()
            # Nonstandard controls must explicitly expose an unprotected,
            # writable value as well as the TextPattern checked in connect().
            password = self.element.GetCurrentPropertyValue(self.api.IsPasswordProperty, True)
            if password != False or self.element.GetCurrentPattern(self.value_pattern).Current.IsReadOnly != False:
                raise Unavailable()

    def current(self, allow_empty=False):
        self.guard()
        self.stage = "Поле не вернуло выделение или активный курсор"
        try:
            spans = self.provider.GetSelection()
        except Unavailable:
            self.stage = "Выделено несколько фрагментов"
            raise
        if allow_empty and not spans:
            return None
        if len(spans) != 1:
            raise Unavailable()
        span = spans[0]
        self.stage = "Не подтверждено право редактирования"
        readonly = span.GetAttributeValue(self.pattern.IsReadOnlyAttribute)
        unknown = (self.api.client.CheckNotSupported(readonly)
                   if isinstance(self.api, NativeClient) and not isinstance(readonly, bool)
                   else readonly == self.api.NotSupported)
        if unknown:
            # Check the field's writable flag only. Never request the whole value.
            readonly = self.element.GetCurrentPattern(self.value_pattern).Current.IsReadOnly
        if readonly != False:
            raise Unavailable()
        self.stage = "Не удалось прочитать диапазон текста"
        return span

    def wait_range(self, requested, previous):
        """UIA may still report the previous selection after Select returns.
        Poll only the read, never repeat Select or SendInput."""
        deadline = min(time.monotonic() + .12, getattr(self, "expiry", float("inf")))
        while True:
            active = self.current(allow_empty=True)
            if active is not None:
                if active.Compare(requested):
                    return active
                if not active.Compare(previous):
                    self.stage = "Выделение или курсор изменились"
                    raise Unavailable()
            if time.monotonic() >= deadline:
                self.stage = "Редактор не подтвердил положение курсора или выделение"
                raise Unavailable()
            time.sleep(.004)

    def check(self):
        if not self.current().Compare(self.live):
            self.stage = "Выделение или курсор изменились"
            raise Unavailable()

    def bind(self):
        self.connect()
        self.live = self.current().Clone()
        self.anchor = self.live.Clone()
        self.after = ""
        if self.live.CompareEndpoints(self.start, self.live, self.end) == 0:
            self.anchor.MoveEndpointByUnit(self.start, self.char, -(LOOKBACK + 1))
            prefix = self.anchor.GetText(LOOKBACK + 2)
            if not prefix or units(prefix) > LOOKBACK + 1:
                raise Unavailable()
            tail = self.live.Clone()
            if tail.MoveEndpointByUnit(self.end, self.char, 1):
                self.after = tail.GetText(2).replace("\r\n", "\n")
                if units(self.after) != 1:
                    raise Unavailable()
            self.old = (units(prefix), 0)
        else:
            prefix = self.live.GetText(LIMIT + 1)
            if not prefix or units(prefix) > LIMIT:
                raise Unavailable()
            self.old = (0, units(prefix))
        self.prefix = prefix
        self.pos = self.old
        self.check()

    def selection(self):
        if self.element is None:
            self.bind()
        else:
            self.check()
        return self.pos

    def size(self):
        return units(self.prefix + self.after)

    def read(self, start, length):
        self.check()
        if self.anchor.GetText(LIMIT + 1) != self.prefix:
            raise Unavailable()
        if self.after and not self.old[1]:
            tail = self.anchor.Clone()
            tail.MoveEndpointByRange(self.start, self.anchor, self.end)
            if not tail.MoveEndpointByUnit(self.end, self.char, 1) or tail.GetText(2).replace("\r\n", "\n") != self.after:
                raise Unavailable()
        data = (self.prefix + self.after).encode("utf-16-le")
        return data[2*start:2*(start+length)].decode("utf-16-le")

    def prepare_english(self, original, value):
        # Some editors interpret Latin input in the active layout. Switch
        # before selecting anything and wait for the target thread to agree.
        if not re.search("[А-Яа-яЁё]", original) or not re.search("[A-Za-z]", value):
            return None
        initial = self.d.sound_state()
        if not initial or initial[0] != self.target[0] or initial[2] != "RU":
            return None
        self.check()
        handle = self.d.switch(initial)
        if not handle:
            return None  # No English layout installed. Unicode can still work.
        until = min(time.monotonic() + .18, getattr(self, "expiry", float("inf")))
        while True:
            self.check_input()
            state = self.d.sound_state()
            if state == (initial[0], handle, "EN"):
                return initial, state
            if state != initial or time.monotonic() >= until:
                self.stage = "Не удалось подтвердить английскую раскладку"
                raise Unavailable()
            time.sleep(.004)

    def replace_word(self, expected, original, value):
        switched = self.prepare_english(original, value)
        self.input_started = False
        try:
            self._replace_word(expected, original, value, switched)
        except Exception:
            if switched and not self.input_started:
                initial, state = switched
                try:
                    self.check_input()
                    if self.d.focus() == self.target and self.d.sound_state() == state:
                        self.d.post(initial[0], 0x0050, 0, initial[1])
                except Exception:
                    pass
            raise

    def _replace_word(self, expected, original, value, switched):
        # Prepare everything before changing selection. Verify the exact range once
        # between Select and SendInput, instead of querying the editor repeatedly.
        if self.old[1] or self.pos != self.old or self.read(*expected) != original:
            raise Unavailable()
        r = self.anchor.Clone()
        r.MoveEndpointByRange(self.start, r, self.end)
        back = self.old[0] - expected[0]
        skip = back - expected[1]
        if (back <= 0 or skip < 0 or
                r.MoveEndpointByUnit(self.start, self.char, -back) != -back or
                (skip and r.MoveEndpointByUnit(self.end, self.char, -skip) != -skip) or
                r.GetText(LIMIT + 1) != original):
            raise Unavailable()
        self._write(expected, original, value, r, switched)

    def replace(self, expected, value):
        self._write(expected, self.read(*expected), value)

    def _write(self, expected, original, value, word=None, switched=None):
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise Unavailable()  # never send Tab, Return or other control keys
        events = unicode_events(value)
        user = c.WinDLL("user32", use_last_error=True)
        # The parent waited for release. Reject a new modifier instead of waiting.
        if any(user.GetAsyncKeyState(k) & 0x8000 for k in (16, 17, 18, 91, 92)):
            raise Unavailable()
        pointer = visible_pointer(user)
        sent = 0
        if word is not None:
            self.check()
            self.check_input()
            previous = self.live.Clone()
        try:
            if word is not None:
                word.Select()
                active = self.wait_range(word, previous)
                self.live, self.pos = word, expected
            else:
                active = self.current()
            if (self.pos != expected or not active.Compare(self.live)
                    or active.GetText(LIMIT + 1) != original):
                raise Unavailable()
            if self.d.focus() != self.target or time.monotonic() >= getattr(self, "expiry", float("inf")):
                raise Unavailable()
            self.check_input()
            if switched and self.d.sound_state() != switched[1]:
                self.stage = "Язык ввода изменился во время исправления"
                raise Unavailable()
            self.stage = "Windows не приняла ввод"
            sent = user.SendInput(len(events), events, c.sizeof(Input))
            self.input_started = bool(sent)
            if sent != len(events):
                raise Unavailable()
        finally:
            if word is not None and not sent:
                self.undo_temporary_range(word, original)
        # Never retry input. Confirm the result before playing the success sound.
        for attempt in range(20):
            if attempt:
                time.sleep(.005)
            caret = self.current(allow_empty=True)
            self.stage = "Поле не подтвердило замену"
            if caret is None:
                continue
            if caret.CompareEndpoints(self.start, caret, self.end) != 0:
                if word is None or not caret.Compare(word) or caret.GetText(LIMIT + 1) != value:
                    continue
                highlighted = caret
                caret = caret.Clone()
                caret.MoveEndpointByRange(self.start, caret, self.end)
                self.check_input()
                caret.Select()
                self.wait_range(caret, highlighted)
            result = caret.Clone()
            result.MoveEndpointByUnit(self.start, self.char, -len(value))
            actual = result.GetText(LIMIT + 1)
            if actual == original:
                self.stage = "Редактор оставил исходное слово"
            if actual == value:
                self.live, self.pos = caret, (sum(expected), 0)
                self.written = result
                self.pointer = (user, pointer)
                skip = self.old[0] - sum(expected)
                if skip > 0:
                    suffix = caret.Clone()
                    suffix.MoveEndpointByUnit(self.end, self.char, skip)
                    if suffix.GetText(LOOKBACK + 1) == self.prefix[-skip:]:
                        self.anchor = suffix
                    else:
                        raise Unavailable()
                return
        if word is not None:
            self.undo_temporary_range(word, original)
        raise Unavailable()

    def undo_temporary_range(self, word, original):
        # Only undo our own still-intact selection, never a new caret.
        try:
            stage = self.stage
            active = self.current()
            if active.Compare(word) and active.GetText(LIMIT + 1) == original:
                cursor = self.anchor.Clone()
                cursor.MoveEndpointByRange(self.start, cursor, self.end)
                self.check_input()
                cursor.Select()
        except Exception:
            pass
        finally:
            self.stage = stage

    def finish_word(self, old, target, new):
        cursor = self.live.Clone()
        if old[0] != sum(target):
            cursor = self.anchor.Clone()
            cursor.MoveEndpointByRange(self.start, cursor, self.end)
        self.check()
        if self.written.GetText(LIMIT + 1) != new:
            raise Unavailable()
        self.check_input()
        if not cursor.Compare(self.live):
            cursor.Select()
            self.wait_range(cursor, self.live)
        self.live, self.pos = cursor, old
        self.check()
        self.d.follow_word(self.target, new)
        restore_pointer(*self.pointer)

    def restore_selection(self, span, value):
        self.check()
        if self.written.GetText(LIMIT + 1) == value:
            self.check()
            self.written.Select()
            restore_pointer(*self.pointer)


class CursorInfo(c.Structure):
    _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("handle", w.HANDLE), ("point", w.POINT)]


def visible_pointer(user):
    info = CursorInfo()
    info.size = c.sizeof(info)
    if user.GetCursorInfo(c.byref(info)) and info.flags == 1:
        return info.point.x, info.point.y


def restore_pointer(user, before):
    if before is None:
        return
    info = CursorInfo()
    info.size = c.sizeof(info)
    if (user.GetCursorInfo(c.byref(info)) and info.flags == 0
            and before == (info.point.x, info.point.y)):
        # Zero relative motion. Never warp the pointer or change ShowCursor's counter.
        user.mouse_event(1, 0, 0, 0, 0)


class Keyboard(c.Structure):
    _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", c.c_size_t)]


class Payload(c.Union):
    _fields_ = [("key", Keyboard), ("mouse_padding", c.c_byte * (32 if c.sizeof(c.c_void_p) == 8 else 24))]


class Input(c.Structure):
    _fields_ = [("kind", w.DWORD), ("payload", Payload)]


def unicode_events(value):
    data = value.encode("utf-16-le")
    events = (Input * len(data))()
    for i in range(0, len(data), 2):
        code = int.from_bytes(data[i:i+2], "little")
        for j in (0, 1):
            events[i+j].kind = 1
            events[i+j].payload.key = Keyboard(0, code, 4 | (j * 2), 0, 0)
    return events
