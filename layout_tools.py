"""On-demand RU/EN conversion. No keystroke buffer, clipboard, text logs or IPC."""

import re
import threading
import time
from pathlib import Path

HOTKEYS = ("hotkey", "correct_hotkey", "layout_hotkey")
LIMIT, LOOKBACK = 4096, 256  # UTF-16 units


class Unavailable(Exception):
    """Unsupported, protected, or changed target; do not edit."""


def units(s):
    return len(s.encode("utf-16-le")) // 2


def converted(s, yo="`"):
    en = "qwertyuiop[]asdfghjkl;'zxcvbnm,."
    upper = 'QWERTYUIOP{}ASDFGHJKL:"ZXCVBNM<>'
    ru = "йцукенгшщзхъфывапролджэячсмитьбю"
    keys = dict(zip(en + upper, ru + ru.upper()))
    if yo:
        keys.update({yo: "ё", ("~" if yo == "`" else "|"): "Ё"})
    elif any(k in s for k in "ёЁ`~\\|"):
        return None  # unknown Apple Russian variant; don't guess the ё key
    lat = bool(re.search("[A-Za-z]", s))
    cyr = bool(re.search("[А-Яа-яЁё]", s))
    if lat == cyr or not s or "\0" in s:
        return None
    return s.translate(str.maketrans(keys if lat else {v: k for k, v in keys.items()}))


def correction(e, yo="`", on_done=None):
    old = e.selection()
    start, length = old
    if start < 0 or not 0 <= length <= LIMIT:
        return False
    if length:
        target = old
        original = e.read(*old)
    else:
        # Never convert a word fragment if the caret is in the middle of it.
        size = e.size()
        if size < start:
            return False
        if size > start:
            after = e.read(start, 1)
            if after.isalnum() or after == "_":
                return False
        bound = e.line_start(start) if hasattr(e, "line_start") else 0
        back = min(start - bound, LOOKBACK)
        if back <= 0:
            return False
        prefix = e.read(start - back, back)
        if units(prefix) != back:
            return False
        m = re.search(
            r"""([A-Za-zА-Яа-яЁё\[\]{};'":,`~.<>\\|]+?)([.,!?;:…]*[^\S\r\n]*)\Z""",
            prefix,
        )
        if not m or (not m.start(1) and start - back > bound):
            return False
        if m.start(1) and (
            prefix[m.start(1) - 1].isalnum() or prefix[m.start(1) - 1] == "_"
        ):
            return False
        original = m.group(1)
        target = (start - units(prefix[m.start(1) :]), units(original))
    new = converted(original, yo)
    if not new or new == original or units(original) != target[1]:
        return False
    if e.selection() != old or e.read(*target) != original:
        return False
    if target != old:
        e.select(target)
    try:
        if e.selection() != target or e.read(*target) != original:
            return False
        e.replace(target, new)
    except Unavailable:
        if target != old and e.selection() == target and e.read(*target) == original:
            e.select(old)
        raise
    if target != old and old[0] != sum(target) and e.selection() == (sum(target), 0):
        e.select(old)
    if on_done:
        on_done("to_ru" if re.search("[A-Za-z]", original) else "to_en")
    return True


def sound_file(name):
    return str(Path(__file__).resolve().with_name("layout_" + name + ".wav"))


class ModifierTap:
    """Track modifiers only. Any ordinary key cancels the entire gesture."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.down = set()
        self.peak = set()
        self.cancelled = False
        self.started = 0

    def cancel(self):
        if self.down:
            self.cancelled = True

    def change(self, physical, mod, down):
        if down:
            if not self.down:
                self.started = time.monotonic()
            elif physical in self.down or self.releasing:
                self.cancelled = True
            self.releasing = False
            self.down.add(physical)
            self.peak.add(mod)
        elif physical in self.down:
            self.down.remove(physical)
            self.releasing = True
            if not self.down:
                result = self.peak if not self.cancelled and time.monotonic()-self.started < 0.8 else None
                self.reset()
                return result
        else:
            self.cancel()


def allowed_chord(h, platform):
    if (
        not isinstance(h, dict)
        or not isinstance(h.get("mods"), list)
        or not all(isinstance(x, str) for x in h["mods"])
    ):
        return False
    mods, code = set(h["mods"]), h.get("code")
    if code == "Modifiers":
        if platform == "win" and mods == {"shift"}:
            return h.get("win") == -1
        allowed = {"ctrl", "shift", "alt", "cmd"} if platform == "mac" else {"ctrl", "shift", "alt"}
        return bool(mods) and mods <= allowed and mods not in ({"alt"}, {"shift"}, {"ctrl", "alt"}) and h.get(platform) == -1
    if (
        not isinstance(code, str)
        or not isinstance(h.get(platform), int)
        or not 0 <= h[platform] <= 255
    ):
        return False
    if not mods <= {"ctrl", "alt", "shift", "cmd" if platform == "mac" else "win"}:
        return False
    f = bool(re.fullmatch(r"F(?:[1-9]|1[0-2])", code))
    if code == "Backquote" and mods == {"ctrl"}:
        return h[platform] == (50 if platform == "mac" else 192)
    if code == "Space" or (not f and (len(mods) < 2 or not mods - {"shift"})):
        return False
    if platform == "win" and (
        "win" in mods or ("ctrl" in mods and "alt" in mods and not f)
    ):
        return False
    return not (code == "F4" and mods == {"alt"} or code == "F12" and not mods)


def clean_bindings(s, platform):
    seen = set()
    for key in HOTKEYS:
        h = s.get(key)
        if key != "hotkey" and (
            not allowed_chord(h, platform)
        ):
            s[key] = None
            continue
        if isinstance(h, dict) and isinstance(h.get("mods"), list):
            chord = h.get(platform), tuple(sorted(str(m) for m in h["mods"]))
            if chord in seen and key != "hotkey":
                s[key] = None
            seen.add(chord)
    return s


def native_action(s, platform, code, pressed):
    for k in HOTKEYS:
        h = s.get(k)
        if (
            isinstance(h, dict)
            and h.get(platform) == code
            and set(h.get("mods", [])) == pressed
        ):
            return k
    return None


class LayoutRuntime:
    def __init__(self, settings, platform):
        self.settings, self.platform = settings, platform
        self.driver = self.last = None
        self.result = ""
        self.lock = threading.Lock()

    def backend(self):
        if self.driver is None:
            if self.platform == "mac":
                from layout_macos import Mac

                self.driver = Mac()
            elif self.platform == "win":
                from layout_windows import Windows

                self.driver = Windows()
            else:
                raise Unavailable()
        return self.driver

    def fire(self, key, initial=None):
        if not self.lock.acquire(False):
            return
        try:
            if key == "correct_hotkey":
                self.result = "Не удалось получить активное поле"
            d = self.backend()
            if key == "layout_hotkey":
                if self.platform == "win":
                    state = initial or d.sound_state()
                    def request():
                        try:
                            if state and self.settings().get(key):
                                d.switch(state)
                        except Exception:
                            pass
                        finally:
                            self.lock.release()
                    threading.Timer(0.05, request).start()
                    return
                from PyObjCTools.AppHelper import callAfter

                pid = d.foreground_id()

                def switch():
                    try:
                        if (
                            pid
                            and pid == d.foreground_id()
                            and self.settings().get(key)
                        ):
                            d.switch()
                    except Exception:
                        pass
                    finally:
                        self.lock.release()

                callAfter(switch)
            else:
                editor = d.capture()  # on assigned chord only; no later retargeting

                def work(yo):
                    try:
                        if self.settings().get(key):
                            def feedback(name):
                                if self.settings().get("layout_sound"):
                                    d.play(name)
                            ok = correction(editor, yo, feedback)
                            self.result = "Текст исправлен" if ok else "Нет подходящего слова или выделения"
                    except Exception:
                        # Only fixed messages. Never render native exception details.
                        self.result = getattr(editor, "stage", "Поле недоступно или защищено")
                    finally:
                        try:
                            editor.close()
                        finally:
                            self.lock.release()

                def launch():
                    try:
                        yo = d.yo_key()
                        threading.Thread(target=work, args=(yo,), daemon=True).start()
                    except Exception:
                        editor.close()
                        self.lock.release()

                if self.platform == "mac":
                    # TIS/keyboard layout data must be queried on the Cocoa main thread.
                    from PyObjCTools.AppHelper import callAfter

                    callAfter(launch)
                else:
                    launch()
        except Exception:
            self.lock.release()

    def tick(self):
        s = self.settings()
        sound, badge = s.get("layout_sound"), s.get("layout_indicator")
        if not (sound or badge):
            self.last = None
            return None
        try:
            d = self.backend()
            state = (
                d.sound_state()
            )  # foreground, input source, language; NO editable text
            if (
                sound
                and state
                and self.last
                and self.last[3]
                and state[0] == self.last[0]
                and {state[2], self.last[2]} == {"EN", "RU"}
            ):
                d.play()
            self.last = (*state, bool(sound)) if state else None
            return state[2] if state and badge else None
        except Exception:
            self.last = None
            return None
