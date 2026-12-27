"""Windows Credential Manager secret lookup for Sub0 with env fallback (Wave 0 ID: 0170)."""

from __future__ import annotations

import os
from typing import Callable, Mapping


def read_windows_credential(target_name: str) -> str | None:
    """Read a generic secret from Windows Credential Manager via advapi32 CredReadW."""
    if os.name != "nt" or not target_name:
        return None
    import ctypes
    from ctypes import wintypes

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class _CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", _FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    advapi32 = ctypes.windll.advapi32
    advapi32.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    advapi32.CredReadW.restype = wintypes.BOOL
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    advapi32.CredFree.restype = None
    ptr = ctypes.POINTER(_CREDENTIALW)()
    if not advapi32.CredReadW(str(target_name), 1, 0, ctypes.byref(ptr)) or not ptr:
        return None
    try:
        size = int(ptr.contents.CredentialBlobSize)
        if size <= 0 or not ptr.contents.CredentialBlob:
            return None
        raw = ctypes.string_at(ptr.contents.CredentialBlob, size)
        try:
            text = raw.decode("utf-16-le").rstrip("\x00")
        except UnicodeDecodeError:
            text = raw.decode("utf-8", errors="ignore").rstrip("\x00")
        return text.strip() or None
    finally:
        advapi32.CredFree(ptr)


def get_sub0_secret(
    env_name: str,
    *,
    cred_target: str | None = None,
    env: Mapping[str, str] | None = None,
    cred_reader: Callable[[str], str | None] | None = None,
) -> tuple[str | None, str]:
    """Return (secret_value, source) checking CredMan first, then process env."""
    target = cred_target or f"Sub0/{env_name}"
    reader = read_windows_credential if cred_reader is None else cred_reader
    val = reader(target)
    if val:
        return val, "credman"
    source = os.environ if env is None else env
    env_val = str(source.get(env_name) or "").strip()
    if env_val:
        return env_val, "env"
    return None, "missing"
