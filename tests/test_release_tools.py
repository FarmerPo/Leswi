"""Auxiliary tools must survive candidate copying and invalidate stale verification."""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from memorynet import release, testimpact, testproof, testrun

SOURCE = pathlib.Path(__file__).resolve().parents[1]


class CandidateToolsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='release-tools-')
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.source = self.root / 'source'
        for part in ('memorynet', 'tests', 'tools'):
            (self.source / part).mkdir(parents=True)
        (self.source / 'memorynet' / '__init__.py').write_text('', encoding='utf-8')
        (self.source / 'memorynet' / 'version.py').write_text("VERSION = '0.0.0'\n", encoding='utf-8')
        self.script = self.source / 'tools' / 'start_blank_leswi.py'
        self.script.write_text('# original\n', encoding='utf-8')
        self.work = self.root / 'candidate'

    def test_publish_copy_preserves_tools_bytes_and_ignores_bytecode(self):
        batch = self.source / 'tools' / 'Start_Blank_Leswi.cmd'
        batch.write_bytes(b'@echo off\r\n')
        cache = self.source / 'tools' / '__pycache__'
        cache.mkdir()
        (cache / 'ignored.pyc').write_bytes(b'cache')
        _, digest = release._steady_copy(self.source, self.work)
        self.assertIsNotNone(digest)
        self.assertEqual(digest, release._digest(self.source))
        for path in (self.script, batch):
            self.assertEqual((self.work / path.relative_to(self.source)).read_bytes(), path.read_bytes())
        self.assertFalse((self.work / 'tools' / '__pycache__').exists())

    def test_tool_edit_addition_and_removal_change_digest_and_manifest(self):
        digest = release._digest(self.source)
        manifest = testimpact.manifest(self.source)
        stamp = self.script.stat()
        self.script.write_text('# modified\n', encoding='utf-8')
        os.utime(self.script, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertNotEqual(digest, release._digest(self.source))
        self.assertNotEqual(manifest, testimpact.manifest(self.source))
        self.script.write_text('# original\n', encoding='utf-8')
        self.assertEqual(digest, release._digest(self.source))
        self.assertEqual(manifest, testimpact.manifest(self.source))
        extra = self.script.with_name('extra.txt')
        extra.write_text('new', encoding='utf-8')
        self.assertNotEqual(digest, release._digest(self.source))
        self.assertNotEqual(manifest, testimpact.manifest(self.source))
        extra.unlink()
        self.assertEqual(digest, release._digest(self.source))
        self.assertEqual(manifest, testimpact.manifest(self.source))
        self.script.unlink()
        self.assertNotEqual(digest, release._digest(self.source))
        self.assertNotEqual(manifest, testimpact.manifest(self.source))

    def test_tool_timestamp_is_included_in_settling(self):
        before = release._latest_change(self.source)
        os.utime(self.script, (before + 10, before + 10))
        self.assertEqual(release._latest_change(self.source), before + 10)

    def test_tool_changing_mid_copy_is_retried(self):
        original = shutil.copytree
        copies = []

        def copy(source, target, *args, **kwargs):
            result = original(source, target, *args, **kwargs)
            if pathlib.Path(source) == self.source / 'tools':
                copies.append(target)
                if len(copies) == 1:
                    self.script.write_text('# changed during copy\n', encoding='utf-8')
            return result

        with patch.object(release.shutil, 'copytree', side_effect=copy):
            _, digest = release._steady_copy(self.source, self.work)
        self.assertEqual(len(copies), 2)
        self.assertIsNotNone(digest)
        self.assertEqual(digest, release._digest(self.source))
        self.assertEqual((self.work / 'tools' / self.script.name).read_bytes(), self.script.read_bytes())

    def test_tools_that_never_hold_still_do_not_get_a_candidate_digest(self):
        original = shutil.copytree
        copies = []

        def copy(source, target, *args, **kwargs):
            result = original(source, target, *args, **kwargs)
            if pathlib.Path(source) == self.source / 'tools':
                copies.append(target)
                self.script.write_text(f'# change {len(copies)}\n', encoding='utf-8')
            return result

        with patch.object(release.shutil, 'copytree', side_effect=copy):
            _, digest = release._steady_copy(self.source, self.work)
        self.assertIsNone(digest)
        self.assertEqual(len(copies), release.COPY_TRIES)

    def test_verified_candidate_has_tools_before_child_process_starts(self):
        def run(command, *, cwd, env):
            candidate = pathlib.Path(cwd)
            self.assertEqual((candidate / 'tools' / self.script.name).read_bytes(), self.script.read_bytes())
            self.assertIn("VERSION = '0.1.999'", (candidate / 'memorynet' / 'version.py').read_text(encoding='utf-8'))
            self.assertIn('--checked-copy', command)
            self.assertEqual(env['PYTHONDONTWRITEBYTECODE'], '1')
            self.assertEqual(testimpact.manifest(candidate)['tools/' + self.script.name],
                             testimpact.manifest(self.source)['tools/' + self.script.name])
            return subprocess.CompletedProcess(command, 17)

        with patch.object(release, 'next_version', return_value='0.1.999'), \
                patch.object(testrun.subprocess, 'run', side_effect=run) as child:
            status = testrun.main(['--verified', '--source', str(self.source),
                                   '--candidate-home', str(self.root / 'home')])
        self.assertEqual(status, 17)
        child.assert_called_once()

    def test_tiny_fixture_without_tools_still_copies_and_verifies(self):
        self.script.unlink()
        (self.source / 'tools').rmdir()
        _, digest = release._steady_copy(self.source, self.work)
        self.assertEqual(digest, release._digest(self.source))
        self.assertTrue(testimpact.manifest(self.work))
        with patch.object(release, 'next_version', return_value='0.1.999'), \
                patch.object(testrun.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as child:
            self.assertEqual(testrun.main(['--verified', '--source', str(self.source),
                                          '--candidate-home', str(self.root / 'home')]), 0)
        child.assert_called_once()

    def test_linked_tools_root_cannot_mint_a_manifest(self):
        original = pathlib.Path.is_symlink
        with patch.object(pathlib.Path, 'is_symlink', lambda path: path == self.source / 'tools' or original(path)):
            with self.assertRaisesRegex(ValueError, '链接'):
                testimpact.manifest(self.source)

    def test_tool_change_conservatively_selects_all_test_groups(self):
        before = testimpact.manifest(self.source)
        self.script.write_text('# changed\n', encoding='utf-8')
        groups = [['tests.test_blank_launcher'], ['tests.test_yard_page']]
        selected, plan = testimpact.select(before, testimpact.manifest(self.source), groups)
        self.assertEqual(selected, groups)
        self.assertEqual(plan['scope'], 'full')
        self.assertIn('tools/' + self.script.name, plan['changed'])

    def test_original_blank_launcher_tests_run_inside_publish_copy(self):
        # Execute the unchanged regression that previously failed at import in the publish snapshot.
        (self.source / 'memorynet' / 'web.py').touch()
        for name in ('start_blank_leswi.py', 'Start_Blank_Leswi.cmd', 'Start_Blank_Leswi_First_Screen.cmd'):
            shutil.copyfile(SOURCE / 'tools' / name, self.source / 'tools' / name)
        shutil.copyfile(SOURCE / 'tests' / 'test_blank_launcher.py', self.source / 'tests' / 'test_blank_launcher.py')
        _, digest = release._steady_copy(self.source, self.work)
        self.assertIsNotNone(digest)
        env = testproof.environment()
        # Contain the original launcher's temporary fixtures within this test's disposable directory.
        local_temp = self.root / 'temp'
        local_temp.mkdir()
        env.update(TEMP=str(local_temp), TMP=str(local_temp), TMPDIR=str(local_temp))
        result = subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests',
                                 '-p', 'test_blank_launcher.py', '-v'], cwd=self.work, env=env,
                                capture_output=True, text=True, encoding='utf-8', timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex(result.stderr, r'Ran [1-9][0-9]* tests')
        self.assertNotIn('skipped=', result.stderr)
        self.assertIn('OK', result.stderr)


if __name__ == '__main__':
    unittest.main()
