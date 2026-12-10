"""Start with Windows (the per-user Run key) and the Start menu shortcut.

Both point at Dictate.exe, which is Python's own pythonw.exe from python.org under another
name: its Python Software Foundation signature is what Smart App Control checks."""
from __future__ import annotations

import ctypes
import os
import sys
import winreg
from ctypes import byref, c_void_p
from ctypes import wintypes as w
from pathlib import Path

from . import win32 as W

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE = "Dictate"


def launcher() -> Path | None:
    """Dictate.exe when running from the unzipped app folder; None when running from source."""
    exe = Path(sys.executable)
    return exe if exe.name.lower() == "dictate.exe" else None


def command(minimized: bool) -> str:
    exe = launcher() or Path(sys.executable)
    return f'"{exe}" -m dictate' + (" --minimized" if minimized else "")


def current() -> str | None:
    """The command Windows runs at sign-in for Dictate, or None."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, VALUE)[0]
    except OSError:
        return None


def setup(marker: Path) -> str | None:
    """Once per user, start with Windows: the first time this app runs, even when settings
    came from an older Dictate. Later runs keep the user's choice from Settings, but follow
    the folder if it was moved. marker records that the first-time setup happened.
    Returns what was done, for the log."""
    if not marker.exists():
        set_enabled(True)
        marker.write_text("start with Windows turned on at first run\n", encoding="utf-8")
        return "start with Windows: on"
    now = current()
    if now is not None and now != command(True):
        set_enabled(True)  # still on, but pointing at a moved or older copy
        return f"start with Windows: repointed (was {now})"
    return None


def enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, VALUE)[0] == command(True)
    except OSError:
        return False


def set_enabled(on: bool) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, VALUE, 0, winreg.REG_SZ, command(True))
        else:
            try:
                winreg.DeleteValue(k, VALUE)
            except FileNotFoundError:
                pass


# ------------------------------------------------------------------ Start menu shortcut

CLSID_ShellLink = "{00021401-0000-0000-C000-000000000046}"
IID_IShellLinkW = "{000214F9-0000-0000-C000-000000000046}"
IID_IPersistFile = "{0000010b-0000-0000-C000-000000000046}"
HRESULT = ctypes.c_long


def _method(obj: c_void_p, index: int, *argtypes):
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(c_void_p))).contents
    proto = ctypes.WINFUNCTYPE(HRESULT, c_void_p, *argtypes)
    f = proto(vtbl[index])
    return lambda *a: f(obj, *a)


def _check(hr: int, what: str) -> None:
    if hr < 0:
        raise OSError(f"{what} failed (0x{hr & 0xFFFFFFFF:08X})")


def shortcut_path() -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Dictate.lnk"


def write_shortcut(path: Path, target: Path, args: str, icon: Path, workdir: Path, description: str) -> None:
    W.CoInitializeEx(None, 2)  # apartment-threaded; harmless if already initialised
    link = c_void_p()
    _check(W.CoCreateInstance(byref(W.GUID.parse(CLSID_ShellLink)), None, 1,
                              byref(W.GUID.parse(IID_IShellLinkW)), byref(link)), "creating a shortcut")
    try:
        _check(_method(link, 20, w.LPCWSTR)(str(target)), "SetPath")
        _check(_method(link, 11, w.LPCWSTR)(args), "SetArguments")
        _check(_method(link, 9, w.LPCWSTR)(str(workdir)), "SetWorkingDirectory")
        _check(_method(link, 7, w.LPCWSTR)(description), "SetDescription")
        _check(_method(link, 17, w.LPCWSTR, ctypes.c_int)(str(icon), 0), "SetIconLocation")
        pf = c_void_p()
        _check(_method(link, 0, ctypes.POINTER(W.GUID), ctypes.POINTER(c_void_p))(
            byref(W.GUID.parse(IID_IPersistFile)), byref(pf)), "QueryInterface")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _check(_method(pf, 6, w.LPCWSTR, w.BOOL)(str(path), True), "saving the shortcut")
        finally:
            _method(pf, 2)()
    finally:
        _method(link, 2)()  # Release


def ensure_shortcut(icon: Path) -> bool:
    """Create (or repoint, if the folder moved) the Start menu shortcut. True if written."""
    exe = launcher()
    if exe is None:
        return False
    marker = exe.parent / "app" / ".shortcut"
    want = str(shortcut_path()) + "|" + str(exe)
    try:
        if shortcut_path().exists() and marker.read_text(encoding="utf-8") == want:
            return False
    except OSError:
        pass
    write_shortcut(shortcut_path(), exe, "-m dictate", icon, exe.parent, "Hold-to-talk dictation")
    try:
        marker.write_text(want, encoding="utf-8")
    except OSError:
        pass
    return True
