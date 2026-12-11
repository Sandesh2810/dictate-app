"""Start Dictate: `Dictate.exe -m dictate [--minimized]` (or `python -m dictate` from source)."""
from __future__ import annotations

import logging
import logging.handlers
import os
import sys
import threading
from pathlib import Path

from . import autostart, engine, hook, keystore, snippets, web
from . import settings as cfg
from . import win32 as W
from .app import App
from .ui import MSG_CLASS, UI, WM_ACTIVATE_OTHER

ASSETS = Path(__file__).resolve().parent / "assets"
MUTEX = "Local\\Dictate.SingleInstance.v2"


def setup_logging(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(data_dir / "dictate.log", maxBytes=1_000_000, backupCount=1,
                                             encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[h])
    if sys.stderr is None:  # pythonw has no console
        sys.stderr = open(os.devnull, "w")  # noqa: SIM115
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")  # noqa: SIM115
    threading.excepthook = lambda a: logging.getLogger("thread").error(
        "uncaught in %s", a.thread.name if a.thread else "?", exc_info=(a.exc_type, a.exc_value, a.exc_traceback))


def other_copies() -> list[str]:
    """The earlier Dictate (a different dictate.exe) still running would type every dictation
    twice: find it, to warn."""
    mine = os.path.normcase(os.path.abspath(sys.executable))
    found = []
    for pid in W.all_pids():
        if pid == os.getpid():
            continue
        p = W.process_path(pid)
        if p and os.path.basename(p).lower() == "dictate.exe" and os.path.normcase(p) != mine:
            found.append(p)
    return found


def system_setup(app) -> None:
    """When run as the unzipped Dictate.exe: start with Windows the first time (turn it off in
    Settings), and keep the Start menu shortcut pointing here. DICTATE_NO_SYSTEM_SETUP=1
    (tests) leaves Windows alone."""
    log = logging.getLogger("dictate")
    if autostart.launcher() is None or os.environ.get("DICTATE_NO_SYSTEM_SETUP") == "1":
        return
    try:
        if app.first_run:
            cfg.save(app.settings_path, app.settings)
        change = autostart.setup(app.data_dir / "autostart-setup")
        if change:
            log.info(change)
        autostart.ensure_shortcut(ASSETS / "dictate.ico")
    except OSError as e:
        log.warning("first-run setup: %s", e)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    minimized = "--minimized" in argv
    W.SetProcessDpiAwarenessContext(W.DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)

    # One copy only: a second keyboard hook would type every dictation twice. Starting
    # Dictate again shows the running one.
    W.CreateMutexW(None, False, MUTEX)
    if W.last_error() == W.ERROR_ALREADY_EXISTS:
        hwnd = W.FindWindowW(MSG_CLASS, None)
        if hwnd:
            W.AllowSetForegroundWindow(W.window_pid(hwnd))
            code = 3 if "--quit" in argv else 2 if "--settings" in argv else 1
            W.PostMessageW(hwnd, WM_ACTIVATE_OTHER, code, 0)
        return 0
    if "--quit" in argv:
        return 0  # nothing to quit: never start Dictate just to stop it

    data_dir = cfg.data_dir()
    setup_logging(data_dir)
    log = logging.getLogger("dictate")
    log.info("starting (%s)", sys.executable)
    app = App(data_dir)
    try:
        local = Path(os.environ.get("LOCALAPPDATA", data_dir))
        cfg.ensure_words(data_dir, engine.engine_dir(), local / "Dictate" / "engine")
    except OSError as e:
        log.warning("word list: %s", e)
    try:
        snippets.ensure(data_dir)
    except OSError as e:
        log.warning("snippets: %s", e)

    done = threading.Event()

    def on_menu(choice: str) -> None:
        if choice == "quit":
            done.set()
        else:
            app.web.show(choice)

    app.ui = UI(ASSETS / "dictate.ico", f"Dictate: hold {app.settings.label()} to talk", on_menu,
                lambda a: app.events.put(("bar-action", a)), app.bar_status)
    app.ui.start()
    app.web = web.WebServer(app.api(), data_dir / "window-profile")
    app.web.start()
    app.run()

    app.hook = hook.KeyHook(app.events)
    try:
        app.hook.start()
        app.hook_installed = True
    except OSError as e:
        log.error("dictation key unavailable: %s", e)
    app.apply_keys(app.settings)

    system_setup(app)

    app.events.put(("call", app.start_engine, None))  # the first dictation should not wait for it
    app.events.put(("call", lambda: app.apply_mic(app.settings), None))
    warning = app.settings_warning
    old = other_copies()
    if old:
        warning = ("The earlier Dictate app is still running (" + old[0] + "). Quit it from its tray icon, "
                   "or every dictation is typed twice.")
        log.warning(warning)
    if warning:
        app.events.put(("call", lambda: app.status("error", warning), None))

    if not minimized or old:
        missing = any(k["required"] and not k["saved"] for k in keystore.status())
        app.web.show("settings" if missing or old else "main")

    done.wait()
    log.info("quitting")
    app.web.stop()
    app.hook.stop()
    if app.recorder:
        app.recorder.stop()
    app.close_mic()
    window = web.find_window()
    if window:
        W.PostMessageW(window, W.WM_CLOSE, 0, 0)
    app.engine.shutdown(2.0)
    app.ui.quit()
    app.ui.thread.join(3)
    return 0


if __name__ == "__main__":
    sys.exit(main())
