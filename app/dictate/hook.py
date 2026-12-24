"""A low-level keyboard hook that sees every key on the desktop, on its own thread.

The callback only runs the key filters and puts events on a queue: Windows silently removes
a hook that answers too slowly."""
from __future__ import annotations

import ctypes
import logging
import queue
import threading

from . import keys, paste
from . import win32 as W

log = logging.getLogger(__name__)


class KeyHook:
    def __init__(self, events: "queue.Queue"):
        self.events = events
        self.lock = threading.Lock()
        self.key_filter = keys.KeyFilter(None)
        self.shortcut_filter = keys.ShortcutFilter(None)
        self.alt_mask = keys.AltReleaseMask()
        self.alt_masked = 0  # Alt releases masked so far, for the log
        self._proc = W.HOOKPROC(self._callback)  # keep a reference: Windows calls into it
        self._hook = None
        self._thread_id = 0

    def configure(self, combo: keys.Combo | None, shortcut: keys.Shortcut | None) -> None:
        with self.lock:
            self.key_filter.set_combo(combo)
            self.shortcut_filter.set_shortcut(shortcut)

    def _callback(self, code, wparam, lparam):
        try:
            if code == W.HC_ACTION and wparam in (W.WM_KEYDOWN, W.WM_SYSKEYDOWN, W.WM_KEYUP, W.WM_SYSKEYUP):
                kb = ctypes.cast(lparam, ctypes.POINTER(W.KBDLLHOOKSTRUCT)).contents
                down = wparam in (W.WM_KEYDOWN, W.WM_SYSKEYDOWN)
                injected = bool(kb.flags & W.LLKHF_INJECTED)
                mask = False
                if self.lock.acquire(blocking=False):
                    try:
                        if down and not injected:
                            stale = self.key_filter.forget_released(kb.vkCode, W.key_down)
                            if stale:
                                self.events.put(("key", stale))
                            self.shortcut_filter.mods_down = {
                                k for k in self.shortcut_filter.mods_down
                                if k == kb.vkCode or W.key_down(k)}
                        ev = self.key_filter.on_key(kb.vkCode, down, injected)
                        sev, swallow = self.shortcut_filter.on_key(kb.vkCode, down, injected)
                        held = self.shortcut_filter.mods_down  # every modifier physically down
                        if keys.PRESSED in (ev, sev):
                            self.alt_mask.on_pressed(held)
                        if not down:
                            mask = self.alt_mask.on_alt_up(
                                kb.vkCode, injected, any(k in keys.ALT for k in held))
                    finally:
                        self.lock.release()
                    if mask and paste.release_alt_masked(kb.vkCode, kb.scanCode, kb.flags):
                        swallow = True  # the release is sent again, right after the mask key
                        self.alt_masked += 1
                    if ev:
                        self.events.put(("key", ev))
                    if sev:
                        self.events.put(("key", sev))
                    if swallow:
                        return 1
        except Exception:  # never let an error escape into Windows
            log.exception("key hook")
        return W.CallNextHookEx(None, code, wparam, lparam)

    def start(self) -> None:
        ready = queue.Queue()

        def run():
            self._thread_id = W.GetCurrentThreadId()
            self._hook = W.SetWindowsHookExW(W.WH_KEYBOARD_LL, self._proc, W.GetModuleHandleW(None), 0)
            ready.put(bool(self._hook))
            if self._hook:
                W.run_message_loop()  # the hook runs on this thread, so it must pump messages
                W.UnhookWindowsHookEx(self._hook)

        threading.Thread(target=run, name="key-hook", daemon=True).start()
        if not ready.get(timeout=5):
            raise OSError(f"could not install the keyboard hook (error {W.last_error()})")

    def stop(self) -> None:
        if self._thread_id:
            W.PostThreadMessageW(self._thread_id, W.WM_QUIT, 0, 0)
