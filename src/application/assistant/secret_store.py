# -*- coding: utf-8 -*-
"""助手密钥的落盘保护。

设置页允许用户输入 API key（不再要求环境变量），但明文**绝不**写进
``assistant.json``：

- Windows（本产品的发布平台）：用系统 DPAPI（``CryptProtectData``）按当前
  用户加密，密文只有同一 Windows 用户能解；进程退出后仍可用。
- 其它平台（开发 / CI）：没有等价的系统能力，回落到 base64 "明文封装"，
  并在 ``scheme`` 里如实标记 ``plain-base64``；设置页会据此显示一条警告。
  这不是加密，只是避免肉眼直接看到 — 绝不把它描述成加密。

无论哪种方案，日志 / HTTP 响应 / ``repr`` 里都只有"有 / 无"。
"""

from __future__ import annotations

import base64
import ctypes
import os
import sys
from ctypes import wintypes

__all__ = [
    "SecretProtector",
    "WindowsDPAPIProtector",
    "PlaintextProtector",
    "default_protector",
]


class SecretProtector:
    scheme: str = "none"

    def seal(self, plaintext: str) -> str:
        raise NotImplementedError

    def unseal(self, token: str) -> str:
        raise NotImplementedError


class _BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _blob(data: bytes):
    buffer = ctypes.create_string_buffer(data, len(data))
    return _BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer


def _take(blob: _BLOB) -> bytes:
    try:
        return ctypes.string_at(blob.pbData, blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob.pbData)


class WindowsDPAPIProtector(SecretProtector):
    """Windows 当前用户作用域的 DPAPI（无需任何第三方依赖）。"""

    scheme = "dpapi"

    def __init__(self) -> None:
        crypt32 = ctypes.windll.crypt32
        crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(_BLOB),
            wintypes.LPCWSTR,
            ctypes.POINTER(_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_BLOB),
        ]
        crypt32.CryptProtectData.restype = wintypes.BOOL
        crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_BLOB),
            ctypes.POINTER(wintypes.LPWSTR),
            ctypes.POINTER(_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_BLOB),
        ]
        crypt32.CryptUnprotectData.restype = wintypes.BOOL
        self._crypt32 = crypt32

    def seal(self, plaintext: str) -> str:
        data = str(plaintext).encode("utf-8")
        blob_in, _buffer = _blob(data)
        blob_out = _BLOB()
        ok = self._crypt32.CryptProtectData(
            ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
        )
        if not ok:
            raise OSError("CryptProtectData failed")
        return base64.b64encode(_take(blob_out)).decode("ascii")

    def unseal(self, token: str) -> str:
        if not token:
            return ""
        data = base64.b64decode(token.encode("ascii"))
        blob_in, _buffer = _blob(data)
        blob_out = _BLOB()
        ok = self._crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
        )
        if not ok:
            raise OSError("CryptUnprotectData failed")
        return _take(blob_out).decode("utf-8")


class PlaintextProtector(SecretProtector):
    """无系统加密能力时的回落（如实标记，不冒充加密）。"""

    scheme = "plain-base64"

    def seal(self, plaintext: str) -> str:
        return base64.b64encode(str(plaintext).encode("utf-8")).decode("ascii")

    def unseal(self, token: str) -> str:
        if not token:
            return ""
        return base64.b64decode(token.encode("ascii")).decode("utf-8")


def default_protector() -> SecretProtector:
    if os.name == "nt":
        try:
            return WindowsDPAPIProtector()
        except Exception:  # noqa: BLE001 - 极端环境（无 crypt32）回落明文封装
            return PlaintextProtector()
    _ = sys.platform
    return PlaintextProtector()
