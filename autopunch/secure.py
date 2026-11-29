"""Password protection with Windows DPAPI.

A protected password can only be decrypted by the same Windows account on the same PC,
so copying the portable folder to another PC or user never carries a usable password.
"""
import base64
import ctypes
import sys
from ctypes import wintypes


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def available() -> bool:
    return sys.platform == "win32"


def _make_blob(raw: bytes):
    buf = ctypes.create_string_buffer(raw, len(raw))
    return _Blob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _take(out: "_Blob") -> bytes:
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def protect(text: str) -> str:
    if not available():
        raise RuntimeError("Password protection needs Windows")
    blob, _keep = _make_blob(text.encode("utf-8"))
    out = _Blob()
    if not ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(blob), None, None, None, None, 0, ctypes.byref(out)
    ):
        raise ctypes.WinError()
    return base64.b64encode(_take(out)).decode("ascii")


def unprotect(token: str) -> str:
    if not available():
        raise RuntimeError("Password protection needs Windows")
    blob, _keep = _make_blob(base64.b64decode(token))
    out = _Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob), None, None, None, None, 0, ctypes.byref(out)
    ):
        raise ctypes.WinError()
    return _take(out).decode("utf-8")
