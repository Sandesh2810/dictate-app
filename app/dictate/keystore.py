"""API keys in Windows Credential Manager ("Dictate/<NAME>" generic credentials, the same
entries the earlier version used). They are handed to the engine only as environment
variables of its process, never written to a file, and never sent to the window."""
from __future__ import annotations

import ctypes
from ctypes import POINTER, Structure, byref
from ctypes import wintypes as w

from . import win32 as W

KEYS = [
    ("DEEPGRAM_API_KEY", "Deepgram (speech to text)", True),
    ("ANTHROPIC_API_KEY", "Anthropic Claude (grammar fixing)", True),
    ("GROQ_API_KEY", "Groq (backup speech to text, optional)", False),
]
CRED_TYPE_GENERIC, CRED_PERSIST_LOCAL_MACHINE = 1, 2


class CREDENTIALW(Structure):
    _fields_ = [("Flags", w.DWORD), ("Type", w.DWORD), ("TargetName", w.LPWSTR), ("Comment", w.LPWSTR),
                ("LastWritten", w.FILETIME), ("CredentialBlobSize", w.DWORD),
                ("CredentialBlob", ctypes.c_void_p), ("Persist", w.DWORD), ("AttributeCount", w.DWORD),
                ("Attributes", ctypes.c_void_p), ("TargetAlias", w.LPWSTR), ("UserName", w.LPWSTR)]


_CredReadW = W.fn(W.advapi32, "CredReadW", w.BOOL, w.LPCWSTR, w.DWORD, w.DWORD, POINTER(POINTER(CREDENTIALW)))
_CredWriteW = W.fn(W.advapi32, "CredWriteW", w.BOOL, POINTER(CREDENTIALW), w.DWORD)
_CredDeleteW = W.fn(W.advapi32, "CredDeleteW", w.BOOL, w.LPCWSTR, w.DWORD, w.DWORD)
_CredFree = W.fn(W.advapi32, "CredFree", None, ctypes.c_void_p)

PREFIX = "Dictate/"


def is_known(name: str) -> bool:
    return any(k[0] == name for k in KEYS)


def check(value: str) -> str:
    v = (value or "").strip()
    if not 16 <= len(v) <= 512:
        raise ValueError("that does not look like an API key (wrong length)")
    if any(c.isspace() or not c.isprintable() for c in v):
        raise ValueError("an API key cannot contain spaces or line breaks")
    return v


def get(name: str, prefix: str = PREFIX) -> str | None:
    p = POINTER(CREDENTIALW)()
    if not _CredReadW(prefix + name, CRED_TYPE_GENERIC, 0, byref(p)) or not p:
        return None
    try:
        c = p.contents
        blob = ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize)
    finally:
        _CredFree(p)
    try:
        return blob.decode("utf-8") or None
    except UnicodeDecodeError:
        return None


def set(name: str, value: str, prefix: str = PREFIX) -> None:  # noqa: A001 - mirrors get/delete
    data = value.encode("utf-8")
    blob = ctypes.create_string_buffer(data, len(data))
    c = CREDENTIALW()
    c.Type = CRED_TYPE_GENERIC
    c.TargetName = prefix + name
    c.UserName = "Dictate"
    c.CredentialBlobSize = len(data)
    c.CredentialBlob = ctypes.cast(blob, ctypes.c_void_p)
    c.Persist = CRED_PERSIST_LOCAL_MACHINE
    if not _CredWriteW(byref(c), 0):
        raise OSError(f"could not save the key (error {W.last_error()})")


def delete(name: str, prefix: str = PREFIX) -> None:
    if not _CredDeleteW(prefix + name, CRED_TYPE_GENERIC, 0) and W.last_error() != 1168:  # not found
        raise OSError(f"could not remove the key (error {W.last_error()})")


def engine_env() -> dict[str, str]:
    return {name: v for name, _, _ in KEYS if (v := get(name))}


def status() -> list[dict]:
    """Which keys are stored: yes/no only, never the key itself."""
    return [{"id": n, "label": label, "required": req, "saved": get(n) is not None} for n, label, req in KEYS]
