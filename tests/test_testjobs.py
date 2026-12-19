"""Machine-wide full-suite admission: real OS locks, FIFO ranks, and crash cleanup."""
import queue
import threading
import time
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from memorynet import testjobs, testrun, testproof, testimpact, release


CHILD = '''
import pathlib, sys
from memorynet.testjobs import full_slot
with full_slot(lambda text: print(text, flush=True), root=sys.argv[1]):
    print('ACQUIRED', flush=True)
    sys.stdin.readline()
print('RELEASED', flush=True)
'''


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ls-queue-')
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.children = []
        self.addCleanup(self.stop_children)
        env = patch.dict(os.environ, {testjobs._SLOT_ENV: ''})
        env.start()
        self.addCleanup(env.stop)

    def stop_children(self):
        for proc in self.children:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)
            for stream in (proc.stdin, proc.stdout):
                stream.close()

    def start(self, local, script=CHILD, extra=None):
        env = dict(os.environ, LOCALAPPDATA=str(self.root / local), PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1')
        env.update(extra or {})
        proc = subprocess.Popen([sys.executable, '-B', '-u', '-c', script, str(self.root / 'queue')],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding='utf-8', env=env)
        self.children.append(proc)
        return proc

    def line(self, proc):
        pending = queue.Queue()
        threading.Thread(target=lambda: pending.put(proc.stdout.readline()), daemon=True).start()
        result = pending.get(timeout=12).strip()
        self.assertTrue(result, 'queue child exited without reporting: ' + str(proc.poll()))
        return result

    def acquire(self, proc):
        self.assertIn('已取得全机', self.line(proc))
        self.assertEqual(self.line(proc), 'ACQUIRED')

    def acquire_within(self, proc, timeout=12):
        """Admission after a keeper in front of us died; rank lines in between are not a failure.

        Those keepers poll every 0.2 s, so after the owner ahead of us releases, this one can poll once more while
        the dead owner's keeper has not yet claimed the slot it now holds, and print one more rank (DeepSeek
        2026-11-13: the killed-waiter test failed 4 times in 12 full-module runs on this alone). Waiting for
        admission itself stays mandatory: it fails here if the stale ticket is never cleared."""
        deadline = time.time() + timeout
        while True:
            line = self.line(proc)
            if '已取得全机' in line:
                self.assertEqual(self.line(proc), 'ACQUIRED')
                return
            self.assertIn('全套排队', line)
            if time.time() >= deadline:
                self.fail('queued for ' + str(timeout) + ' s without admission; last line: ' + line)

    def release(self, proc):
        proc.stdin.write('\n')
        proc.stdin.flush()
        self.assertEqual(self.line(proc), 'RELEASED')
        self.assertEqual(proc.wait(timeout=10), 0)

    def test_three_processes_share_one_slot_and_report_fifo_rank_despite_different_localappdata(self):
        first = self.start('one')
        self.acquire(first)
        second = self.start('two')
        self.assertIn('第 1 位', self.line(second))
        third = self.start('three')
        self.assertIn('第 2 位', self.line(third))
        self.release(first)
        self.acquire(second)
        self.assertIn('第 1 位', self.line(third))
        self.release(second)
        self.acquire(third)
        self.release(third)
        self.assertFalse(list((self.root / 'queue').glob('*.ticket')))

    def test_killed_owner_does_not_leave_a_stale_slot(self):
        first = self.start('one')
        self.acquire(first)
        second = self.start('two')
        self.assertIn('第 1 位', self.line(second))
        first.kill()
        first.wait(timeout=10)
        self.acquire(second)
        self.release(second)
        self.assertFalse(list((self.root / 'queue').glob('*.ticket')))

    def test_exception_releases_slot(self):
        root = self.root / 'queue'
        with self.assertRaisesRegex(ValueError, 'expected'):
            with testjobs.full_slot(write=lambda _: None, root=root):
                raise ValueError('expected')
        with testjobs.full_slot(write=lambda _: None, root=root):
            self.assertEqual(len(list(root.glob('*.ticket'))), 1)
        self.assertFalse(list(root.glob('*.ticket')))

    def test_machine_queue_is_independent_of_isolated_temp_and_localappdata(self):
        before = testjobs.queue_root()
        with patch.dict(os.environ, LOCALAPPDATA=str(self.root / 'other'), TEMP=str(self.root / 'temp'),
                        TMP=str(self.root / 'tmp'), TMPDIR=str(self.root / 'tmpdir')):
            self.assertEqual(testjobs.queue_root(), before)

    def test_only_actual_full_suite_enters_queue_tiny_nested_fixtures_do_not(self):
        (self.root / 'tests').mkdir()
        marker = self.root / 'tests/test_memorynet.py'
        with patch.object(testjobs, 'full_slot') as slot, patch.object(testrun, '_suite', return_value=True) as suite:
            self.assertTrue(testrun.run(self.root))
            slot.assert_not_called()
            marker.touch()
            self.assertTrue(testrun.run(self.root))
            slot.assert_called_once()
            self.assertEqual(suite.call_count, 2)


    def test_publish_panel_receives_and_clears_queue_rank_without_replacing_owner(self):
        home = self.root / 'app'
        home.mkdir()
        with patch.object(release, 'publishing', return_value=True):
            release._progress(home, 'tests')
            testjobs.queue_status(home, os.getpid(), '全套排队：第 2 位（前面还有 2 个全套）。')
            progress = release.progress(home)
            self.assertEqual(progress['pid'], os.getpid())
            self.assertIn('第 2 位', progress['queue'])
            testjobs.queue_status(home, os.getpid(), '已取得全机全套测试名额。')
            self.assertIsNone(release.progress(home)['queue'])
            self.assertGreaterEqual(release.progress(home)['step_started'], progress['step_started'])
            testjobs.queue_status(home, os.getpid() + 100000, '全套排队：第 99 位')
            self.assertNotIn('queue', release.progress(home))
            release._progress(home, 'verify')
            self.assertFalse((home / 'test-queue.json').exists())


    def assert_drained(self, job, pids, handles):
        """The admission-moment check: the old job must already be empty when the next suite is admitted, which is the
        condition the keeper waits for before it releases the ticket."""
        import ctypes
        count = job.active()
        if count:
            self.fail('next suite was admitted while the old job still ran ' + str(count) + ' processes; '
                      + self.drain_facts(job, pids, handles))
        # Bounded confirmation of the final exits, always after the check above and never in place of it. Measured on
        # 2026-11-13 (worker plus grandchild terminated inside a job): right after ActiveProcesses reached 0 both
        # process handles were still unsignalled in 40 of 40 runs, the signal then following a median 3 ms later, with
        # the tail reaching about 1 s on a busy machine.
        for pid, handle in zip(pids, handles):
            self.assertEqual(ctypes.windll.kernel32.WaitForSingleObject(handle, 10000), 0,
                             'job reported empty at admission, but process ' + str(pid)
                             + ' had not exited 10 s later; ' + self.drain_facts(job, pids, handles))

    def drain_facts(self, job, pids, handles):
        """What the admission moment looked like, for the report when a check fails."""
        import ctypes
        from ctypes import wintypes as w
        kernel = ctypes.windll.kernel32
        kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.DWORD)]
        facts = ['job.active()=' + str(job.active())]
        for pid, handle in zip(pids, handles):
            code = w.DWORD()
            asked = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
            facts.append('pid ' + str(pid) + ' wait=' + str(kernel.WaitForSingleObject(handle, 0))
                         + ' exit=' + (str(code.value) if asked else 'unknown'))
        return ' '.join(facts)

    def drain_round(self, number, broken_keeper=False):
        """Kill the executor while its worker and grandchild run, admit the next suite, and check the old job is empty
        at that moment. broken_keeper=True is the negative control: a keeper whose stop() never terminates anything
        must be caught by that check.

        The test holds a handle to the nested job run_process creates, not only to the keeper's outer job: with only
        the outer handle held, the executor's own death closed the nested handle and KILL_ON_JOB_CLOSE terminated the
        tree, so a keeper that terminated nothing still passed (GPT 2026-11-13). Holding both leaves the keeper's
        explicit terminate-and-confirm as the only thing that can drain the tree."""
        import ctypes
        import json
        import uuid
        worker = '''
import json, os, subprocess, sys, time
child = subprocess.Popen([sys.executable, '-B', '-c', 'import time; time.sleep(120)'])
print('TREE ' + json.dumps({'pids': [os.getpid(), child.pid], 'job': os.environ['LESWI_TEST_SLOT_JOB']}), flush=True)
time.sleep(120)
'''
        # A keeper process whose drain is a no-op, started in place of "python -m memorynet.testjobs --keep-slot".
        boot = '''
import sys, memorynet.testjobs as testjobs
testjobs._WinJob.stop = lambda self: None
testjobs._keep_slot(sys.argv[1])
'''
        script = '''
import os, subprocess, sys
import memorynet.testjobs as testjobs
inner = os.environ['LESWI_INNER']
Job = testjobs._WinJob
class Named(Job):
    def __init__(self, name=None, existing=False):
        super().__init__(name or inner, existing)
testjobs._WinJob = Named
if os.environ.get('LESWI_BAD_KEEPER'):
    Plain = subprocess.Popen
    class BadKeeper(Plain):
        def __init__(self, args, **kwargs):
            if isinstance(args, list) and '--keep-slot' in args:
                args = [sys.executable, '-B', '-c', __BOOT__, args[args.index('--keep-slot') + 1]]
            super().__init__(args, **kwargs)
    subprocess.Popen = BadKeeper
with testjobs.full_slot(lambda text: print(text, flush=True), root=sys.argv[1]):
    print('ACQUIRED', flush=True)
    testjobs.run_process([sys.executable, '-B', '-c', __WORKER__], stdin=subprocess.DEVNULL,
                         stdout=sys.stdout, stderr=subprocess.STDOUT, timeout=90)
'''.replace('__WORKER__', repr(worker)).replace('__BOOT__', repr(boot))
        inner = 'Local\\LeswiInner-' + uuid.uuid4().hex
        first = self.start('tree-' + str(number), script,
                           {'LESWI_INNER': inner, 'LESWI_BAD_KEEPER': '1' if broken_keeper else ''})
        self.acquire(first)
        line = self.line(first)
        self.assertTrue(line.startswith('TREE '), line)
        data = json.loads(line[5:])
        job = testjobs._WinJob(data['job'], existing=True)
        nested, handles, second, admitted = None, [], None, False
        try:
            nested = testjobs._WinJob(inner, existing=True)
            handles = [testjobs._open(pid) for pid in data['pids']]
            second = self.start('next-' + str(number))
            self.assertIn('第 1 位', self.line(second))
            first.kill()
            first.wait(timeout=10)
            self.acquire(second)
            admitted = True
            if broken_keeper:
                with self.assertRaises(AssertionError) as caught:
                    self.assert_drained(job, data['pids'], handles)
                self.assertIn('still ran', str(caught.exception))
            else:
                self.assert_drained(job, data['pids'], handles)
        finally:
            if admitted and second.poll() is None:
                self.release(second)
            job.k.TerminateJobObject(job.handle, 1)
            for handle in handles:
                ctypes.windll.kernel32.WaitForSingleObject(handle, 10000)
                ctypes.windll.kernel32.CloseHandle(handle)
            job.close()
            if nested is not None:
                nested.close()

    @unittest.skipUnless(os.name == 'nt', 'Windows job-object regression')
    def test_killed_executor_drains_children_and_grandchildren_before_next_admission(self):
        for number in range(3):
            with self.subTest(repetition=number, keeper='real'):
                self.drain_round(number)
        # One negative-control round is enough: that keeper leaves a live subtree behind, so the check fails on a
        # standing condition rather than on a few-millisecond window (GPT 2026-11-13).
        with self.subTest(repetition=0, keeper='never terminates'):
            self.drain_round(0, broken_keeper=True)

    # TODO (deferred by the user 2026-11-13, not done): a keeper that calls TerminateJobObject and returns without
    # waiting for active() to reach 0 still passes three runs of three repetitions (GPT 2026-11-13), so this file does
    # not yet catch "terminated but never confirmed". Catching it needs a deterministic event or barrier around the
    # confirmation step, asserting no next suite is admitted before the confirmation finishes, and it must fail when
    # the confirmation is removed. The pause-before-stop() ordering test above does not cover it.

    def test_publishing_wait_longer_than_timeout_does_not_spend_execution_budget(self):
        import json
        first = self.start('blocker')
        self.acquire(first)
        work, home = self.root / 'candidate', self.root / 'app'
        (work / 'tests').mkdir(parents=True)
        (work / 'tests/test_memorynet.py').touch()
        home.mkdir()
        release._progress(home, 'tests')
        queued, finished, result = threading.Event(), threading.Event(), queue.Queue()
        command = [sys.executable, '-B', '-m', 'memorynet.testrun', '--checked-copy',
                   str(work), str(home / 'test-proofs'), str(home / 'test-report.json'),
                   '1', str(home), str(os.getpid())]
        executed = []
        def execute(command, **kwargs):
            self.assertEqual(kwargs['timeout'], 3)
            state = json.loads((home / 'test-queue.json').read_text(encoding='utf-8'))
            self.assertIsNotNone(state['acquired'], 'test command ran before admission')
            executed.append(command[4])
            return subprocess.CompletedProcess(command, 3 if command[4] == '--reuse-copy' else 0, b'done\n', b'')
        original = testjobs.queue_status
        def status(*args, **kwargs):
            original(*args, **kwargs)
            if args[2].startswith('全套排队：'):
                queued.set()
        def publish():
            try:
                result.put(release._candidate_tests(command,
                                                    work, home, dict(os.environ)))
            except BaseException as error:
                result.put(error)
            finally:
                finished.set()
        with patch.object(testjobs, 'queue_root', return_value=self.root / 'queue'), \
                patch.object(testjobs, 'queue_status', side_effect=status), \
                patch.object(testjobs, 'run_process', side_effect=execute), patch.object(release, 'TEST_TIMEOUT', 3):
            thread = threading.Thread(target=publish)
            thread.start()
            try:
                self.assertTrue(queued.wait(12), 'publish did not report its waiting rank')
                self.assertFalse(finished.wait(3.5), 'waiting incorrectly consumed the three-second test timeout')
                with patch.object(release, 'publishing', return_value=True):
                    self.assertIn('第 1 位', release.progress(home)['queue'])
            finally:
                self.release(first)
                thread.join(timeout=15)
            self.assertFalse(thread.is_alive(), 'publish never returned after admission')
        answer = result.get_nowait()
        if isinstance(answer, BaseException):
            raise answer
        self.assertEqual(answer.returncode, 0, answer.stderr)
        self.assertEqual(answer.stdout.strip(), b'done')
        self.assertEqual(executed, ['--reuse-copy', '--checked-copy'])
        timing = json.loads((home / release.TIMING).read_text(encoding='utf-8'))
        self.assertGreaterEqual(timing['tests_wait'], 3.5)
        self.assertIsInstance(timing['tests'], int)
        self.assertFalse(timing['reused'])
        release._progress(home, 'tests')
        with patch.object(release, 'publishing', return_value=True):
            shown = release.progress(home)
        self.assertEqual(shown['last_tests'], timing['tests'])
        self.assertEqual(shown['last_wait'], timing['tests_wait'])

    def test_execution_and_waiting_clocks_are_recorded_separately(self):
        import contextlib
        import json
        from types import SimpleNamespace
        from unittest.mock import Mock
        work, home = self.root / 'clock-candidate', self.root / 'clock-home'
        (work / 'tests').mkdir(parents=True)
        (work / 'tests/test_memorynet.py').touch()
        home.mkdir()
        clock = SimpleNamespace(monotonic=Mock(side_effect=[100, 900, 912]))
        command = [sys.executable, '-B', '-m', 'memorynet.testrun', '--checked-copy',
                   str(work), str(home / 'test-proofs'), str(home / 'test-report.json'),
                   '1', str(home), str(os.getpid())]
        missed = subprocess.CompletedProcess(command, 3, b'', b'')
        completed = subprocess.CompletedProcess(command, 0, b'OK', b'')
        with patch.object(release, 'time', clock), patch.object(release, 'TEST_TIMEOUT', 5), \
                patch.object(testjobs, 'full_slot', return_value=contextlib.nullcontext()), \
                patch.object(testjobs, 'run_process', side_effect=[missed, completed]) as run:
            self.assertIs(release._candidate_tests(command, work, home, {}), completed)
        self.assertEqual([call.args[0][4] for call in run.call_args_list], ['--reuse-copy', '--checked-copy'])
        self.assertTrue(all(call.kwargs['timeout'] == 5 for call in run.call_args_list))
        self.assertEqual(command[4], '--checked-copy', 'reuse probe mutated the execution command')
        self.assertEqual(run.call_args.kwargs['timeout'], 5, 'queue wait was deducted from the execution budget')
        timing = json.loads((home / release.TIMING).read_text(encoding='utf-8'))
        self.assertEqual(timing, {'tests': 12, 'tests_wait': 800, 'reused': False})

    @unittest.skipUnless(os.name == 'nt', 'Windows job-object regression')
    def test_test_timeout_terminates_the_whole_child_tree(self):
        import ctypes
        import json
        import uuid
        from ctypes import wintypes as w
        path = self.root / 'pids.json'
        name = 'Local\\LeswiTimeoutTest-' + uuid.uuid4().hex
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateEventW.argtypes = [ctypes.c_void_p, w.BOOL, w.BOOL, w.LPCWSTR]
        kernel.CreateEventW.restype = w.HANDLE
        kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
        kernel.CloseHandle.argtypes = [w.HANDLE]
        event = kernel.CreateEventW(None, True, False, name)
        self.assertTrue(event)
        script = '''
import ctypes, json, os, pathlib, subprocess, sys, time
child = subprocess.Popen([sys.executable, '-B', '-c', 'import time; time.sleep(120)'])
pathlib.Path(sys.argv[1]).write_text(json.dumps([os.getpid(), child.pid]))
k = ctypes.WinDLL('kernel32', use_last_error=True)
k.OpenEventW.restype = ctypes.c_void_p
h = k.OpenEventW(2, False, sys.argv[2])
assert h
assert k.SetEvent(ctypes.c_void_p(h))
k.CloseHandle(ctypes.c_void_p(h))
time.sleep(120)
'''
        communicate = testjobs._TreePopen.communicate
        def after_ready(proc, *args, **kwargs):
            if kwargs.get('timeout') is not None:
                # Arm the short timeout only after both processes exist, not during Python startup.
                # This is a test-only handshake; the production timeout is not relaxed.
                self.assertEqual(kernel.WaitForSingleObject(event, 15000), 0, 'test tree never became ready')
            return communicate(proc, *args, **kwargs)
        try:
            with patch.object(testjobs._TreePopen, 'communicate', after_ready):
                with self.assertRaises(subprocess.TimeoutExpired):
                    testjobs.run_process([sys.executable, '-B', '-c', script, str(path), name],
                                         capture_output=True, timeout=1)
            for pid in json.loads(path.read_text()):
                try:
                    handle = testjobs._open(pid)
                except ProcessLookupError:
                    continue
                try:
                    self.assertEqual(kernel.WaitForSingleObject(handle, 0), 0)
                finally:
                    kernel.CloseHandle(handle)
        finally:
            kernel.CloseHandle(event)

    def test_killed_waiter_does_not_leave_a_guarded_stale_ticket(self):
        first, waiter = self.start('first'), None
        self.acquire(first)
        waiter = self.start('waiter')
        self.assertIn('第 1 位', self.line(waiter))
        waiter.kill()
        waiter.wait(timeout=10)
        next_one = self.start('next')
        # The disconnected keeper may still be removing its now-empty ticket, and it holds the queue position in
        # front of this one until it is admitted and sees its owner is gone.
        self.line(next_one)
        self.release(first)
        self.acquire_within(next_one)
        self.release(next_one)
        self.assertEqual(list((self.root / 'queue').glob('*.ticket')), [])

    def test_guardian_crash_fails_closed_instead_of_reclaiming_unconfirmed_children(self):
        root = self.root / 'queue'
        root.mkdir()
        (root / '0001-dead.ticket').write_text('{"keeper": 99999999}')
        with self.assertRaisesRegex(RuntimeError, '尚未确认子树结束'):
            testjobs._active(root)
        self.assertTrue((root / '0001-dead.ticket').exists())


    @unittest.skipUnless(os.name == 'nt', 'Windows job-object admission')
    def test_nested_verified_process_keeps_admission_even_with_a_sanitized_environment(self):
        source = str(pathlib.Path(__file__).resolve().parents[1])
        nested = '''
import sys
sys.path.insert(0, SOURCE)
from memorynet.testjobs import full_slot
with full_slot(lambda text: (_ for _ in ()).throw(AssertionError('queued twice: ' + text))):
    print('nested admitted')
'''.replace('SOURCE', repr(source))
        child = '''
import sys
sys.path.insert(0, SOURCE)
from memorynet import testjobs, testproof
with testjobs.full_slot(lambda text: (_ for _ in ()).throw(AssertionError('queued twice: ' + text))):
    result = testjobs.run_process([sys.executable, '-B', '-c', NESTED], env=testproof.environment(),
                                 capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
    print(result.stdout.decode().strip())
'''.replace('SOURCE', repr(source)).replace('NESTED', repr(nested))
        with testjobs.full_slot(lambda _: None, root=self.root / 'queue'):
            result = testjobs.run_process([sys.executable, '-B', '-c', child],
                                         env=testproof.environment(), capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), b'nested admitted')


    @unittest.skipUnless(os.name == 'nt', 'Windows job-object confirmation ordering')
    def test_next_admission_waits_until_job_empty_confirmation_has_returned(self):
        import ctypes
        import uuid
        from ctypes import wintypes as w
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateEventW.argtypes = [ctypes.c_void_p, w.BOOL, w.BOOL, w.LPCWSTR]
        kernel.CreateEventW.restype = w.HANDLE
        kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
        kernel.SetEvent.argtypes = [w.HANDLE]
        kernel.CloseHandle.argtypes = [w.HANDLE]
        names = ['Local\\LeswiDrainTest-' + uuid.uuid4().hex for _ in range(2)]
        entered, proceed = [kernel.CreateEventW(None, True, False, name) for name in names]
        self.assertTrue(entered and proceed)
        # Test-only subprocess wrapper: pause the keeper's confirmation method before it returns.
        # No sleeps or hooks are added to production code, and no process-start race is assumed.
        keeper = '''
import ctypes, sys
from memorynet import testjobs
k = ctypes.WinDLL('kernel32', use_last_error=True)
k.OpenEventW.restype = ctypes.c_void_p
entered = k.OpenEventW(2, False, ENTERED)
proceed = k.OpenEventW(0x100000, False, PROCEED)
assert entered and proceed
stop = testjobs._WinJob.stop
def confirmed(job):
    stop(job)
    k.SetEvent(ctypes.c_void_p(entered))
    assert k.WaitForSingleObject(ctypes.c_void_p(proceed), 15000) == 0
    k.CloseHandle(ctypes.c_void_p(entered))
    k.CloseHandle(ctypes.c_void_p(proceed))
testjobs._WinJob.stop = confirmed
testjobs._keep_slot(sys.argv[1])
'''.replace('ENTERED', repr(names[0])).replace('PROCEED', repr(names[1]))
        setup = '''
from memorynet import testjobs
real_popen = testjobs.subprocess.Popen
def start(args, **kwargs):
    if 'memorynet.testjobs' in args and '--keep-slot' in args:
        args = [args[0], '-B', '-c', KEEPER, args[-1]]
    return real_popen(args, **kwargs)
testjobs.subprocess.Popen = start
'''.replace('KEEPER', repr(keeper))
        arrived, errors = threading.Event(), queue.Queue()
        try:
            first = self.start('confirmation', setup + CHILD)
            self.acquire(first)
            second = self.start('next')
            self.assertIn('第 1 位', self.line(second))
            first.kill()
            first.wait(timeout=10)
            self.assertEqual(kernel.WaitForSingleObject(entered, 15000), 0, 'keeper did not reach confirmation')
            def read_admission():
                try:
                    self.acquire(second)
                    arrived.set()
                except BaseException as error:
                    errors.put(error)
            thread = threading.Thread(target=read_admission)
            thread.start()
            try:
                self.assertFalse(arrived.wait(0.4), 'slot was released before job-empty confirmation returned')
            finally:
                kernel.SetEvent(proceed)
                thread.join(timeout=15)
            self.assertTrue(errors.empty(), repr(list(errors.queue)))
            self.assertTrue(arrived.is_set(), 'next suite did not acquire after confirmation')
            self.release(second)
        finally:
            kernel.SetEvent(proceed)
            kernel.CloseHandle(entered)
            kernel.CloseHandle(proceed)


class EnvironmentAndImpactTests(unittest.TestCase):
    def test_runtime_and_localappdata_are_both_part_of_environment_identity(self):
        with tempfile.TemporaryDirectory(prefix='ls-env-') as tmp:
            root = pathlib.Path(tmp)
            with patch.dict(os.environ, LOCALAPPDATA=str(root / 'local-a'), MEMORYNET_RUNTIME=str(root / 'runtime-a')):
                first = testproof.environment()
                with patch.dict(os.environ, LOCALAPPDATA=str(root / 'local-b')):
                    second = testproof.environment()
                with patch.dict(os.environ, MEMORYNET_RUNTIME=str(root / 'runtime-b')):
                    third = testproof.environment()
            self.assertEqual(first['LOCALAPPDATA'], str(root / 'local-a'))
            self.assertEqual(first['MEMORYNET_RUNTIME'], str(root / 'runtime-a'))
            self.assertNotEqual(testproof.digest(first), testproof.digest(second))
            self.assertNotEqual(testproof.digest(first), testproof.digest(third))

    def test_development_test_child_uses_official_runtime_not_old_source_runtime(self):
        with tempfile.TemporaryDirectory(prefix='ls-env-') as tmp:
            root = pathlib.Path(tmp)
            env = dict(os.environ)
            env.pop('MEMORYNET_RUNTIME', None)
            with patch.dict(os.environ, env, clear=True), patch.object(testrun, 'app_home', return_value=root / 'app'), \
                    patch.object(testjobs, 'run_process') as run:
                run.return_value.returncode = 0
                run.return_value.stdout = b'Ran 1 test in 0.0s\n\nOK\n'
                run.return_value.stderr = b''
                testrun._run(['tests.test_sample'], '.', time.time() + 10)
            child_env = run.call_args.kwargs['env']
            self.assertEqual(child_env['MEMORYNET_RUNTIME'], str(root / 'app/runtime'))

    def test_fake_cli_selects_all_nine_consumers_and_never_reuses_a_full_receipt(self):
        users = set(testimpact.FAKE_CLI_USERS)
        self.assertEqual(len(users), 9)
        groups = [['tests.' + name] for name in sorted(users)] + [['tests.test_yard_render']]
        kept, plan = testimpact.select({'tests/fake_cli.py': 'old'}, {'tests/fake_cli.py': 'new'}, groups)
        self.assertEqual(plan['scope'], 'ordinary')
        self.assertEqual(plan['dependencies'], sorted(users))
        self.assertEqual({g[0] for g in kept}, {'tests.' + name for name in users})
        self.assertNotIn(['tests.test_yard_render'], kept)
        self.assertFalse(testproof.complete({'ok': True, 'scope': plan['scope']}))


if __name__ == '__main__':
    unittest.main()
