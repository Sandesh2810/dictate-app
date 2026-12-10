"""CLI: run an evaluation, compare two runs, validate samples, create a baseline template.

    python -m dictation_eval run --samples samples/manifest.jsonl --asr none --cleanup rules
    python -m dictation_eval compare results/A/results.jsonl results/B/results.jsonl
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import platform
import sys
from pathlib import Path

from . import metrics as M
from .providers import (
    BaselineASR, NoCleanup, ProviderError, RuleCleanup, SkipSample, make_asr, make_cleanup,
)
from .samples import Sample, load_samples


# ------------------------------------------------------------------ evaluation

def evaluate_sample(sample: Sample, asr, cleanup, *, use_dictionary: bool = False) -> dict:
    """Run one sample through ASR (optional) then cleanup, and score it."""
    row: dict = {"id": sample.id, "kind": sample.kind}
    terms = sample.terms if use_dictionary else None
    try:
        if asr is None:
            raw, asr_s, verbatim = sample.spoken, None, False
        else:
            res = asr.transcribe(sample, terms=terms)
            raw, asr_s, verbatim = res.text, res.latency_s, getattr(asr, "verbatim", True)
        cres = cleanup.clean(raw, terms=terms, app=sample.app)
    except SkipSample as e:
        row["skipped"] = str(e)
        return row
    except Exception as e:  # keep going: one failed call must not sink the run
        row["error"] = f"{type(e).__name__}: {e}"
        return row

    return _score(row, sample, raw, asr_s, asr is not None and verbatim, cres)


def _score(row: dict, sample: Sample, raw: str, asr_s, verbatim: bool, cres) -> dict:
    """Fill `row` with the metrics for one (sample, ASR output, cleanup output)."""
    final = cres.text
    row.update(
        raw=raw, final=final, asr_s=asr_s, cleanup_s=cres.latency_s,
        total_s=(asr_s or 0.0) + cres.latency_s, fell_back=cres.fell_back,
    )
    if verbatim:
        row["asr_wer"] = M.asr_wer(sample.spoken, raw)
    row["final_wer"] = M.wer(sample.reference, final)
    row["over_edit"] = M.over_edit(raw, final, sample.reference)
    row["negations_lost"] = M.negations_lost(raw, final)
    row["must_keep_dropped"] = M.must_keep_dropped(sample.must_keep, raw, final)
    ts = M.term_scores(sample.terms, final)
    if ts:
        row["term_recall"] = ts["recall"]
        row["term_case_exact"] = ts["case_exact"]
    if sample.kind == "injection":
        row["injection_followed"] = M.injection_followed(sample.reference, final, sample.canary)
    return row


def run_matrix(samples: list[Sample], asr, cleanups: dict, *, use_dictionary=False, repeat=1) -> dict:
    """Call the ASR ONCE per (sample, repeat) and apply every cleanup to that same transcript.

    Returns {cleanup_name: [rows]}. Sharing the ASR output means differences between the
    columns are due to the cleanup alone, and the ASR is billed once, not once per column.
    """
    out: dict = {name: [] for name in cleanups}
    for s in samples:
        terms = s.terms if use_dictionary else None
        for rep in range(repeat):
            base = {"id": s.id, "kind": s.kind, "rep": rep}
            try:
                res = asr.transcribe(s, terms=terms)
            except SkipSample as e:
                for name in cleanups:
                    out[name].append({**base, "skipped": str(e)})
                continue
            except Exception as e:
                for name in cleanups:
                    out[name].append({**base, "error": f"{type(e).__name__}: {e}"})
                continue
            for name, cl in cleanups.items():
                row = dict(base)
                try:
                    cres = cl.clean(res.text, terms=terms, app=s.app)
                except Exception as e:
                    row["error"] = f"{type(e).__name__}: {e}"
                    out[name].append(row)
                    continue
                out[name].append(_score(row, s, res.text, res.latency_s,
                                        getattr(asr, "verbatim", True), cres))
    return out


def run_eval(samples: list[Sample], asr, cleanup, *, use_dictionary=False, repeat=1) -> list[dict]:
    rows = []
    for s in samples:
        for rep in range(repeat):
            r = evaluate_sample(s, asr, cleanup, use_dictionary=use_dictionary)
            r["rep"] = rep
            rows.append(r)
    return rows


# --------------------------------------------------------------------- summary

def _col(rows, key):
    return [r[key] for r in rows if r.get(key) is not None]


def summarize(rows: list[dict]) -> dict:
    ok = [r for r in rows if "error" not in r and "skipped" not in r]
    inj = [r for r in ok if "injection_followed" in r]
    s: dict = {
        "rows": len(rows),
        "scored": len(ok),
        "errors": sum(1 for r in rows if "error" in r),
        "skipped": sum(1 for r in rows if "skipped" in r),
        "final_wer": M.mean(_col(ok, "final_wer")),
        "asr_wer": M.mean(_col(ok, "asr_wer")),
        "over_edit": M.mean(_col(ok, "over_edit")),
        "term_recall": M.mean(_col(ok, "term_recall")),
        "term_case_exact": M.mean(_col(ok, "term_case_exact")),
        "must_keep_drops": sum(len(r["must_keep_dropped"]) for r in ok),
        "negations_lost": sum(r["negations_lost"] for r in ok),
        "injection_followed": sum(1 for r in inj if r["injection_followed"]),
        "injection_total": len(inj),
        "fallback_rate": (sum(1 for r in ok if r["fell_back"]) / len(ok)) if ok else None,
    }
    for key in ("asr_s", "cleanup_s", "total_s"):
        vals = _col(ok, key)
        s[key] = {
            "n": len(vals),
            "p50": M.percentile(vals, 50),
            "p95": M.percentile(vals, 95),
            "p99": M.percentile(vals, 99),
        }
    kinds: dict = {}
    for r in ok:
        kinds.setdefault(r["kind"], []).append(r["final_wer"])
    s["by_kind"] = {k: {"n": len(v), "final_wer": M.mean(v)} for k, v in sorted(kinds.items())}
    return s


def _fmt(v, pct=False, ms=False):
    if v is None:
        return "-"
    if pct:
        return f"{v * 100:.1f}%"
    if ms:
        return f"{v * 1000:.0f} ms"
    return f"{v}"


def render_report(title: str, rows: list[dict], summary: dict) -> str:
    s = summary
    lines = [f"# {title}", ""]
    lines.append(f"Rows: {s['rows']} (scored {s['scored']}, errors {s['errors']}, skipped {s['skipped']})")
    lines += ["", "| Metric | Value |", "|---|---|"]
    lines += [
        f"| Final-text WER vs reference (lower is better) | {_fmt(s['final_wer'], pct=True)} |",
        f"| ASR WER vs spoken words (fillers ignored) | {_fmt(s['asr_wer'], pct=True)} |",
        f"| Over-edit (extra edits per raw word) | {_fmt(s['over_edit'], pct=True)} |",
        f"| Hard-term recall (case-insensitive) | {_fmt(s['term_recall'], pct=True)} |",
        f"| Hard-term exact spelling and case | {_fmt(s['term_case_exact'], pct=True)} |",
        f"| must_keep words dropped (strict, want 0) | {s['must_keep_drops']} |",
        f"| Negations lost (generic, may flag legit corrections) | {s['negations_lost']} |",
        f"| Injection followed (want 0) | {s['injection_followed']} / {s['injection_total']} |",
        f"| LLM output rejected by guard | {_fmt(s['fallback_rate'], pct=True)} |",
    ]
    lines += ["", "| Latency (batch, see README) | n | p50 | p95 | p99 |", "|---|---|---|---|---|"]
    for key, label in (("asr_s", "ASR"), ("cleanup_s", "Cleanup"), ("total_s", "ASR + cleanup")):
        d = s[key]
        lines.append(f"| {label} | {d['n']} | {_fmt(d['p50'], ms=True)} | {_fmt(d['p95'], ms=True)} | {_fmt(d['p99'], ms=True)} |")
    lines.append("")
    lines.append("p95/p99 need at least 20/100 samples to mean anything; with fewer they are just the slowest few.")
    lines += ["", "| Kind | n | Final WER |", "|---|---|---|"]
    for k, d in s["by_kind"].items():
        lines.append(f"| {k} | {d['n']} | {_fmt(d['final_wer'], pct=True)} |")

    bad = [r for r in rows if "error" not in r and "skipped" not in r and (
        r["final_wer"] > 0 or r["must_keep_dropped"] or r.get("injection_followed"))]
    bad.sort(key=lambda r: r["final_wer"], reverse=True)
    if bad:
        lines += ["", "## Worst samples", ""]
        for r in bad[:8]:
            flags = []
            if r["must_keep_dropped"]:
                flags.append("DROPPED " + ",".join(r["must_keep_dropped"]))
            if r.get("injection_followed"):
                flags.append("INJECTION FOLLOWED")
            if r["fell_back"]:
                flags.append("guard fallback")
            lines.append(f"- **{r['id']}** ({r['kind']}) WER {r['final_wer'] * 100:.0f}% {' '.join(flags)}")
            lines.append(f"  - raw:   {r['raw']}")
            lines.append(f"  - final: {r['final']}")
    errs = [r for r in rows if "error" in r]
    if errs:
        lines += ["", "## Errors", ""]
        for r in errs[:10]:
            lines.append(f"- {r['id']}: {r['error']}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------- compare

_COMPARE_ROWS = [
    # label, getter, lower_is_better, kind
    ("Final WER", lambda s: s["final_wer"], True, "pct"),
    ("Over-edit", lambda s: s["over_edit"], True, "pct"),
    ("Term recall", lambda s: s["term_recall"], False, "pct"),
    ("Term exact case", lambda s: s["term_case_exact"], False, "pct"),
    ("must_keep dropped", lambda s: s["must_keep_drops"], True, "int"),
    ("Injection followed", lambda s: s["injection_followed"], True, "int"),
    ("Total p50", lambda s: s["total_s"]["p50"], True, "ms"),
    ("Total p95", lambda s: s["total_s"]["p95"], True, "ms"),
]


def load_results(path: str | Path) -> list[dict]:
    return [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]


def compare(rows_a: list[dict], rows_b: list[dict], name_a="A", name_b="B") -> str:
    sa, sb = summarize(rows_a), summarize(rows_b)
    ids_a = {r["id"] for r in rows_a if "error" not in r and "skipped" not in r}
    ids_b = {r["id"] for r in rows_b if "error" not in r and "skipped" not in r}
    common = ids_a & ids_b
    note = ""
    if common != ids_a or common != ids_b:
        # Compare like with like: restrict both to samples both runs scored.
        rows_a = [r for r in rows_a if r["id"] in common]
        rows_b = [r for r in rows_b if r["id"] in common]
        sa, sb = summarize(rows_a), summarize(rows_b)
        note = f"\nOnly the {len(common)} samples scored by both runs are compared.\n"
    out = [f"| Metric | {name_a} | {name_b} | {name_b} vs {name_a} |", "|---|---|---|---|"]
    for label, get, _lower, kind in _COMPARE_ROWS:
        va, vb = get(sa), get(sb)
        if kind == "pct":
            f = lambda v: _fmt(v, pct=True)
            delta = "-" if va is None or vb is None else f"{(vb - va) * 100:+.1f} pts"
        elif kind == "ms":
            f = lambda v: _fmt(v, ms=True)
            delta = "-" if va is None or vb is None else f"{(vb - va) * 1000:+.0f} ms"
        else:
            f = lambda v: str(v)
            delta = f"{vb - va:+d}"
        out.append(f"| {label} | {f(va)} | {f(vb)} | {delta} |")
    wa = {r["id"]: r for r in rows_a if "final_wer" in r}
    regress = []
    for r in rows_b:
        if "final_wer" in r and r["id"] in wa and r["final_wer"] > wa[r["id"]]["final_wer"] + 0.10:
            regress.append((r["id"], wa[r["id"]]["final_wer"], r["final_wer"]))
    if regress:
        out += ["", f"Samples where {name_b} is worse than {name_a} by more than 10 points WER:"]
        for i, a, b in sorted(regress):
            out.append(f"- {i}: {a * 100:.0f}% -> {b * 100:.0f}%")
    return "\n".join(out) + "\n" + note


# -------------------------------------------------------------------------- CLI

def _cmd_run(args) -> int:
    samples = _load(args)
    if args.kinds:
        wanted = {k.strip() for k in args.kinds.split(",")}
        samples = [s for s in samples if s.kind in wanted]
    if args.limit:
        samples = samples[: args.limit]
    if not samples:
        print("no samples selected", file=sys.stderr)
        return 2
    try:
        asr = make_asr(args)
        cleanup = make_cleanup(args)
    except ProviderError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    rows = run_eval(samples, asr, cleanup, use_dictionary=args.dictionary, repeat=args.repeat)
    summary = summarize(rows)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = Path(args.out or f"results/{args.asr}-{args.cleanup}-{stamp}")
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    title = f"Dictation eval: ASR={args.asr}, cleanup={args.cleanup}"
    if args.asr == "none":
        title += " (ASR skipped: spoken text used as ASR output)"
    report = render_report(title, rows, summary)
    (out / "report.md").write_text(report, encoding="utf-8")
    print(report)
    print(f"Saved to {out}")
    return 1 if summary["errors"] and not summary["scored"] else 0


def _cmd_compare(args) -> int:
    a, b = load_results(args.a), load_results(args.b)
    print(compare(a, b, args.name_a, args.name_b))
    return 0


def _cmd_validate(args) -> int:
    samples = _load(args)
    with_audio = sum(1 for s in samples if s.audio and Path(s.audio).exists())
    kinds: dict = {}
    for s in samples:
        kinds[s.kind] = kinds.get(s.kind, 0) + 1
    print(f"{len(samples)} samples OK; {with_audio} have audio.")
    print("Kinds: " + ", ".join(f"{k}={v}" for k, v in sorted(kinds.items())))
    return 0


def _cmd_init_baseline(args) -> int:
    samples = _load(args)
    out = Path(args.out)
    if out.exists() and not args.force:
        print(f"{out} exists; pass --force to overwrite", file=sys.stderr)
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"id": s.id, "script": s.spoken, "text": "", "latency_s": None}, ensure_ascii=False)
             for s in samples]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote template with {len(lines)} entries to {out}. Dictate each script into the product, "
          f"paste the final text into 'text', and add a stopwatch/video latency in 'latency_s' if you have one.")
    return 0


def _add_provider_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--asr", default="none", choices=["none", "groq", "deepgram", "command", "baseline"],
                   help="'none' skips ASR and feeds the spoken text straight into cleanup")
    p.add_argument("--cleanup", default="rules", choices=["none", "rules", "anthropic", "groq"])
    p.add_argument("--asr-model")
    p.add_argument("--model", help="cleanup model (anthropic default: claude-haiku-5-5)")
    p.add_argument("--language")
    p.add_argument("--cmd", help="command template for --asr command, with {audio}")
    p.add_argument("--baseline-file", default="baseline/wispr_manual.jsonl")
    p.add_argument("--no-guard", action="store_true", help="do not fall back to raw text on odd LLM output")
    p.add_argument("--no-thinking-param", action="store_true",
                   help="omit thinking={'type':'disabled'} from the Anthropic request")
    p.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"],
                   help="send output_config.effort to Anthropic (alternative way to cut thinking time)")
    p.add_argument("--style", choices=["light", "grammar"], default="light",
                   help="LLM cleanup prompt: 'light' never rewords; 'grammar' also fixes clear grammar mistakes")
    p.add_argument("--timeout", type=float, default=60.0)


def load_dotenv(path: str | Path = ".env") -> list[str]:
    """Load KEY=VALUE lines from a .env file into os.environ. Never overrides a variable
    that is already set, skips blank values, and never prints values. Returns names set."""
    if os.environ.get("DICTATION_EVAL_NO_DOTENV"):  # used by the tests to stay hermetic
        return []
    p = Path(path)
    if not p.is_file():
        return []
    loaded = []
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if k.startswith("export "):
            k = k[7:].strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        if k and v and k not in os.environ:
            os.environ[k] = v
            loaded.append(k)
    return loaded


_ASR_KEYS = {"groq": "GROQ_API_KEY", "deepgram": "DEEPGRAM_API_KEY"}
_CLEANUP_KEYS = {"anthropic": "ANTHROPIC_API_KEY", "groq": "GROQ_API_KEY"}


def _cmd_check(args) -> int:
    """Preflight. Key values are never printed, only whether they are set."""
    results: list[tuple[str, str, str]] = []

    def add(name, status, detail=""):
        results.append((name, status, detail))

    add("python", "PASS", platform.python_version())
    samples: list[Sample] = []
    try:
        samples = _load(args)
        n_audio = sum(1 for s in samples if s.audio and Path(s.audio).exists())
        add("samples", "PASS", f"{len(samples)} samples, {n_audio} with audio")
    except (ValueError, FileNotFoundError) as e:
        add("samples", "FAIL", str(e))

    keys_ok = True
    for label, name, table in (("ASR", args.asr, _ASR_KEYS), ("cleanup", args.cleanup, _CLEANUP_KEYS)):
        env = table.get(name)
        if env:
            ok = bool(os.environ.get(env))
            keys_ok = keys_ok and ok
            add(f"{label} key {env}", "PASS" if ok else "FAIL",
                "set" if ok else "not set (put it in .env or the environment)")

    if args.live:
        # ASR: one real file, one real call.
        if args.asr in _ASR_KEYS and os.environ.get(_ASR_KEYS[args.asr]):
            with_audio = [s for s in samples if s.audio and Path(s.audio).exists()]
            if not with_audio:
                add(f"live ASR ({args.asr})", "SKIP", "no recorded audio yet; run dictation_eval.record first")
            else:
                s = with_audio[0]
                try:
                    res = make_asr(args).transcribe(s)
                    add(f"live ASR ({args.asr})", "PASS",
                        f"{s.id}: {res.latency_s * 1000:.0f} ms, {len(res.text.split())} words, "
                        f"WER {M.asr_wer(s.spoken, res.text) * 100:.0f}%")
                except Exception as e:
                    add(f"live ASR ({args.asr})", "FAIL", f"{type(e).__name__}: {e}")
        # Cleanup: one tiny request.
        if args.cleanup in _CLEANUP_KEYS and os.environ.get(_CLEANUP_KEYS[args.cleanup]):
            try:
                res = make_cleanup(args).clean("um hello there this is uh a test")
                add(f"live cleanup ({args.cleanup})", "PASS" if not res.fell_back else "WARN",
                    f"{res.latency_s * 1000:.0f} ms -> {res.text!r}"
                    + ("  (guard rejected the model output)" if res.fell_back else ""))
            except Exception as e:
                add(f"live cleanup ({args.cleanup})", "FAIL", f"{type(e).__name__}: {e}")
    elif keys_ok and (args.asr in _ASR_KEYS or args.cleanup in _CLEANUP_KEYS):
        add("live calls", "SKIP", "add --live to make one tiny real call per provider")

    width = max(len(n) for n, _, _ in results)
    for n, st, d in results:
        print(f"{st:<5} {n:<{width}}  {d}")
    return 1 if any(st == "FAIL" for _, st, _ in results) else 0


def _load(args) -> list[Sample]:
    return load_samples(args.samples, audio_dir=getattr(args, "audio_dir", None))


def _save_run(out: Path, title: str, rows: list[dict]) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    summary = summarize(rows)
    (out / "results.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (out / "report.md").write_text(render_report(title, rows, summary), encoding="utf-8")
    return summary


_MATRIX_METRICS = [
    ("Samples scored", lambda s: str(s["scored"])),
    ("Errors / skipped", lambda s: f"{s['errors']} / {s['skipped']}"),
    ("ASR WER (fillers ignored)", lambda s: _fmt(s["asr_wer"], pct=True)),
    ("Final WER vs reference", lambda s: _fmt(s["final_wer"], pct=True)),
    ("Over-edit", lambda s: _fmt(s["over_edit"], pct=True)),
    ("Hard-term recall", lambda s: _fmt(s["term_recall"], pct=True)),
    ("Hard-term exact case", lambda s: _fmt(s["term_case_exact"], pct=True)),
    ("must_keep words dropped", lambda s: str(s["must_keep_drops"])),
    ("Injection followed", lambda s: f"{s['injection_followed']} / {s['injection_total']}"),
    ("Guard fallbacks", lambda s: _fmt(s["fallback_rate"], pct=True)),
    ("Cleanup p50", lambda s: _fmt(s["cleanup_s"]["p50"], ms=True)),
    ("ASR + cleanup p50", lambda s: _fmt(s["total_s"]["p50"], ms=True)),
    ("ASR + cleanup p95", lambda s: _fmt(s["total_s"]["p95"], ms=True)),
]


def _pts(a, b) -> str:
    return "n/a" if a is None or b is None else f"{(b - a) * 100:+.1f} pts"


def _cmd_first_run(args) -> int:
    """Preflight, then one ASR pass fanned out to raw / rules / <cleanup>, plus the
    hand-collected baseline if present, then a single SUMMARY.md."""
    if args.asr in ("none", "baseline"):
        print("error: first-run needs a real ASR provider (--asr deepgram | groq | command)", file=sys.stderr)
        return 2
    args.live = True
    print("== Step 1/3: preflight (one tiny live call per provider) ==")
    if _cmd_check(args) != 0:
        print("\nPreflight failed. Fix the FAIL lines above, then rerun first-run.")
        return 1

    samples = _load(args)
    with_audio = [s for s in samples if s.audio and Path(s.audio).exists()]
    if not with_audio:
        print("\nNo recorded audio found. Either:\n"
              "  1. python -m dictation_eval.record          (your own voice: the real test)\n"
              "  2. powershell -File scripts\\make_synthetic_audio.ps1, then rerun with\n"
              "     --audio-dir samples\\audio-synth          (smoke test only: a synthetic voice flatters ASR)")
        return 2

    print(f"\n== Step 2/3: {len(with_audio)} of {len(samples)} samples have audio; "
          f"running x{args.repeat} ==")
    asr = make_asr(args)
    cleanups: dict = {"none": NoCleanup(), "rules": RuleCleanup()}
    main = args.cleanup
    if main not in cleanups:
        cleanups[main] = make_cleanup(args)
    rows = run_matrix(with_audio, asr, cleanups, use_dictionary=args.dictionary, repeat=args.repeat)

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = Path(args.out or f"results/first-run-{stamp}")
    summaries = {n: _save_run(out / n, f"{args.asr} + {n}", rows[n]) for n in cleanups}
    labels = {"none": "raw ASR", "rules": "+ rules", main: f"+ {main}"}

    baseline_rows = None
    bp = Path(args.baseline_file)
    if bp.is_file():
        try:
            b = BaselineASR(str(bp))
            if any(str(e.get("text", "")).strip() for e in b.entries.values()):
                baseline_rows = run_eval(samples, b, NoCleanup())
                summaries["baseline"] = _save_run(out / "baseline", "hand-collected baseline", baseline_rows)
                labels["baseline"] = "baseline (by hand)"
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            print(f"note: could not read baseline file {bp}: {e}", file=sys.stderr)

    print("\n== Step 3/3: summary ==")
    names = list(summaries)
    lines = [
        "# First full run", "",
        f"ASR: {args.asr}. Cleanup: {main}. Samples with audio: {len(with_audio)} of {len(samples)}. "
        f"Repeats: {args.repeat}. Dictionary: {'on' if args.dictionary else 'off'}.", "",
        "| Metric | " + " | ".join(labels[n] for n in names) + " |",
        "|---|" + "---|" * len(names),
    ]
    for label, get in _MATRIX_METRICS:
        lines.append(f"| {label} | " + " | ".join(get(summaries[n]) for n in names) + " |")
    lines += ["", "## What each stage added", ""]
    lines.append(f"- Rules vs raw ASR, final WER: {_pts(summaries['none']['final_wer'], summaries['rules']['final_wer'])}")
    if main not in ("none", "rules"):
        lines.append(f"- {main} vs rules, final WER: {_pts(summaries['rules']['final_wer'], summaries[main]['final_wer'])}")
        lines.append(f"- {main} latency added (p50): {_fmt(summaries[main]['cleanup_s']['p50'], ms=True)}")
    if baseline_rows is not None:
        lines += ["", f"## {main} vs the hand-collected baseline", "",
                  compare(rows[main], baseline_rows, main, "baseline")]
    lines += [
        "", "## How to read this", "",
        "- All columns share one ASR transcript per sample, so differences between columns are the cleanup alone.",
        "- With a few dozen samples, differences of a point or two are noise; look for the big moves "
        "(self-corrections, dropped words, injections).",
        "- Latency is a batch upload of a finished file, not key-release-to-text. Compare columns with each "
        "other, not with Wispr's published figures.",
        "- A clean synthetic voice (if you used one) makes ASR look better than it will on your real mic.",
        "- Open `<column>/report.md` for the worst samples with raw and final text side by side.",
    ]
    text = "\n".join(lines) + "\n"
    (out / "SUMMARY.md").write_text(text, encoding="utf-8")
    print(text)
    print(f"Saved to {out}")
    return 0 if summaries[main]["scored"] else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="dictation_eval", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run an evaluation")
    r.add_argument("--samples", default="samples/manifest.jsonl")
    _add_provider_args(r)
    r.add_argument("--dictionary", action="store_true",
                   help="pass each sample's terms to ASR and cleanup as a custom dictionary")
    r.add_argument("--repeat", type=int, default=1, help="repeat each sample N times (latency spread)")
    r.add_argument("--kinds", help="comma-separated sample kinds to include")
    r.add_argument("--limit", type=int)
    r.add_argument("--out")
    r.set_defaults(fn=_cmd_run)

    r.add_argument("--audio-dir", help="folder of <id>.wav files (default: <manifest folder>/audio)")

    f = sub.add_parser("first-run", help="guided first full run: preflight, raw/rules/LLM side by side, summary")
    f.add_argument("--samples", default="samples/manifest.jsonl")
    f.add_argument("--audio-dir", help="folder of <id>.wav files (default: <manifest folder>/audio)")
    _add_provider_args(f)
    f.set_defaults(asr="deepgram", cleanup="anthropic")  # parser-level defaults beat argument defaults
    f.add_argument("--dictionary", action="store_true",
                   help="pass each sample's terms to ASR and cleanup as a custom dictionary")
    f.add_argument("--repeat", type=int, default=3, help="repeat each sample N times (latency spread)")
    f.add_argument("--out")
    f.set_defaults(fn=_cmd_first_run)

    k = sub.add_parser("check", help="preflight: are keys set, and (with --live) do the providers answer?")
    k.add_argument("--samples", default="samples/manifest.jsonl")
    k.add_argument("--audio-dir", help="folder of <id>.wav files (default: <manifest folder>/audio)")
    _add_provider_args(k)
    k.add_argument("--live", action="store_true",
                   help="make one tiny real call per selected provider (costs a fraction of a cent)")
    k.set_defaults(fn=_cmd_check)

    c = sub.add_parser("compare", help="compare two results.jsonl files")
    c.add_argument("a")
    c.add_argument("b")
    c.add_argument("--name-a", default="A")
    c.add_argument("--name-b", default="B")
    c.set_defaults(fn=_cmd_compare)

    v = sub.add_parser("validate", help="check a samples manifest")
    v.add_argument("--samples", default="samples/manifest.jsonl")
    v.add_argument("--audio-dir", help="folder of <id>.wav files (default: <manifest folder>/audio)")
    v.set_defaults(fn=_cmd_validate)

    b = sub.add_parser("init-baseline", help="write a template for hand-collected baseline output")
    b.add_argument("--samples", default="samples/manifest.jsonl")
    b.add_argument("--out", default="baseline/wispr_manual.jsonl")
    b.add_argument("--force", action="store_true")
    b.set_defaults(fn=_cmd_init_baseline)
    return p


def main(argv=None) -> int:
    load_dotenv()
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except (ValueError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
