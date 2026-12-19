"""Full-suite reuse must fail closed, including corrupt records and incomplete execution."""
import copy
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from memorynet import testimpact, testproof, testjobs, testrun, release


class ProofTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='proof-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.report = {'scope': 'full', 'ok': True, 'discovered': ['test_sample.C.a', 'test_sample.C.b'],
                       'groups': [['tests.test_sample']], 'attempts': [
                           {'names': ['tests.test_sample'], 'ok': False, 'retry': False, 'counts': {'ran': 2},
                            'detail': {'ids': ['tests.test_sample.C.a', 'tests.test_sample.C.b'], 'skipped': []},
                            'output': 'first failure retained'},
                           {'names': ['tests.test_sample'], 'ok': True, 'retry': True, 'counts': {'ran': 2, 'skipped': 1},
                            'detail': {'ids': ['tests.test_sample.C.a', 'tests.test_sample.C.b'],
                                       'skipped': [['tests.test_sample.C.b', 'existing skip']]}, 'output': 'retry'}]}
        self.identity = {'schema': testproof.SCHEMA, 'source': {'memorynet/a.py': 'abc'}, 'python': '3.15', 'env': {}}

    def save(self):
        return testproof.save(self.root, self.identity, self.report, 'original full output, including retries')

    def test_atomic_retries_sharing_conflicts_without_exposing_partial_json(self):
        path = self.root / 'members' / '123.json'
        testproof.atomic(path, {'busy': True})
        original = os.replace
        attempts = []
        def replace(source, target):
            attempts.append(source)
            if len(attempts) < 3:
                self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'busy': True})
                raise PermissionError('reader denies replacement')
            return original(source, target)
        with patch.object(testproof.os, 'replace', side_effect=replace), patch.object(testproof.time, 'sleep'):
            testproof.atomic(path, {'busy': False, '说明': '写完了'})
        self.assertEqual(len(attempts), 3)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'busy': False, '说明': '写完了'})
        self.assertEqual(list(path.parent.glob('*.tmp')), [])

    def test_atomic_persistent_permissions_are_bounded_and_other_errors_are_not_retried(self):
        path = self.root / 'record.json'
        testproof.atomic(path, {'old': True})
        for error, attempts in ((PermissionError('persistent'), 51), (OSError('disk failure'), 1)):
            with self.subTest(error=type(error).__name__), \
                    patch.object(testproof.os, 'replace', side_effect=error) as replace, \
                    patch.object(testproof.time, 'sleep'), self.assertRaises(type(error)):
                testproof.atomic(path, {'new': True})
            self.assertEqual(replace.call_count, attempts)
            self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'old': True})
            self.assertEqual(list(self.root.glob('*.tmp')), [])

    @unittest.skipUnless(os.name == 'nt', 'Windows 文件共享冲突')
    def test_atomic_survives_a_real_windows_reader_handle(self):
        path = self.root / 'record.json'
        testproof.atomic(path, {'old': True})
        reader = path.open('rb')
        self.addCleanup(reader.close)
        # The first actual replacement hits Windows sharing rules. Release only when retrying.
        with patch.object(testproof.time, 'sleep', side_effect=lambda _: reader.close()) as sleep:
            testproof.atomic(path, {'new': True})
        self.assertGreater(sleep.call_count, 0)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'new': True})

    def test_round_trip_retains_original_skip_retry_and_failure(self):
        self.assertTrue(self.save())
        value = testproof.load(self.root, self.identity)
        self.assertEqual(value['report'], self.report)
        self.assertIn('first failure', value['report']['attempts'][0]['output'])
        self.assertEqual(value['report']['attempts'][1]['detail']['skipped'][0][1], 'existing skip')

    def test_each_identity_dimension_invalidates(self):
        self.save()
        for key in ('source', 'python', 'env', 'dependencies', 'browser', 'machine', 'rules'):
            with self.subTest(key=key):
                changed = dict(self.identity, **{key: {'changed': True}})
                self.assertIsNone(testproof.load(self.root, changed))

    def test_corrupt_missing_and_wrong_type_records_are_misses(self):
        key = self.save()
        path = self.root / (key + '.json')
        for content in ('{', 'null', '[]', '{}', '{"checksum": "bad"}'):
            with self.subTest(content=content):
                path.write_text(content, encoding='utf-8')
                self.assertIsNone(testproof.load(self.root, self.identity))
        path.unlink()
        self.assertIsNone(testproof.load(self.root, self.identity))

    def test_tampering_report_without_updating_checksum_is_a_miss(self):
        key = self.save()
        path = self.root / (key + '.json')
        value = json.loads(path.read_text(encoding='utf-8'))
        value['report']['ok'] = False
        path.write_text(json.dumps(value), encoding='utf-8')
        self.assertIsNone(testproof.load(self.root, self.identity))

    def test_partial_failed_empty_duplicate_missing_and_wrong_skip_cannot_authorize_release(self):
        variants = []
        for key, value in [('scope', 'ordinary'), ('ok', False), ('discovered', []), ('groups', [])]:
            variants.append(dict(self.report, **{key: value}))
        for field, value in [('ids', ['tests.test_sample.C.a'] * 2), ('ids', []), ('skipped', [])]:
            r = copy.deepcopy(self.report)
            r['attempts'][-1]['detail'][field] = value
            variants.append(r)
        r = copy.deepcopy(self.report)
        r['attempts'][-1]['counts']['ran'] = 0
        variants.append(r)
        for index, report in enumerate(variants):
            with self.subTest(index=index):
                self.assertFalse(testproof.complete(report))
                self.assertIsNone(testproof.save(self.root, self.identity, report, 'cannot publish'))

    def test_fingerprint_error_runs_full_and_saves_nothing(self):
        with patch.object(testproof, 'fingerprint', side_effect=ValueError('unknown')), patch.object(testrun, 'run', return_value=True) as run:
            self.assertTrue(testproof.verified(self.root, self.root / 'store', runner=testrun.run, write=lambda _: None))
        self.assertEqual(run.call_count, 1)
        self.assertFalse((self.root / 'store').exists())

    def test_identical_full_proof_skips_execution(self):
        self.save()
        with patch.object(testproof, 'fingerprint', return_value=self.identity), patch.object(testimpact, 'manifest', return_value=self.identity['source']), patch.object(testproof, 'environment', return_value=self.identity['env']), patch.object(testrun, 'run') as run:
            self.assertTrue(testproof.verified(self.root, self.root, runner=testrun.run, write=lambda _: None))
        run.assert_not_called()

    def test_changing_fingerprint_runs_full_instead_of_reusing(self):
        self.save()
        changed = dict(self.identity, source={'different': 'bytes'})
        with patch.object(testproof, 'fingerprint', return_value=self.identity), patch.object(testimpact, 'manifest', return_value=changed['source']), patch.object(testrun, 'run', return_value=False) as run:
            self.assertFalse(testproof.verified(self.root, self.root, runner=testrun.run, write=lambda _: None))
        self.assertEqual(run.call_count, 1)

    def test_changes_during_full_run_do_not_save_a_receipt(self):
        def full(root, write, report):
            report.update(self.report)
            return True
        with patch.object(testproof, 'fingerprint', side_effect=[self.identity, {'changed': True}]), patch.object(testrun, 'run', side_effect=full):
            self.assertTrue(testproof.verified(self.root, self.root / 'store', runner=testrun.run, write=lambda _: None))
        self.assertFalse((self.root / 'store').exists())

    def test_saved_receipts_keep_only_latest_five_and_leave_unrelated_paths(self):
        note = self.root / 'notes.json'
        note.write_text('not a receipt', encoding='utf-8')
        folder = self.root / ('f' * 64 + '.json')
        folder.mkdir()
        identities = []
        for index in range(9):
            identity = dict(self.identity, generation=index)
            identities.append(identity)
            key = testproof.save(self.root, identity, self.report, 'original output')
            os.utime(self.root / (key + '.json'), ns=((index + 1) * 10**9, (index + 1) * 10**9))
        receipts = [p for p in self.root.glob('*.json') if p.is_file() and len(p.stem) == 64]
        self.assertEqual(len(receipts), 5)
        for index, identity in enumerate(identities):
            self.assertEqual(testproof.load(self.root, identity) is not None, index >= 4)
        self.assertEqual(note.read_text(encoding='utf-8'), 'not a receipt')
        self.assertTrue(folder.is_dir())

    def test_cleanup_failure_does_not_invalidate_new_proof(self):
        for index in range(5):
            testproof.save(self.root, dict(self.identity, generation=index), self.report, 'old output')
        original = pathlib.Path.unlink
        def locked_receipt(path, *args, **kwargs):
            if path.suffix == '.json':
                raise PermissionError('receipt in use')
            return original(path, *args, **kwargs)
        with patch.object(pathlib.Path, 'unlink', new=locked_receipt):
            key = self.save()
        self.assertTrue(key)
        self.assertEqual(testproof.load(self.root, self.identity)['report'], self.report)

    def test_normalized_environment_drops_ambient_test_knobs_and_secrets(self):
        with patch.dict(os.environ, {'LESWI_SKIP_YARD': '1', 'PYTHONPATH': 'wrong', 'PROOF_TEST_UNKNOWN_TOKEN': 'not-forwarded'}):
            env = testproof.environment(self.root)
        for key in ('LESWI_SKIP_YARD', 'PYTHONPATH', 'PROOF_TEST_UNKNOWN_TOKEN'):
            self.assertNotIn(key, env)
        self.assertEqual(env['MEMORYNET_RUNTIME'], str(self.root))

    def test_exact_candidate_version_is_shared_with_publish(self):
        self.assertIn("VERSION = '0.1.234'", release.candidate_version('0.1.234'))
        self.assertNotEqual(release.candidate_version('0.1.234'), release.candidate_version('0.1.235'))

    def test_thread_guard_emits_identities_and_skip_reasons(self):
        (self.root / 'tests').mkdir()
        (self.root / 'tests' / '__init__.py').write_text('', encoding='utf-8')
        (self.root / 'tests' / 'test_sample.py').write_text(
            'import unittest\nclass C(unittest.TestCase):\n def test_a(self): pass\n @unittest.skip("existing skip")\n def test_b(self): pass\n', encoding='utf-8')
        import time
        names, ok, counts, output = testrun._run(['tests.test_sample'], str(self.root), time.time() + 30)
        self.assertTrue(ok, output)
        detail = json.loads(next(line.split('=', 1)[1] for line in output.splitlines() if line.startswith('LESWI_TEST_DETAIL=')))
        self.assertEqual(detail['ids'], ['tests.test_sample.C.test_a', 'tests.test_sample.C.test_b'])
        self.assertEqual(detail['skipped'], [['tests.test_sample.C.test_b', 'existing skip']])
        self.assertEqual(counts, {'skipped': 1, 'ran': 2})


class FingerprintTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='fp-')
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        paths = ['source/memorynet/a.py', 'source/tests/test_testrun.py', 'source/tests/test_release.py',
                 'source/tests/test_web.py', 'source/tests/edge_flags.py', 'python/python.exe', 'python/python.dll',
                 'python/Lib/a.py', 'python/DLLs/a.dll', 'edge/msedge.exe', 'edge/core.dll',
                 'runtime/vendor/a.py', 'runtime/vendor-mcp/a.py', 'runtime/models/a.bin', 'source/tools/start_blank_leswi.py', 'source/tools/Start_Blank_Leswi.cmd']
        for name in paths:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'original')
        self.env = {'MEMORYNET_RUNTIME': str(self.root / 'runtime')}
        for context in (patch.object(sys, 'executable', str(self.root / 'python/python.exe')),
                        patch.object(sys, 'base_prefix', str(self.root / 'python')),
                        patch('memorynet.paths.find_edge', return_value=str(self.root / 'edge/msedge.exe')),
                        patch.object(testproof, 'machine', return_value={'gpu': 'driver-a'}),
                        patch.object(testproof.shutil, 'which', return_value=None)):
            context.start()
            self.addCleanup(context.stop)

    def fp(self):
        return testproof.fingerprint(self.root / 'source', env=self.env, import_paths=[str(self.root / 'source'), str(self.root / 'python/Lib')])

    def test_actual_source_dependency_python_and_browser_bytes_invalidate_even_with_same_mtime(self):
        before = self.fp()
        for name in ('source/memorynet/a.py', 'source/tests/test_web.py', 'python/python.exe',
                     'python/python.dll', 'python/Lib/a.py', 'python/DLLs/a.dll', 'edge/msedge.exe',
                     'edge/core.dll', 'runtime/vendor/a.py', 'runtime/vendor-mcp/a.py', 'runtime/models/a.bin', 'source/tools/start_blank_leswi.py', 'source/tools/Start_Blank_Leswi.cmd'):
            with self.subTest(name=name):
                path = self.root / name
                stamp = path.stat()
                path.write_bytes(b'modified')
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                self.assertNotEqual(before, self.fp())
                path.write_bytes(b'original')

    def test_untracked_external_import_path_refuses_reuse(self):
        with self.assertRaises(ValueError):
            testproof.fingerprint(self.root / 'source', env=self.env, import_paths=[str(self.root / 'unknown')])

    def test_missing_harness_and_unavailable_hardware_refuse_reuse(self):
        (self.root / 'source/tests/test_release.py').unlink()
        with self.assertRaises(ValueError):
            self.fp()
        (self.root / 'source/tests/test_release.py').write_bytes(b'original')
        with patch.object(testproof, 'machine', side_effect=ValueError('cannot inspect')):
            with self.assertRaises(ValueError):
                self.fp()

    def test_source_new_deleted_and_dependency_new_deleted_change_identity(self):
        before = self.fp()
        for name in ('source/tests/new.py', 'runtime/vendor/new.py', 'edge/new.dll', 'source/tools/new.py'):
            path = self.root / name
            path.write_bytes(b'new')
            self.assertNotEqual(before, self.fp())
            path.unlink()
            self.assertEqual(before, self.fp())

    def test_python_version_environment_and_gpu_driver_invalidate(self):
        before = self.fp()
        with patch.object(sys, 'version', 'a different Python build'):
            self.assertNotEqual(before, self.fp())
        with patch.object(testproof, 'machine', return_value={'gpu': 'driver-b'}):
            self.assertNotEqual(before, self.fp())
        self.env['TZ'] = 'different'
        self.assertNotEqual(before, self.fp())


class ImpactTests(unittest.TestCase):
    groups = [['tests.test_memory'], ['tests.test_web'], ['tests.test_yard_page'], ['tests.test_home']]

    def selection(self, paths):
        before = {p: 'before' for p in paths}
        after = {p: 'after' for p in paths}
        return testimpact.select(before, after, self.groups)

    def test_chat_memory_panel_and_web_do_not_schedule_3d_tests(self):
        for path in ('memorynet/net.py', 'memorynet/groupchat.py', 'memorynet/progress.py', 'memorynet/web.py', 'memorynet/webui/app.js'):
            with self.subTest(path=path):
                selected, plan = self.selection([path])
                self.assertEqual(plan['scope'], 'ordinary')
                self.assertEqual(selected, [g for g in self.groups if not g[0].startswith('tests.test_yard')])

    def test_yard_keeps_renderer_and_http_boundary_checks(self):
        for path in ('memorynet/web_yard.py', 'memorynet/yard_cache.py', 'memorynet/webui/yard/dyn.html'):
            with self.subTest(path=path):
                selected, plan = self.selection([path])
                self.assertEqual(plan['scope'], 'yard')
                self.assertEqual(selected, self.groups[1:])

    def test_shared_unknown_mixed_added_deleted_and_missing_baseline_run_all(self):
        cases = [self.selection(['memorynet/paths.py']), self.selection(['tests/edge_flags.py']),
                 self.selection(['memorynet/new_module.py']), self.selection(['memorynet/web.py', 'memorynet/web_yard.py']),
                 testimpact.select({}, {'memorynet/net.py': 'new'}, self.groups),
                 testimpact.select({'memorynet/net.py': 'old'}, {}, self.groups),
                 testimpact.select(None, {}, self.groups), testimpact.select({'x': 'same'}, {'x': 'same'}, self.groups)]
        for selected, plan in cases:
            self.assertEqual(selected, self.groups)
            self.assertEqual(plan['scope'], 'full')

    def test_manifest_hashes_bytes_additions_deletions_not_timestamp_or_root(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            for name in ('memorynet', 'tests'):
                (root / name).mkdir()
            p = root / 'memorynet' / 'a.py'
            p.write_bytes(b'abc')
            one = testimpact.manifest(root)
            stamp = p.stat()
            p.write_bytes(b'xyz')
            os.utime(p, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            two = testimpact.manifest(root)
            self.assertNotEqual(one, two)
            (root / 'tests' / 'new.py').write_bytes(b'new')
            self.assertNotEqual(two, testimpact.manifest(root))
            p.unlink()
            self.assertNotIn('memorynet/a.py', testimpact.manifest(root))


class JobTests(unittest.TestCase):
    def test_wait_for_actual_exit_and_return_failure_unchanged(self):
        # A real background process, not a fixed sleep mocked into a success.
        job = testjobs.start(['--source', 'missing-test-source'])
        self.addCleanup(lambda: __import__('shutil').rmtree(job, ignore_errors=True))
        lines = []
        code = testjobs.wait(job, write=lines.append)
        self.assertNotEqual(code, 0)
        self.assertIn('退出码', lines[-1])
        self.assertEqual(code, json.loads((pathlib.Path(job) / 'done.json').read_text(encoding='utf-8'))['returncode'])

    def test_missing_result_is_not_a_success(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(testjobs.wait(temp, write=lambda _: None), 2)


class VerifiedEnvironmentTests(unittest.TestCase):
    def test_a_verified_run_still_knows_the_user_name(self):
        """Found 2026-11-13: the verified run's allow-list dropped USERNAME, so getpass.getuser() (no pwd module on
        Windows) failed in every drawing test of the first verified full suite; a publish or a normal run has it."""
        with patch.dict(os.environ, {'USERNAME': 'someone'}):
            env = testproof.environment()
        self.assertEqual(env.get('USERNAME'), 'someone')
        result = subprocess.run([sys.executable, '-B', '-c', 'import getpass; print(getpass.getuser())'],
                                env=env, capture_output=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr[-500:])
        self.assertEqual(result.stdout.strip(), 'someone')


class PublishProofTests(unittest.TestCase):
    """The publish gate and its reuse of a matching receipt (the background pre-run that fed it was removed 11-15)."""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='publish-proof-')
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.source, self.home = self.root / 'source', self.root / 'home'
        (self.source / 'memorynet').mkdir(parents=True)
        (self.source / 'tests').mkdir()
        self.home.mkdir()


    def test_nested_summary_retry_and_skip_keep_exact_execution_identity(self):
        (self.source / 'tests' / '__init__.py').write_text('', encoding='utf-8')
        (self.source / 'tests' / 'test_outer.py').write_text(
            'import pathlib, unittest\nclass C(unittest.TestCase):\n'
            ' def test_retry(self):\n'
            '  print("Ran 99 tests in 0.1s\\nOK")\n'
            '  marker = pathlib.Path(__file__).parents[1] / "once"\n'
            '  if not marker.exists(): marker.touch(); self.fail("first attempt")\n'
            ' @unittest.skip("original skip")\n'
            ' def test_skip(self): pass\n', encoding='utf-8')
        report = {}
        self.assertTrue(testrun.run(str(self.source), workers=1, write=lambda _: None, report=report))
        self.assertTrue(testproof.complete(report), testproof.incomplete_reason(report))
        self.assertEqual([a['retry'] for a in report['attempts']], [False, True])
        self.assertEqual([a['counts']['ran'] for a in report['attempts']], [2, 2])
        self.assertEqual(report['attempts'][-1]['counts']['skipped'], 1)
        bad = json.loads(json.dumps(report))
        bad['attempts'][-1]['detail']['ids'][0] = 'tests.test_other.C.test_retry'
        self.assertFalse(testproof.complete(bad))
        self.assertIn('身份', testproof.incomplete_reason(bad))

    def test_probe_hit_never_takes_full_suite_slot_and_miss_uses_original_path(self):
        import subprocess
        command = [sys.executable, '-B', '-m', 'memorynet.testrun', '--checked-copy',
                   str(self.source), str(self.home / 'test-proofs'), '', '1', str(self.home), str(os.getpid())]
        hit = subprocess.CompletedProcess(command, 0, b'cached', b'')
        with patch.object(testjobs, 'run_process', return_value=hit) as probe, patch.object(release, '_candidate_tests') as full:
            self.assertIs(release._checked_tests(command, self.source, self.home, {}), hit)
        full.assert_not_called()
        self.assertEqual(probe.call_args.args[0][4], '--reuse-copy')
        miss = subprocess.CompletedProcess(command, 3, b'miss', b'')
        with patch.object(testjobs, 'run_process', return_value=miss), patch.object(release, '_candidate_tests', return_value=hit) as full:
            self.assertIs(release._checked_tests(command, self.source, self.home, {}), hit)
        full.assert_called_once_with(command, self.source, self.home, {})

    def test_slot_acquisition_rechecks_receipt_and_miss_keeps_original_full_command(self):
        (self.source / 'tests' / 'test_memorynet.py').touch()
        command = [sys.executable, '-B', '-m', 'memorynet.testrun', '--checked-copy',
                   str(self.source), str(self.home / 'test-proofs'), '', '1', str(self.home), str(os.getpid())]
        for probe_code in (3, 2):
            with self.subTest(probe_code=probe_code):
                events = []
                @contextmanager
                def acquire(write):
                    events.append('acquired')
                    yield
                    events.append('released')
                def run(cmd, **kwargs):
                    events.append(cmd[4])
                    return subprocess.CompletedProcess(cmd, probe_code if cmd[4] == '--reuse-copy' else 0, b'', b'')
                with patch.object(testjobs, 'full_slot', side_effect=acquire), patch.object(testjobs, 'run_process', side_effect=run) as process:
                    result = release._candidate_tests(command, self.source, self.home, {})
                self.assertEqual(result.returncode, 0)
                self.assertEqual(events, ['acquired', '--reuse-copy', '--checked-copy', 'released'])
                self.assertEqual(process.call_args.args[0], command)
                self.assertFalse(json.loads((self.home / release.TIMING).read_text())['reused'])


if __name__ == '__main__':
    unittest.main()
