"""Where things live, for the source folder and for published versions alike.

- app home   %LOCALAPPDATA%\\AIWorkbench\\MemoryNet-new\\app : launcher, current.json, versions\\<v>\\, runtime\\
- runtime    big shared files (vendor: numpy, cryptography, git; models), not copied per version
- container  %LOCALAPPDATA%\\AIWorkbench\\MemoryNet-new\\container (and spaces\\) : the user's memory, never inside any version
  (this is the new-architecture copy; the daily Leswi keeps AIWorkbench\\MemoryNet and is never touched from here)
"""
import os
import pathlib
import shutil

SOURCE = pathlib.Path(__file__).resolve().parents[1]
ORDINARY = (SOURCE / 'Leswi.pyw').is_file()
WINDOW_TITLE = 'Leswi 普通版' if ORDINARY else 'Leswi'


def data_root():
    """Under the existing AIWorkbench folder on purpose. Measured: a NEW top-level folder in
    %LOCALAPPDATA% created by a program started from a packaged (MSIX) app such as the Claude desktop app
    is silently redirected into that app's private storage, invisible to the user. Folders that
    already exist are not redirected."""
    # The new-architecture copy (2026-10-31) keeps its own data, apart from the Leswi in daily use.
    return pathlib.Path(os.environ.get('LOCALAPPDATA', str(pathlib.Path.home()))) / 'AIWorkbench' / ('Leswi' if ORDINARY else 'MemoryNet-new')


APP_DATA = data_root()  # container, logins, work folders, checkpoints (see data_root for why here)


def data_dir():
    APP_DATA.mkdir(parents=True, exist_ok=True)
    return APP_DATA


def candidate_dirs():
    home = pathlib.Path.home()
    result = [home / '.local/bin', home / '.cargo/bin']
    for key, suffixes in {'LOCALAPPDATA': ['Programs/OpenAI/Codex/bin', 'Microsoft/WinGet/Links'],
                          'APPDATA': ['npm'], 'ProgramFiles': ['nodejs']}.items():
        if os.environ.get(key):
            result.extend(pathlib.Path(os.environ[key]) / s for s in suffixes)
    if os.name == 'nt':  # PATH as Windows has it now, without touching the registry
        import winreg
        for hive, key in [(winreg.HKEY_CURRENT_USER, 'Environment'),
                          (winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment')]:
            try:
                with winreg.OpenKey(hive, key) as k:
                    result.extend(pathlib.Path(os.path.expandvars(s)) for s in winreg.QueryValueEx(k, 'Path')[0].split(';') if s)
            except OSError:
                pass
    return result


def find_edge():
    candidates = []
    if os.name == 'nt':
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe') as k:
                    candidates.append(winreg.QueryValue(k, None))
            except OSError:
                pass
    for env in ('ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA'):
        if os.environ.get(env):
            candidates.append(os.path.join(os.environ[env], 'Microsoft', 'Edge', 'Application', 'msedge.exe'))
    return next((c for c in candidates if c and os.path.isfile(c)), None)


def app_home():
    return data_root() / 'app'


def runtime_dir():
    """The launcher sets MEMORYNET_RUNTIME for published versions; the source folder carries its own."""
    if ORDINARY:
        return SOURCE / 'runtime'
    env = os.environ.get('MEMORYNET_RUNTIME')
    if env:
        return pathlib.Path(env)
    if (SOURCE / 'vendor').is_dir():
        return SOURCE
    # The copy has no vendor/models of its own: it reads the daily source's (large files, never written).
    if (SOURCE.parent / 'MemoryNet' / 'vendor').is_dir():
        return SOURCE.parent / 'MemoryNet'
    return app_home() / 'runtime'


def find_git():
    found = shutil.which('git.exe' if os.name == 'nt' else 'git')
    if found and (os.name != 'nt' or pathlib.Path(found).suffix.lower() == '.exe'):
        return found
    bundled = runtime_dir() / 'vendor' / 'mingit' / 'cmd'
    installed = pathlib.Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'Git' / 'cmd'
    for folder in [bundled, *candidate_dirs(), installed]:
        executable = folder / 'git.exe'
        if executable.is_file():
            return str(executable)
    return None
