"""The yard pages' browser cleanup at a timeout: every process goes, and the timeout's diagnosis survives the cleanup."""
import ctypes
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from tests import yard_server

# The parent starts a child that inherits its stdout and stderr, then exits at once; the child writes to both, notes its
# PID and holds the pipes.
CHILD = ('import os, pathlib, sys, time; print(os.getpid(), flush=True); print("child-log", os.getpid(), file=sys.stderr, flush=True); '
         'pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(120)')
PARENT = r'''
import os, subprocess, sys, time
subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]])
while not os.path.exists(sys.argv[2]):
    time.sleep(0.05)
'''
# (11-13: two cold Python starts once took over 3 s, so the timeout came before the child existed)
WAIT = 8


def _alive(pid):
    if os.name != 'nt':
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.OpenProcess.restype = ctypes.c_void_p
    handle = k.OpenProcess(0x00100000, False, pid)      # SYNCHRONIZE
    if not handle:
        return False
    try:
        return k.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0x102     # WAIT_TIMEOUT: still running
    finally:
        k.CloseHandle(ctypes.c_void_p(handle))


class EdgeCleanupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='leswi-edge-cleanup-')
        self.addCleanup(folder.cleanup)
        self.note = pathlib.Path(folder.name) / 'child.pid'
        self.args = [sys.executable, '-c', PARENT, CHILD, str(self.note)]

    def _child(self):
        self.assertTrue(self.note.exists(), '子进程没有写出进程号')
        return int(self.note.read_text())

    def _gone(self, pid):
        end = time.time() + 5
        while _alive(pid) and time.time() < end:
            time.sleep(0.1)
        if _alive(pid):
            subprocess.run(['taskkill', '/PID', str(pid), '/F'], capture_output=True) if os.name == 'nt' else os.kill(pid, 9)
            self.fail(f'超时清理后子进程 {pid} 仍在运行（已在测试里补杀）')

    def test_child_holding_the_pipe_goes_after_its_parent_has_exited(self):
        # (11-13, GPT's review: taskkill /T by the exited parent's PID left this child on, and the second wait timed out)
        began = time.time()
        with self.assertRaises(yard_server.Overran) as caught:
            yard_server.run_tree(self.args, WAIT)
        self.assertLess(time.time() - began, WAIT + 10, '超时后清理拖得太久')
        self.assertIsNone(caught.exception.cleanup)
        pid = self._child()
        self.assertIn(str(pid), caught.exception.stdout, '清理后应读到子进程写出的内容')
        self.assertIn(f'child-log {pid}', caught.exception.stderr, '清理后应读到子进程的错误日志')
        self._gone(pid)

    @unittest.skipUnless(os.name == 'nt', 'job objects are Windows only')
    def test_a_failed_cleanup_is_reported_and_the_tree_still_ends(self):
        from memorynet import testjobs
        with mock.patch.object(testjobs._WinJob, 'stop', side_effect=OSError('拒绝访问（注入）')):
            with self.assertRaises(yard_server.Overran) as caught:
                yard_server.run_tree(self.args, WAIT)
        self.assertIn('拒绝访问（注入）', caught.exception.cleanup)
        pid = self._child()
        # (11-13, GPT's review: a failed stop() skipped the read and both came back empty, though the pipes held them)
        self.assertIn(str(pid), caught.exception.stdout, '清理失败后仍应读到子进程的输出')
        self.assertIn(f'child-log {pid}', caught.exception.stderr, '清理失败后仍应读到子进程的错误日志')
        self._gone(pid)        # ended by the job closing, though stopping it failed

    def test_callback_ends_the_whole_tree_without_waiting_for_the_timeout(self):
        finished, cancel = threading.Event(), threading.Event()

        def receipt():
            while not self.note.exists() and not cancel.wait(0.05):
                pass
            if self.note.exists():
                finished.set()

        receiver = threading.Thread(target=receipt, daemon=True)
        receiver.start()
        try:
            result = yard_server.run_tree(self.args, 30, finished=finished)
        finally:
            cancel.set()
            receiver.join(5)
        self.assertTrue(finished.is_set(), '没有收到模拟页面回传')
        self.assertEqual(result.returncode, 0)
        pid = self._child()
        self.assertIn(str(pid), result.stdout)
        self.assertIn(f'child-log {pid}', result.stderr)
        self._gone(pid)

    def test_run_edge_keeps_the_timeout_diagnosis_when_cleanup_fails(self):
        over = yard_server.Overran('<body>半截页面', 'x\n[1:2:ERROR:page] http://127.0.0.1:1/yard/check.html 出错\ny', 'OSError: 拒绝访问')
        with mock.patch.object(yard_server, 'run_tree', side_effect=over):
            with self.assertRaises(AssertionError) as caught:
                yard_server.run_edge(['edge', '--dump-dom'], 30)
        text = str(caught.exception)
        self.assertIn('无界面 Edge 30 秒内没有结束', text)
        self.assertIn('半截页面', text)
        self.assertIn('结束 Edge 的进程时出错：OSError: 拒绝访问', text)
        self.assertIn('127.0.0.1:1/yard/check.html 出错', text)

    def test_diagnostic_keeps_the_full_page_failure_before_a_long_tail(self):
        failure = 'FAILED: Error: 顶点 &lt; 数量\n' + 'stack frame\n' * 300
        output = '<html><body class="check">' + failure + '</body><!--' + 'x' * 5000 + '--></html>'
        diagnosis = yard_server.edge_diagnostic(output, 'edge exited')
        self.assertIn(failure.replace('&lt;', '<'), diagnosis)
        self.assertIn('edge exited', diagnosis)
        self.assertNotIn('x' * 5000, diagnosis)

    def test_real_page_failure_survives_nonzero_and_early_browser_exit(self):
        from tests.test_yard_first_person import YardFirstPersonTests
        output = '<body>FAILED: Error: 灯光检查失败\n at check.html:41</body>'
        for code in (1, 0):
            with self.subTest(returncode=code):
                result = subprocess.CompletedProcess(['edge'], code, output, 'browser log')
                with mock.patch.object(yard_server, 'run_tree', return_value=result):
                    with self.assertRaisesRegex(AssertionError, 'FAILED: Error: 灯光检查失败'):
                        YardFirstPersonTests().run_page('edge', '', 'OK', cold=True)


if __name__ == '__main__':
    unittest.main()
