"""Hold-to-talk keys, without any Windows calls so it can be unit-tested.

* KeyFilter turns raw key events from the keyboard hook into Pressed / Released /
  Interrupted, for a dictation key such as Ctrl + Alt that a normal shortcut cannot express.
  Keys are never swallowed: Ctrl+Alt+T still reaches your apps. Another key pressed while
  the dictation keys are held means it was a shortcut, so the dictation is cancelled.
* Shortcut handles a regular shortcut such as Ctrl+Shift+Space. Its last key is swallowed
  (like any global shortcut), so no space is typed into the app.
* PressLogic: hold and talk, release to finish; a quick tap starts hands-free, the next
  tap finishes.
"""
from __future__ import annotations

from dataclasses import dataclass

PRESSED, RELEASED, INTERRUPTED = "pressed", "released", "interrupted"

CTRL = (0xA2, 0xA3, 0x11)   # left, right, generic
ALT = (0xA4, 0xA5, 0x12)
SHIFT = (0xA0, 0xA1, 0x10)
WIN = (0x5B, 0x5C)

# (id, label) of every dictation key, for the settings screen. The first is the default.
CHOICES = [
    ("ctrlalt", "Ctrl + Alt"),
    ("ctrlwin", "Ctrl + Win"),
    ("rctrl", "Right Ctrl"),
    ("ralt", "Right Alt"),
    ("rshift", "Right Shift"),
    ("scrolllock", "Scroll Lock"),
    ("pause", "Pause"),
    ("f13", "F13"),
    ("off", "Off (use the shortcut only)"),
]

_GROUPS = {
    "ctrlalt": (CTRL, ALT),
    "ctrlwin": (CTRL, WIN),
    "rctrl": ((0xA3,),),
    "ralt": ((0xA5,),),
    "rshift": ((0xA1,),),
    "scrolllock": ((0x91,),),
    "pause": ((0x13,),),
    "f13": ((0x7C,),),
}

_ALIASES = {"": "off", "none": "off", "altctrl": "ctrlalt", "winctrl": "ctrlwin",
            "rightctrl": "rctrl", "rcontrol": "rctrl", "rightalt": "ralt", "altgr": "ralt",
            "rightshift": "rshift"}


@dataclass(frozen=True)
class Combo:
    id: str
    label: str
    groups: tuple  # every group needs at least one of its keys held


def parse_key(name: str) -> Combo | None:
    """The dictation key; None for "off". Raises ValueError for an unknown name."""
    n = name.strip().lower()
    for ch in "_- +":
        n = n.replace(ch, "")
    n = _ALIASES.get(n, n)
    if n == "off":
        return None
    if n not in _GROUPS:
        raise ValueError(f"unknown dictation key '{name}' (choose: {', '.join(c[0] for c in CHOICES)})")
    return Combo(n, dict(CHOICES)[n], _GROUPS[n])


class KeyFilter:
    def __init__(self, combo: Combo | None):
        self.set_combo(combo)

    def set_combo(self, combo: Combo | None) -> None:
        self.combo = combo
        self.down: list[int] = []
        self.active = False
        self.interrupted = False

    def _all_held(self) -> bool:
        return all(any(k in self.down for k in g) for g in self.combo.groups)

    def forget_released(self, current: int, is_down) -> str | None:
        """Drop keys whose release never reached the hook (Win+L, Ctrl+Alt+Del, an
        administrator window). RELEASED if that ends a dictation."""
        self.down = [k for k in self.down if k == current or is_down(k)]
        if not self.active or self._all_held():
            return None
        self.active = False
        cancelled, self.interrupted = self.interrupted, False
        return None if cancelled else RELEASED

    def on_key(self, vk: int, down: bool, injected: bool) -> str | None:
        if injected or self.combo is None:
            return None  # our own Ctrl+V, or no dictation key
        if any(vk in g for g in self.combo.groups):
            if down:
                if vk in self.down:
                    return None  # auto-repeat
                self.down.append(vk)
                if not self.active and self._all_held():
                    self.active, self.interrupted = True, False
                    return PRESSED
                return None
            if vk in self.down:
                self.down.remove(vk)
            if self.active and not self._all_held():
                self.active = False
                if self.interrupted:
                    self.interrupted = False
                    return None  # the cancel was already sent
                return RELEASED
            return None
        if down and self.active and not self.interrupted:
            self.interrupted = True
            return INTERRUPTED
        return None


# ------------------------------------------------------------------ regular shortcut

_MODS = {"ctrl": CTRL, "control": CTRL, "alt": ALT, "shift": SHIFT, "win": WIN, "super": WIN, "meta": WIN}
_NAMED = {"space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09, "backspace": 0x08,
          "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21,
          "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
          "`": 0xC0, "backquote": 0xC0, "-": 0xBD, "minus": 0xBD, "=": 0xBB, "equal": 0xBB,
          "[": 0xDB, "]": 0xDD, ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF,
          "\\": 0xDC, "pause": 0x13, "scrolllock": 0x91}


def _vk(name: str) -> int | None:
    if name in _NAMED:
        return _NAMED[name]
    if len(name) == 1 and (name.isdigit() or "a" <= name <= "z"):
        return ord(name.upper())
    if name.startswith("f") and name[1:].isdigit() and 1 <= int(name[1:]) <= 24:
        return 0x6F + int(name[1:])
    if name.startswith("key") and len(name) == 4:
        return _vk(name[3:])
    if name.startswith("digit") and len(name) == 6:
        return _vk(name[5:])
    return None


@dataclass(frozen=True)
class Shortcut:
    mods: tuple   # groups of modifier keys that must be held
    vk: int       # the key that triggers it


def parse_shortcut(text: str) -> Shortcut | None:
    """"ctrl+shift+space" -> Shortcut; "" -> None. Raises ValueError if it cannot be used."""
    parts = [p.strip().lower() for p in text.split("+") if p.strip()]
    if not parts:
        return None
    *mods, key = parts
    groups = []
    for m in mods:
        if m not in _MODS:
            raise ValueError(f"shortcut '{text}': '{m}' is not Ctrl, Alt, Shift or Win")
        if _MODS[m] not in groups:
            groups.append(_MODS[m])
    vk = _vk(key)
    if vk is None:
        raise ValueError(f"shortcut '{text}': unknown key '{key}'")
    if not groups and not (0x70 <= vk <= 0x87 or vk in (0x13, 0x91)):
        raise ValueError(f"shortcut '{text}' needs Ctrl, Alt, Shift or Win, or it would block typing")
    return Shortcut(tuple(groups), vk)


class ShortcutFilter:
    """Pressed when the key goes down with exactly its modifiers held; Released when it goes
    up. Returns (event, swallow)."""
    ALL_MODS = (CTRL, ALT, SHIFT, WIN)

    def __init__(self, shortcut: Shortcut | None):
        self.set_shortcut(shortcut)

    def set_shortcut(self, shortcut: Shortcut | None) -> None:
        self.shortcut = shortcut
        self.mods_down: set[int] = set()
        self.active = False

    def on_key(self, vk: int, down: bool, injected: bool) -> tuple[str | None, bool]:
        if any(vk in g for g in self.ALL_MODS):
            (self.mods_down.add if down else self.mods_down.discard)(vk)
            return None, False
        s = self.shortcut
        if injected or s is None or vk != s.vk:
            return None, False
        if down:
            if self.active:
                return None, True  # auto-repeat
            held = [g for g in self.ALL_MODS if any(k in self.mods_down for k in g)]
            if sorted(held) != sorted(s.mods):
                return None, False
            self.active = True
            return PRESSED, True
        if self.active:
            self.active = False
            return RELEASED, True
        return None, False


# ------------------------------------------------------------------ Alt release

class AltReleaseMask:
    """Decides which Alt release needs a mask key just before it.

    Windows (and Chromium-based apps) treat an Alt that is pressed and released with no
    other key in between as "go to the menu": focus leaves the text field and the paste is
    lost. A held key auto-repeats, so Alt can be the last key Windows saw even after
    another one was tapped. The only reliable place for the mask is right before the Alt
    release itself: when a dictation key that used Alt went down, the next physical
    release of the last held Alt is masked."""

    def __init__(self):
        self.armed = False

    def on_pressed(self, held: set) -> None:
        """A dictation (key or shortcut) started or finished with these modifiers held."""
        if any(k in ALT for k in held):
            self.armed = True

    def on_alt_up(self, vk: int, injected: bool, alts_still_held: bool) -> bool:
        """True: swallow this release and send mask + release instead."""
        if injected or vk not in ALT or not self.armed or alts_still_held:
            return False
        self.armed = False
        return True


# ------------------------------------------------------------------ press logic

START, STOP, CANCEL = "start", "stop", "cancel"


class PressLogic:
    def __init__(self, tap_s: float = 0.25):
        self.tap_s = tap_s
        self.reset()

    def reset(self) -> None:
        """After an error (no microphone) or a bar click, so the next press starts cleanly."""
        self.recording = False
        self.latched = False
        self.swallow_release = False
        self.pressed_at: float | None = None

    def on_press(self, now: float) -> str | None:
        if self.recording:
            if self.latched:  # second tap of a hands-free dictation: finish it
                self.recording = self.latched = False
                self.swallow_release = True
                return STOP
            return None  # auto-repeat while held
        self.recording, self.swallow_release, self.pressed_at = True, False, now
        return START

    def on_release(self, now: float) -> str | None:
        if self.swallow_release:
            self.swallow_release = False
            return None
        if not self.recording or self.latched:
            return None
        if now - (now if self.pressed_at is None else self.pressed_at) < self.tap_s:
            self.latched = True  # a quick tap: keep listening hands-free
            return None
        self.recording = False
        return STOP

    def on_interrupt(self) -> str | None:
        """Another key while the dictation key was held: it was a shortcut, so throw the
        recording away. A hands-free dictation is not affected."""
        if self.recording and not self.latched:
            self.reset()
            return CANCEL
        return None
