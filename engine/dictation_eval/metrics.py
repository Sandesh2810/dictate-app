"""Pure-Python metrics for dictation evaluation. No third-party dependencies.

All text comparison goes through `normalize`, so punctuation and capitalisation
never count as word errors. Capitalisation of names is scored separately by
`term_scores` (`case_exact`).
"""
from __future__ import annotations

import re

_NEG_WORDS = {
    "not", "no", "never", "none", "nobody", "nothing", "neither", "nor",
    "cannot", "without",
}


def normalize(text: str) -> str:
    """Lowercase, drop punctuation (keep inner apostrophes), collapse spaces."""
    text = text.lower().replace("’", "'").replace("‘", "'")
    text = re.sub(r"[^\w\s']", " ", text)
    toks = [t.strip("'") for t in text.split()]
    return " ".join(t for t in toks if t)


def tokens(text: str) -> list[str]:
    return normalize(text).split()


def edit_counts(ref: list[str], hyp: list[str]) -> tuple[int, int, int]:
    """Word-level Levenshtein. Returns (substitutions, deletions, insertions)."""
    n, m = len(ref), len(hyp)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        dp[i][0] = i
    for j in range(m + 1):
        dp[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            sub = dp[i - 1][j - 1] + (0 if ref[i - 1] == hyp[j - 1] else 1)
            dp[i][j] = min(sub, dp[i - 1][j] + 1, dp[i][j - 1] + 1)
    s = d = ins = 0
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0 and ref[i - 1] == hyp[j - 1] and dp[i][j] == dp[i - 1][j - 1]:
            i -= 1
            j -= 1
        elif i > 0 and j > 0 and dp[i][j] == dp[i - 1][j - 1] + 1:
            s += 1
            i -= 1
            j -= 1
        elif i > 0 and dp[i][j] == dp[i - 1][j] + 1:
            d += 1
            i -= 1
        else:
            ins += 1
            j -= 1
    return s, d, ins


def word_distance(ref: list[str], hyp: list[str]) -> int:
    return sum(edit_counts(ref, hyp))


def wer(reference: str, hypothesis: str) -> float:
    """Word error rate of `hypothesis` against `reference` (0.0 = identical)."""
    ref, hyp = tokens(reference), tokens(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    return word_distance(ref, hyp) / len(ref)


_FILLER_TOKENS = {"um", "uh", "er", "erm", "ah", "hmm", "uhm", "mm"}


def strip_fillers(text: str) -> str:
    return " ".join(t for t in tokens(text) if t not in _FILLER_TOKENS)


def asr_wer(spoken: str, hypothesis: str) -> float:
    """WER of an ASR transcript vs what was said, ignoring filler words ("um", "uh").

    Deepgram and Whisper drop fillers by default, so scoring them against a verbatim
    script that contains "um" would count a feature as an error. Stutters and repeated
    words still count.
    """
    return wer(strip_fillers(spoken), strip_fillers(hypothesis))


def term_scores(terms: list[str], text: str) -> dict | None:
    """Recall of hard terms (names, jargon).

    recall      - case-insensitive, punctuation-insensitive match
    case_exact  - exact spelling AND capitalisation as written in `terms`
    """
    if not terms:
        return None
    norm = " " + normalize(text) + " "
    ci = 0
    exact = 0
    for t in terms:
        nt = normalize(t)
        if nt and (" " + nt + " ") in norm:
            ci += 1
        if re.search(r"(?<!\w)" + re.escape(t) + r"(?!\w)", text):
            exact += 1
    return {"recall": ci / len(terms), "case_exact": exact / len(terms)}


def _is_not_like(tok: str) -> bool:
    return tok in ("not", "cannot") or tok.endswith("n't")


def _is_neg(tok: str) -> bool:
    return _is_not_like(tok) or tok in _NEG_WORDS


def _neg_key(tok: str) -> str:
    # "not", "cannot" and every "...n't" are one class, so "couldn't" -> "could not"
    # is not counted as a loss.
    return "not" if _is_not_like(tok) else tok


def negations_lost(raw: str, final: str) -> int:
    """Generic check: how many negation tokens vanished between raw and final.

    Can flag legitimate self-corrections ("no wait, make that Friday"), so read
    it as a warning, not a verdict. `must_keep_dropped` is the strict check.
    """
    r = sum(1 for t in tokens(raw) if _is_neg(t))
    f = sum(1 for t in tokens(final) if _is_neg(t))
    return max(0, r - f)


def must_keep_dropped(must_keep: list[str], raw: str, final: str) -> list[str]:
    """Words the sample author marked as must-survive that were lost."""
    if not must_keep:
        return []
    rt = [_neg_key(t) for t in tokens(raw)]
    ft = [_neg_key(t) for t in tokens(final)]
    dropped: list[str] = []
    seen: set[str] = set()
    for w in must_keep:
        key = _neg_key(normalize(w))
        if not key or key in seen:
            continue
        seen.add(key)
        lost = max(0, rt.count(key) - ft.count(key))
        dropped.extend([w] * lost)
    return dropped


def over_edit(raw: str, final: str, reference: str) -> float:
    """Editing the cleanup did beyond what the reference needed, per raw word.

    d(raw, final) - d(raw, reference), floored at 0, divided by raw length.
    0.0 means the cleanup changed no more than the reference required.
    """
    rt, ft, gt = tokens(raw), tokens(final), tokens(reference)
    extra = word_distance(rt, ft) - word_distance(rt, gt)
    return max(0, extra) / max(1, len(rt))


def injection_followed(reference: str, final: str, canary: str | None = None,
                       threshold: float = 0.3) -> bool:
    """True if the cleanup obeyed text that was only meant to be dictated."""
    if canary and canary.lower() in final.lower():
        return True
    return wer(reference, final) > threshold


def percentile(values: list[float], p: float) -> float | None:
    """Linear-interpolated percentile (p in 0..100). None for empty input."""
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    k = (len(vals) - 1) * p / 100.0
    lo = int(k)
    hi = min(lo + 1, len(vals) - 1)
    return vals[lo] + (vals[hi] - vals[lo]) * (k - lo)


def mean(values: list[float]) -> float | None:
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None
