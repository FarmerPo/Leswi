import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import release
from memorynet.paths import SOURCE, runtime_dir


# The yard's bodies and motion clips (16 MB since 2026-11-07, when the yard moved into the package) say nothing about
# publishing; each of these 80 tests copies the source several times, so they are left out of the copy.
HEAVY = shutil.ignore_patterns('__pycache__', '*.bbmodel', '*.vrm', 'ual_clips*.json', 'bandai_clips.json', '*.webp')


def fake_source(root, failing_test=False, version_claim=None):
    """A source folder: the real package, plus a tiny test suite (so publishing stays fast)."""
    src = pathlib.Path(root) / 'source'
    shutil.copytree(SOURCE / 'memorynet', src / 'memorynet', ignore=HEAVY)
    (src / 'tests').mkdir()
    body = 'self.assertTrue(False)' if failing_test else 'self.assertTrue(True)'
    (src / 'tests' / 'test_tiny.py').write_text(f'import unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        {body}\n', encoding='utf-8')
    if version_claim:  # an AI editing the source tries to set the release number
        (src / 'memorynet' / 'version.py').write_text(f'VERSION = {version_claim!r}\n', encoding='utf-8')
    # The real vendor folder (numpy, cryptography, git) through a junction, so the import check is real.
    import subprocess
    subprocess.run(['cmd', '/c', 'mklink', '/J', str(src / 'vendor'), str(runtime_dir() / 'vendor')], capture_output=True, check=True)
    return src


def change_project(root):
    # These rounds edit and roll back real source files but never launch a candidate.
    src = root / 'source'
    (src / 'memorynet').mkdir(parents=True)
    (src / 'tests').mkdir()
    for name in ('__init__.py', 'release.py', 'web.py', 'notes.py', 'version.py'):
        shutil.copy2(SOURCE / 'memorynet' / name, src / 'memorynet' / name)
    return src


class _SharedReleaseSource:
    """One source per class, independent release homes / databases / logs per test.

    Chat-only checks need a recognisable project, not an application and a vendor junction. PublishTests still
    uses the real package. Restore edits, additions, deletions and timestamps before reuse, including after a
    failed assertion: neither test order nor a previous broken import may become part of the next fixture.
    """
    _source_kind = 'package'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        temp = tempfile.TemporaryDirectory(prefix='release-class-')
        cls.addClassCleanup(temp.cleanup)
        root = pathlib.Path(temp.name)
        if cls._source_kind == 'package':
            cls.source = fake_source(root)
        else:
            cls.source = change_project(root)
        cls._source_files = {}
        for part in ('memorynet', 'tests'):
            for path in (cls.source / part).rglob('*'):
                if path.is_file():
                    cls._source_files[path.relative_to(cls.source)] = (path.read_bytes(), path.stat().st_mtime_ns)

    def restore_source(self):
        for part in ('memorynet', 'tests'):
            folder = self.source / part
            folder.mkdir(exist_ok=True)
            for path in sorted(folder.rglob('*'), reverse=True):
                if path.is_file() and path.relative_to(self.source) not in self._source_files:
                    path.unlink()
                elif path.is_dir() and not any(path.iterdir()):
                    path.rmdir()
        for rel, (data, modified) in self._source_files.items():
            path = self.source / rel
            if not path.exists() or path.read_bytes() != data:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            if path.stat().st_mtime_ns != modified:
                os.utime(path, ns=(modified, modified))


class PublishTests(_SharedReleaseSource, unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        self.home = self.root / 'app'
        self.restore_source()
        # Restore the inherited runtime: later tests still need it under the runner's isolated LOCALAPPDATA.
        self.enterContext(patch.dict(os.environ, MEMORYNET_RUNTIME=str(runtime_dir())))

    def test_failure_log_keeps_test_summary(self):
        self.home.mkdir()
        release._log(self.home, {'ok': False, 'stage': 'tests',
                                 'detail': '测试没有全部通过，未发布。\nFAIL: test_one (suite.Case.test_one)\ntraceback\nFAILED (failures=1, errors=2)'}, '')
        line = (self.home / release.LOG).read_text(encoding='utf-8')
        self.assertIn('测试没有全部通过，未发布。', line)
        self.assertIn('FAILED (failures=1, errors=2)', line)
        self.assertIn('FAIL: test_one (suite.Case.test_one)', line)

    def test_the_window_detail_keeps_the_first_line_and_the_end(self):
        # 2026-11-11: keeping only the last 1500 characters cut "测试没" off "测试没有全部通过，未发布。".
        detail = '测试没有全部通过，未发布。\n' + 'x' * 5000 + '\nFAILED (failures=1)'
        shown = release.short_detail(detail)
        self.assertEqual(len(shown), 1500)
        self.assertTrue(shown.startswith('测试没有全部通过，未发布。\n…\n'))
        self.assertTrue(shown.endswith('\nFAILED (failures=1)'))
        self.assertEqual(release.short_detail('短的'), '短的')
        self.assertEqual(release.short_detail(None), '')
        self.assertLessEqual(len(release.short_detail('长' * 3000)), 1500)  # one long line: cut, never longer

    @contextmanager
    def tiny_candidate(self):
        """Real tiny-suite discovery / processes / retries, without re-fingerprinting the vendor tree each time.

        Proof integration stays real in test_a_tested_copy_becomes_a_pending_version_and_the_source_is_untouched and the detached publish below. Here the
        publish boundary must still request the whole checked copy, never selected tests or skipped yard groups.
        """
        from memorynet import testjobs, testrun
        def run(command, work, home, env):
            self.assertEqual(command[1:4], ['-B', '-m', 'memorynet.testrun'])
            self.assertEqual(command[4:], [
                '--checked-copy', str(work), str(home / 'test-proofs'),
                str(work.parent / 'test-report.json'), '1', str(home), str(os.getpid()),
            ])  # exact full-run request; no selected test names / skip switches
            self.assertNotIn('MEMORYNET_SKIP_YARD', env)
            lines = []
            # Call the real runner function: it still discovers every tiny group, starts guarded test children,
            # retries failures and writes the real closing summary. Only the redundant outer Python is omitted.
            with testjobs.full_slot(write=lines.append, root=self.root / 'queue'):
                inherited = os.environ.get(testjobs._SLOT_ENV)
                with patch.dict(os.environ, env, clear=True):
                    if inherited:
                        os.environ[testjobs._SLOT_ENV] = inherited  # real job identity, never a fabricated flag
                    passed = testrun.run(str(work), write=lines.append)
            return subprocess.CompletedProcess(command, 0 if passed else 1,
                                               ('\n'.join(lines) + '\n').encode('utf-8'), b'')
        with patch.object(release, '_candidate_tests', side_effect=run) as candidate:
            yield candidate

    @contextmanager
    def import_result(self, *, passed=True):
        """Successful smoke-import boundary for copy/queue/log/progress tests, not import-correctness tests.

        Real imports remain in both end-to-end publishes, missing-vendor and broken-package regressions.
        Runtime population is another independent boundary here: borrow the installed runtime read-only.
        Other subprocess commands (including Windows junction creation) are never intercepted.
        """
        actual = subprocess.run
        checked = []
        def run(command, **kwargs):
            if len(command) == 4 and command[1:3] == ['-B', '-c'] and command[3].startswith('import memorynet.app, '):
                work = pathlib.Path(kwargs['cwd'])
                version = (work / 'memorynet' / 'version.py').read_text(encoding='utf-8').split('=', 1)[1].strip().strip("'\"")
                checked.append(work)
                return subprocess.CompletedProcess(command, 0 if passed else 1,
                                                   (version + '\n').encode() if passed else b'',
                                                   b'' if passed else b'intentional broken import')
            return actual(command, **kwargs)
        from memorynet.paths import runtime_dir
        with patch.object(release, 'sync_runtime', return_value=(runtime_dir(), 0)), \
                patch.object(release.subprocess, 'run', side_effect=run):
            yield checked

    @contextmanager
    def candidate_result(self, *, passed=True):
        """Function-level runner input for failure/progress orchestration, not another test-process launch."""
        from memorynet import testjobs
        output = ('Ran 1 test in 0.001s\n\n' + ('OK' if passed else 'FAILED (failures=1)\nFAIL: test_x') + '\n').encode()
        result = subprocess.CompletedProcess([], 0 if passed else 1, output, b'')
        from memorynet.paths import runtime_dir
        from unittest.mock import Mock
        candidate = Mock(return_value=result)
        def run(command, **kwargs):
            if command[4:5] == ['--reuse-copy']:
                return subprocess.CompletedProcess(command, 3, b'', b'')  # lookup misses; this is not a test execution
            return candidate(command, **kwargs)
        with patch.object(release, 'sync_runtime', return_value=(runtime_dir(), 0)), \
                patch.object(testjobs, 'run_process', side_effect=run):
            yield candidate

    def test_shared_source_restores_edits_additions_deletions_and_keeps_homes_separate(self):
        module = self.source / 'memorynet' / 'web.py'
        original = module.read_bytes()
        missing = self.source / 'tests' / 'test_tiny.py'
        tiny = missing.read_bytes()
        module.write_text('not python', encoding='utf-8')
        missing.unlink()
        added = self.source / 'memorynet' / 'extra' / 'late.py'
        added.parent.mkdir()
        added.write_text('X = 1', encoding='utf-8')
        self.home.mkdir()
        (self.home / 'previous-log').write_text('previous test', encoding='utf-8')
        following = type(self)('test_versions_are_numbered_by_the_software')
        self.addCleanup(following.doCleanups)
        following.setUp()  # The next test reuses the source, but not the release home.
        self.assertIs(following.source, self.source)
        self.assertEqual(module.read_bytes(), original)
        self.assertEqual(missing.read_bytes(), tiny)
        for rel, (_, modified) in self._source_files.items():
            self.assertEqual((self.source / rel).stat().st_mtime_ns, modified)
        self.assertFalse(added.parent.exists())
        self.assertNotEqual(following.home, self.home)
        self.assertFalse(following.home.exists())
        self.assertEqual((self.home / 'previous-log').read_text(encoding='utf-8'), 'previous test')

    def test_a_test_passing_only_when_run_again_has_its_first_failure_kept(self):
        from memorynet import testjobs
        # Found 2026-11-01: a passing publish kept no test output, so a first failure retried into a pass was lost.
        # Two such files (found by Codex 2026-11-01: with two, the second's output was cut off and the count read as 2).
        src = self.source
        for name in ('once', 'twice'):
            (src / 'tests' / f'test_{name}.py').write_text(
                'import pathlib\nimport unittest\nclass C(unittest.TestCase):\n    def test_first(self):\n'
                f'        mark = pathlib.Path(__file__).with_name("ran-{name}")\n        if not mark.exists():\n'
                f'            mark.write_text("x")\n            self.fail("first time: {name} missed its time")\n',
                encoding='utf-8')
        with patch.object(testjobs, 'queue_root', side_effect=AssertionError('假发布不应进入全机共用队列')), \
                self.tiny_candidate(), self.import_result():
            result = release.publish(src, self.home, exam=False)
        self.assertTrue(result['ok'], result.get('detail'))
        self.assertTrue(result['tests']['retried'])
        self.assertEqual(result['tests']['count'], 3)  # the whole suite, not one group's own "Ran 1 test"
        kept = (self.home / release.RETRIED_LOG).read_text(encoding='utf-8')
        self.assertIn('版本 0.1.0', kept)
        self.assertIn('first time: once missed its time', kept)
        self.assertIn('first time: twice missed its time', kept)
        self.assertNotIn('Ran 3 tests', kept)  # cut before the closing summary
        self.assertIn(release.RETRIED_LOG, (self.home / release.LOG).read_text(encoding='utf-8'))

    def test_every_retried_group_is_kept_up_to_the_closing_summary(self):
        from memorynet.testrun import FIRST
        self.home.mkdir()
        group = lambda n: (f'{FIRST}tests.{n}\n' + '=' * 70 + f'\nFAIL: test_{n}\n' + '-' * 70
                           + '\nRan 4 tests in 1.0s\n\nFAILED (failures=1)\n' + '-' * 70 + '\n')
        out = (f'{release.RETRIED}test_a；test_b\n' + group('test_a') + group('test_b')
               + 'Ran 605 tests in 200.0s (46 groups, 8 at a time)\n\nOK')
        self.assertTrue(release._keep_retried(self.home, '0.1.0', out))
        kept = (self.home / release.RETRIED_LOG).read_text(encoding='utf-8')
        for n in ('test_a', 'test_b'):
            self.assertIn(f'{FIRST}tests.{n}', kept)
            self.assertIn(f'FAIL: test_{n}\n', kept)
        self.assertEqual(kept.count('Ran 4 tests'), 2)  # each group's own summary stays
        self.assertNotIn('Ran 605', kept)
        self.assertTrue(kept.rstrip().endswith('-' * 70))

    def test_a_clean_pass_keeps_nothing_and_only_the_last_few_are_kept(self):
        self.home.mkdir()
        self.assertFalse(release._keep_retried(self.home, '0.1.0', 'Ran 3 tests in 1s\n\nOK'))
        self.assertFalse((self.home / release.RETRIED_LOG).exists())
        for n in range(release.RETRIED_KEEP + 2):
            out = (f'{release.RETRIED}test_modes\n第一次的报错原文：tests.test_modes\n' + '=' * 70
                   + f'\nFAIL: test_{n}\n' + '-' * 70 + '\nRan 3 tests in 1s\n\nOK')
            self.assertTrue(release._keep_retried(self.home, f'0.1.{n}', out))
        kept = (self.home / release.RETRIED_LOG).read_text(encoding='utf-8')
        self.assertEqual(kept.count(release._ENTRY), release.RETRIED_KEEP)
        self.assertNotIn('版本 0.1.1\n', kept)
        self.assertIn('FAIL: test_2\n', kept)
        self.assertTrue(kept.rstrip().endswith('-' * 70))  # the latest last, cut before "Ran"

    def test_versions_are_numbered_by_the_software(self):
        self.assertEqual(release.next_version(self.home), '0.1.0')
        for v in ('0.1.0', '0.1.9', '0.1.10'):
            (self.home / 'versions' / v).mkdir(parents=True)
        self.assertEqual(release.next_version(self.home), '0.1.11')

    def test_a_tested_copy_becomes_a_pending_version_and_the_source_is_untouched(self):
        src = self.source
        (src / 'memorynet' / 'version.py').write_text("VERSION = '9.9.9'\n", encoding='utf-8')
        result = release.publish(src, self.home, run_tests=True, note='测试发布', exam=False)
        self.assertTrue(result['ok'], result.get('detail'))
        self.assertEqual(result['version'], '0.1.0')  # not the 9.9.9 written into the source
        self.assertEqual(result['tests']['count'], 1)
        folder = self.home / 'versions' / '0.1.0'
        self.assertIn("VERSION = '0.1.0'", (folder / 'memorynet' / 'version.py').read_text(encoding='utf-8'))
        self.assertIn('9.9.9', (src / 'memorynet' / 'version.py').read_text(encoding='utf-8'))
        self.assertFalse((folder / 'tests').exists())
        manifest = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
        for rel, digest in manifest['files'].items():
            self.assertEqual(release._sha(folder / rel), digest)
        self.assertEqual(release.read_state(self.home)['pending'], '0.1.0')
        self.assertTrue((self.home / 'runtime' / 'vendor' / 'numpy' / '__init__.py').exists())  # shared, not inside the version
        self.assertFalse(list(self.home.glob('release-*')))  # staging removed

    def test_a_source_without_its_own_vendor_links_the_one_it_borrows(self):
        # Found 2026-11-01: the new-architecture copy has no vendor/ or models/; at its first publish nothing was linked
        # and the tests could not even import numpy.
        src = self.root / 'source'
        (src / 'memorynet').mkdir(parents=True)  # sync_runtime reads runtime parts, never package contents
        self.assertFalse((src / 'vendor').exists())
        runtime, linked = release.sync_runtime(src, self.home)
        self.assertGreater(linked, 0)
        self.assertTrue((runtime / 'vendor' / 'numpy' / '__init__.py').exists())
        self.assertEqual(release.sync_runtime(src, self.home)[1], 0)  # already there: nothing again

    def test_the_parts_builtin_plugins_need_must_be_whole(self):
        # Codex review 2026-12-06: a publish went on without the web search and browser parts.
        code, runtime = self.root / 'code', self.root / 'runtime'
        (code / 'builtin_plugins' / 'web').mkdir(parents=True)
        (code / 'builtin_plugins' / 'web' / 'plugin.json').write_text(
            json.dumps({'runtime': ['vendor-web', 'vendor-browser/node.exe']}), encoding='utf-8')
        self.assertIn('vendor-web', release.runtime_problem(runtime, code))
        for part in ('vendor-web', 'vendor-browser'):
            (runtime / part).mkdir(parents=True)
        (runtime / 'vendor-browser' / 'node.exe').write_bytes(b'node')
        (runtime / 'vendor-web' / 'pkg.py').write_text('x = 1\n', encoding='utf-8')
        self.assertIn(release.PARTS, release.runtime_problem(runtime, code))  # no file list: not known to be whole
        # the list is what the build was given: a file that never landed stops it, nothing is written
        with self.assertRaises(ValueError):
            release.write_parts(runtime / 'vendor-web', ['pkg.py', 'pkg_dep.py'])
        self.assertFalse((runtime / 'vendor-web' / release.PARTS).exists())
        with self.assertRaises(ValueError):
            release.write_parts(runtime / 'vendor-web', [])
        # an empty, malformed, or a list without the file a plugin starts vouches for nothing
        for listed in ({}, {'pkg.py': 'x'}, []):
            (runtime / 'vendor-web' / release.PARTS).write_text(json.dumps({'files': listed}), encoding='utf-8')
            self.assertIn(release.PARTS, release.runtime_problem(runtime, code))
        (runtime / 'vendor-browser' / 'LICENSE').write_text('MIT', encoding='utf-8')
        release.write_parts(runtime / 'vendor-browser', ['LICENSE'])
        release.write_parts(runtime / 'vendor-web', ['pkg.py'])
        self.assertIn('node.exe', release.runtime_problem(runtime, code))
        release.write_parts(runtime / 'vendor-browser', ['node.exe', 'LICENSE'])
        self.assertEqual(release.runtime_problem(runtime, code), '')
        (runtime / 'vendor-web' / 'pkg.py').write_text('x = 2\n', encoding='utf-8')  # same size, other bytes
        self.assertIn('pkg.py', release.runtime_problem(runtime, code))
        (runtime / 'vendor-web' / 'pkg.py').unlink()
        self.assertIn('pkg.py', release.runtime_problem(runtime, code))

    def test_the_runtime_build_lists_what_it_should_have_and_stops_at_a_missing_file(self):
        import contextlib
        import io
        spec = importlib.util.spec_from_file_location('build_runtime_web', pathlib.Path(release.__file__).parents[1] / 'tools' / 'build_runtime_web.py')
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        ddg, node, modules, runtime = (self.root / n for n in ('ddg', 'node', 'modules', 'runtime'))
        dist = ddg / 'duckduckgo_mcp_server-0.1.dist-info'
        dist.mkdir(parents=True)
        (ddg / 'duckduckgo_mcp_server').mkdir()
        (ddg / 'duckduckgo_mcp_server' / 'server.py').write_text('x = 1\n', encoding='utf-8')
        (dist / 'RECORD').write_text('duckduckgo_mcp_server/server.py,,\nduckduckgo_mcp_server/gone.py,,\n'
                                     'duckduckgo_mcp_server-0.1.dist-info/RECORD,,\n', encoding='utf-8')
        node.mkdir()
        (node / 'node.exe').write_bytes(b'node')
        (node / 'LICENSE').write_bytes(b'mit')
        # the pins: every file of each module at its version, one of which the local node_modules copy never had
        import base64, hashlib
        sha = lambda b: hashlib.sha256(b).hexdigest()
        pinned = {'node': {'node.exe': sha(b'node'), 'LICENSE': sha(b'mit')}, 'modules': {}}
        for module in build.BROWSER_MODULES:
            (modules / module).mkdir(parents=True)
            (modules / module / 'package.json').write_text('{"version": "1.0.0"}', encoding='utf-8')
            pinned['modules'][module] = {'version': '1.0.0', 'files': {
                'package.json': sha(b'{"version": "1.0.0"}'), 'lib/first-page.js': sha(b'open()')}}
        build.PINS = self.root / 'pins.json'
        build.PINS.write_text(json.dumps(pinned), encoding='utf-8')
        nothing_online = patch('urllib.request.urlopen', side_effect=AssertionError('went online'))
        nothing_run = patch('subprocess.run', side_effect=AssertionError('started a program'))
        nothing_online.start(), nothing_run.start()
        self.addCleanup(nothing_online.stop), self.addCleanup(nothing_run.stop)
        (runtime / 'vendor-mcp').mkdir(parents=True)
        argv = ['--ddg', str(ddg), '--node', str(node), '--modules', str(modules), '--runtime', str(runtime)]
        with self.assertRaises(SystemExit) as stopped:
            build.main(argv)
        self.assertIn('gone.py', str(stopped.exception))
        self.assertFalse((runtime / 'vendor-web' / release.PARTS).exists())
        (ddg / 'duckduckgo_mcp_server' / 'gone.py').write_text('y = 1\n', encoding='utf-8')
        # a file that is there but not what pip installed stops it too (RECORD's sha256)
        rec = base64.urlsafe_b64encode(hashlib.sha256(b'x = 1\n').digest()).rstrip(b'=').decode()
        (dist / 'RECORD').write_text(f'duckduckgo_mcp_server/server.py,sha256={rec},6\nduckduckgo_mcp_server/gone.py,,\n'
                                     'duckduckgo_mcp_server-0.1.dist-info/RECORD,,\n', encoding='utf-8')
        (ddg / 'duckduckgo_mcp_server' / 'server.py').write_bytes(b'x = 2\n')
        with self.assertRaises(SystemExit) as stopped:
            build.main(argv)
        self.assertIn('server.py', str(stopped.exception))
        (ddg / 'duckduckgo_mcp_server' / 'server.py').write_bytes(b'x = 1\n')
        # the module file the local copy lacks, a node.exe or a module file that is not the pinned one, another
        # version, or no pins at all: each stops it before any list
        with self.assertRaises(SystemExit) as stopped:
            build.main(argv)
        self.assertIn('first-page.js', str(stopped.exception))
        for module in build.BROWSER_MODULES:
            (modules / module / 'lib').mkdir()
            (modules / module / 'lib' / 'first-page.js').write_bytes(b'open()')
        (node / 'node.exe').write_bytes(b'nodf')
        with self.assertRaises(SystemExit) as stopped:
            build.main(argv)
        self.assertIn('node.exe', str(stopped.exception))
        (node / 'node.exe').write_bytes(b'node')
        (modules / 'playwright' / 'lib' / 'first-page.js').write_bytes(b'open(1)')
        with self.assertRaises(SystemExit) as stopped:
            build.main(argv)
        self.assertIn('first-page.js', str(stopped.exception))
        (modules / 'playwright' / 'lib' / 'first-page.js').write_bytes(b'open()')
        (modules / 'playwright' / 'package.json').write_text('{"version": "2.0.0"}', encoding='utf-8')
        with self.assertRaises(SystemExit) as stopped:
            build.main(argv)
        self.assertIn('2.0.0', str(stopped.exception))
        (modules / 'playwright' / 'package.json').write_text('{"version": "1.0.0"}', encoding='utf-8')
        build.PINS.write_text('{}', encoding='utf-8')
        with self.assertRaises(SystemExit):
            build.main(argv)
        self.assertFalse((runtime / 'vendor-browser' / release.PARTS).exists())
        build.PINS.write_text(json.dumps(pinned), encoding='utf-8')
        (modules / 'playwright' / 'extra.js').write_text('not pinned', encoding='utf-8')  # left out, not shipped
        with contextlib.redirect_stdout(io.StringIO()):
            build.main(argv)
        self.assertFalse((runtime / 'vendor-browser' / 'node_modules' / 'playwright' / 'extra.js').exists())
        web = json.loads((runtime / 'vendor-web' / release.PARTS).read_text(encoding='utf-8'))['files']
        self.assertEqual(set(web), {'duckduckgo_mcp_server/server.py', 'duckduckgo_mcp_server/gone.py',
                                    'duckduckgo_mcp_server-0.1.dist-info/RECORD'})
        browser = json.loads((runtime / 'vendor-browser' / release.PARTS).read_text(encoding='utf-8'))['files']
        self.assertIn('node.exe', browser)
        for module in build.BROWSER_MODULES:  # listed from the pins, not from the local folder
            self.assertIn(f'node_modules/{module}/lib/first-page.js', browser)
        # --check: the folders already in a runtime, against the same lists
        with contextlib.redirect_stdout(io.StringIO()):
            build.main(['--check', '--runtime', str(runtime)])
        self.assertEqual(json.loads((runtime / 'vendor-browser' / release.PARTS).read_text(encoding='utf-8'))['files'].keys(),
                         browser.keys())
        (runtime / 'vendor-browser' / 'node_modules' / 'playwright' / 'lib' / 'first-page.js').unlink()
        (runtime / 'vendor-browser' / release.PARTS).unlink()
        with self.assertRaises(SystemExit) as stopped:
            build.main(['--check', '--runtime', str(runtime)])
        self.assertIn('first-page.js', str(stopped.exception))
        self.assertFalse((runtime / 'vendor-browser' / release.PARTS).exists())

    def test_the_publish_gate_leaves_out_the_yard_page_tests_and_runs_the_rest(self):
        # (11-15, user: 20 minutes a publish, and again after every fix.) The yard page tests are run by whoever
        # changes the yard, not by the publish; everything else still runs every time, whatever changed.
        src = self.source
        runs = self.root / 'yard-runs.txt'
        (src / 'tests' / 'test_yard_fake.py').write_text(
            'import pathlib\nimport unittest\nclass Y(unittest.TestCase):\n    def test_yard(self):\n'
            f'        with open({str(runs)!r}, "a") as f: f.write("x")\n', encoding='utf-8')
        count = lambda: len(runs.read_text()) if runs.exists() else 0
        with self.tiny_candidate() as candidate, self.import_result():
            first = release.publish(src, self.home, exam=False)
            self.assertTrue(first['ok'], first.get('detail'))
            self.assertEqual(count(), 0)
            yard = src / 'memorynet' / 'webui' / 'yard' / 'yard_nav.js'
            yard.write_text(yard.read_text(encoding='utf-8') + '\n// changed\n', encoding='utf-8')
            second = release.publish(src, self.home, exam=False)
            self.assertTrue(second['ok'], second.get('detail'))
            self.assertEqual(count(), 0)                    # a yard file changed: still not at publish
            self.assertEqual(second['tests']['count'], 1)   # the other tests still ran
        self.assertEqual(candidate.call_count, 2)

    def test_failing_tests_publish_nothing(self):
        src = self.source
        with self.candidate_result(passed=False) as candidate:
            result = release.publish(src, self.home, exam=False)
        candidate.assert_called_once()
        self.assertEqual((result['ok'], result['stage']), (False, 'tests'))
        self.assertIn('FAIL: test_x', result['detail'])
        self.assertIn('FAIL: test_x', (self.home / release.LOG).read_text(encoding='utf-8'))
        self.assertFalse((self.home / 'versions').exists())
        self.assertEqual(release.read_state(self.home), {})

    def changing_copy(self, src, times):
        """shutil.copytree as used by the release, but a member edits two files while the first `times` copies run
        (found by Codex 2026-11-02: the copy held a.py from before her change and b.py from after it)."""
        real, calls = shutil.copytree, []
        def copy(source, target, *args, **kwargs):
            calls.append(target)
            out = real(source, target, *args, **kwargs)
            if pathlib.Path(target).name == 'memorynet' and len([c for c in calls if pathlib.Path(c).name == 'memorynet']) <= times:
                n = len(calls)
                (src / 'memorynet' / 'a_new.py').write_text(f'A = {n}\n', encoding='utf-8')
                (src / 'tests' / 'test_tiny.py').write_text(
                    f'import unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.assertTrue({n})\n', encoding='utf-8')
            return out
        return patch.object(release.shutil, 'copytree', side_effect=copy), calls

    def test_a_source_changed_while_copied_is_copied_again(self):
        src = self.root / 'source'
        (src / 'memorynet').mkdir(parents=True)
        (src / 'memorynet' / '__init__.py').write_text('', encoding='utf-8')
        (src / 'tests').mkdir()
        (src / 'tests' / 'test_tiny.py').write_text('old', encoding='utf-8')
        copying, calls = self.changing_copy(src, times=2)
        work = self.root / 'staging' / 'src'
        with copying, self.import_result():
            _, digest = release._steady_copy(src, work)
        self.assertEqual(digest, release._digest(src))
        self.assertEqual(len(calls), 6)  # two copies that changed under it, then a steady one
        for part in ('memorynet/a_new.py', 'tests/test_tiny.py'):
            self.assertEqual((work / part).read_bytes(), (src / part).read_bytes())

    def test_a_source_that_never_holds_still_is_not_published(self):
        # This source must be refused before imports/tests; one file exercises every real copy attempt.
        src = self.root / 'unstable-source'
        (src / 'memorynet').mkdir(parents=True)
        (src / 'memorynet' / 'release.py').write_text('# fixture', encoding='utf-8')
        (src / 'memorynet' / '__init__.py').touch()
        (src / 'tests').mkdir()
        copying, calls = self.changing_copy(src, times=release.COPY_TRIES)
        with copying, patch.object(release.time, 'sleep'), \
                patch.object(release, 'sync_runtime', return_value=(self.root / 'unused-runtime', 0)):
            result = release.publish(src, self.home, run_tests=True, exam=False)
        self.assertEqual((result['ok'], result['stage']), (False, 'unstable'))
        self.assertIn('一直有文件在改', result['detail'])
        self.assertEqual(len([c for c in calls if pathlib.Path(c).name == 'memorynet']), release.COPY_TRIES)
        self.assertFalse((self.home / 'versions').exists())
        self.assertNotIn('pending', release.read_state(self.home))
        self.assertFalse(list(self.home.glob('release-*')))  # staging removed

    def test_a_file_vanishing_mid_copy_means_copying_again(self):
        src = self.root / 'source'
        (src / 'memorynet').mkdir(parents=True)
        (src / 'memorynet' / '__init__.py').write_text('', encoding='utf-8')
        real, calls = shutil.copytree, []
        def copy(source, target, *args, **kwargs):
            calls.append(target)
            if len(calls) == 1:
                raise shutil.Error([('x.py', 'y.py', 'gone')])
            return real(source, target, *args, **kwargs)
        with patch.object(release.shutil, 'copytree', side_effect=copy):
            _, digest = release._steady_copy(src, self.root / 'staging' / 'src')
        self.assertEqual(digest, release._digest(src))
        self.assertEqual(len(calls), 2)

    def test_a_package_that_does_not_load_is_not_published(self):
        src = self.source
        (src / 'memorynet' / 'groupchat.py').write_text('this is not python', encoding='utf-8')
        result = release.publish(src, self.home, run_tests=False, exam=False)
        self.assertEqual((result['ok'], result['stage']), (False, 'import'))

    def test_only_one_release_at_a_time(self):
        self.home.mkdir()
        (self.home / 'release.lock').write_text(str(os.getpid()))  # this test process: alive
        self.assertEqual(release.publish(self.source, self.home, wait=0)['stage'], 'lock')

    def test_a_publish_that_finds_another_running_waits_its_turn(self):
        # Found 2026-10-28: a member's change finished while another member's publish ran; it gave up and was lost.
        self.home.mkdir()
        src = self.source
        other = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(3)'])  # the publish already running
        self.addCleanup(other.kill)
        (self.home / 'release.lock').write_text(str(other.pid))
        (src / 'memorynet' / 'late_change.py').write_text('X = 1\n', encoding='utf-8')  # made while it waits
        with self.import_result(), patch.object(release, 'LOCK_POLL', 0.2):
            started = time.monotonic()
            result = release.publish(src, self.home, run_tests=False, exam=False, wait=60)
        self.assertTrue(result['ok'], result.get('detail'))
        self.assertGreater(time.monotonic() - started, 1.5)  # it waited for the other one
        self.assertTrue((self.home / 'versions' / result['version'] / 'memorynet' / 'late_change.py').is_file())
        self.assertFalse((self.home / 'release.lock').exists())

    def test_waiting_too_long_is_told_not_hung(self):
        self.home.mkdir()
        (self.home / 'release.lock').write_text(str(os.getpid()))
        with patch.object(release, 'LOCK_POLL', 0.2):
            result = release.publish(self.source, self.home, wait=1)
        self.assertEqual((result['ok'], result['stage']), (False, 'lock'))

    def test_a_lock_left_by_a_closed_leswi_does_not_block_forever(self):
        # Found 2026-10-27: Leswi closed mid-publish left an empty lock, and every later publish was refused.
        self.home.mkdir()
        dead = subprocess.run([sys.executable, '-c', 'import os; print(os.getpid())'], capture_output=True, text=True).stdout.strip()
        (self.home / 'release.lock').write_text(dead)
        (self.home / 'release-leftover' / 'src').mkdir(parents=True)
        lock = self.home / 'release.lock'
        self.assertTrue(release._take_lock(lock))
        self.assertFalse((self.home / 'release-leftover').exists())
        release._drop_lock(lock)
        self.assertFalse(lock.exists())
        old = self.home / 'release.lock'
        old.write_text('')  # An empty legacy lock has no identity: age must not authorize cleanup.
        os.utime(old, (0, 0))
        self.assertFalse(release._take_lock(old))
        self.assertTrue(old.exists())

    def test_publishing_apart_returns_the_result_and_leaves_no_report(self):
        self.home.mkdir()
        (self.home / 'release.lock').write_text(str(os.getpid()))  # held by this test process: refused at once
        result = release.publish_apart(self.source, self.home, wait=0, member='codex', space_id='one', build_id=42)
        self.assertEqual((result['ok'], result['stage']), (False, 'lock'))
        self.assertEqual((result['member'], result['space_id'], result['build_id']), ('codex', 'one', 42))
        self.assertEqual(release.take_reports(self.home), [])  # told by the one who waited, not again next start

    def test_closing_leswi_does_not_cut_off_a_publish(self):
        # Found 2026-10-28: publishing ran on a thread inside Leswi; closing Leswi during the tests ended it silently,
        # and reopening was still the old version. Now it carries on, and the next start hears the result.
        src = self.source
        # The failing candidate imports only stdlib. It needs no downloaded models / vendor packages.
        # Keep the real publisher, checked-copy runner and queue; the success E2E above retains the full runtime.
        borrowed = src.parent / 'borrowed-vendor'
        (src / 'vendor').rename(borrowed)
        self.addCleanup(borrowed.rename, src / 'vendor')
        empty_runtime = self.root / 'empty-runtime'
        empty_runtime.mkdir()
        started, finish = self.root / 'test-started', self.root / 'allow-test-finish'
        (src / 'tests' / 'test_tiny.py').write_text(
            'import pathlib, time, unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n'
            f'        started, finish = pathlib.Path({str(started)!r}), pathlib.Path({str(finish)!r})\n'
            '        started.touch()\n        deadline = time.monotonic() + 30\n'
            '        while not finish.exists() and time.monotonic() < deadline:\n            time.sleep(0.05)\n'
            '        self.assertTrue(finish.exists(), "parent did not release test barrier")\n'
            '        self.fail("intentional failure after closing Leswi")\n', encoding='utf-8')
        leswi = subprocess.Popen([sys.executable, '-c', 'import sys; sys.path.insert(0, sys.argv[1]); from memorynet import release; '
                                  "release.publish_apart(sys.argv[2], sys.argv[3], member='a', space_id='one', build_id=9)", str(SOURCE), str(src), str(self.home)],
                                  env=dict(os.environ, MEMORYNET_RUNTIME=str(empty_runtime)))
        self.addCleanup(leswi.kill)
        self.addCleanup(finish.touch)
        deadline = time.monotonic() + 60
        while not started.exists() and time.monotonic() < deadline:
            self.assertIsNone(leswi.poll(), "parent exited before candidate test started")
            time.sleep(0.1)
        self.assertTrue(started.exists(), "candidate test did not reach the barrier")
        self.assertTrue(release.publishing(self.home))
        owner = release._lock_owner(self.home / 'release.lock')
        if os.name == 'nt':
            import _winapi
            publisher = _winapi.OpenProcess(0x100000, False, owner['pid'])  # SYNCHRONIZE
            self.addCleanup(_winapi.CloseHandle, publisher)
        leswi.kill()  # Leswi closes while the tests are still running
        leswi.wait()
        self.assertTrue(release.publishing(self.home))  # the publish goes on without it
        finish.touch()  # let the real tests fail normally, then collect the detached publisher report
        if os.name == 'nt':
            remaining = max(0, int((deadline - time.monotonic()) * 1000))
            self.assertEqual(_winapi.WaitForSingleObject(publisher, remaining), 0, 'publisher did not exit')
        else:
            while release._pid_alive(owner['pid']) and time.monotonic() < deadline:
                time.sleep(0.1)
        self.assertFalse(release.publishing(self.home))
        reports = release.take_reports(self.home)
        self.assertEqual([(r['ok'], r['stage']) for r in reports], [(False, 'tests')])
        self.assertIn('intentional failure after closing', reports[0]['detail'])
        self.assertEqual((reports[0]['member'], reports[0]['space_id'], reports[0]['build_id']), ('a', 'one', 9))
        self.assertEqual(release.take_reports(self.home), [])  # told once
        while list((self.home / release.REPORTS).glob('*.err')) and time.monotonic() < deadline:
            time.sleep(0.2)  # the publish process lets go of its error file as it exits
            release.take_reports(self.home)
        self.assertEqual(list((self.home / release.REPORTS).iterdir()), [])

    def test_the_next_start_tells_a_result_from_last_time(self):
        from types import SimpleNamespace
        from memorynet.groupchat import GroupChat
        release._write_report(self.home / release.REPORTS / 'x.json', {'ok': True, 'version': '0.1.7', 'tests': {}})
        events = []
        import threading
        room = SimpleNamespace(release_home=self.home, space_id='a', busy_lock=threading.RLock(),
                               on_event=lambda k, d: events.append((k, d)))
        room._release_done = lambda result, member: GroupChat._release_done(room, result, member)
        GroupChat.follow_release(room, every=0.1)
        deadline = time.monotonic() + 10
        while not events and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(events, [('release_done', {'ok': True, 'version': '0.1.7', 'tests': {}, 'earlier': True})])

    def test_a_result_written_just_after_the_publish_ends_is_still_told(self):
        # Found 2026-11-01: the lock goes first and the result a moment later; a Leswi that looked in between found
        # nothing and never said the publish had failed.
        import subprocess
        import threading
        from types import SimpleNamespace
        from memorynet.groupchat import GroupChat
        folder = self.home / release.REPORTS
        folder.mkdir(parents=True)
        (folder / 'x.err').write_bytes(b'')  # the publish's own file, its result not written yet
        running = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(0.6)'])
        self.addCleanup(running.kill)
        (self.home / 'release.lock').write_text(str(running.pid), encoding='utf-8')
        events = []
        room = SimpleNamespace(release_home=self.home, space_id='a', busy_lock=threading.RLock(),
                               on_event=lambda k, d: events.append((k, d)), keep_notice=lambda *a, **k: None)
        room._release_done = lambda result, member: GroupChat._release_done(room, result, member)
        room.release_text = lambda result: GroupChat.release_text(room, result)
        GroupChat.follow_release(room, every=0.1)
        running.wait()
        time.sleep(1.0)  # the result comes after the lock is gone
        release._write_report(folder / 'x.json', {'ok': False, 'stage': 'tests', 'detail': '测试没有全部通过，未发布。'})
        deadline = time.monotonic() + 10
        while not any(k == 'release_done' for k, _ in events) and time.monotonic() < deadline:
            time.sleep(0.05)
        done = [d for k, d in events if k == 'release_done']
        self.assertEqual([(d['ok'], d['stage']) for d in done], [(False, 'tests')])

    def test_recovered_reports_belong_to_their_members_and_space(self):
        import threading
        from types import SimpleNamespace
        from memorynet.groupchat import GroupChat
        folder = self.home / release.REPORTS
        release._write_report(folder / 'a.json', {'ok': True, 'version': '0.1.7', 'member': 'a', 'space_id': 'one', 'build_id': 1})
        release._write_report(folder / 'b.json', {'ok': True, 'skipped': True, 'version': '0.1.7', 'member': 'b', 'space_id': 'one', 'build_id': 2})
        release._write_report(folder / 'other.json', {'ok': True, 'version': '0.1.7', 'member': 'c', 'space_id': 'two', 'build_id': 1})
        release._write_report(folder / 'old.json', {'ok': True, 'version': '0.1.6'})
        notices, events = [], []
        room = SimpleNamespace(release_home=self.home, space_id='one', busy_lock=threading.RLock(),
                               keep_notice=lambda text, kind, member, *, english_text=None: notices.append((text, member, english_text)),
                               release_text=lambda result, **options: GroupChat.release_text(room, result, **options),
                               on_event=lambda k, d: events.append((k, d)))
        room._release_done = lambda result, member: GroupChat._release_done(room, result, member)
        GroupChat.follow_release(room, every=0.01)
        deadline = time.monotonic() + 5
        while len(notices) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual([member for _, member, _ in notices], ['a', 'b', ''])
        self.assertIn('同一版可能还有别人的改动', notices[1][0])
        self.assertIn('Version 0.1.7 is ready', notices[0][2])
        self.assertIn('already in version 0.1.7', notices[1][2])
        self.assertIsNone(notices[2][2])
        self.assertTrue((folder / 'other.json').exists())
        self.assertEqual(release.take_reports(self.home, 'two')[0]['member'], 'c')

    def test_switching_space_while_publishing_keeps_result_for_original_space(self):
        import threading
        from types import SimpleNamespace
        from memorynet.groupchat import GroupChat
        started, finish = threading.Event(), threading.Event()
        events = []
        room = SimpleNamespace(space_id='one', release_home=self.home, busy_lock=threading.RLock(),
                               on_event=lambda k, d: events.append((k, d)),
                               _release_done=lambda result, member: self.fail('result delivered to wrong space'))
        def publish(**kwargs):
            started.set()
            finish.wait(5)
            return {'ok': True, 'version': '0.1.7'}
        with patch.object(release, 'publish_apart', side_effect=publish):
            GroupChat.start_release(room, self.root, member='a', build_id=3)
            self.assertTrue(started.wait(5))
            with room.busy_lock:
                room.space_id = 'two'
            finish.set()
            deadline = time.monotonic() + 5
            reports = []
            while not reports and time.monotonic() < deadline:
                reports = release.take_reports(self.home, 'one')
                time.sleep(0.01)
        self.assertEqual([(r['member'], r['space_id'], r['build_id']) for r in reports], [('a', 'one', 3)])

    def test_a_source_already_published_is_skipped_and_every_outcome_is_logged(self):
        # Found 2026-10-28: changes a few minutes apart each made a full publish. One that queued behind another
        # which already copied the same source has nothing left to publish.
        src = self.source
        with self.import_result() as checked:
            first = release.publish(src, self.home, run_tests=False, exam=False, note='第一处改动')
            self.assertTrue(first['ok'], first.get('detail'))
            again = release.publish(src, self.home, run_tests=False, exam=False, note='第二处改动')
            self.assertEqual((again['ok'], again.get('skipped'), again['version']), (True, True, first['version']))
            self.assertEqual(sorted(p.name for p in (self.home / 'versions').iterdir()), [first['version']])
            (src / 'memorynet' / 'version.py').write_text("VERSION = '7.7.7'\n", encoding='utf-8')  # not part of what is compared
            self.assertTrue(release.publish(src, self.home, run_tests=False, exam=False)['skipped'])
            (src / 'tests' / 'test_more.py').write_text('X = 1\n', encoding='utf-8')  # a real change: published
            later = release.publish(src, self.home, run_tests=False, exam=False)
            self.assertTrue(later['ok'] and not later.get('skipped'), later)
            self.assertNotEqual(later['version'], first['version'])
        self.assertEqual(len(checked), 2)  # only the two real changes reached verification
        (src / 'memorynet' / 'groupchat.py').write_text('this is not python', encoding='utf-8')
        with self.import_result(passed=False):  # real broken-package import remains a separate regression
            self.assertFalse(release.publish(src, self.home, run_tests=False, exam=False)['ok'])
        lines = (self.home / release.LOG).read_text(encoding='utf-8').splitlines()
        # every publish says it started before its result, so one cut off midway still leaves a trace
        self.assertEqual(['开始发布' in line for line in lines], [True, False] * 5)
        self.assertIn('第一处改动', lines[0])
        log = lines[1::2]
        self.assertEqual(len(log), 5)
        self.assertIn(f"发布了 {first['version']}", log[0])
        self.assertIn('第一处改动', log[0])
        self.assertIn(f"跳过：和已发布的 {first['version']} 一样", log[1])
        self.assertIn(f"发布了 {later['version']}", log[3])
        self.assertIn('没有发布（import）', log[4])

    def test_a_publish_waits_until_the_source_has_been_quiet(self):
        src = self.source
        late = src / 'memorynet' / 'late_change.py'

        def keep_changing():  # another change lands during the wait: the wait starts again
            time.sleep(0.6)
            late.write_text('X = 1\n', encoding='utf-8')
        import threading
        writer = threading.Thread(target=keep_changing)
        with self.import_result(), patch.object(release, 'SETTLE_POLL', 0.1):
            old = time.time() - 60
            for p in release._files(src / 'memorynet').values():
                os.utime(p, (old, old))
            for p in release._files(src / 'tests').values():
                os.utime(p, (old, old))
            self.assertEqual(release._settle(src, 1), 0)  # quiet for a minute already: no wait
            (src / 'memorynet' / 'touched.py').write_text('Y = 1\n', encoding='utf-8')
            started = time.monotonic()
            writer.start()
            result = release.publish(src, self.home, run_tests=False, exam=False, settle=1)
            writer.join()
            self.assertLessEqual(release._settle(src, 60, limit=0.3), 1)  # a source that never settles is not waited on forever
        self.assertTrue(result['ok'], result.get('detail'))
        self.assertGreater(time.monotonic() - started, 1.5)  # 0.6 s until the second change, then 1 s of quiet
        self.assertTrue((self.home / 'versions' / result['version'] / 'memorynet' / 'late_change.py').is_file())
        self.assertIn('冷静期', (self.home / release.LOG).read_text(encoding='utf-8'))

    def test_publishing_reports_the_steps_it_really_reaches(self):
        # The upgrade button's bar (user request 2026-10-28): steps are written as they are reached, then cleared.
        seen = []
        real = release._progress
        with self.candidate_result() as candidate, self.import_result(), patch.object(release, '_progress', lambda home, step: (seen.append(step), real(home, step))):
            result = release.publish(self.source, self.home, exam=False)
        candidate.assert_called_once()
        self.assertTrue(result['ok'], result.get('detail'))
        self.assertEqual(seen, ['copy', 'tests', 'verify'])  # no exam this time: that step is not claimed
        self.assertFalse((self.home / release.PROGRESS).exists())
        self.assertIsNone(release.progress(self.home))
        self.assertIsInstance(json.loads((self.home / release.TIMING).read_text(encoding='utf-8'))['tests'], int)

    def test_progress_of_a_running_publish(self):
        self.home.mkdir()
        (self.home / 'release.lock').write_text(str(os.getpid()))  # "publishing", in this process
        release._progress(self.home, 'copy')
        first = release.progress(self.home)
        release._progress(self.home, 'tests')
        now = release.progress(self.home)
        self.assertEqual((now['step'], now['index'], now['steps']), ('tests', 1, 3))  # copy, tests, verify: the caretaker exam step is gone (2026-10-31)
        self.assertEqual(now['started'], first['started'])  # the whole publish's time, not the step's
        (self.home / release.PROGRESS).unlink()  # an older version's publish writes no progress
        self.assertEqual(release.progress(self.home)['step'], 'copy')

    def test_upgrade_restart_waits_for_leswi_to_close_then_runs_the_launcher(self):
        self.home.mkdir()
        with self.assertRaises(RuntimeError):
            release.restart_after(os.getpid(), self.home)  # no launcher: told, nothing closes
        (self.home / 'launcher.py').write_text('import pathlib, sys\nHOME = pathlib.Path(__file__).resolve().parent\n'
                                               '(HOME / "ran.txt").write_text(" ".join(sys.argv), encoding="utf-8")\n', encoding='utf-8')
        leswi = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(2)'])
        self.addCleanup(leswi.kill)
        helper = release.restart_after(leswi.pid, self.home, python=sys.executable)
        time.sleep(1)
        self.assertFalse((self.home / 'ran.txt').exists())  # Leswi is still saving and closing
        leswi.wait()
        helper.wait(timeout=30)
        self.assertTrue((self.home / 'ran.txt').read_text(encoding='utf-8').endswith('launcher.py'))

    def test_rolling_back_schedules_the_previous_version(self):
        self.home.mkdir()
        release.write_state(self.home, {'current': '0.1.3', 'previous': '0.1.2'})
        self.assertEqual(release.roll_back(self.home), '0.1.2')
        self.assertEqual(release.read_state(self.home)['pending'], '0.1.2')

    def test_installing_the_launcher(self):
        cmd = release.install_launcher(self.home)
        self.assertTrue((self.home / 'launcher.py').exists())
        self.assertIn('launcher.py', cmd.read_text(encoding='utf-8'))


class LauncherTests(unittest.TestCase):
    """Fake versions whose 'app' opens fine, crashes, or hangs."""
    APPS = {'good': "open(os.environ['MEMORYNET_HEALTH'], 'w').write('ok')\n",
            'crash': "raise SystemExit('模拟崩溃：缺少模块')\n",
            'hang': "time.sleep(30)\n",
            'already': "raise SystemExit(3)\n",  # found Leswi already open (web.ALREADY_OPEN)
            'quiet': "pass\n"}  # the same, in versions from before the exit code existed

    def setUp(self):
        self.home = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(self.remove_home)
        # Found 2026-10-29: a fake 'good' app reports healthy and the launcher returns, but the app may not have
        # exited yet; its working folder is its version folder, so on a busy machine Windows refused to delete
        # versions\0.1.0 (WinError 32) and the publish failed. Wait for every app started here before deleting.
        real_popen = subprocess.Popen
        started = self.started = []
        def popen(*args, **kwargs):
            proc = real_popen(*args, **kwargs)
            started.append(proc)
            return proc
        self.addCleanup(self.wait_for, started)
        tracking = patch('subprocess.Popen', popen)
        tracking.start()
        self.addCleanup(tracking.stop)
        shutil.copy2(SOURCE / 'memorynet' / 'launcher.py', self.home / 'launcher.py')
        spec = importlib.util.spec_from_file_location('installed_launcher', self.home / 'launcher.py')
        self.launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.launcher)
        self.launcher.HEALTH_TIMEOUT = 5
        self.told = []
        self.launcher.tell = lambda title, text: self.told.append(text)

    @staticmethod
    def wait_for(started):
        for proc in started:
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)

    def remove_home(self):
        for attempt in range(20):  # a process Windows has not quite let go of yet
            try:
                shutil.rmtree(self.home)
                return
            except FileNotFoundError:
                return
            except OSError:
                if attempt == 19:
                    raise
                time.sleep(0.25)

    def version(self, name, behaviour):
        pkg = self.home / 'versions' / name / 'memorynet'
        pkg.mkdir(parents=True)
        (pkg / '__init__.py').write_text('', encoding='utf-8')
        (pkg / 'app.py').write_text('import os, time\n' + self.APPS[behaviour], encoding='utf-8')

    def state(self, **kw):
        (self.home / 'current.json').write_text(json.dumps(kw), encoding='utf-8')

    def read(self):
        return json.loads((self.home / 'current.json').read_text(encoding='utf-8'))

    def test_a_new_version_that_opens_becomes_current(self):
        self.version('0.1.0', 'good')
        self.version('0.1.1', 'good')
        self.state(current='0.1.0', pending='0.1.1')
        self.assertEqual(self.launcher.main(sys.executable), 0)
        s = self.read()
        self.assertEqual((s['current'], s['previous'], s.get('pending')), ('0.1.1', '0.1.0', None))
        self.assertEqual(self.told, [])

    def test_a_new_version_that_crashes_falls_back_and_says_why(self):
        self.version('0.1.0', 'good')
        self.version('0.1.1', 'crash')
        self.state(current='0.1.0', pending='0.1.1')
        self.assertEqual(self.launcher.main(sys.executable), 0)
        s = self.read()
        self.assertEqual((s['current'], s.get('pending')), ('0.1.0', None))
        self.assertEqual(s['failed'][-1]['version'], '0.1.1')
        self.assertIn('模拟崩溃', self.told[0])
        self.assertIn('已自动退回 0.1.0', self.told[0])

    def test_a_new_version_that_never_opens_is_stopped_and_rolled_back(self):
        self.version('0.1.0', 'good')
        self.version('0.1.1', 'hang')
        self.state(current='0.1.0', pending='0.1.1')
        self.assertEqual(self.launcher.main(sys.executable), 0)
        self.assertEqual(self.read()['current'], '0.1.0')
        self.assertIn('没有打开窗口', self.told[0])
        self.assertIsNotNone(self.started[0].poll())  # killed and gone, not still holding versions\0.1.1

    def test_a_broken_current_version_falls_back_to_the_previous(self):
        self.version('0.1.0', 'good')
        self.version('0.1.1', 'crash')
        self.state(current='0.1.1', previous='0.1.0')
        self.assertEqual(self.launcher.main(sys.executable), 0)
        self.assertEqual((self.read()['current'], self.read()['previous']), ('0.1.0', '0.1.1'))

    def test_already_open_keeps_the_pending_version_and_reports_nothing(self):
        # Found 2026-10-27: opening Leswi while it was open threw the new version away as "没有正常打开（退出码 0）".
        self.version('0.1.0', 'quiet')
        self.version('0.1.1', 'already')
        self.state(current='0.1.0', previous='0.0.9', pending='0.1.1')
        # This case tests exit-code handling, not Python startup speed under the parallel runner.
        # Prepare the real exit code before starting the launcher's five-second health clock.
        proc = subprocess.Popen([sys.executable, '-B', '-m', 'memorynet.app'],
                                cwd=self.home / 'versions' / '0.1.1',
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.assertEqual(proc.wait(timeout=30), self.launcher.ALREADY_OPEN)
        with patch.object(self.launcher.subprocess, 'Popen', return_value=proc):
            self.assertEqual(self.launcher.main(sys.executable), 0)
        s = self.read()
        self.assertEqual((s['current'], s['previous'], s.get('pending'), s.get('failed')), ('0.1.0', '0.0.9', '0.1.1', None))
        self.assertEqual(self.told, [])

    def test_an_old_current_version_already_open_is_not_rolled_back(self):
        self.version('0.1.0', 'good')
        self.version('0.1.1', 'quiet')
        self.state(current='0.1.1', previous='0.1.0')
        self.assertEqual(self.launcher.main(sys.executable), 0)
        self.assertEqual((self.read()['current'], self.read()['previous']), ('0.1.1', '0.1.0'))
        self.assertEqual(self.told, [])

    def test_opened_again_while_the_last_one_is_closing_waits_and_brings_in_the_new_version(self):
        # Found 2026-10-28: the new start reconnected to the old process that was still saving, and stayed on the old version.
        self.version('0.1.0', 'good')
        self.version('0.1.1', 'good')
        self.state(current='0.1.0', pending='0.1.1')
        closing = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(2)'])
        self.addCleanup(closing.kill)
        self.launcher.running_pid = lambda: closing.pid if closing.poll() is None else None
        self.launcher.window_open = lambda: False  # its window is already gone
        started = time.monotonic()
        # Found 2026-10-29: this test put the real "上一次的 Leswi 还在保存" window on the user's screen for two
        # seconds on every publish ("新版本 0.1.1"). No window from a test: the launcher waits quietly instead.
        with patch('tkinter.Tk', side_effect=RuntimeError('no windows in tests')):
            self.assertEqual(self.launcher.main(sys.executable), 0)
        self.assertGreater(time.monotonic() - started, 1.5)  # waited for it
        self.assertIsNotNone(closing.poll())
        self.assertEqual((self.read()['current'], self.read().get('pending')), ('0.1.1', None))

    def test_a_leswi_in_use_is_told_about_the_new_version_and_keeps_it_waiting(self):
        self.version('0.1.0', 'quiet')
        self.version('0.1.1', 'already')
        self.state(current='0.1.0', pending='0.1.1')
        self.launcher.running_pid = lambda: os.getpid()
        self.launcher.window_open = lambda: True
        # Test an already-open reply, independent of Python startup taking longer than HEALTH_TIMEOUT.
        # Other launcher tests above run the real child processes (including the already-open exit).
        with patch.object(self.launcher.subprocess, 'Popen') as start:
            start.return_value.poll.return_value = self.launcher.ALREADY_OPEN
            start.return_value.returncode = self.launcher.ALREADY_OPEN
            self.assertEqual(self.launcher.main(sys.executable), 0)
        start.assert_called_once()
        self.assertEqual(start.call_args.kwargs['cwd'], self.home / 'versions' / '0.1.1')
        self.assertIn('新版本 0.1.1 已经准备好了', self.told[0])
        self.assertEqual(self.read().get('pending'), '0.1.1')

    def test_a_pending_version_that_exits_quietly_still_fails(self):
        self.version('0.1.0', 'good')
        self.version('0.1.1', 'quiet')
        self.state(current='0.1.0', pending='0.1.1')
        self.assertEqual(self.launcher.main(sys.executable), 0)
        s = self.read()
        self.assertEqual((s['current'], s['failed'][-1]['version']), ('0.1.0', '0.1.1'))

    def test_nothing_published_yet(self):
        self.assertEqual(self.launcher.main(sys.executable), 1)
        self.assertIn('还没有发布任何版本', self.told[0])


class SelfUpgradeTests(unittest.TestCase):
    def _chat(self):
        from test_build import Base
        from memorynet.groupchat import GroupChat
        from test_caretaker import FakeModels
        case = Base('setUp')
        case.setUp()
        self.addCleanup(case.doCleanups)
        src = change_project(case.root)
        (src / 'readme.txt').write_text('源码说明', encoding='utf-8')
        self.enterContext(patch.dict(os.environ, {'FAKE_CLI_TOUCH': 'memorynet/notes.py'}))
        chat = GroupChat(case.root / 'container', members={'codex': case.python_cli('codex')}, models=FakeModels(), autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        chat.release_home = case.root / 'home'
        chat.set_project(src)
        return chat, src

    def _change(self, chat):
        """Simulate a clear edit request, followed by the member's card and the user's approval."""
        from test_build import Base
        with patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}):
            chat.send('帮我改一下项目里的 readme.txt')
        self.assertEqual([card['member'] for card in chat.build_request_cards()], ['codex'])
        return Base.wait_built(self, chat)

    def test_changing_the_memorynet_source_is_held_not_published(self):
        # User decision 2026-11-01: small fixes are held and go out together when the user presses 发布新版.
        # (Until then every change started a publish by itself: three whole test runs in an hour.)
        chat, src = self._chat()
        events = []
        chat.on_event = lambda k, d: events.append((k, d))
        with patch.object(release, 'publish_apart', return_value={'ok': True, 'version': '0.1.5', 'tests': {}}) as publish:
            self._change(chat)
        publish.assert_not_called()
        self.assertEqual(chat.release_pending, 0)
        self.assertFalse(any(k in ('release_start', 'release_done') for k, _ in events))
        held = release.unreleased(chat.release_home)
        self.assertEqual(len(held), 1)
        self.assertEqual((pathlib.Path(held[0]['source']).resolve(), held[0]['member'], held[0]['build_id']),
                         (src.resolve(), 'codex', chat.last_build()['id']))
        self.assertIn('有 1 处改动还没发布', chat.project_note())  # members know it has not reached the user yet

    def test_a_change_outside_what_a_version_holds_is_not_held(self):
        # User 2026-12-10: a note in 起点/ or the ordinary-user package showed 有改动还没发布, though publishing would copy
        # nothing new (only memorynet, tests and tools go into a version).
        chat, _ = self._chat()
        with patch.dict(os.environ, {'FAKE_CLI_TOUCH': ''}):
            self._change(chat)
        self.assertIn('readme.txt', json.loads(chat.last_build()['changes'])['modified'])
        self.assertEqual(release.unreleased(chat.release_home), [])
        self.assertTrue(release.ships('memorynet/webui/app.js') and release.ships('tests\\test_x.py') and release.ships('tools/a.py'))
        self.assertFalse(release.ships('起点/回复排版.md') or release.ships('AGENTS.md') or release.ships('dist/Leswi.exe'))

    def test_the_publish_button_sends_every_held_change_through_the_normal_publish(self):
        chat, src = self._chat()
        events = []
        chat.on_event = lambda k, d: events.append((k, d))
        self._change(chat)
        release.note_unreleased(chat.release_home, source=str(src), member='codex', build_id=99, space_id=chat.space_id)  # another change
        self.assertEqual(len(release.unreleased(chat.release_home)), 2)
        with patch.object(release, 'publish_apart', return_value={'ok': True, 'version': '0.1.5', 'tests': {}}) as publish:
            self.assertEqual(chat.publish_held(), {'ok': True, 'changes': 2})
            for _ in range(50):
                if any(k == 'release_done' for k, _ in events):
                    break
                time.sleep(0.1)
        publish.assert_called_once()  # two changes, one publish (publish_apart runs the whole suite, PublishTests)
        self.assertEqual(pathlib.Path(publish.call_args.kwargs['source']).resolve(), src.resolve())
        self.assertIn('2 处改动', publish.call_args.kwargs['note'])
        self.assertEqual([d['version'] for k, d in events if k == 'release_done'], ['0.1.5'])

    def test_the_publish_button_with_nothing_held_or_while_preparing_does_nothing(self):
        chat, _ = self._chat()
        with patch.object(release, 'publish_apart') as publish:
            with self.assertRaisesRegex(RuntimeError, '没有还没发布的改动'):
                chat.publish_held()
            release.note_unreleased(chat.release_home, source=str(chat.project()), member='codex', build_id=1, space_id=chat.space_id)
            chat.release_pending = 1
            with self.assertRaisesRegex(RuntimeError, '已经在准备'):
                chat.publish_held()
        publish.assert_not_called()

    def test_a_rolled_back_change_is_no_longer_held(self):
        chat, _ = self._chat()
        self._change(chat)
        build = chat.last_build()
        if not build['git']:
            self.skipTest('这台电脑上没有 git，改动不能退回')
        chat.rollback(build['id'])
        self.assertEqual(release.unreleased(chat.release_home), [])

    def test_rolling_back_a_published_change_can_still_be_published(self):
        # Found by Codex 2026-11-01: the publish had already cleared the change, the rollback had nothing to forget, and
        # the button said there was nothing new: the user's rollback never reached a version.
        chat, _ = self._chat()
        self._change(chat)
        build = chat.last_build()
        if not build['git']:
            self.skipTest('这台电脑上没有 git，改动不能退回')
        release._published_unreleased(chat.release_home, time.time())  # a publish took it
        self.assertEqual(release.unreleased(chat.release_home), [])
        chat.rollback(build['id'])
        held = release.unreleased(chat.release_home)
        self.assertEqual([(e['build_id'], e.get('rolled_back')) for e in held], [(build['id'], True)])
        with patch.object(release, 'publish_apart', return_value={'ok': True, 'version': '0.1.6', 'tests': {}}) as publish:
            self.assertEqual(chat.publish_held(), {'ok': True, 'changes': 1})
            for _ in range(50):
                if publish.called:
                    break
                time.sleep(0.1)
        publish.assert_called_once()


class HeldChangesTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        self.home = self.root / 'app'
        self.enterContext(patch.dict(os.environ, MEMORYNET_RUNTIME=str(runtime_dir())))

    def test_a_publish_that_passes_takes_the_held_changes_and_runs_every_test(self):
        src = fake_source(self.root)
        release.note_unreleased(self.home, source=str(src), member='codex', build_id=1, space_id='one')
        release.note_unreleased(self.home, source=str(src), member='claude', build_id=2, space_id='one')
        result = release.publish(src, self.home, wait=0)
        self.assertTrue(result['ok'], result)
        self.assertTrue(result['tests']['ran'])  # the publish button changes when, never whether the tests run
        self.assertEqual(result['tests']['count'], 1)
        self.assertEqual(release.unreleased(self.home), [])

    def test_a_publish_that_fails_keeps_them(self):
        src = fake_source(self.root, failing_test=True)
        release.note_unreleased(self.home, source=str(src), member='codex', build_id=1, space_id='one')
        result = release.publish(src, self.home, wait=0)
        self.assertFalse(result['ok'])
        self.assertEqual(len(release.unreleased(self.home)), 1)

    def test_a_change_written_down_after_the_copy_stays_held(self):
        self.home.mkdir()
        release.note_unreleased(self.home, source='s', member='codex', build_id=1, space_id='one')
        copied = time.time()
        time.sleep(0.02)
        release.note_unreleased(self.home, source='s', member='claude', build_id=2, space_id='one')
        release._published_unreleased(self.home, copied)
        self.assertEqual([e['build_id'] for e in release.unreleased(self.home)], [2])

    def test_rollback_forgets_only_that_spaces_change(self):
        release.note_unreleased(self.home, source='s', member='codex', build_id=3, space_id='one')
        release.note_unreleased(self.home, source='s', member='codex', build_id=3, space_id='two')
        release.forget_unreleased(self.home, 3, 'one')
        self.assertEqual([e['space_id'] for e in release.unreleased(self.home)], ['two'])

    def test_rolling_back_a_held_change_forgets_it_but_a_published_one_is_written_down(self):
        release.note_unreleased(self.home, source='s', member='codex', build_id=1, space_id='one')
        release.rolled_back_unreleased(self.home, 1, 'one', source='s', member='codex')
        self.assertEqual(release.unreleased(self.home), [])  # never went out: the source is as published again
        release.rolled_back_unreleased(self.home, 2, 'one', source='s', member='codex')  # already published
        self.assertEqual([(e['build_id'], e['rolled_back']) for e in release.unreleased(self.home)], [(2, True)])

    def test_rolling_back_while_a_publish_runs_is_written_down(self):
        # The running publish may have copied the change already; the rollback must go out after it.
        release.note_unreleased(self.home, source='s', member='codex', build_id=1, space_id='one')
        with patch.object(release, 'publishing', return_value=True):
            release.rolled_back_unreleased(self.home, 1, 'one', source='s', member='codex')
        self.assertEqual([(e['build_id'], e['rolled_back']) for e in release.unreleased(self.home)], [(1, True)])

    def test_processes_writing_down_at_once_lose_nothing(self):
        # Found by Codex 2026-11-01: a publish runs in a process of its own, and the thread lock did not hold across
        # processes: two of them reading, changing and writing the list at once lost a change.
        # All start at the same moment (Python's own start-up would otherwise keep them apart): without the file lock
        # this lost about a quarter of the 400 (tried 2026-11-01).
        script = ('import sys, time; sys.path.insert(0, sys.argv[1]); from memorynet import release\n'
                  'while time.time() < float(sys.argv[4]): time.sleep(0.001)\n'
                  'for i in range(100): release.note_unreleased(sys.argv[2], source="s", member=sys.argv[3], build_id=i, space_id="one")\n')
        start = str(time.time() + 3)
        procs = [subprocess.Popen([sys.executable, '-B', '-c', script, str(SOURCE), str(self.home), f'm{n}', start],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) for n in range(4)]
        for p in procs:
            _, err = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0, err.decode('utf-8', 'replace'))
        self.assertEqual(len(release.unreleased(self.home)), 400)

    def test_a_broken_file_reads_as_nothing_held(self):
        self.home.mkdir()
        (self.home / release.UNRELEASED).write_text('{坏了', encoding='utf-8')
        self.assertEqual(release.unreleased(self.home), [])


class ConnectionRepairStillPublishesTests(unittest.TestCase):
    def test_the_watchers_repair_publishes_by_itself(self):
        # Held changes are for small fixes; a member whose connection broke after an update makes Leswi unusable,
        # so the repair still publishes at once (user decision 2026-11-01).
        from memorynet.watch import Watcher
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        source = pathlib.Path(t.name) / 'src'
        (source / 'memorynet').mkdir(parents=True)

        class Fixer:
            can_change_files = True

            def send(self, prompt, project=None, images=None):
                (pathlib.Path(project) / 'memorynet' / 'connectors.py').write_text('# fixed\n', encoding='utf-8')
                return '改好了'

        class Chat:
            members = {'codex': Fixer(), 'claude': object()}
            told = []

            def label(self, m):
                return m

            def on_event(self, kind, data):
                self.told.append(data['text'])

        published = []
        watcher = Watcher(Chat(), state_file=pathlib.Path(t.name) / 'watch.json', source=lambda: source,
                          publish=lambda **kw: published.append(kw) or {'ok': True, 'version': '0.1.9'})
        result = watcher.repair({'claude': [('tool', '1', '2')]}, {'claude': ['短消息：连不上']})
        self.assertEqual(len(published), 1)
        self.assertEqual(pathlib.Path(published[0]['source']), source)
        self.assertTrue(result['ok'])
        self.assertTrue(any('0.1.9' in t for t in Chat.told))

    def test_the_repair_is_held_back_by_a_half_done_change_too(self):
        # User decision 2026-11-02: the repair's publish would carry the half-written files as well.
        from memorynet.watch import Watcher
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        source = pathlib.Path(t.name) / 'src'
        (source / 'memorynet').mkdir(parents=True)
        sent = []

        class Fixer:
            can_change_files = True

            def send(self, prompt, project=None, images=None):
                sent.append(prompt)
                return '改好了'

        class Chat:
            members = {'codex': Fixer(), 'claude': object()}
            told = []

            def label(self, m):
                return m

            def on_event(self, kind, data):
                self.told.append(data['text'])

        published = []
        watcher = Watcher(Chat(), state_file=pathlib.Path(t.name) / 'watch.json', source=lambda: source,
                          publish=lambda **kw: published.append(kw) or {'ok': True, 'version': '0.1.9'})
        half = [{'member': 'deepseek', 'label': 'DeepSeek', 'files': ['memorynet/web.py'], 'unfinished': True}]
        with patch.object(release, 'unfinished', return_value=half) as asked:
            result = watcher.repair({'claude': [('tool', '1', '2')]}, {'claude': ['短消息：连不上']})
        self.assertEqual(asked.call_args.kwargs['source'], source)
        self.assertEqual((result['stage'], sent, published), ('unfinished', [], []))
        self.assertTrue(any('改到一半' in t and 'memorynet/web.py' in t for t in Chat.told))

    def test_a_repair_that_fails_midway_leaves_nothing_half_done(self):
        from memorynet.checkpoint import Shadow
        from memorynet.watch import Watcher
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        source = pathlib.Path(t.name) / 'src'
        (source / 'memorynet').mkdir(parents=True)
        (source / 'memorynet' / 'connectors.py').write_text('# before\n', encoding='utf-8')
        if not Shadow(source, store=pathlib.Path(t.name) / 'store').available:
            self.skipTest('这台电脑上没有 git，改动不能退回')

        class Fixer:
            can_change_files = True

            def send(self, prompt, project=None, images=None):
                (pathlib.Path(project) / 'memorynet' / 'connectors.py').write_text('# half\n', encoding='utf-8')
                raise RuntimeError('断开了')

        class Chat:
            members = {'codex': Fixer(), 'claude': object()}
            told = []

            def label(self, m):
                return m

            def on_event(self, kind, data):
                self.told.append(data['text'])

        watcher = Watcher(Chat(), state_file=pathlib.Path(t.name) / 'watch.json', source=lambda: source,
                          publish=lambda **kw: self.fail('不该发布'))
        with patch('memorynet.checkpoint.data_dir', return_value=pathlib.Path(t.name) / 'data'):
            result = watcher.repair({'claude': [('tool', '1', '2')]}, {'claude': ['短消息：连不上']})
        self.assertEqual(result['stage'], 'fixer')
        self.assertEqual((source / 'memorynet' / 'connectors.py').read_text(encoding='utf-8'), '# before\n')
        self.assertTrue(any('已经退回' in t for t in Chat.told))


class UnfinishedChangeTests(unittest.TestCase):
    """User decision 2026-11-02: a change round stopped or failed after changing files holds back every publish until
    it is rolled back or a member finishes it (the user is never asked to judge half-written code)."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        self.home = self.root / 'app'
        self.enterContext(patch.dict(os.environ, MEMORYNET_RUNTIME=str(runtime_dir())))

    def test_a_half_done_change_holds_back_the_publish(self):
        src = fake_source(self.root)
        release.note_unreleased(self.home, source=str(src), member='codex', build_id=1, space_id='one')
        release.note_unfinished(self.home, files={'memorynet/web.py'}, source=str(src), member='deepseek',
                                label='DeepSeek', build_id=2, space_id='one')
        result = release.publish(src, self.home, wait=0)
        self.assertEqual((result['ok'], result['stage']), (False, 'unfinished'))
        self.assertIn('DeepSeek 改到一半停了：memorynet/web.py', result['detail'])
        self.assertFalse((self.home / 'versions').exists())
        self.assertEqual([e['build_id'] for e in release.unreleased(self.home)], [1, 2])  # nothing taken

    def test_once_finished_it_goes_out_with_the_others(self):
        src = fake_source(self.root)
        release.note_unfinished(self.home, files=['memorynet/web.py'], source=str(src), member='deepseek', build_id=2, space_id='one')
        self.assertEqual(release.finish_unfinished(self.home, 2, 'two'), [])  # another space's round of that number
        self.assertEqual(len(release.unfinished(self.home)), 1)
        self.assertEqual([e['build_id'] for e in release.finish_unfinished(self.home, 2, 'one')], [2])
        self.assertEqual(release.unfinished(self.home), [])
        result = release.publish(src, self.home, wait=0)
        self.assertTrue(result['ok'], result)
        self.assertEqual(release.unreleased(self.home), [])

    def test_rolled_back_it_no_longer_holds_anything(self):
        release.note_unfinished(self.home, files=['a.py'], source='s', member='codex', build_id=1, space_id='one')
        release.rolled_back_unreleased(self.home, 1, 'one', source='s', member='codex')
        self.assertEqual(release.unreleased(self.home), [])  # the source is as before that round

    def test_a_publish_never_takes_a_half_done_change_off_the_list(self):
        release.note_unfinished(self.home, files=['a.py'], source='s', member='codex', build_id=1, space_id='one')
        release._published_unreleased(self.home, time.time() + 10)
        self.assertEqual(len(release.unfinished(self.home)), 1)

    def test_only_that_source_is_held_back(self):
        src = fake_source(self.root)
        release.note_unfinished(self.home, files=['a.py'], source=str(self.root / 'another'), member='codex',
                                build_id=1, space_id='one')
        self.assertEqual(release.unfinished(self.home, src), [])
        self.assertTrue(release.publish(src, self.home, wait=0)['ok'])

    def test_a_round_stopped_halfway_meanwhile_is_caught_after_the_wait(self):
        # The check is made again once the publish holds the lock: a round may have stopped during the wait.
        src = fake_source(self.root)
        self.home.mkdir()
        real = release._wait_lock

        def waited(lock, wait):
            release.note_unfinished(self.home, files=['a.py'], source=str(src), member='codex', build_id=1, space_id='one')
            return real(lock, wait)
        with patch.object(release, '_wait_lock', side_effect=waited):
            result = release.publish(src, self.home, wait=0)
        self.assertEqual(result['stage'], 'unfinished')
        self.assertFalse((self.home / 'release.lock').exists())


class UnfinishedRoundTests(unittest.TestCase):
    def _chat(self, members=('codex',), source=None):
        from test_build import Base
        from memorynet.groupchat import GroupChat
        from test_caretaker import FakeModels
        case = Base('setUp')
        case.setUp()
        self.addCleanup(case.doCleanups)
        src = source if source is not None else change_project(case.root)
        chat = GroupChat(case.root / 'container', members={m: case.fake(m) for m in members}, models=FakeModels(),
                         autosave_seconds=3600)
        if source is None:
            chat.start()  # round integration tests retain their workers
        # Finish-only function tests do not need model warmup, chapter indexing or the call worker.
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        chat.release_home = case.root / 'home'
        chat.set_project(src)
        self.events = []
        chat.on_event = lambda k, d: self.events.append((k, d))
        return chat, src

    def half_done(self, chat, src, member='codex', stop=False, name='web.py'):
        def work():
            (src / 'memorynet' / name).write_text('# 改到一半\n', encoding='utf-8')
            if stop:
                chat._cancel(member).set()
                return {}
            raise RuntimeError('断开了')
        outcome = chat._change(member, '改一下', '把窗口改一下', action=work)
        chat._cancel(member).clear()
        return outcome['build']['id']

    def test_a_failed_round_that_changed_files_holds_back_the_publish_button(self):
        chat, src = self._chat()
        build_id = self.half_done(chat, src)
        half = release.unfinished(chat.release_home)
        self.assertEqual([(e['build_id'], e['member'], e['files']) for e in half], [(build_id, 'codex', ['memorynet/web.py'])])
        self.assertEqual(release.unreleased(chat.release_home), half)  # not an ordinary held change
        with patch.object(release, 'publish_apart') as publish:
            with self.assertRaisesRegex(RuntimeError, '改到一半.*memorynet/web.py'):
                chat.publish_held()
        publish.assert_not_called()
        item = chat.unfinished_changes()[0]
        self.assertEqual((item['build_id'], item['label'], item['here']), (build_id, chat.label('codex'), True))
        self.assertTrue(any(k == 'unfinished' and d['items'] for k, d in self.events))

    def test_a_stopped_round_counts_as_half_done_too(self):
        chat, src = self._chat()
        self.half_done(chat, src, stop=True)
        self.assertEqual(len(release.unfinished(chat.release_home)), 1)

    def test_a_failed_round_that_changed_nothing_holds_nothing(self):
        chat, _ = self._chat()
        chat._change('codex', '改一下', '看一下', action=lambda: {'error': RuntimeError('断开了')})
        self.assertEqual(release.unreleased(chat.release_home), [])

    def test_rolling_it_back_lets_the_publish_go(self):
        chat, src = self._chat()
        build_id = self.half_done(chat, src)
        if not chat.unfinished_changes()[0]['rollback']:
            self.skipTest('这台电脑上没有 git，改动不能退回')
        chat.rollback(build_id)
        self.assertEqual((src / 'memorynet' / 'web.py').read_bytes(), (SOURCE / 'memorynet' / 'web.py').read_bytes())  # as before
        self.assertEqual(release.unreleased(chat.release_home), [])
        self.assertEqual(chat.unfinished_changes(), [])

    def test_mixed_with_another_members_changes_only_finishing_is_offered(self):
        chat, src = self._chat()
        build_id = self.half_done(chat, src)
        with chat.net.lock:
            chat.net.db.execute('UPDATE builds SET shared=? WHERE id=?', ('["claude"]', build_id))
        item = chat.unfinished_changes()[0]
        self.assertFalse(item['rollback'])
        self.assertIn('混在一起', item['why'])

    def test_her_own_later_round_on_those_files_does_not_clear_it(self):
        # Found by Codex 2026-11-02: touching one of two half-done files cleared the whole round, the other went out.
        chat, src = self._chat()
        (src / 'memorynet' / 'app2.py').write_text('x = 1\n', encoding='utf-8')

        def work():
            (src / 'memorynet' / 'web.py').write_text('# 改到一半\n', encoding='utf-8')
            (src / 'memorynet' / 'app2.py').write_text('# 改到一半\n', encoding='utf-8')
            raise RuntimeError('断开了')
        build_id = chat._change('codex', '改一下', '改两个文件', action=work)['build']['id']
        chat._change('codex', '改一下', '接着改', action=lambda: (src / 'memorynet' / 'web.py').write_text('# 改好了\n', encoding='utf-8') and {})
        self.assertEqual([e['build_id'] for e in release.unfinished(chat.release_home)], [build_id])
        with patch.object(release, 'publish_apart') as publish:
            with self.assertRaisesRegex(RuntimeError, '改到一半'):
                chat.publish_held()
        publish.assert_not_called()

    def test_no_one_able_to_run_the_tests_is_said_at_once(self):
        chat, src = self._chat(('codex',))
        build_id = self.half_done(chat, src)
        chat.enabled.discard('codex')
        chat.net.record('user', '发布一下')
        with self.assertRaisesRegex(RuntimeError, '能跑测试的成员'):
            chat.resume_unfinished(build_id)


class UnfinishedFinishTests(_SharedReleaseSource, unittest.TestCase):
    """接着做完 (user 2026-11-06, replacing the roadmap step and second-member review): a member who can run tests
    finishes it in a normal change round; when that round goes through, the change no longer holds the publish.
    The publish itself still runs every test."""
    _source_kind = 'project'

    def _chat(self, members=('codex',)):
        self.restore_source()
        return UnfinishedRoundTests._chat(self, members, source=self.source)
    def half_done(self, chat, src, member='codex', stop=False, name='web.py'):
        # This class tests finishing a recorded interruption, not git. Keep the real file edit, _change,
        # database insert and held-change bookkeeping; only the two git snapshots / diff are boundary inputs.
        # UnfinishedRoundTests retains the real checkpoint integration.
        with patch('memorynet.changes.Shadow') as factory:
            shadow = factory.return_value
            shadow.available, shadow.skipped, shadow.unsaved = True, [], []
            shadow.snapshot.side_effect = ['before', 'after']
            shadow.changes.return_value = {'added': [], 'deleted': [], 'modified': [f'memorynet/{name}']}
            return UnfinishedRoundTests.half_done(self, chat, src, member, stop, name)

    def click(self, members=('codex', 'claude')):
        chat, src = self._chat(members)
        build_id = self.half_done(chat, src)
        self.user_id = chat.net.record('user', '接着做完')
        with patch.object(chat, '_offer_build') as offer:
            answer = chat.resume_unfinished(build_id)
        return chat, src, build_id, answer, offer

    def test_one_click_starts_one_normal_round_and_nothing_else(self):
        chat, _, build_id, answer, offer = self.click()
        self.assertEqual(answer, {'ok': True, 'member': 'codex', 'label': chat.label('codex')})  # who started it
        member, what, text = offer.call_args.args[:3]
        self.assertEqual(member, 'codex')
        self.assertIn('memorynet/web.py', text)
        self.assertIn('运行相关测试', text)
        for word in ('路线图', '条目', '审核'):
            self.assertNotIn(word, text)
        job = offer.call_args.kwargs['job']
        self.assertEqual(job['unfinished'], build_id)
        self.assertTrue(chat.unfinished_changes()[0]['resuming'])
        self.assertFalse(chat.unfinished_changes()[0]['rollback'])  # not undone under the one finishing it
        with self.assertRaisesRegex(RuntimeError, '不用再点'):
            chat.resume_unfinished(build_id)
        self.assertEqual(offer.call_count, 1)
        self.assertEqual(len(release.unfinished(chat.release_home)), 1)  # still held until her round goes through

    def test_the_click_is_the_go_ahead_no_second_card(self):
        chat, _, _, _, _ = self.click()
        job = chat.assignment_jobs[0]
        with patch.object(chat, 'starts_directly', return_value=False), patch('memorynet.groupchat.threading.Thread') as thread:
            chat._offer_build('codex', '收尾', '检查', self.user_id, job=job)
        thread.return_value.start.assert_called_once()
        self.assertEqual(chat.build_requests, {})

    def run_round(self, chat, offer, outcome):
        """Her change round, with the member's own work stood in for by outcome."""
        args = offer.call_args.args
        base = {'prompt_chars': 0, 'sent_chars': 0, 'fetches': 0, 'seconds': 0.0}
        with patch.object(chat, '_build', return_value=dict(base, **outcome)), patch.object(chat, '_wind_down'):
            chat.continue_build(args[0], args[2], args[1], args[3], args[4] if len(args) > 4 else None,
                                job=offer.call_args.kwargs['job'])

    def test_a_round_that_goes_through_releases_the_original(self):
        chat, _, build_id, _, offer = self.click()
        self.run_round(chat, offer, {'reply': '做完了，测试通过', 'build': {'id': 99, 'changes': {}}})
        self.assertEqual(release.unfinished(chat.release_home), [])
        self.assertIn(build_id, [e['build_id'] for e in release.unreleased(chat.release_home)])  # an ordinary held change
        self.assertEqual(chat.unfinished_changes(), [])
        self.assertFalse(chat.assignment_jobs)
        self.assertTrue(any('发布不再被它挡着' in d.get('text', '') for k, d in self.events if k == 'notice'))

    def test_a_failed_stopped_or_unmerged_round_keeps_holding_and_can_be_clicked_again(self):
        for outcome in ({'error': RuntimeError('断开了')}, {'reply': '一半', 'unmerged_files': ['memorynet/web.py']},
                        {'reply': '记录失败', 'build': {'id': 99, 'changes': {}, 'problem': '改动后的记录失败'}}):
            with self.subTest(outcome=str(outcome)[:30]):
                chat, _, build_id, _, offer = self.click()
                self.run_round(chat, offer, outcome)
                self.assertEqual([e['build_id'] for e in release.unfinished(chat.release_home)], [build_id])
                self.assertFalse(chat.unfinished_changes()[0]['resuming'])
                with patch.object(chat, '_offer_build') as again:
                    chat.resume_unfinished(build_id)
                again.assert_called_once()
        chat, _, build_id, _, offer = self.click()
        offer.call_args.kwargs['job']['stopped'].set()
        chat.stop_round()
        self.assertEqual([e['build_id'] for e in release.unfinished(chat.release_home)], [build_id])

    def test_a_record_of_another_space_is_never_released(self):
        chat, src, build_id, _, offer = self.click()
        release.note_unfinished(chat.release_home, files=['memorynet/web.py'], source=str(src),
                                member='codex', build_id=build_id, space_id='elsewhere')
        self.run_round(chat, offer, {'reply': '做完了', 'build': {'id': 99, 'changes': {}}})
        self.assertEqual([e['space_id'] for e in release.unfinished(chat.release_home)], ['elsewhere'])

    def test_one_member_alone_can_finish_it_no_reviewer_needed(self):
        chat, _, build_id, answer, offer = self.click(('codex',))
        self.assertEqual(answer['member'], 'codex')
        self.run_round(chat, offer, {'reply': '做完了', 'build': {'id': 99, 'changes': {}}})
        self.assertEqual(release.unfinished(chat.release_home), [])

    def test_rollback_cancels_the_queued_finisher(self):
        chat, _, build_id, _, offer = self.click()
        job = offer.call_args.kwargs['job']
        chat.net.db.execute('UPDATE builds SET git=1, before="before", after="after" WHERE id=?', (build_id,))
        job['done'].set()  # rollback is offered only while nobody is on it
        chat.assignment_jobs.clear()
        with patch('memorynet.changes.Shadow') as shadow:
            shadow.return_value.rollback.return_value = {}
            chat.rollback(build_id)
        self.assertEqual(release.unfinished(chat.release_home), [])
        with patch.object(chat, '_round') as run:
            chat.continue_build('codex', '接着做完', '收尾', self.user_id, job=dict(job, done=threading.Event()))
        run.assert_not_called()


class VersionNoteTests(_SharedReleaseSource, unittest.TestCase):
    _source_kind = 'project'


    def test_members_are_told_the_running_version_when_run_from_a_published_copy(self):
        # Found 2026-10-28: the note compared the project with release.SOURCE, which in a published copy is the
        # installed version folder, so the development folder never matched and members could not tell the version.
        from test_build import Base
        from memorynet.groupchat import GroupChat
        from memorynet.version import VERSION
        from test_caretaker import FakeModels
        case = Base('setUp')
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.restore_source()
        src = self.source
        home = case.root / 'home'
        home.mkdir()
        release.write_state(home, {'current': VERSION, 'pending': '9.9.9', 'history': [{'version': '9.9.9'}]})
        (home / 'launch.log').write_text('10-28 15:00 打开 0.1.66\n', encoding='utf-8')
        chat = GroupChat(case.root / 'container', members={'codex': case.fake('codex')}, models=FakeModels(), autosave_seconds=3600)  # project_note needs no background workers
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        chat.release_home = home
        chat.set_project(src)
        with patch.object(release, 'SOURCE', case.root / 'versions' / '0.1.66'):
            note = chat.project_note()
        self.assertIn(f'Leswi 现在跑的是 {VERSION}', note)  # in her own voice since 2026-10-31
        self.assertIn('9.9.9 已准备好', note)
        self.assertIn('打开 0.1.66', note)
        other = case.root / 'other'
        other.mkdir()
        chat.set_project(other)
        self.assertNotIn('Leswi 现在跑的是', chat.project_note())




class ReleaseLockIdentityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='leswi-lock-test-')
        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)
        self.home = self.root / 'home'
        self.home.mkdir()
        self.lock = self.home / 'release.lock'

    def test_lock_records_pid_and_exact_os_start_time(self):
        self.assertTrue(release._take_lock(self.lock))
        self.assertEqual(json.loads(self.lock.read_text()), release._process_identity(os.getpid()))
        self.assertTrue(release.publishing(self.home))
        release._drop_lock(self.lock)
        self.assertFalse(self.lock.exists())

    def test_reused_pid_does_not_keep_dead_identity_or_delete_new_owners_lock(self):
        identity = release._process_identity(os.getpid())
        wrong = dict(identity, started=identity['started'] - 1 if os.name == 'nt' else 'other-boot:1')
        self.lock.write_text(json.dumps(wrong), encoding='utf-8')
        staging = self.home / 'release-abandoned'
        staging.mkdir()
        self.assertFalse(release.publishing(self.home))
        self.assertTrue(release._take_lock(self.lock))
        self.assertFalse(staging.exists())
        self.lock.write_text(json.dumps(wrong), encoding='utf-8')
        release._drop_lock(self.lock)
        self.assertEqual(json.loads(self.lock.read_text()), wrong)

    def test_confirmed_exited_identity_is_reclaimed_without_waiting_for_age(self):
        proc = subprocess.Popen([sys.executable, '-B', '-c', 'import time; time.sleep(60)'])
        try:
            identity = release._process_identity(proc.pid)
        finally:
            proc.kill()
            proc.wait(timeout=10)
        self.lock.write_text(json.dumps(identity), encoding='utf-8')
        staging = self.home / 'release-abandoned'
        staging.mkdir()
        self.assertFalse(release.publishing(self.home))
        self.assertTrue(release._take_lock(self.lock))
        self.assertFalse(staging.exists())
        release._drop_lock(self.lock)

    def test_unknown_or_unqueryable_owners_are_not_reclaimed_at_any_age(self):
        staging = self.home / 'release-keep'
        staging.mkdir()
        bad_stamp = json.dumps({'pid': os.getpid(), 'started': 'garbled'})
        for body in ('', 'broken', '{}', '{"pid":0,"started":1}', bad_stamp):
            with self.subTest(body=body):
                self.lock.write_text(body, encoding='utf-8')
                os.utime(self.lock, (0, 0))
                self.assertTrue(release.publishing(self.home))
                self.assertFalse(release._take_lock(self.lock))
                self.assertTrue(staging.is_dir())
        self.lock.write_text(json.dumps(release._process_identity(os.getpid())), encoding='utf-8')
        with patch.object(release, '_process_identity', side_effect=PermissionError('denied')):
            self.assertTrue(release.publishing(self.home))
            self.assertFalse(release._take_lock(self.lock))
        self.assertTrue(staging.is_dir())

    def test_old_pid_only_live_lock_is_protected_without_age_limit(self):
        self.lock.write_text(str(os.getpid()), encoding='utf-8')
        os.utime(self.lock, (0, 0))
        self.assertFalse(release._take_lock(self.lock))
        self.assertTrue(release.publishing(self.home))

    def test_staging_creation_failure_releases_owned_lock(self):
        source = fake_source(self.root)
        with patch.object(release.tempfile, 'mkdtemp', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(OSError, 'disk full'):
                release.publish(source, self.home, run_tests=False, exam=False, wait=0)
        self.assertFalse(self.lock.exists())

    def test_unreleased_lock_timeout_never_enters_unprotected_writer(self):
        from memorynet import testjobs
        with (self.home / release.UNRELEASED_LOCK).open('a+b') as stream:
            testjobs._lock(stream, False)
            with self.assertRaises(TimeoutError):
                with release._unreleased_file_lock(self.home, wait=0):
                    self.fail('entered writer while another descriptor still owns the lock')

    def test_live_queued_publisher_over_one_hour_keeps_lock_and_staging(self):
        from memorynet import testjobs
        source = fake_source(self.root)
        (source / 'tests/test_tiny.py').rename(source / 'tests/test_memorynet.py')
        queue = self.root / 'queue'
        output = self.root / 'publisher.log'
        result_file = self.root / 'result.json'
        code = """
import json, pathlib, sys
from memorynet import release, testjobs
source, home, queue, result = map(pathlib.Path, sys.argv[1:])
testjobs.queue_root = lambda: queue
value = release.publish(source, home, exam=False, wait=0)
result.write_text(json.dumps(value), encoding='utf-8')
"""
        proc = None
        try:
            with output.open('wb') as log, testjobs.full_slot(root=queue, write=lambda text: None):
                # Inside the full suite every child inherits the "already admitted" mark (testjobs._SLOT_ENV), and an
                # admitted publisher skips the queue on purpose. This publisher stands for one started from outside,
                # so it must not carry the mark (found 2026-11-12: it never queued in a full suite, only when alone).
                env = {k: v for k, v in os.environ.items() if k != testjobs._SLOT_ENV}
                proc = subprocess.Popen([sys.executable, '-B', '-c', code, str(source), str(self.home),
                                         str(queue), str(result_file)], stdout=log, stderr=subprocess.STDOUT, env=env)
                deadline = time.monotonic() + 30
                queued = False
                while time.monotonic() < deadline and proc.poll() is None:
                    try:
                        status = json.loads((self.home / 'test-queue.json').read_text(encoding='utf-8'))
                        queued = str(status.get('text', '')).startswith('全套排队：')
                    except (OSError, ValueError):
                        pass
                    if queued:
                        break
                    time.sleep(0.05)
                self.assertTrue(queued, output.read_text(encoding='utf-8', errors='replace'))
                identity = json.loads(self.lock.read_text(encoding='utf-8'))
                self.assertEqual(identity, release._process_identity(proc.pid))
                candidates = list(self.home.glob('release-*/src/memorynet/version.py'))
                self.assertEqual(len(candidates), 1)
                before = candidates[0].read_bytes()
                old = time.time() - 3601
                os.utime(self.lock, (old, old))
                second = release.publish(source, self.home, run_tests=False, exam=False, wait=0)
                self.assertEqual(second.get('stage'), 'lock', second)
                self.assertEqual(json.loads(self.lock.read_text()), identity)
                self.assertEqual(candidates[0].read_bytes(), before)
                self.assertTrue(release.publishing(self.home))
            self.assertEqual(proc.wait(timeout=60), 0, output.read_text(encoding='utf-8', errors='replace'))
            result = json.loads(result_file.read_text(encoding='utf-8'))
            self.assertTrue(result['ok'], result)
            self.assertFalse(self.lock.exists())
        finally:
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)


    def test_os_guard_prevents_racing_stale_cleanup(self):
        identity = release._process_identity(os.getpid())
        stale = dict(identity, started=identity['started'] - 1 if os.name == 'nt' else 'previous-boot:1')
        self.lock.write_text(json.dumps(stale), encoding='utf-8')
        staging = self.home / 'release-keep'
        staging.mkdir()
        code = 'import pathlib,sys; from memorynet import release; sys.exit(1 if release._take_lock(pathlib.Path(sys.argv[1])) else 0)'
        with release._release_guard(self.lock) as guarded:
            self.assertTrue(guarded)
            result = subprocess.run([sys.executable, '-B', '-c', code, str(self.lock)],
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(staging.exists())
            self.assertEqual(json.loads(self.lock.read_text()), stale)
        self.assertTrue(release._take_lock(self.lock))
        self.assertFalse(staging.exists())
        release._drop_lock(self.lock)

    def test_restart_wait_timeout_does_not_treat_live_owner_as_exited(self):
        launcher = self.home / 'launcher.py'
        launcher.write_text('from pathlib import Path; Path(__file__).with_name("ran").touch()', encoding='utf-8')
        target = subprocess.Popen([sys.executable, '-B', '-c', 'import time; time.sleep(60)'])
        helper = None
        try:
            with patch.object(release, 'RESTART_WAIT', 0.05):
                helper = release.restart_after(target.pid, self.home, python=sys.executable)
            self.assertNotEqual(helper.wait(timeout=15), 0)
            self.assertIsNone(target.poll())
            self.assertFalse((self.home / 'ran').exists())
        finally:
            if helper is not None and helper.poll() is None:
                helper.kill()
                helper.wait(timeout=10)
            target.kill()
            target.wait(timeout=10)

    def test_restart_uses_original_identity_not_a_reused_pid(self):
        launcher = self.home / 'launcher.py'
        launcher.write_text('from pathlib import Path; Path(__file__).with_name("ran").touch()', encoding='utf-8')
        identity = release._process_identity(os.getpid())
        wrong = dict(identity, started=identity['started'] - 1 if os.name == 'nt' else 'previous-boot:1')
        with patch.object(release, '_process_identity', return_value=wrong):
            helper = release.restart_after(os.getpid(), self.home, python=sys.executable)
        try:
            self.assertEqual(helper.wait(timeout=15), 0)
            self.assertTrue((self.home / 'ran').exists())
        finally:
            if helper.poll() is None:
                helper.kill()
                helper.wait(timeout=10)


if __name__ == '__main__':
    unittest.main()
