"""Native Windows window with a system-installed WebView2 loader."""
import ctypes as c
from ctypes import wintypes as w
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen
import uuid

from .desktop_window import FRAME_PROPERTY
from .paths import ORDINARY, WINDOW_TITLE

P = c.c_void_p
HRESULT = c.c_long
WIN = c.WINFUNCTYPE
PERMISSION_NOTIFICATIONS, PERMISSION_ALLOW = 4, 1
SLOTS = {
    'CreateController': 3, 'SetVisible': 4, 'SetBounds': 6, 'OnNavigation': 7, 'CancelNavigation': 8,
    'NotifyPosition': 23, 'Close': 24, 'GetWebView': 25, 'Navigate': 5,
    'ExecuteScript': 29, 'OnMessage': 34, 'Source': 3, 'MessageAsJson': 4,
    'OnPermission': 23, 'PermissionKind': 4, 'PermissionFromClick': 5, 'SetPermissionState': 7,
    'Profile': 105, 'SetProfilePermissionState': 15,
}
IIDS = {
    'environment': '4e8a3389-c9d8-4bd2-b6b5-124fee6cc14d',
    'controller': '6c4819f3-c9b7-4260-8127-c9f5bde7f68c',
    'navigation': '9adbe429-f36d-432b-9ddc-f8881fbd76e3',
    'message': '57213f19-00e6-49fa-8e07-898ea01ecbd2',
    'script': '49511172-cc67-4bca-9923-137112f4c4cc',
    'permission': '15e1c6a3-c72a-4df3-91d7-d097fbec6bfd',
    'view_with_profile': 'f75f09a8-667e-4983-88d6-c8773f315e84',  # ICoreWebView2_13
    'profile_with_permissions': '8f4ae680-192e-4ec8-833a-21cfadaef628',  # ICoreWebView2Profile4
    'profile_permission_set': 'fc77fb30-9c9e-4076-b8c7-7644a703ca1b',
}
ole = c.windll.ole32
ole.CoTaskMemFree.argtypes = [P]
user32 = c.windll.user32
user32.SetPropW.argtypes = [w.HWND, w.LPCWSTR, w.HANDLE]
user32.RemovePropW.argtypes = [w.HWND, w.LPCWSTR]
user32.RemovePropW.restype = w.HANDLE
user32.GetClientRect.argtypes = [w.HWND, c.POINTER(w.RECT)]
dwm = c.windll.dwmapi
dwm.DwmSetWindowAttribute.argtypes = [w.HWND, w.DWORD, P, w.DWORD]


def check(result):
    if result < 0:
        raise OSError(f'Windows HRESULT 0x{result & 0xffffffff:08x}')


def method(obj, name, kinds=(), result=HRESULT):
    vtable = c.cast(obj, c.POINTER(c.POINTER(P))).contents
    return WIN(result, P, *kinds)(vtable[SLOTS[name]])


def call(obj, name, kinds=(), *args):
    check(method(obj, name, kinds)(obj, *args))


def ref(obj, slot):
    vtable = c.cast(obj, c.POINTER(c.POINTER(P))).contents
    return WIN(c.c_ulong, P)(vtable[slot])(obj)


def get_text(obj, name):
    value = P()
    call(obj, name, (c.POINTER(P),), c.byref(value))
    try:
        return c.wstring_at(value) if value else ''
    finally:
        ole.CoTaskMemFree(value)


def query_interface(obj, kind):
    iid = (c.c_byte * 16).from_buffer_copy(uuid.UUID(IIDS[kind]).bytes_le)
    out = P()
    slot(obj, 0, (P, c.POINTER(P)), c.byref(iid), c.byref(out))
    return out


class Callback:
    """One WebView2 ABI callback. The owner retains it until the host is closed."""
    def __init__(self, kind, types, notify, fail):
        self.refs = 1
        known = (uuid.UUID(IIDS[kind]).bytes_le,
                 uuid.UUID('00000000-0000-0000-c000-000000000046').bytes_le)

        @WIN(HRESULT, P, P, c.POINTER(P))
        def query(this, guid, out):
            out[0] = None
            if c.string_at(guid, 16) not in known:
                return -2147467262  # E_NOINTERFACE
            out[0] = this
            add(this)
            return 0

        @WIN(c.c_ulong, P)
        def add(_):
            self.refs += 1
            return self.refs

        @WIN(c.c_ulong, P)
        def release(_):
            self.refs -= 1
            return self.refs

        @WIN(HRESULT, P, *types)
        def invoke(_, *args):
            try:
                notify(*args)
                return 0
            except Exception as exc:
                fail(exc)
                return -2147467259  # E_FAIL

        self.functions = query, add, release, invoke
        self.vtable = (P * 4)(*(c.cast(fn, P).value for fn in self.functions))
        self.interface = c.cast(self.vtable, P)
        self.pointer = c.cast(c.pointer(self.interface), P)


class CaptionHost:
    def __init__(self, root, url, loader, profile, on_close):
        self.callbacks = []
        self.controller = self.view = None
        self.colors = None
        self.ready = False
        self.pending_title = None
        self.pending_colors = None
        self.error = None
        self.close_deadline = None
        self.close_ready = False
        self.close_busy = False
        self.url = url
        self.origin = urlsplit(url)
        self.notification_consent = Path(profile) / 'leswi-notifications-allowed'
        self.on_close = on_close
        self.win = tk.Toplevel(root)
        self.win.title(WINDOW_TITLE)
        self.win.geometry('1280x860')
        self.win.minsize(480, 380)
        self.win.iconbitmap(str(Path(__file__).with_name('webui') / 'icon.ico'))
        self.win.update_idletasks()
        self.frame = int(self.win.wm_frame(), 0)
        self.content = self.win.winfo_id()
        if not user32.SetPropW(self.frame, FRAME_PROPERTY, 1):
            raise c.WinError()
        self.win.withdraw()
        self.win.protocol('WM_DELETE_WINDOW', self.request_close)
        self.win.bind('<Configure>', self.resize)
        self.loader = c.WinDLL(str(loader))
        create = self.loader.CreateCoreWebView2EnvironmentWithOptions
        create.argtypes = [w.LPCWSTR, w.LPCWSTR, P, P]
        create.restype = HRESULT
        cb = self.callback('environment', (HRESULT, P), self.environment_ready)
        check(create(None, str(profile), None, cb))

    def callback(self, kind, types, fn):
        callback = Callback(kind, types, fn, self.fail)
        self.callbacks.append(callback)
        return callback.pointer

    def fail(self, exc):
        self.error = exc

    def environment_ready(self, result, environment):
        check(result)
        cb = self.callback('controller', (HRESULT, P), self.controller_ready)
        call(environment, 'CreateController', (w.HWND, P), self.content, cb)

    def controller_ready(self, result, controller):
        check(result)
        ref(controller, 1)
        self.controller = controller
        view = P()
        call(controller, 'GetWebView', (c.POINTER(P),), c.byref(view))
        self.view = view
        for event, kind, handler in (('OnNavigation', 'navigation', self.navigation),
                                     ('OnMessage', 'message', self.message),
                                     ('OnPermission', 'permission', self.permission)):
            token = c.c_int64()
            cb = self.callback(kind, (P, P), handler)
            call(view, event, (P, c.POINTER(c.c_int64)), cb, c.byref(token))
        self.resize()
        if not self.restore_notification_permission():
            self.open_page()

    def restore_notification_permission(self):
        # WebView2 binds permission to scheme, host and port. Restore only a recorded user grant,
        # and only for this window's own loopback server, before the page can show a notification.
        if not (self.origin.scheme == 'http' and self.origin.hostname == '127.0.0.1'
                and self.notification_consent.is_file()):
            return False
        view_with_profile = profile_with_permissions = None
        profile = P()
        try:
            view_with_profile = query_interface(self.view, 'view_with_profile')
            call(view_with_profile, 'Profile', (c.POINTER(P),), c.byref(profile))
            profile_with_permissions = query_interface(profile, 'profile_with_permissions')
            origin = urlunsplit((self.origin.scheme, self.origin.netloc, '', '', ''))
            done = self.callback('profile_permission_set', (HRESULT,), self.open_page)
            call(profile_with_permissions, 'SetProfilePermissionState', (c.c_int, w.LPCWSTR, c.c_int, P),
                 PERMISSION_NOTIFICATIONS, origin, PERMISSION_ALLOW, done)
            return True
        except OSError:
            return False  # An older runtime can still use the normal first-click permission path.
        finally:
            for interface in (profile_with_permissions, profile, view_with_profile):
                if interface:
                    ref(interface, 2)

    def open_page(self, _permission_result=0):
        call(self.view, 'Navigate', (w.LPCWSTR,), self.url)
        self.ready = True

    def resize(self, _=None):
        if self.controller:
            rect = w.RECT()
            user32.GetClientRect(self.content, c.byref(rect))
            call(self.controller, 'SetBounds', (w.RECT,), rect)
            call(self.controller, 'NotifyPosition')

    def is_main_page(self, url):
        origin = urlsplit(url)
        return (origin.scheme, origin.netloc, origin.path) == (self.origin.scheme, self.origin.netloc, self.origin.path)

    def navigation(self, _, args):
        if not self.is_main_page(get_text(args, 'Source')):
            call(args, 'CancelNavigation', (w.BOOL,), True)

    def permission(self, _, args):
        kind, clicked = c.c_int(), w.BOOL()
        call(args, 'PermissionKind', (c.POINTER(c.c_int),), c.byref(kind))
        call(args, 'PermissionFromClick', (c.POINTER(w.BOOL),), c.byref(clicked))
        # Only the local settings button requests notifications. Other permissions keep the runtime defaults.
        if kind.value == PERMISSION_NOTIFICATIONS and clicked.value and self.is_main_page(get_text(args, 'Source')):
            call(args, 'SetPermissionState', (c.c_int,), PERMISSION_ALLOW)
            try:
                self.notification_consent.touch()
            except OSError:
                pass  # Let this session use the grant even if the profile cannot record it.

    def message(self, _, args):
        if not self.is_main_page(get_text(args, 'Source')):
            return
        message = json.loads(get_text(args, 'MessageAsJson'))
        if not isinstance(message, dict) or message.get('type') != 'leswi-caption':
            return
        title = message.get('title')
        if isinstance(title, str) and (title == WINDOW_TITLE or title.startswith(WINDOW_TITLE + ' · ')):
            self.pending_title = title[:160]  # Apply from Tk's loop, outside the COM callback.
        colors = message.get('background'), message.get('text')
        if message.get('systemColors') is True:
            colors = (None, None)
        elif not all(isinstance(color, str) and re.fullmatch(r'#[0-9a-fA-F]{6}', color) for color in colors):
            return
        self.pending_colors = colors

    def update_caption(self):
        # Keep both changes on the Tk thread and paint after a title/visibility update.
        if self.pending_title is not None:
            if self.win.title() != self.pending_title:
                self.win.title(self.pending_title)
            self.pending_title = None
        colors = self.pending_colors
        if colors is None or colors == self.colors:
            return
        for attr, color in zip((35, 36), colors):  # DWMWA_CAPTION_COLOR, DWMWA_TEXT_COLOR
            value = w.DWORD(int.from_bytes(bytes.fromhex(color[1:]), 'little') if color else 0xffffffff)
            if dwm.DwmSetWindowAttribute(self.frame, attr, c.byref(value), c.sizeof(value)) < 0:
                return
        self.colors = colors

    def script(self, source, received):
        def completed(result, payload):
            check(result)
            received(json.loads(payload) if payload else None)
        callback = self.callback('script', (HRESULT, w.LPCWSTR), completed)
        call(self.view, 'ExecuteScript', (w.LPCWSTR, P), source, callback)

    def request_close(self):
        if self.close_deadline is not None:
            return
        if not self.view:
            self.close()
            return
        self.close_ready = False
        self.close_deadline = time.monotonic() + .8

        def ready(busy):
            self.close_busy = busy is True
            self.close_ready = True

        self.script('Boolean(typeof S !== "undefined" && S && !S.tray && S.members.some(m => m.busy))', ready)
        self.finish_close()

    def finish_close(self):
        if not self.close_ready and time.monotonic() < self.close_deadline:
            self.win.after(25, self.finish_close)
            return
        if self.close_busy and not messagebox.askyesno('关闭窗口', '还有成员在工作，确定关闭窗口吗？',
                                                       parent=self.win):
            self.close_deadline = None
            self.close_busy = False
            return

        def draft_queued(_):
            self.close_ready = True

        self.close_ready = False
        self.close_deadline = time.monotonic() + .8
        self.script('if (typeof saveDraft === "function") saveDraft(true);', draft_queued)
        self.finish_draft()

    def finish_draft(self):
        if self.close_ready or time.monotonic() >= self.close_deadline:
            self.close()
        else:
            self.win.after(25, self.finish_draft)

    def close(self):
        if not self.win.winfo_exists():
            return
        if self.controller:
            call(self.controller, 'Close')
            ref(self.view, 2)
            ref(self.controller, 2)
            self.view = self.controller = None
        user32.RemovePropW(self.frame, FRAME_PROPERTY)
        self.win.destroy()
        self.on_close()



def _loader():
    """Use the system Web Experience component when it supplies the WebView2 loader."""
    if sys.getwindowsversion().build < 22000:
        return None
    query = '(Get-AppxPackage -Name MicrosoftWindows.Client.WebExperience).InstallLocation'
    try:
        path = subprocess.check_output(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', query],
                                       text=True, stderr=subprocess.DEVNULL,
                                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=8).strip()
        loader = Path(path) / 'Dashboard' / 'WebView2Loader.dll'
        return loader if path and loader.is_file() else None
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None


def launch(url, profile):
    """Return a running native host, allowing the caller to fall back to Edge on failure."""
    loader = _loader()
    if not loader:
        return None
    try:
        proc = subprocess.Popen(
            [sys.executable, '-B', '-m', 'memorynet.window_host', url, str(loader), str(profile)],
            cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except OSError:
        return None
    status = queue.Queue(maxsize=1)

    def read_ready():
        with proc.stdout:
            status.put(proc.stdout.readline())

    threading.Thread(target=read_ready, daemon=True).start()
    try:
        if status.get(timeout=12).strip() == b'READY' and proc.poll() is None:
            return proc
    except queue.Empty:
        pass
    if proc.poll() is None:
        proc.terminate()
        proc.wait()
    return None


APP_ID = 'Leswi.Ordinary' if ORDINARY else 'Leswi.Leswi'
LINK_CLSID, LINK_IID = '00021401-0000-0000-c000-000000000046', '000214f9-0000-0000-c000-000000000046'  # ShellLink
PERSIST_FILE_IID = '0000010b-0000-0000-c000-000000000046'
PROPERTY_STORE_IID = '886d8eeb-8cf2-4446-8d02-cdba1dbdcf99'
VT_LPWSTR = 31


class PropertyKey(c.Structure):
    _fields_ = [('fmtid', c.c_char * 16), ('pid', w.DWORD)]


class PropVariant(c.Structure):
    _fields_ = [('vt', c.c_ushort), ('reserved', c.c_ushort * 3), ('value', c.c_void_p), ('extra', c.c_void_p)]


APP_ID_KEY = PropertyKey(uuid.UUID('9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3').bytes_le, 5)  # System.AppUserModel.ID


def slot(obj, index, kinds=(), *args):
    vtable = c.cast(obj, c.POINTER(c.POINTER(P))).contents
    result = WIN(HRESULT, P, *kinds)(vtable[index])(obj, *args)
    check(result)
    return result


def ask(obj, iid):
    out = P()
    slot(obj, 0, (c.c_char_p, c.POINTER(P)), uuid.UUID(iid).bytes_le, c.byref(out))
    return out


def shortcut_folders():
    found = []
    for folder in (0x10, 0x02):  # CSIDL_DESKTOPDIRECTORY (OneDrive-aware), CSIDL_PROGRAMS
        buffer = c.create_unicode_buffer(260)
        if c.windll.shell32.SHGetFolderPathW(None, folder, None, 0, buffer) == 0:
            found.append(Path(buffer.value))
    if os.environ.get('APPDATA'):
        found.append(Path(os.environ['APPDATA'], 'Microsoft', 'Internet Explorer', 'Quick Launch', 'User Pinned', 'TaskBar'))
    return found


PYTHONS = {'python.exe', 'pythonw.exe', 'py.exe', 'pyw.exe'}
FLAGS = {'-B'}  # the options real Leswi shortcuts use; others (--version, -c, -X utf8) may not run the script at all


def _same(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _argv(text):
    shell32 = c.windll.shell32
    shell32.CommandLineToArgvW.restype = c.POINTER(w.LPWSTR)
    count = c.c_int()
    parts = shell32.CommandLineToArgvW(f'x {text}', c.byref(count))  # dummy program name: argv[0] parses differently
    if not parts:
        return []
    try:
        return [parts[i] for i in range(1, count.value)]
    finally:
        c.windll.kernel32.LocalFree(parts)


def opens_launcher(target, arguments, folder, home):
    """Only the two real launch forms count: MemoryNet.cmd itself, or python(w) running launcher.py as its script."""
    target = os.path.expandvars(target)
    if target and _same(target, home / 'MemoryNet.cmd'):
        return True
    if Path(target).name.lower() not in PYTHONS:
        return False
    script = next((a for a in _argv(arguments) if a not in FLAGS), None)
    if not script or script.startswith('-'):
        return False  # an unknown option: skip rather than guess what it does
    return _same(Path(folder or '.', os.path.expandvars(script)), home / 'launcher.py')


def tag_shortcut(path, home):
    """Give one shortcut that opens this launcher the window's app id, so a taskbar pin and the running window
    share a button and the pin reopens through the launcher. Also fills in a missing icon. True if it changed.
    The new link is saved whole beside the old one and swapped in, so a thread cut off mid-write leaves the original."""
    path = Path(path)
    draft = _retag(path, home)
    if not draft:
        return False
    try:
        os.replace(draft, path)  # COM has let go of both files by now
    finally:
        draft.unlink(missing_ok=True)  # only the draft this call made
    return True


def _retag(path, home):
    """The new link saved whole into a draft made for this call only, or None when nothing differs."""
    link = P()
    check(ole.CoCreateInstance(uuid.UUID(LINK_CLSID).bytes_le, None, 1, uuid.UUID(LINK_IID).bytes_le, c.byref(link)))
    opened = []
    try:
        persist = ask(link, PERSIST_FILE_IID)
        opened.append(persist)
        slot(persist, 5, (w.LPCWSTR, w.DWORD), str(path), 2)  # Load, STGM_READWRITE: the property store refuses SetValue otherwise; nothing is written here
        target, arguments, folder = (c.create_unicode_buffer(1024) for _ in range(3))
        slot(link, 3, (w.LPWSTR, c.c_int, P, w.DWORD), target, 1024, None, 4)  # GetPath, SLGP_RAWPATH
        slot(link, 8, (w.LPWSTR, c.c_int), folder, 1024)  # GetWorkingDirectory
        slot(link, 10, (w.LPWSTR, c.c_int), arguments, 1024)  # GetArguments
        if not opens_launcher(target.value, arguments.value, folder.value, home):
            return None
        changed = False
        icon = home / 'Leswi.ico'
        location, index = c.create_unicode_buffer(1024), c.c_int()
        slot(link, 16, (w.LPWSTR, c.c_int, c.POINTER(c.c_int)), location, 1024, c.byref(index))  # GetIconLocation
        if not location.value and icon.is_file():
            slot(link, 17, (w.LPCWSTR, c.c_int), str(icon), 0)  # SetIconLocation
            changed = True
        store = ask(link, PROPERTY_STORE_IID)
        opened.append(store)
        now = PropVariant()
        slot(store, 5, (c.POINTER(PropertyKey), c.POINTER(PropVariant)), c.byref(APP_ID_KEY), c.byref(now))  # GetValue
        same = now.vt == VT_LPWSTR and now.value and c.wstring_at(now.value) == APP_ID
        ole.PropVariantClear(c.byref(now))
        if not same:
            text = c.create_unicode_buffer(APP_ID)
            value = PropVariant(VT_LPWSTR, (0, 0, 0), c.cast(text, c.c_void_p).value, None)
            slot(store, 6, (c.POINTER(PropertyKey), c.POINTER(PropVariant)), c.byref(APP_ID_KEY), c.byref(value))
            slot(store, 7)  # Commit
            changed = True
        if not changed:
            return None
        fd, name = tempfile.mkstemp(prefix=path.name + '.', suffix='.leswi-new', dir=path.parent)  # created new, ours alone
        os.close(fd)
        draft = Path(name)
        try:
            if slot(persist, 6, (w.LPCWSTR, w.BOOL), str(draft), False) != 0:  # Save a copy; the original stays untouched
                raise OSError('shortcut copy not saved')  # S_FALSE is not a finished save
        except BaseException:
            draft.unlink(missing_ok=True)
            raise
        return draft
    finally:
        for obj in opened + [link]:
            ref(obj, 2)


def tag_shortcuts(home=None, folders=None):
    """Shortcuts are made by hand (or a future installer), so this runs at every start; it rewrites only what differs."""
    from .paths import app_home
    home = Path(home or app_home())
    changed = []
    for folder in shortcut_folders() if folders is None else folders:
        for path in Path(folder).rglob('*.lnk') if Path(folder).is_dir() else ():  # Start menu keeps links in subfolders
            try:
                if tag_shortcut(path, home):
                    changed.append(path)
            except OSError:
                pass  # a locked or broken shortcut is skipped
    return changed


def tag_shortcuts_later():
    """Off the window's path: a slow OneDrive desktop must not hold READY past launch()'s 12 s and fall back to Edge."""
    def run():
        try:
            check(ole.CoInitializeEx(None, 2))
        except OSError:
            return
        try:
            tag_shortcuts()
        except Exception:
            pass  # best effort; the window matters more than its pin
        finally:
            ole.CoUninitialize()

    threading.Thread(target=run, daemon=True).start()


def main(url, loader, profile):
    address = urlsplit(url)
    if address.scheme != 'http' or address.hostname != '127.0.0.1' or not address.port or address.path != '/':
        return 1
    os.environ['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = (
        '--disable-background-timer-throttling --disable-renderer-backgrounding '
        '--disable-backgrounding-occluded-windows --disable-extensions'
    )
    user32.SetProcessDPIAware()
    # Without its own app id the taskbar groups this window under pythonw.exe and shows the Python logo.
    c.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    check(ole.CoInitializeEx(None, 2))
    tag_shortcuts_later()
    try:
        root = tk.Tk()
        root.withdraw()

        def on_close():
            if host.ready:
                bye = urlunsplit((address.scheme, address.netloc, '/api/do/bye', address.query, ''))
                try:
                    with urlopen(Request(bye, data=b'{}'), timeout=.6):
                        pass
                except OSError:
                    pass
            root.quit()

        host = CaptionHost(root, url, loader, profile, on_close)
        shown = False

        def poll():
            nonlocal shown
            if host.error:
                root.quit()
                return
            if host.ready and not shown:
                host.win.deiconify()
                # A controller created for the withdrawn frame can remain invisible after it is shown.
                call(host.controller, 'SetVisible', (w.BOOL,), True)
                shown = True
                print('READY', flush=True)
            host.update_caption()
            root.after(45, poll)

        root.after(1, poll)
        root.mainloop()
        host.close()
        root.destroy()
        return int(not shown or host.error is not None)
    finally:
        ole.CoUninitialize()


if __name__ == '__main__':
    raise SystemExit(main(*sys.argv[1:]))

