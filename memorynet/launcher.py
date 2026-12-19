"""MemoryNet launcher. Installed once beside the versions (release.install_launcher) and never changed
by self-upgrade, so falling back always works.

Start the pending version if there is one; it becomes current only after its window has really
opened (it writes a health file). If it crashes or does not open within HEALTH_TIMEOUT, fall back
to the version that worked before and tell the user why. Standard library only.
"""
import json
import os
import pathlib
import subprocess
import sys
import time

HOME = pathlib.Path(__file__).resolve().parent
HEALTH_TIMEOUT = 120
NAME = 'Leswi'  # what the user sees
ALREADY_OPEN = 3  # exit code of a version that found Leswi already open (web.ALREADY_OPEN); not a failure


def read_state():
    p = HOME / 'current.json'
    return json.loads(p.read_text(encoding='utf-8')) if p.exists() else {}


def write_state(state):
    p = HOME / 'current.json'
    temp = p.with_suffix('.tmp')
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding='utf-8')
    os.replace(temp, p)


def log(line):
    with (HOME / 'launch.log').open('a', encoding='utf-8') as f:
        f.write(time.strftime('%Y-%m-%d %H:%M:%S ') + line + '\n')


def tell(title, text):
    try:
        import tkinter
        from tkinter import messagebox
        root = tkinter.Tk()
        root.withdraw()
        messagebox.showinfo(title, text, parent=root)
        root.destroy()
    except Exception:
        log('无法显示提示：' + text)


def _alive(pid):
    if os.name != 'nt':
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    k = ctypes.windll.kernel32
    handle = k.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    code = ctypes.c_ulong()
    try:
        return bool(k.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
    finally:
        k.CloseHandle(handle)


def running_pid():
    """The process of a Leswi that is open or still closing, from its window.json; None if there is none."""
    try:
        info = json.loads((HOME.parent / 'window.json').read_text(encoding='utf-8'))
        pid = int(info.get('pid') or 0)
    except (OSError, ValueError):
        return None
    return pid if pid and pid != os.getpid() and _alive(pid) else None


def window_open():
    """Is a Leswi window on the screen (the user is using it), rather than one that is only saving and closing?
    One whose window was closed into the tray (window.json says tray until it starts closing) is in use too."""
    if os.name != 'nt':
        return True
    try:
        if json.loads((HOME.parent / 'window.json').read_text(encoding='utf-8')).get('tray'):
            return True
    except (OSError, ValueError, AttributeError):
        pass
    import ctypes
    from ctypes import wintypes
    user32, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, buf, 256)
        if buf.value.startswith(NAME) and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True
    user32.EnumWindows(each, 0)
    return bool(found)


CLOSE_WAIT = 120


def wait_closed(pid, version=None):
    """Found 2026-10-28: opened again while the last Leswi was still saving (its window already gone), the new start
    reconnected to that old process, which then stayed alive, and the new version never came in. So: a small window
    says what is happening and the start goes on by itself once the old process has finished. True when it has."""
    try:
        import tkinter
        root = tkinter.Tk()
        root.title(NAME)
        root.resizable(False, False)
        root.attributes('-topmost', True)
        text = ('上一次的 Leswi 还在保存、关闭，通常不到半分钟。\n好了会自动打开' + (f'新版本 {version}。' if version else ' Leswi。'))
        tkinter.Label(root, text=text, padx=28, pady=22, justify='left', font=('Microsoft YaHei UI', 10)).pack()
        tkinter.Button(root, text='不等了', command=root.destroy, padx=12).pack(pady=(0, 16))
        root.update_idletasks()
        x = (root.winfo_screenwidth() - root.winfo_width()) // 2
        y = (root.winfo_screenheight() - root.winfo_height()) // 3
        root.geometry(f'+{x}+{y}')
        deadline = time.monotonic() + CLOSE_WAIT

        def check():
            if not _alive(pid) or time.monotonic() > deadline:
                root.destroy()
            else:
                root.after(500, check)
        root.after(500, check)
        root.mainloop()
    except Exception:  # no window possible: wait quietly
        deadline = time.monotonic() + CLOSE_WAIT
        while _alive(pid) and time.monotonic() < deadline:
            time.sleep(0.5)
    return not _alive(pid)


def before_start(state):
    """Returns None to go on starting, or an exit code. A Leswi in use is brought forward, and told about a new
    version waiting for it; one that is only closing is waited for, so the new version really comes in."""
    pid = running_pid()
    if not pid:
        return None
    pending = state.get('pending') if state.get('pending') != state.get('current') else None
    if window_open():
        if pending:
            tell(NAME, f'Leswi 已经开着。新版本 {pending} 已经准备好了：\n在屏幕右下角托盘里的 Leswi 图标上点右键、选“退出”，再打开就会换上新版本。')
        return None  # the version started next finds it open and brings it to the front, as before
    if wait_closed(pid, pending):
        log('等上一次的 Leswi 关好后再打开')
        return None
    log('上一次的 Leswi 还没关好，这次没有打开')
    tell(NAME, '上一次的 Leswi 还没关好，这次先不打开，免得同一份记忆被打开两次。\n请过一会儿再打开。')
    return 0


def try_start(version, python=None, quiet_ok=False):
    """Returns (True, None) once the window reported healthy, (ALREADY_OPEN, None) if Leswi was already
    open, else (False, reason). quiet_ok: also take a silent exit code 0 as "already open", which is
    what versions before 2026-10-27 did; never used for a pending version, so a broken one still fails."""
    folder = HOME / 'versions' / version
    if not (folder / 'memorynet' / '__init__.py').is_file():
        return False, f'版本 {version} 的文件不完整或不存在。'
    health = HOME / f'health-{os.getpid()}-{version}.flag'
    health.unlink(missing_ok=True)
    errors = HOME / f'last-error-{version}.log'
    env = dict(os.environ, MEMORYNET_RUNTIME=str(HOME / 'runtime'), MEMORYNET_HEALTH=str(health), PYTHONDONTWRITEBYTECODE='1')
    flags = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
    timed_out = False
    with errors.open('wb') as err:
        proc = subprocess.Popen([python or sys.executable, '-B', '-m', 'memorynet.app'], cwd=folder, env=env,
                                stdout=subprocess.DEVNULL, stderr=err, **flags)
        deadline = time.monotonic() + HEALTH_TIMEOUT
        while time.monotonic() < deadline:
            if health.exists():
                health.unlink(missing_ok=True)
                log(f'{version} 已正常打开')
                return True, None
            if proc.poll() is not None:
                break
            time.sleep(0.3)
        else:
            timed_out = True
            proc.kill()
            try:  # let it really go: until then Windows keeps its version folder in use
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
    detail = errors.read_text(encoding='utf-8', errors='replace').strip()[-1500:]
    if not timed_out and (proc.returncode == ALREADY_OPEN or (quiet_ok and proc.returncode == 0 and not detail)):
        log(f'{version}：Leswi 已经开着，只把原来的窗口提到前面')
        return ALREADY_OPEN, None
    reason = (f'{version} 在 {HEALTH_TIMEOUT} 秒内没有打开窗口' if timed_out else f'{version} 没有正常打开（退出码 {proc.returncode}）')
    log(reason + (('：' + detail) if detail else ''))
    return False, reason + (('\n\n' + detail) if detail else '')


def main(python=None):
    state = read_state()
    pending, current, previous = state.get('pending'), state.get('current'), state.get('previous')
    if not (pending or current):
        tell(NAME, '还没有发布任何版本。请先在源码文件夹运行：python -m memorynet.release --install')
        return 1
    waited = before_start(state)
    if waited is not None:
        return waited
    if pending and pending != current:
        ok, reason = try_start(pending, python)
        if ok == ALREADY_OPEN:  # keep it pending: it is switched to on the next start after Leswi is closed
            return 0
        if ok:
            state.update(previous=current, current=pending)
            state.pop('pending', None)
            state.pop('pending_reason', None)
            write_state(state)
            return 0
        state.setdefault('failed', []).append({'version': pending, 'reason': reason[:500], 'at': time.strftime('%Y-%m-%d %H:%M:%S')})
        state.pop('pending', None)
        state.pop('pending_reason', None)
        write_state(state)
        if not current:
            tell(NAME, '新版本没能打开，也没有可以退回的旧版本。\n\n' + reason)
            return 1
        tell(NAME, f'新版本没能正常打开，已自动退回 {current}。\n\n原因：{reason}')
    elif pending:
        state.pop('pending', None)
        write_state(state)
    ok, reason = try_start(current, python, quiet_ok=True)
    if ok:  # opened, or was already open: nothing to fall back from
        return 0
    if previous and previous != current:
        ok2, reason2 = try_start(previous, python, quiet_ok=True)
        if ok2 == ALREADY_OPEN:
            return 0
        if ok2:
            state.update(current=previous, previous=current)
            write_state(state)
            tell(NAME, f'{current} 打不开，已改用上一版 {previous}。\n\n原因：{reason}')
            return 0
        reason += '\n\n上一版也打不开：' + reason2
    tell(NAME, 'Leswi 没能打开。\n\n' + reason)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
