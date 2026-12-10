"""Sidecar mode for the desktop app: `python -m dictation_engine serve`.

stdin carries framed binary messages; stdout carries one JSON object per line.

Frame = 1 byte kind + 4 byte little-endian payload length + payload.
  S  start a dictation   payload: optional JSON {"sample_rate": 16000, "app": "Slack"}
  A  audio               payload: 16-bit little-endian mono PCM at the start's sample rate
  E  end (key released)  -> {"type": "result", ...DictationResult fields...}
  C  cancel the current dictation
  Q  quit (a dictation still open is finished first and saved to the history)

stdout lines:
  {"type": "ready"}                      once, after start-up
  {"type": "interim", "text": "..."}     live partial transcript while speaking
  {"type": "result", "text": ..., "raw": ..., "asr_path": ..., "timings": {...}, ...}
  {"type": "error", "message": "..."}    a bad frame or an internal error; the server keeps running

Messages are handled strictly in order, so audio for the next dictation that arrives while
the previous one is still being cleaned up waits in the queue; it is never dropped.
Logs go to stderr only; stdout is reserved for the protocol.
"""
from __future__ import annotations

import asyncio
import json
import struct
import sys
import threading

from . import history
from .engine import DictationEngine

KINDS = {b"S", b"A", b"E", b"C", b"Q"}


def encode_frame(kind: bytes, payload: bytes = b"") -> bytes:
    return kind + struct.pack("<I", len(payload)) + payload


def _read_exact(stream, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


class Server:
    def __init__(self, make_config, out=None, history_path=None):
        self.make_config = make_config      # sample_rate -> EngineConfig
        self.out = out or sys.stdout
        self.history_path = history_path    # every finished dictation is appended here
        self.engines: dict[int, DictationEngine] = {}
        self.session = None
        self.app_hint = None

    def record(self, result, note: str | None = None) -> None:
        """Save to history before the app sees the text, so a crash while pasting loses nothing."""
        if not self.history_path:
            return
        rec = history.entry(result, note)
        if rec is None:
            return
        try:
            history.append(self.history_path, rec)
        except OSError as e:
            print(f"serve: could not write history: {e}", file=sys.stderr)

    async def finish_open_session(self) -> None:
        """The app went away (quit, crash, closed pipe) in the middle of a dictation: finish it
        anyway and keep the text in the history."""
        if self.session is None:
            return
        s, self.session = self.session, None
        try:
            r = await s.stop()
        except Exception as e:
            print(f"serve: could not finish the open dictation: {e}", file=sys.stderr)
            return
        self.record(r, "saved after the app closed during this dictation")

    def emit(self, obj: dict) -> None:
        self.out.write(json.dumps(obj) + "\n")
        self.out.flush()

    def engine(self, sample_rate: int) -> DictationEngine:
        if sample_rate not in self.engines:
            self.engines[sample_rate] = DictationEngine(self.make_config(sample_rate))
        return self.engines[sample_rate]

    async def handle(self, kind: bytes, payload: bytes) -> bool:
        """Returns False when the server should exit."""
        if kind == b"Q":
            await self.finish_open_session()
            return False
        if kind == b"S":
            if self.session is not None:
                await self.session.cancel()
            opts = json.loads(payload) if payload else {}
            sr = int(opts.get("sample_rate", 16000))
            eng = self.engine(sr)
            eng.cfg.app = opts.get("app") or eng.cfg.app
            self.session = eng.start(on_interim=lambda t: self.emit({"type": "interim", "text": t}))
        elif kind == b"A":
            if self.session is None:
                self.emit({"type": "error", "message": "audio before start"})
            else:
                self.session.feed(payload)
        elif kind == b"E":
            if self.session is None:
                self.emit({"type": "error", "message": "end before start"})
            else:
                s, self.session = self.session, None
                r = await s.stop()
                self.record(r)
                self.emit({"type": "result", **r.to_dict()})
        elif kind == b"C":
            if self.session is not None:
                await self.session.cancel()
                self.session = None
        return True

    async def run(self, stdin) -> int:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()

        def reader():
            try:
                while True:
                    head = _read_exact(stdin, 5)
                    if head is None:
                        break
                    kind, n = head[:1], struct.unpack("<I", head[1:])[0]
                    if kind not in KINDS or n > 64 * 1024 * 1024:
                        loop.call_soon_threadsafe(q.put_nowait, ("bad", head))
                        break  # framing is lost; the client must restart us
                    payload = _read_exact(stdin, n) if n else b""
                    if payload is None:
                        break
                    loop.call_soon_threadsafe(q.put_nowait, (kind, payload))
            finally:
                loop.call_soon_threadsafe(q.put_nowait, (b"Q", b""))

        threading.Thread(target=reader, daemon=True).start()
        self.emit({"type": "ready"})
        while True:
            kind, payload = await q.get()
            if kind == "bad":
                self.emit({"type": "error", "message": f"bad frame header {payload!r}; exiting"})
                return 1
            try:
                if not await self.handle(kind, payload):
                    return 0
            except Exception as e:
                print(f"serve: {type(e).__name__}: {e}", file=sys.stderr)
                self.emit({"type": "error", "message": f"{type(e).__name__}: {e}"[:300]})
