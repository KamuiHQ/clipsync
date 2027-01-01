"""Optional GUI smoke on a temporary headless Chromium profile; no native OS input."""

import os, sys, tempfile, shutil
from pathlib import Path
from unittest.mock import patch
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clipsync as cs


def run(page, os_name):
    with (
        tempfile.TemporaryDirectory() as td,
        patch.object(cs, "CONFIG_PATH", Path(td) / "config.json"),
        patch.object(cs, "APP_DIR", Path(td)),
        patch.object(cs, "MAC", os_name == "mac"),
        patch.object(cs, "access_ok", return_value=True),
    ):
        cs.save_config({"id": "test", "code": "TEST-2345", "name": "test"})
        ctl = cs.UIController(
            clip=cs.FakeClipboard(), history=cs.History(Path(td) / "history.db")
        )
        api = cs.WebApi(ctl)
        page.expose_function("statusNative", api.get_status)
        page.expose_function("saveNative", api.save_settings)
        page.expose_function("recordNative", api.set_recording)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(Path(cs.__file__).with_name("ui.html").as_uri())
        page.evaluate(
            "window.pywebview={api:{get_status:window.statusNative,save_settings:window.saveNative,set_recording:window.recordNative}}"
        )
        state = ctl.state("settings")
        page.evaluate("data => app.open(data)", state)
        assert page.locator("#correctKey").inner_text() == "Назначить"
        page.locator("#correctKey").click()
        page.keyboard.press("F8")
        page.wait_for_function(
            "document.getElementById('correctKey').textContent === 'F8'"
        )
        page.wait_for_timeout(150)
        assert ctl.settings["correct_hotkey"]["code"] == "F8" and not ctl.recording
        if os_name == "mac":
            page.locator("#layoutKey").click()
            page.keyboard.press("F8")
            assert "уже назначено" in page.locator("#toast").inner_text()
            page.keyboard.press("F7")
            page.wait_for_timeout(100)
            assert ctl.settings["layout_hotkey"]["code"] == "F7"
            page.locator("[data-unbind=layout_hotkey]").click()
        else:
            page.locator("#layoutKey").click()
            page.keyboard.press("Control+Shift")
            page.wait_for_function("document.getElementById('layoutKey').textContent === 'Ctrl+Shift'")
            page.locator("[data-unbind=layout_hotkey]").click()
        page.locator("[data-unbind=correct_hotkey]").click()
        for binding, combo, label in [
            ("correct", "Control", "⌃" if os_name=="mac" else "Ctrl"),
            ("layout", "Meta+Shift" if os_name=="mac" else "Control+Shift", "⇧⌘" if os_name=="mac" else "Ctrl+Shift"),
            ("correct", "Control+Backquote", "⌃`" if os_name=="mac" else "Ctrl+Ё"),
        ]:
            page.locator("#"+binding+"Key").click()
            page.keyboard.press(combo)
            page.wait_for_function("([id,label])=>document.getElementById(id).textContent===label",arg=[binding+"Key",label])
            page.wait_for_timeout(150)
            assert ctl.settings[binding+"_hotkey"]["label"]==label
            page.locator("[data-unbind="+binding+"_hotkey]").click()
            page.wait_for_timeout(100)
        if os_name == "win":
            assert not page.locator("[data-single], #ctrlYo").count()
            page.locator("#correctKey").click()
            page.keyboard.press("Shift")
            page.wait_for_function("document.getElementById('correctKey').textContent === 'Shift'")
            page.wait_for_timeout(150)
            assert ctl.settings["correct_hotkey"]["mods"] == ["shift"]
            page.locator("[data-unbind=correct_hotkey]").click()
            page.evaluate('app.setStatus({correction:"Текст исправлен"})')
            assert "Текст исправлен" in page.locator("#correctionState").inner_text()
            page.evaluate('app.setStatus({correction:""})')
            assert not page.locator("#correctionState").inner_text()
        for key in ("layout_sound", "layout_indicator"):
            page.locator("label.switch:has(input[data-k=" + key + "])").click()
        page.wait_for_timeout(120)
        assert (
            ctl.settings["correct_hotkey"] is None
            and ctl.settings["layout_hotkey"] is None
        )
        assert ctl.settings["layout_sound"] and ctl.settings["layout_indicator"]
        page.evaluate("data=>app.open(data)", ctl.state("settings"))
        assert page.locator("input[data-k=layout_indicator]").is_checked()
        page.evaluate("""() => {
            window.replies = [];
            window.pywebview.api.reply_update = async (id, action) => { replies.push([id,action]); return true; };
            app.offer({id:"example", version:"99.0"});
        }""")
        assert page.locator("#upgrade").is_visible()
        assert page.evaluate("document.activeElement.id") == "later"
        page.keyboard.press("Escape")
        page.wait_for_function("replies.length === 1")
        assert page.evaluate("replies[0][1]") == "later"
        page.evaluate('app.offer({id:"next", version:"99.0"})')
        page.locator("#install").click()
        assert page.evaluate("replies[1]") == ["next", "install"]
        assert not errors, errors
        print(
            os_name,
            "actual settings page: assign/conflict/remove, modifier taps, switches and persistence OK",
        )


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=os.environ.get("CLIPSYNC_TEST_CHROME")
            or shutil.which("chromium")
            or None
        )
        for platform in ("win", "mac"):
            page = browser.new_page(viewport={"width": 500, "height": 680})
            try:
                run(page, platform)
            finally:
                page.close()
        browser.close()
