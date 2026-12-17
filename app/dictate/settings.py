"""The user's settings (settings.json) and word list (my_words.txt), both in the data folder.

The folder is the one the earlier Tauri version used, so settings, history and the word
list carry over.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from . import keys

STYLES = [
    ("grammar", "Clean up and fix grammar (Claude)"),
    ("light", "Clean up only: punctuation, fillers, corrections (Claude)"),
    ("rules", "No AI: remove fillers and repeated words, add a full stop (offline, instant)"),
]

# Which Claude model does the cleanup. "best" understands repeats, restarts and misheard words
# far better; measured just as fast (0.65 s median) but costs more per dictation.
MODELS = [
    ("best", "Best: Claude Sonnet 5.5 (about $0.25-2.70 per 1,000 dictations)", "claude-sonnet-5-5"),
    ("fast", "Cheapest: Claude Haiku 5.5 (about $0.02-0.15 per 1,000 dictations)", "claude-haiku-5-5"),
]


# Spelling convention for the cleanup ("" keeps what the speech recognizer wrote, mostly US).
ENGLISH = [
    ("", "As recognised (mostly American spelling)"),
    ("en-GB", "British: Oxford and Cambridge spelling (colour, organise, centre)"),
    ("en-IN", "Indian: British spelling, lakh and crore kept"),
    ("en-US", "American (color, organize, center)"),
    ("en-AU", "Australian (colour, organise, program)"),
    ("en-CA", "Canadian (colour, centre, organize)"),
]


# How you speak, for the speech recogniser ("" lets Deepgram's general English model decide).
# A matching accent model recognises names, numbers and everyday words noticeably better.
ACCENTS = [
    ("", "General English (any accent)"),
    ("en-IN", "Indian English"),
    ("en-GB", "British English"),
    ("en-US", "American English"),
    ("en-AU", "Australian English"),
    ("en-NZ", "New Zealand English"),
]

# The speech recognition model. "medical" knows drug, gene, test and anatomy names far better.
RECOGNIZERS = [
    ("general", "General (Deepgram Nova-3)", "nova-3"),
    ("medical", "Medical and lab vocabulary (Deepgram Nova-3 Medical)", "nova-3-medical"),
]


def data_dir() -> Path:
    override = os.environ.get("DICTATE_DATA_DIR")
    if override:
        return Path(override)
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / "dev.local.dictate"


@dataclass
class Settings:
    key: str = "ctrlalt"                 # from keys.CHOICES ("off" for none)
    shortcut: str = "ctrl+shift+space"   # regular shortcut; "" for none
    style: str = "grammar"               # from STYLES
    mic_ready: bool = False              # keep the microphone open for an instant start
    model: str = "best"                  # from MODELS
    english: str = ""                    # from ENGLISH
    accent: str = ""                     # from ACCENTS
    recognizer: str = "general"          # from RECOGNIZERS

    def validate(self) -> None:
        combo = keys.parse_key(self.key)
        shortcut = keys.parse_shortcut(self.shortcut)
        if self.style not in dict(STYLES):
            raise ValueError(f"unknown cleanup style '{self.style}'")
        if self.model not in {m[0] for m in MODELS}:
            raise ValueError(f"unknown model '{self.model}'")
        if self.english not in dict(ENGLISH):
            raise ValueError(f"unknown English variant '{self.english}'")
        if self.accent not in dict(ACCENTS):
            raise ValueError(f"unknown accent '{self.accent}'")
        if self.recognizer not in {r[0] for r in RECOGNIZERS}:
            raise ValueError(f"unknown speech recognition model '{self.recognizer}'")
        if combo is None and shortcut is None:
            raise ValueError("choose a dictation key or a shortcut, or you will have no way to dictate")

    def engine_args(self) -> list[str]:
        return self.cleanup_args() + self.recognition_args()

    def cleanup_args(self) -> list[str]:
        if self.style == "rules":
            return ["--cleanup", "rules"]
        model = {m[0]: m[2] for m in MODELS}[self.model]
        args = ["--style", self.style, "--model", model]
        return args + (["--english", self.english] if self.english else [])

    def recognition_args(self) -> list[str]:
        args = ["--language", self.accent] if self.accent else []
        if self.recognizer != "general":
            args += ["--asr-model", {r[0]: r[2] for r in RECOGNIZERS}[self.recognizer]]
        return args

    def label(self) -> str:
        parts = []
        try:
            combo = keys.parse_key(self.key)
            if combo:
                parts.append(combo.label)
        except ValueError:
            pass
        if self.shortcut.strip():
            parts.append(pretty(self.shortcut))
        return " or ".join(parts) or "nothing (open Settings)"


def pretty(hotkey: str) -> str:
    return "+".join(p.strip()[:1].upper() + p.strip()[1:] for p in hotkey.split("+"))


def load(path: Path) -> tuple[Settings, str | None]:
    """A missing file gives the defaults; a damaged one the defaults plus a warning."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Settings(), None
    except (OSError, ValueError):
        return Settings(), f"{path} could not be used; default settings loaded"
    try:
        known = {k: (v is True or str(v).lower() == "true") if k == "mic_ready" else str(v)
                 for k, v in raw.items() if k in Settings.__dataclass_fields__}
        s = Settings(**known)
        s.validate()
        return s, None
    except (AttributeError, TypeError, ValueError):
        return Settings(), f"{path} could not be used; default settings loaded"


def save(path: Path, s: Settings) -> None:
    """Via a temporary file, so a crash never leaves a half-written settings file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(asdict(s), indent=2), encoding="utf-8")
    os.replace(tmp, path)


# ------------------------------------------------------------------ word list

def words_path(folder: Path) -> Path:
    return folder / "my_words.txt"


def read_words(folder: Path) -> str:
    try:
        return words_path(folder).read_text(encoding="utf-8-sig")
    except OSError:
        return ""


def write_words(folder: Path, text: str) -> None:
    """Windows line endings and a final newline."""
    body = "\r\n".join(line.rstrip() for line in text.splitlines()).rstrip() + "\r\n"
    folder.mkdir(parents=True, exist_ok=True)
    words_path(folder).write_bytes(body.encode("utf-8"))


def ensure_words(folder: Path, *old_folders: Path) -> None:
    """First run: create the word list, bringing over an older one kept beside the engine
    (development setups, or the earlier installed version)."""
    if words_path(folder).exists():
        return
    old = next((t for t in map(read_words, old_folders) if t.strip()), "")
    write_words(folder, old or "# Names, products and spellings Dictate should get right, one per line.\n")


def same_words(a: str, b: str) -> bool:
    """Same list after normalising, so saving an unchanged list does not restart the engine."""
    norm = lambda t: [line.rstrip() for line in t.splitlines() if line.strip()]  # noqa: E731
    return norm(a) == norm(b)
