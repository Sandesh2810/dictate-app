"""Dictation history: one JSON object per line, appended and synced to disk before the
text is handed to the app, so a crash while pasting never loses what was said.

Each line: {"time": ISO-8601 local time, "text": cleaned text, "raw": transcript before
cleanup, "asr_path", "cleanup_path", "audio_s", "release_to_text_s", "error",
"saved_audio", "note"}. Readers must skip lines they cannot parse (a power cut can leave a
half-written last line).
"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path


def entry(result, note: str | None = None) -> dict | None:
    """History record for a DictationResult, or None if there is nothing worth keeping."""
    if not (result.text or result.raw or result.error or result.saved_audio):
        return None  # silence, or a tap with nothing said
    t = result.timings or {}
    return {
        "time": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "text": result.text,
        "raw": result.raw,
        "asr_path": result.asr_path,
        "cleanup_path": result.cleanup_path,
        "audio_s": t.get("audio_s"),
        "release_to_text_s": t.get("release_to_text_s"),
        "error": result.error,
        "saved_audio": result.saved_audio,
        "note": note,
    }


def append(path: str | os.PathLike, record: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    if p.exists() and p.stat().st_size > 0:
        with open(p, "rb") as f:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                line = "\n" + line  # a torn last line must not swallow this record
    with open(p, "a", encoding="utf-8") as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())


def read(path: str | os.PathLike, limit: int | None = None) -> list[dict]:
    """Newest first. Unparseable lines are skipped."""
    p = Path(path)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(d, dict):
            out.append(d)
    out.reverse()
    return out[:limit] if limit else out
