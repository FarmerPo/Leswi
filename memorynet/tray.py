"""Leswi's icon in the notification area (user 2026-11-19): closing the main window only hides it there; clicking the
icon opens the window again, and only 退出 in its menu ends Leswi. Plain Win32 through ctypes, no new dependency.

The icon lives on its own thread with its own hidden window and message loop. Its two callbacks run on that thread,
so they only leave a wish behind (web.main's watch acts on it on the Tk thread)."""
import ctypes
import json
import os
import threading
from ctypes import wintypes

WM_DESTROY, WM_CLOSE, WM_COMMAND, WM_NULL, WM_APP = 0x0002, 0x0010, 0x0111, 0x0000, 0x8000
WM_LBUTTONUP, WM_LBUTTONDBLCLK, WM_RBUTTONUP, WM_CONTEXTMENU = 0x0202, 0x0203, 0x0205, 0x007B
CALLBACK = WM_APP + 1
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 1, 2, 4, 0x10
NIIF_INFO, NIIF_NOSOUND, NIIF_RESPECT_QUIET_TIME = 1, 0x10, 0x80
NIN_BALLOONUSERCLICK = 0x0405
MF_STRING, MF_SEPARATOR = 0, 0x800
TPM_RIGHTBUTTON, TPM_RETURNCMD = 0x2, 0x100
IMAGE_ICON, LR_LOADFROMFILE, LR_DEFAULTSIZE = 1, 0x10, 0x40
OPEN, QUIT = 1, 2
MENU = ((OPEN, '打开 Leswi'), (None, None), (QUIT, '退出'))

LRESULT = wintypes.LPARAM
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class GUID(ctypes.Structure):
    _fields_ = [('Data1', wintypes.DWORD), ('Data2', wintypes.WORD), ('Data3', wintypes.WORD), ('Data4', ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [('cbSize', wintypes.DWORD), ('hWnd', wintypes.HWND), ('uID', wintypes.UINT), ('uFlags', wintypes.UINT),
                ('uCallbackMessage', wintypes.UINT), ('hIcon', wintypes.HICON), ('szTip', wintypes.WCHAR * 128),
                ('dwState', wintypes.DWORD), ('dwStateMask', wintypes.DWORD), ('szInfo', wintypes.WCHAR * 256),
                ('uVersion', wintypes.UINT), ('szInfoTitle', wintypes.WCHAR * 64), ('dwInfoFlags', wintypes.DWORD),
                ('guidItem', GUID), ('hBalloonIcon', wintypes.HICON)]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [('style', wintypes.UINT), ('lpfnWndProc', WNDPROC), ('cbClsExtra', ctypes.c_int),
                ('cbWndExtra', ctypes.c_int), ('hInstance', wintypes.HINSTANCE), ('hIcon', wintypes.HICON),
                ('hCursor', wintypes.HANDLE), ('hbrBackground', wintypes.HBRUSH), ('lpszMenuName', wintypes.LPCWSTR),
                ('lpszClassName', wintypes.LPCWSTR)]


def _api():
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    shell32 = ctypes.WinDLL('shell32', use_last_error=True)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    sig = {
        (user32, 'DefWindowProcW'): ([wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], LRESULT),
        (user32, 'RegisterClassW'): ([ctypes.POINTER(WNDCLASSW)], wintypes.ATOM),
        (user32, 'CreateWindowExW'): ([wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                       wintypes.HINSTANCE, wintypes.LPVOID], wintypes.HWND),
        (user32, 'DestroyWindow'): ([wintypes.HWND], wintypes.BOOL),
        (user32, 'PostMessageW'): ([wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], wintypes.BOOL),
        (user32, 'PostQuitMessage'): ([ctypes.c_int], None),
        (user32, 'GetMessageW'): ([ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT], wintypes.BOOL),
        (user32, 'TranslateMessage'): ([ctypes.POINTER(wintypes.MSG)], wintypes.BOOL),
        (user32, 'DispatchMessageW'): ([ctypes.POINTER(wintypes.MSG)], LRESULT),
        (user32, 'RegisterWindowMessageW'): ([wintypes.LPCWSTR], wintypes.UINT),
        (user32, 'LoadImageW'): ([wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                  wintypes.UINT], wintypes.HANDLE),
        (user32, 'LoadIconW'): ([wintypes.HINSTANCE, wintypes.LPVOID], wintypes.HICON),
        (user32, 'DestroyIcon'): ([wintypes.HICON], wintypes.BOOL),
        (user32, 'CreatePopupMenu'): ([], wintypes.HMENU),
        (user32, 'AppendMenuW'): ([wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR], wintypes.BOOL),
        (user32, 'TrackPopupMenu'): ([wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                      wintypes.HWND, wintypes.LPVOID], wintypes.BOOL),
        (user32, 'DestroyMenu'): ([wintypes.HMENU], wintypes.BOOL),
        (user32, 'GetCursorPos'): ([ctypes.POINTER(wintypes.POINT)], wintypes.BOOL),
        (user32, 'SetForegroundWindow'): ([wintypes.HWND], wintypes.BOOL),
        (shell32, 'Shell_NotifyIconW'): ([wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)], wintypes.BOOL),
        (kernel32, 'GetModuleHandleW'): ([wintypes.LPCWSTR], wintypes.HMODULE),
    }
    for (dll, name), (args, res) in sig.items():
        fn = getattr(dll, name)
        fn.argtypes, fn.restype = args, res
    return user32, shell32, kernel32


class Tray:
    """start() -> True once the icon is in the notification area; stop() takes it away. on_open / on_quit are called
    on the icon's own thread."""

    def __init__(self, icon_path, tip, on_open, on_quit):
        self.icon_path, self.tip, self.on_open, self.on_quit = str(icon_path), tip, on_open, on_quit
        self.hwnd = None
        self.shown = False
        self._ready = threading.Event()
        self._thread = None

    def start(self, timeout=5):
        if os.name != 'nt':
            return False
        self._thread = threading.Thread(target=self._run, name='tray', daemon=True)
        self._thread.start()
        self._ready.wait(timeout)
        return self.shown

    def stop(self):
        if self.hwnd:
            self.u.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            if self._thread is not None and self._thread is not threading.current_thread():
                self._thread.join(3)

    def _data(self):
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        data.hWnd, data.uID = self.hwnd, 1
        data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        data.uCallbackMessage, data.hIcon, data.szTip = CALLBACK, self.icon, self.tip[:127]
        return data

    def _add(self):
        self.shown = bool(self.s.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self._data())))

    def notify(self, title, body, *, sound):
        if not self.shown or not self.hwnd:
            return False
        data = self._data()
        data.uFlags = NIF_INFO
        # The Shell limits these fields in UTF-16 code units, including the terminator.
        data.szInfoTitle = title.encode('utf-16-le', 'replace')[:126].decode('utf-16-le', 'ignore')
        data.szInfo = body.encode('utf-16-le', 'replace')[:510].decode('utf-16-le', 'ignore')
        data.dwInfoFlags = NIIF_INFO | NIIF_RESPECT_QUIET_TIME | (0 if sound else NIIF_NOSOUND)
        return bool(self.s.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(data)))

    def _menu(self):
        menu = self.u.CreatePopupMenu()
        for cmd, text in MENU:
            self.u.AppendMenuW(menu, MF_SEPARATOR if cmd is None else MF_STRING, cmd or 0, text)
        at = wintypes.POINT()
        self.u.GetCursorPos(ctypes.byref(at))
        self.u.SetForegroundWindow(self.hwnd)  # or the menu does not close when clicking elsewhere
        cmd = self.u.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD, at.x, at.y, 0, self.hwnd, None)
        self.u.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        self.u.DestroyMenu(menu)
        return cmd

    def _call(self, fn):
        try:
            fn()
        except Exception:
            pass  # a wish that could not be left must not take the icon's message loop down

    def _proc(self, hwnd, msg, wparam, lparam):
        if msg == CALLBACK:
            event = lparam & 0xFFFF
            if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK, NIN_BALLOONUSERCLICK):
                self._call(self.on_open)
            elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                cmd = self._menu()
                if cmd == OPEN:
                    self._call(self.on_open)
                elif cmd == QUIT:
                    self._call(self.on_quit)
            return 0
        if msg == self.taskbar_created and self.taskbar_created:  # Explorer restarted: the icon must be added again
            self._add()
            return 0
        if msg == WM_CLOSE:
            self.s.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._data()))
            self.shown = False
            self.u.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            self.u.PostQuitMessage(0)
            return 0
        return self.u.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _run(self):
        try:
            self.u, self.s, k = _api()
            instance = k.GetModuleHandleW(None)
            self._wndproc = WNDPROC(self._proc)  # kept on self: ctypes must not free it while the window lives
            cls = WNDCLASSW(lpfnWndProc=self._wndproc, hInstance=instance, lpszClassName='LeswiTray')
            self.u.RegisterClassW(ctypes.byref(cls))  # 0 when already registered by an earlier Tray: still usable
            self.taskbar_created = self.u.RegisterWindowMessageW('TaskbarCreated')
            self.hwnd = self.u.CreateWindowExW(0, 'LeswiTray', 'Leswi tray', 0, 0, 0, 0, 0, None, None, instance, None)
            if not self.hwnd:
                return
            self.icon = (self.u.LoadImageW(None, self.icon_path, IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE)
                         or self.u.LoadIconW(None, ctypes.c_void_p(32512)))  # IDI_APPLICATION when the file is missing
            self._add()
        finally:
            self._ready.set()
        msg = wintypes.MSG()
        while self.u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            self.u.TranslateMessage(ctypes.byref(msg))
            self.u.DispatchMessageW(ctypes.byref(msg))
        self.hwnd = None


def after_close(app, why, shown):
    """A gone window hides Leswi in the tray, where it goes on (user 2026-11-19); it ends only for an upgrade, after an
    import (that space is already closed and must be opened again), or when there is no tray icon to come back by."""
    return 'quit' if why in ('升级', '重新打开') or app.imported or not shown else 'tray'


class Keeper:
    """web.main's side of the tray: the icon, the windows it opened, and what a closed window means."""
    OPENING = 15  # seconds a just-started window is waited for before another click may start one

    def __init__(self, icon_path, open_window, focus_window, note):
        self.open_window, self.focus_window, self.note = open_window, focus_window, note
        self.wishes = set()  # left by the icon's thread, acted on in step() on the Tk thread
        self.tray = Tray(icon_path, 'Leswi', lambda: self.wishes.add('open'), lambda: self.wishes.add('quit'))
        self.shown = self.tray.start()
        self.windows, self.reopened = [], -self.OPENING

    def step(self, app, now, why, url):
        """Once a second. -> True when Leswi should end now."""
        if 'open' in self.wishes:
            self.wishes.discard('open')
            # one window only: an open one comes to the front; one just started is not started twice
            if not self.focus_window() and now - self.reopened > self.OPENING:
                self.reopened = now
                self.windows.append(self.open_window(url))
        if 'quit' in self.wishes:
            self.note('关闭：在托盘里点了退出')
            return True
        if why and after_close(app, why, self.shown) == 'tray':
            self.note('收进托盘：' + why)
            app.in_tray, app.bye_at = True, None
            return False
        if why:
            self.note('关闭：' + why)
        return bool(why)

    def closing(self, lock):
        """Leswi is only saving and closing from here on: no icon, and window.json no longer says tray, so the
        launcher waits for it rather than opening it."""
        self.tray.stop()
        try:
            lock.write_text(json.dumps({k: v for k, v in json.loads(lock.read_text(encoding='utf-8')).items()
                                        if k != 'tray'}), encoding='utf-8')
        except (OSError, ValueError):
            pass

    def close_windows(self):
        for window in self.windows:
            if window and window.poll() is None:
                window.terminate()
