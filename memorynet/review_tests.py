"""Run project tests and temporary probes below the Windows integrity level of the source tree."""
from contextlib import contextmanager
import ctypes
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from .memory_tools import REVIEW_TEST_SECONDS
from .paths import app_home
from .secret_scrub import scrub
from .testjobs import run_process


TARGET = re.compile(r'tests\.test_[a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)*')
_ENV_KEYS = {'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATH', 'PATHEXT', 'PROGRAMFILES', 'PROGRAMFILES(X86)',
             'PROGRAMW6432', 'PROGRAMDATA', 'NUMBER_OF_PROCESSORS'}


def _check_source(project, kernel, security):
    from ctypes import wintypes as w

    hptr = ctypes.POINTER(w.HANDLE)
    security.GetNamedSecurityInfoW.argtypes = [w.LPWSTR, ctypes.c_int, w.DWORD, w.LPVOID, w.LPVOID, w.LPVOID, hptr, hptr]
    security.GetAce.argtypes = [w.LPVOID, w.DWORD, hptr]

    def check(path):
        acl, descriptor, ace = w.HANDLE(), w.HANDLE(), w.HANDLE()
        status = security.GetNamedSecurityInfoW(path, 1, 0x10, None, None, None,
                                                ctypes.byref(acl), ctypes.byref(descriptor))
        if status:
            raise ctypes.WinError(status)
        try:
            # An unlabeled file is medium integrity. A label below medium, or without NO_WRITE_UP, is unsafe here.
            count = ctypes.c_ushort.from_address(acl.value + 4).value if acl else 0
            for index in range(count):
                if not security.GetAce(acl, index, ctypes.byref(ace)):
                    raise ctypes.WinError(ctypes.get_last_error())
                if ctypes.c_ubyte.from_address(ace.value).value == 0x11:  # SYSTEM_MANDATORY_LABEL_ACE
                    policy = w.DWORD.from_address(ace.value + 4).value
                    integrity = w.DWORD.from_address(ace.value + 16).value
                    if integrity <= 0x1000 or not policy & 1:
                        raise OSError('项目内有允许低权限进程写入的文件，无法保护源码。')
        finally:
            kernel.LocalFree(descriptor)

    def failed(error):
        raise error

    check(str(project))
    for directory, folders, files in os.walk(project, onerror=failed):
        for name in (*folders, *files):
            path = Path(directory) / name
            if path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise OSError('项目里含文件链接或目录联接，无法确认源码保护范围。')
            check(str(path))


@contextmanager
def _test_token(project, scratch):
    from ctypes import wintypes as w

    class SidAndAttributes(ctypes.Structure):
        _fields_ = [('sid', w.LPVOID), ('attributes', w.DWORD)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    security = ctypes.WinDLL('advapi32', use_last_error=True)
    hptr = ctypes.POINTER(w.HANDLE)
    kernel.GetCurrentProcess.restype = w.HANDLE
    kernel.GetDriveTypeW.argtypes = [w.LPCWSTR]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.LocalFree.argtypes, kernel.LocalFree.restype = [w.HLOCAL], w.HLOCAL
    security.ConvertStringSidToSidW.argtypes = [w.LPCWSTR, hptr]
    security.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, hptr]
    security.CreateRestrictedToken.argtypes = [w.HANDLE, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.LPVOID,
                                               w.DWORD, w.LPVOID, hptr]
    security.GetLengthSid.argtypes, security.GetLengthSid.restype = [w.LPVOID], w.DWORD
    security.SetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]
    security.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, ctypes.POINTER(w.DWORD)]

    def check(ok):
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())

    if kernel.GetDriveTypeW(project.anchor) not in (2, 3):  # Local removable or fixed volume.
        raise OSError('选定项目不在可保护的本地磁盘上。')
    _check_source(project, kernel, security)
    icacls = Path(os.environ['SystemRoot']) / 'System32' / 'icacls.exe'
    result = subprocess.run([icacls, scratch, '/setintegritylevel', '(OI)(CI)L'], capture_output=True, timeout=10,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise OSError('无法为验收进程准备专用临时目录。')

    low, source, token = (w.HANDLE() for _ in range(3))
    try:
        check(security.ConvertStringSidToSidW('S-1-16-4096', ctypes.byref(low)))
        check(security.OpenProcessToken(kernel.GetCurrentProcess(), 0x008b, ctypes.byref(source)))
        check(security.CreateRestrictedToken(source, 1, 0, None, 0, None, 0, None, ctypes.byref(token)))
        label = SidAndAttributes(low, 0x20)  # SE_GROUP_INTEGRITY / TokenIntegrityLevel
        check(security.SetTokenInformation(token, 25, ctypes.byref(label),
                                           ctypes.sizeof(label) + security.GetLengthSid(low)))
        policy, size = w.DWORD(), w.DWORD()
        check(security.GetTokenInformation(token, 27, ctypes.byref(policy), ctypes.sizeof(policy), ctypes.byref(size)))
        if policy.value & 3 != 3:  # NO_WRITE_UP and NEW_PROCESS_MIN, including descendants.
            raise OSError('Windows 无法保护测试进程及其子进程的写入。')
        yield token
    finally:
        for handle in (token, source):
            if handle:
                kernel.CloseHandle(handle)
        if low:
            kernel.LocalFree(low)


def run(project, targets, stop, *, probe=None):
    if os.name != 'nt':
        return '错误：当前系统没有验收用的隔离环境。'
    if probe is not None:
        if targets is not None or not isinstance(probe, str) or not probe.strip() or len(probe) > 16_000:
            return '错误：请单独填写非空的 Python 验收探针，最多 16000 字符。'
    elif (not isinstance(targets, list) or not 1 <= len(targets) <= 32
          or not all(isinstance(item, str) and len(item) <= 200 and TARGET.fullmatch(item) for item in targets)):
        return '错误：请填写 1 到 32 个 tests.test_ 开头的测试模块或用例名。'

    project = Path(project).resolve()
    if probe is None and not (project / 'tests').is_dir():
        return '错误：这轮选定的项目没有 tests 目录。'
    python = Path(sys.executable)
    if python.name.casefold() == 'pythonw.exe':
        python = python.with_name('python.exe')
    runtime = str(Path(os.environ.get('MEMORYNET_RUNTIME') or app_home() / 'runtime').resolve())

    def cancelled():
        if stop.is_set():
            raise InterruptedError()

    try:
        cancelled()
        temp = Path(tempfile.gettempdir()).resolve()
        if temp.is_relative_to(project):
            return '错误：验收临时目录必须在项目之外。'
        with tempfile.TemporaryDirectory(prefix='leswi-review-', dir=temp) as folder:
            env = {key: value for key, value in os.environ.items() if key.upper() in _ENV_KEYS}
            env.update(dict.fromkeys(('TEMP', 'TMP', 'TMPDIR', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA'), folder))
            env.update(MEMORYNET_RUNTIME=runtime, PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1',
                       LESWI_REVIEW_TESTS='1')
            if probe is None:
                command = [str(python), '-B', '-s', '-m', 'unittest', '-v', *targets]
                cwd = project
            else:
                cwd = Path(folder)
                script = cwd / 'review_probe.py'
                script.write_text(probe, encoding='utf-8')
                env['LESWI_REVIEW_SOURCE'] = str(project)
                command = [str(python), '-B', '-s', str(script)]
            with _test_token(project, folder) as token:
                outcome = run_process(command, cwd=cwd, env=env, token=token, cancel=cancelled, timeout=REVIEW_TEST_SECONDS,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      creationflags=subprocess.CREATE_NO_WINDOW)
        output = scrub(outcome.stdout.decode('utf-8', 'replace')).strip()
        return f'退出码 {outcome.returncode}\n' + ('（前面的输出已省略）\n' if len(output) > 16000 else '') + output[-16000:]
    except InterruptedError:
        return '错误：已停止验收测试。'
    except subprocess.TimeoutExpired:
        return '错误：验收测试超时，已停止。请分组重跑。'
    except OSError as exc:
        return f'错误：无法在隔离环境下运行验收测试（{exc}）。'
