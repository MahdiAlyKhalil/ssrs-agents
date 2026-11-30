"""Windows DPAPI (user scope) encryption for secrets: only this Windows account on this machine can decrypt."""
import ctypes
import ctypes.wintypes as wt
import json

from .config import DATA

SECRETS = DATA / "secrets.dpapi"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(b):
    buf = ctypes.create_string_buffer(b, len(b))
    return _Blob(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _call(fn, data):
    inp, _keep = _blob(data)
    out = _Blob()
    if not fn(ctypes.byref(inp), None, None, None, None, 0x1, ctypes.byref(out)):   # 0x1 = UI_FORBIDDEN
        raise OSError(ctypes.WinError())
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def protect(b: bytes) -> bytes:
    return _call(ctypes.windll.crypt32.CryptProtectData, b)


def unprotect(b: bytes) -> bytes:
    f = ctypes.windll.crypt32.CryptUnprotectData
    inp, _keep = _blob(b)
    out = _Blob()
    if not f(ctypes.byref(inp), None, None, None, None, 0x1, ctypes.byref(out)):
        raise OSError(ctypes.WinError())
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def load() -> dict:
    if not SECRETS.exists():
        return {}
    return json.loads(unprotect(SECRETS.read_bytes()).decode())


def save(d: dict):
    SECRETS.write_bytes(protect(json.dumps(d).encode()))


def set_secret(key, value):
    d = load()
    d[key] = value
    save(d)


def get_secret(key, default=None):
    return load().get(key, default)
