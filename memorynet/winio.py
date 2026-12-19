"""Windows clipboard images and file drag-and-drop, through ctypes only.
(The old app downloaded Pillow and tkinterdnd2 at run time for this; here nothing is downloaded.)"""
import ctypes
import os
from ctypes import wintypes

CF_DIB, CF_UNICODETEXT, CF_HDROP = 8, 13, 15
WM_DROPFILES = 0x0233
GWLP_WNDPROC = -4

if os.name == 'nt':
    user32, shell32, kernel32 = ctypes.windll.user32, ctypes.windll.shell32, ctypes.windll.kernel32
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    user32.CallWindowProcW.restype = LRESULT
    user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    shell32.DragQueryFileW.restype = wintypes.UINT
    shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
    shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
    shell32.DragFinish.argtypes = [wintypes.HANDLE]


def _drop_paths(handle):
    count = shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0)
    paths = []
    for i in range(count):
        length = shell32.DragQueryFileW(handle, i, None, 0) + 1
        buf = ctypes.create_unicode_buffer(length)
        shell32.DragQueryFileW(handle, i, buf, length)
        paths.append(buf.value)
    return paths


def _global_bytes(handle):
    pointer = kernel32.GlobalLock(handle)
    if not pointer:
        return None
    try:
        return ctypes.string_at(pointer, kernel32.GlobalSize(handle))
    finally:
        kernel32.GlobalUnlock(handle)


def clipboard():
    """What is on the clipboard that can be attached: ('files', [paths]), ('png', bytes), ('dib', bytes) or None.
    Text is left to Tk's own paste."""
    if os.name != 'nt' or not user32.OpenClipboard(None):
        return None
    try:
        if user32.IsClipboardFormatAvailable(CF_HDROP):
            handle = user32.GetClipboardData(CF_HDROP)
            return ('files', _drop_paths(handle)) if handle else None
        if user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return None  # text copied from Word or a browser also carries a picture of it: paste the text
        png = user32.RegisterClipboardFormatW('PNG')  # browsers and many apps also offer real PNG bytes
        if png and user32.IsClipboardFormatAvailable(png):
            handle = user32.GetClipboardData(png)
            data = _global_bytes(handle) if handle else None
            if data:
                return 'png', data
        if user32.IsClipboardFormatAvailable(CF_DIB):
            handle = user32.GetClipboardData(CF_DIB)
            data = _global_bytes(handle) if handle else None
            if data:
                return 'dib', data
        return None
    finally:
        user32.CloseClipboard()


class FileDrop:
    """Accept files dropped from Explorer anywhere on a Tk window (WM_DROPFILES on its frame window)."""
    def __init__(self, root, callback):
        self.callback = callback
        self.hwnd = int(root.wm_frame(), 16)
        self._proc = WNDPROC(self._handle)  # kept alive for as long as the window
        self._old = user32.SetWindowLongPtrW(self.hwnd, GWLP_WNDPROC, ctypes.cast(self._proc, ctypes.c_void_p))
        shell32.DragAcceptFiles(self.hwnd, True)

    def _handle(self, hwnd, msg, wparam, lparam):
        if msg == WM_DROPFILES:
            try:
                paths = _drop_paths(wparam)
            finally:
                shell32.DragFinish(wparam)
            try:
                self.callback(paths)
            except Exception:
                pass  # never let an error escape into the window procedure
            return 0
        return user32.CallWindowProcW(self._old, hwnd, msg, wparam, lparam)


def enable_drop(root, callback):
    if os.name != 'nt':
        return None
    try:
        return FileDrop(root, callback)
    except Exception:
        return None  # dropping is a convenience; the attach button still works
