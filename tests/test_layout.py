"""Portable tests. No actual keyboard hooks/clipboard/desktop on CI."""

import os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import Mock, patch
from contextlib import nullcontext

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clipsync as app
from layout_tools import (
    LayoutRuntime, EditCancellation,
    Unavailable,
    correction,
    converted,
    units,
    allowed_chord,
)
from layout_windows import Edit
from layout_macos import Editor


class Text:
    def __init__(self, text, span=None):
        self.text = text
        self.span = span or (units(text), 0)
        self.writes = 0

    def size(self):
        return units(self.text)

    def selection(self):
        return self.span

    def select(self, span):
        self.span = span

    def read(self, start, length):
        return self.text.encode("utf-16-le")[2 * start : 2 * (start + length)].decode(
            "utf-16-le"
        )

    def replace(self, span, value):
        assert self.span == span
        b = self.text.encode("utf-16-le")
        end = sum(span)
        self.text = (
            b[: 2 * span[0]] + value.encode("utf-16-le") + b[2 * end :]
        ).decode("utf-16-le")
        self.span = (span[0] + units(value), 0)
        self.writes += 1


def echo_worker(channel, stop):
    try:
        while True:
            target, expiry = channel.recv()
            channel.send((os.getpid(), stop.value))
    except EOFError:
        channel.close()


def stall_with_pipe(sender):
    import time
    time.sleep(15)


class Features(unittest.TestCase):
    def test_mac_selection_needs_no_range_write_or_parameterized_read(self):
        d = Mock()
        d.secure.return_value = False
        d.pid.side_effect = lambda o, p: setattr(p._obj, "value", 123) or 0
        d.foreground_id.return_value = 123
        d.equal.return_value = True
        d.owned.side_effect = nullcontext
        d.get.side_effect = lambda o, n, **kw: {
            "AXFocusedUIElement": 1, "AXRole": "AXTextField",
            "AXSelectedText": "ghbdtn vbh",
        }.get(n)
        d.text.side_effect = lambda v, n: v
        d.names = {"AXSelectedText": "text", "AXSelectedTextRange": "range"}
        d.writable.side_effect = lambda o, key, b: setattr(b._obj, "value", int(key == "text")) or 0
        d.string.side_effect = lambda s: s
        d.write.return_value = 0
        e = Editor(d, 1, 2, Mock())
        e.range = Mock(return_value=(4, 10))
        self.assertTrue(correction(e))
        d.param.assert_not_called()
        d.write.assert_called_once_with(1, "text", "привет мир")
        with self.assertRaises(Unavailable):
            e.select((1, 2))

    def test_mac_last_word_keeps_range_reads(self):
        field = Text("до ghbdtn ")
        d = Mock()
        d.names = {"AXStringForRange": "read", "AXSelectedTextRange": "move", "AXSelectedText": "write"}
        d.owned.side_effect = nullcontext
        d.pack.side_effect = lambda kind, ref: (ref._obj.location, ref._obj.length)
        d.string.side_effect = lambda s: s
        def read(o, key, span, out):
            out._obj.value = 1
            d.text.return_value = field.read(*span)
            return 0
        def write(o, key, value):
            if key == "move":
                field.select(value)
            else:
                field.replace(field.span, value)
            return 0
        d.param.side_effect, d.write.side_effect = read, write
        e = Editor(d, 1, 2, Mock())
        e.guard, e.require_write = Mock(), Mock()
        e.range, e.size = field.selection, field.size
        self.assertTrue(correction(e))
        self.assertEqual(field.text, "до привет ")
        self.assertEqual(field.span, (10, 0))
        d.get.assert_not_called()

    def test_windows_chords_and_mac_control(self):
        from layout_tools import native_action, clean_bindings, ModifierTap
        for platform, code, mods, vk in [
            ("mac", "Modifiers", ["ctrl"], -1),
            ("win", "Modifiers", ["ctrl", "shift"], -1),
            ("win", "Backquote", ["ctrl"], 192),
        ]:
            h = {"code": code, "mods": mods, platform: vk}
            s = clean_bindings({"correct_hotkey": h}, platform)
            gesture = ModifierTap()
            for m in mods:
                gesture.change(m, m, True)
            if vk == -1:
                for m in mods:
                    pressed = gesture.change(m, m, False)
            else:
                gesture.cancel()
                pressed = set(mods)
                self.assertIsNone(gesture.change("ctrl", "ctrl", False))
            self.assertEqual(native_action(s, platform, vk, pressed), "correct_hotkey")

    def test_windows_routing(self):
        from layout_windows import Windows, AutomationEdit
        d = Mock()
        d.focus.return_value = (1, 2, 3)
        for klass in ("MozillaWindowClass", "Chrome_WidgetWin_1", "QtWindow", "WebViewHost", "UnknownEditor"):
            d.name.side_effect = lambda h, b, n: setattr(b, "value", klass) or len(klass)
            self.assertIsInstance(Windows.capture(d), AutomationEdit)
        d.send.assert_not_called()

    def test_uia_guard(self):
        from layout_windows import AutomationEdit
        d = Mock()
        d.focus.return_value = (1, 2, 3)
        e = AutomationEdit(d, (1, 2, 3))
        e.api, e.types, e.pattern, e.element, e.provider = [Mock() for _ in range(5)]
        info = e.element.Current
        info.ProcessId, info.ControlType = 3, e.types.Edit
        info.IsPassword = True
        with self.assertRaises(Unavailable):
            e.current()
        info.IsPassword = False
        e.element.Equals.return_value = False
        with self.assertRaises(Unavailable):
            e.current()
        e.provider.GetSelection.assert_not_called()
        e.element.Equals.return_value = True
        r = Mock()
        e.provider.GetSelection.return_value = [r]
        r.GetAttributeValue.return_value = True
        with self.assertRaises(Unavailable):
            e.current()
        r.GetText.assert_not_called()

    def test_late_selection_accepts_only_requested_range(self):
        from layout_windows import AutomationEdit
        editor = AutomationEdit(Mock(), (10,20,30,30))
        old, word, other = Mock(), Mock(), Mock()
        for item in (old, word, other):
            item.Compare.side_effect = lambda rhs, item=item: rhs is item
        editor.current = Mock(side_effect=[old, None, word])
        self.assertIs(editor.wait_range(word, old), word)
        editor.current = Mock(side_effect=[other, word])
        with self.assertRaises(Unavailable):
            editor.wait_range(word, old)
        self.assertEqual(editor.current.call_count, 1)
        editor.current = Mock(side_effect=[old, Unavailable(), word])
        with self.assertRaises(Unavailable):
            editor.wait_range(word, old)
        self.assertEqual(editor.current.call_count, 2)
        editor.current = Mock(return_value=old)
        with patch("layout_windows.time.monotonic", side_effect=[0, .13]):
            with self.assertRaises(Unavailable):
                editor.wait_range(word, old)
        word.Select.assert_not_called()

    def test_selection_cleanup_preserves_user_changes(self):
        from layout_windows import AutomationEdit
        driver = Mock()
        editor = AutomationEdit(driver, (10,20,30,30))
        editor.start, editor.end = 0, 1
        editor.anchor = Mock()
        active, word = Mock(), Mock()
        editor.current = Mock(return_value=active)
        select = editor.anchor.Clone.return_value.Select
        for same, text in [(False, "qwerqwer"), (True, "different")]:
            active.Compare.return_value = same
            active.GetText.return_value = text
            editor.undo_temporary_range(word, "qwerqwer")
            select.assert_not_called()
        active.GetText.return_value = "qwerqwer"
        editor.stop = Mock(value=1)
        editor.undo_temporary_range(word, "qwerqwer")
        select.assert_not_called()
        editor.stop.value = 0
        driver.mouse_down.return_value = False
        editor.undo_temporary_range(word, "qwerqwer")
        select.assert_called_once()

    def test_uia_replacement(self):
        from layout_windows import Windows
        import ctypes

        class Span:
            def __init__(self, a, b):
                self.p = [a, b]

            def GetAttributeValue(self, key):
                return False

            def Clone(self):
                return Span(*self.p)

            def Compare(self, r):
                return self.p == r.p

            def CompareEndpoints(self, i, r, j):
                return self.p[i] - r.p[j]

            def MoveEndpointByUnit(self, i, unit, n):
                old = self.p[i]
                self.p[i] = min(len(field.text), max(0, old + n))
                return self.p[i] - old

            def MoveEndpointByRange(self, i, r, j):
                self.p[i] = r.p[j]

            def GetText(self, n):
                return field.text[slice(*self.p)][:n]

            def Select(self):
                if klass == "MozillaWindowClass" and not span:
                    # Selection is applied, but accessibility reports the old state
                    # for two reads. Even cleanup on a single retry would miss it.
                    field.pending = [field.span, field.span]
                field.select((self.p[0], self.p[1] - self.p[0]))

        def connect():
            e.start, e.end, e.char = 0, 1, 0
            e.api, e.types, e.pattern, e.element, e.provider = [Mock() for _ in range(5)]
            e.walker, e.value_pattern = Mock(), object()
            e.element.Equals.return_value = True
            info = e.element.Current
            info.IsEnabled, info.HasKeyboardFocus, info.IsPassword = True, True, False
            info.ControlType = getattr(e.types, kind)
            info.ProcessId, info.NativeWindowHandle = pid, 0
            host = e.walker.GetParent.return_value.Current
            host.NativeWindowHandle, host.ProcessId = 10, 30
            e.element.GetCurrentPropertyValue.return_value = False
            e.element.GetCurrentPattern.return_value.Current.IsReadOnly = False
            def selection():
                state = field.pending.pop(0) if getattr(field, "pending", None) else field.span
                return [Span(state[0], sum(state))]
            e.provider.GetSelection.side_effect = selection

        def send(count, events, size):
            self.assertEqual([event.payload.key.flags for event in events], [4,6]*(count//2))
            value = "".join(chr(events[i].payload.key.scan) for i in range(0, count, 2))
            # Model an editor that maps Latin input back to Cyrillic under RU.
            if not span and d.sound_state.return_value[2] == "RU" and value.isascii():
                value = converted(value)
            previous = field.span
            field.replace(field.span, value)
            if klass == "MozillaWindowClass" and not span:
                field.select(previous)  # editor keeps the corrected word highlighted
            return count

        for src, span, out in [
            ("до ghbdtn vbh ещё", (3, 10), "до привет мир ещё"),
            ("до ghbdtn ", None, "до привет "),
            ("Руддщ", None, "Hello"),
            ("ghbdtn", None, "привет"),
            ("qwerqwer", None, "йцукйцук"),
            ("ghbdtn, ", None, "привет, "),
        ]:
            for klass, kind, pid in [
                ("MozillaWindowClass", "Edit", 40),
                ("Chrome_WidgetWin_1", "Document", 41),
                ("QtWindow", "Edit", 30),
                ("WebViewHost", "Custom", 42),
                ("UnknownEditor", "ComboBox", 30),
            ]:
                with self.subTest(window=klass, kind=kind, selected=bool(span)):
                    field = Text(src, span)
                    d = Mock()
                    d.focus.return_value = (10, 20, 30, 30)
                    d.sound_state.return_value = (10, 1049, "RU") if src == "Руддщ" else (10, 1033, "EN")
                    def switch(initial):
                        self.assertEqual(field.span[1], 0)
                        self.assertEqual(initial, (10, 1049, "RU"))
                        d.sound_state.return_value = (10, 1033, "EN")
                        return 1033
                    d.switch.side_effect = switch
                    def follow(target, value):
                        d.sound_state.return_value = (10, 1033, "EN") if value.isascii() else (10, 1049, "RU")
                    d.follow_word.side_effect = follow
                    d.name.side_effect = lambda h, buf, n: setattr(buf, "value", klass) or len(klass)
                    e = Windows.capture(d)
                    e.connect = connect
                    with patch.object(ctypes, "WinDLL", create=True) as dll:
                        dll.return_value.GetAsyncKeyState.return_value = 0
                        dll.return_value.SendInput.side_effect = send
                        self.assertTrue(correction(e))
                    self.assertEqual(field.text, out)
                    self.assertEqual(field.writes, 1)
                    self.assertEqual(field.span, span or (len(out), 0))
                    if span:
                        d.follow_word.assert_not_called()
                    else:
                        d.follow_word.assert_called_once()
                        # Two more separate hotkey operations in the same editor.
                        for expected in (src, out):
                            e = Windows.capture(d)
                            e.connect = connect
                            with patch.object(ctypes, "WinDLL", create=True) as dll:
                                dll.return_value.GetAsyncKeyState.return_value = 0
                                dll.return_value.SendInput.side_effect = send
                                self.assertTrue(correction(e))
                            self.assertEqual(field.text, expected)
                            self.assertEqual(field.span, (len(expected), 0))
                        self.assertEqual(d.follow_word.call_count, 3)
                        self.assertEqual(field.writes, 3)
                        self.assertGreaterEqual(d.switch.call_count, 1)
                        field.replace(field.span, " ")
                        self.assertEqual(field.text, out + " ")

    def test_content_process_requires_actual_window(self):
        from layout_windows import AutomationEdit
        d = Mock()
        d.name.side_effect = AssertionError("No app-specific class checks")
        e = AutomationEdit(d, (10, 20, 30))
        e.element, e.walker = Mock(), Mock()
        parent = Mock()
        e.walker.GetParent.side_effect = lambda node: parent if node is e.element else None
        parent.Current.NativeWindowHandle = 10
        parent.Current.ProcessId = 30
        self.assertTrue(e.belongs_to_window(99))
        parent.Current.NativeWindowHandle = 11
        self.assertFalse(e.belongs_to_window(99))
        parent.Current.NativeWindowHandle = 10
        parent.Current.ProcessId = 31
        self.assertFalse(e.belongs_to_window(99))

    def test_missing_range_attribute_checks_field(self):
        from layout_windows import AutomationEdit
        e = AutomationEdit(Mock(), (10, 20, 30))
        e.guard, e.provider, e.api, e.pattern, e.element = [Mock() for _ in range(5)]
        e.value_pattern = object()
        span = Mock()
        e.provider.GetSelection.return_value = [span]
        span.GetAttributeValue.return_value = e.api.NotSupported
        flags = e.element.GetCurrentPattern.return_value.Current
        flags.IsReadOnly = False
        self.assertIs(e.current(), span)
        flags.IsReadOnly = True
        with self.assertRaises(Unavailable):
            e.current()
        flags.IsReadOnly = False
        for value in [True, None, object()]:
            span.GetAttributeValue.return_value = value
            with self.assertRaises(Unavailable):
                e.current()
        span.GetText.assert_not_called()

    def test_hosted_window_focus(self):
        from layout_windows import Windows
        d = Mock()
        d.foreground.return_value = 10
        def thread(hwnd, ref):
            ref._obj.value = 30 if hwnd == 10 else 40
            return 5
        d.thread.side_effect = thread
        d.gui.side_effect = lambda tid, g: setattr(g._obj, "focus", 20) or True
        d.child.return_value = True
        self.assertEqual(Windows.focus(d), (10, 20, 30, 40))
        d.child.assert_called_with(10, 20)
        d.child.return_value = False
        with self.assertRaises(Unavailable):
            Windows.focus(d)
        d.child.return_value = True
        d.foreground.side_effect = [10, 11]
        with self.assertRaises(Unavailable):
            Windows.focus(d)

    def test_hosted_editor_and_protected_controls(self):
        from layout_windows import AutomationEdit
        target = (10, 20, 30, 40)
        d = Mock()
        d.focus.return_value = target
        e = AutomationEdit(d, target)
        e.api, e.types, e.element, e.walker, e.provider, e.pattern = [Mock() for _ in range(6)]
        e.value_pattern = object()
        e.element.Equals.return_value = True
        e.walker.GetParent.return_value = None
        info = e.element.Current
        info.HasKeyboardFocus = info.IsEnabled = True
        info.IsPassword = False
        info.NativeWindowHandle, info.ProcessId = 20, 40
        e.provider.GetSelection.return_value = [Mock()]
        span = e.provider.GetSelection.return_value[0]
        span.GetAttributeValue.return_value = False
        flags = e.element.GetCurrentPattern.return_value.Current
        flags.IsReadOnly = False
        e.element.GetCurrentPropertyValue.return_value = False
        for kind in (e.types.Edit, e.types.Document, e.types.Custom, e.types.ComboBox):
            info.ControlType = kind
            self.assertIs(e.current(), span)
            for key, bad in [("IsPassword", True), ("HasKeyboardFocus", False),
                             ("IsEnabled", False), ("NativeWindowHandle", 21),
                             ("ProcessId", 41)]:
                good = getattr(info, key)
                setattr(info, key, bad)
                with self.assertRaises(Unavailable):
                    e.current()
                setattr(info, key, good)
        for kind in (e.types.ComboBox, e.types.Custom):
            info.ControlType = kind
            for protected, readonly in [(True, False), (None, False), (False, True)]:
                e.element.GetCurrentPropertyValue.return_value = protected
                flags.IsReadOnly = readonly
                with self.assertRaises(Unavailable):
                    e.current()
        info.ControlType = e.types.Button
        with self.assertRaises(Unavailable):
            e.current()
        span.GetText.assert_not_called()

    def test_windows_single_key_actions(self):
        from layout_tools import ModifierTap, clean_bindings, native_action
        for action in ("correct_hotkey", "layout_hotkey"):
            for mod in ("ctrl", "shift"):
                h = dict(code="Modifiers", win=-1, mac=-1, mods=[mod])
                settings = clean_bindings({action: h}, "win")
                tap = ModifierTap()
                self.assertIsNone(tap.change(1, mod, True))
                self.assertEqual(native_action(settings, "win", -1, tap.change(1, mod, False)), action)
                tap.change(1, mod, True)
                tap.cancel()
                self.assertIsNone(tap.change(1, mod, False))
        self.assertFalse(allowed_chord(h, "mac"))
        for i in range(1, 12):
            self.assertTrue(allowed_chord(dict(code=f"F{i}", mods=[], win=111+i), "win"))

    def test_win_ctrl_yo_physical_key(self):
        from types import SimpleNamespace
        from layout_tools import ModifierTap
        import ctypes
        controller = app.UIController.__new__(app.UIController)
        controller.tap = ModifierTap()
        controller.recording = False
        controller.settings = {"correct_hotkey": dict(code="Backquote", mods=["ctrl"], win=192, mac=50)}
        controller.layout = Mock()
        keyboard = Mock()
        with (patch.object(app, "MAC", False),
              patch.dict(sys.modules, {"pynput": SimpleNamespace(keyboard=keyboard)}),
              patch.object(ctypes, "windll", create=True) as dll):
            dll.user32.GetAsyncKeyState.side_effect = lambda vk: 0x8000 if vk == 17 else 0
            controller.start_hotkey(Mock())
            callback = keyboard.Listener.call_args.kwargs["win32_event_filter"]
            for vk in [192, 222]:
                key = SimpleNamespace(vkCode=vk, scanCode=0x29)
                callback(0x100, key)
                callback(0x100, key)
                callback(0x101, key)
            self.assertEqual(controller.layout.fire.call_count, 2)
            controller.layout.fire.assert_called_with("correct_hotkey")
            callback(0x100, SimpleNamespace(vkCode=222, scanCode=0x28))
            self.assertEqual(controller.layout.fire.call_count, 2)

    def test_mixed_selection_roundtrip(self):
        e = Text("🪴 Ghbdtn, Руддщ! абв", (3, 14))
        self.assertTrue(correction(e))
        self.assertEqual(e.text, "🪴 Привет, Hello! абв")
        self.assertEqual(e.span, (3, 14))
        self.assertTrue(correction(e))
        self.assertEqual(e.text, "🪴 Ghbdtn, Руддщ! абв")
        self.assertEqual(e.span, (3, 14))

    def test_mac_restores_selected_range_not_new_cursor(self):
        from layout_macos import Editor
        for changed in (False, True):
            field = Text("до ghbdtn после", (3, 6))
            e = Editor(Mock(), 1, 2, Mock())
            e.selection, e.select, e.read = field.selection, field.select, field.read
            e.require_write = Mock()
            def replace(span, value):
                field.replace(span, value)
                if changed:
                    field.select((0, 2))
            e.replace = replace
            self.assertTrue(correction(e))
            self.assertEqual(field.text, "до привет после")
            self.assertEqual(field.span, (0, 2) if changed else (3, 6))
            self.assertEqual(field.writes, 1)

    def test_mac_changed_mouse_or_keys_abort_before_read(self):
        e = Editor(Mock(), 1, 2, Mock())
        e.stamp = (1, 2, 3)
        e.d.input_stamp.return_value = (1, 3, 3)
        with self.assertRaises(Unavailable):
            e.guard()
        e.d.get.assert_not_called()

    def test_win_empty_selection_retries_then_uses_only_active_caret(self):
        from layout_windows import NativeRanges
        p, v2, caret = Mock(), Mock(), Mock()
        empty, one = Mock(Length=0), Mock(Length=1)
        p.GetSelection.side_effect = [empty, one]
        r = NativeRanges(p, v2)
        self.assertEqual(r.GetSelection(), [one.GetElement.return_value])
        v2.GetCaretRange.assert_not_called()
        p.GetSelection.side_effect = None
        p.GetSelection.return_value = empty
        for active, ends, ok in ((True,0,True), (True,1,False), (False,0,False)):
            v2.GetCaretRange.return_value = (active, caret)
            caret.CompareEndpoints.return_value = ends
            self.assertEqual(r.GetSelection(), [caret] if ok else [])
        p.GetSelection.return_value = Mock(Length=2)
        v2.reset_mock()
        with self.assertRaises(Unavailable):
            r.GetSelection()
        v2.GetCaretRange.assert_not_called()

    def test_win_new_input_cancels(self):
        from layout_windows import AutomationEdit
        d = Mock()
        e = AutomationEdit(d, (1,2,3,3))
        e.stop = Mock(value=0)
        d.mouse_down.return_value = False
        d.input_tick.side_effect = [300, 301]
        e.check_input()
        e.check_input()
        d.input_tick.assert_not_called()
        d.mouse_down.return_value = True
        with self.assertRaises(Unavailable):
            e.check_input()
        d.mouse_down.return_value = False
        e.stop.value = 1
        with self.assertRaises(Unavailable):
            e.guard()
        d.focus.assert_not_called()

    def test_worker_reuse_and_cancel(self):
        from layout_windows import EditWorker
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        proxy = Mock(wraps=ctx)
        def create(**kwargs):
            return ctx.Process(target=echo_worker, args=kwargs["args"], daemon=True)
        proxy.Process.side_effect = create
        worker = EditWorker(proxy)
        self.addCleanup(worker.close)
        first = worker.run((1,2,3,3), EditCancellation(), lambda: False)
        signal = EditCancellation()
        signal.set()
        self.assertIsNone(worker.run((1,2,3,3), signal, lambda: False)[1])
        self.assertEqual(first, worker.run((1,2,3,3), EditCancellation(), lambda: False))
        self.assertEqual(proxy.Process.call_count, 1)
        self.assertEqual(first[1], 0)

    def test_worker_receives_cancel_during_startup(self):
        from layout_windows import EditWorker
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        proxy = Mock(wraps=ctx)
        signal = EditCancellation()
        def create(**kwargs):
            signal.set()
            return ctx.Process(target=echo_worker, args=kwargs["args"], daemon=True)
        proxy.Process.side_effect = create
        worker = EditWorker(proxy)
        self.addCleanup(worker.close)
        self.assertIsNone(worker.run((1,2,3,3), signal, lambda: False)[1])

    def test_reverse_waits_for_layout_before_edit(self):
        from layout_windows import AutomationEdit
        d = Mock()
        e = AutomationEdit(d, (10, 20, 30, 30))
        e.check = Mock()
        ru, en = (10, 1049, "RU"), (10, 1033, "EN")
        d.sound_state.side_effect = [ru, ru, en]
        d.switch.return_value = 1033
        self.assertEqual(e.prepare_english("привет", "ghbdtn"), (ru, en))
        d.switch.assert_called_once_with(ru)
        d.sound_state.side_effect = [ru, (11, 1033, "EN")]
        e._replace_word = Mock()
        with self.assertRaises(Unavailable):
            e.replace_word((0, 6), "привет", "ghbdtn")
        e._replace_word.assert_not_called()
        d.sound_state.side_effect = [en]
        self.assertIsNone(e.prepare_english("привет", "ghbdtn"))
        self.assertIsNone(e.prepare_english("ghbdtn", "привет"))

    def test_word_language_follows_output(self):
        from layout_windows import Windows
        target = (10,20,30,30)
        for lang, word, switch in [("EN","привет",True),("RU","Hello",True),
                                   ("RU","привет",False),("EN","Hello",False),
                                   ("EN","!!!",False),(None,"Hello",False)]:
            driver = Mock()
            driver.focus.return_value = target
            driver.sound_state.return_value = (10, 1, lang)
            Windows.follow_word(driver, target, word)
            self.assertEqual(driver.switch.called, switch)
            driver.switch.reset_mock()
            driver.focus.return_value = (11,20,30,30)
            Windows.follow_word(driver, target, word)
            driver.switch.assert_not_called()

    def test_pointer_no_warp(self):
        from layout_windows import restore_pointer
        user = Mock()
        user.GetCursorInfo.return_value = 1
        restore_pointer(user, None)
        restore_pointer(user, (1,2))
        user.mouse_event.assert_not_called()
        restore_pointer(user, (0,0))
        user.mouse_event.assert_called_once_with(1, 0, 0, 0, 0)

    def test_native_word_caret_before_space(self):
        for suffix in ("", " ", ", "):
            field = Text("привет"+suffix, (0,6))
            field.d, field.target = Mock(), (1,2,3,3)
            Edit.finish_word(field, (6+len(suffix),0), (0,6), "привет")
            field.replace(field.span, " ")
            self.assertEqual(field.text, "привет"+suffix+" ")
            field.d.follow_word.assert_called_once_with(field.target, "привет")

    def test_worker_timeout_reaps_stalled_process(self):
        import multiprocessing as mp
        from layout_windows import EditWorker
        context = mp.get_context("spawn")
        proxy = Mock(wraps=context)
        def stall(**kwargs):
            return context.Process(target=stall_with_pipe, args=(kwargs["args"][0],), daemon=True)
        proxy.Process.side_effect = stall
        before = {p.pid for p in mp.active_children()}
        result, sound = EditWorker(proxy).run((1,2,3,3), EditCancellation(), lambda: False, timeout=.1)
        self.assertIn("вовремя", result)
        self.assertIsNone(sound)
        self.assertEqual({p.pid for p in mp.active_children()} - before, set())

    def test_extended_fields_opt_in(self):
        from layout_windows import Windows, AutomationEdit
        d = Mock()
        target = d.focus.return_value = (1,2,3,3)
        d.mouse_down.return_value = False
        d.capture.return_value = AutomationEdit(d, target)
        with patch("layout_windows.EditWorker") as worker:
            self.assertIsNone(Windows.correct(d, target, 112)[1])
            worker.assert_not_called()

    def test_win_no_duplicate_work_or_hook_wait(self):
        import threading
        ready, proceed = threading.Event(), threading.Event()
        rt = LayoutRuntime(lambda: {"correct_hotkey": {"win": -1}}, "win")
        d = rt.driver = Mock()
        d.focus.return_value = (1,2,3,3)
        def blocking(*args):
            ready.set()
            proceed.wait(2)
            return "ok", None
        d.correct.side_effect = blocking
        rt.fire("correct_hotkey")
        self.assertTrue(ready.wait(1))
        for _ in range(100):
            rt.fire("correct_hotkey")
        proceed.set()
        self.assertTrue(rt.lock.acquire(timeout=1))
        rt.lock.release()
        self.assertEqual(d.correct.call_count, 1)
        d.capture.assert_not_called()
        self.assertEqual(rt.result, "ok")

    def test_win_drag_is_not_modifier_tap(self):
        from types import SimpleNamespace
        from layout_tools import ModifierTap
        import ctypes
        controller = app.UIController.__new__(app.UIController)
        controller.tap = ModifierTap()
        controller.recording = False
        controller.settings = {"correct_hotkey": dict(code="Modifiers", mods=["shift"], win=-1, mac=-1)}
        controller.layout = Mock()
        keyboard = Mock()
        with (patch.object(app, "MAC", False),
              patch.dict(sys.modules, {"pynput": SimpleNamespace(keyboard=keyboard)}),
              patch.object(ctypes, "windll", create=True) as dll):
            pos = iter((10, 70, 90, 90))
            dll.user32.GetCursorPos.side_effect = lambda ref: setattr(ref._obj, "x", next(pos)) or 1
            dll.user32.GetAsyncKeyState.return_value = 0
            controller.start_hotkey(Mock())
            callback = keyboard.Listener.call_args.kwargs["win32_event_filter"]
            for count in (0,1):
                for msg in (0x100,0x101):
                    callback(msg, SimpleNamespace(vkCode=0xA0))
                self.assertEqual(controller.layout.fire.call_count, count)

    def test_win_f1_three_taps_no_autorepeat(self):
        from types import SimpleNamespace
        from layout_tools import ModifierTap
        import ctypes
        ctl = app.UIController.__new__(app.UIController)
        ctl.tap, ctl.recording = ModifierTap(), False
        ctl.settings = {"correct_hotkey": dict(code="F1", mods=[], win=112, mac=122)}
        ctl.layout = LayoutRuntime(lambda: ctl.settings, "win")
        d = ctl.layout.driver = Mock()
        d.focus.return_value = (10, 20, 30, 30)
        field = Text("ghbdtn")
        def edit(target, vk, extended, cancel):
            self.assertEqual(vk, 112)
            self.assertFalse(cancel())
            self.assertTrue(correction(field))
            return "ok", None
        d.correct.side_effect = edit
        keyboard = Mock()
        with (patch.object(app, "MAC", False),
              patch.dict(sys.modules, {"pynput": SimpleNamespace(keyboard=keyboard)}),
              patch.object(ctypes, "windll", create=True) as dll):
            dll.user32.GetAsyncKeyState.return_value = 0
            ctl.start_hotkey(Mock())
            callback = keyboard.Listener.call_args.kwargs["win32_event_filter"]
            key = SimpleNamespace(vkCode=112, scanCode=59)
            for expected in ("привет", "ghbdtn", "привет"):
                callback(0x100, key)
                callback(0x100, key)
                callback(0x101, key)
                self.assertTrue(ctl.layout.lock.acquire(timeout=1))
                ctl.layout.lock.release()
                self.assertEqual(ctl.layout.result, "ok")
                self.assertEqual(field.text, expected)
                self.assertEqual(field.span, (6,0))
            self.assertEqual(field.writes, 3)

    def test_win_physical_chord_survives_layout_change(self):
        import ctypes
        from types import SimpleNamespace
        from layout_tools import ModifierTap
        controller = app.UIController.__new__(app.UIController)
        controller.tap = ModifierTap()
        controller.recording = False
        controller.settings = {"correct_hotkey": dict(code="Backquote", mods=["ctrl"], win=192, mac=50)}
        controller.layout = Mock(cancel_edit=None)
        keyboard = Mock()
        with (patch.object(app, "MAC", False),
              patch.dict(sys.modules, {"pynput": SimpleNamespace(keyboard=keyboard)}),
              patch.object(ctypes, "windll", create=True) as dll):
            dll.user32.GetAsyncKeyState.side_effect = lambda vk: 0x8000 if vk == 17 else 0
            controller.start_hotkey(Mock())
            callback = keyboard.Listener.call_args.kwargs["win32_event_filter"]
            for idx, (down, up) in enumerate([(192, 226), (192, 192), (226, 192), (226, 226)], 1):
                key = SimpleNamespace(vkCode=down, scanCode=0x29)
                callback(0x100, key)
                callback(0x100, key)
                callback(0x101, SimpleNamespace(vkCode=up, scanCode=0x29))
                self.assertEqual(controller.layout.fire.call_count, idx)

    def test_windows_native_provider_without_dotnet(self):
        from layout_windows import AutomationEdit
        from types import SimpleNamespace
        host = (10, 20, 30, 30)
        d, client, raw, pattern, span = [Mock() for _ in range(5)]
        d.focus.return_value = host
        client.GetFocusedElement.return_value = raw
        client.CompareElements.side_effect = lambda a,b: a is b
        raw.CurrentProcessId = 30
        raw.CurrentHasKeyboardFocus = raw.CurrentIsEnabled = True
        raw.CurrentIsPassword = False
        raw.CurrentControlType = 50004
        text = Mock()
        raw.GetCurrentPattern.side_effect = lambda kind: text if kind == 10014 else None
        text.QueryInterface.return_value = pattern
        arr = Mock(Length=1)
        arr.GetElement.return_value = span
        pattern.GetSelection.return_value = arr
        span.GetAttributeValue.return_value = False
        uia = SimpleNamespace(CUIAutomation=object(), IUIAutomation=object(),
                              IUIAutomationTextPattern=object())
        modules = {"comtypes": SimpleNamespace(COMError=OSError),
                   "comtypes.client": SimpleNamespace(CreateObject=lambda *a, **kw: client, GetModule=Mock()),
                   "comtypes.gen": SimpleNamespace(UIAutomationClient=uia)}
        with patch.dict(sys.modules, modules):
            editor = AutomationEdit(d,host)
            editor.connect()
            self.assertIs(editor.current(), span)
            span.GetAttributeValue.assert_called_once_with(40015)
            raw.CurrentIsPassword = True
            with self.assertRaises(Unavailable):
                editor.current()
            self.assertEqual(pattern.GetSelection.call_count, 1)

    def test_windows_ordinary_typing_never_queries_editor(self):
        from types import SimpleNamespace
        from layout_tools import ModifierTap
        import ctypes
        c = app.UIController.__new__(app.UIController)
        c.tap, c.recording, c.layout = ModifierTap(), False, Mock()
        c.settings = {"correct_hotkey": dict(code="Backquote", mods=["ctrl"], win=192, mac=50)}
        keyboard = Mock()
        with (patch.object(app, "MAC", False),
              patch.dict(sys.modules, {"pynput": SimpleNamespace(keyboard=keyboard)}),
              patch.object(ctypes, "windll", create=True) as dll):
            c.start_hotkey(Mock())
            callback = keyboard.Listener.call_args.kwargs["win32_event_filter"]
            import threading
            pending = c.layout.cancel_edit = threading.Event()
            callback(0x101, SimpleNamespace(vkCode=192, scanCode=41))
            callback(0x100, SimpleNamespace(vkCode=231, scanCode=20, flags=16))
            self.assertFalse(pending.is_set())
            key = SimpleNamespace(vkCode=65, scanCode=30)
            callback(0x100, key)
            self.assertTrue(pending.is_set())
            c.layout.cancel_edit = None
            for _ in range(10000):
                callback(0x100, key)
                callback(0x101, key)
            dll.user32.GetAsyncKeyState.assert_not_called()
            c.layout.fire.assert_not_called()
            c.layout.backend.assert_not_called()

    def test_message(self):
        self.assertEqual(
            converted("ghjdthm 'njn htgjpbnjhbq"), "проверь этот репозиторий"
        )
        self.assertEqual(converted("Руддщ"), "Hello")
        self.assertEqual(converted("Ghbdtn"), "Привет")

    def test_last_word_trailing(self):
        for t in ("", " ", ", ", "!"):
            e = Text("🪴 до ghbdtn" + t)
            self.assertTrue(correction(e))
            self.assertEqual(e.text, "🪴 до привет" + t)
            self.assertEqual(e.span, (units(e.text), 0))

    def test_midword_does_not_cut_word(self):
        e = Text("ghbdtn", (3, 0))
        self.assertFalse(correction(e))
        self.assertEqual(e.text, "ghbdtn")

    def test_selection_priority(self):
        e = Text("🙂 ghbdtn vbh хвост", (3, 10))
        self.assertTrue(correction(e))
        self.assertEqual(e.text, "🙂 привет мир хвост")

    def test_selection_ru_to_en(self):
        e = Text("Руддщ цщкдв", (0, 11))
        self.assertTrue(correction(e))
        self.assertEqual(e.text, "Hello world")

    def test_no_guess(self):
        for text in ("", " ", "12345", "мixed", "a" * 257, "\n"):
            e = Text(text)
            self.assertFalse(correction(e))
            self.assertEqual(e.writes, 0)
        e = Text("a" * 4097, (0, 4097))
        self.assertFalse(correction(e))

    def test_stale_selection(self):
        e = Text("ghbdtn")
        e.selection = Mock(side_effect=[(6, 0), (3, 0)])
        self.assertFalse(correction(e))
        self.assertEqual(e.writes, 0)

    def test_changed_range_contents(self):
        e = Text("ghbdtn", (0, 6))
        e.read = Mock(side_effect=["ghbdtn", "abcdef"])
        self.assertFalse(correction(e))
        self.assertEqual(e.writes, 0)

    def test_unwritable(self):
        e = Text("ghbdtn")
        e.replace = Mock(side_effect=Unavailable())
        with self.assertRaises(Unavailable):
            correction(e)
        self.assertEqual(e.span, (6, 0))
        self.assertEqual(e.text, "ghbdtn")

    def test_win_protected_or_unsupported_before_content(self):
        for style, mask, klass in (
            (0x20, 0, "Edit"),
            (0x800, 0, "Edit"),
            (1, 42, "Edit"),
            (1, 0, "Chrome_WidgetWin_1"),
        ):
            target = (1, 2, 3)
            d = Mock()
            d.focus.return_value = target
            d.style.return_value = style
            d.name.side_effect = lambda h, b, n: (
                setattr(b, "value", klass) or len(klass)
            )
            e = Edit(d, target)
            e.msg = Mock(return_value=mask)
            with self.assertRaises(Unavailable):
                e.read(0, 3)
            self.assertFalse(any(call.args[0] == 0xC4 for call in e.msg.call_args_list))

    def test_mac_secure_before_content(self):
        d = Mock()
        d.secure.return_value = True
        e = Editor(d, 1, 2, Mock())
        with self.assertRaises(Unavailable):
            e.read(0, 3)
        d.param.assert_not_called()

    def test_mac_secure_subrole_before_content(self):
        d = Mock()
        d.secure.return_value = False
        d.pid.side_effect = lambda o, p: setattr(p._obj, "value", 123) or 0
        d.foreground_id.return_value = 123
        d.equal.return_value = True
        d.owned.side_effect = nullcontext
        d.get.side_effect = lambda o, n, **kw: {
            "AXFocusedUIElement": 1,
            "AXRole": "AXTextField",
            "AXSubrole": "AXSecureTextField",
        }[n]
        d.text.side_effect = lambda v, n: v
        with self.assertRaises(Unavailable):
            Editor(d, 1, 2, Mock()).read(0, 6)
        d.param.assert_not_called()

    def test_runtime_indicator_sound_independent(self):
        opts = {}
        r = LayoutRuntime(lambda: opts, "win")
        r.driver = Mock()
        self.assertIsNone(r.tick())
        r.driver.sound_state.assert_not_called()
        opts["layout_indicator"] = True
        r.driver.sound_state.return_value = (1, 1, "EN")
        self.assertEqual(r.tick(), "EN")
        r.driver.sound_state.return_value = (1, 2, "RU")
        self.assertEqual(r.tick(), "RU")
        r.driver.play.assert_not_called()
        opts["layout_sound"] = True
        r.tick()
        r.driver.play.assert_not_called()
        r.driver.sound_state.return_value = (1, 1, "EN")
        r.tick()
        r.tick()
        r.driver.play.assert_called_once()
        r.driver.sound_state.return_value = (2, 2, "RU")
        r.tick()
        r.driver.play.assert_called_once()
        opts["layout_indicator"] = False
        self.assertIsNone(r.tick())

    def test_render_at_tray_size(self):
        from PIL import Image

        raw = app.make_icon(app.GREEN)
        self.assertEqual(raw.tobytes(), app.make_icon(app.GREEN, None).tobytes())
        en, ru = (
            app.make_icon(app.GREEN, k).resize((16, 16), Image.Resampling.NEAREST)
            for k in ("EN", "RU")
        )
        self.assertNotEqual(en.tobytes(), ru.tobytes())
        for img in (en, ru):
            self.assertGreater(
                sum(
                    1
                    for px in (
                        img.getpixel((x, y)) for x in range(16) for y in range(16)
                    )
                    if px[:3] == (255, 255, 255)
                ),
                25,
            )

    def test_actual_settings_and_dispatch(self):
        with (
            tempfile.TemporaryDirectory() as td,
            patch.object(app, "CONFIG_PATH", Path(td) / "config.json"),
            patch.object(app, "APP_DIR", Path(td)),
        ):
            app.save_config({"id": "test", "name": "test", "code": "TEST-2345"})
            c = app.UIController(
                clip=app.FakeClipboard(), history=app.History(Path(td) / "h.db")
            )
            api = app.WebApi(c)
            h = {"code": "F8", "mac": 100, "win": 119, "mods": [], "label": "F8"}
            self.assertIsNone(c.settings["correct_hotkey"])
            settings = api.save_settings(
                {"correct_hotkey": h, "layout_indicator": True}
            )
            self.assertTrue(settings["layout_indicator"])
            self.assertEqual(c.hotkey_action(h["win"], set()), "correct_hotkey")
            self.assertTrue(api.set_recording(True))
            self.assertIsNone(c.hotkey_action(119, set()))
            api.set_recording(False)
            hk = c.settings["hotkey"]
            api.save_settings({"correct_hotkey": hk})
            self.assertEqual(c.hotkey_action(hk["win"], set(hk["mods"])), "hotkey")
            self.assertIsNone(c.settings["correct_hotkey"])
            api.save_settings({"correct_hotkey": None, "layout_indicator": False})
            self.assertIsNone(c.hotkey_action(119, set()))
            self.assertEqual(c.history.items(), [])
            self.assertIsNone(c.clip.item)

    def test_modifier_taps(self):
        from layout_tools import ModifierTap
        tap = ModifierTap()
        for chord in [("ctrl",), ("ctrl","shift"), ("shift","cmd")]:
            for name in chord:
                self.assertIsNone(tap.change(name, name, True))
            for name in reversed(chord):
                result = tap.change(name, name, False)
            self.assertEqual(result, set(chord))
            for name in chord:
                tap.change(name, name, True)
            tap.cancel()  # ordinary key such as C or V
            for name in chord:
                self.assertIsNone(tap.change(name, name, False))
        tap.change(1, "ctrl", True)
        tap.started -= 2
        self.assertIsNone(tap.change(1, "ctrl", False))

    def test_assignments(self):
        from layout_tools import clean_bindings, native_action
        for platform,first in [("mac","cmd"),("win","ctrl")]:
            one = dict(code="Modifiers", mods=["ctrl"], mac=-1, win=-1)
            pair = dict(one, mods=[first,"shift"])
            s = clean_bindings(dict(correct_hotkey=one, layout_hotkey=pair),platform)
            self.assertEqual(native_action(s,platform,-1,{"ctrl"}),"correct_hotkey")
            self.assertEqual(native_action(s,platform,-1,{first,"shift"}),"layout_hotkey")
            self.assertTrue(allowed_chord(dict(one,code="Backquote",win=192,mac=50),platform))
            s = clean_bindings(dict(correct_hotkey=one, layout_hotkey=one),platform)
            self.assertIsNone(s["layout_hotkey"])

    def test_feedback(self):
        from layout_tools import sound_file
        import wave
        sounds = []
        for word in ("ghbdtn","Руддщ","1234"):
            correction(Text(word),on_done=sounds.append)
        self.assertEqual(sounds,["to_ru","to_en"])
        for name in sounds + ["switch"]:
            with wave.open(sound_file(name)) as wav:
                self.assertLess(wav.getnframes()/wav.getframerate(),0.35)

    def test_win_native_switch_does_not_toggle_back(self):
        from layout_windows import Windows
        d = Mock()
        d.sound_state.return_value = (1,1049,"RU")
        Windows.switch(d,(1,1033,"EN"))
        d.post.assert_not_called()

    def test_system_shortcuts_remain_free(self):
        h = lambda code, mods: {"code": code, "win": 40, "mac": 42, "mods": mods}
        for case in (
            h("Space", ["win"]),
            h("KeyA", []),
            h("KeyV", ["ctrl"]),
            h("KeyE", ["ctrl", "alt"]),
            h("KeyA", ["shift"]),
        ):
            self.assertFalse(allowed_chord(case, "win"))
        self.assertFalse(allowed_chord(h("Space", ["ctrl"]), "mac"))
        self.assertTrue(allowed_chord(h("F7", []), "win"))


if __name__ == "__main__":
    unittest.main()
