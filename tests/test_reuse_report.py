"""Regression slices from Claude's verified_report2.json; never run the full suite here."""
import collections
import copy
import json
import pathlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from memorynet import testproof, testrun

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURE = pathlib.Path(__file__).with_name('fixtures') / 'verified_report2_reuse.json'
RETRIES = ('tests.test_testjobs', 'tests.test_yard_edge_cleanup')
PLACEHOLDER = 'unittest.loader._FailedTest.test_prelight_timing'


def report_slice(names=None):
    report = json.loads(FIXTURE.read_text(encoding='utf-8'))
    if names is not None:
        report['groups'] = [g for g in report['groups'] if g[0] in names]
        report['attempts'] = [a for a in report['attempts'] if a['names'] in report['groups']]
        report['discovered'] = [i for i in report['discovered']
                                if any(i.startswith(n.removeprefix('tests.') + '.') for n in names)]
    return report


class VerifiedReportTests(unittest.TestCase):
    def test_original_placeholder_is_explicitly_rejected(self):
        report = report_slice()
        self.assertIn(PLACEHOLDER, report['discovered'])
        reason = testproof.incomplete_reason(report)
        self.assertIn('导入失败', reason)
        self.assertIn('test_prelight_timing', reason)
        self.assertFalse(testproof.complete(report))

    def test_real_retries_count_only_the_last_attempt_and_preserve_history(self):
        report = report_slice(RETRIES)
        self.assertEqual(len(report['groups']), 2)
        self.assertEqual(len(report['attempts']), 4)
        self.assertEqual([a['ok'] for a in report['attempts']], [False, False, True, True])
        all_ids = [i for a in report['attempts'] for i in a['detail']['ids']]
        self.assertEqual(len(all_ids), 40)
        self.assertEqual(len(set(all_ids)), 20)
        self.assertTrue(testproof.complete(report), testproof.incomplete_reason(report))
        original = copy.deepcopy(report)
        with tempfile.TemporaryDirectory(prefix='leswi-report-proof-') as temp:
            identity = {'fixture': 'verified_report2'}
            self.assertTrue(testproof.save(temp, identity, report, 'retained retry history'))
            self.assertEqual(testproof.load(temp, identity)['report'], original)
        self.assertEqual(report, original)

    def test_last_failure_cannot_borrow_an_earlier_success(self):
        report = report_slice(RETRIES)
        report['attempts'].append(copy.deepcopy(report['attempts'][0]))
        self.assertFalse(testproof.complete(report))

    def test_final_detail_counts_skips_and_unique_identities_stay_strict(self):
        base = report_slice(RETRIES)
        for change in ('missing', 'duplicate', 'counts', 'skips', 'detail', 'group'):
            report = copy.deepcopy(base)
            last = report['attempts'][-1]
            if change == 'missing':
                last['detail']['ids'].pop()
                last['counts']['ran'] -= 1
            elif change == 'duplicate':
                last['detail']['ids'].append(last['detail']['ids'][0])
                last['counts']['ran'] += 1
            elif change == 'counts':
                last['counts']['ran'] += 1
            elif change == 'skips':
                last['counts']['skipped'] = len(last['detail']['skipped']) + 1
            elif change == 'detail':
                last['detail'] = None
            else:
                report['groups'].pop()
            with self.subTest(change=change):
                self.assertFalse(testproof.complete(report))

    def test_imported_attachment_case_is_a_separate_real_duplicate(self):
        report = report_slice(('tests.test_attachments', 'tests.test_draw'))
        normalize = lambda i: i if i.startswith('tests.') else 'tests.' + i
        counts = collections.Counter(map(normalize, report['discovered']))
        self.assertEqual(sum(n > 1 for n in counts.values()), 5)
        self.assertFalse(testproof.complete(report))


class DiscoveryTests(unittest.TestCase):
    def test_actual_discovery_has_six_prelight_tests_and_no_duplicate_identities(self):
        discovered = []
        groups = testrun.units(ROOT, discovered)
        self.assertIn(['tests.test_prelight_timing'], groups)
        prelight = [i for i in discovered if i.startswith('test_prelight_timing.')]
        self.assertEqual(len(prelight), 6)
        self.assertFalse(any('_FailedTest.' in i for i in discovered))
        self.assertEqual(len(discovered), len(set(discovered)))

    def test_import_failure_aborts_before_any_test_group_starts(self):
        with tempfile.TemporaryDirectory(prefix='leswi-bad-discovery-') as temp:
            root = pathlib.Path(temp)
            (root / 'tests').mkdir()
            (root / 'tests' / 'test_prelight_timing.py').write_text(
                'raise ImportError("verified-report-discovery-failure")\n', encoding='utf-8')
            discovered = []
            with patch.object(testrun, '_run') as run:
                with self.assertRaisesRegex(RuntimeError, 'verified-report-discovery-failure'):
                    testrun.units(root, discovered)
                run.assert_not_called()
            self.assertEqual(discovered, [])
            report, lines = {}, []
            with patch.object(testrun, '_run') as run:
                self.assertFalse(testrun.run(root, report=report, write=lines.append))
                run.assert_not_called()
            self.assertFalse(report['ok'])
            self.assertEqual(report['discovered'], [])
            self.assertIn('verified-report-discovery-failure', report['discovery_error'])
            self.assertIn('FAILED', lines[-1])

    def test_placeholder_from_the_real_report_cannot_silently_enter_a_manifest(self):
        report = report_slice()
        listed = subprocess.CompletedProcess([], 0, json.dumps(report['discovered']).encode(), b'')
        discovered = []
        with patch.object(testrun, '_test_process', return_value=listed):
            with self.assertRaisesRegex(RuntimeError, 'test_prelight_timing'):
                testrun.units(ROOT, discovered)
        self.assertEqual(discovered, [])


if __name__ == '__main__':
    unittest.main()
