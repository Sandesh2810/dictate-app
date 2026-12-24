"""Put text into whatever app has focus: save the clipboard, set our text, send Ctrl+V,
then put the user's clipboard back.

Known limits: an app running as administrator ignores input from a normal process, so
the paste does nothing there; and only text on the clipboard is restored."""
from __future__ import annotations

import ctypes
import os
import time
from ctypes import byref, sizeof

from . import win32 as W

# How long the dictation stays on the clipboard after Ctrl+V. A busy app (ChatGPT in a long chat)
# reads the clipboard late; restoring too soon made it paste the old clipboard, or nothing.
RESTORE_AFTER = 1.5


class LeftOnClipboard(OSError):
    """Nothing was typed, but the dictation is on the clipboard."""


_target = None  # the window the user was typing in when the dictation started


def _ours(hwnd) -> bool:
    return W.window_pid(hwnd) == os.getpid()


def remember_target() -> None:
    h = W.GetForegroundWindow()
    global _target
    if h and not _ours(h):
        _target = h


def restore_target() -> bool:
    """Give focus back to that window if one of ours took it. True if focus moved."""
    fg = W.GetForegroundWindow()
    if not _target or fg == _target or (fg and not _ours(fg)):
        return False
    return bool(W.SetForegroundWindow(_target))


# ------------------------------------------------------------------ clipboard

def _open_clipboard() -> None:
    for _ in range(20):  # another app may hold it for a moment
        if W.OpenClipboard(None):
            return
        time.sleep(0.02)
    raise OSError("the clipboard is busy")


def get_text() -> str | None:
    _open_clipboard()
    try:
        if not W.IsClipboardFormatAvailable(W.CF_UNICODETEXT):
            return None
        h = W.GetClipboardData(W.CF_UNICODETEXT)
        p = W.GlobalLock(h) if h else None
        if not p:
            return None
        try:
            return ctypes.wstring_at(p)
        finally:
            W.GlobalUnlock(h)
    finally:
        W.CloseClipboard()


def _hglobal(data: bytes):
    h = W.GlobalAlloc(W.GMEM_MOVEABLE, len(data))
    if not h:
        raise MemoryError("clipboard")
    p = W.GlobalLock(h)
    ctypes.memmove(p, data, len(data))
    W.GlobalUnlock(h)
    return h


def set_text(text: str, private: bool = False) -> None:
    """private: keep it out of Windows' clipboard history (Win+V) and cloud clipboard."""
    data = (text + "\0").encode("utf-16-le")
    _open_clipboard()
    try:
        W.EmptyClipboard()
        if not W.SetClipboardData(W.CF_UNICODETEXT, _hglobal(data)):
            raise OSError(f"could not set the clipboard (error {W.last_error()})")
        if private:
            zero = (0).to_bytes(4, "little")
            for name in ("ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory",
                         "CanUploadToCloudClipboard"):
                fmt = W.RegisterClipboardFormatW(name)
                W.SetClipboardData(fmt, _hglobal(zero))
    finally:
        W.CloseClipboard()


# ------------------------------------------------------------------ typing

def _key(vk: int, up: bool) -> W.INPUT:
    i = W.INPUT()
    i.type = W.INPUT_KEYBOARD
    i.u.ki = W.KEYBDINPUT(vk, 0, W.KEYEVENTF_KEYUP if up else 0, 0, 0)
    return i


def send_ctrl_v() -> None:
    seq = (W.INPUT * 4)(_key(W.VK_CONTROL, False), _key(0x56, False), _key(0x56, True), _key(W.VK_CONTROL, True))
    if W.SendInput(4, seq, sizeof(W.INPUT)) != 4:
        raise OSError(f"Windows refused the key presses (error {W.last_error()})")


VK_MASK = 0xE8  # unassigned: no app reacts to it


LLKHF_EXTENDED = 0x01
KEYEVENTF_EXTENDEDKEY = 0x01


def release_alt_masked(vk: int, scan: int, hook_flags: int) -> bool:
    """Called by the keyboard hook for the Alt release that ends a dictation: tap an
    unassigned key, then release Alt. Windows then counts the release as part of a key
    combination, not as "open the menu", so focus stays in the text field for the paste.
    True if sent (the hook then drops the original release)."""
    up = W.INPUT()
    up.type = W.INPUT_KEYBOARD
    flags = W.KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if hook_flags & LLKHF_EXTENDED else 0)
    up.u.ki = W.KEYBDINPUT(vk, scan, flags, 0, 0)
    seq = (W.INPUT * 3)(_key(VK_MASK, False), _key(VK_MASK, True), up)
    return W.SendInput(3, seq, sizeof(W.INPUT)) == 3


def describe_foreground() -> str:
    """Which app has focus, for the log (no window titles: they can hold private text)."""
    h = W.GetForegroundWindow()
    if not h:
        return "no window"
    path = W.process_path(W.window_pid(h)) or "?"
    return f"{os.path.basename(path)} ({W.class_name(h)}){'' if h == _target else ', not the window where dictation started'}"


def wait_for_modifiers(timeout: float = 1.5) -> bool:
    """Alt, Shift or Win still held from the dictation key would turn Ctrl+V into another
    shortcut: wait (briefly) until they are up. False if one is still held."""
    end = time.monotonic() + timeout
    while any(W.key_down(k) for k in (W.VK_MENU, W.VK_SHIFT, W.VK_LWIN, W.VK_RWIN)):
        if time.monotonic() >= end:
            return False
        time.sleep(0.02)
    return True


def paste(text: str, on_sent=None) -> None:
    """on_sent is called once Ctrl+V has gone, before the wait to restore the clipboard."""
    try:
        previous = get_text()
    except OSError:
        previous = None
    set_text(text, private=True)
    ours = W.GetClipboardSequenceNumber()
    time.sleep(0.04)  # let the clipboard change settle
    if not wait_for_modifiers():
        raise LeftOnClipboard("Alt, Shift or Windows is still held down")
    try:
        send_ctrl_v()
    except OSError as e:
        raise LeftOnClipboard(str(e)) from e
    if on_sent:
        on_sent()
    time.sleep(RESTORE_AFTER)
    # Restore only if nothing else was copied meanwhile. Restore as private too: it may be a
    # password copied from a password manager, which kept it out of clipboard history; a plain
    # restore would add it to Win+V history and the cloud clipboard.
    if previous is not None and W.GetClipboardSequenceNumber() == ours:
        try:
            set_text(previous, private=True)
        except OSError:
            pass
