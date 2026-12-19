"""Full pixel decoding checks, separate from DAT framing and original preservation.

Windows WIC CopyPixels forces decoding, on EVERY frame, in bounded row strips.
The standalone worker returns only an exit code; no pixels, paths or text are
logged and no rendered copy replaces an original. Not an image analysis model.
"""
import ctypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid


class ImageError(ValueError):
    pass


class GUID(ctypes.Structure):
    _fields_ = [('data', ctypes.c_ubyte * 16)]

    def __init__(self, text):
        super().__init__((ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le))


def _method(obj, slot, restype, *types):
    table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *types)(table[slot])


def _call(obj, slot, types=(), values=()):
    result = _method(obj, slot, ctypes.c_long, *types)(obj, *values)
    if result < 0:
        raise ImageError('image_decode_failed')


def _release(obj):
    if obj:
        _method(obj, 2, ctypes.c_ulong)(obj)


def _decode_pixels(path, *, max_pixels=32_000_000, max_total_pixels=64_000_000, max_frames=256):
    """Worker-only: COM pointers and native decoder never live in the app process."""
    if __package__:
        from . import media_image_format as framing
    else:
        # Isolated script mode intentionally has no project CWD on sys.path.
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import media_image_format as framing
    try:
        path = Path(path)
        if not 0 < path.stat().st_size <= 128 << 20:
            raise ImageError('image_decode_limit')
        framing.check(path.read_bytes())
    except framing.StructureError as exc:
        raise ImageError(str(exc)) from None
    from ctypes import wintypes as w
    ptr = ctypes.c_void_p
    ole = ctypes.WinDLL('ole32')
    ole.CoInitializeEx.argtypes = [ptr, w.DWORD]
    ole.CoInitializeEx.restype = ctypes.c_long
    ole.CoUninitialize.argtypes = []
    ole.CoCreateInstance.argtypes = [ctypes.POINTER(GUID), ptr, w.DWORD, ctypes.POINTER(GUID), ctypes.POINTER(ptr)]
    ole.CoCreateInstance.restype = ctypes.c_long
    if ole.CoInitializeEx(None, 0) < 0:
        raise ImageError('image_decoder_unavailable')
    factory, decoder = ptr(), ptr()
    try:
        if ole.CoCreateInstance(ctypes.byref(GUID('cacaf262-9370-4615-a13b-9f5539da4c0a')), None, 1,
                                ctypes.byref(GUID('ec5ec8a9-c395-4314-9c77-54d7a935ff70')), ctypes.byref(factory)) < 0:
            raise ImageError('image_decoder_unavailable')
        result = _method(factory, 3, ctypes.c_long, w.LPCWSTR, ptr, w.DWORD, w.UINT, ctypes.POINTER(ptr))(
            factory, str(path), None, 0x80000000, 0, ctypes.byref(decoder))
        if result < 0:
            # WINCODEC_ERR_COMPONENTNOTFOUND is a missing installed codec, not success.
            raise ImageError('image_decoder_unavailable' if result & 0xffffffff == 0x88982f50 else 'image_decode_failed')
        count = w.UINT()
        _call(decoder, 12, (ctypes.POINTER(w.UINT),), (ctypes.byref(count),))
        if not 0 < count.value <= max_frames:
            raise ImageError('image_decode_limit')
        total = 0
        for index in range(count.value):
            frame, converter = ptr(), ptr()
            try:
                _call(decoder, 13, (w.UINT, ctypes.POINTER(ptr)), (index, ctypes.byref(frame)))
                width, height = w.UINT(), w.UINT()
                _call(frame, 3, (ctypes.POINTER(w.UINT), ctypes.POINTER(w.UINT)), (ctypes.byref(width), ctypes.byref(height)))
                pixels = width.value * height.value
                total += pixels
                if not 0 < pixels <= max_pixels or total > max_total_pixels:
                    raise ImageError('image_decode_limit')
                _call(factory, 10, (ctypes.POINTER(ptr),), (ctypes.byref(converter),))
                bgra = GUID('6fddc324-4e03-4bfe-b185-3d77768dc90f')
                _call(converter, 8, (ptr, ctypes.POINTER(GUID), w.UINT, ptr, ctypes.c_double, w.UINT),
                      (frame, ctypes.byref(bgra), 0, None, 0.0, 0))
                stride = width.value * 4
                # Limit each transfer to 1 MiB; WIC may allocate internal buffers,
                # which the worker's OS job memory limit also constrains.
                rows = max(1, min(height.value, (1 << 20) // stride))
                buffer = ctypes.create_string_buffer(stride * rows)
                for y in range(0, height.value, rows):
                    h = min(rows, height.value - y)
                    rect = (ctypes.c_int * 4)(0, y, width.value, h)
                    _call(converter, 7, (ptr, w.UINT, w.UINT, ptr),
                          (rect, stride, stride * h, buffer))
            finally:
                _release(converter)
                _release(frame)
    finally:
        _release(decoder)
        _release(factory)
        ole.CoUninitialize()


def validate_image(data, *, scratch_root, timeout=15):
    """Return only after full decoding. Never silently fall back to magic bytes."""
    if os.name != 'nt':
        raise ImageError('image_decoder_unavailable')
    if not isinstance(data, bytes) or not 0 < len(data) <= 128 << 20:
        raise ImageError('image_decode_limit')
    from .media_process import CodecProcess
    try:
        with tempfile.TemporaryDirectory(prefix='image-check-', dir=scratch_root) as work:
            source = Path(work) / 'original.bin'
            source.write_bytes(data)
            with CodecProcess([sys.executable, '-B', '-I', str(Path(__file__).resolve()), str(source)],
                              cwd=work, cpu_seconds=10) as process:
                try:
                    code = process.wait(timeout)
                except subprocess.TimeoutExpired:
                    raise ImageError('image_decode_timeout') from None
                if code:
                    raise ImageError({2: 'image_decode_failed', 3: 'image_decoder_unavailable',
                                      4: 'image_decode_limit'}.get(code, 'image_decode_failed'))
    except OSError:
        raise ImageError('image_decoder_unavailable') from None


if __name__ == '__main__':
    try:
        if len(sys.argv) != 2:
            sys.exit(2)
        _decode_pixels(sys.argv[1])
    except ImageError as error:
        sys.exit({'image_decode_failed': 2, 'image_decoder_unavailable': 3, 'image_decode_limit': 4}.get(str(error), 2))
    except Exception:
        sys.exit(2)
