"""Runs the speech engine (`python -m dictation_engine serve`) as a child process and speaks
its protocol: framed binary messages on stdin, one JSON object per line on stdout.
See engine/dictation_engine/serve.py for the other side."""
from __future__ import annotations

import json
import logging
import os
import struct
import subprocess
import sys
import threading
from pathlib import Path

log = logging.getLogger(__name__)
CREATE_NO_WINDOW = 0x08000000
_DROPPED_ENV = ("_API_KEY", "_BASE_URL", "_WS_URL")  # see Engine.ensure_running


def frame(kind: bytes, payload: bytes = b"") -> bytes:
    """1 byte kind + 4 byte little-endian length + payload."""
    return kind + struct.pack("<I", len(payload)) + payload


def app_root() -> Path:
    """The folder holding app/ and engine/ (the unzipped Dictate folder, or the repository)."""
    return Path(__file__).resolve().parent.parent.parent


def engine_dir() -> Path:
    return Path(os.environ.get("DICTATE_ENGINE_DIR") or app_root() / "engine")


def python_exe() -> str:
    """pythonw.exe beside the running interpreter (no console window), else the interpreter."""
    here = Path(sys.executable).parent
    for name in ("pythonw.exe", "python.exe"):
        if (here / name).exists():
            return str(here / name)
    return sys.executable


class Engine:
    def __init__(self, on_line, on_exit, log_path: Path):
        self.on_line, self.on_exit, self.log_path = on_line, on_exit, log_path
        self.args: list[str] = []
        self.proc: subprocess.Popen | None = None
        self.lock = threading.Lock()
        self.write_lock = threading.Lock()

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def ensure_running(self, env: dict[str, str]) -> None:
        """Start the engine if it is not running. `env` adds the API keys to its environment."""
        with self.lock:
            if self.running():
                return
            d = engine_dir()
            # Keys come only from Credential Manager, and the services' addresses are never taken
            # from the user's environment: a stray ANTHROPIC_BASE_URL (set for some other tool)
            # would send the key and every transcript to that server.
            child_env = {k: v for k, v in os.environ.items()
                         if not k.upper().endswith(_DROPPED_ENV)}
            child_env.update(env)
            child_env["DICTATION_EVAL_NO_DOTENV"] = "1"   # never pick up a stray .env file
            child_env["PYTHONPATH"] = str(d)              # ignored by the bundled Python (._pth)
            child_env["PYTHONIOENCODING"] = "utf-8"
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            err = open(self.log_path, "ab")
            try:
                proc = subprocess.Popen(
                    [python_exe(), "-m", "dictation_engine", "serve", *self.args],
                    cwd=self.log_path.parent, env=child_env, stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=err, creationflags=CREATE_NO_WINDOW)
            except OSError as e:
                raise OSError(f"could not start the engine in {d}: {e}") from e
            finally:
                err.close()
            self.proc = proc
            threading.Thread(target=self._read, args=(proc,), name="engine-reader", daemon=True).start()

    def _read(self, proc: subprocess.Popen) -> None:
        for raw in proc.stdout:
            try:
                v = json.loads(raw)
            except ValueError:
                continue
            if isinstance(v, dict):
                try:
                    self.on_line(v)
                except Exception:
                    log.exception("engine line")
        proc.stdout.close()
        proc.wait()
        if proc is self.proc:
            self.on_exit()

    def send(self, data: bytes) -> bool:
        p = self.proc
        if p is None or p.poll() is not None:
            return False
        try:
            with self.write_lock:
                p.stdin.write(data)
                p.stdin.flush()
            return True
        except (OSError, ValueError):  # ValueError: the pipe was closed by shutdown()
            return False

    def shutdown(self, wait_s: float = 1.0) -> None:
        with self.lock:
            p, self.proc = self.proc, None
        if p is None:
            return
        try:
            p.stdin.write(frame(b"Q"))
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(wait_s)
        except subprocess.TimeoutExpired:
            p.kill()
