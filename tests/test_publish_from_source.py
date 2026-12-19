"""Recovery publishes must use source code without weakening the normal release gate."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1]
SCRIPT = SOURCE / 'tools' / 'publish_from_source.py'
spec = importlib.util.spec_from_file_location('source_publish_entry', SCRIPT)
entry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)


class SourcePublishTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='source-publish-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / '开发 source'
        self.home = self.root / '安装 app'
        self.old = self.home / 'versions' / '0.1.204'
        (self.old / 'memorynet').mkdir(parents=True)
        (self.old / 'memorynet' / '__init__.py').write_text('', encoding='utf-8')
        (self.old / 'memorynet' / 'release.py').write_text(
            "raise RuntimeError('installed publisher must not be imported')\n", encoding='utf-8')
        self.state = {'current': '0.1.204', 'history': [{'version': '0.1.204'}]}
        (self.home / 'current.json').write_text(json.dumps(self.state), encoding='utf-8')
        self.local = self.root / 'local'
        self.runtime = self.root / 'empty-runtime'
        self.runtime.mkdir()
        self.tempdir = self.root / 'temp'
        self.tempdir.mkdir()
        self.env = dict(os.environ, LOCALAPPDATA=str(self.local), MEMORYNET_RUNTIME=str(self.runtime),
                        TEMP=str(self.tempdir), TMP=str(self.tempdir), TMPDIR=str(self.tempdir),
                        PYTHONPATH=str(self.old), PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1',
                        PYTHONIOENCODING='utf-8')

    def make_source(self, include_tests=True):
        package = self.source / 'memorynet'
        package.mkdir(parents=True)
        # Real publishing, copying, lock, checked-copy discovery and original launcher regressions.
        # Only the app's unrelated GUI/dependency imports are represented by empty smoke modules.
        for name in ('release.py', 'paths.py', 'testproof.py', 'testimpact.py', 'testjobs.py', 'testrun.py'):
            shutil.copyfile(SOURCE / 'memorynet' / name, package / name)
        for name in ('__init__.py', 'app.py', 'groupchat.py', 'web.py'):
            (package / name).write_text('', encoding='utf-8')
        (package / 'version.py').write_text("VERSION = '0.1.204'\n", encoding='utf-8')
        tools = self.source / 'tools'
        tools.mkdir()
        for name in ('publish_from_source.py', 'start_blank_leswi.py', 'Start_Blank_Leswi.cmd',
                     'Start_Blank_Leswi_First_Screen.cmd'):
            shutil.copyfile(SOURCE / 'tools' / name, tools / name)
        if include_tests:
            tests = self.source / 'tests'
            tests.mkdir()
            (tests / '__init__.py').write_text('', encoding='utf-8')
            shutil.copyfile(SOURCE / 'tests' / 'test_blank_launcher.py', tests / 'test_blank_launcher.py')
        self.age_source()

    def age_source(self):
        # Keep the real cooldown, but fixtures have already been quiet longer than it requires.
        for path in self.source.rglob('*'):
            if path.is_file():
                stamp = time.time() - 3600
                os.utime(path, (stamp, stamp))

    def run_entry(self, *args, script=None):
        return subprocess.run([sys.executable, '-I', '-B', str(script or self.source / 'tools' / SCRIPT.name),
                               '--home', str(self.home), *args],
                              cwd=self.old, env=self.env, capture_output=True, text=True,
                              encoding='utf-8', timeout=90)

    def read_result(self, process):
        lines = [line for line in process.stdout.splitlines() if line.startswith('{')]
        self.assertTrue(lines, process.stdout + process.stderr)
        return json.loads(lines[-1])

    def test_default_and_explicit_check_do_not_write_even_from_installed_cwd(self):
        self.make_source()
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        for args in ((), ('--check',)):
            run = self.run_entry(*args)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn(str(self.source / 'memorynet' / 'release.py'), run.stdout)
            self.assertIn('没有运行测试', run.stdout)
        after = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(before, after)
        self.assertFalse(self.local.exists())
        self.assertFalse((self.home / 'publish-reports').exists())

    def test_check_of_actual_development_entry_selects_its_sibling_source(self):
        # This checks the actual checkout, not just the miniature source above.
        run = self.run_entry('--check', script=SCRIPT)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn(str(SOURCE / 'memorynet' / 'release.py'), run.stdout)
        self.assertEqual(json.loads((self.home / 'current.json').read_text(encoding='utf-8')), self.state)
        self.assertFalse((self.home / 'publish-reports').exists())

    def test_publish_uses_original_detached_flow_and_original_launcher_tests(self):
        self.make_source()
        self.env['PYTHONSAFEPATH'] = '1'
        original = (self.old / 'memorynet' / 'release.py').read_bytes()
        run = self.run_entry('--publish')
        result = self.read_result(run)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['version'], '0.1.205')
        self.assertTrue(result['tests']['ran'])
        self.assertGreaterEqual(result['tests']['count'], 16)
        self.assertEqual(result['tests']['summary'], 'OK')
        state = json.loads((self.home / 'current.json').read_text(encoding='utf-8'))
        self.assertEqual((state['current'], state['pending']), ('0.1.204', '0.1.205'))
        self.assertEqual((self.old / 'memorynet' / 'release.py').read_bytes(), original)
        self.assertTrue((self.home / 'versions' / '0.1.205' / 'manifest.json').is_file())
        self.assertFalse((self.home / 'release.lock').exists())

    def test_live_publish_lock_is_not_bypassed(self):
        self.make_source()
        lock = self.home / 'release.lock'
        lock.write_text(str(os.getpid()), encoding='utf-8')
        run = self.run_entry('--publish')
        result = self.read_result(run)
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        self.assertEqual((result['ok'], result['stage']), (False, 'lock'))
        self.assertEqual(lock.read_text(encoding='utf-8'), str(os.getpid()))
        self.assertFalse((self.home / 'versions' / '0.1.205').exists())
        self.assertEqual(json.loads((self.home / 'current.json').read_text(encoding='utf-8')), self.state)

    def test_failing_tests_still_block_first_release(self):
        self.make_source()
        (self.source / 'tests' / 'test_failure.py').write_text(
            'import unittest\nclass C(unittest.TestCase):\n'
            '    def test_failure(self): self.fail("recovery gate must refuse")\n', encoding='utf-8')
        self.age_source()
        run = self.run_entry('--publish')
        result = self.read_result(run)
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        self.assertEqual((result['ok'], result['stage']), (False, 'tests'))
        self.assertIn('recovery gate must refuse', (self.home / 'last-test-output.txt').read_text(encoding='utf-8'))
        self.assertFalse((self.home / 'versions' / '0.1.205').exists())
        self.assertEqual(json.loads((self.home / 'current.json').read_text(encoding='utf-8')), self.state)
        self.assertFalse((self.home / 'release.lock').exists())

    def test_missing_tests_blocks_source_entry_without_version_or_pending(self):
        self.make_source(include_tests=False)
        run = self.run_entry('--publish')
        result = self.read_result(run)
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        self.assertEqual((result['ok'], result['stage']), (False, 'tests'))
        self.assertIn('缺少 tests 测试目录', result['detail'])
        self.assertFalse((self.home / 'versions' / '0.1.205').exists())
        self.assertEqual(json.loads((self.home / 'current.json').read_text(encoding='utf-8')), self.state)
        self.assertNotIn('pending', result)
        self.assertFalse((self.home / 'release.lock').exists())

    def test_candidate_missing_tests_is_rejected_even_before_same_digest_skip(self):
        from memorynet import release
        self.make_source()
        self.state['history'][0]['digest'] = release._digest(self.source)
        (self.home / 'current.json').write_text(json.dumps(self.state), encoding='utf-8')
        original = release._steady_copy

        def lose_tests(source, work):
            copied, digest = original(source, work)
            shutil.rmtree(work / 'tests')
            return copied, digest

        with patch.object(release, '_steady_copy', side_effect=lose_tests), \
                patch.object(release, 'sync_runtime', return_value=(self.runtime, 0)), \
                patch.object(release, '_checked_tests') as tests, \
                patch.object(release.subprocess, 'run') as smoke:
            result = release.publish(self.source, self.home, wait=0)
        self.assertEqual((result['ok'], result['stage']), (False, 'tests'))
        self.assertIn('缺少 tests 测试目录', result['detail'])
        self.assertTrue((self.source / 'tests').is_dir())
        self.assertFalse((self.home / 'versions' / '0.1.205').exists())
        self.assertEqual(json.loads((self.home / 'current.json').read_text(encoding='utf-8')), self.state)
        self.assertFalse((self.home / 'release.lock').exists())
        tests.assert_not_called()
        smoke.assert_not_called()

    def test_unfinished_changes_still_block_first_release(self):
        from memorynet import release
        self.make_source()
        release.note_unfinished(self.home, files=['memorynet/example.py'], build_id=42,
                                source=str(self.source), member='gpt', space_id='work')
        run = self.run_entry('--publish')
        result = self.read_result(run)
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        self.assertEqual((result['ok'], result['stage']), (False, 'unfinished'))
        self.assertFalse((self.home / 'versions' / '0.1.205').exists())

    def test_modes_conflict_and_negative_wait_cannot_launch(self):
        for args in (['--check', '--publish'], ['--publish', '--wait', '-1']):
            with self.subTest(args=args), patch.object(entry.subprocess, 'call') as call:
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                    entry.main(args)
                self.assertEqual(error.exception.code, 2)
                call.assert_not_called()

    def test_command_is_isolated_and_propagates_child_failure(self):
        with patch.object(entry.subprocess, 'call', return_value=7) as call:
            self.assertEqual(entry.main(['--check', '--home', str(self.home)]), 7)
        command = call.call_args.args[0]
        self.assertEqual(command[:4], [sys.executable, '-I', '-B', '-c'])
        self.assertEqual(command[5:], [str(SOURCE), str(self.home), 'check', '0'])
        self.assertEqual(call.call_args.kwargs['cwd'], SOURCE)


if __name__ == '__main__':
    unittest.main()
