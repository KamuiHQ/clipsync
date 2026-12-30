"""Portable tests. No actual keyboard hooks/clipboard/desktop on CI."""

import os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import Mock, patch
from contextlib import nullcontext

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clipsync as app
from layout_tools import (
    LayoutRuntime,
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


class Features(unittest.TestCase):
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
