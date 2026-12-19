"""Starting and ending a member's process with everything it started (moved out of gpt_tools.py 12-04, for its size).
On Windows a process started by spawn runs in a job of its own; kill_tree ends that job and waits until each of its
processes is confirmed gone. Without a job the process list is followed instead."""
import ctypes
import os
import subprocess
import time
import weakref


def _descendants(pid):
    """Handles to every process under pid, opened before anything is killed so a reused number cannot be waited on."""
    from ctypes import wintypes as w

    class Entry(ctypes.Structure):
        _fields_ = [('dwSize', w.DWORD), ('cntUsage', w.DWORD), ('th32ProcessID', w.DWORD),
                    ('th32DefaultHeapID', ctypes.c_size_t), ('th32ModuleID', w.DWORD), ('cntThreads', w.DWORD),
                    ('th32ParentProcessID', w.DWORD), ('pcPriClassBase', w.LONG), ('dwFlags', w.DWORD),
                    ('szExeFile', w.WCHAR * 260)]
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.CreateToolhelp32Snapshot.argtypes, k.CreateToolhelp32Snapshot.restype = [w.DWORD, w.DWORD], w.HANDLE
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(Entry)]
    k.OpenProcess.argtypes, k.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
    k.CloseHandle.argtypes = [w.HANDLE]
    snap = k.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == ctypes.c_void_p(-1).value:
        raise OSError('process snapshot failed')  # children unknown: the caller cannot confirm they exited
    children, entry = {}, Entry()
    entry.dwSize = ctypes.sizeof(Entry)
    try:
        more = k.Process32FirstW(snap, ctypes.byref(entry))
        while more:
            children.setdefault(entry.th32ParentProcessID, []).append(entry.th32ProcessID)
            more = k.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k.CloseHandle(snap)
    found, pending = [], list(children.get(pid, []))
    while pending:
        child = pending.pop()
        if child in found or child == pid:
            continue
        found.append(child)
        pending.extend(children.get(child, []))
    return _opened(k, found, 0x00100001)  # SYNCHRONIZE, TERMINATE


def _opened(k, pids, access):
    """Handles to pids. One that exited meanwhile is skipped; one Windows refuses raises OSError, so the caller
    cannot report it gone (review 12-04: a refused child was skipped and the retry went out beside it)."""
    handles = []
    for pid in pids:
        handle = k.OpenProcess(access, False, pid)
        if handle:
            handles.append(handle)
        elif ctypes.get_last_error() != 87:  # ERROR_INVALID_PARAMETER: it exited meanwhile
            for opened in handles:
                k.CloseHandle(opened)
            raise OSError('a process could not be opened')
    return handles


def _job_kernel():
    from ctypes import wintypes as w
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.CreateJobObjectW.argtypes, k.CreateJobObjectW.restype = [ctypes.c_void_p, w.LPCWSTR], w.HANDLE
    k.AssignProcessToJobObject.argtypes, k.AssignProcessToJobObject.restype = [w.HANDLE, w.HANDLE], w.BOOL
    k.TerminateJobObject.argtypes, k.TerminateJobObject.restype = [w.HANDLE, w.UINT], w.BOOL
    k.QueryInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p]
    k.QueryInformationJobObject.restype = w.BOOL
    k.OpenProcess.argtypes, k.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
    k.WaitForSingleObject.argtypes, k.WaitForSingleObject.restype = [w.HANDLE, w.DWORD], w.DWORD
    k.CloseHandle.argtypes = [w.HANDLE]
    return k


def spawn(argv, bind=None, **kwargs):
    """subprocess.Popen, on Windows inside a job of its own, assigned before the process runs a single instruction.
    kill_tree ends the job: everything the process started, also a grandchild whose parent already exited (review
    12-04: the process list no longer led to it). Without the job (Windows refused it) kill_tree still ends what the
    process list leads to, but never reports it all gone: an orphan cannot be found that way (review 12-04, fourth
    round: the retry went out beside one).
    bind(proc) (local_model._bind_to_us: the job that ends with Leswi) is called first, while that job can still take
    the process; the process's own job then nests inside it (review 12-04, fourth round: a process already in its own
    job could not join an exit job that had members, and outlived Leswi)."""
    if os.name != 'nt':
        proc = subprocess.Popen(argv, **kwargs)
        if bind:
            bind(proc)
        return proc
    kwargs['creationflags'] = kwargs.get('creationflags', 0) | 0x4  # CREATE_SUSPENDED
    proc = subprocess.Popen(argv, **kwargs)
    if not isinstance(getattr(proc, '_handle', None), int):
        if bind:
            bind(proc)
        return proc  # a stand-in in a test: nothing was started suspended
    k = _job_kernel()
    try:
        if bind:
            bind(proc)
        proc._leswi_job = False  # until its own job holds it: kill_tree cannot confirm everything gone
        job = k.CreateJobObjectW(None, None)
        if job and k.AssignProcessToJobObject(job, int(proc._handle)):
            proc._leswi_job = job
            weakref.finalize(proc, k.CloseHandle, job)  # closing does not end it: no kill-on-close limit
        elif job:
            k.CloseHandle(job)
    finally:
        resume = ctypes.WinDLL('ntdll').NtResumeProcess
        resume.argtypes, resume.restype = [ctypes.c_void_p], ctypes.c_long
        if resume(int(proc._handle)) != 0:
            proc.kill()
            raise OSError('the process could not be started')
    return proc


def _job_active(k, job):
    """Processes still in the job (JOBOBJECT_BASIC_ACCOUNTING_INFORMATION.ActiveProcesses), None when unknown."""
    data = (ctypes.c_uint64 * 6)()
    if not k.QueryInformationJobObject(job, 1, data, ctypes.sizeof(data), None):
        return None
    return ctypes.cast(data, ctypes.POINTER(ctypes.c_uint32))[10]


def _job_members(k, job):
    """Handles to every process in the job (JOBOBJECT_BASIC_PROCESS_ID_LIST), to wait on: its count drops a moment
    before a process is really gone (measured 12-04). OSError when the list or one of them cannot be had."""
    from ctypes import wintypes as w

    class Ids(ctypes.Structure):
        _fields_ = [('assigned', w.DWORD), ('listed', w.DWORD), ('ids', ctypes.c_size_t * 1024)]
    ids = Ids()
    if not k.QueryInformationJobObject(job, 3, ctypes.byref(ids), ctypes.sizeof(ids), None) or ids.assigned > ids.listed:
        raise OSError('the processes of the job could not be listed')
    return _opened(k, ids.ids[:ids.listed], 0x00100000)  # SYNCHRONIZE


def _end_job(proc, job, wait):
    k = _job_kernel()
    deadline, confirmed = time.monotonic() + wait, True
    try:
        members = _job_members(k, job)  # opened before the kill, so a reused number cannot be waited on
    except OSError:
        members, confirmed = [], False
    try:
        confirmed = bool(k.TerminateJobObject(job, 1)) and confirmed
        for handle in members:
            if k.WaitForSingleObject(handle, max(0, int((deadline - time.monotonic()) * 1000))) != 0:
                confirmed = False  # WAIT_OBJECT_0 is the only answer meaning it exited
    finally:
        for handle in members:
            k.CloseHandle(handle)
    # one started between the listing and the kill is ended with the job; the count says it is out
    while _job_active(k, job) and time.monotonic() < deadline:  # None (unknown) is not waited on, nor confirmed
        time.sleep(.05)
    try:
        proc.wait(timeout=max(0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        confirmed = False
    return confirmed and _job_active(k, job) == 0


def kill_tree(proc, wait=10):
    """Stop a command and everything it started (a server it launched would otherwise keep the round waiting), and
    wait up to `wait` seconds for all of them to exit. Returns True only when every one is confirmed gone; False when
    a wait timed out or failed, or the children could not be listed -- the caller must not report them as stopped.
    2026-11-26: taskkill /T returns once the kills are sent. Suspected, not confirmed: a child still exiting kept the
    command's working folder open, so a test's temporary folder could not be removed (WinError 32).
    A command that already ended is checked too (review 12-04: Codex's main process exited, a child of it still held
    the output and was taken as gone): its children still name it as their parent, and the open handle of `proc`
    keeps its number from being reused, so they are found and ended by their own handles. A process started by
    spawn is ended as its whole job instead (review 12-04: a grandchild whose parent had exited was not found); one
    spawn could not put in a job is never confirmed (review 12-04, fourth round)."""
    job = getattr(proc, '_leswi_job', None)
    if os.name == 'nt' and isinstance(job, int) and job is not False:  # the job holds all it started, orphans too
        return _end_job(proc, job, wait)
    handles, confirmed = [], job is not False
    if os.name != 'nt':
        if proc.poll() is None:
            proc.kill()
    else:
        try:
            handles = _descendants(proc.pid)
        except (OSError, AttributeError, ValueError):
            confirmed = False
        if proc.poll() is None:
            subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
    deadline = time.monotonic() + wait
    if handles:
        from ctypes import wintypes as w
        k = ctypes.WinDLL('kernel32')
        k.WaitForSingleObject.argtypes, k.WaitForSingleObject.restype = [w.HANDLE, w.DWORD], w.DWORD
        k.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
        k.CloseHandle.argtypes = [w.HANDLE]
        for handle in handles:
            k.TerminateProcess(handle, 1)  # orphans taskkill /T cannot reach; one already gone just fails
    try:
        try:
            proc.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            confirmed = False
        for handle in handles:
            # WAIT_OBJECT_0 is the only answer meaning it exited; WAIT_TIMEOUT and WAIT_FAILED are not.
            if k.WaitForSingleObject(handle, max(0, int((deadline - time.monotonic()) * 1000))) != 0:
                confirmed = False
    finally:
        for handle in handles:
            k.CloseHandle(handle)
    return confirmed
