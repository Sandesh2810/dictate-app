"""PCM helpers: read WAV into 16-bit mono PCM, build WAV bytes, chunk, detect silence."""
from __future__ import annotations

import io
import math
import sys
import wave
from array import array
from pathlib import Path


def read_wav(path: str | Path) -> tuple[bytes, int]:
    """Return (16-bit little-endian mono PCM, sample rate). Stereo is averaged to mono."""
    with wave.open(str(path), "rb") as w:
        ch, sw, sr = w.getnchannels(), w.getsampwidth(), w.getframerate()
        frames = w.readframes(w.getnframes())
    if sw != 2:
        raise ValueError(f"{path}: only 16-bit PCM WAV is supported (got {8 * sw}-bit)")
    if ch == 1:
        return frames, sr
    a = array("h")
    a.frombytes(frames)
    if sys.byteorder == "big":
        a.byteswap()
    mono = array("h", (sum(a[i:i + ch]) // ch for i in range(0, len(a) - ch + 1, ch)))
    if sys.byteorder == "big":
        mono.byteswap()
    return mono.tobytes(), sr


def wav_bytes(pcm: bytes, sample_rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return buf.getvalue()


def chunks(pcm: bytes, sample_rate: int, ms: int = 20):
    step = max(2, int(sample_rate * ms / 1000) * 2)
    for i in range(0, len(pcm), step):
        yield pcm[i:i + step]


def duration_s(pcm: bytes, sample_rate: int) -> float:
    return len(pcm) / 2 / sample_rate if sample_rate else 0.0


def rms(pcm: bytes) -> float:
    a = array("h")
    a.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    if sys.byteorder == "big":
        a.byteswap()
    if not a:
        return 0.0
    return math.sqrt(sum(x * x for x in a) / len(a))


def is_silent(pcm: bytes, threshold: float = 150.0) -> bool:
    """True when the whole recording is near-silent (key tapped, nothing said).
    150 RMS on a 16-bit scale is roughly -47 dBFS; quiet speech sits well above it."""
    return rms(pcm) < threshold


def tone(seconds: float, sample_rate: int = 16000, hz: float = 220.0, amp: int = 6000) -> bytes:
    """A sine wave. Used by tests and smoke checks as 'not silence'."""
    n = int(seconds * sample_rate)
    a = array("h", (int(amp * math.sin(2 * math.pi * hz * i / sample_rate)) for i in range(n)))
    if sys.byteorder == "big":
        a.byteswap()
    return a.tobytes()
