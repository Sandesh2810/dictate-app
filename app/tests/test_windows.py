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


if __name__ == "__main__":
    unittest.main()
