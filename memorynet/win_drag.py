"""A Windows-owned drag grip over the file card in the Edge app window."""
import contextlib
import ctypes
import time
from ctypes import wintypes as w
from uuid import UUID

from .desktop_window import is_app_frame
from .winio import user32, shell32, WNDPROC, GWLP_WNDPROC

ole32 = ctypes.WinDLL('ole32')
user32.GetForegroundWindow.restype = w.HWND
user32.GetAncestor.argtypes = [w.HWND, w.UINT]
user32.GetAncestor.restype = w.HWND
user32.WindowFromPoint.argtypes = [w.POINT]
user32.WindowFromPoint.restype = w.HWND
user32.GetCursorPos.argtypes = [ctypes.POINTER(w.POINT)]
user32.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
user32.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
user32.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, ctypes.c_void_p]
user32.CreateWindowExW.restype = w.HWND
user32.SetWindowPos.argtypes = [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.UINT]
user32.DestroyWindow.argtypes = [w.HWND]
user32.DragDetect.argtypes = [w.HWND, w.POINT]
ole32.OleInitialize.argtypes = [ctypes.c_void_p]
ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
shell32.SHParseDisplayName.argtypes = [w.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), w.DWORD, ctypes.c_void_p]
shell32.ILFindLastID.argtypes = [ctypes.c_void_p]
shell32.ILFindLastID.restype = ctypes.c_void_p
shell32.SHCreateDataObject.argtypes = [ctypes.c_void_p, w.UINT, ctypes.POINTER(ctypes.c_void_p),
                                      ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
shell32.SHDoDragDrop.argtypes = [w.HWND, ctypes.c_void_p, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]


@contextlib.contextmanager
def _physical_pixels():
    previous = user32.SetThreadDpiAwarenessContext(-4)  # PER_MONITOR_AWARE_V2
    try:
        yield
    finally:
        if previous:
            user32.SetThreadDpiAwarenessContext(previous)


def _window_rect(hwnd):
    box = w.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(box)):
        return None
    return box.left, box.top, box.right, box.bottom


def _contains(box, at):
    return box[0] <= at.x < box[2] and box[1] <= at.y < box[3]


def grip_position(geometry):
    """Anchor the grip to the browser pointer without mixing CSS and Windows screen origins."""
    if not 0 <= time.time() * 1000 - int(geometry['at']) <= 250:
        return None
    dx, dy, width, height = (int(geometry[key]) for key in ('dx', 'dy', 'width', 'height'))
    if not (0 <= dx < width <= 192 and 0 <= dy < height <= 128):
        return None
    with _physical_pixels():
        hwnd = user32.GetForegroundWindow()
        at = w.POINT()
        if not hwnd or not user32.GetCursorPos(ctypes.byref(at)):
            return None
        if user32.GetAncestor(user32.WindowFromPoint(at), 2) != hwnd:  # GA_ROOT
            return None
        title = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, title, len(title))
        if not title.value.startswith('Leswi') or not is_app_frame(user32, hwnd):
            return None
        left, top = at.x - dx, at.y - dy
        owner = _window_rect(hwnd)
        if not owner or not (owner[0] <= left and owner[1] <= top
                             and left + width <= owner[2] and top + height <= owner[3]):
            return None
    return hwnd, owner, (left, top, left + width, top + height)


def _check(result):
    if result < 0:
        raise ctypes.WinError(result)


def _drag(hwnd, path):
    # Shell supplies CF_HDROP for the already-written file, independently of Edge and the clipboard.
    folder, item, data = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    iid = ctypes.create_string_buffer(UUID('0000010e-0000-0000-c000-000000000046').bytes_le)
    _check(ole32.OleInitialize(None))
    try:
        _check(shell32.SHParseDisplayName(str(path.parent), None, ctypes.byref(folder), 0, None))
        _check(shell32.SHParseDisplayName(str(path), None, ctypes.byref(item), 0, None))
        child = ctypes.c_void_p(shell32.ILFindLastID(item))
        _check(shell32.SHCreateDataObject(folder, 1, ctypes.byref(child), None, iid, ctypes.byref(data)))
        effect = w.DWORD()
        _check(shell32.SHDoDragDrop(hwnd, data, None, 1, ctypes.byref(effect)))  # DROPEFFECT_COPY
    finally:
        if data:
            vtable = ctypes.cast(data, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
            ctypes.WINFUNCTYPE(w.ULONG, ctypes.c_void_p)(vtable[2])(data)  # IUnknown::Release
        ole32.CoTaskMemFree(item)
        ole32.CoTaskMemFree(folder)
        ole32.OleUninitialize()


class FileDragGrip:
    """A small Windows control that receives the real button-down before beginning the drag."""
    def __init__(self, root, on_error):
        self.root, self.on_error = root, on_error
        self.hwnd = None
        self.busy = False
        self.generation = 0
        self.proc = WNDPROC(self._message)

    def show(self, position, path):
        if self.busy or not position:
            return False
        self.close()
        self.owner, self.owner_rect, self.box = position
        self.path = path
        left, top, right, bottom = self.box
        with _physical_pixels():
            if not self._still_here() or user32.GetAsyncKeyState(1) & 0x8000 or user32.GetAsyncKeyState(2) & 0x8000:
                return False
            hwnd = user32.CreateWindowExW(0x80, 'BUTTON', '拖出', 0x80000000, left, top, right - left,
                                          bottom - top, None, None, None, None)  # WS_EX_TOOLWINDOW, WS_POPUP
            if not hwnd:
                return False
            self.hwnd = hwnd
            self.old = user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(self.proc, ctypes.c_void_p))
            if not self.old or not user32.SetWindowPos(hwnd, -1, left, top, right - left, bottom - top, 0x50):
                self.close()
                return False
        self.deadline = time.monotonic() + 8
        generation = self.generation
        self.root.after(35, self._watch, generation)
        return True

    def _still_here(self):
        at = w.POINT()
        return (user32.GetForegroundWindow() in (self.owner, self.hwnd)
                and _window_rect(self.owner) == self.owner_rect
                and user32.GetCursorPos(ctypes.byref(at)) and _contains(self.box, at))

    def _watch(self, generation):
        if generation != self.generation or not self.hwnd or self.busy:
            return
        with _physical_pixels():
            if not self._still_here() or time.monotonic() >= self.deadline:
                self.close()
                return
        self.root.after(35, self._watch, generation)

    def close(self):
        if not self.busy and self.hwnd:
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None
            self.generation += 1

    def _message(self, hwnd, msg, wp, lp):
        if msg == 0x21:  # WM_MOUSEACTIVATE
            if user32.GetForegroundWindow() != self.owner or (lp >> 16) & 0xffff != 0x201:
                return 4  # MA_NOACTIVATEANDEAT
            return 1  # MA_ACTIVATE: the grip is foreground before Windows delivers the press.
        if msg == 0x201 and not self.busy:  # WM_LBUTTONDOWN on our own native control
            self.busy = True
            try:
                with _physical_pixels():
                    at = w.POINT()
                    if user32.GetCursorPos(ctypes.byref(at)) and user32.DragDetect(hwnd, at):
                        _drag(hwnd, self.path)
            except OSError as exc:
                self.on_error(exc)
            finally:
                self.busy = False
                generation = self.generation
                self.root.after_idle(lambda: self.close() if self.generation == generation else None)
            return 0
        return user32.CallWindowProcW(self.old, hwnd, msg, wp, lp)
