"""Identify and operate the native desktop frame and the Edge fallback window."""
import ctypes
from ctypes import wintypes
import os
import time

from .paths import WINDOW_TITLE

FRAME_PROPERTY = 'Leswi.WebView2.Frame'


class _PowerStatus(ctypes.Structure):
    _fields_ = [('ACLineStatus', ctypes.c_ubyte), ('BatteryFlag', ctypes.c_ubyte),
                ('BatteryLifePercent', ctypes.c_ubyte), ('SystemStatusFlag', ctypes.c_ubyte),
                ('BatteryLifeTime', wintypes.DWORD), ('BatteryFullLifeTime', wintypes.DWORD)]


def _work_running(app):
    # Snapshot only: never wait for a worker's lock on the window thread. A space hold
    # can be a relay waiting for the user's verdict, not a running member.
    download = getattr(getattr(app, 'embed_download', None), 'thread', None)
    return bool(app.drawing or getattr(getattr(app, 'chat_imports', None), 'active', None)
                or (download and download.is_alive())
                or any(r.busy or r.building or r.draw_queue or r.release_pending for r in app.rooms()))


class WorkSleepGuard:
    """The desktop timer owns both ends of one thread-local, system-only power request."""
    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 1

    def __init__(self, log):
        self.log = log
        self.held = self.warned = False
        self.kernel = None
        if os.name == 'nt':
            try:
                kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                kernel.GetSystemPowerStatus.argtypes = [ctypes.POINTER(_PowerStatus)]
                kernel.GetSystemPowerStatus.restype = wintypes.BOOL
                kernel.SetThreadExecutionState.argtypes = [wintypes.DWORD]
                kernel.SetThreadExecutionState.restype = wintypes.DWORD
                self.kernel = kernel
            except (OSError, AttributeError) as exc:
                log(f'防止自动睡眠不可用：{exc}')

    def update(self, app):
        if self.kernel is None:
            return
        want = False
        try:
            if app.keep_awake_ac and _work_running(app):
                status = _PowerStatus()
                if not self.kernel.GetSystemPowerStatus(ctypes.byref(status)):
                    raise ctypes.WinError(ctypes.get_last_error())
                want = status.ACLineStatus == 1  # Unknown power source must not drain a battery.
        except Exception as exc:
            self._warn(exc)
        self._set(want)

    def _warn(self, exc):
        if not self.warned:
            self.warned = True
            self.log(f'更新自动睡眠状态失败：{exc}')

    def _set(self, want):
        if self.held == want:
            return
        flags = self.ES_CONTINUOUS | (self.ES_SYSTEM_REQUIRED if want else 0)
        try:
            if not self.kernel.SetThreadExecutionState(flags):
                raise OSError('SetThreadExecutionState')
        except (OSError, ctypes.ArgumentError) as exc:
            self._warn(exc)
            return  # Retry on the next tick, including a failed release.
        self.held = want
        self.warned = False

    def close(self):
        self._set(False)


def is_app_frame(user32, hwnd):
    user32.GetPropW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
    user32.GetPropW.restype = wintypes.HANDLE
    if user32.GetPropW(hwnd, FRAME_PROPERTY):
        return True
    cls = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW(hwnd, cls, len(cls))
    return cls.value == 'Chrome_WidgetWin_1'


def window_attention(title, mode='alert'):
    """Flash the exact app window without activating it; only an explicit click may focus it."""
    if os.name != 'nt':
        return {'away': True, 'flashed': False}
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback, wintypes.LPARAM]
    found = []

    @callback
    def each(hwnd, _):
        caption = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, caption, len(caption))
        if caption.value == title and is_app_frame(user32, hwnd) and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True
    user32.EnumWindows(each, 0)
    foreground = user32.GetForegroundWindow()
    # Multiple matching captions must not flash a foreground window or steal its focus.
    away = foreground not in found
    if mode == 'focus':
        if found:
            user32.ShowWindow(found[0], 9 if user32.IsIconic(found[0]) else 5)
            user32.SetForegroundWindow(found[0])
        return {'focused': bool(found)}

    class FLASHWINFO(ctypes.Structure):
        _fields_ = [('cbSize', wintypes.UINT), ('hwnd', wintypes.HWND), ('dwFlags', wintypes.DWORD),
                    ('uCount', wintypes.UINT), ('dwTimeout', wintypes.DWORD)]
    user32.FlashWindowEx.argtypes = [ctypes.POINTER(FLASHWINFO)]
    user32.FlashWindowEx.restype = wintypes.BOOL
    flashing = mode == 'alert' and away
    for hwnd in found:
        # FLASHW_TRAY | FLASHW_TIMERNOFG, until the user returns. FLASHW_STOP on focus.
        info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 0xE if flashing else 0, 3, 0)
        user32.FlashWindowEx(ctypes.byref(info))
    return {'away': away, 'flashed': flashing and bool(found)}


def attention(app, body):
    mode = body.get('mode', 'alert')
    if mode not in ('alert', 'seen', 'focus'):
        raise ValueError('没有这种提醒操作。')
    title = body.get('title', '')
    if (not isinstance(title, str) or len(title) > 160
            or not (title == WINDOW_TITLE or title.startswith(WINDOW_TITLE + ' · '))):
        raise ValueError('不是 Leswi 窗口。')
    with app.attention_lock:
        if mode == 'alert':
            now = time.monotonic()
            if now - getattr(app, '_attention_at', -10) < 2:
                return {'away': False, 'throttled': True}
            app._attention_at = now
        prefs = app.attention_settings()
        result = window_attention(title, mode)
        notice = body.get('notice')
        if (mode == 'alert' and result.get('away') and prefs['popup'] and app.notification_tray
                and isinstance(notice, dict)):
            headline, message = notice.get('title'), notice.get('body')
            if isinstance(headline, str) and headline and isinstance(message, str) and message:
                result['native'] = app.notification_tray.notify(headline, message, sound=prefs['sound'])
        return dict(result, popup=prefs['popup'], sound=prefs['sound'])


def focus_window(prefix=WINDOW_TITLE):
    """Bring an open Leswi window (or the one whose title starts with prefix) to the front; True if there was one."""
    if os.name != 'nt':
        return False
    import ctypes
    from ctypes import wintypes
    user32, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, buf, 256)
        if (buf.value == prefix or buf.value.startswith(prefix + ' · ')) and is_app_frame(user32, hwnd) and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True
    user32.EnumWindows(each, 0)
    for hwnd in found[:1]:
        user32.ShowWindow(hwnd, 9 if user32.IsIconic(hwnd) else 5)  # SW_RESTORE when minimized, else SW_SHOW (keeps maximized)
        user32.SetForegroundWindow(hwnd)
    return bool(found)


