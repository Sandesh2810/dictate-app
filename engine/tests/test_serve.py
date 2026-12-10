"""The desktop app's sidecar protocol, tested by running `python -m dictation_engine serve`
as a real subprocess against the local Deepgram-live and HTTP stand-ins."""
import asyncio
import json
import os
import sys
import unittest
from pathlib import Path

from dictation_engine import audio as A
from dictation_engine import history
from dictation_engine.serve import encode_frame

from .test_engine import HAVE_WS, SPEECH, EngineCase, WSStub

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(HAVE_WS, "websockets not installed (use .venv)")
class ServeTests(EngineCase):
    async def spawn(self, ws_url, *extra):
        env = dict(os.environ, DICTATION_EVAL_NO_DOTENV="1", DEEPGRAM_WS_URL=ws_url)
        self.proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "dictation_engine", "serve",
            "--save-failed", str(self.dir / "failed"), "--finalize-timeout", "1", *extra,
            cwd=ROOT, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        self.addAsyncCleanup(self.reap)
        self.assertEqual(await self.line(), {"type": "ready"})

    async def reap(self):
        if self.proc.returncode is None:
            self.proc.kill()
            await self.proc.wait()

    async def line(self, timeout=10.0) -> dict:
        raw = await asyncio.wait_for(self.proc.stdout.readline(), timeout)
        self.assertTrue(raw, "sidecar closed stdout")
        return json.loads(raw)

    async def send(self, kind: bytes, payload: bytes = b""):
        self.proc.stdin.write(encode_frame(kind, payload))
        await self.proc.stdin.drain()

    async def until_result(self) -> tuple[dict, list[str]]:
        interims = []
        while True:
            msg = await self.line()
            if msg["type"] == "interim":
                interims.append(msg["text"])
            elif msg["type"] in ("result", "error"):
                return msg, interims

    async def dictate(self, pcm=SPEECH, opts=None):
        await self.send(b"S", json.dumps(opts or {"sample_rate": 16000}).encode())
        for ch in A.chunks(pcm, 16000):
            await self.send(b"A", ch)
        await self.send(b"E")
        return await self.until_result()

    async def test_two_dictations_then_quit(self):
        async with WSStub() as ws:
            await self.spawn(ws.url)
            r1, interims = await self.dictate(opts={"sample_rate": 16000, "app": "Slack"})
            r2, _ = await self.dictate()
            await self.send(b"Q")
            code = await asyncio.wait_for(self.proc.wait(), 10)
        self.assertEqual(r1["type"], "result")
        self.assertEqual(r1["text"], "So I was thinking we should meet on Thursday.")
        self.assertEqual(r1["asr_path"], "deepgram-stream")
        self.assertIn("so I was", interims)
        self.assertEqual(r2["text"], r1["text"])
        self.assertEqual(ws.bytes, 2 * len(SPEECH))
        self.assertEqual(code, 0)
        body = json.loads([r for r in self.http.requests if r["path"] == "/v1/messages"][0]["body"])
        self.assertIn("Target app: Slack", body["messages"][-1]["content"])

    async def test_cancel_discards_the_dictation(self):
        async with WSStub() as ws:
            await self.spawn(ws.url)
            await self.send(b"S")
            await self.send(b"A", SPEECH[:3200])
            await self.send(b"C")
            r, _ = await self.dictate()
        self.assertEqual(r["type"], "result")
        self.assertEqual([x for x in self.http.requests if x["path"] == "/v1/messages"].__len__(), 1)

    async def test_protocol_errors_are_reported_and_survivable(self):
        async with WSStub() as ws:
            await self.spawn(ws.url)
            await self.send(b"A", b"\x00\x00")
            self.assertEqual(await self.line(), {"type": "error", "message": "audio before start"})
            await self.send(b"E")
            self.assertEqual(await self.line(), {"type": "error", "message": "end before start"})
            r, _ = await self.dictate()
            self.assertEqual(r["type"], "result")
            self.proc.stdin.write(b"Zgarbage")
            await self.proc.stdin.drain()
            msg = await self.line()
            code = await asyncio.wait_for(self.proc.wait(), 10)
        self.assertEqual(msg["type"], "error")
        self.assertIn("bad frame", msg["message"])
        self.assertEqual(code, 1)

    async def test_stdin_closed_means_exit(self):
        async with WSStub() as ws:
            await self.spawn(ws.url)
            self.proc.stdin.close()
            code = await asyncio.wait_for(self.proc.wait(), 10)
        self.assertEqual(code, 0)

    async def test_history_is_written_before_the_result_is_sent(self):
        hist = self.dir / "history.jsonl"
        async with WSStub() as ws:
            await self.spawn(ws.url, "--history", str(hist))
            await self.send(b"S")
            await self.send(b"A", SPEECH[:3200])
            await self.send(b"C")                       # cancelled: not kept
            r, _ = await self.dictate()
            on_disk_when_result_arrived = hist.read_text(encoding="utf-8")
            await self.dictate(pcm=b"\x00\x00" * 16000)  # silence: not kept
            await self.send(b"Q")
            await asyncio.wait_for(self.proc.wait(), 10)
        self.assertIn(r["text"], on_disk_when_result_arrived)
        rows = history.read(hist)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "So I was thinking we should meet on Thursday.")
        self.assertEqual(rows[0]["raw"], "so I was thinking we should meet on Thursday")
        self.assertTrue(rows[0]["time"])
        self.assertIsNone(rows[0]["note"])

    async def test_app_closing_mid_dictation_still_saves_it(self):
        """The app crashes (its end of the pipe closes) while the user is still talking."""
        hist = self.dir / "history.jsonl"
        async with WSStub() as ws:
            await self.spawn(ws.url, "--history", str(hist))
            await self.send(b"S")
            for ch in A.chunks(SPEECH, 16000):
                await self.send(b"A", ch)
            self.proc.stdin.close()                      # no E frame: the app is gone
            code = await asyncio.wait_for(self.proc.wait(), 15)
        self.assertEqual(code, 0)
        rows = history.read(hist)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "So I was thinking we should meet on Thursday.")
        self.assertIn("app closed", rows[0]["note"])

    def test_history_reader_skips_a_torn_last_line(self):
        hist = self.dir / "h.jsonl"
        history.append(hist, {"text": "first"})
        history.append(hist, {"text": "second"})
        with open(hist, "a", encoding="utf-8") as f:
            f.write('{"text": "half wri')                # power cut mid-write
        self.assertEqual([r["text"] for r in history.read(hist)], ["second", "first"])
        self.assertEqual([r["text"] for r in history.read(hist, limit=1)], ["second"])
        history.append(hist, {"text": "after the cut"})
        self.assertEqual(history.read(hist, limit=1)[0]["text"], "after the cut")

    async def test_keys_never_on_stdout_or_stderr(self):
        async with WSStub(mode="reject") as ws:
            await self.spawn(ws.url)
            r, _ = await self.dictate()
            await self.send(b"Q")
            out, err = await asyncio.wait_for(self.proc.communicate(), 10)
        blob = json.dumps(r) + out.decode() + err.decode()
        for k in ("test-dg", "test-ant", "test-groq"):
            self.assertNotIn(k, blob)
        self.assertEqual(r["asr_path"], "deepgram-batch")
