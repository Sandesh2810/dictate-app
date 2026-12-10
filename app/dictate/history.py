"""Dictation history: a JSON-lines file the engine appends to after every dictation, before
the app types it (see engine/dictation_engine/history.py). The app appends itself only when
the engine stopped mid-dictation and only the live transcript is left.
"""
from __future__ import annotations

import json
import os
from pathlib import Path


def _lines(path: Path) -> list[str]:
    # Only "\n" ends a line (str.splitlines would also split on characters such as U+2028
    # that may appear inside a JSON string).
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    lines = [line.removesuffix("\r") for line in text.split("\n")]
    return lines[:-1] if lines and lines[-1] == "" else lines


def _parse(line: str):
    try:
        v = json.loads(line)
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


def read(path: Path, limit: int = 500) -> list[dict]:
    """Newest first. Lines that do not parse (a torn last line after a power cut) are
    skipped. Each entry gets `_line`, its line number, which `delete` uses to find it."""
    out = []
    for i, line in reversed(list(enumerate(_lines(path)))):
        v = _parse(line)
        if v is not None:
            v["_line"] = i
            out.append(v)
            if len(out) >= limit:
                break
    return out


def _write_lines(path: Path, lines: list[str], suffix: str = ".edit.tmp") -> None:
    tmp = path.with_suffix(suffix)
    tmp.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    os.replace(tmp, path)


def delete(path: Path, entry: dict) -> str:
    """Delete one entry as `read` returned it. Refuses if its line no longer holds the same
    entry. Returns the removed line, for `restore`."""
    line = entry.get("_line")
    if not isinstance(line, int):
        raise ValueError("that entry has no position")
    lines = _lines(path)
    want = {k: v for k, v in entry.items() if k != "_line"}
    if not (0 <= line < len(lines)) or _parse(lines[line]) != want:
        raise ValueError("History changed; reopen it and try again")
    removed = lines.pop(line)
    _write_lines(path, lines)
    return removed


def restore(path: Path, line: int, removed: str) -> None:
    """Undo a `delete`: put the removed line back where it was."""
    if _parse(removed) is None:
        raise ValueError("nothing to restore")
    lines = _lines(path)
    lines.insert(min(max(line, 0), len(lines)), removed)
    _write_lines(path, lines)


def _ends_with_newline(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            f.seek(-1, os.SEEK_END)
            return f.read(1) == b"\n"
    except OSError:
        return True  # missing or empty


def append(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record) + "\n"
    if not _ends_with_newline(path):
        line = "\n" + line  # a torn last line must not swallow this record
    with open(path, "a", encoding="utf-8") as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())


def _backup(path: Path) -> Path:
    return path.with_suffix(".cleared.jsonl")


def clear(path: Path) -> int:
    """Empty the history, keeping the old entries in one backup until the next clear, so the
    History tab can offer Undo. Returns how many entries were cleared."""
    n = len(read(path, 10**9))
    if not path.exists():
        return 0
    _backup(path).unlink(missing_ok=True)
    os.replace(path, _backup(path))
    return n


def undo_clear(path: Path) -> int:
    """Put the cleared entries back, before anything dictated since. Returns the new total."""
    try:
        old = _backup(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ValueError("there is nothing to undo") from None
    newer = path.read_text(encoding="utf-8") if path.exists() else ""
    if old and not old.endswith("\n"):
        old += "\n"
    tmp = path.with_suffix(".restore.tmp")
    tmp.write_text(old + newer, encoding="utf-8")
    os.replace(tmp, path)
    _backup(path).unlink(missing_ok=True)
    return len(read(path, 10**9))
