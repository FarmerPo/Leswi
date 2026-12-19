"""Publishing a new version: the only way code reaches the user (self-upgrade, user decisions 1-6).

There is one source folder. Publishing copies it, runs the whole test suite on that copy, and only
if everything passes does the software (never an AI) pick the version number, place the code in a
new versions\\<v> folder, check every file's hash, and mark it "pending". The launcher switches to it
on the next start and falls back if it does not open. A running version is never modified.

    python -m memorynet.release                  publish from this source folder
    python -m memorynet.release --install        also install / refresh the launcher (not part of self-upgrade)
"""
import argparse
import contextlib
import datetime
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from .paths import SOURCE, app_home
from .testproof import RETRIED

CODE = 'memorynet'
GATE = 'LESWI_PUBLISH_GATE'  # testrun: the publish gate runs everything but the yard page tests
LAST_OUTPUT = 'last-test-output.txt'
RUNTIME_PARTS = ('vendor', 'vendor-mcp', 'vendor-web', 'vendor-browser', 'models')  # web parts: tools/build_runtime_web.py
TEST_TIMEOUT = 30 * 60


def _flags():
    return {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}


def _process_identity(pid):
    """Return a live PID and OS creation stamp; None means confirmed exit, not query failure."""
    if type(pid) is not int or pid <= 0:
        raise ValueError('进程编号无效。')
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes as w
        k = ctypes.WinDLL('kernel32', use_last_error=True)
        k.OpenProcess.argtypes, k.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
        k.WaitForSingleObject.argtypes, k.WaitForSingleObject.restype = [w.HANDLE, w.DWORD], w.DWORD
        k.GetProcessTimes.argtypes = [w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4
        k.GetProcessTimes.restype = w.BOOL
        k.CloseHandle.argtypes, k.CloseHandle.restype = [w.HANDLE], w.BOOL
        handle = k.OpenProcess(0x100000 | 0x1000, False, pid)
        if not handle:
            error = ctypes.get_last_error()
            if error in (87, 1168):  # invalid PID / no such process, never access denied
                return None
            raise ctypes.WinError(error)
        try:
            state = k.WaitForSingleObject(handle, 0)
            if state == 0:
                return None
            if state != 258:
                raise ctypes.WinError(ctypes.get_last_error())
            stamps = [w.FILETIME() for _ in range(4)]
            if not k.GetProcessTimes(handle, *[ctypes.byref(value) for value in stamps]):
                raise ctypes.WinError(ctypes.get_last_error())
            return {'pid': pid, 'started': (stamps[0].dwHighDateTime << 32) | stamps[0].dwLowDateTime}
        finally:
            k.CloseHandle(handle)
    # Linux fallback: include boot identity because start ticks are only unique within one boot.
    try:
        fields = pathlib.Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        if fields[0] in ('Z', 'X'):
            return None
        boot = pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        return {'pid': pid, 'started': boot + ':' + fields[19]}
    except FileNotFoundError:
        if pathlib.Path('/proc/self/stat').exists():
            return None
        raise OSError('这个系统无法确认进程启动时间。')


def _alive(pid):
    if not pid:
        return False
    try:
        return _process_identity(pid) is not None
    except OSError:
        return True  # inability to query is never evidence of death


def _lock_owner(lock):
    owner = json.loads(lock.read_text(encoding='utf-8'))
    if type(owner) is int and owner > 0:
        return owner  # old PID-only locks: protect a live PID regardless of age
    if (isinstance(owner, dict) and type(owner.get('pid')) is int and owner['pid'] > 0
            and (type(owner.get('started')) is int and owner['started'] > 0 if os.name == 'nt'
                 else isinstance(owner.get('started'), str) and ':' in owner['started'])):
        return {'pid': owner['pid'], 'started': owner['started']}
    raise ValueError('无法确认发布锁的持有者。')


def _owner_alive(owner):
    current = _process_identity(owner if type(owner) is int else owner['pid'])
    return current is not None and (type(owner) is int or current == owner)


@contextlib.contextmanager
def _release_guard(lock, blocking=False):
    """Serialize creation, stale-owner cleanup and release; the guard file is never removed."""
    from .testjobs import _lock
    with lock.with_suffix('.guard').open('a+b') as stream:
        try:
            _lock(stream, blocking)
        except OSError:
            if blocking:
                raise
            yield False
        else:
            yield True  # descriptor close releases the OS lock, including on process exit


def _write_lock(lock, owner):
    """Written whole and replaced: a publish cut off while writing the lock must not leave a half file that names
    nobody, which nothing could ever clear by itself (user 2026-11-13)."""
    temp = lock.with_name(lock.name + '.tmp')
    temp.write_text(json.dumps(owner), encoding='utf-8')
    os.replace(temp, lock)


def _take_lock(lock):
    """Only a confirmed exited identity is stale. Full-suite admission has no age limit."""
    lock = pathlib.Path(lock)
    with _release_guard(lock) as guarded:
        if not guarded:
            return False
        if lock.exists():
            try:
                if _owner_alive(_lock_owner(lock)):
                    return False
            except (OSError, ValueError):
                return False  # unknown owners require explicit recovery, never a time guess (clear_lock, 解除)
            lock.unlink()
            for old in lock.parent.glob('release-*'):
                if old.is_dir():
                    shutil.rmtree(old, ignore_errors=True)
        owner = _process_identity(os.getpid())
        if owner is None:
            raise OSError('无法确认当前发布进程。')
        _write_lock(lock, owner)
        return True


def lock_state(home=None):
    """What the publish lock says, for the panel (user 2026-11-13): a lock file cut off or written by something nobody
    can name used to hold back every publish for good, with no way out. -> {'state', 'can_clear', 'pid', 'since', 'why'}
    state: 'none' no lock; 'running' its process is still alive; 'stale' its process is confirmed gone;
    'unknown' the file names nobody, or whether its process still lives cannot be found out."""
    lock = pathlib.Path(home or app_home()) / 'release.lock'
    try:
        since = lock.stat().st_mtime
    except OSError:
        return {'state': 'none', 'can_clear': False, 'pid': None, 'since': None, 'why': '现在没有发布锁。'}
    shown = {'since': since}
    try:
        owner = _lock_owner(lock)
    except OSError as exc:
        return dict(shown, state='unknown', can_clear=False, pid=None,
                    why=f'读不出锁文件（{exc}），不能当成它不在了；等能读了再看，软件不替你猜。')
    except ValueError:
        return dict(shown, state='unknown', can_clear=True, pid=None,
                    why='锁文件里读不出是哪个进程（多半是写着的时候被切断了）。真的在发布的进程会留下能认出的锁，所以可以清掉它。')
    pid = owner if type(owner) is int else owner['pid']
    try:
        alive = _owner_alive(owner)
    except OSError as exc:
        return dict(shown, state='unknown', can_clear=False, pid=pid,
                    why=f'查不到锁里记的进程 {pid} 是否还在（{exc}），不能当成已经结束。')
    if alive:
        return dict(shown, state='running', can_clear=False, pid=pid, why=f'发布进程 {pid} 还在运行，等它结束就好。')
    return dict(shown, state='stale', can_clear=True, pid=pid, why=f'锁里记的发布进程 {pid} 已经不在了，可以清掉。')


def clear_lock(home=None):
    """解除 (user 2026-11-13): take away a publish lock whose owner is confirmed gone (or which names nobody at all).
    A lock whose process still runs is never removed. -> {'cleared': bool, 'pid': int|None, 'why': str}"""
    lock = pathlib.Path(home or app_home()) / 'release.lock'
    try:
        with _release_guard(lock, blocking=True):
            return _clear_lock_guarded(lock)
    except OSError as exc:
        raise RuntimeError('发布锁的守护文件正被别的进程占着，等一会儿再试。（' + str(exc) + '）')


def _clear_lock_guarded(lock):
    if not lock.exists():
        return {'cleared': False, 'pid': None, 'why': '已经没有发布锁了：这次发布已经结束，或者刚才清掉了。'}
    try:
        owner = _lock_owner(lock)
    except ValueError:
        owner = None  # names nobody: the guard held here proves no publish is writing it right now
    except OSError as exc:  # could not read it at all: that is not evidence of anything (Codex 2026-11-13)
        raise RuntimeError(f'读不出发布锁文件（{exc}），先不清除。等能读了再点一次。')
    pid = None
    if owner is not None:
        pid = owner if type(owner) is int else owner['pid']
        try:
            if _owner_alive(owner):
                raise RuntimeError(f'发布进程 {pid} 还在运行，不能清掉它的锁。等它结束再试。')
        except OSError as exc:
            raise RuntimeError(f'查不到锁里记的进程 {pid} 是否还在（{exc}），先不清除。')
    lock.unlink(missing_ok=True)
    for old in lock.parent.glob('release-*'):
        if old.is_dir():
            shutil.rmtree(old, ignore_errors=True)
    return {'cleared': True, 'pid': pid,
            'why': '锁里记的发布进程已经不在了，已清掉。' if pid else '锁文件读不出是谁的，已清掉。'}


def _drop_lock(lock):
    """Remove this process's own lock; one whose owner cannot be read is not ours and is left for 解除 to look at:
    a publish's cleanup must never fail because of what is in the file (found 2026-11-13)."""
    with _release_guard(lock, blocking=True) as guarded:
        if not guarded or not lock.exists():
            return
        try:
            if _lock_owner(lock) == _process_identity(os.getpid()):
                lock.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass


def read_state(home):
    p = pathlib.Path(home) / 'current.json'
    return json.loads(p.read_text(encoding='utf-8')) if p.exists() else {}


def write_state(home, state):
    p = pathlib.Path(home) / 'current.json'
    temp = p.with_suffix('.tmp')
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding='utf-8')
    os.replace(temp, p)


def _key(version):
    return tuple(int(x) for x in version.split('.'))


def next_version(home):
    """Decided here, from what is actually published; nothing an AI wrote counts."""
    folder = pathlib.Path(home) / 'versions'
    existing = [p.name for p in folder.iterdir() if p.is_dir() and re.fullmatch(r'\d+\.\d+\.\d+', p.name)] if folder.is_dir() else []
    if not existing:
        return '0.1.0'
    major, minor, patch = max(existing, key=_key).split('.')
    return f'{major}.{minor}.{int(patch) + 1}'


def _files(root):
    root = pathlib.Path(root)
    return {p.relative_to(root).as_posix(): p for p in sorted(root.rglob('*'))
            if p.is_file() and '__pycache__' not in p.parts and p.suffix != '.pyc'}


def _sha(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


# (11-08, user: "为什么一开始不把家园先做在外面，等我测试完了再接入". A change to chat or memory still ran every yard test,
#  each one opening the whole yard on the GPU -- the machine stuttered and the run took minutes longer.)
# File-level yard inventory. A partial yard fingerprint never authorizes a release; only a full-suite receipt can.
YARD_PARTS = ('memorynet/webui/yard', 'memorynet/yard_cache.py', 'memorynet/yard_layout.py', 'memorynet/web_yard.py', 'memorynet/yard_bodies.py',
              'memorynet/testrun.py', 'tests/yard_server.py', 'tests/edge_flags.py')


def candidate_version(version):
    return f'"""Written by the release step on {datetime.date.today()}."""\nVERSION = {version!r}\n'


def yard_digest(root):
    root, digest = pathlib.Path(root), hashlib.sha256()
    paths = [root / p for p in YARD_PARTS] + sorted((root / 'tests').glob('test_yard*.py'))
    for path in paths:
        for rel, p in (_files(path).items() if path.is_dir() else [(path.name, path)] if path.is_file() else []):
            digest.update(f'{path.relative_to(root).as_posix()}/{rel}'.encode('utf-8'))
            digest.update(p.read_bytes())
    return digest.hexdigest()


def sync_runtime(source, home):
    """Shared big files go to runtime once; hard links where possible so nothing is stored twice."""
    runtime = pathlib.Path(home) / 'runtime'
    copied = 0
    for part in RUNTIME_PARTS:
        src = pathlib.Path(source) / part
        if not src.is_dir():
            # The new-architecture copy has no vendor/ or models/ of its own and borrows the daily source's
            # (paths.runtime_dir). Found 2026-11-01 at its first publish: nothing was linked, the tests ran with an
            # empty runtime and could not even import numpy. Link from where it borrows them instead.
            from .paths import runtime_dir
            shared = runtime_dir() / part
            if not shared.is_dir() or shared.resolve() == (runtime / part).resolve():
                continue
            src = shared
        for rel, path in _files(src).items():
            dest = runtime / part / rel
            if dest.exists() and dest.stat().st_size == path.stat().st_size:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(path, dest)
            except OSError:
                shutil.copy2(path, dest)
            copied += 1
    return runtime, copied


PARTS = 'PARTS.json'  # {relative path: [size, sha256]} for the files tools/build_runtime_web.py put in a runtime folder
BUILT_PARTS = ('vendor-web', 'vendor-browser')


def write_parts(folder, expected):
    """The file list a publish checks a runtime folder against, from the files the build was given (expected:
    relative paths), not from what landed in the folder: one missing from the start stops the build here instead of
    being left off the list (Codex review 2026-12-06)."""
    folder = pathlib.Path(folder)
    expected = sorted({pathlib.PurePath(r).as_posix() for r in expected} - {PARTS})
    if not expected:
        raise ValueError(f'{folder.name}：没有应有的文件，不写清单。')
    missing = [r for r in expected if not (folder / r).is_file()]
    if missing:
        raise ValueError(f'{folder.name} 缺了 {len(missing)} 个应有的文件，比如 {missing[0]}，不写清单。')
    files = {r: [(folder / r).stat().st_size, _sha(folder / r)] for r in expected}
    (folder / PARTS).write_text(json.dumps({'files': files}, ensure_ascii=False, indent=0), encoding='utf-8')
    return len(files)


def runtime_problem(runtime, code):
    """'' when the runtime has what Leswi's built-in plugins need (their plugin.json "runtime") and the folders
    tools/build_runtime_web.py makes are whole, file for file; else what is missing (Codex review 2026-12-06: a
    publish used to go on without them and the new version listed search and the browser as broken)."""
    runtime, needs = pathlib.Path(runtime), set()
    for manifest in sorted((pathlib.Path(code) / 'builtin_plugins').glob('*/plugin.json')):
        try:
            listed = json.loads(manifest.read_text(encoding='utf-8')).get('runtime') or []
        except (OSError, ValueError):
            return f'{manifest.parent.name} 的 plugin.json 读不出来'
        needs.update(str(n) for n in listed)
    missing = sorted(n for n in needs if not (runtime / n).exists())
    if missing:
        return '缺少软件自带插件要用的组件：' + '、'.join(missing)
    for part in sorted({pathlib.PurePath(n).parts[0] for n in needs} & set(BUILT_PARTS)):
        try:
            files = json.loads((runtime / part / PARTS).read_text(encoding='utf-8'))['files']
        except (OSError, ValueError, KeyError, TypeError):
            return f'{part} 没有文件清单（{PARTS}），用 tools/build_runtime_web.py 重新生成'
        # an empty or malformed list vouches for nothing; what the plugins start must be on it
        if (not isinstance(files, dict) or not files or not all(
                isinstance(v, list) and len(v) == 2 and type(v[0]) is int and isinstance(v[1], str) for v in files.values())):
            return f'{part} 的文件清单（{PARTS}）是空的或写坏了，用 tools/build_runtime_web.py 重新生成'
        named = [pathlib.PurePath(n).relative_to(part).as_posix() for n in needs if pathlib.PurePath(n).parts[0] == part
                 and len(pathlib.PurePath(n).parts) > 1]
        if unlisted := [n for n in named if n not in files and not any(r.startswith(n + '/') for r in files)]:
            return f'{part} 的文件清单里没有插件要用的 {unlisted[0]}'
        for rel, (size, digest) in files.items():
            p = runtime / part / rel
            if not p.is_file() or p.stat().st_size != size or _sha(p) != digest:
                return f'{part} 不完整：{rel} 缺了或和清单不一样'
    return ''


def console_python(python):
    """The app may run under pythonw (no console); tests need the console interpreter beside it."""
    python = pathlib.Path(python)
    console = python.with_name('python.exe')
    return str(console) if python.name.lower() == 'pythonw.exe' and console.exists() else str(python)


def is_source(folder):
    folder = pathlib.Path(folder)
    return (folder / CODE / 'release.py').is_file() and (folder / 'tests').is_dir()


VERSION_PARTS = (CODE, 'tests', 'tools')  # what a version is made of (_steady_copy, _digest)


def ships(name):
    """Whether a file of the source (relative path) goes into a version. User 2026-12-10: notes in 起点/ and the
    ordinary-user package showed 有改动还没发布 though no version would change."""
    return str(name).replace('\\', '/').split('/', 1)[0] in VERSION_PARTS


# The caretaker exam at publishing was removed 2026-10-31 (user: "都关掉"): it tested the caretaker taking cards from
# the user's words, which the new architecture no longer does. `exam` stays in the signatures for older callers.


# The upgrade button shows how far a publish has got (user request 2026-10-28). Only steps the program really reaches
# are written; inside the tests the one honest hint is how long the tests took last time.
PROGRESS = 'publish-progress.json'  # not "release-*": those are staging folders
TIMING = 'publish-timing.json'
STEPS = ('copy', 'tests', 'verify')


def _progress(home, step):
    home = pathlib.Path(home)
    try:
        timing = json.loads((home / TIMING).read_text(encoding='utf-8'))
        last, last_wait = timing.get('tests'), timing.get('tests_wait')
    except (OSError, ValueError):
        last, last_wait = None, None
    (home / 'test-queue.json').unlink(missing_ok=True)
    p = home / PROGRESS
    try:
        old = json.loads(p.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        old = {}
    now = datetime.datetime.now().timestamp()
    started = old.get('started') if old.get('pid') == os.getpid() else now
    temp = p.with_suffix('.tmp')
    temp.write_text(json.dumps({'pid': os.getpid(), 'step': step, 'started': started, 'step_started': now, 'last_tests': last, 'last_wait': last_wait}),
                    encoding='utf-8')
    os.replace(temp, p)


def progress(home=None):
    """How far the running publish has got: {'step', 'index', 'steps', 'started', 'step_started', 'last_tests'}, or None."""
    home = pathlib.Path(home or app_home())
    if not publishing(home):
        return None
    try:
        info = json.loads((home / PROGRESS).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        info = {}
    if info.get('step') not in STEPS or not _alive(int(info.get('pid') or 0)):
        info = {'step': 'copy', 'started': None, 'step_started': None, 'last_tests': None}  # an older version's publish
    try:
        queue = json.loads((home / 'test-queue.json').read_text(encoding='utf-8'))
        if info['step'] == 'tests' and queue.get('pid') == info.get('pid'):
            info['queue'] = queue.get('text')
            info['wait_seconds'] = queue.get('wait_seconds')
            if queue.get('acquired'):
                info['step_started'] = queue['acquired']
    except (OSError, ValueError):
        pass
    return dict(info, index=STEPS.index(info['step']), steps=len(STEPS))


# Found 2026-10-28: two members finished a few minutes apart; the second publish found the first still running, gave up,
# and that member's change reached no version at all, without a trace. Now it waits its turn, then copies the source
# as it is by then. The limit is longer than any publish can take (tests + exam + the rest).
LOCK_WAIT = TEST_TIMEOUT + 30 * 60  # tests and the rest (the caretaker exam took up to 20 minutes more until 2026-10-31)
LOCK_POLL = 3


def _wait_lock(lock, wait):
    deadline = time.monotonic() + max(0, wait)
    while not _take_lock(lock):
        if time.monotonic() >= deadline:
            return False
        time.sleep(LOCK_POLL)
    return True


# Found 2026-10-28: members changing the source a few minutes apart each started a full publish (tests + exam), one
# after another. Now a member's change waits until the source has been quiet for COOLDOWN seconds (a new change starts
# the wait again), and a publish whose source is the same as the version last published is skipped: an earlier one in
# the queue already copied it. Every publish, skip and failure goes into LOG, so "did it reach a version" can be checked.
COOLDOWN = 90
SETTLE_LIMIT = 15 * 60  # a source that keeps changing is published anyway after this long
SETTLE_POLL = 5
LOG = 'publish-log.txt'
RETRIED_LOG = 'publish-retried.txt'  # first output of tests that failed once and passed when run again
RETRIED_KEEP = 10  # publishes kept in it, the latest last
_ENTRY = '===== '


def _keep_retried(home, version, out):
    """Found 2026-11-01: test_modes failed first and passed when run again in three publishes, and a passing publish
    kept nothing of the test output, so the first failure was lost each time. Keep it, for the last few publishes."""
    lines = out.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith(RETRIED)), None)
    if start is None:
        return False
    # Each first output has its own "Ran N tests"; only the last one is the closing summary (found by Codex 2026-11-01:
    # stopping at the first cut off every group after the first).
    end = next((i for i in range(len(lines) - 1, start, -1) if lines[i].startswith('Ran ')), len(lines))
    entry = f"{_ENTRY}{datetime.datetime.now():%Y-%m-%d %H:%M:%S}  版本 {version}\n" + '\n'.join(lines[start:end]).rstrip() + '\n'
    path = pathlib.Path(home) / RETRIED_LOG
    try:
        old = path.read_text(encoding='utf-8')
    except OSError:
        old = ''
    entries = [e for e in re.split('(?m)^(?=' + re.escape(_ENTRY) + ')', old) if e.strip()]
    entries = [e.rstrip('\n') + '\n' for e in entries + [entry]][-RETRIED_KEEP:]
    try:
        path.write_text('\n'.join(entries), encoding='utf-8')
    except OSError:
        return False
    return True


# User decision 2026-11-01: small fixes are held, not published one by one (every publish runs the whole suite, about
# two and a half minutes, and three went out in an hour). A member's change is only written down here; the user's
# 发布新版 button publishes them all at once. Any publish that passes (that button, or the watcher's connection repair)
# takes everything written down before it copied the source.
UNRELEASED = 'unreleased.json'
_unreleased_lock = threading.Lock()
# Found by Codex 2026-11-01: the thread lock alone did not hold across processes, and a publish runs in a process of its
# own: a change written down while it cleared the list could be lost. Reading, changing and writing the list now also
# holds a lock on this file, which the system lets go of when its process ends (so it is never left stale).
UNRELEASED_LOCK = 'unreleased.lock'
UNRELEASED_LOCK_WAIT = 30


@contextlib.contextmanager
def _unreleased_file_lock(home, wait=UNRELEASED_LOCK_WAIT):
    home.mkdir(parents=True, exist_ok=True)
    f = open(home / UNRELEASED_LOCK, 'a+b')
    held = False
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                if os.name == 'nt':
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError('等待未发布改动清单的文件锁超时；没有越过锁写入。')
                time.sleep(0.05)
        yield held
    finally:
        try:
            if held:
                if os.name == 'nt':
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        finally:
            f.close()


def unreleased(home=None):
    """Changes to the source not in any published version yet, oldest first: [{at, source, member, build_id, ...}]."""
    try:
        found = json.loads((pathlib.Path(home or app_home()) / UNRELEASED).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    return [e for e in found if isinstance(e, dict)] if isinstance(found, list) else []


def _keep_unreleased(home, change):
    """change(entries) -> the entries to keep. Written whole and replaced, never left half written."""
    home = pathlib.Path(home or app_home())
    with _unreleased_lock, _unreleased_file_lock(home):
        kept = change(unreleased(home))
        path = home / UNRELEASED
        for attempt in range(20):  # the window may be reading the file just then (Windows refuses to replace it)
            try:
                if kept:
                    temp = path.with_suffix('.tmp')
                    temp.write_text(json.dumps(kept, ensure_ascii=False, indent=1), encoding='utf-8')
                    os.replace(temp, path)
                else:
                    path.unlink(missing_ok=True)
                break
            except PermissionError:
                time.sleep(0.05)
            except OSError:
                break
        return kept


def note_unreleased(home=None, **entry):
    return _keep_unreleased(home, lambda found: found + [dict(entry, at=time.time())])


def forget_unreleased(home=None, build_id=None, space_id=None):
    """A change the user rolled back is no longer waiting to go out (build ids are per space)."""
    return _keep_unreleased(home, lambda found: [e for e in found if not (e.get('build_id') == build_id and e.get('space_id') == space_id)])


def rolled_back_unreleased(home=None, build_id=None, space_id=None, **entry):
    """The user rolled a change back (the source is already back). A change still held is simply no longer waiting.
    Found by Codex 2026-11-01: a change already published had nothing to forget, so the rollback itself was never
    published and the button said there was nothing new. Then, or while a publish runs (it may have copied the change
    already), the rollback is written down as a change of its own."""
    home = pathlib.Path(home or app_home())

    def change(found):
        kept = [e for e in found if not (e.get('build_id') == build_id and e.get('space_id') == space_id)]
        if len(kept) == len(found) or publishing(home):
            kept.append(dict(entry, build_id=build_id, space_id=space_id, rolled_back=True, at=time.time()))
        return kept
    return _keep_unreleased(home, change)


def _published_unreleased(home, copied):
    _keep_unreleased(home, lambda found: [e for e in found if float(e.get('at') or 0) > copied or e.get('unfinished')])


# User decision 2026-11-02: a member's change round that was stopped or failed after changing files leaves them half
# done in the source, and a publish copies the whole source. Such a round is written down as unfinished (in the same
# list, with its files); no publish goes out while one is there, the user's button and the watcher's repair alike.
# The user clears it by rolling it back (rolled_back_unreleased forgets it) or by having a member finish it and the
# other review it; only a review that passed calls finish_unfinished. The user never judges half-written code herself.
def note_unfinished(home=None, files=(), **entry):
    return _keep_unreleased(home, lambda found: found + [dict(entry, files=sorted(files)[:50], unfinished=True, at=time.time())])


def unfinished(home=None, source=None):
    """The half-done change rounds that hold back every publish (of that source, when given)."""
    def same(e):
        if source is None or not e.get('source'):
            return True
        try:
            return pathlib.Path(e['source']).resolve() == pathlib.Path(source).resolve()
        except (OSError, ValueError):
            return str(e['source']) == str(source)
    return [e for e in unreleased(home) if e.get('unfinished') and same(e)]


def finish_unfinished(home=None, build_id=None, space_id=None, reviewed_by=None, how=None):
    """A member finished that round and the review of it passed: an ordinary held change from now on. -> entries finished.
    reviewed_by: who confirmed it (user 2026-11-13: a round finished later in ordinary conversation kept blocking every
    publish). Written next to the change, so the record never pretends a review nobody did."""
    done = []

    def change(found):
        for e in found:
            if e.get('unfinished') and e.get('build_id') == build_id and e.get('space_id') == space_id:
                e.pop('unfinished')
                e['at'] = time.time()  # after any copy already taken: it goes out with the next publish
                if reviewed_by:
                    e['reviewed_by'] = str(reviewed_by)[:40]
                    e['reviewed_at'] = time.time()
                    e['reviewed_how'] = how or '用户确认已经做完并审过'
                done.append(e)
        return found
    _keep_unreleased(home, change)
    return done


def unfinished_text(entries):
    """What the user reads when a publish is held back (names are filled in by the caller when it knows them)."""
    parts = []
    for e in entries:
        files = list(e.get('files') or [])
        parts.append(f"{e.get('label') or e.get('member') or '有成员'} 改到一半停了："
                     + ('、'.join(files[:5]) + (' 等' if len(files) > 5 else '') if files else '改动的文件没有记下'))
    return '；'.join(parts) + '。先退回或让成员接着做完，再发布。'


def _latest_change(source):
    newest = 0
    for part in (CODE, 'tests', 'tools'):
        for p in _files(pathlib.Path(source) / part).values():
            try:
                newest = max(newest, p.stat().st_mtime)
            except OSError:
                pass  # removed meanwhile
    return newest


def _settle(source, quiet, limit=SETTLE_LIMIT):
    """Waits until nothing in the source changed for `quiet` seconds (at most `limit`). -> seconds waited."""
    began = time.time()
    while quiet > 0 and time.time() - began < limit:
        idle = time.time() - _latest_change(source)
        if idle >= quiet:
            break
        time.sleep(max(0.05, min(SETTLE_POLL, quiet - idle, limit - (time.time() - began))))
    return round(time.time() - began)


def _digest(work):
    """What a candidate is made of: code (but its version number), tests and auxiliary tools."""
    h = hashlib.sha256()
    for part in VERSION_PARTS:
        for rel, p in _files(pathlib.Path(work) / part).items():
            if not (part == CODE and rel == 'version.py'):
                h.update(f'{part}/{rel}\0{_sha(p)}\n'.encode('utf-8'))
    return h.hexdigest()


COPY_TRIES = 5  # copies of the source tried before giving up on one that holds still


def _steady_copy(source, work):
    """Copies code, tests and auxiliary tools, then compares copy and source file by file; anything changed
    meanwhile means copying again (found by Codex 2026-11-02: chat rounds edit the source without any lock, and a
    copy held a.py from before a change and b.py from after it). No one is held up. Returns (time the copy began,
    its digest), or (time, None) when the source never held still."""
    for _ in range(COPY_TRIES):
        shutil.rmtree(work, ignore_errors=True)
        copied = time.time()  # changes written down before this are in the copy
        try:
            shutil.copytree(source / CODE, work / CODE, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            for part in VERSION_PARTS[1:]:
                if (source / part).is_dir():
                    shutil.copytree(source / part, work / part, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            digest = _digest(work)
            if _digest(source) == digest:
                return copied, digest
        except (OSError, shutil.Error):
            pass  # a file removed or held open mid-copy: the source is changing, try again
    return copied, None


def _log_line(home, what):
    try:
        with (pathlib.Path(home) / LOG).open('a', encoding='utf-8') as f:
            f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}  {what}".replace('\n', ' ') + '\n')
    except OSError:
        pass


def short_detail(detail, limit=1500):
    """A failed publish's detail for the window: the first line says why, only the test output after it is cut
    (found 2026-11-11: keeping the last 1500 characters showed "有全部通过，未发布" with "测试没" cut off)."""
    text = str(detail or '')
    if len(text) <= limit:
        return text
    head, _, rest = text.partition('\n')
    head = head[:200]
    return head + '\n…\n' + rest[len(rest) - (limit - len(head) - 3):]


def _log(home, result, note, waited=0):
    if result.get('skipped'):
        what = f"跳过：和已发布的 {result['version']} 一样"
    elif result.get('ok'):
        what = f"发布了 {result['version']}"
        if (result.get('tests') or {}).get('retried'):
            what += f"  有测试第一次没过、重跑后通过，第一次的报错原文在 {RETRIED_LOG}"
    else:
        lines = str(result.get('detail') or '').strip().splitlines()
        first = (lines or [''])[0][:200]
        failed = next((line for line in reversed(lines) if line.startswith('FAILED')), '')
        what = f"没有发布（{result.get('stage')}）" + (f"：{first}" if first else '')
        for line in lines:
            if line.startswith(('FAIL: ', 'ERROR: ')):
                what += f'  {line}'
        if failed and failed != first:
            what += f'  {failed}'
    _log_line(home, what + (f"  冷静期 {waited} 秒" if waited else '') + (f"  {note[:120]}" if note else ''))


def publish(source=SOURCE, home=None, python=None, run_tests=True, note='', exam=True, wait=LOCK_WAIT, settle=0):
    """Returns {'ok': True, 'version': ...} or {'ok': False, 'stage': ..., 'detail': ...}; {'ok': True, 'skipped': True,
    'version': ...} when that version already has this source. settle: seconds the source must stay unchanged first.
    If another publish is running, waits up to `wait` seconds for it to end, then publishes."""
    source, home = pathlib.Path(source), pathlib.Path(home or app_home())
    if not (source / CODE / '__init__.py').is_file():
        return {'ok': False, 'stage': 'source', 'detail': '这里不是 MemoryNet 源码文件夹：' + str(source)}
    home.mkdir(parents=True, exist_ok=True)
    # Found 2026-10-28: a publish cut off midway left no line at all, so "never started" and "cut off" looked the same.
    # A "开始发布" with no result after it was cut off.
    _log_line(home, f"开始发布（进程 {os.getpid()}）" + (f"  {note[:120]}" if note else ''))
    held = _held_back(source, home)
    if held:
        _log(home, held, note)
        return held
    waited = _settle(source, settle)
    result = _publish(source, home, python, run_tests, note, exam, wait)
    _log(home, result, note, waited)
    return result


def _held_back(source, home):
    """A publish refused because a change round was left half done (note_unfinished), else None."""
    entries = unfinished(home, source)
    if not entries:
        return None
    return {'ok': False, 'stage': 'unfinished', 'detail': '有改到一半的改动，这次没有发布。' + unfinished_text(entries),
            'unfinished': entries}


# (11-15, user: "每次都被这个傻逼东西挡住". A background full suite used to run ahead of time while the members were
#  idle, for the publish to reuse. It raced the publish's own run, threw finished runs away on its idle re-check and
#  looped; removed with release_background.py. A publish runs its own gate; a matching receipt is still reused.)
def _checked_tests(command, work, home, env):
    """A cache hit needs no machine-wide test slot. A miss still enters the original guarded full-suite path."""
    from . import testjobs
    probe = list(command)
    probe[4] = '--reuse-copy'  # older candidates reject an unknown flag instead of silently running a full suite
    began = time.monotonic()
    result = testjobs.run_process(probe, cwd=work, env=env, capture_output=True, timeout=TEST_TIMEOUT, **_flags())
    if result.returncode == 0:
        from .testproof import atomic
        atomic(pathlib.Path(home) / TIMING, {'tests': round(time.monotonic() - began), 'tests_wait': 0, 'reused': True})
        return result
    # Unknown probe errors are misses too, never a pass and never a reason to omit tests.
    return _candidate_tests(command, work, home, env)


def _candidate_tests(command, work, home, env):
    """Admission is outside the execution timeout. Keep waiting and execution clocks separate."""
    from . import testjobs, testproof
    queued = time.monotonic()
    owner = os.getpid()
    def show(text):
        testjobs.queue_status(home, owner, text)
    slot = testjobs.full_slot(show) if (work / 'tests/test_memorynet.py').is_file() else contextlib.nullcontext()
    with slot:
        began, reused = time.monotonic(), False
        waited = began - queued
        testjobs.queue_status(home, owner, '已取得全机全套测试名额。', wait_seconds=waited)
        try:
            probe = list(command)
            probe[4] = '--reuse-copy'
            result = testjobs.run_process(probe, cwd=work, env=env, capture_output=True, timeout=TEST_TIMEOUT, **_flags())
            reused = result.returncode == 0
            return result if reused else testjobs.run_process(command, cwd=work, env=env, capture_output=True,
                                                             timeout=TEST_TIMEOUT, **_flags())
        finally:
            try:
                testproof.atomic(home / TIMING, {'tests': round(time.monotonic() - began),
                                                'tests_wait': round(waited, 3), 'reused': reused})
            except OSError:
                pass  # Advisory timing must not turn a successful test into a failed publish.


def _publish(source, home, python, run_tests, note, exam, wait):
    python = console_python(python or sys.executable)
    lock = home / 'release.lock'
    if not _wait_lock(lock, wait):
        detail = (f'等了 {wait // 60} 分钟，上一次发布还没结束，这次没有发布。再改一处或重新发布即可。' if wait >= 60
                  else '已有一次发布在进行，这次没有发布。')
        return {'ok': False, 'stage': 'lock', 'detail': detail}
    staging = None
    try:
        staging = pathlib.Path(tempfile.mkdtemp(prefix='release-', dir=home))
        held = _held_back(source, home)  # again after the wait: a round may have stopped half done meanwhile
        if held:
            return held
        _progress(home, 'copy')
        runtime, _ = sync_runtime(source, home)
        version = next_version(home)
        work = staging / 'src'
        copied, digest = _steady_copy(source, work)
        if digest is None:
            return {'ok': False, 'stage': 'unstable',
                    'detail': f'复制源码时一直有文件在改（试了 {COPY_TRIES} 次），没能拿到稳定的一份，这次没有发布。稍后再点发布即可。'}
        # A missing test tree is a broken candidate, never permission to skip the release gate.
        if run_tests and not (work / 'tests').is_dir():
            return {'ok': False, 'stage': 'tests', 'detail': '候选副本缺少 tests 测试目录，无法验证，这次没有发布。'}
        last = (read_state(home).get('history') or [{}])[-1]
        if last.get('digest') == digest and (home / 'versions' / str(last.get('version')) / CODE).is_dir():
            _published_unreleased(home, copied)
            return {'ok': True, 'skipped': True, 'version': last['version'], 'tests': {'ran': False}}
        # The release number is written here, overwriting whatever the source says.
        (work / CODE / 'version.py').write_text(
            candidate_version(version), encoding='utf-8')
        from . import testproof
        env = testproof.environment(runtime)
        # (11-15, user: 20 minutes a publish, again after every fix.) The publish gate leaves out the yard page tests
        # (Edge, GPU, the whole yard baked): whoever changes the yard runs them before handing in, the reviewer again.
        env[GATE] = '1'
        tests = {'ran': False}
        yard = yard_digest(work)
        if run_tests:
            _progress(home, 'tests')
            try:
                r = _checked_tests([python, '-B', '-m', f'{CODE}.testrun', '--checked-copy',
                                      str(work), str(home / 'test-proofs'), str(staging / 'test-report.json'),
                                      '1', str(home), str(os.getpid())], work, home, env)
            except subprocess.TimeoutExpired:
                return {'ok': False, 'stage': 'tests', 'detail': f'测试超过 {TEST_TIMEOUT // 60} 分钟仍未结束，未发布。'}
            out = (r.stdout + r.stderr).decode('utf-8', 'replace')
            summary = next((line for line in reversed(out.splitlines()) if line.startswith(('OK', 'FAILED'))), '')
            # The closing summary is the last "Ran": groups' own outputs (failed or retried) come before it.
            ran = (re.findall(r'(?m)^Ran (\d+) test', out) or [None])[-1]
            tests = {'ran': True, 'count': int(ran) if ran else 0, 'summary': summary, 'yard_skipped': False}
            try:
                test_report = json.loads((staging / 'test-report.json').read_text(encoding='utf-8'))
                tests.update(reused=bool(test_report.get('reused')), proof=test_report.get('proof'),
                             yard_skipped=test_report.get('scope') == 'gate')
            except (OSError, ValueError, TypeError):
                tests['reused'] = False
            if r.returncode:
                names = [line for line in out.splitlines() if line.startswith(('FAIL: ', 'ERROR: '))]
                kept = home / LAST_OUTPUT  # the whole output: the dialog only has room for its end
                try:
                    kept.write_text(out, encoding='utf-8')
                    where = '\n完整输出：' + str(kept)
                except OSError:
                    where = ''
                return {'ok': False, 'stage': 'tests', 'detail': '测试没有全部通过，未发布。\n' + out[-3000:] + '\n'
                        + '\n'.join(names) + where, 'tests': tests}
            if _keep_retried(home, version, out):
                tests['retried'] = True
        exam_result = {'ran': False, 'why': '管家考试已删除'}
        _progress(home, 'verify')
        smoke = subprocess.run([python, '-B', '-c', 'import memorynet.app, memorynet.groupchat, memorynet.version as v; print(v.VERSION)'],
                               cwd=work, env=env, capture_output=True, timeout=120, **_flags())
        if smoke.returncode or smoke.stdout.decode().strip() != version:
            return {'ok': False, 'stage': 'import', 'detail': '新版本无法载入，未发布。\n' + smoke.stderr.decode('utf-8', 'replace')[-2000:]}
        if (work / CODE / 'builtin_check.py').is_file():
            # what ships with Leswi, from this copy and the runtime it will use, on an empty data folder
            problem = runtime_problem(runtime, work / CODE)
            if not problem:
                clean = staging / 'clean-data'
                clean.mkdir()
                try:
                    checked = subprocess.run([python, '-B', '-m', f'{CODE}.builtin_check'], cwd=work,
                                             env=dict(env, LOCALAPPDATA=str(clean)), capture_output=True, timeout=180, **_flags())
                    found = json.loads(checked.stdout.decode('utf-8', 'replace').strip().splitlines()[-1])
                    problem = '' if checked.returncode == 0 and found.get('ok') else '；'.join(found.get('problems') or ['检查没通过'])
                except subprocess.TimeoutExpired:
                    problem = '启动检查超过 3 分钟没结束'
                except (ValueError, IndexError, AttributeError):
                    problem = '检查没有结果：' + checked.stderr.decode('utf-8', 'replace')[-1000:]
            if problem:
                return {'ok': False, 'stage': 'builtin', 'detail': '软件自带的插件在新版里用不了，未发布。\n' + problem}
        target = home / 'versions' / version
        if target.exists():
            return {'ok': False, 'stage': 'version', 'detail': f'版本文件夹 {version} 已存在，未覆盖。'}
        target.mkdir(parents=True)
        shutil.copytree(work / CODE, target / CODE)
        manifest = {'version': version, 'created': datetime.datetime.now().isoformat(timespec='seconds'), 'source': str(source),
                    'note': note, 'tests': tests, 'files': {rel: _sha(p) for rel, p in _files(target).items()}}
        expected = {rel: _sha(p) for rel, p in _files(work / CODE).items()}
        if {rel[len(CODE) + 1:]: h for rel, h in manifest['files'].items()} != expected:
            shutil.rmtree(target, ignore_errors=True)
            return {'ok': False, 'stage': 'verify', 'detail': '复制后的文件与测试过的文件不一致，未发布。'}
        (target / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding='utf-8')
        state = read_state(home)
        state['pending'] = version
        entry = {'version': version, 'published': manifest['created'], 'note': note, 'digest': digest}
        if tests.get('ran'):
            entry['yard'] = yard      # informational only; never used to omit release tests
        state.setdefault('history', []).append(entry)
        write_state(home, state)
        _published_unreleased(home, copied)
        return {'ok': True, 'version': version, 'tests': tests, 'exam': exam_result, 'folder': str(target)}
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
        (home / PROGRESS).unlink(missing_ok=True)
        _drop_lock(lock)


# Found 2026-10-28: publishing ran on a thread inside Leswi, so closing Leswi during the several minutes of tests
# silently cut it off, and the next start was still the old version. Now it runs in a process of its own that goes on
# after Leswi closes; its result is written to a report, and a Leswi that was closed meanwhile tells it on the next start.
REPORTS = 'publish-reports'  # not "release-*": those are staging folders, removed with a stale lock
_mine = set()  # reports this Leswi is waiting for itself
_mine_lock = threading.Lock()


def publishing(home=None):
    """Unknown ownership stays protected; neither a file age nor a query failure proves exit."""
    lock = pathlib.Path(home or app_home()) / 'release.lock'
    try:
        return _owner_alive(_lock_owner(lock))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True


def _write_report(path, result):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(result, ensure_ascii=False, default=str), encoding='utf-8')
    os.replace(temp, path)


def reports_being_written(home=None):
    """A publish that has just finished may not have written its result yet: its lock goes first, the result a moment
    later. Found 2026-11-01: a Leswi opened during a publish looked in that gap, found nothing and never told the user
    the publish had failed. -> True while a result is on its way (its .err exists, its .json does not yet)."""
    folder = pathlib.Path(home or app_home()) / REPORTS
    with _mine_lock:
        mine = set(_mine)
    return any(not err.with_suffix('.json').exists() and str(err.with_suffix('.json')) not in mine
               for err in (folder.glob('*.err') if folder.is_dir() else []))


def take_reports(home=None, space_id=None):
    """Finished publishes nobody has told the user about yet (Leswi was closed while they ran); each is told once."""
    found = []
    folder = pathlib.Path(home or app_home()) / REPORTS
    with _mine_lock:
        mine = set(_mine)
    for path in sorted(folder.glob('*.json')) if folder.is_dir() else []:
        if str(path) in mine:
            continue
        try:
            result = json.loads(path.read_text(encoding='utf-8'))
            if space_id is not None and result.get('space_id') not in (None, space_id):
                continue
            found.append(result)
        except (OSError, ValueError):
            continue
        path.unlink(missing_ok=True)
    for err in folder.glob('*.err') if folder.is_dir() else []:  # what is left of finished ones; a running one keeps its own
        if str(err.with_suffix('.json')) not in mine and not err.with_suffix('.json').exists():
            try:
                err.unlink()
            except OSError:
                pass  # its process is still ending; tidied next time
    return found


def _apart(args, stderr=subprocess.DEVNULL):
    """A process that goes on after Leswi closes, run with this version's code."""
    run = dict(cwd=pathlib.Path(__file__).resolve().parents[1], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr)
    if os.name != 'nt':
        return subprocess.Popen(args, **run)
    base = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP  # its own group, out of any job of Leswi's
    try:
        return subprocess.Popen(args, **run, creationflags=base | subprocess.CREATE_BREAKAWAY_FROM_JOB)
    except OSError:  # the job does not allow breaking away: still a process of its own
        return subprocess.Popen(args, **run, creationflags=base)


def publish_apart(source=SOURCE, home=None, note='', python=None, wait=None, settle=0, member='', space_id='', build_id=None):
    """publish() in its own process, run with this version's code (never the changed source's own release step).
    Waits for it and returns its result; if Leswi closes meanwhile, it carries on and take_reports has the result."""
    home = pathlib.Path(home or app_home())
    home.mkdir(parents=True, exist_ok=True)
    report = home / REPORTS / f'{datetime.datetime.now():%Y%m%d-%H%M%S-%f}-{os.getpid()}.json'
    report.parent.mkdir(parents=True, exist_ok=True)
    # Keep the detached child on the caller's publisher even if the machine's Python path points to an older install.
    boot = ('import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); '
            'runpy.run_module("memorynet.release", run_name="__main__", alter_sys=True)')
    args = [python or sys.executable, '-I', '-B', '-c', boot, str(SOURCE), '--source', str(source), '--home', str(home),
            '--note', note, '--report', str(report), '--member', member, '--space-id', space_id,
            '--build-id', str(build_id or 0)] + (['--wait', str(wait)] if wait is not None else []) \
        + (['--settle', str(settle)] if settle else [])
    errors = report.with_suffix('.err')  # a file, not a pipe: the process may outlive this Leswi
    with _mine_lock:
        _mine.add(str(report))
    try:
        with errors.open('wb') as err:
            proc = _apart(args, stderr=err)
            proc.wait()
        try:
            result = json.loads(report.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            result = {'ok': False, 'stage': 'error', 'detail': f'发布进程意外结束（退出码 {proc.returncode}）。\n'
                      + errors.read_text(encoding='utf-8', errors='replace')[-1500:]}
        report.unlink(missing_ok=True)
        errors.unlink(missing_ok=True)
        return result
    finally:
        with _mine_lock:
            _mine.discard(str(report))


RESTART_WAIT = 120


def restart_after(pid, home=None, python=None):
    """The upgrade button (user request 2026-10-28): once this Leswi (pid) has saved and closed, run the launcher, which
    switches to the pending version and falls back if it does not open. The launcher itself is never changed."""
    launcher = pathlib.Path(home or app_home()) / 'launcher.py'
    if not launcher.is_file():
        raise RuntimeError('找不到启动器，没法自动重新打开。请在托盘里退出 Leswi 再打开，新版本一样会换上。')
    owner = _process_identity(pid)
    code = ('import json, runpy, sys, time\nfrom memorynet.release import _owner_alive\n'
            'owner = json.loads(sys.argv[1])\n'
            'deadline = time.monotonic() + float(sys.argv[3])\n'
            'while owner is not None and _owner_alive(owner):\n'
            '    if time.monotonic() >= deadline:\n'
            '        sys.exit("旧窗口仍在运行，已停止自动重开；请关好窗口后手动打开。")\n'
            '    time.sleep(0.3)\n'
            'sys.argv = [sys.argv[2]]\nrunpy.run_path(sys.argv[0], run_name="__main__")\n')
    return _apart([python or sys.executable, '-B', '-c', code, json.dumps(owner), str(launcher), str(RESTART_WAIT)])


def roll_back(home=None):
    """Make the previous version start next time (user action from settings)."""
    home = pathlib.Path(home or app_home())
    state = read_state(home)
    if not state.get('previous'):
        raise RuntimeError('没有可以退回的上一版本。')
    state['pending'] = state['previous']
    state['pending_reason'] = 'rollback'
    write_state(home, state)
    return state['pending']


def install_launcher(home=None, python=None):
    """The launcher sits outside every version and is never touched by self-upgrade."""
    home = pathlib.Path(home or app_home())
    home.mkdir(parents=True, exist_ok=True)
    shutil.copy2(pathlib.Path(__file__).with_name('launcher.py'), home / 'launcher.py')
    shutil.copy2(pathlib.Path(__file__).with_name('webui') / 'icon.ico', home / 'Leswi.ico')  # for shortcuts
    python =pathlib.Path(python or sys.executable)
    pythonw = python.with_name('pythonw.exe')
    exe = pythonw if pythonw.exists() else python
    (home / 'MemoryNet.cmd').write_text(f'@echo off\r\nstart "" "{exe}" -B "%~dp0launcher.py"\r\n', encoding='utf-8')
    return home / 'MemoryNet.cmd'


def main():
    parser = argparse.ArgumentParser(description='发布 MemoryNet 新版本')
    parser.add_argument('--install', action='store_true', help='同时安装或更新启动器')
    parser.add_argument('--note', default='', help='这一版改了什么')
    parser.add_argument('--source', default=str(SOURCE), help=argparse.SUPPRESS)  # these three: publish_apart
    parser.add_argument('--home', default=None, help=argparse.SUPPRESS)
    parser.add_argument('--report', default=None, help=argparse.SUPPRESS)
    parser.add_argument('--member', default='', help=argparse.SUPPRESS)
    parser.add_argument('--space-id', default='', help=argparse.SUPPRESS)
    parser.add_argument('--build-id', type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument('--wait', type=int, default=LOCK_WAIT, help=argparse.SUPPRESS)
    parser.add_argument('--settle', type=int, default=0, help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        result = publish(source=args.source, home=args.home, note=args.note, wait=args.wait, settle=args.settle)
    except Exception as exc:
        result = {'ok': False, 'stage': 'error', 'detail': str(exc)}
    if args.report:
        result.update(member=args.member, space_id=args.space_id, build_id=args.build_id or None)
        _write_report(args.report, result)
        return
    if args.install:
        print('启动器：', install_launcher())
    print(json.dumps({k: v for k, v in result.items() if k != 'detail'}, ensure_ascii=False))
    if not result['ok']:
        print(result['detail'])
        raise SystemExit(1)


if __name__ == '__main__':
    main()
