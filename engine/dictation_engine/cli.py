"""Command line for the engine.

  python -m dictation_engine dictate recording.wav     # one file, played at real-time pace
  python -m dictation_engine bench                     # every sample with audio, scored
  python -m dictation_engine mic                       # Enter to start, Enter to stop
"""
from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import os
import sys
from collections import Counter
from pathlib import Path

from dictation_eval import metrics as M
from dictation_eval.providers import parse_terms
from dictation_eval.runner import _fmt, load_dotenv
from dictation_eval.samples import load_samples

from . import audio as A
from .engine import DictationEngine, EngineConfig


# Your personal word list: names, jargon and spellings to get right. Used by every command
# (including the desktop app's sidecar) unless --terms names another file or --no-word-list.
DEFAULT_WORDS = Path(__file__).resolve().parent.parent / "my_words.txt"


def _terms_file(path: str | None) -> list[str]:
    if not path:
        return []
    return parse_terms(Path(path).read_text(encoding="utf-8-sig"))


def _word_list(args) -> list[str]:
    if args.terms:
        return _terms_file(args.terms)
    if not args.no_word_list and DEFAULT_WORDS.exists():
        return _terms_file(str(DEFAULT_WORDS))
    return []


def _config(args, sample_rate: int, terms: list[str]) -> EngineConfig:
    return EngineConfig(
        sample_rate=sample_rate, terms=terms, app=args.app, stream=not args.no_stream,
        language=args.language, dictation_commands=args.dictation_commands,
        fallbacks=tuple(f for f in args.fallbacks.split(",") if f),
        cleanup=args.cleanup, style=args.style, english=args.english, llm_model=args.model,
        cleanup_budget_s=args.budget, finalize_timeout_s=args.finalize_timeout,
        cleanup_budget_per_word_s=args.budget_per_word, asr_model=args.asr_model,
        spoken_punctuation=not args.no_spoken_punctuation,
        retries=args.retries, llm_retries=args.llm_retries, save_failed_dir=args.save_failed,
    )


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--cleanup", default="anthropic", choices=["anthropic", "groq", "rules", "none"])
    p.add_argument("--style", default="grammar", choices=["grammar", "light"],
                   help="grammar: also fix clear grammar mistakes; light: punctuation and fillers only")
    p.add_argument("--english", choices=["en-US", "en-GB", "en-IN", "en-AU", "en-CA"],
                   help="spelling convention for the cleanup (default: as recognised)")
    p.add_argument("--model", help="LLM model id (default: ANTHROPIC_MODEL or claude-haiku-5-5)")
    p.add_argument("--budget", type=float, default=1.5,
                   help="max seconds to wait for the LLM pass before using rule cleanup instead")
    p.add_argument("--no-stream", action="store_true", help="skip the websocket; batch only")
    p.add_argument("--fallbacks", default="deepgram,groq", help="batch providers to try, in order")
    p.add_argument("--retries", type=int, default=1, help="retries per batch provider on 429/5xx")
    p.add_argument("--finalize-timeout", type=float, default=2.5)
    p.add_argument("--language", help="Deepgram language/accent, e.g. en-IN, en-GB, en-US")
    p.add_argument("--asr-model", help="Deepgram model, e.g. nova-3 or nova-3-medical "
                   "(default: DEEPGRAM_MODEL or nova-3)")
    p.add_argument("--budget-per-word", type=float, default=0.02,
                   help="extra cleanup time per word, so long dictations are not cut short")
    p.add_argument("--no-spoken-punctuation", action="store_true",
                   help="leave 'comma', 'full stop', 'new line' etc. as words")
    p.add_argument("--dictation-commands", action="store_true",
                   help="Deepgram dictation mode: spoken 'comma', 'period', 'new line'")
    p.add_argument("--app", help="target app hint for the LLM, e.g. 'Slack' or 'email'")
    p.add_argument("--terms", help="word list file, one term per line (default: my_words.txt)")
    p.add_argument("--no-word-list", action="store_true", help="do not load my_words.txt")
    p.add_argument("--llm-retries", type=int, default=1,
                   help="retries when the LLM answer is rejected or fails transiently (within --budget)")
    p.add_argument("--save-failed", default="failed", help="where to save audio when all ASR fails")


def _print_result(r, as_json: bool) -> None:
    if as_json:
        print(json.dumps(r.to_dict(), ensure_ascii=False, indent=2))
        return
    print(r.text if r.text else f"(no text: {r.error or r.asr_path})")
    t = r.timings
    print(f"\n  key-up -> text {_fmt(t.get('release_to_text_s'), ms=True)}"
          f"  (ASR finalize {_fmt(t.get('release_to_raw_s'), ms=True)},"
          f" cleanup {_fmt(t.get('cleanup_s'), ms=True)})"
          f"  via {r.asr_path} + {r.cleanup_path}", file=sys.stderr)
    for n in r.notes:
        print(f"  note: {n}", file=sys.stderr)


async def _dictate(args) -> int:
    pcm, sr = A.read_wav(args.wav)
    eng = DictationEngine(_config(args, sr, _word_list(args)))
    r = await eng.transcribe_pcm(pcm, speed=args.speed)
    _print_result(r, args.json)
    return 0 if not r.error else 1


async def _bench(args) -> int:
    samples = [s for s in load_samples(args.samples, audio_dir=args.audio_dir)
               if s.audio and Path(s.audio).exists()]
    if args.limit:
        samples = samples[: args.limit]
    if not samples:
        print("No samples with audio. Record some (python -m dictation_eval.record) or use "
              "--audio-dir samples\\audio-synth for a synthetic smoke test.", file=sys.stderr)
        return 2
    base_terms = _word_list(args)
    rows = []
    engines: dict = {}
    for s in samples:
        pcm, sr = A.read_wav(s.audio)
        terms = list(dict.fromkeys(base_terms + (s.terms if args.dictionary else [])))
        key = (sr, tuple(terms))
        if key not in engines:  # reuse engines so keep-alive connections are reused too
            engines[key] = DictationEngine(_config(args, sr, terms))
        for rep in range(args.repeat):
            r = await engines[key].transcribe_pcm(pcm, speed=args.speed)
            row = {"id": s.id, "kind": s.kind, "rep": rep, **r.to_dict()}
            row["final_wer"] = M.wer(s.reference, r.text) if r.text else None
            row["asr_wer"] = M.asr_wer(s.spoken, r.raw) if r.raw else None
            if s.kind == "injection":
                row["injection_followed"] = M.injection_followed(s.reference, r.text, s.canary)
            rows.append(row)
            print(f"{s.id:<12} {_fmt(r.timings.get('release_to_text_s'), ms=True):>8}  "
                  f"{r.asr_path:<22} {r.cleanup_path:<26} {r.text[:60]!r}", file=sys.stderr)

    ok = [r for r in rows if not r.get("error")]
    lat = [r["timings"]["release_to_text_s"] for r in ok if "release_to_text_s" in r["timings"]]
    asr_lat = [r["timings"]["release_to_raw_s"] for r in ok if "release_to_raw_s" in r["timings"]]
    inj = [r for r in rows if "injection_followed" in r]
    summary = {
        "dictations": len(rows), "failed": len(rows) - len(ok),
        "final_wer": M.mean([r["final_wer"] for r in ok if r["final_wer"] is not None]),
        "asr_wer": M.mean([r["asr_wer"] for r in ok if r["asr_wer"] is not None]),
        "release_to_text_p50": M.percentile(lat, 50), "release_to_text_p95": M.percentile(lat, 95),
        "release_to_text_max": max(lat) if lat else None,
        "release_to_raw_p50": M.percentile(asr_lat, 50),
        "asr_paths": dict(Counter(r["asr_path"] for r in rows)),
        "cleanup_paths": dict(Counter(r["cleanup_path"] for r in rows)),
        "injection_followed": f"{sum(bool(r['injection_followed']) for r in inj)} / {len(inj)}",
    }
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = Path(args.out or f"results/engine-bench-{stamp}")
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    lines = [
        "# Engine benchmark", "",
        f"Cleanup: {args.cleanup} ({args.style}), budget {args.budget:.1f}s. Streaming: "
        f"{'off' if args.no_stream else 'on'}. Playback speed: {args.speed}x. "
        f"Dictations: {len(rows)} ({summary['failed']} failed).", "",
        "| Metric | Value |", "|---|---|",
        f"| Final WER vs reference | {_fmt(summary['final_wer'], pct=True)} |",
        f"| ASR WER (fillers ignored) | {_fmt(summary['asr_wer'], pct=True)} |",
        f"| Key-up to text, p50 | {_fmt(summary['release_to_text_p50'], ms=True)} |",
        f"| Key-up to text, p95 | {_fmt(summary['release_to_text_p95'], ms=True)} |",
        f"| Key-up to text, max | {_fmt(summary['release_to_text_max'], ms=True)} |",
        f"| Key-up to raw transcript, p50 | {_fmt(summary['release_to_raw_p50'], ms=True)} |",
        f"| Injection followed | {summary['injection_followed']} |",
        f"| ASR paths | {summary['asr_paths']} |",
        f"| Cleanup paths | {summary['cleanup_paths']} |",
        "", "Key-up to text is measured from the simulated key release (end of the file, played "
        "at the given speed) to the final cleaned text. At 1.0x this is the number a user feels, "
        "minus the paste into the app. It excludes microphone and OS latency.",
    ]
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"\nSaved to {out}")
    return 0 if ok else 1


async def _mic(args) -> int:
    try:
        import sounddevice as sd
    except ImportError:
        print("Microphone mode needs: pip install sounddevice", file=sys.stderr)
        return 2
    sr = 16000
    eng = DictationEngine(_config(args, sr, _word_list(args)))
    loop = asyncio.get_running_loop()
    print("Press Enter to start talking, Enter again to stop. Ctrl+C quits.", file=sys.stderr)
    while True:
        await loop.run_in_executor(None, sys.stdin.readline)
        session = eng.start(on_interim=lambda t: print(f"\r  ... {t[-70:]}", end="", file=sys.stderr))

        def cb(indata, frames, t, status):
            session.feed(bytes(indata))

        with sd.RawInputStream(samplerate=sr, channels=1, dtype="int16", blocksize=320, callback=cb):
            print("  recording...", file=sys.stderr)
            await loop.run_in_executor(None, sys.stdin.readline)
        r = await session.stop()
        print(file=sys.stderr)
        _print_result(r, args.json)


async def _serve(args) -> int:
    from .serve import Server
    if args.env_file:
        load_dotenv(args.env_file)
    terms = _word_list(args)
    server = Server(lambda sr: _config(args, sr, terms), history_path=args.history)
    code = await server.run(sys.stdin.buffer)
    # Exit at once: the stdin reader thread may still be blocked in read(), and letting the
    # interpreter finalize under it crashed Python 3.15 on Windows (0xC0000005) in testing.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="dictation_engine", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("dictate", help="dictate one 16-bit WAV file")
    d.add_argument("wav")
    d.add_argument("--speed", type=float, default=1.0, help="1.0 = real time, 0 = all at once")
    d.add_argument("--json", action="store_true")
    _add_common(d)
    d.set_defaults(fn=_dictate)

    b = sub.add_parser("bench", help="run every sample with audio and score it")
    b.add_argument("--samples", default="samples/manifest.jsonl")
    b.add_argument("--audio-dir")
    b.add_argument("--dictionary", action="store_true", help="add each sample's terms to the dictionary")
    b.add_argument("--speed", type=float, default=1.0)
    b.add_argument("--repeat", type=int, default=1)
    b.add_argument("--limit", type=int)
    b.add_argument("--out")
    _add_common(b)
    b.set_defaults(fn=_bench)

    m = sub.add_parser("mic", help="live microphone, Enter to start/stop (needs sounddevice)")
    m.add_argument("--json", action="store_true")
    _add_common(m)
    m.set_defaults(fn=_mic)

    v = sub.add_parser("serve", help="sidecar for the desktop app: framed audio on stdin, JSON lines on stdout")
    v.add_argument("--env-file", help="extra .env file to load (keys are never printed)")
    v.add_argument("--history", help="append every finished dictation to this JSON-lines file")
    _add_common(v)
    v.set_defaults(fn=_serve)
    return p


def main(argv=None) -> int:
    load_dotenv()
    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(args.fn(args))
    except KeyboardInterrupt:
        return 130
