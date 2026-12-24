"""The app: hold the key, record, send audio to the engine, type the result.

Threads: the key hook and the bar put events on one queue; a single worker thread handles
them in order (and the window's requests, so nothing races). Typing the result runs on its
own thread so a new dictation never waits for the previous paste."""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
from concurrent.futures import Future
from dataclasses import asdict
from pathlib import Path

from . import autostart, engine, history, keys, keystore, paste, snippets
from . import settings as cfg
from .audio import RATE, Recorder, WarmMic

log = logging.getLogger(__name__)


class Clock:
    """Time spent talking in the current dictation, not counting pauses."""

    def __init__(self):
        self.started = time.monotonic()
        self.paused_total = 0.0
        self.paused_at: float | None = None

    def elapsed(self) -> float:
        now = time.monotonic()
        paused = self.paused_total + (now - self.paused_at if self.paused_at else 0.0)
        return max(0.0, now - self.started - paused)

    def set_paused(self, on: bool) -> None:
        if on and self.paused_at is None:
            self.paused_at = time.monotonic()
        elif not on and self.paused_at is not None:
            self.paused_total += time.monotonic() - self.paused_at
            self.paused_at = None


class App:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.settings_path = data_dir / "settings.json"
        self.history_path = data_dir / "history.jsonl"
        self.first_run = not self.settings_path.exists()
        self.settings, self.settings_warning = cfg.load(self.settings_path)
        self.snippets = snippets.parse(snippets.read(data_dir))
        self.events: queue.Queue = queue.Queue()
        self.pastes: queue.Queue = queue.Queue()
        self.press = keys.PressLogic(0.25)
        self.recorder: Recorder | None = None
        self.warm: WarmMic | None = None   # the microphone kept open (Settings: keep it ready)
        self.clock: Clock | None = None
        self.in_flight = False
        self.last_interim = ""
        self.bar_gen = 0
        self.hook_installed = False
        self.last_status = {"kind": "idle", "label": "starting", "hotkey": self.settings.label()}
        self.engine = engine.Engine(lambda v: self.events.put(("engine", v)),
                                    lambda: self.events.put(("engine-exit", None)),
                                    data_dir / "engine.log")
        self.engine.args = self.engine_args(self.settings)
        self.ui = None    # set by main
        self.web = None
        self.hook = None

    # ---------------------------------------------------------------- plumbing
    def engine_args(self, s: cfg.Settings) -> list[str]:
        return [*s.engine_args(), "--history", str(self.history_path),
                "--terms", str(cfg.words_path(self.data_dir)),
                "--save-failed", str(self.data_dir / "failed-audio")]

    def emit(self, name: str, payload=None) -> None:
        if self.web:
            self.web.emit(name, payload)

    def status(self, kind: str, label: str) -> None:
        self.last_status = {"kind": kind, "label": label, "hotkey": self.settings.label()}
        self.emit("status", self.last_status)

    def bar(self, state: str, message: str = "", fresh: bool = False) -> int:
        self.bar_gen += 1
        if self.ui and self.ui.bar:
            self.ui.call(lambda: self.ui.bar.set_state(state, message, fresh))
        return self.bar_gen

    def bar_hide_after(self, gen: int, ms: int) -> None:
        def hide():
            self.events.put(("call", lambda: self.bar("hidden") if self.bar_gen == gen else None, None))
        t = threading.Timer(ms / 1000, hide)
        t.daemon = True
        t.start()

    def bar_status(self) -> tuple[float, float]:
        """For the bar's animation: (voice level, seconds talked)."""
        r, c = self.recorder, self.clock
        return (r.level if r else 0.0), (c.elapsed() if c else 0.0)

    def on_worker(self, f):
        """Run f on the worker thread and return its result (for the window's requests)."""
        fut: Future = Future()
        self.events.put(("call", f, fut))
        return fut.result(timeout=30)

    def run(self) -> None:
        threading.Thread(target=self._paste_loop, name="paste", daemon=True).start()
        threading.Thread(target=self._worker, name="worker", daemon=True).start()

    def _worker(self) -> None:
        while True:
            kind, a, *rest = self.events.get()
            try:
                if kind == "key":
                    self.on_key(a)
                elif kind == "bar-action":
                    self.bar_action(a)
                elif kind == "engine":
                    self.on_engine_line(a)
                elif kind == "engine-exit":
                    self.on_engine_exit()
                elif kind == "call":
                    fut = rest[0]
                    try:
                        out = a()
                        if fut:
                            fut.set_result(out)
                    except BaseException as e:  # handed to the caller
                        if fut:
                            fut.set_exception(e)
                        else:
                            log.exception("call")
            except Exception:
                log.exception("event %s", kind)

    # ---------------------------------------------------------------- engine
    def ensure_engine(self) -> None:
        self.engine.ensure_running(keystore.engine_env())

    def start_engine(self) -> None:
        try:
            self.ensure_engine()
        except OSError as e:
            self.status("error", str(e))

    def restart_engine(self) -> None:
        if self.recorder or self.in_flight:
            raise ValueError("finish the current dictation first")
        self.engine.shutdown()
        self.status("working", "restarting the engine")
        self.ensure_engine()

    def on_engine_line(self, v: dict) -> None:
        t = v.get("type")
        if t == "ready":
            self.status("idle", "ready")
        elif t == "interim":
            self.last_interim = v.get("text", "")
            self.emit("interim", self.last_interim)
        elif t == "result":
            self.in_flight = False
            self.emit("result", v)
            self.emit("history-changed")
            text = snippets.expand(v.get("text") or "", self.snippets)
            if text:
                self.pastes.put(text)
            elif v.get("error"):
                missing_key = "API_KEY is not set" in json.dumps(v)
                self.status("error", "API keys needed: open Settings" if missing_key else "no text (see the Dictation tab)")
                g = self.bar("error", "Add your API keys in Settings" if missing_key else "No text. See History for details")
                self.bar_hide_after(g, 5000)
            else:
                self.status("idle", "nothing heard")
                self.bar_hide_after(self.bar("done", "Nothing heard"), 900)
        elif t == "error":
            self.status("error", v.get("message") or "engine error")
            # An error in place of a result (key already released): without this the bar stayed
            # on "Fixing grammar…" and Settings kept saying a dictation was still running.
            if self.in_flight and self.recorder is None:
                self.in_flight = False
                self.bar_hide_after(self.bar("error", "No text. See the Dictation tab"), 5000)

    def on_engine_exit(self) -> None:
        """The engine process ended. If that happened mid-dictation, keep what it heard."""
        was = self.in_flight
        self.in_flight = False
        if self.recorder:
            self.recorder.stop()
            self.recorder = None
        self.clock = None
        self.press.reset()
        heard, self.last_interim = self.last_interim, ""
        if was:
            msg = "The engine stopped during this dictation"
            if heard.strip():
                rec = {"time_unix": int(time.time()), "text": heard, "raw": heard,
                       "note": "the engine stopped during this dictation: this is its live transcript, not cleaned up"}
                try:
                    history.append(self.history_path, rec)
                    msg = "Engine stopped. What it heard is in History"
                except OSError:
                    log.exception("history")
                self.emit("history-changed")
            self.bar_hide_after(self.bar("error", msg), 6000)
        self.status("error", "engine stopped; it restarts on the next dictation")

    # ---------------------------------------------------------------- dictation
    def on_key(self, ev: str) -> None:
        now = time.monotonic()
        if ev == keys.PRESSED:
            self.run_action(self.press.on_press(now))
        elif ev == keys.RELEASED:
            self.run_action(self.press.on_release(now))
        elif ev == keys.INTERRUPTED:
            self.run_action(self.press.on_interrupt())

    def run_action(self, action) -> None:
        if action == keys.START:
            self.start_dictation()
        elif action == keys.STOP:
            self.stop_dictation()
        elif action == keys.CANCEL:
            self.cancel_dictation("cancelled (shortcut)")

    def start_dictation(self) -> None:
        paste.remember_target()
        # Show the bar at once: opening the microphone takes Windows a moment (0.3 s or more).
        # It turns from "starting" to listening when the microphone is on.
        self.bar("starting", "", fresh=True)
        try:
            self.ensure_engine()
        except OSError as e:
            self.press.reset()
            self.status("error", str(e))
            self.bar_hide_after(self.bar("error", "Speech engine unavailable"), 4000)
            return
        self.engine.send(engine.frame(b"S", json.dumps({"sample_rate": RATE}).encode()))
        try:
            send = lambda pcm: self.engine.send(engine.frame(b"A", pcm))
            if self.warm and self.warm.alive():
                self.recorder = self.warm.tap(send)  # already open: no wait
            else:
                self.recorder = Recorder(send)
                self.refresh_mic()  # the kept-open microphone went quiet (sleep, unplugged)
        except OSError as e:
            self.engine.send(engine.frame(b"C"))
            self.press.reset()
            self.status("error", str(e))
            self.bar_hide_after(self.bar("error", "Microphone unavailable"), 4000)
            return
        self.last_interim = ""
        self.in_flight = True
        self.clock = Clock()
        self.status("listening", "listening")
        self.bar("listening")

    def stop_dictation(self) -> None:
        rec, self.recorder = self.recorder, None
        if rec is None:
            return
        rec.stop()  # every audio frame has been sent once this returns
        self.clock = None
        self.engine.send(engine.frame(b"E"))
        self.refresh_mic()
        self.status("working", "transcribing")
        self.bar("working", "Fixing grammar…")

    def cancel_dictation(self, why: str) -> None:
        rec, self.recorder = self.recorder, None
        if rec is not None:
            rec.stop()
            self.refresh_mic()
            self.clock = None
            self.in_flight = False
            self.engine.send(engine.frame(b"C"))
            self.bar_hide_after(self.bar("done", "Cancelled"), 700)
        self.status("idle", why)

    def bar_action(self, action: str) -> None:
        if action == "pause" and self.recorder:
            self.recorder.paused = not self.recorder.paused
            if self.clock:
                self.clock.set_paused(self.recorder.paused)
            state = "paused" if self.recorder.paused else "listening"
            self.status("listening", state)
            self.bar(state)
        elif action == "finish":
            self.press.reset()
            self.stop_dictation()
        elif action == "cancel":
            self.press.reset()
            self.cancel_dictation("cancelled")
        paste.restore_target()

    def _paste_loop(self) -> None:
        while True:
            text = self.pastes.get()

            def sent():
                self.status("done", "pasted")
                self.events.put(("call", lambda: self.bar_hide_after(self.bar("done", "Typed"), 500), None))

            try:
                if paste.restore_target():   # a click on the bar may have taken focus
                    time.sleep(0.12)
                log.info("pasting %d characters into %s; Alt releases masked so far: %s", len(text),
                         paste.describe_foreground(), getattr(self.hook, "alt_masked", "-"))
                paste.paste(text, on_sent=sent)
            except OSError as e:
                log.warning("paste failed: %s", e)
                self.status("error", f"paste failed: {e}")
                msg = ("Not typed. Press Ctrl+V to paste it" if isinstance(e, paste.LeftOnClipboard)
                       else "Couldn't type it. Copy it from History")
                self.events.put(("call", lambda msg=msg: self.bar_hide_after(self.bar("error", msg), 5000), None))

    # ---------------------------------------------------------------- the window's requests
    def api(self) -> dict:
        w = self.on_worker
        return {
            "get_status": lambda: self.last_status,
            "get_settings": lambda: self.get_settings(),
            "save_settings": lambda settings, words, autostart, snippets=None: w(
                lambda: self.save_settings(settings, words, autostart, snippets)),
            "get_history": lambda limit=500: history.read(self.history_path, int(limit)),
            "clear_history": lambda: w(self.clear_history),
            "undo_clear_history": lambda: w(self.undo_clear_history),
            "delete_history_entry": lambda entry: w(lambda: self.delete_history_entry(entry)),
            "restore_history_entry": lambda line, removed: w(lambda: self.restore_history_entry(line, removed)),
            "copy_text": lambda text: paste.set_text(str(text)),
            "save_api_key": lambda name, value: w(lambda: self.save_api_key(name, value)),
            "remove_api_key": lambda name: w(lambda: self.remove_api_key(name)),
        }

    def get_settings(self) -> dict:
        s = self.settings
        return {
            "settings": asdict(s),
            "label": s.label(),
            "words": cfg.read_words(self.data_dir),
            "keys": [{"id": i, "label": label} for i, label in keys.CHOICES],
            "styles": [{"id": i, "label": label} for i, label in cfg.STYLES],
            "models": [{"id": i, "label": label} for i, label, _ in cfg.MODELS],
            "englishes": [{"id": i, "label": label} for i, label in cfg.ENGLISH],
            "accents": [{"id": i, "label": label} for i, label in cfg.ACCENTS],
            "recognizers": [{"id": i, "label": label} for i, label, _ in cfg.RECOGNIZERS],
            "snippets": snippets.read(self.data_dir),
            "snippets_file": str(snippets.path(self.data_dir)),
            "settings_file": str(self.settings_path),
            "words_file": str(cfg.words_path(self.data_dir)),
            "key_available": self.hook_installed,
            "autostart": autostart.enabled(),
            "installed": autostart.launcher() is not None,
            "api_keys": keystore.status(),
        }

    def apply_keys(self, s: cfg.Settings) -> None:
        if self.hook:
            self.hook.configure(keys.parse_key(s.key), keys.parse_shortcut(s.shortcut))
        if self.ui:
            self.ui.set_tooltip(f"Dictate: hold {s.label()} to talk")

    def apply_mic(self, s: cfg.Settings) -> None:
        """Open or close the kept-ready microphone to match the setting."""
        if s.mic_ready and self.warm is None:
            try:
                self.warm = WarmMic()
                log.info("microphone kept ready")
            except OSError as e:
                log.warning("could not keep the microphone ready: %s", e)
        elif not s.mic_ready and self.warm is not None:
            warm, self.warm = self.warm, None
            warm.close()
            log.info("microphone released")

    def refresh_mic(self) -> None:
        """Reopen the kept-ready microphone in the background, to follow a change of default
        microphone or recover after sleep, without a moment where it is closed."""
        warm = self.warm
        if warm is None:
            return

        def run():
            try:
                warm.refresh()
            except OSError as e:
                log.warning("could not reopen the microphone: %s", e)
        threading.Thread(target=run, name="mic-refresh", daemon=True).start()

    def close_mic(self) -> None:
        if self.warm is not None:
            warm, self.warm = self.warm, None
            warm.close()

    def save_settings(self, settings: dict, words: str, autostart_on: bool,
                      snippet_text: str | None = None) -> str:
        new = cfg.Settings(key=str(settings.get("key", "")).strip(),
                           shortcut=str(settings.get("shortcut", "")).strip().lower(),
                           style=str(settings.get("style", "")),
                           model=str(settings.get("model") or "best"),
                           english=str(settings.get("english") or ""),
                           accent=str(settings.get("accent") or ""),
                           recognizer=str(settings.get("recognizer") or "general"),
                           mic_ready=settings.get("mic_ready") is True)
        new.validate()
        if snippet_text is not None and snippets.problems(snippet_text):
            raise ValueError("Voice snippets, " + "; ".join(snippets.problems(snippet_text)))
        if self.recorder:
            raise ValueError("finish the current dictation first")
        if not self.hook_installed and keys.parse_key(new.key) is not None and new.key != self.settings.key:
            raise ValueError("the keyboard hook is not running, so the dictation key cannot be used")
        old = self.settings
        if bool(autostart_on) != autostart.enabled():
            if autostart_on and autostart.launcher() is None:
                raise ValueError("start with Windows is only available in the installed app")
            autostart.set_enabled(bool(autostart_on))
        words_changed = not cfg.same_words(cfg.read_words(self.data_dir), words)
        if words_changed:
            cfg.write_words(self.data_dir, words)
        cfg.save(self.settings_path, new)
        if snippet_text is not None:
            snippets.write(self.data_dir, snippet_text)
            self.snippets = snippets.parse(snippet_text)
        self.press.reset()
        self.settings = new
        self.apply_keys(new)
        self.apply_mic(new)
        if (words_changed or new.style != old.style or new.model != old.model
                or new.english != old.english or new.accent != old.accent
                or new.recognizer != old.recognizer):
            # the engine reads the style, model and word list when it starts: restart it now
            self.engine.args = self.engine_args(new)
            self.engine.shutdown()
            self.status("working", "restarting the engine")
            self.start_engine()
        else:
            self.status("idle", "settings saved")
        return new.label()

    def _history_editable(self) -> None:
        if self.in_flight:
            raise ValueError("A dictation is being saved; try again in a moment")

    def clear_history(self) -> int:
        n = history.clear(self.history_path)
        self.emit("history-changed")
        return n

    def undo_clear_history(self) -> int:
        n = history.undo_clear(self.history_path)
        self.emit("history-changed")
        return n

    def delete_history_entry(self, entry: dict) -> dict:
        self._history_editable()
        removed = history.delete(self.history_path, entry)
        self.emit("history-changed")
        return {"line": entry["_line"], "removed": removed}

    def restore_history_entry(self, line: int, removed: str) -> None:
        self._history_editable()
        history.restore(self.history_path, int(line), str(removed))
        self.emit("history-changed")

    def save_api_key(self, name: str, value: str) -> list:
        if not keystore.is_known(name):
            raise ValueError(f"unknown key {name}")
        keystore.set(name, keystore.check(value))
        self.restart_engine()
        return keystore.status()

    def remove_api_key(self, name: str) -> list:
        if not keystore.is_known(name):
            raise ValueError(f"unknown key {name}")
        keystore.delete(name)
        self.restart_engine()
        return keystore.status()
