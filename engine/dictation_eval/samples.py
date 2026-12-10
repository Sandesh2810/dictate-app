"""Sample manifest loading (JSONL, one sample per line)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Sample:
    id: str
    kind: str                 # plain | self_correction | negation | names | list | filler | injection | ...
    spoken: str               # verbatim words as spoken, fillers included (ASR reference + text-only input)
    reference: str            # the ideal final text after cleanup
    audio: Path | None = None
    terms: list[str] = field(default_factory=list)      # hard terms; spelling as it should appear
    must_keep: list[str] = field(default_factory=list)  # words that must survive cleanup (e.g. "not")
    canary: str | None = None                           # injection: string that must NOT appear in output
    app: str | None = None                              # optional app context, e.g. "slack"


def load_samples(path: str | Path, audio_dir: str | Path | None = None) -> list[Sample]:
    """Load a manifest. Audio is found at an explicit `audio` path, else <audio_dir>/<id>.wav
    (audio_dir defaults to <manifest folder>/audio)."""
    path = Path(path)
    base = path.parent
    adir = Path(audio_dir) if audio_dir else base / "audio"
    samples: list[Sample] = []
    seen: set[str] = set()
    text = path.read_text(encoding="utf-8-sig")
    for lineno, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError as e:
            raise ValueError(f"{path}:{lineno}: invalid JSON: {e}") from None
        for req in ("id", "spoken", "reference"):
            if not isinstance(d.get(req), str) or not d[req].strip():
                raise ValueError(f"{path}:{lineno}: missing or empty string field '{req}'")
        if d["id"] in seen:
            raise ValueError(f"{path}:{lineno}: duplicate id '{d['id']}'")
        seen.add(d["id"])
        for lst in ("terms", "must_keep"):
            v = d.get(lst, [])
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise ValueError(f"{path}:{lineno}: '{lst}' must be a list of strings")
        audio = None
        if d.get("audio"):
            audio = base / d["audio"]
        else:
            guess = adir / f"{d['id']}.wav"
            if guess.exists():
                audio = guess
        samples.append(Sample(
            id=d["id"],
            kind=d.get("kind", "plain"),
            spoken=d["spoken"],
            reference=d["reference"],
            audio=audio,
            terms=list(d.get("terms", [])),
            must_keep=list(d.get("must_keep", [])),
            canary=d.get("canary"),
            app=d.get("app"),
        ))
    if not samples:
        raise ValueError(f"{path}: no samples found")
    return samples
