"""Record your own audio for each sample: 16 kHz mono WAV, one file per sample id.

    pip install sounddevice
    python -m dictation_eval.record --samples samples/my_voice.jsonl
    python -m dictation_eval.record --list-devices          # pick a microphone with --device N

Read each script EXACTLY as written, including the "um"s, repeated words,
self-corrections and grammar mistakes. The 'spoken' text is the ground truth for ASR
scoring. Use the microphone you will actually dictate with. Files land in
<manifest folder>/audio/<id>.wav, which the loader finds automatically. You can quit any
time; rerunning continues with the samples that have no recording yet.
"""
from __future__ import annotations

import argparse
import math
import sys
import wave
from array import array
from pathlib import Path

from .samples import load_samples

RATE = 16000


def level(pcm: bytes) -> tuple[float, float]:
    """(seconds, RMS in dBFS) of 16-bit mono PCM."""
    a = array("h")
    a.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    if sys.byteorder == "big":
        a.byteswap()
    if not a:
        return 0.0, -120.0
    rms = math.sqrt(sum(x * x for x in a) / len(a))
    return len(a) / RATE, 20 * math.log10(max(rms, 1e-9) / 32768)


def check(pcm: bytes, words: int) -> str | None:
    """A warning if the take looks wrong, else None."""
    secs, db = level(pcm)
    if secs < 0.5:
        return f"only {secs:.1f}s recorded"
    if db < -55:
        return f"very quiet ({db:.0f} dBFS): is the right microphone selected and unmuted?"
    if secs < words * 0.15:
        return f"{secs:.1f}s seems short for {words} words"
    return None


def flush_keys() -> None:
    """Drop keypresses typed before a prompt (e.g. a held-down Enter), so every prompt
    waits for a fresh key. Windows console only; elsewhere a no-op."""
    try:
        import msvcrt
    except ImportError:
        return
    while msvcrt.kbhit():
        msvcrt.getwch()


def ask(prompt: str) -> str:
    flush_keys()
    return input(prompt).strip().lower()


MIN_TAKE_S = 0.5


def has_take(path: Path) -> bool:
    """A usable recording exists (an empty WAV header from a skipped take does not count)."""
    return path.exists() and path.stat().st_size > 44 + int(RATE * 2 * MIN_TAKE_S)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--samples", default="samples/manifest.jsonl")
    ap.add_argument("--audio-dir")
    ap.add_argument("--only", help="comma-separated sample ids")
    ap.add_argument("--redo", action="store_true", help="re-record samples that already have audio")
    ap.add_argument("--device", type=int, help="input device number (see --list-devices)")
    ap.add_argument("--list-devices", action="store_true")
    args = ap.parse_args(argv)

    try:
        import sounddevice as sd
    except ImportError:
        print("This needs the sounddevice package: pip install sounddevice", file=sys.stderr)
        return 2

    if args.list_devices:
        default_in = sd.default.device[0]
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0:
                mark = "  <- default" if i == default_in else ""
                print(f"{i:>3}  {d['name']}{mark}")
        return 0

    samples = load_samples(args.samples, audio_dir=args.audio_dir)
    audio_dir = Path(args.audio_dir) if args.audio_dir else Path(args.samples).parent / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    only = {x.strip() for x in args.only.split(",")} if args.only else None
    todo = [s for s in samples if (not only or s.id in only)
            and (args.redo or not has_take(audio_dir / f"{s.id}.wav"))]
    if not todo:
        print("Every sample already has a recording (use --redo to record again).")
        return 0

    dev = sd.query_devices(args.device if args.device is not None else sd.default.device[0])
    print(f"Microphone: {dev['name']}   (change with --list-devices / --device N)")
    print(f"{len(todo)} to record. Read each line exactly as written, at your normal pace.")

    done = 0
    for n, s in enumerate(todo, 1):
        out = audio_dir / f"{s.id}.wav"
        print(f"\n[{n}/{len(todo)}] {s.id} ({s.kind}) read this aloud:\n\n    {s.spoken}\n")
        cmd = ask("Enter = record, s = skip, q = quit: ")
        if cmd == "q":
            break
        if cmd == "s":
            continue
        pcm = b""
        while True:
            chunks: list[bytes] = []

            def callback(indata, frames, time_info, status):
                chunks.append(bytes(indata))

            with sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16",
                                   device=args.device, callback=callback):
                ask("  Recording... read the sentence, then press Enter. ")
            pcm = b"".join(chunks)
            secs, db = level(pcm)
            if secs < MIN_TAKE_S:
                # never save an empty take: that is what a held-down Enter key produces
                retry = ask(f"  That take was only {secs:.1f}s. Enter = try again, s = skip: ")
                if retry == "s":
                    pcm = b""
                    break
                continue
            warn = check(pcm, len(s.spoken.split()))
            print(f"  {secs:.1f}s, level {db:.0f} dBFS" + (f"  WARNING: {warn}" if warn else ""))
            if ask("  Enter = keep, r = record again: ") != "r":
                break
        if not pcm:
            continue
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(pcm)
        done += 1
    left = sum(1 for s in samples if not has_take(audio_dir / f"{s.id}.wav"))
    print(f"\nSaved {done} recording(s) to {audio_dir}. {left} still to record"
          + (" (run the same command again to continue)." if left else ". All done."))
    return 0


if __name__ == "__main__":
    sys.exit(main())
