"""The parallel test runner (memorynet/testrun.py) that the publish step uses."""
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from memorynet import testrun  # noqa: E402
from memorynet.paths import SOURCE, runtime_dir  # noqa: E402

PASS = 'import unittest\n\nclass A(unittest.TestCase):\n    def test_one(self):\n        pass\n\n    def test_two(self):\n        pass\n'
FAIL = 'import unittest\n\nclass B(unittest.TestCase):\n    def test_wrong(self):\n        self.assertEqual(1, 2)\n'
# Fails the first time it runs, passes after: like a test that missed its time under load.
ONCE = ('import pathlib\nimport unittest\n\nclass C(unittest.TestCase):\n    def test_once(self):\n'
        '        mark = pathlib.Path(__file__).with_name("ran-once")\n        if not mark.exists():\n'
        '            mark.write_text("x")\n            self.fail("first time: missed its time")\n')
# 2026-11-11: Claude's test_build and test_release closed a database under a background thread; the thread's exception
# was only printed, the process exited 0 and the whole suite still read "OK". Such an exception must fail its group.
THREAD_FAIL = ('import threading, unittest\n\n'
               'def boom():\n'
               '    raise ValueError("background exploded")\n\n'
               'class D(unittest.TestCase):\n'
               '    def test_spawns_a_thread(self):\n'
               '        worker = threading.Thread(target=boom, name="bg-worker")\n'
               '        worker.start()\n'
               '        worker.join()\n')
# The same kind of thread, but it deals with its own error (and one ends itself quietly): not the group's failure.
THREAD_HANDLED = ('import sys, threading, unittest\n\n'
                  'def safe():\n'
                  '    try:\n'
                  '        raise ValueError("handled")\n'
                  '    except ValueError:\n'
                  '        pass\n'
                  '    sys.exit(0)\n\n'
                  'class E(unittest.TestCase):\n'
                  '    def test_the_thread_deals_with_its_own_error(self):\n'
                  '        worker = threading.Thread(target=safe, name="safe-worker")\n'
                  '        worker.start()\n'
                  '        worker.join()\n')
# A test that raises in a thread on purpose says so (the crash log's own test does), naming the thread and the class;
# the group still passes.
THREAD_DECLARED = ('import sys, threading, unittest\n'
                   f'sys.path.insert(0, {str(SOURCE)!r})\n'
                   'from memorynet import testrun\n\n'
                   'def boom():\n'
                   '    raise ValueError("expected boom")\n\n'
                   'class F(unittest.TestCase):\n'
                   '    def test_raises_on_purpose(self):\n'
                   "        testrun.expect_thread_errors(thread='expected-worker', error=ValueError)\n"
                   '        worker = threading.Thread(target=boom, name="expected-worker")\n'
                   '        worker.start()\n'
                   '        worker.join()\n')
# 2026-11-11, GPT's review: the guard's own last words could fail and the exit code stayed 0 -- here a test leaves
# sys.stdout as None, so the closing flush used to raise before os._exit(1).
THREAD_NO_STDOUT = ('import sys, threading, unittest\n\n'
                    'def boom():\n'
                    '    raise ValueError("background exploded")\n\n'
                    'class G(unittest.TestCase):\n'
                    '    def test_leaves_stdout_unusable(self):\n'
                    '        worker = threading.Thread(target=boom, name="no-stdout-worker")\n'
                    '        worker.start()\n'
                    '        worker.join()\n'
                    '        sys.stdout = None\n')
# The same, with an exception that cannot even be turned into text: formatting it used to break the guard.
THREAD_NO_TEXT = ('import threading, unittest\n\n'
                  'class Ugly(ValueError):\n'
                  '    def __str__(self):\n'
                  '        raise RuntimeError("no text")\n\n'
                  'def boom():\n'
                  '    raise Ugly("x")\n\n'
                  'class H(unittest.TestCase):\n'
                  '    def test_raises_without_text(self):\n'
                  '        worker = threading.Thread(target=boom, name="silent-worker")\n'
                  '        worker.start()\n'
                  '        worker.join()\n')
# GPT's review: the check used to be registered after the tests, and atexit runs last-in-first-out, so this test's own
# exit callback (which wakes a daemon thread and joins it) raised after the check had already found nothing.
THREAD_AT_EXIT = ('import atexit, threading, unittest\n'
                  'wake = threading.Event()\n'
                  'def boom():\n'
                  '    wake.wait(10)\n'
                  '    raise ValueError("background exploded at exit")\n'
                  'worker = threading.Thread(target=boom, name="exit-worker", daemon=True)\n'
                  'worker.start()\n'
                  'def one_last_look():\n'
                  '    wake.set()\n'
                  '    worker.join(10)\n'
                  'atexit.register(one_last_look)\n\n'
                  'class I(unittest.TestCase):\n'
                  '    def test_leaves_a_daemon_thread_behind(self):\n'
                  '        pass\n')
# A thread still running when the tests end: the interpreter joins it before any exit callback, so it counts too.
THREAD_LEFT_RUNNING = ('import threading, time, unittest\n\n'
                       'def boom():\n'
                       '    time.sleep(0.3)\n'
                       '    raise ValueError("background exploded late")\n\n'
                       'class K(unittest.TestCase):\n'
                       '    def test_starts_a_thread_and_returns(self):\n'
                       '        threading.Thread(target=boom, name="late-worker").start()\n')
# GPT's review: an unused declaration used to stand for the rest of the group and swallowed the next test's error.
STALE_DECLARATION = ('import sys, threading, unittest\n'
                     f'sys.path.insert(0, {str(SOURCE)!r})\n'
                     'from memorynet import testrun\n\n'
                     'def boom():\n'
                     '    raise RuntimeError("nobody expected this")\n\n'
                     'class L(unittest.TestCase):\n'
                     '    def test_a_declares_but_raises_nothing(self):\n'
                     "        testrun.expect_thread_errors(thread='整理', error=ValueError)\n"
                     '    def test_b_raises_from_another_thread(self):\n'
                     '        worker = threading.Thread(target=boom, name="other-worker")\n'
                     '        worker.start()\n'
                     '        worker.join()\n')
# A declaration is for that thread and that class: the thread's name matches, the class does not.
WRONG_DECLARED_CLASS = ('import sys, threading, unittest\n'
                        f'sys.path.insert(0, {str(SOURCE)!r})\n'
                        'from memorynet import testrun\n\n'
                        'def boom():\n'
                        '    raise ValueError("not the declared kind")\n\n'
                        'class M(unittest.TestCase):\n'
                        '    def test_declares_another_class(self):\n'
                        "        testrun.expect_thread_errors(thread='mine', error=KeyError)\n"
                        '        worker = threading.Thread(target=boom, name="mine")\n'
                        '        worker.start()\n'
                        '        worker.join()\n')
# GPT's review 2026-11-11 (second look): a test that runs a suite itself leaves the inner groups' mark lines in its own
# group's output. The inner group's name merely begins with the outer one's (tests.test_review_child for
# tests.test_review), so it used to be read as the outer group's own verdict.
NESTED_CHILD = ('import threading, unittest\n\n'
                'def boom():\n'
                '    raise ValueError("inner group exploded")\n\n'
                'class N(unittest.TestCase):\n'
                '    def test_spawns_a_thread(self):\n'
                '        worker = threading.Thread(target=boom, name="inner-worker")\n'
                '        worker.start()\n'
                '        worker.join()\n')
NESTED_RUN = ('import pathlib, shutil, sys, tempfile, unittest\n'
              f'sys.path.insert(0, {str(SOURCE)!r})\n'
              'from memorynet import testrun\n\n'
              f'CHILD = {NESTED_CHILD!r}\n'
              'class O(unittest.TestCase):\n'
              '    def test_runs_a_suite_whose_group_name_begins_with_mine(self):\n'
              '        folder = pathlib.Path(tempfile.mkdtemp())\n'
              '        self.addCleanup(lambda: shutil.rmtree(folder, ignore_errors=True))\n'
              '        (folder / "tests").mkdir()\n'
              '        (folder / "tests" / "test_review_child.py").write_text(CHILD, encoding="utf-8")\n'
              '        lines = []\n'
              '        self.assertFalse(testrun.run(str(folder), workers=1, write=lines.append))\n'
              '        inner = "\\n".join(lines)\n'
              '        assert testrun.THREADS_FAILED + "tests.test_review_child" in inner, inner\n'
              '        print(inner)  # like a test that shows what the suite it ran said\n')
# Writes down when its body ran, so the two phases and the yard's parallelism can be measured. One file per group,
# not one shared log: several processes appending to one file on Windows can overwrite each other's line.
TIMED = ('import json, os, pathlib, time, unittest\n'
         'OUT = pathlib.Path(os.environ["TESTRUN_TIMING"])\n'
         'class Timed(unittest.TestCase):\n'
         '    def test_body(self):\n'
         '        began = time.time()\n'
         '        time.sleep(0.6)\n'
         '        (OUT / (__name__ + ".json")).write_text(json.dumps([began, time.time()]), encoding="utf-8")\n')


# Stands in for tests/test_yard_first_person.py: its prebake() is the runner's background bake (TESTRUN_BAKE: "once"
# fails the first bake, "never" every bake), its test notes whether the runner told it the yard was baked.
FAKE_BAKE = ('import json, os, pathlib, time, unittest\n'
             'OUT = pathlib.Path(os.environ["TESTRUN_TIMING"])\n'
             'import threading\n'
             'def prebake():\n'
             '    began = time.time()\n'
             '    mode, mark = os.environ.get("TESTRUN_BAKE"), OUT / "baked-once"\n'
             '    tries = len(list(OUT.glob("try-*"))) + 1\n'
             '    (OUT / ("try-%d" % tries)).write_text("x")\n'
             '    if mode == "thread":\n'
             '        def broken():\n'
             '            raise RuntimeError("a bake thread broke unseen")\n'
             '        worker = threading.Thread(target=broken, name="bake-worker")\n'
             '        worker.start()\n'
             '        worker.join()\n'
             '    if mode == "never" or (mode == "once" and not mark.exists()):\n'
             '        mark.write_text("x")\n'
             '        raise RuntimeError("the yard page broke while baking, try %d" % tries)\n'
             '    time.sleep(0.6)\n'
             '    (OUT / "bake.json").write_text(json.dumps([began, time.time()]), encoding="utf-8")\n'
             '    return 0\n'
             'class Told(unittest.TestCase):\n'
             '    def test_told(self):\n'
             '        began = time.time()\n'
             '        (OUT / (__name__ + ".json")).write_text(json.dumps([began, time.time()]), encoding="utf-8")\n'
             '        (OUT / "told.json").write_text(json.dumps(os.environ.get("LESWI_YARD_PREBAKED")), encoding="utf-8")\n')
SLOW = TIMED.replace('time.sleep(0.6)', 'time.sleep(2)')


def _spans(folder):
    """module -> {'start': t, 'end': t}, from the files every TIMED test left."""
    return {path.stem: dict(zip(('start', 'end'), json.loads(path.read_text(encoding='utf-8'))))
            for path in folder.glob('*.json')}


def _at_once(spans):
    """Most of these spans running at the same moment."""
    events = sorted((t, delta) for span in spans.values() for t, delta in ((span['start'], 1), (span['end'], -1)))
    now = most = 0
    for _, delta in events:
        now += delta
        most = max(most, now)
    return most


class RunnerTests(unittest.TestCase):
    def make(self, files):
        folder = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__('shutil').rmtree(folder, ignore_errors=True))
        (folder / 'tests').mkdir()
        for name, text in files.items():
            (folder / 'tests' / name).write_text(text, encoding='utf-8')
        return folder

    def test_discovery_groups_and_retries_use_clean_temporary_homes(self):
        folder = self.make({})
        parent = folder / 'parent-data'
        home = parent / 'AIWorkbench' / 'MemoryNet-new' / 'app'
        home.mkdir(parents=True)
        lock = home / 'release.lock'
        lock.write_text(str(os.getpid()), encoding='utf-8')
        runtime = str(runtime_dir())
        records = folder / 'homes.jsonl'
        # The import runs during discovery too; the first test run fails deliberately to exercise the retry.
        body = (
            'import json, os, pathlib, subprocess, sys, unittest\n'
            f'sys.path.insert(0, {str(SOURCE)!r})\n'
            'from memorynet.paths import app_home, data_root, runtime_dir\n'
            'from memorynet.release import publishing\n'
            f'assert os.environ["LOCALAPPDATA"] != {str(parent)!r}\n'
            f'assert str(runtime_dir()) == {runtime!r}\n'
            'assert not publishing()\n'
            'app_home().mkdir(parents=True)\n'
            '(data_root() / "test-only").write_text("isolated", encoding="utf-8")\n'
            f'with pathlib.Path({str(records)!r}).open("a", encoding="utf-8") as out:\n'
            '    out.write(json.dumps(os.environ["LOCALAPPDATA"]) + "\\n")\n'
            'child = subprocess.check_output([sys.executable, "-B", "-c", '
            '\'import os; print(os.environ["LOCALAPPDATA"])\'], text=True)\n'
            'assert child.strip() == os.environ["LOCALAPPDATA"]\n'
        )
        (folder / 'tests' / 'test_isolated.py').write_text(body + ONCE, encoding='utf-8')
        lines = []
        with patch.dict(os.environ, LOCALAPPDATA=str(parent), MEMORYNET_RUNTIME=runtime):
            self.assertTrue(testrun.run(str(folder), workers=2, write=lines.append), '\n'.join(lines))
            self.assertEqual(os.environ['LOCALAPPDATA'], str(parent))
            self.assertEqual(os.environ['MEMORYNET_RUNTIME'], runtime)
        homes = [pathlib.Path(json.loads(line)) for line in records.read_text(encoding='utf-8').splitlines()]
        self.assertEqual(len(homes), 3)  # discovery, first run, retry
        self.assertEqual(len(set(homes)), 3)
        self.assertTrue(all(not home.exists() for home in homes))
        self.assertEqual(list(parent.rglob('*')), [home.parent.parent, home.parent, home, lock])
        self.assertEqual(lock.read_text(encoding='utf-8'), str(os.getpid()))
        self.assertIn(testrun.RETRIED, '\n'.join(lines))

    def test_release_fixtures_preserve_the_inherited_runtime(self):
        # A fixture must restore the runner's runtime, including between consecutive test cases.
        script = (
            'import os\n'
            'from tests.test_release import PublishTests, HeldChangesTests, UnfinishedChangeTests\n'
            'from memorynet.paths import runtime_dir\n'
            'runtime = os.environ["MEMORYNET_RUNTIME"]\n'
            # Driven by hand, so the class-level fixture is too: the publish tests share one source per class since
            # 2026-11-13 (setUpClass), and setUp alone found no self.source.
            'for cls in (PublishTests, HeldChangesTests, UnfinishedChangeTests):\n'
            '    cls.setUpClass()\n'
            '    try:\n'
            '        for _ in range(2):\n'
            '            case = cls()\n'
            '            try:\n'
            '                case.setUp()\n'
            '                assert str(runtime_dir()) == runtime\n'
            '            finally:\n'
            '                case.doCleanups()\n'
            '            assert os.environ.get("MEMORYNET_RUNTIME") == runtime, cls.__name__\n'
            '    finally:\n'
            '        cls.tearDownClass()\n'
            '        cls.doClassCleanups()\n'
        )
        result = testrun._test_process(['-c', script], str(SOURCE), 60)
        self.assertEqual(result.returncode, 0, (result.stdout + result.stderr).decode('utf-8', 'replace'))

    def test_one_group_per_file_most_tests_first(self):
        folder = self.make({'test_pass.py': PASS, 'test_fail.py': FAIL})
        self.assertEqual(testrun.units(str(folder)), [['tests.test_pass'], ['tests.test_fail']])

    def test_the_publish_tests_run_in_pieces_side_by_side(self):
        # 2026-11-07: the whole suite waited on test_release alone; its tests are independent, so it runs in pieces
        many = 'import unittest\n\nclass R(unittest.TestCase):\n' + ''.join(
            f'    def test_{n:02d}(self):\n        pass\n' for n in range(testrun.CHUNK + 3))
        folder = self.make({'test_release.py': many, 'test_pass.py': PASS})
        groups = testrun.units(str(folder))
        self.assertEqual([len(g) for g in groups[:2]], [testrun.CHUNK, 3])
        self.assertTrue(all(name.startswith('tests.test_release.R.test_') for g in groups[:2] for name in g))
        self.assertEqual(groups[2:], [['tests.test_pass']])
        lines = []
        self.assertTrue(testrun.run(str(folder), workers=2, write=lines.append), '\n'.join(lines))
        self.assertIn(f'Ran {testrun.CHUNK + 3 + 2} tests', '\n'.join(lines))

    def test_slow_group_report_includes_successes_and_distinguishes_retries(self):
        groups = [['tests.test_fast'], ['tests.test_slow']]
        lines = []
        results = [(groups[0], True, {'ran': 1}, 'OK'), (groups[1], False, {}, 'first failure'),
                   (groups[1], True, {'ran': 1}, 'OK')]
        with patch.object(testrun, '_run', side_effect=results), patch.object(testrun.time, 'perf_counter',
                                                                              side_effect=[0, 1, 1, 6, 6, 9]):
            self.assertTrue(testrun._run_all(groups, '.', 100, {}, 1, testrun.time.time(), {}, [], lines.append))
        report = lines[lines.index('用时最长的测试组（含进程启动和清理；并行用时不能相加）：') + 1:][:3]
        self.assertEqual(report, ['  5.0 秒 · tests.test_slow', '  3.0 秒 · tests.test_slow（单独重跑）',
                                  '  1.0 秒 · tests.test_fast'])
        self.assertEqual(lines[-1], 'OK')

    def test_a_failure_fails_the_run_and_is_shown_with_unittest_like_closing_lines(self):
        folder = self.make({'test_pass.py': PASS, 'test_fail.py': FAIL})
        lines = []
        self.assertFalse(testrun.run(str(folder), workers=2, write=lines.append))
        text = '\n'.join(lines)
        self.assertIn('test_wrong', text)  # the failing test's own output
        self.assertIn('Ran 3 tests', text)
        self.assertTrue(lines[-1].startswith('FAILED'), lines[-1])

    def test_all_passing_reads_ok(self):
        folder = self.make({'test_pass.py': PASS})
        lines = []
        self.assertTrue(testrun.run(str(folder), workers=2, write=lines.append))
        self.assertIn('Ran 2 tests', '\n'.join(lines))
        self.assertEqual(lines[-1], 'OK')

    def test_a_group_passing_when_run_again_keeps_its_first_output(self):
        # Found 2026-11-01: only the group's name was kept, so three first failures of test_modes left nothing to read.
        folder = self.make({'test_pass.py': PASS, 'test_once.py': ONCE})
        lines = []
        self.assertTrue(testrun.run(str(folder), workers=2, write=lines.append))
        text = '\n'.join(lines)
        self.assertIn(testrun.RETRIED + 'test_once', text)
        self.assertIn(testrun.FIRST + 'tests.test_once', text)
        self.assertIn('first time: missed its time', text)  # the first run's own failure
        self.assertIn('FAIL: test_once', text)
        self.assertIn('Ran 3 tests', text)
        self.assertEqual(lines[-1], 'OK')  # still read as passed by release.py

    def test_the_yard_phase_never_overlaps_the_ordinary_pool_and_runs_at_most_three(self):
        # 11-10: a publish's yard tests timed out while the ordinary pool had the machine busy, so the yard moved to a
        # second phase with a smaller pool. Two promises to hold: no ordinary group is still running when the first
        # yard group starts, and at most YARD_WORKERS yard groups run at once, never more than the caller asked for.
        folder = self.make({**{f'test_yard_{n}.py': TIMED for n in 'abcdef'},
                            **{f'test_plain_{n}.py': TIMED for n in 'abc'}})
        log = folder / 'timing'
        log.mkdir()
        for workers, limit in ((6, testrun.YARD_WORKERS), (2, 2)):  # the smaller caller limit wins
            for old in log.glob('*.json'):
                old.unlink()
            lines = []
            with patch.dict(os.environ, TESTRUN_TIMING=str(log)):
                # 11-11: a publish with an unchanged yard sets LESWI_SKIP_YARD for its whole run; inherited here, it left
                # out this test's own yard groups. patch.dict restores it on exit.
                os.environ.pop('LESWI_SKIP_YARD', None)
                self.assertTrue(testrun.run(str(folder), workers=workers, write=lines.append), '\n'.join(lines))
            spans = _spans(log)
            self.assertEqual(len(spans), 9, spans)  # every group ran once, no retry
            yard = {k: v for k, v in spans.items() if k.startswith('tests.test_yard')}
            ordinary = {k: v for k, v in spans.items() if not k.startswith('tests.test_yard')}
            self.assertEqual((len(ordinary), len(yard)), (3, 6))
            self.assertLessEqual(max(s['end'] for s in ordinary.values()), min(s['start'] for s in yard.values()),
                                 f'普通测试还没跑完，院子测试就开始了（workers={workers}）')
            self.assertLessEqual(_at_once(yard), limit,
                                 f'院子同时跑了 {_at_once(yard)} 组，超过了 {limit}（workers={workers}）')
            self.assertGreaterEqual(_at_once(yard), 2, f'院子没有同时跑起来（workers={workers}）')
            self.assertIn('院子测试：6 组，最多 %d 组同时跑' % limit, '\n'.join(lines))

    def bake_suite(self, mode=None):
        folder = self.make({'test_yard_first_person.py': FAKE_BAKE, 'test_yard_b.py': TIMED,
                            'test_plain_a.py': SLOW, 'test_plain_b.py': SLOW})
        log = folder / 'timing'
        log.mkdir()
        lines = []
        with patch.dict(os.environ, TESTRUN_TIMING=str(log), TESTRUN_BAKE=mode or ''):
            ok = testrun.run(str(folder), workers=4, write=lines.append)
        span = lambda name: json.loads((log / (name + '.json')).read_text(encoding='utf-8'))
        return ok, '\n'.join(lines), span

    def test_the_shared_yard_is_baked_while_the_ordinary_groups_run(self):
        # 11-13 (user): the yard groups used to wait inside the yard phase for whichever page baked the shared yard first
        # (room_style 35-43 s alone, 143 s so). It is baked beside the ordinary phase now, done before the yard starts.
        ok, text, span = self.bake_suite()
        self.assertTrue(ok, text)
        bake, plain = span('bake'), [span('tests.test_plain_a'), span('tests.test_plain_b')]
        yard = [span('tests.test_yard_first_person'), span('tests.test_yard_b')]
        self.assertLess(bake[0], max(end for _, end in plain), '烘焙没有和普通测试同时进行：\n' + text)
        self.assertLessEqual(bake[1], min(start for start, _ in yard), '院子测试在烘焙完成前就开始了：\n' + text)
        self.assertEqual(span('told'), '1', '院子测试没被告知共用院子已由运行器烤好')
        self.assertIn('院子共用烘焙：', text)
        self.assertNotIn(testrun.RETRIED, text)

    def test_a_failed_bake_is_baked_again_alone_and_named(self):
        ok, text, span = self.bake_suite('once')
        self.assertTrue(ok, text)
        self.assertIn('院子共用烘焙失败，单独再烤一次', text)
        self.assertIn(testrun.RETRIED + '院子共用烘焙', text)      # release.py keeps this first failure
        self.assertIn('the yard page broke while baking', text)
        self.assertLessEqual(span('bake')[1], span('tests.test_yard_b')[0], text)

    def test_a_bake_failing_again_fails_the_run_and_the_pages_do_not_bake_it_themselves(self):
        ok, text, span = self.bake_suite('never')
        self.assertFalse(ok, text)
        self.assertIn('院子共用烘焙失败（院子页面没有自己去烤', text)
        self.assertIn('the yard page broke while baking', text)
        self.assertEqual(span('told'), '1')       # so tests/test_yard_first_person.py raises instead of baking
        self.assertTrue(text.splitlines()[-1].startswith('FAILED'), text)
        # GPT 11-13: only the second failure was kept. Both are, the first one first.
        first, again = text.find('the yard page broke while baking, try 1'), text.find('the yard page broke while baking, try 2')
        self.assertGreaterEqual(first, 0, text)
        self.assertGreater(again, first, text)
        self.assertLess(text.find('第一次烘焙的报错'), first, text)
        self.assertLess(first, text.find('单独重烤的报错'), text)

    def test_a_thread_raising_in_the_bake_fails_it_though_the_bake_exits_0(self):
        # GPT 11-13: the bake was judged by its exit code alone; a thread's exception there left the whole run "OK".
        ok, text, span = self.bake_suite('thread')
        self.assertFalse(ok, text)
        self.assertIn(testrun.THREADS_FAILED + testrun.YARD_BAKE_NAME[0], text)
        self.assertIn('a bake thread broke unseen', text)
        self.assertIn('院子共用烘焙失败（院子页面没有自己去烤', text)
        self.assertTrue(text.splitlines()[-1].startswith('FAILED'), text)

    def test_first_run_spreads_browser_groups_without_changing_coverage(self):
        groups = [['tests.test_' + n] for n in ('a', 'b', 'c', 'd', 'one_ui', 'two_ui', 'three_ui')]
        ordered = testrun._spread_browsers(groups, 2)
        self.assertCountEqual(ordered, groups)
        self.assertEqual(ordered[:6:2], groups[4:])

    def test_ordinary_timing_reorders_whole_groups_and_never_reuses_results(self):
        folder = self.make({'test_memorynet.py': PASS})
        fast, slow = ['tests.test_fast'], ['tests.test_release.C.test_b', 'tests.test_release.C.test_a']
        groups = [fast, slow]
        record = folder / 'leswi-ordinary-test-seconds.json'
        record.write_text('not json', encoding='utf-8')
        seen = []

        def run(group, *args):
            seen.append(group)
            return group, True, {'ran': len(group)}, 'OK'

        with patch.object(testrun.tempfile, 'gettempdir', return_value=str(folder)), \
             patch.object(testrun, '_run', side_effect=run), \
             patch.object(testrun.time, 'perf_counter', side_effect=[0, 1, 1, 6, 6, 11, 11, 12]):
            for _ in range(2):
                totals = {}
                self.assertTrue(testrun._run_all(groups, folder, 100, {}, 1, 0, totals, [], lambda _: None))
                self.assertEqual(totals, {'ran': 3})
        self.assertEqual(seen, [fast, slow, slow, fast])
        self.assertEqual(json.loads(record.read_text(encoding='utf-8')), {fast[0]: 1, ' '.join(slow): 5})
        self.assertFalse((folder / testrun.YARD_SECONDS).exists())

    def test_the_slowest_yard_groups_start_first(self):
        record = pathlib.Path(tempfile.mkdtemp()) / testrun.YARD_SECONDS
        self.addCleanup(lambda: __import__('shutil').rmtree(record.parent, ignore_errors=True))
        record.write_text(json.dumps({'tests.test_yard_a': 30, 'tests.test_yard_b': 170, 'tests.test_yard_c': 90}),
                          encoding='utf-8')
        groups = [['tests.test_yard_a'], ['tests.test_yard_b'], ['tests.test_yard_c'], ['tests.test_yard_new']]
        # a group not timed yet goes first: it may be the slowest of all
        self.assertEqual(testrun._slowest_first(groups, record),
                         [['tests.test_yard_new'], ['tests.test_yard_b'], ['tests.test_yard_c'], ['tests.test_yard_a']])
        record.write_text('not json', encoding='utf-8')
        self.assertEqual(testrun._slowest_first(groups, record), groups)
        # and a run records its yard groups' first-run seconds for the next one
        folder = self.make({**{f'test_yard_{n}.py': TIMED for n in 'ab'}, 'test_plain_a.py': TIMED})
        (folder / 'timing').mkdir()
        record.unlink()
        lines = []
        with patch.object(testrun, '_yard_seconds_path', return_value=record), \
                patch.dict(os.environ, TESTRUN_TIMING=str(folder / 'timing')):
            self.assertTrue(testrun.run(str(folder), workers=2, write=lines.append), '\n'.join(lines))
        self.assertEqual(sorted(json.loads(record.read_text(encoding='utf-8'))), ['tests.test_yard_a', 'tests.test_yard_b'])

    def test_a_thread_raising_uncaught_fails_its_group(self):
        # The suite used to read "OK": a thread's exception is not unittest's, so the process still exited 0.
        folder = self.make({'test_pass.py': PASS, 'test_thread.py': THREAD_FAIL})
        lines = []
        self.assertFalse(testrun.run(str(folder), workers=2, write=lines.append))
        text = '\n'.join(lines)
        self.assertIn(testrun.THREADS_FAILED + 'tests.test_thread', text)  # which group
        self.assertIn('bg-worker', text)  # which thread
        self.assertIn('ValueError: background exploded', text)  # what
        self.assertIn('Ran 3 tests', text)  # the passing group and the retry, counted once
        self.assertTrue(lines[-1].startswith('FAILED'), lines[-1])
        self.assertIn('errors=1', lines[-1])

    def test_a_thread_that_deals_with_its_own_error_is_not_a_failure(self):
        folder = self.make({'test_thread_handled.py': THREAD_HANDLED})
        lines = []
        self.assertTrue(testrun.run(str(folder), workers=2, write=lines.append), '\n'.join(lines))
        self.assertEqual(lines[-1], 'OK')

    def test_a_test_may_declare_a_thread_error_as_expected(self):
        # tests/test_web.py raises in a thread on purpose to prove the crash log records it; that group must pass.
        folder = self.make({'test_thread_declared.py': THREAD_DECLARED})
        lines = []
        self.assertTrue(testrun.run(str(folder), workers=2, write=lines.append), '\n'.join(lines))
        text = '\n'.join(lines)
        self.assertIn('Ran 1 test', text)
        self.assertNotIn(testrun.RETRIED, text)  # passed the first time: the declaration was seen
        self.assertEqual(lines[-1], 'OK')

    def test_the_guard_still_fails_the_group_when_its_own_last_words_fail(self):
        # GPT's review 2026-11-11: the closing flush or the formatting broke, os._exit(1) was never reached and the
        # suite read "OK" although a thread had raised.
        for name, text in (('test_no_stdout.py', THREAD_NO_STDOUT), ('test_no_text.py', THREAD_NO_TEXT)):
            with self.subTest(name=name):
                folder = self.make({name: text})
                lines = []
                self.assertFalse(testrun.run(str(folder), workers=2, write=lines.append), '\n'.join(lines))
                written = '\n'.join(lines)
                self.assertIn(testrun.THREADS_FAILED + 'tests.' + name[:-3], written)
                self.assertTrue(lines[-1].startswith('FAILED'), lines[-1])

    def test_a_thread_raising_from_a_tests_own_exit_callback_fails_its_group(self):
        # GPT's review: the check ran before the callbacks the tests registered, so this one was never seen.
        folder = self.make({'test_thread_at_exit.py': THREAD_AT_EXIT})
        lines = []
        self.assertFalse(testrun.run(str(folder), workers=2, write=lines.append), '\n'.join(lines))
        text = '\n'.join(lines)
        self.assertIn(testrun.THREADS_FAILED + 'tests.test_thread_at_exit', text)
        self.assertIn('exit-worker', text)
        self.assertIn('ValueError: background exploded at exit', text)
        self.assertTrue(lines[-1].startswith('FAILED'), lines[-1])

    def test_a_thread_still_running_when_the_tests_end_fails_its_group(self):
        folder = self.make({'test_thread_late.py': THREAD_LEFT_RUNNING})
        lines = []
        self.assertFalse(testrun.run(str(folder), workers=2, write=lines.append), '\n'.join(lines))
        text = '\n'.join(lines)
        self.assertIn(testrun.THREADS_FAILED + 'tests.test_thread_late', text)
        self.assertIn('late-worker', text)
        self.assertTrue(lines[-1].startswith('FAILED'), lines[-1])

    def test_a_declaration_not_used_by_its_test_does_not_cover_the_next_one(self):
        # GPT's review: the leftover declaration swallowed the next test's unrelated RuntimeError and the group passed.
        folder = self.make({'test_thread_stale.py': STALE_DECLARATION})
        lines = []
        self.assertFalse(testrun.run(str(folder), workers=2, write=lines.append), '\n'.join(lines))
        text = '\n'.join(lines)
        self.assertIn(testrun.THREADS_FAILED + 'tests.test_thread_stale', text)
        self.assertIn('other-worker', text)
        self.assertIn('RuntimeError: nobody expected this', text)
        self.assertTrue(lines[-1].startswith('FAILED'), lines[-1])

    def test_the_mark_alone_fails_the_group_when_the_exit_code_was_lost(self):
        # GPT's review: the guard's closing lines could fail and the process still exited 0, so the exit code alone was
        # not enough. The mark names this very group; another group's mark (a test that runs the suite itself) is not it.
        mark = testrun.THREADS_FAILED + 'tests.test_thread'
        self.assertFalse(testrun._passed(['tests.test_thread'], 0, 'Ran 1 test in 0.1s\n\nOK\n' + mark + '\n'))
        self.assertTrue(testrun._passed(['tests.test_thread'], 0, 'Ran 1 test in 0.1s\n\nOK\n'))
        self.assertFalse(testrun._passed(['tests.test_thread'], 1, ''))
        self.assertTrue(testrun._passed(['tests.test_testrun'], 0, mark + '\n'))

    def test_another_groups_mark_whose_name_begins_with_this_one_is_not_this_groups(self):
        # GPT's review 2026-11-11: the mark was looked for anywhere in the output, so a nested run's group
        # tests.test_review_child told tests.test_review it had failed. The whole line is matched: it names one group.
        inner = testrun.THREADS_FAILED + 'tests.test_review_child'
        self.assertFalse(testrun._passed(['tests.test_review_child'], 0, 'Ran 1 test in 0.1s\n\nOK\n' + inner + '\n'))
        self.assertTrue(testrun._passed(['tests.test_review'], 0, 'Ran 1 test in 0.1s\n\nOK\n' + inner + '\n'), inner)
        # The group's own mark still decides when the exit code was lost, next to names that begin with its own.
        self.assertFalse(testrun._passed(['tests.test_review'], 0, inner + '\n' + testrun.THREADS_FAILED
                                         + 'tests.test_review\n'))

    def test_a_nested_run_whose_group_name_begins_with_this_one_does_not_fail_this_group(self):
        # The same, end to end: the outer test runs a suite that fails in a thread (its name begins with the outer
        # group's) and checks that suite failed; the outer group itself must still pass, not be retried.
        folder = self.make({'test_review.py': NESTED_RUN})
        lines = []
        self.assertTrue(testrun.run(str(folder), workers=1, write=lines.append), '\n'.join(lines))
        text = '\n'.join(lines)
        self.assertNotIn(testrun.RETRIED, text)  # no retry: the outer group passed the first time
        self.assertEqual(lines[-1], 'OK')

    def test_a_declaration_only_covers_the_class_it_names(self):
        folder = self.make({'test_thread_kind.py': WRONG_DECLARED_CLASS})
        lines = []
        self.assertFalse(testrun.run(str(folder), workers=2, write=lines.append), '\n'.join(lines))
        text = '\n'.join(lines)
        self.assertIn(testrun.THREADS_FAILED + 'tests.test_thread_kind', text)
        self.assertIn('ValueError: not the declared kind', text)
        self.assertTrue(lines[-1].startswith('FAILED'), lines[-1])

    def test_a_file_that_cannot_load_is_a_failure(self):
        folder = self.make({'test_pass.py': PASS, 'test_broken.py': 'import no_such_module_here\n'})
        lines = []
        self.assertFalse(testrun.run(str(folder), workers=2, write=lines.append))
        self.assertIn('no_such_module_here', '\n'.join(lines))


if __name__ == '__main__':
    unittest.main()
