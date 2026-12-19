"""The quick entry must never silently lose a motion change or a full-suite group."""
import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch

from tests import yard_check


class YardCheckSelectionTests(unittest.TestCase):
    def test_visual_motion_unknown_and_missing_baseline(self):
        groups = [yard_check.QUICK, ['tests.test_yard_lighting'], ['tests.test_yard_motion_checker'],
                  ['tests.test_yard_first_person'], ['tests.test_yard_check']]
        for name, motion in [('yard_lighting.js', False), ('motion.js', True), ('yard_input.js', True),
                             ('yard_nav.js', True), ('furniture_codex.js', True), ('new-motion.js', True),
                             ('codex_sf/body.bbmodel', True)]:
            path = 'memorynet/webui/yard/' + name
            with self.subTest(path=path):
                selected, _ = yard_check.select({path: 'old'}, {path: 'new'}, groups)
                self.assertIn(yard_check.QUICK, selected)
                self.assertEqual(['tests.test_yard_motion_checker'] in selected, motion)
                self.assertEqual(['tests.test_yard_first_person'] in selected, motion)
        for before in (None, {}, [], 'wrong'):
            self.assertEqual(yard_check.select(before, {}, groups)[0], groups)
        for path in ('tests/yard_server.py', 'tests/edge_flags.py', 'memorynet/testimpact.py'):
            self.assertEqual(yard_check.select({path: 'a'}, {path: 'b'}, groups)[0], groups)
        self.assertEqual(yard_check.select({'same': 'a'}, {'same': 'a'}, groups)[0], [yard_check.QUICK])
        path = 'tests/test_yard_lighting.py'
        selected, _ = yard_check.select({path: 'a'}, {path: 'b'}, groups)
        self.assertEqual(selected, [yard_check.QUICK, ['tests.test_yard_lighting']])
        path = 'memorynet/webui/yard/motion.js'
        self.assertIn(['tests.test_yard_motion_checker'], yard_check.select({path: 'a'}, {}, groups)[0])
        self.assertEqual(yard_check.select({'unchanged': 'a'}, {'unchanged': 'a', path: 'b'}, groups)[0], groups)
        path = 'tests/test_yard_lighting.py'
        self.assertEqual(yard_check.select({path: 'a'}, {}, groups)[0], groups)

    def test_full_entry_keeps_every_group_and_never_retries_or_accepts_skips(self):
        with tempfile.TemporaryDirectory(prefix='yard-entry-check-') as folder:
            root = pathlib.Path(folder)
            (root / 'memorynet').mkdir()
            (root / 'tests').mkdir()
            for name in ('test_yard_quick.py', 'test_yard_motion_checker.py'):
                (root / 'tests' / name).write_text('', encoding='utf-8')
            target = root / 'result.json'
            for success, counts in [(False, {'ran': 1, 'failures': 1}),
                                    (True, {'ran': 1, 'skipped': 1}), (True, {'ran': 0})]:
                def run(group, *args):
                    return group, success, counts, '模拟测试结果'
                with patch.object(yard_check, 'ROOT', root), patch.object(yard_check.testrun, '_run', side_effect=run) as run_mock, patch('builtins.print'):
                    self.assertEqual(yard_check.main(['--full', '--report', str(target)]), 1)
                self.assertEqual(run_mock.call_count, 2)
                report = json.loads(target.read_text(encoding='utf-8'))
                self.assertFalse(report['ok'])
                self.assertEqual(sorted(g[0] for g in report['groups']),
                                 ['tests.test_yard_motion_checker', 'tests.test_yard_quick'])

    def test_saved_baseline_selects_one_quick_group_and_is_not_overwritten(self):
        with tempfile.TemporaryDirectory(prefix='yard-baseline-check-') as folder:
            root = pathlib.Path(folder)
            (root / 'memorynet').mkdir()
            (root / 'tests').mkdir()
            for name in ('test_yard_quick.py', 'test_yard_motion_checker.py'):
                (root / 'tests' / name).write_text('', encoding='utf-8')
            target = root / 'baseline.json'
            performance = {'p95Ms': 5, 'controlMs': 2, 'coldMotionMs': 20}
            target.write_text(json.dumps({'schema': 1, 'machine': yard_check.machine(),
                                         'sources': yard_check.testimpact.manifest(root),
                                         'performance': performance}), encoding='utf-8')
            before = target.read_bytes()
            def run(group, source, deadline, extra):
                self.assertEqual(json.loads(extra['LESWI_YARD_FRAME_BASELINE']), performance)
                return group, True, {'ran': 1}, '模拟测试结果'
            with patch.object(yard_check, 'ROOT', root), patch.object(yard_check.testrun, '_run', side_effect=run) as run_mock, patch('builtins.print'):
                self.assertEqual(yard_check.main(['--since', str(target)]), 0)
            self.assertEqual(run_mock.call_count, 1)
            self.assertEqual(run_mock.call_args.args[0], yard_check.QUICK)
            self.assertEqual(target.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
