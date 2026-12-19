"""Start the installed copy and reopen it when the first-use guide asks."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import sys


def main():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    # Keep the handle for the life of the launcher. Inno checks it before replacing program files.
    handle = kernel.CreateMutexW(None, False, 'Leswi.Ordinary.Running')
    error = ctypes.get_last_error()
    if not handle:
        raise ctypes.WinError(error)
    if error == 183:  # ERROR_ALREADY_EXISTS
        from memorynet import web
        if (url := web.running_window()) and not web.focus_window():
            web.open_main_window(url)
        return 0

    from memorynet.paths import data_dir, runtime_dir
    relaunch = data_dir() / 'relaunch.flag'
    runtime = runtime_dir()
    env = dict(os.environ, LESWI_RELAUNCH=str(relaunch), MEMORYNET_RUNTIME=str(runtime))
    env['PATH'] = os.pathsep.join(filter(None, (env.get('PATH'), str(runtime / 'vendor-browser'))))
    env.pop('LESWI_TK', None)
    while True:
        relaunch.unlink(missing_ok=True)
        code = subprocess.call([sys.executable, '-B', '-m', 'memorynet.app'], cwd=Path(__file__).parent, env=env)
        if not relaunch.is_file():
            return 0 if code == 3 else code


if __name__ == '__main__':
    try:
        result = main()
    except Exception as exc:
        result = 1
        ctypes.windll.user32.MessageBoxW(None, f'无法打开 Leswi。\n{exc}', 'Leswi 普通版', 0x10)
    raise SystemExit(result)
