"""Voice snippets: say a short phrase, get a saved block of text.

snippets.txt in the data folder holds one snippet per line, `phrase => text`. In the text,
\\n starts a new line. A dictation that is only the phrase types the text alone; a phrase
inside a longer dictation is replaced where it stands.
"""
from __future__ import annotations

import re
from pathlib import Path

HEADER = ("# Voice snippets: say the phrase on the left, Dictate types the text on the right.\n"
          "# One per line, for example:\n"
          "# my email address => name@example.com\n"
          "# my sign off => Best regards,\\nYour name\n")


def path(folder: Path) -> Path:
    return folder / "snippets.txt"


def read(folder: Path) -> str:
    try:
        return path(folder).read_text(encoding="utf-8-sig")
    except OSError:
        return ""


def write(folder: Path, text: str) -> None:
    body = "\r\n".join(line.rstrip() for line in text.splitlines()).rstrip() + "\r\n"
    folder.mkdir(parents=True, exist_ok=True)
    path(folder).write_bytes(body.encode("utf-8"))


def ensure(folder: Path) -> None:
    if not path(folder).exists():
        write(folder, HEADER)


def parse(text: str) -> list[tuple[str, str]]:
    """Valid `phrase => text` lines, longest phrase first so it wins over a shorter one inside it."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=>" not in line:
            continue
        phrase, _, value = line.partition("=>")
        words = re.findall(r"[\w']+", phrase.lower())
        value = value.strip().replace("\\n", "\n")
        if words and value:
            out.append((" ".join(words), value))
    return sorted(out, key=lambda s: -len(s[0]))


def problems(text: str) -> list[str]:
    """Lines that look like snippets but are not usable, for the Settings page."""
    bad = []
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        phrase, arrow, value = s.partition("=>")
        if not arrow:
            bad.append(f"line {n}: write it as  phrase => text")
        elif not re.findall(r"[\w']+", phrase) or not value.strip():
            bad.append(f"line {n}: needs a phrase before => and text after it")
    return bad


def _pattern(phrase: str) -> str:
    # words of the phrase, allowing the punctuation and capitals the cleanup may have added
    return r"(?<![\w'])" + r"[\s,;:.!?-]+".join(re.escape(w) for w in phrase.split()) + r"(?![\w'])"


def expand(text: str, snippets: list[tuple[str, str]]) -> str:
    if not text or not snippets:
        return text
    for phrase, value in snippets:
        pat = _pattern(phrase)
        if re.fullmatch(r"\W*" + pat + r"\W*", text, re.IGNORECASE):
            return value
    for phrase, value in snippets:
        text = re.sub(_pattern(phrase), lambda _m: value, text, flags=re.IGNORECASE)
    return text
