"""Deepgram live (websocket) transcription for one hold-to-talk dictation.

Lifecycle: start() on key-down opens the socket in the background; feed() queues audio
immediately, so speech captured while the socket is still opening is not lost; finish()
on key-up sends CloseStream and waits until the server has returned its last results
and closed the socket (a definite end signal, unlike waiting for "quiet").

Protocol (Deepgram docs): wss://api.deepgram.com/v1/listen with query parameters,
header "Authorization: Token <key>", binary audio frames, text control messages
{"type": "CloseStream"} and, when no audio is sent for a few seconds (a paused dictation),
{"type": "KeepAlive"} so the server does not close the socket after 10 s; server sends {"type": "Results", "is_final": ..., "channel":
{"alternatives": [{"transcript": ...}]}} and finally {"type": "Metadata"}.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.parse

from dictation_eval.providers import keyterms

try:
    from websockets.asyncio.client import connect as ws_connect
    from websockets.exceptions import ConnectionClosed, ConnectionClosedOK, InvalidStatus
    HAVE_WEBSOCKETS = True
except ImportError:  # the engine then uses batch transcription only
    HAVE_WEBSOCKETS = False


class StreamError(Exception):
    pass


def deepgram_ws_url(sample_rate: int, terms=None, model=None, language=None,
                    dictation: bool = False) -> str:
    base = os.environ.get("DEEPGRAM_WS_URL", "wss://api.deepgram.com").rstrip("/")
    params = [
        ("model", model or os.environ.get("DEEPGRAM_MODEL", "nova-3")),
        ("encoding", "linear16"), ("sample_rate", str(sample_rate)), ("channels", "1"),
        ("smart_format", "true"), ("punctuate", "true"), ("interim_results", "true"),
    ]
    if language:
        params.append(("language", language))
    if dictation:
        params.append(("dictation", "true"))  # spoken "comma", "new line" etc.
    for t in keyterms(terms):  # within Deepgram's keyterm limits
        params.append(("keyterm", t))
    return f"{base}/v1/listen?{urllib.parse.urlencode(params)}"


class DeepgramStream:
    def __init__(self, sample_rate: int, terms=None, model=None, language=None,
                 dictation: bool = False, connect_timeout: float = 3.0, on_interim=None):
        if not HAVE_WEBSOCKETS:
            raise StreamError("the 'websockets' package is not installed")
        self.url = deepgram_ws_url(sample_rate, terms, model, language, dictation)
        # The same request without keyterms, for the one case where Deepgram refuses them, and
        # a last resort with the default model and no accent, should Deepgram refuse those.
        self.url_plain = deepgram_ws_url(sample_rate, None, model, language, dictation)
        self.url_basic = deepgram_ws_url(sample_rate, None, None, None, dictation)
        self.used_basic = False
        self.dropped_terms = False
        self.connect_timeout = connect_timeout
        self.on_interim = on_interim
        self.finals: list[str] = []
        self.interim = ""
        self.error: str | None = None
        self.connected_s: float | None = None
        self.bytes_sent = 0
        self.keepalives = 0
        self.keepalive_s = 4.0  # Deepgram: send KeepAlive every 3-5 s when no audio is sent
        self._q: asyncio.Queue = asyncio.Queue()
        self._done = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._t0 = 0.0

    # ------------------------------------------------------------------ public
    def start(self) -> None:
        self._t0 = time.perf_counter()
        self._task = asyncio.create_task(self._run())

    def feed(self, chunk: bytes) -> None:
        """Queue audio. Must be called on the event loop thread (Session.feed handles that)."""
        if not self._done.is_set():
            self._q.put_nowait(chunk)

    def text(self) -> str:
        return " ".join(self.finals).strip()

    def text_with_interim(self) -> str:
        return " ".join(self.finals + ([self.interim] if self.interim else [])).strip()

    async def finish(self, timeout: float) -> str:
        """Ask the server to flush and close; wait at most `timeout` seconds."""
        self._q.put_nowait(None)
        try:
            await asyncio.wait_for(self._done.wait(), timeout)
        except TimeoutError:
            self.error = self.error or f"no final result within {timeout:.1f}s"
            if self._task:
                self._task.cancel()
        return self.text()

    def cancel(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()

    # ---------------------------------------------------------------- internals
    async def _run(self) -> None:
        try:
            key = os.environ.get("DEEPGRAM_API_KEY")
            if not key:
                raise StreamError("DEEPGRAM_API_KEY is not set")
            try:
                ws_cm = await self._open(self.url, key)
            except InvalidStatus as e:
                # HTTP 400 at the handshake means Deepgram refused a parameter; the only
                # one that comes from the user is the word list. Dictate without it rather
                # than lose the fast live path for every dictation.
                status = getattr(getattr(e, "response", None), "status_code", None)
                if status != 400 or (self.url_plain == self.url and self.url_basic == self.url):
                    raise
                ws_cm = None
                if self.url_plain != self.url:
                    try:
                        ws_cm = await self._open(self.url_plain, key)
                        self.dropped_terms = True
                    except InvalidStatus as e2:
                        s2 = getattr(getattr(e2, "response", None), "status_code", None)
                        if s2 != 400 or self.url_basic == self.url_plain:
                            raise
                if ws_cm is None:
                    ws_cm = await self._open(self.url_basic, key)
                    self.used_basic = True
            async with ws_cm as ws:
                self.connected_s = time.perf_counter() - self._t0
                receiver = asyncio.create_task(self._receive(ws))
                getter = None
                while True:
                    if getter is None:
                        getter = asyncio.ensure_future(self._q.get())
                    done, _ = await asyncio.wait({getter, receiver}, timeout=self.keepalive_s,
                                                 return_when=asyncio.FIRST_COMPLETED)
                    if receiver.done():
                        getter.cancel()  # the server closed on us: stop waiting for audio
                        break
                    if not done:
                        # No audio for a while (the user paused): Deepgram closes a silent
                        # socket after 10 s, so tell it we are still here.
                        await ws.send(json.dumps({"type": "KeepAlive"}))
                        self.keepalives += 1
                        continue
                    chunk = getter.result()
                    getter = None
                    if chunk is None:
                        await ws.send(json.dumps({"type": "CloseStream"}))
                        break
                    await ws.send(chunk)
                    self.bytes_sent += len(chunk)
                await receiver
        except asyncio.CancelledError:
            raise
        except ConnectionClosedOK:
            pass
        except Exception as e:  # never includes the key: headers are not in messages
            self.error = self.error or f"{type(e).__name__}: {e}"
        finally:
            self._done.set()

    async def _open(self, url: str, key: str):
        """Connect (the handshake errors surface here) and return the open connection,
        ready for 'async with'."""
        return await ws_connect(url, additional_headers={"Authorization": f"Token {key}"},
                                open_timeout=self.connect_timeout, close_timeout=1.0,
                                max_size=2 ** 22)

    async def _receive(self, ws) -> None:
        try:
            async for msg in ws:
                if isinstance(msg, bytes):
                    continue
                try:
                    d = json.loads(msg)
                except json.JSONDecodeError:
                    continue
                kind = d.get("type")
                if kind == "Results":
                    try:
                        text = (d["channel"]["alternatives"][0].get("transcript") or "").strip()
                    except (KeyError, IndexError, TypeError):
                        continue
                    if d.get("is_final"):
                        if text:
                            self.finals.append(text)
                        self.interim = ""
                    else:
                        self.interim = text
                    if self.on_interim:
                        try:
                            self.on_interim(self.text_with_interim())
                        except Exception:
                            pass
                elif kind == "Error" or "err_code" in d or "err_msg" in d:
                    self.error = f"server error: {d.get('description') or d.get('err_msg') or d}"[:300]
        except ConnectionClosed as e:
            if not isinstance(e, ConnectionClosedOK):
                self.error = self.error or f"connection dropped: {e}"
