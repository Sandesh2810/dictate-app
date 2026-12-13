"""Keep-alive HTTP(S) client and batch speech-recognition fallbacks with retries.

Why keep-alive: a fresh HTTPS request pays DNS + TCP + TLS before the first byte, often
100-300 ms. The engine opens the cleanup connection while the user is still speaking
(warm()), so the request after key-up goes out on an already-open socket.
"""
from __future__ import annotations

import http.client
import json
import re
import threading
import time
import urllib.parse

from dictation_eval.providers import (
    USER_AGENT, ProviderError, _base, _key, _terms_prompt, build_multipart, http_post,
    keyterms,
)

from .audio import wav_bytes


class KeepAlivePool:
    """Idle connections per (scheme, host, port). Thread-safe. A connection is taken out of
    the pool for the duration of a request, so an abandoned (timed-out) request never
    blocks the next one: the next one simply opens a new connection."""

    def __init__(self):
        self._lock = threading.Lock()
        self._idle: dict[tuple, list] = {}
        self.opened = 0  # connections created, for tests and diagnostics

    @staticmethod
    def _parts(url: str):
        u = urllib.parse.urlsplit(url)
        port = u.port or (443 if u.scheme == "https" else 80)
        path = u.path + (f"?{u.query}" if u.query else "")
        return (u.scheme, u.hostname, port), path

    def _new(self, key, timeout):
        scheme, host, port = key
        cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        self.opened += 1
        return cls(host, port, timeout=timeout)

    def _take(self, key):
        with self._lock:
            lst = self._idle.get(key)
            return lst.pop() if lst else None

    def _give(self, key, conn):
        with self._lock:
            self._idle.setdefault(key, []).append(conn)

    def warm(self, base_url: str, timeout: float = 5.0) -> None:
        """Open (TCP + TLS) one connection ahead of time. Errors are ignored: the real
        request will open its own connection if this one failed."""
        key, _ = self._parts(base_url)
        with self._lock:
            if self._idle.get(key):
                return
        try:
            c = self._new(key, timeout)
            c.connect()
            self._give(key, c)
        except OSError:
            pass

    def post(self, url: str, headers: dict, data: bytes, timeout: float = 60.0) -> dict:
        key, path = self._parts(url)
        for attempt in (0, 1):
            conn = self._take(key)
            reused = conn is not None
            if conn is None:
                conn = self._new(key, timeout)
            try:
                conn.timeout = timeout
                if conn.sock is not None:
                    conn.sock.settimeout(timeout)
                conn.request("POST", path, body=data, headers={"User-Agent": USER_AGENT, **headers})
                resp = conn.getresponse()
                body = resp.read()
            except (http.client.HTTPException, OSError) as e:
                conn.close()
                if reused and attempt == 0:
                    continue  # the server closed an idle keep-alive socket: retry on a new one
                raise ProviderError(f"network error calling {key[1]}: {type(e).__name__}") from None
            if resp.will_close:
                conn.close()
            else:
                self._give(key, conn)
            if resp.status >= 400:
                detail = body.decode("utf-8", "replace")[:300]
                raise ProviderError(f"HTTP {resp.status} from {url.split('?')[0]}: {detail}")
            try:
                return json.loads(body)
            except json.JSONDecodeError:
                raise ProviderError(f"non-JSON response from {url}: {body[:200]!r}") from None
        raise ProviderError("unreachable")  # pragma: no cover


# --------------------------------------------------------------- batch ASR

_TRANSIENT = re.compile(r"^(HTTP (408|409|425|429|5\d\d)\b|network error)")


def is_transient(err: Exception) -> bool:
    return isinstance(err, ProviderError) and bool(_TRANSIENT.match(str(err)))


def with_retries(fn, retries: int = 1, backoff_s: float = 0.25, deadline: float | None = None):
    """Call fn(); retry transient errors (429, 5xx, network) up to `retries` times with
    exponential backoff, never starting an attempt after `deadline` (perf_counter time)."""
    attempt = 0
    while True:
        try:
            return fn()
        except Exception as e:
            wait = backoff_s * (2 ** attempt)
            if (attempt >= retries or not is_transient(e)
                    or (deadline is not None and time.perf_counter() + wait > deadline)):
                raise
            time.sleep(wait)
            attempt += 1


def deepgram_batch(pcm: bytes, sample_rate: int, terms=None, model=None, language=None,
                   timeout: float = 10.0) -> str:
    import os
    params = [("model", model or os.environ.get("DEEPGRAM_MODEL", "nova-3")),
              ("smart_format", "true"), ("punctuate", "true")]
    if language:
        params.append(("language", language))
    for t in keyterms(terms):
        params.append(("keyterm", t))
    url = _base("DEEPGRAM_BASE_URL", "https://api.deepgram.com") + "/v1/listen?" \
        + urllib.parse.urlencode(params)
    headers = {"Authorization": f"Token {_key('DEEPGRAM_API_KEY')}", "Content-Type": "audio/wav"}
    j = http_post(url, headers, wav_bytes(pcm, sample_rate), timeout)
    try:
        return j["results"]["channels"][0]["alternatives"][0]["transcript"].strip()
    except (KeyError, IndexError, TypeError):
        raise ProviderError(f"unexpected Deepgram response shape: {str(j)[:200]}") from None


def groq_batch(pcm: bytes, sample_rate: int, terms=None, model=None, language=None,
               timeout: float = 10.0) -> str:
    import os
    fields = {"model": model or os.environ.get("GROQ_ASR_MODEL", "whisper-large-v3-turbo"),
              "response_format": "json", "temperature": 0}
    if language:
        fields["language"] = language
    if terms:
        fields["prompt"] = _terms_prompt(terms)
    body, ct = build_multipart(fields, "file", "dictation.wav", wav_bytes(pcm, sample_rate), "audio/wav")
    headers = {"Authorization": f"Bearer {_key('GROQ_API_KEY')}", "Content-Type": ct}
    url = _base("GROQ_BASE_URL", "https://api.groq.com/openai/v1") + "/audio/transcriptions"
    return str(http_post(url, headers, body, timeout).get("text", "")).strip()


BATCH = {"deepgram": deepgram_batch, "groq": groq_batch}
