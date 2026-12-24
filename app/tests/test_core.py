"""Tests for the parts with no Windows calls, ported from the earlier version's Rust tests."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from dictate import engine, history, keys
from dictate import settings as cfg
from dictate.app import Clock
from dictate.ui import BAR_H, BAR_W, DOT, bar_rect

LCTRL, RCTRL, LALT, RALT, LSHIFT, C, T, SPACE = 0xA2, 0xA3, 0xA4, 0xA5, 0xA0, 0x43, 0x54, 0x20
P, R, I = keys.PRESSED, keys.RELEASED, keys.INTERRUPTED


def kf(name):
    return keys.KeyFilter(keys.parse_key(name))


class KeyFilterTest(unittest.TestCase):
    def test_single_key_hold_and_release(self):
        f = kf("rctrl")
        self.assertEqual(f.on_key(RCTRL, True, False), P)
        self.assertIsNone(f.on_key(RCTRL, True, False))  # auto-repeat
        self.assertEqual(f.on_key(RCTRL, False, False), R)

    def test_ctrl_alt_either_order_either_side(self):
        f = kf("ctrlalt")
        self.assertIsNone(f.on_key(LCTRL, True, False))
        self.assertIsNone(f.on_key(LCTRL, True, False))
        self.assertEqual(f.on_key(LALT, True, False), P)
        self.assertIsNone(f.on_key(LALT, True, False))
        self.assertEqual(f.on_key(LALT, False, False), R)  # first key up ends it
        self.assertIsNone(f.on_key(LCTRL, False, False))
        self.assertIsNone(f.on_key(RALT, True, False))
        self.assertEqual(f.on_key(RCTRL, True, False), P)
        self.assertEqual(f.on_key(RCTRL, False, False), R)
        self.assertIsNone(f.on_key(RALT, False, False))

    def test_shortcut_while_holding_cancels_once(self):
        f = kf("ctrlalt")
        f.on_key(LCTRL, True, False)
        f.on_key(LALT, True, False)
        self.assertEqual(f.on_key(T, True, False), I)  # Ctrl+Alt+T
        self.assertIsNone(f.on_key(T, False, False))
        self.assertIsNone(f.on_key(C, True, False))
        self.assertIsNone(f.on_key(LALT, False, False))
        self.assertIsNone(f.on_key(LCTRL, False, False))
        f.on_key(LCTRL, True, False)
        self.assertEqual(f.on_key(LALT, True, False), P)  # next hold is clean

    def test_plain_ctrl_shortcuts_never_start(self):
        f = kf("ctrlalt")
        f.on_key(LCTRL, True, False)
        self.assertIsNone(f.on_key(C, True, False))
        self.assertIsNone(f.on_key(C, False, False))
        self.assertIsNone(f.on_key(LCTRL, False, False))

    def test_injected_keys_are_ignored(self):
        f = kf("ctrlalt")
        f.on_key(LCTRL, True, False)
        f.on_key(LALT, True, False)
        self.assertIsNone(f.on_key(LCTRL, True, True))  # our own Ctrl+V
        self.assertIsNone(f.on_key(0x56, True, True))
        self.assertEqual(f.on_key(LALT, False, False), R)

    def test_changing_or_turning_off_the_key(self):
        f = kf("ctrlalt")
        f.on_key(LCTRL, True, False)
        f.set_combo(keys.parse_key("rctrl"))
        self.assertIsNone(f.on_key(LALT, True, False))
        self.assertEqual(f.on_key(RCTRL, True, False), P)
        f.set_combo(None)
        self.assertIsNone(f.on_key(RCTRL, False, False))
        self.assertIsNone(f.on_key(RCTRL, True, False))

    def test_key_names(self):
        self.assertEqual(keys.parse_key("Ctrl+Alt").id, "ctrlalt")
        self.assertEqual(keys.parse_key("alt + ctrl").label, "Ctrl + Alt")
        self.assertEqual(keys.parse_key("Right-Ctrl").id, "rctrl")
        self.assertIsNone(keys.parse_key("off"))
        with self.assertRaises(ValueError):
            keys.parse_key("banana")
        for i, _ in keys.CHOICES:
            keys.parse_key(i)


class ShortcutTest(unittest.TestCase):
    def test_hold_shortcut_and_swallow_its_key(self):
        f = keys.ShortcutFilter(keys.parse_shortcut("ctrl+shift+space"))
        self.assertEqual(f.on_key(LCTRL, True, False), (None, False))
        f.on_key(LSHIFT, True, False)
        self.assertEqual(f.on_key(SPACE, True, False), (P, True))
        self.assertEqual(f.on_key(SPACE, True, False), (None, True))  # auto-repeat, still swallowed
        self.assertEqual(f.on_key(SPACE, False, False), (R, True))
        f.on_key(LSHIFT, False, False)
        self.assertEqual(f.on_key(SPACE, True, False), (None, False))  # Ctrl+Space: not ours

    def test_extra_modifier_is_another_shortcut(self):
        f = keys.ShortcutFilter(keys.parse_shortcut("ctrl+space"))
        f.on_key(LCTRL, True, False)
        f.on_key(LALT, True, False)
        self.assertEqual(f.on_key(SPACE, True, False), (None, False))

    def test_parse(self):
        self.assertIsNone(keys.parse_shortcut(" "))
        self.assertEqual(keys.parse_shortcut("Alt+F9").vk, 0x78)
        self.assertEqual(keys.parse_shortcut("ctrl+shift+d").vk, ord("D"))
        self.assertEqual(keys.parse_shortcut("f13").vk, 0x7C)
        for bad in ("ctrl+banana", "hyper+a", "space"):
            with self.assertRaises(ValueError):
                keys.parse_shortcut(bad)


class PressLogicTest(unittest.TestCase):
    def test_hold_to_talk(self):
        p = keys.PressLogic(0.25)
        self.assertEqual(p.on_press(0), keys.START)
        self.assertIsNone(p.on_press(0.1))
        self.assertEqual(p.on_release(1.5), keys.STOP)
        self.assertFalse(p.recording)

    def test_tap_tap_hands_free(self):
        p = keys.PressLogic(0.25)
        self.assertEqual(p.on_press(0), keys.START)
        self.assertIsNone(p.on_release(0.12))
        self.assertTrue(p.recording)
        self.assertEqual(p.on_press(8), keys.STOP)
        self.assertIsNone(p.on_release(8.1))
        self.assertEqual(p.on_press(9), keys.START)

    def test_shortcut_while_holding_cancels_but_not_hands_free(self):
        p = keys.PressLogic(0.25)
        self.assertEqual(p.on_press(0), keys.START)
        self.assertEqual(p.on_interrupt(), keys.CANCEL)
        self.assertIsNone(p.on_release(0.4))
        self.assertEqual(p.on_press(1), keys.START)
        self.assertIsNone(p.on_release(1.1))
        self.assertIsNone(p.on_interrupt())
        self.assertEqual(p.on_press(5), keys.STOP)

    def test_stray_release_and_reset(self):
        p = keys.PressLogic(0.25)
        self.assertIsNone(p.on_release(0))
        self.assertEqual(p.on_press(0), keys.START)
        p.reset()
        self.assertIsNone(p.on_release(0.9))
        self.assertEqual(p.on_press(1), keys.START)


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def test_validation(self):
        cfg.Settings("ctrlalt", "ctrl+shift+space", "grammar").validate()
        cfg.Settings("off", "alt+space", "light").validate()
        cfg.Settings("ctrlalt", "", "rules").validate()
        for bad in (("off", " ", "grammar"), ("banana", "", "grammar"), ("ctrlalt", "", "poetry"),
                    ("ctrlalt", "ctrl+banana", "grammar")):
            with self.assertRaises(ValueError):
                cfg.Settings(*bad).validate()

    def test_engine_args_and_label(self):
        self.assertEqual(cfg.Settings("ctrlalt", "", "grammar").engine_args(),
                         ["--style", "grammar", "--model", "claude-sonnet-5-5"])
        self.assertEqual(cfg.Settings("ctrlalt", "", "light", model="fast").engine_args(),
                         ["--style", "light", "--model", "claude-haiku-5-5"])
        with self.assertRaises(ValueError):
            cfg.Settings(model="huge").validate()
        self.assertEqual(cfg.Settings("ctrlalt", "", "rules").engine_args(), ["--cleanup", "rules"])
        self.assertEqual(cfg.Settings("ctrlalt", "ctrl+shift+space", "light").label(), "Ctrl + Alt or Ctrl+Shift+Space")
        self.assertEqual(cfg.Settings("off", "alt+space", "light").label(), "Alt+Space")

    def test_save_load_round_trip_and_damaged_file(self):
        path = self.dir / "settings.json"
        self.assertEqual(cfg.load(path), (cfg.Settings(), None))
        want = cfg.Settings("rctrl", "", "light")
        cfg.save(path, want)
        self.assertEqual(cfg.load(path), (want, None))
        # the earlier version's file has the same fields
        path.write_text(json.dumps({"key": "ralt", "shortcut": "alt+f9", "style": "rules"}))
        self.assertEqual(cfg.load(path)[0], cfg.Settings("ralt", "alt+f9", "rules"))
        for damaged in ("{not json", '{"key": "banana"}', "[1, 2]"):
            path.write_text(damaged)
            s, warning = cfg.load(path)
            self.assertEqual(s, cfg.Settings())
            self.assertIn("default settings", warning)

    def test_word_list_moves_to_the_data_folder_once(self):
        data, eng, empty = self.dir / "data", self.dir / "engine", self.dir / "empty"
        eng.mkdir()
        cfg.words_path(eng).write_text("Deepgram\r\nAnthropic\r\n")
        cfg.ensure_words(data, empty, eng)
        self.assertTrue(cfg.same_words(cfg.read_words(data), "Deepgram\nAnthropic"))
        cfg.write_words(data, "Deepgram")
        cfg.ensure_words(data, eng)  # already there: left alone
        self.assertTrue(cfg.same_words(cfg.read_words(data), "Deepgram"))
        self.assertEqual(cfg.words_path(data).read_bytes(), b"Deepgram\r\n")
        fresh = self.dir / "fresh"
        cfg.ensure_words(fresh, self.dir / "nowhere")
        self.assertTrue(cfg.read_words(fresh).startswith("#"))


class MicReadySettingTest(unittest.TestCase):
    def test_off_by_default_and_saved(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "settings.json"
            self.assertFalse(cfg.load(p)[0].mic_ready)
            p.write_text(json.dumps({"key": "ctrlalt", "style": "grammar"}))  # an older file
            self.assertFalse(cfg.load(p)[0].mic_ready)
            cfg.save(p, cfg.Settings(mic_ready=True))
            self.assertIs(cfg.load(p)[0].mic_ready, True)
            p.write_text(json.dumps({"mic_ready": "false"}))
            self.assertIs(cfg.load(p)[0].mic_ready, False)


class WarmMicTest(unittest.TestCase):
    """The kept-ready microphone, with a fake microphone that we feed by hand."""

    class FakeRec:
        opened = []

        def __init__(self, on_audio):
            self.on_audio, self.level, self.stopped = on_audio, 0.4, False
            WarmMicTest.FakeRec.opened.append(self)

        def stop(self):
            self.stopped = True

    def setUp(self):
        from dictate.audio import PREROLL_CHUNKS, WarmMic
        self.FakeRec.opened = []
        self.n = PREROLL_CHUNKS
        self.mic = WarmMic(self.FakeRec)
        self.feed = self.FakeRec.opened[0].on_audio

    def test_keeps_only_a_short_lead_in_until_a_dictation_starts(self):
        for i in range(20):
            self.feed(bytes([i]))
        got = []
        tap = self.mic.tap(got.append)
        self.assertEqual(got, [bytes([i]) for i in range(20 - self.n, 20)])
        self.feed(b"live")
        self.assertEqual(got[-1], b"live")
        tap.paused = True
        self.feed(b"while paused")
        self.assertEqual(got[-1], b"live")
        self.assertEqual(tap.level, 0.0)
        tap.paused = False
        self.assertEqual(tap.level, 0.4)

    def test_stop_waits_for_the_chunk_being_recorded_then_nothing_more(self):
        import threading
        got = []
        tap = self.mic.tap(got.append)
        threading.Timer(0.02, lambda: self.feed(b"last words")).start()
        tap.stop()
        self.assertEqual(got, [b"last words"])
        self.feed(b"after")
        self.assertEqual(got, [b"last words"])
        got2 = []
        self.mic.tap(got2.append)  # the next dictation starts with the lead-in, not old audio
        self.assertEqual(got2, [b"after"])

    def test_refresh_opens_the_new_one_before_closing_the_old(self):
        old = self.FakeRec.opened[0]
        self.mic.refresh()
        self.assertEqual(len(self.FakeRec.opened), 2)
        self.assertTrue(old.stopped)
        self.assertFalse(self.FakeRec.opened[1].stopped)
        self.mic.close()
        self.assertTrue(self.FakeRec.opened[1].stopped)

    def test_quiet_microphone_counts_as_not_alive(self):
        self.assertTrue(self.mic.alive())
        self.mic.last_audio -= 1
        self.assertFalse(self.mic.alive())
        self.feed(b"x")
        self.assertTrue(self.mic.alive())


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.p = Path(tempfile.mkdtemp()) / "history.jsonl"

    def texts(self):
        return [r["text"] for r in history.read(self.p)]

    def test_newest_first_and_torn_lines_skipped(self):
        self.assertEqual(history.read(self.p), [])
        history.append(self.p, {"text": "first"})
        history.append(self.p, {"text": "second   with a line separator"})
        with open(self.p, "a", encoding="utf-8") as f:
            f.write('{"text": "half')
        self.assertEqual(self.texts(), ["second   with a line separator", "first"])
        self.assertEqual(len(history.read(self.p, 1)), 1)
        history.append(self.p, {"text": "after the cut"})
        self.assertEqual(history.read(self.p, 1)[0]["text"], "after the cut")

    def test_delete_one_entry_and_undo(self):
        for t in ("one", "two", "three"):
            history.append(self.p, {"text": t})
        two = next(r for r in history.read(self.p) if r["text"] == "two")
        self.assertEqual(two["_line"], 1)
        removed = history.delete(self.p, two)
        self.assertEqual(self.texts(), ["three", "one"])
        with self.assertRaises(ValueError):
            history.delete(self.p, two)  # a stale entry is not deleted twice
        history.restore(self.p, 1, removed)
        self.assertEqual(self.texts(), ["three", "two", "one"])
        for t in ("one", "two", "three"):
            history.delete(self.p, next(r for r in history.read(self.p) if r["text"] == t))
        self.assertEqual(history.read(self.p), [])
        history.append(self.p, {"text": "new"})
        self.assertEqual(self.texts(), ["new"])

    def test_clear_then_undo_keeps_newer_dictations(self):
        self.assertEqual(history.clear(self.p), 0)
        with self.assertRaises(ValueError):
            history.undo_clear(self.p)
        history.append(self.p, {"text": "one"})
        history.append(self.p, {"text": "two"})
        self.assertEqual(history.clear(self.p), 2)
        self.assertEqual(history.read(self.p), [])
        history.append(self.p, {"text": "three"})
        self.assertEqual(history.undo_clear(self.p), 3)
        self.assertEqual(self.texts(), ["three", "two", "one"])
        with self.assertRaises(ValueError):
            history.undo_clear(self.p)


class MiscTest(unittest.TestCase):
    def test_frame_layout_matches_serve_py(self):
        self.assertEqual(engine.frame(b"E"), b"E\0\0\0\0")
        self.assertEqual(engine.frame(b"A", b"\1\2\3"), b"A\3\0\0\0\1\2\3")
        self.assertEqual(engine.frame(b"A", bytes(70_000))[1:5], (70_000).to_bytes(4, "little"))

    def test_bar_sits_bottom_right_above_the_clock(self):
        x, y, w, h = bar_rect((0, 0, 1920, 1032), 1.0)  # 1080 screen, 48 px taskbar
        self.assertEqual((w, h), (BAR_W, BAR_H))
        self.assertEqual(x + w, 1920 - 8)
        self.assertEqual(y + h, 1032 - 6)
        x, y, w, h = bar_rect((1920, 0, 1920 + 2880, 1548), 1.5)  # second screen at 150 %
        self.assertEqual(w, round(BAR_W * 1.5))
        self.assertEqual(x + w, 1920 + 2880 - 12)
        self.assertTrue(1920 <= x and y + h <= 1548)

    def test_dot_sits_in_the_same_corner(self):
        x, y, w, h = bar_rect((0, 0, 1920, 1032), 1.0, mini=True)
        self.assertEqual((w, h), (DOT, DOT))
        self.assertEqual((x + w, y + h), (1920 - 8, 1032 - 6))

    def test_clock_leaves_out_paused_time(self):
        c = Clock()
        c.started -= 10
        c.set_paused(True)
        c.paused_at -= 4
        self.assertAlmostEqual(c.elapsed(), 6, delta=0.1)
        c.set_paused(False)
        self.assertAlmostEqual(c.elapsed(), 6, delta=0.1)

    def test_engine_folder_is_beside_the_app(self):
        self.assertTrue((engine.engine_dir() / "dictation_engine" / "__main__.py").exists()
                        or "DICTATE_ENGINE_DIR" in os.environ)


if __name__ == "__main__":
    unittest.main()


class EnglishSettingTest(unittest.TestCase):
    def test_engine_args(self):
        self.assertEqual(cfg.Settings(english="en-GB").engine_args(),
                         ["--style", "grammar", "--model", "claude-sonnet-5-5", "--english", "en-GB"])
        self.assertNotIn("--english", cfg.Settings().engine_args())
        self.assertEqual(cfg.Settings(style="rules", english="en-GB").engine_args(), ["--cleanup", "rules"])
        with self.assertRaises(ValueError):
            cfg.Settings(english="klingon").validate()

    def test_saved_and_loaded(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "settings.json"
            cfg.save(p, cfg.Settings(english="en-IN"))
            self.assertEqual(cfg.load(p)[0].english, "en-IN")


class RecognitionSettingTest(unittest.TestCase):
    def test_engine_args(self):
        self.assertEqual(cfg.Settings(accent="en-IN", recognizer="medical").engine_args(),
                         ["--style", "grammar", "--model", "claude-sonnet-5-5",
                          "--language", "en-IN", "--asr-model", "nova-3-medical"])
        # the accent and model apply with the rule-based cleanup too
        self.assertEqual(cfg.Settings(style="rules", accent="en-GB").engine_args(),
                         ["--cleanup", "rules", "--language", "en-GB"])
        self.assertNotIn("--language", cfg.Settings().engine_args())
        self.assertNotIn("--asr-model", cfg.Settings().engine_args())
        for bad in (dict(accent="xx-XX"), dict(recognizer="psychic")):
            with self.assertRaises(ValueError):
                cfg.Settings(**bad).validate()

    def test_saved_and_loaded(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "settings.json"
            cfg.save(p, cfg.Settings(accent="en-IN", recognizer="medical"))
            got = cfg.load(p)[0]
            self.assertEqual((got.accent, got.recognizer), ("en-IN", "medical"))

    def test_older_settings_file_gets_the_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "settings.json"
            p.write_text('{"key": "ctrlalt", "style": "grammar", "english": "en-IN"}', encoding="utf-8")
            got, warn = cfg.load(p)
            self.assertIsNone(warn)
            self.assertEqual((got.accent, got.recognizer), ("", "general"))


class SnippetsTest(unittest.TestCase):
    from dictate import snippets as sn
    S = sn.parse("# comment\nmy email address => alex@example.com\n"
                 "my sign off => Best regards,\\nAlex\nmy email => short@example.com\nbroken line\n")

    def test_whole_dictation_is_replaced_exactly(self):
        e = self.sn.expand
        self.assertEqual(e("My email address.", self.S), "alex@example.com")
        self.assertEqual(e("My sign-off.", self.S), "Best regards,\nAlex")

    def test_inside_a_sentence(self):
        self.assertEqual(self.sn.expand("Please write to my email address today.", self.S),
                         "Please write to alex@example.com today.")
        # the longer phrase wins over the shorter one inside it
        self.assertEqual(self.sn.expand("Use my email, please.", self.S), "Use short@example.com, please.")

    def test_no_partial_word_match_and_no_snippets(self):
        self.assertEqual(self.sn.expand("Remy email addresses are fine.", self.S),
                         "Remy email addresses are fine.")
        self.assertEqual(self.sn.expand("Hello.", []), "Hello.")

    def test_replacement_text_is_literal(self):
        s = self.sn.parse(r"my path => C:\Users\x\1 and $1")
        self.assertEqual(self.sn.expand("My path.", s), r"C:\Users\x\1 and $1")

    def test_problems_are_reported(self):
        self.assertEqual(len(self.sn.problems("ok => fine\nbroken line\n => nothing\n# skip")), 2)

    def test_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            self.sn.ensure(Path(d))
            self.assertEqual(self.sn.parse(self.sn.read(Path(d))), [])
            self.sn.write(Path(d), "a b => c")
            self.assertEqual(self.sn.parse(self.sn.read(Path(d))), [("a b", "c")])


class AltReleaseMaskTest(unittest.TestCase):
    """Letting go of Alt must not send focus to the app's menu (the paste was lost). Alt
    auto-repeats while held, so the mask goes right before the Alt release."""
    A, C = 0xA4, 0xA2

    def test_release_after_an_alt_dictation_is_masked_once(self):
        m = keys.AltReleaseMask()
        m.on_pressed({self.C, self.A})
        self.assertTrue(m.on_alt_up(self.A, False, alts_still_held=False))
        self.assertFalse(m.on_alt_up(self.A, False, alts_still_held=False))  # next ordinary Alt

    def test_only_the_last_alt_up_and_never_injected(self):
        m = keys.AltReleaseMask()
        m.on_pressed({self.C, self.A, 0xA5})
        self.assertFalse(m.on_alt_up(self.A, False, alts_still_held=True))
        self.assertFalse(m.on_alt_up(0xA5, True, alts_still_held=False))  # our own re-sent release
        self.assertTrue(m.on_alt_up(0xA5, False, alts_still_held=False))

    def test_no_alt_in_the_dictation_key_means_no_mask(self):
        m = keys.AltReleaseMask()
        m.on_pressed({self.C, 0x5B})  # Ctrl + Win
        self.assertFalse(m.on_alt_up(self.A, False, alts_still_held=False))

    def test_mask_key_is_sent_right_before_the_alt_release(self):
        from dictate import paste, win32 as W
        sent, orig = [], W.SendInput
        W.SendInput = lambda n, seq, size: sent.extend(
            (seq[i].u.ki.wVk, seq[i].u.ki.wScan, seq[i].u.ki.dwFlags) for i in range(n)) or n
        try:
            self.assertTrue(paste.release_alt_masked(0xA5, 0x38, 0x01))  # right Alt (extended)
        finally:
            W.SendInput = orig
        self.assertEqual([v for v, _, _ in sent], [0xE8, 0xE8, 0xA5])
        self.assertEqual(sent[2][1:], (0x38, W.KEYEVENTF_KEYUP | 0x01))
        self.assertFalse(sent[0][2] & W.KEYEVENTF_KEYUP)
        self.assertTrue(sent[1][2] & W.KEYEVENTF_KEYUP)



class HookAltReleaseTest(unittest.TestCase):
    """The real hook callback: hold Ctrl+Alt (Alt auto-repeating), let go in either order."""

    def run_keys(self, seq):
        import ctypes, queue
        from dictate import hook as hookmod, win32 as W
        h = hookmod.KeyHook(queue.Queue())
        h.configure(keys.parse_key("ctrlalt"), None)
        masked, results = [], []
        orig = (hookmod.paste.release_alt_masked, W.CallNextHookEx, W.key_down)
        held = set()
        W.key_down = lambda vk: vk in held
        hookmod.paste.release_alt_masked = lambda vk, scan, flags: masked.append(vk) or True
        W.CallNextHookEx = lambda *a: 0
        try:
            for vk, down in seq:
                kb = W.KBDLLHOOKSTRUCT(vk, 0, 0, 0, 0)
                msg = W.WM_KEYDOWN if down else W.WM_KEYUP
                results.append(h._callback(W.HC_ACTION, msg, ctypes.addressof(kb)))
                (held.add if down else held.discard)(vk)
        finally:
            hookmod.paste.release_alt_masked, W.CallNextHookEx, W.key_down = orig
        events = []
        while not h.events.empty():
            events.append(h.events.get()[1])
        return masked, results, events

    def test_alt_released_last(self):
        C, A = 0xA2, 0xA4
        masked, results, events = self.run_keys([(C, True), (A, True)] + [(A, True)] * 5 + [(C, False), (A, False)])
        self.assertEqual(events, [keys.PRESSED, keys.RELEASED])
        self.assertEqual(masked, [A])
        self.assertEqual(results[-1], 1)          # the physical release is replaced
        self.assertEqual(results[-2], 0)          # Ctrl's release passes through

    def test_alt_released_first(self):
        C, A = 0xA2, 0xA4
        masked, results, events = self.run_keys([(C, True), (A, True)] + [(A, True)] * 5 + [(A, False), (C, False)])
        self.assertEqual(events, [keys.PRESSED, keys.RELEASED])
        self.assertEqual(masked, [A])
        self.assertEqual(results[-2], 1)

    def test_ordinary_alt_use_is_left_alone(self):
        A = 0xA4
        masked, results, events = self.run_keys([(A, True), (0x46, True), (0x46, False), (A, False)])  # Alt+F
        self.assertEqual((masked, events), ([], []))
        self.assertTrue(all(r == 0 for r in results))
