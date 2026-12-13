"""Tests that call into Windows: Credential Manager, the local server, the real engine,
the bar's drawing and the microphone (opt-in: DICTATE_TEST_MIC=1)."""
import json
import os
import queue
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

from dictate import engine, keystore, web
from dictate import win32 as W
from dictate.audio import RATE, Recorder, loudness, waveInGetNumDevs


class KeystoreTest(unittest.TestCase):
    PREFIX = "DictateTest/"

    def test_round_trip_in_credential_manager(self):
        name = f"KEY_{os.getpid()}"
        value = "test-value-not-a-real-key-123"
        try:
            self.assertIsNone(keystore.get(name, self.PREFIX))
            keystore.set(name, value, self.PREFIX)
            self.assertEqual(keystore.get(name, self.PREFIX), value)
        finally:
            keystore.delete(name, self.PREFIX)
        self.assertIsNone(keystore.get(name, self.PREFIX))
        keystore.delete(name, self.PREFIX)  # deleting a missing key is not an error

    def test_check(self):
        self.assertEqual(keystore.check("  abcdefghijklmnopq  "), "abcdefghijklmnopq")
        for bad in ("short", "abcdefgh ijklmnopq", "x" * 600, "abcdefgh\nijklmnop"):
            with self.assertRaises(ValueError):
                keystore.check(bad)


class WebServerTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        api = {"echo": lambda value: self.calls.append(value) or value,
               "fail": lambda: (_ for _ in ()).throw(ValueError("nope"))}
        self.s = web.WebServer(api, Path(tempfile.mkdtemp()))
        self.s.start()
        self.base = f"http://127.0.0.1:{self.s.port}"

    def tearDown(self):
        self.s.httpd.shutdown()

    def post(self, path, body, token=None, host=None):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST")
        if token:
            req.add_header("X-Dictate-Token", token)
        if host:
            req.add_header("Host", host)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, None

    def test_api_needs_the_token_and_our_host(self):
        self.assertEqual(self.post("/api/echo", {"value": 1}), (403, None))
        self.assertEqual(self.post("/api/echo", {"value": 1}, token="wrong"), (403, None))
        self.assertEqual(self.post("/api/echo", {"value": 1}, token=self.s.token, host="evil.example:80"), (403, None))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.post("/api/echo", {"value": 7}, token=self.s.token), (200, {"ok": True, "value": 7}))
        self.assertEqual(self.post("/api/fail", {}, token=self.s.token), (200, {"ok": False, "error": "nope"}))
        self.assertEqual(self.post("/api/missing", {}, token=self.s.token)[1]["ok"], False)

    def test_window_rect_scales_centres_and_fits(self):
        w, h = web.WINDOW_SIZE
        self.assertEqual(web.window_rect((0, 0, 1920, 1080), 96), ((1920 - w) // 2, (1080 - h) // 2, w, h))
        x, y, wd, ht = web.window_rect((0, 0, 1920, 1140), 120)          # 125 %
        self.assertEqual((wd, ht), (round(w * 1.25), round(h * 1.25)))
        self.assertEqual((x, y), ((1920 - wd) // 2, (1140 - ht) // 2))
        self.assertEqual(web.window_rect((100, 0, 500, 300), 96), (120, 15, 360, 270))  # tiny screen: 90 %
        self.assertEqual(web.window_rect((0, 0, 1920, 1080), 0)[2:], (w, h))           # unknown DPI

    def test_forget_window_size_keeps_other_preferences(self):
        prof = Path(tempfile.mkdtemp())
        self.assertFalse(web.forget_window_size(prof))            # nothing there yet
        (prof / "Default").mkdir()
        prefs = prof / "Default" / "Preferences"
        prefs.write_text(json.dumps({"browser": {"app_window_placement": {"127": {"left": 1}}, "x": 2},
                                     "other": {"y": 3}}), encoding="utf-8")
        self.assertTrue(web.forget_window_size(prof))
        self.assertEqual(json.loads(prefs.read_text(encoding="utf-8")), {"browser": {"x": 2}, "other": {"y": 3}})
        self.assertFalse(web.forget_window_size(prof))            # already forgotten
        prefs.write_text("{not json", encoding="utf-8")
        self.assertFalse(web.forget_window_size(prof))            # a broken file is left alone
        self.assertEqual(prefs.read_text(encoding="utf-8"), "{not json")

    def test_page_and_files(self):
        with urllib.request.urlopen(self.base + "/", timeout=5) as r:
            page = r.read().decode()
        self.assertIn('<script src="bridge.js"></script>', page)
        with urllib.request.urlopen(self.base + "/bridge.js", timeout=5) as r:
            self.assertIn("X-Dictate-Token", r.read().decode())
        for bad in ("/../app.py", "/..%2Fapp.py", "/nothing.html"):
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(self.base + bad, timeout=5)

    def test_events_reach_the_page(self):
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(self.base + "/events?t=wrong", timeout=5)
        r = urllib.request.urlopen(self.base + f"/events?t={self.s.token}", timeout=5)
        self.assertEqual(r.readline().strip(), b": connected")
        for _ in range(50):
            if self.s.window_open():
                break
            time.sleep(0.02)
        self.s.emit("status", {"kind": "idle"})
        r.readline()  # blank line after the comment
        self.assertEqual(json.loads(r.readline()[6:]), {"event": "status", "payload": {"kind": "idle"}})
        r.close()


class EngineTest(unittest.TestCase):
    def test_talks_to_the_real_engine(self):
        """Start, a little silence, end -> a "silence" result. No API keys, no network."""
        lines: queue.Queue = queue.Queue()
        e = engine.Engine(lines.put, lambda: lines.put({"type": "exit"}),
                          Path(tempfile.mkdtemp()) / "engine.log")
        e.ensure_running({})
        try:
            self.assertEqual(lines.get(timeout=30)["type"], "ready")
            e.send(engine.frame(b"S", b'{"sample_rate": 16000}'))
            e.send(engine.frame(b"A", bytes(16000)))  # 0.5 s of silence
            e.send(engine.frame(b"E"))
            r = lines.get(timeout=30)
            self.assertEqual((r["type"], r["asr_path"], r["text"]), ("result", "silence", ""))
        finally:
            e.shutdown()


class AudioTest(unittest.TestCase):
    def test_loudness(self):
        self.assertEqual(loudness(b""), 0.0)
        self.assertEqual(loudness(bytes(1600)), 0.0)
        loud = (16000).to_bytes(2, "little", signed=True) * 800
        self.assertGreater(loudness(loud), 0.9)

    @unittest.skipUnless(os.environ.get("DICTATE_TEST_MIC") == "1" and waveInGetNumDevs() > 0,
                         "opens the microphone: set DICTATE_TEST_MIC=1")
    def test_records_from_the_microphone(self):
        got = []
        r = Recorder(got.append)
        time.sleep(0.6)
        r.stop()
        total = sum(map(len, got))
        # about 0.6 s of 16 kHz 16-bit mono (opening the device takes a moment)
        self.assertGreater(total, RATE * 2 * 0.3)
        self.assertLess(total, RATE * 2 * 1.0)
        self.assertTrue(all(len(c) % 2 == 0 for c in got))

    @unittest.skipUnless(os.environ.get("DICTATE_TEST_MIC") == "1" and waveInGetNumDevs() > 0,
                         "opens the microphone: set DICTATE_TEST_MIC=1")
    def test_kept_ready_microphone_starts_at_once(self):
        from dictate.audio import PREROLL_CHUNKS, WarmMic
        mic = WarmMic()
        try:
            time.sleep(0.6)  # it has been open a while, like between dictations
            self.assertTrue(mic.alive())
            got = []
            t0 = time.perf_counter()
            tap = mic.tap(got.append)
            self.assertLess(time.perf_counter() - t0, 0.02)          # no wait for Windows
            self.assertEqual(len(got), PREROLL_CHUNKS)               # the lead-in, at once
            time.sleep(0.3)
            tap.stop()
            n = len(got)
            time.sleep(0.15)
            self.assertEqual(len(got), n)                            # nothing after stop()
            self.assertGreaterEqual(n, PREROLL_CHUNKS + 5)
            mic.refresh()
            time.sleep(0.2)
            self.assertTrue(mic.alive())
        finally:
            mic.close()


if __name__ == "__main__":
    unittest.main()


class AutostartSetupTest(unittest.TestCase):
    """autostart.setup with the registry replaced by a dict."""

    def setUp(self):
        from dictate import autostart
        self.a = autostart
        self.reg = {}
        self.saved = autostart.set_enabled, autostart.current, autostart.command
        autostart.set_enabled = lambda on: self.reg.update(v="NEW") if on else self.reg.pop("v", None)
        autostart.current = lambda: self.reg.get("v")
        autostart.command = lambda minimized: "NEW"
        self.dir = tempfile.TemporaryDirectory()
        self.marker = Path(self.dir.name) / "autostart-setup"

    def tearDown(self):
        self.a.set_enabled, self.a.current, self.a.command = self.saved
        self.dir.cleanup()

    def test_first_run_turns_it_on_even_with_old_settings(self):
        self.assertTrue(self.a.setup(self.marker))
        self.assertEqual(self.reg["v"], "NEW")
        self.assertTrue(self.marker.exists())

    def test_turned_off_stays_off(self):
        self.a.setup(self.marker)
        self.a.set_enabled(False)
        self.assertIsNone(self.a.setup(self.marker))
        self.assertNotIn("v", self.reg)

    def test_follows_a_moved_folder_or_older_copy(self):
        self.a.setup(self.marker)
        self.reg["v"] = '"C:\\old\\dictate.exe" --minimized'
        self.assertIn("repointed", self.a.setup(self.marker))
        self.assertEqual(self.reg["v"], "NEW")


class SystemSetupTest(unittest.TestCase):
    def test_runs_setup_as_dictate_exe_and_leaves_main_alone(self):
        from dictate import autostart, main
        calls = []
        saved = autostart.launcher, autostart.setup, autostart.ensure_shortcut, os.environ.get("DICTATE_NO_SYSTEM_SETUP")
        autostart.launcher = lambda: Path("C:/x/Dictate.exe")
        autostart.setup = lambda marker: calls.append(("setup", marker.name)) or "start with Windows: on"
        autostart.ensure_shortcut = lambda icon: calls.append(("shortcut", icon.name))
        os.environ.pop("DICTATE_NO_SYSTEM_SETUP", None)
        try:
            with tempfile.TemporaryDirectory() as d:
                app = type("FakeApp", (), {"first_run": False, "data_dir": Path(d)})()
                self.assertIsNone(main.system_setup(app))
        finally:
            autostart.launcher, autostart.setup, autostart.ensure_shortcut = saved[:3]
            if saved[3] is not None:
                os.environ["DICTATE_NO_SYSTEM_SETUP"] = saved[3]
        self.assertEqual(calls, [("setup", "autostart-setup"), ("shortcut", "dictate.ico")])


class BarShrinkTest(unittest.TestCase):
    """The real bar window, kept off screen."""

    def test_shrinks_after_ten_seconds_and_hides_on_release(self):
        from dictate import ui
        bar = ui.Bar(W.GetModuleHandleW(None), lambda a: None, lambda: (0.5, 12.0))

        def offscreen():
            bar.scale, bar.work = 1.0, (-20000, -20000, -18000, -18000)
            bar._resize()
        bar._place = offscreen
        try:
            bar.set_state("starting", fresh=True)  # shown before the microphone is open
            self.assertEqual((bar.state, bar.mini), ("starting", False))
            bar.set_state("listening")
            self.assertFalse(bar.mini)
            self.assertEqual(bar.size, (ui.BAR_W, ui.BAR_H))
            bar.shown_at -= ui.SHRINK_AFTER + 0.1
            bar._render()
            self.assertTrue(bar.mini)
            self.assertEqual(bar.size, (ui.DOT, ui.DOT))
            bar.set_state("working", "Fixing grammar…")
            self.assertEqual(bar.state, "hidden")
            bar.set_state("done", "Typed")
            self.assertEqual(bar.state, "hidden")
            bar.set_state("error", "Couldn't type it")
            self.assertEqual((bar.state, bar.mini, bar.size), ("error", False, (ui.BAR_W, ui.BAR_H)))
            # a short dictation keeps the full bar and its result
            bar.set_state("listening", fresh=True)
            bar.set_state("working")
            self.assertEqual((bar.state, bar.mini), ("working", False))
            # clicking the dot brings the full bar back for another ten seconds
            bar.set_state("listening", fresh=True)
            bar.shown_at -= ui.SHRINK_AFTER + 0.1
            bar._render()
            bar._set_mini(False)
            bar._render()
            self.assertFalse(bar.mini)
        finally:
            bar.set_state("hidden")
            W.DestroyWindow(bar.hwnd)
