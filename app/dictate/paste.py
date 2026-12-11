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


def mask_alt() -> bool:
    """While Alt is held for the dictation key, tap an unassigned key. Windows then treats
    the later Alt release as part of a key combination, not as "open the menu": otherwise,
    when Alt comes up after Ctrl, the window's menu takes focus and the paste lands in the
    menu instead of the text field. True if it was sent."""
    if not W.key_down(W.VK_MENU):
        return False
    seq = (W.INPUT * 2)(_key(VK_MASK, False), _key(VK_MASK, True))
    return W.SendInput(2, seq, sizeof(W.INPUT)) == 2


def wait_for_modifiers(timeout: float = 1.5) -> None:
    """Alt, Shift or Win still held from the dictation key would turn Ctrl+V into another
    shortcut: wait (briefly) until they are up."""
    end = time.monotonic() + timeout
    while time.monotonic() < end and any(W.key_down(k) for k in (W.VK_MENU, W.VK_SHIFT, W.VK_LWIN, W.VK_RWIN)):
        time.sleep(0.02)


def paste(text: str) -> None:
    try:
        previous = get_text()
    except OSError:
        previous = None
    set_text(text, private=True)
    time.sleep(0.04)  # let the clipboard change settle
    wait_for_modifiers()
    try:
        send_ctrl_v()
    finally:
        time.sleep(0.3)  # give the app time to read the clipboard before restoring it
        if previous is not None:
            try:
                set_text(previous)
            except OSError:
                pass
