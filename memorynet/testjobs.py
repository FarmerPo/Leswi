"""Background jobs with OS-backed waits; FIFO machine-wide test-suite admission."""
import ctypes
import contextlib
import time
import json
import os
import pathlib
import select
import threading
import subprocess
import sys
import tempfile
import uuid

from .testproof import atomic


def queue_root():
    # All installed/development copies and isolated LOCALAPPDATA/TEMP roots share this machine directory.
    return (pathlib.Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'Temp' if os.name == 'nt'
            else pathlib.Path('/tmp')) / 'leswi-full-tests'


def _lock(stream, blocking):
    stream.seek(0)
    if os.name == 'nt':
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))


@contextlib.contextmanager
def _gate(root):
    with (root / 'gate').open('a+b') as stream:
        if not stream.tell():
            stream.write(b'0')
            stream.flush()
        _lock(stream, True)
        yield


def _by_hand(ticket):
    """Refused, with what the user can do herself (Codex 2026-11-13: never guess, always say how to get out)."""
    return ('确认整台电脑上没有那次全套测试留下的进程（任务管理器里看 python、testrun）以后，手动删掉这个票文件：'
            + str(ticket) + '。软件不替你猜。')


def _active(root):
    """Tickets a live keeper holds are queued or running; any other ticket is a keeper that did not come back, and it
    stops every full-suite run on this machine until the user confirms its process and its test tree are gone.
    A ticket is never removed here on a guess: one cut off while it was being written, or one that names no test tree,
    used to be deleted while a process of its tree was still running (Codex 2026-11-13)."""
    active = []
    for ticket in sorted(root.glob('*.ticket')):
        try:
            stream = ticket.open('r+b')
        except OSError:
            active.append(ticket)
            continue
        plain = False
        with stream:
            try:
                _lock(stream, False)
            except OSError:
                active.append(ticket)  # a live keeper holds it: queued or running
                continue
            plain = os.name != 'nt' and stream.read().strip().isdigit()
            if not plain:
                raise RuntimeError('测试守护进程异常退出，尚未确认子树结束；停止派发：' + str(ticket)
                                   + '（发布面板里可以先确认它的进程和子进程都结束了，再清掉这张票；'
                                     '票里没记下测试进程组的、或写着的时候被切断的，' + _by_hand(ticket) + '）')
        # A plain lease on a system without job objects: its owner's OS lock is gone, and nothing about children is
        # recorded there at all, so there is nothing to confirm.
        ticket.unlink(missing_ok=True)
    return active


def _identity():
    """Who holds a lease: the process number alone is reused, its creation time is not."""
    if os.name != 'nt':
        return {'keeper': os.getpid()}
    handle = _open(os.getpid())
    try:
        return {'keeper': os.getpid(), 'stamp': _stamp(handle)}
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _write_record(stream, payload):
    """Rewritten in place and cut to size afterwards, never truncated first: a write cut off halfway must not leave an
    empty or headless ticket, which the queue would release on a guess while a test tree still runs (Codex 2026-11-13).
    A cut-off record still begins with '{', so it is read as a damaged record and refused, not as a lease."""
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    stream.seek(0)
    stream.write(payload)
    if len(payload) < size:
        stream.write(b' ' * (size - len(payload)))  # cover what the longer record left (trailing spaces are harmless)
    stream.flush()
    stream.truncate(len(payload))
    stream.flush()


@contextlib.contextmanager
def _local_slot(write=print, root=None, guarded=False):
    """Private keeper lease; guarded crashes fail closed instead of releasing an unconfirmed tree.
    Yields mark(**values): what this lease started, written into the ticket while its lock is still held, so a
    leftover ticket can be judged (and cleared) without guessing (user 2026-11-13)."""
    root = pathlib.Path(root) if root is not None else queue_root()
    root.mkdir(parents=True, exist_ok=True)
    stream, ticket = None, None
    clean = False
    record = _identity() if guarded else {'keeper': os.getpid()}

    def mark(**values):
        record.update(values)
        if stream is None or stream.closed or not guarded:
            return
        try:
            _write_record(stream, json.dumps(record).encode())
        except OSError:
            pass  # the ticket is only what a recovery reads; the lock is what admits

    try:
        with _gate(root):
            sequence = max([time.time_ns()] + [int(p.name.split('-')[0]) + 1 for p in root.glob('*.ticket')])
            ticket = root / f'{sequence:020d}-{uuid.uuid4().hex}.ticket'
            stream = ticket.open('x+b')
            try:
                stream.write((json.dumps(record) if guarded else str(os.getpid())).encode())
                stream.flush()
            except OSError:
                # Nothing was started under this lease yet, so nothing can be running behind it: it is removed here
                # instead of blocking the machine on a ticket that names nobody (Codex 2026-11-13).
                stream.close()
                ticket.unlink(missing_ok=True)
                raise
            _lock(stream, False)
        previous = None
        while True:
            with _gate(root):
                active = _active(root)
                position = active.index(ticket)
            if not position:
                write('已取得全机全套测试名额；同一时间只运行一个全套。')
                break
            if position != previous:
                write(f'全套排队：第 {position} 位（前面还有 {position} 个全套）。')
                previous = position
            time.sleep(0.2)
        yield mark
        clean = True
    finally:
        if stream is not None:
            with _gate(root):
                stream.close()
                if clean or not guarded:
                    ticket.unlink(missing_ok=True)


# A separate keeper retains the admission lock until Windows confirms the job is empty.
# The executor never owns the keeper's stdin in any child (close_fds); killing it closes the pipe.
_SLOT_ENV = 'LESWI_TEST_SLOT_JOB'
_slot_job = None


def _kernel():
    from ctypes import wintypes as w
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    signatures = {
        'CreateJobObjectW': (w.HANDLE, [ctypes.c_void_p, w.LPCWSTR]),
        'OpenJobObjectW': (w.HANDLE, [w.DWORD, w.BOOL, w.LPCWSTR]),
        'CloseHandle': (w.BOOL, [w.HANDLE]),
        'SetInformationJobObject': (w.BOOL, [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]),
        'QueryInformationJobObject': (w.BOOL, [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p]),
        'TerminateJobObject': (w.BOOL, [w.HANDLE, w.UINT]),
        'IsProcessInJob': (w.BOOL, [w.HANDLE, w.HANDLE, ctypes.POINTER(w.BOOL)]),
        'GetCurrentProcess': (w.HANDLE, []),
        'CreateIoCompletionPort': (w.HANDLE, [w.HANDLE, w.HANDLE, ctypes.c_size_t, w.DWORD]),
        'GetQueuedCompletionStatus': (w.BOOL, [w.HANDLE, ctypes.POINTER(w.DWORD), ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_void_p), w.DWORD]),
        'InitializeProcThreadAttributeList': (w.BOOL, [ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_size_t)]),
        'UpdateProcThreadAttribute': (w.BOOL, [ctypes.c_void_p, w.DWORD, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]),
        'DeleteProcThreadAttributeList': (None, [ctypes.c_void_p]),
    }
    for name, (result, args) in signatures.items():
        fn = getattr(k, name)
        fn.restype, fn.argtypes = result, args
    return k


class _WinJob:
    def __init__(self, name=None, existing=False):
        from ctypes import wintypes as w
        self.k, self.name, self.handle, self.port = _kernel(), name, None, None
        if existing:
            self.handle = self.k.OpenJobObjectW(0x1f003f, False, name)
        else:
            self.handle = self.k.CreateJobObjectW(None, name)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        if existing:
            return
        try:
            # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, with the native pointer alignment.
            class Basic(ctypes.Structure):
                _fields_ = [('process_time', ctypes.c_int64), ('job_time', ctypes.c_int64), ('flags', w.DWORD),
                            ('min_ws', ctypes.c_size_t), ('max_ws', ctypes.c_size_t), ('active', w.DWORD),
                            ('affinity', ctypes.c_size_t), ('priority', w.DWORD), ('scheduling', w.DWORD)]
            class Limits(ctypes.Structure):
                _fields_ = [('basic', Basic), ('io', ctypes.c_uint64 * 6), ('memory', ctypes.c_size_t * 4)]
            limits = Limits()
            limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE; no breakaway
            if not self.k.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise ctypes.WinError(ctypes.get_last_error())
            self.port = self.k.CreateIoCompletionPort(ctypes.c_void_p(-1), None, 0, 1)
            if not self.port:
                raise ctypes.WinError(ctypes.get_last_error())
            pair = (ctypes.c_void_p * 2)(1, self.port)
            if not self.k.SetInformationJobObject(self.handle, 7, pair, ctypes.sizeof(pair)):
                raise ctypes.WinError(ctypes.get_last_error())
        except BaseException:
            self.close()
            raise

    def active(self):
        # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION: four LARGE_INTEGERs, four DWORDs.
        data = (ctypes.c_uint64 * 6)()
        if not self.k.QueryInformationJobObject(self.handle, 1, data, ctypes.sizeof(data), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return ctypes.cast(data, ctypes.POINTER(ctypes.c_uint32))[10]

    def stop(self):
        from ctypes import wintypes as w
        if not self.k.TerminateJobObject(self.handle, 1):
            raise ctypes.WinError(ctypes.get_last_error())
        # Event-driven, not PID polling. No admission release on a timeout or an unconfirmed drain.
        while self.active():
            code, key, value = w.DWORD(), ctypes.c_size_t(), ctypes.c_void_p()
            if not self.k.GetQueuedCompletionStatus(self.port, ctypes.byref(code), ctypes.byref(key), ctypes.byref(value), 0xffffffff):
                raise ctypes.WinError(ctypes.get_last_error())

    def contains_self(self):
        from ctypes import wintypes as w
        inside = w.BOOL()
        if not self.k.IsProcessInJob(self.k.GetCurrentProcess(), self.handle, ctypes.byref(inside)):
            raise ctypes.WinError(ctypes.get_last_error())
        return bool(inside.value)

    def close(self):
        for attr in ('handle', 'port'):
            handle = getattr(self, attr)
            if handle:
                self.k.CloseHandle(handle)
                setattr(self, attr, None)


class _TreePopen(subprocess.Popen):
    """Popen pipes/communicate, but CreateProcess atomically assigns the process to its jobs."""
    def __init__(self, *args, jobs, token=None, **kwargs):
        self._jobs, self._token = jobs, token
        super().__init__(*args, **kwargs)

    def _execute_child(self, args, executable, preexec_fn, close_fds, pass_fds, cwd, env, startupinfo,
                       creationflags, shell, p2cread, p2cwrite, c2pread, c2pwrite, errread, errwrite, *unused):
        from ctypes import wintypes as w
        import _winapi
        if shell or startupinfo is not None or pass_fds or preexec_fn is not None:
            raise ValueError('受管测试只支持直接执行，不支持 shell/startupinfo/pass_fds。')
        class Startup(ctypes.Structure):
            _fields_ = [('cb', w.DWORD), ('reserved', w.LPWSTR), ('desktop', w.LPWSTR), ('title', w.LPWSTR),
                        ('x', w.DWORD), ('y', w.DWORD), ('xs', w.DWORD), ('ys', w.DWORD), ('xc', w.DWORD),
                        ('yc', w.DWORD), ('fill', w.DWORD), ('flags', w.DWORD), ('show', w.WORD),
                        ('reserved_size', w.WORD), ('reserved2', ctypes.c_void_p),
                        ('stdin', w.HANDLE), ('stdout', w.HANDLE), ('stderr', w.HANDLE), ('attributes', ctypes.c_void_p)]
        class Process(ctypes.Structure):
            _fields_ = [('process', w.HANDLE), ('thread', w.HANDLE), ('pid', w.DWORD), ('tid', w.DWORD)]
        k = _kernel()
        k.CreateProcessW.argtypes = [w.LPCWSTR, w.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, w.BOOL, w.DWORD,
                                    ctypes.c_void_p, w.LPCWSTR, ctypes.POINTER(Startup), ctypes.POINTER(Process)]
        k.CreateProcessW.restype = w.BOOL
        create = k.CreateProcessW
        prefix = ()
        if self._token is not None:
            create = ctypes.WinDLL('advapi32', use_last_error=True).CreateProcessAsUserW
            create.argtypes, create.restype = [w.HANDLE, *k.CreateProcessW.argtypes], w.BOOL
            prefix = (self._token,)
        size = ctypes.c_size_t()
        handles = list(dict.fromkeys(int(h) for h in (p2cread, c2pwrite, errwrite) if h != -1))
        attrs, initialized = None, False
        try:
            k.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(size))
            attrs = ctypes.create_string_buffer(size.value)
            if not k.InitializeProcThreadAttributeList(attrs, 2, 0, ctypes.byref(size)):
                raise ctypes.WinError(ctypes.get_last_error())
            initialized = True
            jobs = (w.HANDLE * len(self._jobs))(*(j.handle for j in self._jobs))
            inherited = (w.HANDLE * len(handles))(*handles)
            for kind, values in ((0x2000d, jobs), (0x20002, inherited)):
                if len(values) and not k.UpdateProcThreadAttribute(attrs, 0, kind, values, ctypes.sizeof(values), None, None):
                    raise ctypes.WinError(ctypes.get_last_error())
            si, pi = Startup(), Process()
            si.cb, si.attributes = ctypes.sizeof(si), ctypes.addressof(attrs)
            if -1 not in (p2cread, c2pwrite, errwrite):
                si.flags = 0x100  # STARTF_USESTDHANDLES
                si.stdin, si.stdout, si.stderr = int(p2cread), int(c2pwrite), int(errwrite)
            command = ctypes.create_unicode_buffer(args if isinstance(args, str) else subprocess.list2cmdline(args))
            block = None if env is None else ctypes.create_unicode_buffer('\0'.join(f'{key}={value}' for key, value in sorted(env.items(), key=lambda pair: pair[0].upper())) + '\0\0')
            sys.audit('subprocess.Popen', executable, command.value, cwd, env)
            if not create(*prefix, executable, command, None, None, bool(handles), creationflags | 0x80000 | 0x400,
                          block, str(cwd) if cwd is not None else None, ctypes.byref(si), ctypes.byref(pi)):
                raise ctypes.WinError(ctypes.get_last_error())
            self._child_created, self.pid = True, pi.pid
            self._handle = subprocess.Handle(pi.process)
            _winapi.CloseHandle(pi.thread)
        finally:
            if initialized:
                k.DeleteProcThreadAttributeList(attrs)
            self._close_pipe_fds(p2cread, p2cwrite, c2pread, c2pwrite, errread, errwrite)


def _communicate(proc, timeout, cancel):
    if cancel is None:
        return proc.communicate(timeout=timeout)
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        cancel()  # Raising cancels the whole owned process tree, not just the parent.
        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining <= 0:
            raise subprocess.TimeoutExpired(proc.args, timeout)
        try:
            return proc.communicate(timeout=min(0.5, remaining) if remaining is not None else 0.5)
        except subprocess.TimeoutExpired:
            pass


def run_process(args, **kwargs):
    """Every Windows test command has a nested job, including its browsers and grandchildren."""
    cancel = kwargs.pop('cancel', None)
    if os.name != 'nt':
        if cancel is None:
            return subprocess.run(args, **kwargs)
        timeout = kwargs.pop('timeout', None)
        if kwargs.pop('capture_output', False):
            kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        with subprocess.Popen(args, start_new_session=True, **kwargs) as proc:
            try:
                stdout, stderr = _communicate(proc, timeout, cancel)
                return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)
            finally:
                import signal
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.communicate()
    tree = _WinJob()
    try:
        env = dict(kwargs.pop('env', os.environ))
        if _slot_job is not None:
            env[_SLOT_ENV] = _slot_job.name
        elif _admitted():
            env[_SLOT_ENV] = os.environ[_SLOT_ENV]
        timeout = kwargs.pop('timeout', None)
        capture = kwargs.pop('capture_output', False)
        if capture:
            kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        jobs = ([_slot_job] if _slot_job is not None else []) + [tree]
        with _TreePopen(args, jobs=jobs, env=env, **kwargs) as proc:
            try:
                stdout, stderr = _communicate(proc, timeout, cancel)
            except BaseException:
                tree.stop()
                proc.communicate()
                raise
            finally:
                tree.stop()
            return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)
    finally:
        tree.close()


def _admitted():
    name = os.environ.get(_SLOT_ENV)
    if os.name != 'nt' or not name:
        return False
    try:
        job = _WinJob(name, existing=True)
    except OSError:
        return False
    try:
        return job.contains_self()
    finally:
        job.close()


def _keep_slot(root):
    def send(data):
        try:
            print(json.dumps(data), flush=True)
        except (BrokenPipeError, OSError):
            pass  # an executor killed while queued still needs its empty lease cleaned up
    def emit(text):
        send({'text': text})
    with _local_slot(emit, root, guarded=True) as mark:
        tree = _WinJob('Local\\LeswiSuite-' + uuid.uuid4().hex)
        try:
            mark(job=tree.name)  # so a leftover ticket can have its test tree checked before anyone clears it
            send({'job': tree.name})
            sys.stdin.buffer.read()  # release request OR executor death, no polling
        finally:
            tree.stop()  # lock is still held until active count is zero
            tree.close()


@contextlib.contextmanager
def full_slot(write=print, root=None):
    """Keeper owns the lease, the executor only borrows its Windows Job Object."""
    global _slot_job
    if root is None and _admitted():
        yield
        return
    if os.name != 'nt':
        with _local_slot(write, root):
            yield
        return
    command = [sys.executable, '-B', '-m', 'memorynet.testjobs', '--keep-slot', str(root or queue_root())]
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            encoding='utf-8', text=True, creationflags=0x08000000,
                            env=dict(os.environ, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1'))
    old, tree = _slot_job, None
    try:
        for line in proc.stdout:
            data = json.loads(line)
            if 'text' in data:
                write(data['text'])
            if 'job' in data:
                tree = _WinJob(data['job'], existing=True)
                _slot_job = tree
                break
        if tree is None:
            raise RuntimeError('测试名额守护进程未能启动：' + proc.stderr.read())
        yield
    finally:
        _slot_job = old
        if tree is not None:
            tree.close()
        proc.stdin.close()
        code = proc.wait()  # keeper terminates the complete tree, waits for zero, then releases the ticket
        detail = proc.stderr.read()
        proc.stdout.close()
        proc.stderr.close()
        if code:
            raise RuntimeError('无法确认测试子进程已结束：' + detail)


def _stamp(handle):
    from ctypes import wintypes
    values = [wintypes.FILETIME() for _ in range(4)]
    if not ctypes.windll.kernel32.GetProcessTimes(handle, *[ctypes.byref(v) for v in values]):
        raise OSError('不能确认后台测试进程。')
    return (values[0].dwHighDateTime << 32) | values[0].dwLowDateTime


def _open(pid):
    """A handle to that process number. ProcessLookupError only when the system says there is no such process; any
    other failure (access denied, ...) is an OSError: it is never evidence that the process ended (Codex 2026-11-13)."""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x100000 | 0x1000, False, pid)
    if not handle:
        error = ctypes.get_last_error()
        if error in (87, 1168):  # invalid process number / no such process
            raise ProcessLookupError('测试进程已经结束（' + str(pid) + '）。')
        raise OSError(error, '查不到测试进程 ' + str(pid) + ' 是否还在（'
                      + ctypes.FormatError(error).strip() + '），不能当成它已经结束。')
    return ctypes.c_void_p(handle)


def _running(pid):
    """True, False, or None when it cannot be looked at. Anything but a confirmed exit counts as alive."""
    if type(pid) is not int or pid <= 0:
        return False
    if os.name != 'nt':
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            return None  # cannot look at it: never evidence that it ended
        return True
    try:
        handle = _open(pid)
    except ProcessLookupError:
        return False
    except OSError:
        return None  # cannot look at it: never evidence that it ended
    try:
        state = ctypes.windll.kernel32.WaitForSingleObject(handle, 0)
        if state == 0:
            return False
        return True if state == 258 else None
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


# What a keeper can really have written (Codex 2026-11-13, third review). A Windows process number is a DWORD: a larger
# one is cut down by the system call (2**32 became 0, "no such process"). A start time is a FILETIME: never negative and
# within signed 64 bits. Anything outside is a damaged record, refused like a missing field.
_PID_MAX = 0xFFFFFFFF if os.name == 'nt' else 0x7FFFFFFF
_STAMP_MAX = 0x7FFFFFFFFFFFFFFF


def _whole(value, top):
    return type(value) is int and 0 < value <= top


def _leftover(ticket):
    """A ticket whose keeper is gone (it no longer holds the ticket's lock), and what it says about its test tree.
    None while a live keeper holds it: such a ticket is simply queued or running.
    Nothing is cleared on a guess (user 2026-11-13): the record must name a process that is confirmed gone AND a test
    tree that is confirmed empty. Anything a damaged record leaves unsaid — no keeper, no start time, no test tree (old
    format: only a process number) — is refused with what to do by hand, never taken as ended (Codex 2026-11-13), and a
    reused process number no longer skips the tree check either."""
    try:
        stream = ticket.open('r+b')
    except OSError:
        return None
    with stream:
        try:
            _lock(stream, False)
        except OSError:
            return None
        raw = stream.read()
    item = {'ticket': ticket.name, 'keeper': None, 'alive': False, 'tree': None, 'can_clear': False, 'why': ''}
    if os.name != 'nt' and raw.strip().isdigit():
        return None  # a plain lease on a system without job objects: _active deals with it, nothing to confirm here
    try:
        data = json.loads(raw.decode('utf-8'))
        if not isinstance(data, dict):
            raise ValueError
    except (UnicodeDecodeError, ValueError):
        return dict(item, why='这张票写着的时候被切断了，读不出它记的是哪个进程、哪个测试进程组。' + _by_hand(ticket))
    keeper = data.get('keeper')
    if not _whole(keeper, _PID_MAX):
        # A keeper always writes its own number: a record without one is damaged, and nothing in it says which process
        # to confirm gone. The tree alone must never clear it (Codex 2026-11-13: a ticket with a missing, null or
        # string keeper skipped the holder check and was deleted on the strength of its tree name alone).
        return dict(item, tree='unknown',
                    why='这张票里没有记下是哪个进程（缺了这一项，或者写坏了），查不出它启动的测试还有没有在跑，'
                        '不能只凭它记的进程组名字就清掉。' + _by_hand(ticket))
    item['keeper'] = keeper
    state = _running(keeper)
    if state is None:
        return dict(item, why=f'没查到票里记的进程 {keeper} 是否还在，不能当成它已经结束。')
    if state:
        stamp = data.get('stamp')
        if not _whole(stamp, _STAMP_MAX):
            return dict(item, tree='unknown', alive=True,
                        why=f'票里记的进程 {keeper} 还在运行，可票里没记下它是什么时候启动的，认不出它是不是这张票的'
                            f'守护进程（进程号会被别的程序复用）。' + _by_hand(ticket))
        try:
            same = _stamp_of(keeper) == stamp
        except OSError:
            return dict(item, tree='unknown', why=f'票里记的进程 {keeper} 还在运行，但查不出它的启动时间，'
                                                  '认不出是不是同一个进程。' + _by_hand(ticket))
        if same:
            return dict(item, alive=True, why=f'票里记的进程 {keeper} 还在运行，等它结束再来清。')
        # The number was reused by another program: the keeper itself is gone, its tree still has to be checked.
    tree = data.get('job')
    if os.name != 'nt' or not isinstance(tree, str) or not tree:
        return dict(item, tree='unknown',
                    why='这张票是旧格式（只记了进程号）或没记下它启动的测试进程组：父进程结束不代表子进程都结束了，'
                        '查不出就不替你猜。' + _by_hand(ticket))
    try:
        job = _WinJob(tree, existing=True)
    except OSError as exc:
        if getattr(exc, 'winerror', None) in (2, 3):  # there is no such job object any more
            return dict(item, tree='ended', can_clear=True, why='它启动的测试进程组已经不在了，可以清掉。')
        return dict(item, tree='unknown', why='没打开它启动的测试进程组（' + str(exc)
                    + '），查不到里面的进程是否都结束了。' + _by_hand(ticket))
    try:
        count = job.active()
    except OSError as exc:
        return dict(item, tree='unknown', why='没查到它启动的测试进程组里还剩几个进程（' + str(exc)
                    + '），不能当成已经结束。' + _by_hand(ticket))
    finally:
        job.close()
    if count:
        return dict(item, tree='running', why=f'它启动的测试还有 {count} 个进程在跑，先等它们结束。')
    return dict(item, tree='ended', can_clear=True, why='它启动的测试进程组已经空了，可以清掉。')


def _stamp_of(pid):
    """That process's creation time, so a reused number is not mistaken for the ticket's keeper; None when it ended,
    OSError when whether it ended cannot be found out (never the same thing, Codex 2026-11-13)."""
    if os.name != 'nt':
        return None
    handle = _open(pid)  # ProcessLookupError when there is no such process
    try:
        return _stamp(handle)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def stale_tickets(root=None):
    """The tickets a crashed keeper left behind (for the publish panel). While one is there, _active refuses to admit
    any full-suite run on this machine. -> [{ticket, keeper, tree, can_clear, why}]; can_clear is only true when the
    process it names is confirmed gone and the test tree it started is confirmed empty. Anything that cannot be
    confirmed (an unreadable record, an old ticket that names no tree) is listed with can_clear false and what to do
    by hand (user 2026-11-13, Codex 2026-11-13)."""
    root = pathlib.Path(root) if root is not None else queue_root()
    found = []
    if not root.is_dir():
        return found
    try:
        with _gate(root):
            for ticket in sorted(root.glob('*.ticket')):
                item = _leftover(ticket)
                if item is not None:
                    found.append(item)
    except OSError:
        return found  # the queue folder is busy right now; show nothing this time instead of guessing
    return found


def clear_stale_tickets(root=None, names=None):
    """解除 (user 2026-11-13): remove leftover tickets, only after the process each names is gone and its test tree has
    ended. -> the ticket names cleared; raises RuntimeError with the reason when one cannot be confirmed yet."""
    root = pathlib.Path(root) if root is not None else queue_root()
    wanted = None if names is None else {str(name) for name in names}
    root.mkdir(parents=True, exist_ok=True)
    cleared, live = [], set()
    with _gate(root):
        for ticket in sorted(root.glob('*.ticket')):
            if wanted is not None and ticket.name not in wanted:
                continue
            item = _leftover(ticket)
            if item is None:
                live.add(ticket.name)  # a live keeper holds it: queued or running, nothing to clear
                continue
            if not item['can_clear']:
                raise RuntimeError(item['ticket'] + '：' + item['why'])
            ticket.unlink(missing_ok=True)
            cleared.append(item['ticket'])
    if wanted is not None and not cleared:
        if live:
            raise RuntimeError('这张票对应的全套测试还在排队或正在跑（它的守护进程还活着），不用清。')
        raise RuntimeError('这张票已经不在了：可能刚才清掉了，或者那次全套测试已经结束。')
    return cleared


def start(args):
    job = pathlib.Path(tempfile.mkdtemp(prefix='leswi-job-')).resolve()
    nonce = uuid.uuid4().hex
    atomic(job / 'request.json', {'args': args, 'nonce': nonce, 'cwd': str(pathlib.Path.cwd())})
    log = (job / 'output.log').open('wb')
    try:
        proc = subprocess.Popen([sys.executable, '-B', '-m', 'memorynet.testjobs', str(job)],
                                stdout=log, stderr=subprocess.STDOUT,
                                creationflags=0x08000000 if os.name == 'nt' else 0)
        stamp = None
        if os.name == 'nt':
            handle = _open(proc.pid)
            try:
                stamp = _stamp(handle)
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        atomic(job / 'job.json', {'pid': proc.pid, 'stamp': stamp, 'nonce': nonce})
        # Keep the Popen alive and reap it without polling, also when the caller stays open.
        threading.Thread(target=proc.wait, daemon=True).start()
    finally:
        log.close()
    return str(job)


def wait(job, write=print):
    job = pathlib.Path(job).resolve()
    try:
        info = json.loads((job / 'job.json').read_text(encoding='utf-8'))
        if not (job / 'done.json').is_file():
            if os.name == 'nt':
                try:
                    handle = _open(info['pid'])
                except ProcessLookupError:
                    handle = None
                if handle:
                    try:
                        if _stamp(handle) != info['stamp']:
                            raise ValueError('进程编号已被复用，不等待另一个进程。')
                        if ctypes.windll.kernel32.WaitForSingleObject(handle, 0xffffffff) != 0:
                            raise OSError('等待后台测试进程失败。')
                    finally:
                        ctypes.windll.kernel32.CloseHandle(handle)
            elif hasattr(os, 'pidfd_open'):
                try:
                    fd = os.pidfd_open(info['pid'])
                except ProcessLookupError:
                    fd = None
                if fd is not None:
                    try:
                        select.select([fd], [], [])
                    finally:
                        os.close(fd)
            else:
                raise OSError('这个系统尚不支持阻塞等待。')
        done = json.loads((job / 'done.json').read_text(encoding='utf-8'))
        if done['nonce'] != info['nonce'] or not isinstance(done['returncode'], int):
            raise ValueError('后台测试结果不属于这个任务。')
        write((job / 'output.log').read_text(encoding='utf-8', errors='replace'))
        write('后台测试已结束，退出码：' + str(done['returncode']))
        return done['returncode']
    except (OSError, ValueError, KeyError, TypeError) as error:
        write('无法取得完整测试结果，不能视为通过：' + str(error))
        return 2


def run(job):
    job = pathlib.Path(job)
    request = json.loads((job / 'request.json').read_text(encoding='utf-8'))
    code = 2
    try:
        # The outer worker owns the result even if the inner test runner crashes.
        code = subprocess.run([sys.executable, '-B', '-m', 'memorynet.testrun'] + request['args'],
                              cwd=request['cwd']).returncode
        return code
    finally:
        atomic(job / 'done.json', {'nonce': request['nonce'], 'returncode': code})


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--keep-slot':
        _keep_slot(sys.argv[2])
    else:
        sys.exit(run(sys.argv[1]))


def queue_status(home, publisher, text, wait_seconds=None):
    """Pass queue rank back to the existing publish panel without changing the publisher PID."""
    if text.startswith('全套排队：') or text.startswith('已取得全机'):
        atomic(pathlib.Path(home) / 'test-queue.json',
               {'pid': publisher, 'text': text if text.startswith('全套排队：') else None,
                'acquired': time.time() if text.startswith('已取得全机') else None,
                 'wait_seconds': wait_seconds})
