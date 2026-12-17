"""The dictation engine: streaming ASR -> failover -> time-boxed LLM grammar cleanup.

Guarantees it is built around (each one has a test):
  * Nothing you say is lost while the connection opens: audio is buffered from key-down.
  * The full recording is kept, so if streaming fails at any point the same audio is
    re-sent to a batch provider (Deepgram, then Groq Whisper), with retries on 429/5xx.
  * The LLM grammar pass has a hard time budget. If it is late, errors, or returns
    something that does not look like a cleaned transcript, you get the rule-based
    cleanup of the raw text instead. You never wait longer than the budget for it.
  * If every recognizer fails, the audio is saved to disk so the dictation can be retried.
  * Silence (key tapped, nothing said) returns nothing and calls no service.
"""
from __future__ import annotations

import asyncio
import datetime
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from dictation_eval.providers import (
    AnthropicCleanup, GroqCleanup, ProviderError, RuleCleanup, _base,
)

from . import audio as A
from .stream import HAVE_WEBSOCKETS, DeepgramStream
from .transport import BATCH, KeepAlivePool, is_transient, with_retries


@dataclass
class EngineConfig:
    sample_rate: int = 16000
    terms: list[str] = field(default_factory=list)   # personal dictionary
    app: str | None = None                           # target app hint for the LLM
    stream: bool = True                              # use the websocket stream when possible
    asr_model: str | None = None
    language: str | None = None
    dictation_commands: bool = False                 # Deepgram 'dictation' (spoken punctuation)
    fallbacks: tuple[str, ...] = ("deepgram", "groq")
    cleanup: str = "anthropic"                       # anthropic | groq | rules | none
    style: str = "grammar"                           # grammar | light
    english: str | None = None                       # spelling: en-US, en-GB, en-IN, en-AU, en-CA
    llm_model: str | None = None
    cleanup_budget_s: float = 1.5                    # budget for a short dictation ...
    cleanup_budget_per_word_s: float = 0.02          # ... plus this per word: the AI writes the
    cleanup_budget_max_s: float = 6.0                # whole text back, so long ones take longer
    spoken_punctuation: bool = True                  # "comma", "full stop", "new line", quotes
    llm_retries: int = 1                             # retry a rejected/transient LLM answer
    llm_retry_min_s: float = 0.4                     # ...only if this much budget is left
    connect_timeout_s: float = 3.0
    finalize_timeout_s: float = 2.5
    batch_timeout_s: float = 10.0
    retries: int = 1
    min_llm_words: int = 4                           # shorter than this: rules only
    save_failed_dir: str | None = "failed"


@dataclass
class DictationResult:
    text: str
    raw: str
    asr_path: str
    cleanup_path: str
    timings: dict
    notes: list[str] = field(default_factory=list)
    error: str | None = None
    saved_audio: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


class DictationEngine:
    def __init__(self, cfg: EngineConfig | None = None):
        self.cfg = cfg or EngineConfig()
        self.pool = KeepAlivePool()
        self.rules = RuleCleanup(spoken_punctuation=self.cfg.spoken_punctuation)
        self.cleaner = None
        self._cleaner_base = None
        c = self.cfg
        llm_timeout = max(c.cleanup_budget_s, c.cleanup_budget_max_s) + 2.0
        if c.cleanup == "anthropic":
            self.cleaner = AnthropicCleanup(c.llm_model, style=c.style, english=c.english,
                                            timeout=llm_timeout)
            self._cleaner_base = _base("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
        elif c.cleanup == "groq":
            self.cleaner = GroqCleanup(c.llm_model, style=c.style, english=c.english,
                                       timeout=llm_timeout)
            self._cleaner_base = _base("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
        elif c.cleanup not in ("rules", "none"):
            raise ProviderError(f"unknown cleanup '{c.cleanup}'")
        if self.cleaner is not None:
            self.cleaner._post = self.pool.post  # keep-alive transport

    def budget_s(self, words: int) -> float:
        """Time allowed for the AI cleanup of a dictation of this many words. A fixed 1.5 s
        made every long dictation (about 60 words and up) miss the budget and fall back to
        the rule-based cleanup, which cannot fix grammar."""
        c = self.cfg
        return max(c.cleanup_budget_s,
                   min(c.cleanup_budget_max_s, c.cleanup_budget_s + c.cleanup_budget_per_word_s * words))

    def start(self, on_interim=None) -> "Session":
        """Call on key-down, inside a running event loop."""
        return Session(self, on_interim)

    async def transcribe_pcm(self, pcm: bytes, speed: float = 0.0, on_interim=None) -> DictationResult:
        """Convenience: play a finished recording through a session. speed=1.0 feeds it at
        real-time pace (as if spoken now); speed=0 feeds it all at once."""
        s = self.start(on_interim)
        t0 = time.perf_counter()
        for i, ch in enumerate(A.chunks(pcm, self.cfg.sample_rate, 20)):
            s.feed(ch)
            if speed > 0:
                target = t0 + (i + 1) * 0.02 / speed
                delay = target - time.perf_counter()
                if delay > 0:
                    await asyncio.sleep(delay)
        if speed <= 0:
            await asyncio.sleep(0)
        return await s.stop()


class Session:
    def __init__(self, engine: DictationEngine, on_interim=None):
        self.engine = engine
        self.cfg = engine.cfg
        self.loop = asyncio.get_running_loop()
        self._loop_thread = threading.get_ident()
        self.pcm = bytearray()
        self.notes: list[str] = []
        self.t_start = time.perf_counter()
        self.stream: DeepgramStream | None = None
        if self.cfg.stream and HAVE_WEBSOCKETS:
            try:
                self.stream = DeepgramStream(
                    self.cfg.sample_rate, self.cfg.terms, self.cfg.asr_model, self.cfg.language,
                    self.cfg.dictation_commands, self.cfg.connect_timeout_s, on_interim)
                self.stream.start()
            except Exception as e:
                self.stream = None
                self.notes.append(f"stream not started: {e}")
        elif self.cfg.stream:
            self.notes.append("stream unavailable (websockets not installed); using batch")
        if engine.cleaner is not None and engine._cleaner_base:
            # open the cleanup connection while the user is still talking
            self.loop.run_in_executor(None, engine.pool.warm, engine._cleaner_base)

    def feed(self, chunk: bytes) -> None:
        """Add audio. Safe to call from any thread (e.g. a microphone callback)."""
        if threading.get_ident() == self._loop_thread:
            self._feed(bytes(chunk))
        else:
            self.loop.call_soon_threadsafe(self._feed, bytes(chunk))

    def _feed(self, chunk: bytes) -> None:
        self.pcm += chunk
        if self.stream is not None:
            self.stream.feed(chunk)

    async def cancel(self) -> None:
        if self.stream is not None:
            self.stream.cancel()

    async def stop(self) -> DictationResult:
        """Call on key-up. Returns the final text."""
        await asyncio.sleep(0)  # let any feed() scheduled from another thread land first
        c = self.cfg
        t_rel = time.perf_counter()
        pcm = bytes(self.pcm)
        timings = {"audio_s": round(A.duration_s(pcm, c.sample_rate), 3)}

        if timings["audio_s"] < 0.2 or A.is_silent(pcm):
            await self.cancel()
            timings["release_to_text_s"] = round(time.perf_counter() - t_rel, 3)
            return DictationResult("", "", "silence", "none", timings, self.notes)

        raw, path, partial = None, None, ""
        if self.stream is not None:
            text = await self.stream.finish(c.finalize_timeout_s)
            partial = self.stream.text_with_interim()
            if self.stream.connected_s is not None:
                timings["connect_s"] = round(self.stream.connected_s, 3)
            if self.stream.dropped_terms:
                self.notes.append("Deepgram refused the word list; dictated without it")
            if getattr(self.stream, "used_basic", False):
                self.notes.append("Deepgram refused the chosen accent or model; used its default")
            if self.stream.error is None and (text or timings["audio_s"] < 1.0):
                raw, path = text, "deepgram-stream"
            else:
                self.notes.append(f"stream: {self.stream.error or 'empty transcript'}")

        if raw is None:
            deadline = time.perf_counter() + c.batch_timeout_s
            for name in c.fallbacks:
                fn = BATCH.get(name)
                if fn is None:
                    self.notes.append(f"{name}: unknown fallback")
                    continue
                # Deepgram takes the chosen model and accent; Whisper (Groq) takes its own model
                # and only the language part of the accent ("en-IN" -> "en").
                model = c.asr_model if name == "deepgram" else None
                lang = c.language if name == "deepgram" else (c.language or "")[:2] or None
                try:
                    raw = await asyncio.to_thread(
                        with_retries,
                        lambda fn=fn, model=model, lang=lang: fn(
                            pcm, c.sample_rate, c.terms, model, lang,
                            max(1.0, deadline - time.perf_counter())),
                        c.retries, 0.25, deadline)
                    path = f"{name}-batch"
                    break
                except Exception as e:
                    self.notes.append(f"{name}: {e}"[:300])

        if raw is None and partial:
            raw, path = partial, "deepgram-stream-partial"
            self.notes.append("used the partial streaming transcript; batch fallbacks failed")

        timings["release_to_raw_s"] = round(time.perf_counter() - t_rel, 3)

        if raw is None:
            saved = self._save_failed(pcm)
            timings["release_to_text_s"] = round(time.perf_counter() - t_rel, 3)
            msg = "all speech recognition providers failed"
            if saved:
                msg += f"; audio saved to {saved}"
            return DictationResult("", "", "failed", "none", timings, self.notes, msg, saved)

        t_c = time.perf_counter()
        text, cpath = await self._cleanup(raw)
        timings["cleanup_s"] = round(time.perf_counter() - t_c, 3)
        timings["release_to_text_s"] = round(time.perf_counter() - t_rel, 3)
        return DictationResult(text, raw, path, cpath, timings, self.notes)

    async def _cleanup(self, raw: str) -> tuple[str, str]:
        c, eng = self.cfg, self.engine
        if not raw.strip():
            return "", "none"
        if c.cleanup == "none":
            return raw, "none"
        rules = eng.rules.clean(raw, c.terms).text
        if eng.cleaner is None:
            return rules, "rules"
        if len(raw.split()) < c.min_llm_words:
            return rules, "rules (short)"
        # One budget covers every attempt. A rejected answer or a transient error gets
        # another try only while enough of the budget is left for a call to finish.
        budget = eng.budget_s(len(raw.split()))
        deadline = time.perf_counter() + budget
        fail_path = "rules (LLM error)"
        for attempt in range(c.llm_retries + 1):
            left = deadline - time.perf_counter()
            if attempt and left < c.llm_retry_min_s:
                self.notes.append(f"no time left in the {budget:.1f}s budget to retry the LLM")
                break
            try:
                res = await asyncio.wait_for(
                    asyncio.to_thread(eng.cleaner.clean, raw, c.terms or None, c.app), left)
            except TimeoutError:
                self.notes.append(f"LLM cleanup over its {budget:.1f}s budget")
                return rules, "rules (LLM over budget)"
            except Exception as e:
                self.notes.append(f"LLM cleanup failed: {e}"[:300])
                fail_path = "rules (LLM error)"
                if not is_transient(e):
                    break
                continue
            if res.fell_back:
                self.notes.append(f"LLM output rejected by the guard: {res.meta.get('rejected', '')!r}"[:300])
                fail_path = "rules (LLM output rejected)"
                continue
            return res.text, eng.cleaner.name + (" (retry)" if attempt else "")
        return rules, fail_path

    def _save_failed(self, pcm: bytes) -> str | None:
        d = self.cfg.save_failed_dir
        if not d:
            return None
        try:
            Path(d).mkdir(parents=True, exist_ok=True)
            p = Path(d) / f"dictation-{datetime.datetime.now():%Y%m%d-%H%M%S-%f}.wav"
            p.write_bytes(A.wav_bytes(pcm, self.cfg.sample_rate))
            return str(p)
        except OSError:
            return None
