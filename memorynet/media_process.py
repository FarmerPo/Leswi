"""Windows-only resource-bounded native codec process; no downloads or shell.

Set OS memory/CPU/process-count limits, atomically create in the job suspended,
THEN resume. No permissive fallback if the OS cannot enforce the limits. Disk limits
are deliberately not claimed: callers still bound known outputs while running.
"""
import ctypes
from ctypes import wintypes as w
import os
import subprocess


class CodecProcess:
    """Small Popen-like lifetime wrapper, owning exactly one kill-on-close job."""
    def __init__(self, args, *, cwd, stdout=None, stderr=None, shell=False,
                 creationflags=0, memory_bytes=384 << 20, cpu_seconds=30):
        if os.name != 'nt':
            raise OSError('codec_os_limits_unavailable')
        if (shell or not isinstance(args, (list, tuple)) or not args
                or type(memory_bytes) is not int or not 32 << 20 <= memory_bytes <= 512 << 20
                or type(cpu_seconds) is not int or not 1 <= cpu_seconds <= 120):
            raise ValueError('invalid_codec_process')
        self.k = _kernel()
        self.job = self.process = self.thread = None
        self.returncode = None
        inherited, attrs, initialized = [], None, False
        try:
            self.job = self.k.CreateJobObjectW(None, None)
            _check(self.job)
            limits = Limits()
            limits.basic.flags = 0x2000 | 0x100 | 0x200 | 0x8 | 0x4
            limits.basic.active = 1
            limits.basic.job_time = cpu_seconds * 10_000_000
            limits.process_memory = limits.job_memory = memory_bytes
            _check(self.k.SetInformationJobObject(self.job, 9, ctypes.byref(limits), ctypes.sizeof(limits)))
            si, pi = Startup(), ProcessInfo()
            si.cb = ctypes.sizeof(si)
            # Only explicitly duplicated standard handles can be inherited. Source
            # handles are never made inheritable, even briefly in another thread.
            if stdout is not None or stderr is not None:
                import msvcrt
                with open(os.devnull, 'rb') as null:
                    for file in (null, stdout, stderr):
                        if file is None:
                            raise ValueError('both_codec_outputs_required')
                        duplicate = w.HANDLE()
                        current = self.k.GetCurrentProcess()
                        _check(self.k.DuplicateHandle(current, msvcrt.get_osfhandle(file.fileno()),
                                                      current, ctypes.byref(duplicate), 0, True, 2))
                        inherited.append(duplicate.value)
                si.flags = 0x100
                si.stdin, si.stdout, si.stderr = inherited
            size = ctypes.c_size_t()
            count = 2 if inherited else 1
            self.k.InitializeProcThreadAttributeList(None, count, 0, ctypes.byref(size))
            attrs = ctypes.create_string_buffer(size.value)
            _check(self.k.InitializeProcThreadAttributeList(attrs, count, 0, ctypes.byref(size)))
            initialized = True
            jobs = (w.HANDLE * 1)(self.job)
            _check(self.k.UpdateProcThreadAttribute(attrs, 0, 0x2000d, jobs, ctypes.sizeof(jobs), None, None))
            if inherited:
                handles = (w.HANDLE * len(inherited))(*inherited)
                _check(self.k.UpdateProcThreadAttribute(attrs, 0, 0x20002, handles,
                                                       ctypes.sizeof(handles), None, None))
            si.attributes = ctypes.addressof(attrs)
            command = ctypes.create_unicode_buffer(subprocess.list2cmdline([str(a) for a in args]))
            # JOB_LIST assignment is atomic with creation. A parent crash cannot
            # leak an unassigned suspended child. No breakaway or shell is allowed.
            if creationflags & ~getattr(subprocess, 'CREATE_NO_WINDOW', 0):
                raise ValueError('invalid_codec_creation_flags')
            flags = 0x4 | 0x08000000 | 0x80000
            _check(self.k.CreateProcessW(str(args[0]), command, None, None, bool(inherited),
                                        flags, None, str(cwd), ctypes.byref(si), ctypes.byref(pi)))
            self.process, self.thread, self.pid = pi.process, pi.thread, pi.pid
            if self.k.ResumeThread(self.thread) == 0xffffffff:
                raise ctypes.WinError(ctypes.get_last_error())
            self.k.CloseHandle(self.thread)
            self.thread = None
        except BaseException:
            self.close()
            raise
        finally:
            if initialized:
                self.k.DeleteProcThreadAttributeList(attrs)
            for handle in inherited:
                self.k.CloseHandle(handle)

    def poll(self):
        if self.returncode is not None:
            return self.returncode
        result = self.k.WaitForSingleObject(self.process, 0)
        if result == 258:
            return None
        if result != 0:
            raise ctypes.WinError(ctypes.get_last_error())
        code = w.DWORD()
        _check(self.k.GetExitCodeProcess(self.process, ctypes.byref(code)))
        self.returncode = code.value
        return self.returncode

    def wait(self, timeout=None):
        milliseconds = 0xffffffff if timeout is None else min(0xfffffffe, max(0, int(timeout * 1000)))
        result = self.k.WaitForSingleObject(self.process, milliseconds)
        if result == 258:
            raise subprocess.TimeoutExpired('codec', timeout)
        if result != 0:
            raise ctypes.WinError(ctypes.get_last_error())
        return self.poll()

    def kill(self):
        _check(self.k.TerminateJobObject(self.job, 1))

    def close(self):
        # If assignment itself failed, the suspended process isn't in the job yet.
        # TerminateProcess is necessary there; closing only the job would leak it.
        if self.process:
            self.k.TerminateProcess(self.process, 1)
            self.k.WaitForSingleObject(self.process, 0xffffffff)
        for name in ('thread', 'process', 'job'):
            handle = getattr(self, name, None)
            if handle:
                self.k.CloseHandle(handle)
                setattr(self, name, None)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class Basic(ctypes.Structure):
    _fields_ = [('process_time', ctypes.c_int64), ('job_time', ctypes.c_int64), ('flags', w.DWORD),
                ('min_ws', ctypes.c_size_t), ('max_ws', ctypes.c_size_t), ('active', w.DWORD),
                ('affinity', ctypes.c_size_t), ('priority', w.DWORD), ('scheduling', w.DWORD)]


class Limits(ctypes.Structure):
    _fields_ = [('basic', Basic), ('io', ctypes.c_uint64 * 6),
                ('process_memory', ctypes.c_size_t), ('job_memory', ctypes.c_size_t),
                ('peak_process', ctypes.c_size_t), ('peak_job', ctypes.c_size_t)]


class Startup(ctypes.Structure):
    _fields_ = [('cb', w.DWORD), ('reserved', w.LPWSTR), ('desktop', w.LPWSTR), ('title', w.LPWSTR),
                ('x', w.DWORD), ('y', w.DWORD), ('xs', w.DWORD), ('ys', w.DWORD), ('xc', w.DWORD),
                ('yc', w.DWORD), ('fill', w.DWORD), ('flags', w.DWORD), ('show', w.WORD),
                ('reserved_size', w.WORD), ('reserved2', ctypes.c_void_p),
                ('stdin', w.HANDLE), ('stdout', w.HANDLE), ('stderr', w.HANDLE), ('attributes', ctypes.c_void_p)]


class ProcessInfo(ctypes.Structure):
    _fields_ = [('process', w.HANDLE), ('thread', w.HANDLE), ('pid', w.DWORD), ('tid', w.DWORD)]


def _check(value):
    if not value:
        raise ctypes.WinError(ctypes.get_last_error())
    return value


def _kernel():
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    signatures = {
        'CreateJobObjectW': (w.HANDLE, [ctypes.c_void_p, w.LPCWSTR]),
        'SetInformationJobObject': (w.BOOL, [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]),
        'AssignProcessToJobObject': (w.BOOL, [w.HANDLE, w.HANDLE]),
        'TerminateJobObject': (w.BOOL, [w.HANDLE, w.UINT]),
        'GetCurrentProcess': (w.HANDLE, []),
        'DuplicateHandle': (w.BOOL, [w.HANDLE, w.HANDLE, w.HANDLE, ctypes.POINTER(w.HANDLE), w.DWORD, w.BOOL, w.DWORD]),
        'InitializeProcThreadAttributeList': (w.BOOL, [ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_size_t)]),
        'UpdateProcThreadAttribute': (w.BOOL, [ctypes.c_void_p, w.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                                             ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]),
        'DeleteProcThreadAttributeList': (None, [ctypes.c_void_p]),
        'CreateProcessW': (w.BOOL, [w.LPCWSTR, w.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, w.BOOL, w.DWORD,
                                   ctypes.c_void_p, w.LPCWSTR, ctypes.POINTER(Startup), ctypes.POINTER(ProcessInfo)]),
        'ResumeThread': (w.DWORD, [w.HANDLE]),
        'CloseHandle': (w.BOOL, [w.HANDLE]),
        'TerminateProcess': (w.BOOL, [w.HANDLE, w.UINT]),
        'WaitForSingleObject': (w.DWORD, [w.HANDLE, w.DWORD]),
        'GetExitCodeProcess': (w.BOOL, [w.HANDLE, ctypes.POINTER(w.DWORD)]),
    }
    for name, (result, args) in signatures.items():
        fn = getattr(k, name)
        fn.restype, fn.argtypes = result, args
    return k
