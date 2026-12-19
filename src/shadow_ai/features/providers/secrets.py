"""Windows DPAPI-backed storage for provider API keys."""

from __future__ import annotations

import base64
import ctypes
import json
import os
import sys
import threading
from ctypes import wintypes
from pathlib import Path

from .client import ProviderError

_ENTROPY = b"shadow-ai.provider-keys.v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1

if sys.platform == "win32":
    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
        ]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p


def _to_blob(data: bytes) -> tuple["_DATA_BLOB", ctypes.Array]:
    buffer = ctypes.create_string_buffer(data)
    return _DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))), buffer


def _protect(data: bytes) -> bytes:
    if sys.platform != "win32":
        raise ProviderError("Windows DPAPI is required for provider key storage")
    blob_in, _buffer = _to_blob(data)
    entropy, _entropy_buffer = _to_blob(_ENTROPY)
    blob_out = _DATA_BLOB()
    ok = _crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        "Shadow AI provider key",
        ctypes.byref(entropy),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise ProviderError("Не удалось зашифровать ключ через Windows DPAPI")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        _kernel32.LocalFree(blob_out.pbData)


def _unprotect(data: bytes) -> bytes:
    if sys.platform != "win32":
        raise ProviderError("Windows DPAPI is required for provider key storage")
    blob_in, _buffer = _to_blob(data)
    entropy, _entropy_buffer = _to_blob(_ENTROPY)
    blob_out = _DATA_BLOB()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        ctypes.byref(entropy),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise ProviderError("Не удалось расшифровать ключ через Windows DPAPI")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        _kernel32.LocalFree(blob_out.pbData)


class DpapiSecretStore:
    """Encrypted map of profile id -> API key, readable only by this Windows user."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def _load(self) -> dict[str, str]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError):
            raise ProviderError("Файл сохранённых ключей повреждён") from None
        entries = raw.get("entries") if isinstance(raw, dict) else None
        return {str(key): str(value) for key, value in (entries or {}).items()}

    def _save(self, entries: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(self.path.name + ".tmp")
        temp.write_text(
            json.dumps({"version": 1, "entries": entries}, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(temp, self.path)

    def get(self, profile_id: str) -> str | None:
        with self._lock:
            token = self._load().get(profile_id)
        if not token:
            return None
        try:
            return _unprotect(base64.b64decode(token)).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            raise ProviderError("Сохранённый ключ повреждён") from None

    def set(self, profile_id: str, secret: str) -> None:
        if not secret:
            self.delete(profile_id)
            return
        encrypted = base64.b64encode(_protect(secret.encode("utf-8"))).decode("ascii")
        with self._lock:
            entries = self._load()
            entries[profile_id] = encrypted
            self._save(entries)

    def delete(self, profile_id: str) -> None:
        with self._lock:
            entries = self._load()
            if profile_id in entries:
                del entries[profile_id]
                self._save(entries)
