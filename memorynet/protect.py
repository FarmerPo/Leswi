"""At-rest protection.

Windows DPAPI binds encrypted bytes to the current Windows user: a copied file cannot be
opened by another account or on another machine. Limitation (documented, not hidden):
any program already running as this same user can also ask DPAPI to decrypt.

Since 2026-10-29 (user decision) credentials are sealed this way (API keys, logins: default_protector()).
The net, original messages, chat attachments and the list of spaces are written as they are
(data_protector()): the encryption kept out nothing an AI working inside Leswi could not read anyway, got in the
members' way, and was a trap besides: reinstalling Windows or changing the account would have locked every
message for good. What was sealed before still opens (it starts with MAGIC) and is converted once (net.py).
An encryption choice comes back in the release version.
"""
import ctypes
import os
import zlib

MAGIC = b'MNP1'
_ENTROPY = b'MemoryNet container v1'


class Protector:
    """Interface: turn plaintext bytes into an opaque blob and back."""
    def seal(self, data: bytes) -> bytes: raise NotImplementedError
    def open(self, blob: bytes) -> bytes: raise NotImplementedError


if os.name == 'nt':
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _UI_FORBIDDEN = 0x1

    def _blob(data):
        buf = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _call(fn, data, *middle):
        source, keep = _blob(data)
        entropy, keep2 = _blob(_ENTROPY)
        out = _Blob()
        if not fn(ctypes.byref(source), *middle, ctypes.byref(entropy), None, None, _UI_FORBIDDEN, ctypes.byref(out)):
            raise PermissionError('DPAPI 拒绝处理该数据：文件可能来自其他 Windows 用户、其他电脑，或已损坏。')
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))

    class DPAPIProtector(Protector):
        def seal(self, data):
            return MAGIC + _call(_crypt32.CryptProtectData, zlib.compress(data, 6), None)

        def open(self, blob):
            if not blob.startswith(MAGIC):
                raise ValueError('不是记忆网容器数据。')
            return zlib.decompress(_call(_crypt32.CryptUnprotectData, blob[len(MAGIC):], None))


def default_protector() -> Protector:
    """Sealed to this Windows account."""
    if os.name != 'nt':
        raise RuntimeError('第一阶段的容器加密只实现了 Windows DPAPI。')
    return DPAPIProtector()


def sealed(blob) -> bool:
    return bytes(blob[:len(MAGIC)]) == MAGIC


class OpenProtector(Protector):
    """For the user's own data: written as it is; what was sealed before still opens."""
    def seal(self, data):
        return bytes(data)

    def open(self, blob):
        return default_protector().open(blob) if sealed(blob) else bytes(blob)


def data_protector() -> Protector:
    return OpenProtector()
