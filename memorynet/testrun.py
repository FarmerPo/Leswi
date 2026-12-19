"""The whole test suite in several processes at once: python -B -m memorynet.testrun (from the source folder).

User request 2026-10-29: a publish spent about 8 minutes on the tests, one process from the first test to the last,
and members ran the same suite once more before publishing. Measured that day: 490 tests in 46 files, about 580
seconds of work; one process per file, 8 at a time, took about 150 seconds (test_release alone about 120). One
process per class or per few tests was slower (338 s: every process starts afresh) and broke tests of one class that
share folders, so a file normally stays the unit. Each phase starts slow groups first using prior timings.
The yard's browser-heavy files run in a separate phase with at most three workers:
every ordinary group is done before the first of them starts, so the yard's Edge
instances never share the machine with that pool. (The ordinary pool is not
browser-free itself -- test_window_status starts headless Edge too, just a few at a
time -- and the retries run alone, after both phases.)

A group that fails is run once more on its own, after the others: under load a test that waits for another thread
can miss its time. It counts as passed only if it passes then, and the summary says so with its name (never hidden),
followed by the output of its first run, so the failure can still be looked into.

User request 2026-11-11: Claude's test_build and test_release closed a database while a background thread of the
test still had work to do; the thread raised, the exception was only printed, the process exited 0 and the whole
suite still read "OK". So every group now runs through _THREAD_GUARD, which counts an exception no one caught in
any thread as that group's failure: the process exits nonzero (so it is retried and then reported like any other
failure) and the group's output names the group, the thread and the exception. A test that raises in a thread on
purpose (the crash log's own test does) says so first with expect_thread_errors().
GPT's review that afternoon (工750) found four ways the same leak survived; each is closed and has a regression in
tests/test_testrun.py:
  * the guard's own last words could fail -- a test leaving sys.stdout as None, or an exception whose __str__ raises --
    and the exit code stayed 0. Every write now goes to fd 2 in its own try, the exit is a finally, and the parent
    also treats its mark line as a failure (a lost exit code can no longer hide it).
  * the check was registered after the tests, so a test's own exit callback (which wakes a daemon thread that raises)
    ran later: it is registered before the tests run, i.e. it now runs after every callback they register.
  * an unused declaration used to stand for the rest of the group: a declaration is used up by the first exception it
    matches, names the thread and class it is for, and the next test starts with none.
  * a thread left running when the tests end is joined by the interpreter before any exit callback, so it is caught.
    Only a daemon thread that raises while the interpreter is already tearing daemon threads down (after every exit
    callback) can still just be printed.
The last lines read like unittest's own ("Ran N tests in Xs", then "OK" or "FAILED (...)"), which release.py reads.

Discovery, each group and each retry get a separate temporary LOCALAPPDATA, inherited by their children.
Only the shared runtime is retained for dependencies; no test reads the running app's data or publish lock.
"""
import concurrent.futures
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

from .paths import app_home
from .testproof import RETRIED, atomic

WORKERS = max(1, min(8, (os.cpu_count() or 2) - 1))
# Measured 2026-11-07: the whole suite waited on test_release alone (457 s of a 457 s run; the other 65 files were
# done long before), because most of its 80 tests really publish (three Python processes and a hashed copy each,
# about 10 s on Windows). Its tests share nothing between them (no setUpClass; each makes its own folders), so it is
# run in pieces of CHUNK tests side by side. Other files stay whole (see above: some classes share folders).
CHUNKED, CHUNK = ('test_release',), 8
_NO_WINDOW = 0x08000000 if os.name == 'nt' else 0     # a publish runs without a console: no window per process
# Browser tests share the GPU even when every Edge has its own profile. Keep the
# yard in a separate, smaller pool; never overlap it with the ordinary test pool.
YARD_WORKERS = 3
# 11-13 (user; measured that day in a verified run: ordinary phase 221 s, yard phase 453 s): every yard page shares one
# baked yard (tests/yard_server.py), baked by whichever page came first while the yard groups beside it waited -- alone
# room_style takes 35-43 s, waiting it took 143 s. So it is baked in the background while the ordinary groups run, and
# the yard phase starts with it ready. The yard pages are then told (PREBAKED) not to bake it themselves: a bake that
# failed is reported like a group (baked once more alone first), never quietly redone by each page.
# GPT 11-13: the bake used to be judged by its exit code alone, so a thread raising in it passed. It runs behind the
# same thread guard as every group now (_GUARD, below), under the name YARD_BAKE_NAME.
YARD_BAKE = ('tests/test_yard_first_person.py', 'from tests.test_yard_first_person import prebake\nsys.exit(prebake())')
YARD_BAKE_NAME = ['tests.院子共用烘焙']
PREBAKED = 'LESWI_YARD_PREBAKED'
# Timing hints only affect order. Separate the pools so a publish cannot replace the yard's timings.
ORDINARY_SECONDS = 'leswi-ordinary-test-seconds.json'
YARD_SECONDS = 'leswi-yard-test-seconds.json'     # in the system temp folder: a timing hint, nothing depends on it
FIRST = '第一次的报错原文：'  # release.py keeps everything from RETRIED to the closing lines
THREADS_FAILED = '后台线程里没被接住的异常（这一组算失败）：'
THREADS_EXPECTED = '这一组另有 %d 个已声明为预期的后台线程异常，不算失败'
EXPECTED_KEY = 'LESWI_EXPECTED_THREAD_ERRORS'  # see expect_thread_errors()
_COUNTS = re.compile(r'(failures|errors|skipped|expected failures|unexpected successes)=(\d+)')
_LIST = ('import json, sys, unittest\n'
         'loader = unittest.TestLoader()\n'
         'ids, stack = [], [loader.discover("tests")]\n'
         'if loader.errors:\n'
         '    sys.stderr.write("\\n".join(loader.errors)); sys.exit(1)\n'
         'while stack:\n'
         '    item = stack.pop()\n'
         '    stack.extend(item) if isinstance(item, unittest.TestSuite) else ids.append(item.id())\n'
         'sys.stdout.write(json.dumps(ids))')
# A group runs through this instead of plainly "python -m unittest": it remembers every exception no one caught in any
# thread. unittest only sees the main thread, so such an exception used to be printed and the process still exited 0
# (user 2026-11-11). The guard fires from atexit, i.e. after the non-daemon threads were joined -- a thread still
# running when the tests end is caught too -- and then exits nonzero, so the group is retried and reported like any
# other failure. Its lines go straight to fd 2 in UTF-8: a test may leave sys.stdout redirected, and the parent reads
# both streams as UTF-8.
_GUARD = (
    'import atexit, json, os, sys, threading, unittest\n'
    'GROUP = " ".join(sys.argv[1:]) or "?"\n'
    f'MARK = {THREADS_FAILED!r}\n'
    f'NOTE = {THREADS_EXPECTED!r}\n'
    f'KEY = {EXPECTED_KEY!r}\n'
    'uncaught, quiet = [], []\n'
    'def declared():\n'
    '    try:\n'
    '        return json.loads(os.environ.get(KEY) or "[]")\n'
    '    except ValueError:\n'
    '        return []\n'
    'def keep(left):\n'
    '    os.environ[KEY] = json.dumps(left)\n'
    'def shown(value):\n'
    '    try:\n'
    '        return str(value)\n'
    '    except BaseException:\n'
    '        return "<显示不出来：" + type(value).__name__ + ">"\n'
    'def say(line):\n'
    '    try:\n'
    '        os.write(2, (line + "\\n").encode("utf-8", "replace"))\n'
    '    except BaseException:\n'
    '        pass  # the lines are a courtesy; the exit code is the verdict\n'
    'def expected(args):\n'
    '    thread = getattr(args.thread, "name", None)\n'
    '    kinds = [kind.__name__ for kind in getattr(args.exc_type, "__mro__", (args.exc_type,))]\n'
    '    left = declared()\n'
    '    for at, item in enumerate(left):\n'
    '        if item.get("thread") and item["thread"] != thread:\n'
    '            continue\n'
    '        if item.get("error") and item["error"] not in kinds:\n'
    '            continue\n'
    '        del left[at]\n'
    '        keep(left)  # used up by this one exception\n'
    '        return True\n'
    '    return False\n'
    'def seen(args):\n'
    '    if args.exc_type is SystemExit:\n'
    '        return  # a thread ending itself quietly is not a failure (threading\'s own hook ignores it too)\n'
    '    if expected(args):\n'
    '        quiet.append(getattr(args.thread, "name", None) or "?")\n'
    '    else:\n'
    '        uncaught.append(args)  # noted before printing: a print that fails must not undo it\n'
    '    try:\n'
    '        threading.__excepthook__(args)  # printed either way\n'
    '    except BaseException:\n'
    '        pass\n'
    'threading.excepthook = seen\n'
    'def finish():\n'
    '    if not uncaught:\n'
    '        return\n'
    '    try:\n'
    '        for stream in (sys.stdout, sys.stderr):\n'
    '            try:\n'
    '                stream.flush()\n'
    '            except BaseException:\n'
    '                pass  # a test may have left stdout as None or broken; that cannot save the group\n'
    '        if quiet:\n'
    '            say(NOTE % len(quiet))\n'
    '        say(MARK + GROUP)\n'
    '        for args in uncaught:\n'
    '            thread = getattr(args.thread, "name", None) or "?"\n'
    '            say("  线程 " + shown(thread) + "：" + shown(getattr(args.exc_type, "__name__", "?")) + ": "\n'
    '                + shown(args.exc_value))\n'
    '    finally:\n'
    '        os._exit(1)  # whatever went wrong above, an exception nobody caught already decided this group\n'
    # Registered here, before the tests load: atexit runs callbacks last-in-first-out, so this runs after every
    # callback the tests register (GPT 2026-11-11: one woke a daemon thread that raised after the check had passed).
    'atexit.register(finish)\n'
)
_THREAD_GUARD = _GUARD + (
    'started = unittest.TestResult.startTest\n'
    'def startTest(self, test):\n'
    '    keep([])  # a declaration belongs to the test that made it, never to the test after it\n'
    '    self.__dict__.setdefault("_leswi_ids", []).append(test.id())\n'
    '    return started(self, test)\n'
    'unittest.TestResult.startTest = startTest\n'
    'result = unittest.main(module=None, argv=["unittest"] + sys.argv[1:], exit=False)\n'
    # What was seen during the tests already decides here, in case a test cleared every exit callback.
    'import json\n'
    'r = result.result\n'
    'counts = {"ran": r.testsRun}\n'
    'for key, attr in (("failures", "failures"), ("errors", "errors"), ("skipped", "skipped"), ("expected failures", "expectedFailures"), ("unexpected successes", "unexpectedSuccesses")):\n'
    '    if getattr(r, attr, []): counts[key] = len(getattr(r, attr))\n'
    'detail = {"ids": getattr(r, "_leswi_ids", []), "skipped": [(t.id(), why) for t, why in r.skipped], "counts": counts}\n'
    'os.write(1, ("LESWI_TEST_DETAIL=" + json.dumps(detail) + "\\n").encode("utf-8"))\n'
    'sys.exit(0 if result.result.wasSuccessful() and not uncaught else 1)\n'
)


def expect_thread_errors(count=1, thread=None, error=None):
    """For a test that raises in a thread on purpose -- the crash log's own test does. It says so here, before starting
    the thread, and names that thread and that class: `expect_thread_errors(thread='整理', error=ValueError)`. The
    guard then prints those exceptions as usual but does not fail the group for them. Each declaration is used up by
    the first exception it matches, and the next test starts with none (GPT 2026-11-11: a declaration left unused used
    to stand for the rest of the group and swallow the next test's unrelated error). Anything not declared -- another
    thread, another class, one too many -- fails the group."""
    kind = getattr(error, '__name__', None) if isinstance(error, type) else (str(error) if error else None)
    try:
        records = json.loads(os.environ.get(EXPECTED_KEY) or '[]')
    except ValueError:
        records = []
    records.extend({'thread': thread, 'error': kind} for _ in range(int(count)))
    os.environ[EXPECTED_KEY] = json.dumps(records)


def _test_process(args, folder, timeout, extra=None):
    # Do not change this process's environment: release.py also imports the runner.
    # 2026-11-08: 2155 folders (4.9 GB) of test copies had piled up in the system temp folder -- headless Edge still held
    # files when a test's own TemporaryDirectory(ignore_cleanup_errors=True) went, so they stayed. Now each test process's
    # temp (TEMP/TMP: every tempfile and every Edge profile) is inside its own root, which goes when the process ends --
    # again a moment later if a browser was still letting go of a file.
    runtime = os.environ.get('MEMORYNET_RUNTIME') or str(app_home() / 'runtime')
    holder = tempfile.TemporaryDirectory(prefix='leswi-tests-', ignore_cleanup_errors=True)
    root = holder.name
    try:
        scratch = os.path.join(root, 'tmp')
        os.mkdir(scratch)
        env = dict(os.environ, LOCALAPPDATA=root, MEMORYNET_RUNTIME=runtime, PYTHONDONTWRITEBYTECODE='1',
                   TEMP=scratch, TMP=scratch, TMPDIR=scratch, **(extra or {}))
        # Every group starts with nothing declared as expected; nor does a run a test starts inherit the declaration.
        env.pop(EXPECTED_KEY, None)
        from .testjobs import run_process
        return run_process([sys.executable, '-B'] + args, cwd=folder, env=env, capture_output=True,
                              timeout=timeout, creationflags=_NO_WINDOW)
    finally:
        holder.cleanup()
        for _ in range(10):
            if not os.path.exists(root):
                break
            time.sleep(0.5)
            shutil.rmtree(root, ignore_errors=True)


def units(folder='.', discovered=None):
    """One group per test file, most tests first; discovery import errors abort before execution."""
    # Listed in a process of its own: loading the test files here would keep them, and their names, in this one.
    listed = _test_process(['-c', _LIST], folder, 300)
    if listed.returncode:
        raise RuntimeError('测试发现失败：' + listed.stderr.decode('utf-8', 'replace'))
    ids = json.loads(listed.stdout.decode('utf-8') or '[]')
    if not ids:
        raise RuntimeError('测试发现为空，不能算通过。')
    failed = [i for i in ids if i.startswith('unittest.loader._FailedTest.')]
    if failed:
        raise RuntimeError('测试发现导入失败：' + '、'.join(failed))
    if discovered is not None:
        discovered.extend(ids)
    files, pieces = {}, {}
    for test in ids:
        name = test.rsplit('.', 1)[-1] if test.startswith('unittest.') else test.split('.', 1)[0]  # a load error
        files[name] = files.get(name, 0) + 1
        if name in CHUNKED and not test.startswith('unittest.'):
            pieces.setdefault(name, []).append('tests.' + test)
    chunked = [pieces[name][i:i + CHUNK] for name in sorted(pieces) for i in range(0, len(pieces[name]), CHUNK)]
    return chunked + [['tests.' + name] for name, _ in sorted(files.items(), key=lambda f: (-f[1], f[0]))
                      if name not in pieces]


def _run(names, folder, deadline, extra=None):
    left = max(1, deadline - time.time())
    try:
        r = _test_process(['-c', _THREAD_GUARD] + names, folder, left, extra)
    except subprocess.TimeoutExpired:
        return names, False, {}, '超时：' + ' '.join(names)
    text = (r.stdout + r.stderr).decode('utf-8', 'replace')
    # Tests may print summaries of nested runs. Only the outer result owns this group's counts and identities.
    details = re.findall(r'^LESWI_TEST_DETAIL=(.*)$', text, re.M)
    try:
        counts = json.loads(details[-1])['counts']
    except (IndexError, KeyError, ValueError, TypeError):
        summaries = re.findall(r'^Ran (\d+) tests? in ', text, re.M)
        counts = {k: int(v) for k, v in _COUNTS.findall(text.splitlines()[-1] if text.strip() else '')}
        counts['ran'] = int(summaries[-1]) if summaries else 0
    return names, _passed(names, r.returncode, text), counts, text


def _bake(folder, deadline, extra):
    """-> (ok, output, seconds) of one bake of the shared yard cache, in a test process of its own."""
    began = time.perf_counter()
    try:
        r = _test_process(['-c', _GUARD + YARD_BAKE[1]] + YARD_BAKE_NAME, folder, max(1, deadline - time.time()), extra)
    except subprocess.TimeoutExpired:
        return False, '超时：' + YARD_BAKE_NAME[0], time.perf_counter() - began
    text = (r.stdout + r.stderr).decode('utf-8', 'replace')
    return _passed(YARD_BAKE_NAME, r.returncode, text), text, time.perf_counter() - began


def _baked(baking, folder, deadline, extra, write):
    """Waits for the background bake; a failed one is baked once more alone. -> (ok, first failure or None, output)."""
    waited = time.perf_counter()
    ok, text, seconds = baking.result()
    waited = time.perf_counter() - waited
    write(f'院子共用烘焙：{seconds:.1f} 秒（普通测试阶段在后台烤），院子阶段为它多等了 {waited:.1f} 秒 · '
          + ('成功' if ok else '失败'))
    if ok:
        return True, None, text
    write('院子共用烘焙失败，单独再烤一次；院子页面不会自己去烤。')
    ok, again, seconds = _bake(folder, deadline, extra)
    write(f'院子共用烘焙重烤：{seconds:.1f} 秒 · ' + ('成功' if ok else '仍然失败'))
    return ok, text, again


def _seconds_path(folder, filename):
    # Only a real Leswi suite keeps a record; the small suites the runner's own tests build do not.
    if (pathlib.Path(folder) / 'tests' / 'test_memorynet.py').is_file():
        return pathlib.Path(tempfile.gettempdir()) / filename
    return None


def _yard_seconds_path(folder):
    return _seconds_path(folder, YARD_SECONDS)


def _group_seconds(path):
    try:
        seconds = json.loads(path.read_text(encoding='utf-8')) if path else {}
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in seconds.items() if isinstance(v, (int, float))} if isinstance(seconds, dict) else {}


def _spread_browsers(groups, workers):
    # Without timings, tiny browser groups used to start together at the tail of the run.
    # Interleave them before the stable sort so measured durations still take precedence.
    browser = [g for g in groups if g[0].endswith('_ui') or g[0] == 'tests.test_furniture_contract']
    ordered = [g for g in groups if g not in browser]
    for index, group in enumerate(browser):
        ordered.insert(index * workers, group)
    return ordered


def _slowest_first(groups, path):
    seconds = _group_seconds(path)
    return sorted(groups, key=lambda group: -seconds.get(' '.join(group), float('inf')))


def _passed(names, returncode, text):
    """A group passed only if its process said so and it did not write the guard's mark for itself.
    GPT 2026-11-11: the guard's own closing lines could fail (stdout None, an exception without text) and the process
    then still exited 0. The mark names this very group, so a lost exit code cannot hide an uncaught thread's error --
    while another group's mark, from a test that ran the suite itself, is not this group's verdict.
    GPT 2026-11-11 (second look): the mark was looked for anywhere in the output, so a nested run's group whose name
    merely begins with this one (tests.test_review_child for tests.test_review) failed this group. The mark is matched
    as a whole line now: it names exactly one group."""
    mark = THREADS_FAILED + ' '.join(names)
    return returncode == 0 and not any(line.strip() == mark for line in text.splitlines())


def run(folder='.', timeout=3600, workers=WORKERS, write=print, report=None, baseline=None):
    # Tiny suites created by runner/release regression tests are not another Leswi full suite.
    # They run inside the owning full suite and must not queue behind their own parent.
    from .testjobs import full_slot
    if (pathlib.Path(folder) / 'tests' / 'test_memorynet.py').is_file():
        with full_slot(write):
            return _suite(folder, timeout, workers, write, report, baseline)
    return _suite(folder, timeout, workers, write, report, baseline)


def _suite(folder='.', timeout=3600, workers=WORKERS, write=print, report=None, baseline=None):
    """-> (passed, summary lines). Writes the failures' output, then unittest-like closing lines."""
    started = time.time()
    deadline = started + timeout
    discovery_started = time.perf_counter()
    discovered = []
    try:
        groups = units(folder, discovered) if report is not None else units(folder)
    except RuntimeError as error:
        write(str(error))
        write('FAILED (测试发现失败，未执行任何测试组)')
        if report is not None:
            report.update(discovered=[], groups=[], attempts=[], ok=False, discovery_error=str(error))
        return False
    discovery_seconds = time.perf_counter() - discovery_started
    plan = {'scope': 'full', 'changed': [], 'reason': '完整全套。'}
    if baseline is not None:
        from . import testimpact
        groups, plan = testimpact.select(baseline, testimpact.manifest(folder), groups)
        write(plan['reason'])
        for path in plan['changed']:
            write('  改动：' + path)
        for group in plan.get('omitted', []):
            write('  本次不跑：' + ' '.join(group))
    # (taken out, not read: the tests that run a tiny suite of their own must not inherit the publish's gate)
    if os.environ.pop('LESWI_PUBLISH_GATE', None) == '1':  # release.GATE (user 2026-11-15): the yard pages are checked by
        yard = [g for g in groups if g[0].startswith('tests.test_yard')]  # whoever changes the yard, not at publish
        groups = [g for g in groups if g not in yard]
        plan = {'scope': 'gate', 'changed': [], 'reason': f'发布闸：不跑院子页面测试（{len(yard)} 组），由改院子的人交活前跑。'}
        write(plan['reason'])
    if report is not None:
        report.update(scope=plan['scope'], plan=plan, discovered=discovered, groups=groups,
                      attempts=[], phases=[], discovery_seconds=discovery_seconds)
    totals, failed = {}, []
    # Legacy LESWI_SKIP_YARD is deliberately ignored: only an explicit file-impact plan can select tests.
    # (11-08: one yard cache for the whole run, shared by every test process -- tests/yard_server.py. Fresh each run,
    #  so a publish never trusts a bake left from before; gone when the run ends.)
    shared = tempfile.TemporaryDirectory(prefix='leswi-yard-run-cache-', ignore_cleanup_errors=True)
    extra = {'LESWI_YARD_TEST_CACHE': shared.name}
    try:
        return _run_all(groups, folder, deadline, extra, workers, started, totals, failed, write, report)
    finally:
        shared.cleanup()


def _run_all(groups, folder, deadline, extra, workers, started, totals, failed, write, report=None):
    timings = []
    import threading
    log_lock = threading.Lock()

    def measured(group, retry=False):
        began = time.perf_counter()
        with log_lock:
            write(('重跑' if retry else '开始') + '测试组：' + ' '.join(group))
        result = _run(group, folder, deadline, extra)
        seconds = time.perf_counter() - began
        with log_lock:
            write(f'结束测试组：{group[0]} · {seconds:.1f} 秒 · ' + ('通过' if result[1] else '失败'))
        timings.append((seconds, group, retry))
        if report is not None:
            details = [line[len('LESWI_TEST_DETAIL='):] for line in result[3].splitlines() if line.startswith('LESWI_TEST_DETAIL=')]
            try:
                detail = json.loads(details[-1]) if details else None
            except (ValueError, TypeError):
                detail = None
            report['attempts'].append({'names': group, 'retry': retry, 'seconds': seconds,
                                      'ok': result[1], 'counts': result[2], 'detail': detail, 'output': result[3]})
        return result

    # units() keeps a group within one module. Include every test_yard* module,
    # also the ones importing a shared Edge helper rather than starting Edge
    # directly, so a new yard page test cannot silently enter the ordinary pool.
    yard = [g for g in groups if g[0].startswith('tests.test_yard')]
    ordinary = [g for g in groups if not g[0].startswith('tests.test_yard')]
    yard_workers = min(workers, YARD_WORKERS)
    ordinary_file = _seconds_path(folder, ORDINARY_SECONDS)
    yard_file = _yard_seconds_path(folder) if yard else None
    if ordinary_file:
        ordinary = _spread_browsers(ordinary, workers)
    ordinary = _slowest_first(ordinary, ordinary_file)
    yard = _slowest_first(yard, yard_file)
    baking = bake = None
    if yard and (pathlib.Path(folder) / YARD_BAKE[0]).is_file():
        baker = concurrent.futures.ThreadPoolExecutor(1)
        baking = baker.submit(_bake, folder, deadline, extra)
        baker.shutdown(wait=False)
    for batch, limit, label, seconds_file in ((ordinary, workers, '普通测试', ordinary_file),
                                               (yard, yard_workers, '院子测试', yard_file)):
        if not batch:
            continue
        if batch is yard and baking is not None:
            bake = _baked(baking, folder, deadline, extra, write)
            extra = dict(extra, **{PREBAKED: '1'})      # read by measured() from here on, retries included
            if report is not None:
                report['yard_bake'] = {'ok': bake[0], 'retried': bake[1] is not None}
        if yard:
            write(f'{label}：{len(batch)} 组，最多 {limit} 组同时跑（两个阶段不同时跑）。')
        phase_started = time.time()
        # Closing the executor joins this phase before the next pool starts.
        # Retries below stay serial and preserve the first failure's output.
        with concurrent.futures.ThreadPoolExecutor(limit) as pool:
            for names, ok, counts, text in pool.map(measured, batch):
                if ok:
                    for k, v in counts.items():
                        totals[k] = totals.get(k, 0) + v
                else:
                    failed.append((names, text))
        phase_seconds = time.time() - phase_started
        write(f'{label}阶段用时：{phase_seconds:.1f} 秒。')
        if report is not None:
            report['phases'].append({'name': label, 'seconds': phase_seconds, 'groups': len(batch), 'workers': limit})
        if seconds_file is not None:
            record = _group_seconds(seconds_file)
            record.update({' '.join(names): round(seconds, 1) for seconds, names, retry in timings
                           if not retry and names in batch})
            try:
                atomic(seconds_file, record)
            except OSError:
                pass        # only the next run's order is lost
    retried, broken = [], []
    if bake is not None and not bake[0]:
        # GPT 11-13: only the second failure used to be kept; both are, in order.
        broken.append('院子共用烘焙失败（院子页面没有自己去烤，用到共用院子的测试因此失败）。\n'
                      '第一次烘焙的报错：\n' + bake[1].rstrip() + '\n' + '-' * 70 + '\n单独重烤的报错：\n' + bake[2])
        totals['errors'] = totals.get('errors', 0) + 1
    elif bake is not None and bake[1] is not None:
        retried.append((YARD_BAKE_NAME, bake[1]))
    for names, first in failed:  # once more, alone
        names, ok, counts, text = measured(names, retry=True)
        if ok:
            retried.append((names, first))
            for k, v in counts.items():
                totals[k] = totals.get(k, 0) + v
        else:
            broken.append(text or first)
            for k, v in counts.items():
                totals[k] = totals.get(k, 0) + v
            if not counts.get('failures') and not counts.get('errors'):
                totals['errors'] = totals.get('errors', 0) + 1  # a group that broke without saying how
    for text in broken:
        write(text.rstrip())
        write('-' * 70)
    if retried:
        write(RETRIED + '；'.join(' '.join(n.split('.', 1)[1] for n in names) for names, _ in retried))
        # Found 2026-11-01: test_modes failed first three times and each time only its name was kept; without the
        # first output there was nothing to tell which test missed its time, or where.
        for names, first in retried:
            write(FIRST + ' '.join(names))
            write(first.rstrip())
            write('-' * 70)
    write('用时最长的测试组（含进程启动和清理；并行用时不能相加）：')
    for seconds, names, retry in sorted(timings, key=lambda row: row[0], reverse=True)[:8]:
        name = names[0] + (f' 等 {len(names)} 项' if len(names) > 1 else '')
        write(f'  {seconds:.1f} 秒 · {name}' + ('（单独重跑）' if retry else ''))
    write(f'单独重跑共用时：{sum(seconds for seconds, _, retry in timings if retry):.1f} 秒。')
    extra = ', '.join(f'{k}={totals[k]}' for k in ('failures', 'errors', 'skipped', 'expected failures',
                                                   'unexpected successes') if totals.get(k))
    concurrency = f'{workers} at a time' + (f', yard at most {yard_workers}' if yard else '')
    write(f"Ran {totals.get('ran', 0)} tests in {time.time() - started:.1f}s ({len(groups)} groups, {concurrency})")
    write('')
    write(('FAILED' if broken else 'OK') + (f' ({extra})' if extra else ''))
    if report is not None:
        report.update(ok=not broken, totals=totals, seconds=time.time()-started,
                      retry_seconds=sum(sec for sec, _, retry in timings if retry))
    return not broken


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    import argparse
    from . import testproof, testjobs
    parser = argparse.ArgumentParser(description='全套、保守选测和后台测试等待入口')
    parser.add_argument('--source', default='.')
    parser.add_argument('--verified', action='store_true', help='干净候选副本完整验证，成功后保存全套指纹')
    parser.add_argument('--candidate-home', help='按这个发布目录准备候选版本，但不发布')
    parser.add_argument('--proof-store', help='全套指纹记录目录')
    parser.add_argument('--no-reuse', action='store_true')
    parser.add_argument('--report', help='机器可读的逐组、逐次、逐项结果')
    parser.add_argument('--since', help='改前源码清单 JSON；只用于选测，不能用于发布放行')
    parser.add_argument('--snapshot', help='只保存当前源码清单并返回')
    parser.add_argument('--background', action='store_true', help='后台启动并返回任务路径')
    parser.add_argument('--wait', metavar='JOB', help='阻塞等这个后台任务完成，返回其真实退出码和输出')
    args = parser.parse_args(argv)
    if args.wait:
        return testjobs.wait(args.wait)
    if args.background:
        actual = list(argv if argv is not None else sys.argv[1:])
        actual.remove('--background')
        print('后台测试任务：' + testjobs.start(actual))
        return 0
    source = pathlib.Path(args.source).resolve()
    if args.snapshot:
        from . import testimpact
        testproof.atomic(args.snapshot, testimpact.manifest(source))
        print('已保存改前源码清单：' + args.snapshot)
        return 0
    if args.verified:
        if args.since:
            parser.error('发布全套验证不能同时使用选测。')
        from . import release
        home = pathlib.Path(args.candidate_home).resolve() if args.candidate_home else release.app_home()
        store = str(pathlib.Path(args.proof_store).resolve()) if args.proof_store else str(home / 'test-proofs')
        if args.report:
            args.report = str(pathlib.Path(args.report).resolve())
        # Always verify the exact candidate version that publishing would create.
        candidate_version = release.next_version(home)
        env = testproof.environment()
        with tempfile.TemporaryDirectory(prefix='lsv-') as temp:
            root = pathlib.Path(temp)
            for part in ('memorynet', 'tests', 'tools'):
                if part == 'tools' and not (source / part).exists():
                    continue  # Tiny test fixtures may have no auxiliary tools.
                shutil.copytree(source / part, root / part, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            (root / 'memorynet' / 'version.py').write_text(release.candidate_version(candidate_version), encoding='utf-8')
            command = [sys.executable, '-B', '-m', 'memorynet.testrun', '--checked-copy', str(root), str(store), args.report or '', '0' if args.no_reuse else '1']
            proc = subprocess.run(command, cwd=root, env=env)
            return proc.returncode
    if argv is None and '--checked-copy' in sys.argv:
        parser.error('内部参数不能和普通参数混用。')
    baseline = None
    if args.since:
        try:
            baseline = json.loads(pathlib.Path(args.since).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            print('改前源码清单无法读取，保守回退完整全套。')
            baseline = {}
    report = {}
    ok = run(str(source), report=report, baseline=baseline)
    if args.report:
        testproof.atomic(args.report, report)
    return 0 if ok else 1


if __name__ == '__main__':
    import pathlib
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(line_buffering=True)
    if len(sys.argv) in (6, 8) and sys.argv[1] in ('--checked-copy', '--reuse-copy'):
        from . import testproof, testjobs
        def show(text):
            print(text, flush=True)
            if len(sys.argv) == 8:
                testjobs.queue_status(sys.argv[6], int(sys.argv[7]), text)
        result = testproof.verified(sys.argv[2], sys.argv[3], runner=run, write=show,
                                    report_path=sys.argv[4] or None, reuse=sys.argv[5] == '1',
                                    reuse_only=sys.argv[1] == '--reuse-copy')
        sys.exit(3 if result is None else (0 if result else 1))
    sys.exit(main())
