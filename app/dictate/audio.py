"""Microphone capture with the Windows waveIn API: 16 kHz mono 16-bit PCM straight from the
default microphone (Windows converts from the device's own format), handed to a callback
in 50 ms chunks."""
from __future__ import annotations

import ctypes
import math
import threading
import time
from array import array
from ctypes import POINTER, Structure, byref, c_void_p, sizeof
from ctypes import wintypes as w

from . import win32 as W

RATE = 16000
CHUNK_MS = 50
CHUNK_BYTES = RATE * 2 * CHUNK_MS // 1000
BUFFERS = 8
WAVE_MAPPER = 0xFFFFFFFF
CALLBACK_EVENT = 0x50000
WHDR_DONE = 0x1


class WAVEFORMATEX(Structure):
    _fields_ = [("wFormatTag", w.WORD), ("nChannels", w.WORD), ("nSamplesPerSec", w.DWORD),
                ("nAvgBytesPerSec", w.DWORD), ("nBlockAlign", w.WORD), ("wBitsPerSample", w.WORD),
                ("cbSize", w.WORD)]


class WAVEHDR(Structure):
    pass


WAVEHDR._fields_ = [("lpData", c_void_p), ("dwBufferLength", w.DWORD), ("dwBytesRecorded", w.DWORD),
                    ("dwUser", W.ULONG_PTR), ("dwFlags", w.DWORD), ("dwLoops", w.DWORD),
                    ("lpNext", POINTER(WAVEHDR)), ("reserved", W.ULONG_PTR)]

_mm = W.winmm
waveInGetNumDevs = W.fn(_mm, "waveInGetNumDevs", w.UINT)
waveInOpen = W.fn(_mm, "waveInOpen", w.UINT, POINTER(W.HANDLE), w.UINT, POINTER(WAVEFORMATEX),
                  W.ULONG_PTR, W.ULONG_PTR, w.DWORD)
waveInPrepareHeader = W.fn(_mm, "waveInPrepareHeader", w.UINT, W.HANDLE, POINTER(WAVEHDR), w.UINT)
waveInUnprepareHeader = W.fn(_mm, "waveInUnprepareHeader", w.UINT, W.HANDLE, POINTER(WAVEHDR), w.UINT)
waveInAddBuffer = W.fn(_mm, "waveInAddBuffer", w.UINT, W.HANDLE, POINTER(WAVEHDR), w.UINT)
waveInStart = W.fn(_mm, "waveInStart", w.UINT, W.HANDLE)
waveInReset = W.fn(_mm, "waveInReset", w.UINT, W.HANDLE)
waveInClose = W.fn(_mm, "waveInClose", w.UINT, W.HANDLE)


def loudness(pcm: bytes) -> float:
    """RMS of a chunk, mapped from -60..-10 dBFS onto 0..1 so normal speech fills the meter."""
    a = array("h", pcm[: len(pcm) // 2 * 2])
    if not a:
        return 0.0
    rms = math.sqrt(sum(s * s for s in a) / len(a)) / 32768.0
    if rms <= 0:
        return 0.0
    return min(1.0, max(0.0, (20 * math.log10(rms) + 60) / 50))


class Recorder:
    """Open the default microphone and call on_audio(bytes) for every chunk until stop()."""

    def __init__(self, on_audio):
        self.on_audio = on_audio
        self.paused = False
        self.level = 0.0
        self._stop = threading.Event()
        self._handle = W.HANDLE()
        self._event = W.CreateEventW(None, False, False, None)
        fmt = WAVEFORMATEX(1, 1, RATE, RATE * 2, 2, 16, 0)
        err = waveInOpen(byref(self._handle), WAVE_MAPPER, byref(fmt), self._event or 0, 0, CALLBACK_EVENT)
        if err:
            W.CloseHandle(self._event)
            raise OSError("no microphone found" if waveInGetNumDevs() == 0 else f"the microphone could not be opened (error {err})")
        self._bufs = [ctypes.create_string_buffer(CHUNK_BYTES) for _ in range(BUFFERS)]
        self._hdrs = [WAVEHDR() for _ in range(BUFFERS)]
        for b, h in zip(self._bufs, self._hdrs):
            h.lpData, h.dwBufferLength = ctypes.addressof(b), CHUNK_BYTES
            waveInPrepareHeader(self._handle, byref(h), sizeof(WAVEHDR))
            waveInAddBuffer(self._handle, byref(h), sizeof(WAVEHDR))
        self._next = 0
        waveInStart(self._handle)
        self._thread = threading.Thread(target=self._run, name="microphone", daemon=True)
        self._thread.start()

    def _drain(self) -> None:
        """Hand over every finished buffer, in order, and give it back to Windows."""
        while True:
            h = self._hdrs[self._next]
            if not h.dwFlags & WHDR_DONE:
                return
            data = ctypes.string_at(h.lpData, h.dwBytesRecorded)
            if data:
                if self.paused:
                    self.level = 0.0
                else:
                    self.level = loudness(data)
                    self.on_audio(data)
            h.dwBytesRecorded = 0
            waveInAddBuffer(self._handle, byref(h), sizeof(WAVEHDR))  # clears WHDR_DONE
            self._next = (self._next + 1) % BUFFERS

    def _run(self) -> None:
        while not self._stop.is_set():
            W.WaitForSingleObject(self._event, 100)
            self._drain()

    def stop(self) -> None:
        """Stop and hand over the audio still in Windows' buffers. Every chunk has reached
        on_audio when this returns."""
        self._stop.set()
        self._thread.join()
        waveInReset(self._handle)  # marks the partly filled buffer done, returns the rest
        self._drain_after_reset()
        for h in self._hdrs:
            waveInUnprepareHeader(self._handle, byref(h), sizeof(WAVEHDR))
        waveInClose(self._handle)
        W.CloseHandle(self._event)

    def _drain_after_reset(self) -> None:
        # After a reset every buffer is done; the ones holding audio come first, in order.
        for _ in range(BUFFERS):
            h = self._hdrs[self._next]
            if h.dwFlags & WHDR_DONE and h.dwBytesRecorded and not self.paused:
                self.on_audio(ctypes.string_at(h.lpData, h.dwBytesRecorded))
            h.dwBytesRecorded = 0
            self._next = (self._next + 1) % BUFFERS


# ------------------------------------------------------------------ microphone kept ready

PREROLL_CHUNKS = 6  # 0.3 s kept from just before the key went down


class WarmMic:
    """The "keep the microphone ready" setting: the microphone stays open so a dictation starts
    at once instead of waiting for Windows to open it (0.3 s or more). Between dictations the
    audio is thrown away, except the last PREROLL_CHUNKS in memory, which a dictation starts
    with so a word said right as the key goes down is kept. Nothing is saved or sent until
    tap() hands the audio to a dictation."""

    def __init__(self, open_recorder=Recorder):
        self._open = open_recorder
        self._lock = threading.Lock()
        self._sink = None            # the current dictation's Tap, if any
        self._pre: list[bytes] = []
        self.last_audio = time.monotonic()
        self._rec = self._open(self._on_audio)

    def _on_audio(self, data: bytes) -> None:
        with self._lock:
            self.last_audio = time.monotonic()
            tap = self._sink
            if tap is None:
                self._pre.append(data)
                del self._pre[:-PREROLL_CHUNKS]
                return
        tap._deliver(data)

    @property
    def level(self) -> float:
        return self._rec.level

    def alive(self, quiet_s: float = 0.5) -> bool:
        """False if no audio came for a while (microphone unplugged, or the PC slept)."""
        return time.monotonic() - self.last_audio < quiet_s

    def tap(self, on_audio) -> "Tap":
        """Start handing audio to on_audio, beginning with the moments before this call."""
        t = Tap(self, on_audio)
        with self._lock:
            for data in self._pre:
                t._deliver(data)
            self._pre = []
            self._sink = t
        return t

    def _untap(self, t: "Tap") -> None:
        with self._lock:
            if self._sink is t:
                self._sink = None

    def refresh(self) -> None:
        """Reopen the microphone (to follow a change of default microphone), with no gap:
        the old one keeps running until the new one is open."""
        new = self._open(self._on_audio)
        with self._lock:
            old, self._rec = self._rec, new
        old.stop()

    def close(self) -> None:
        with self._lock:
            self._sink = None
        self._rec.stop()


class Tap:
    """One dictation's share of a WarmMic, used like a Recorder: paused, level, stop()."""

    def __init__(self, mic: WarmMic, on_audio):
        self.mic, self.on_audio = mic, on_audio
        self.paused = False
        self._got = threading.Event()
        self._lock = threading.Lock()
        self._closed = False

    @property
    def level(self) -> float:
        return 0.0 if self.paused else self.mic.level

    def _deliver(self, data: bytes) -> None:
        with self._lock:  # never a chunk after stop() returned
            if self._closed:
                return
            self._got.set()
            if not self.paused:
                self.on_audio(data)

    def stop(self) -> None:
        """Wait for the chunk being recorded now (it ends within CHUNK_MS), so the audio up
        to this moment is handed over, then let go of the microphone's audio."""
        self._got.clear()
        self._got.wait(2 * CHUNK_MS / 1000)
        with self._lock:
            self._closed = True
        self.mic._untap(self)
