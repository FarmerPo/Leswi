"""Focused checks. All test files live under the caller's round scratch."""
import argparse
import json
import sqlite3
import sys
import threading
import unittest
from contextlib import closing
from unittest.mock import patch

from . import run as exam


class ExamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.suite, cls.suite_hash = exam.load_suite()
        cls.folder, cls.report = exam.run(cls.root, cls.suite, cls.suite_hash)
        cls.rows = {row['question_id']: row for row in cls.report['questions']}

    def test_full_suite_runs_in_copies_and_exports_only_prompts(self):
        self.assertEqual(len(self.rows), 9)
        self.assertEqual(len(list((self.folder / 'seeds').iterdir())), 7)
        self.assertEqual(len(list((self.folder / 'copies').iterdir())), 8)
        for row in self.rows.values():
            self.assertEqual([row[f'stage{i}']['status'] for i in (1, 2, 3)], ['pass', 'pass', 'not_run'], row)
        self.assertFalse(self.report['fixed_hits'])
        packet_file = (self.folder / 'prompts.json').read_text(encoding='utf-8')
        packets = json.loads(packet_file)['prompts']
        self.assertEqual(len(packets), 9)
        for q in self.suite['questions']:
            self.assertNotIn(q['dataset'], packet_file)
            for criterion in q['rubric']['must'] + q['rubric']['must_not']:
                self.assertNotIn(criterion, packet_file)
        for p in packets:
            self.assertEqual(exam.digest(p['payload']), self.rows[p['question_id']]['payload_sha256'])

        seed = (self.folder / 'seeds/changed_plan/work/net.db').as_uri()
        with closing(sqlite3.connect(f'{seed}?mode=ro', uri=True)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM originals').fetchone()[0], 8)
            self.assertEqual(db.execute('SELECT count(*) FROM chapters').fetchone()[0], 6)
            self.assertEqual(db.execute('SELECT max(created) FROM originals').fetchone()[0], '2026-11-18T12:04:00+00:00')

    def test_scripted_cross_scope_is_read_only_and_the_real_output_was_carried(self):
        for qid, scope, owner, marker in (('Q04', 'home', 'gpt', '窗边矮柜第二层'),
                                         ('Q05', 'work', None, '先做本地压缩包，不上云')):
            row = self.rows[qid]
            self.assertIsNone(row['request_id'])
            self.assertIsNone(row['timing'])
            first, second = row['stage1'], row['stage2']
            self.assertTrue(all(c['unchanged'] for c in first['raw_evidence']['read_only']))
            self.assertEqual(len(first['raw_evidence']['read_only']), 3)
            self.assertEqual(first['raw_evidence']['call']['arguments']['scope'], scope)
            self.assertTrue(all((r['scope'], r['owner']) == (scope, owner) for r in first['matched_refs']))
            self.assertIn(marker, second['payload_evidence']['result_body'])
            self.assertTrue(second['payload_evidence']['raw_result_unchanged'])

    def test_shared_copy_had_overlapping_preflights_and_isolated_recent_context(self):
        a, b = (self.rows[qid] for qid in ('Q06', 'Q07'))
        self.assertEqual(a['dataset_copy'], b['dataset_copy'])
        self.assertNotEqual(a['user_id'], b['user_id'])
        self.assertNotEqual(a['request_id'], b['request_id'])
        intervals = self.report['execution_groups']['lanes_pair']['intervals'].values()
        self.assertEqual(self.report['execution_groups']['lanes_pair']['mode'], 'parallel')
        self.assertEqual({s['request_id'] for s in intervals}, {a['request_id'], b['request_id']})
        self.assertLessEqual(max(s['entered_ns'] for s in intervals), min(s['released_ns'] for s in intervals))
        for row in (a, b):
            self.assertFalse(row['stage2']['missing_recent'])
            self.assertFalse(row['stage2']['forbidden_recent'])

    def test_serial_debug_is_not_a_parallel_grade(self):
        _, report = exam.run(self.root, self.suite, self.suite_hash, sequential_debug=True)
        self.assertEqual(report['execution_groups']['lanes_pair']['mode'], 'sequential_only')
        pair = [row for row in report['questions'] if row['execution_group']]
        self.assertEqual(len(pair), 2)
        for row in pair:
            self.assertEqual(row['stage2']['status'], 'unsupported')
            self.assertEqual(row['sequential_debug']['stage2']['status'], 'pass')

    def test_late_vector_does_not_rewrite_wait_snapshot(self):
        from . import pipeline as pipe

        dataset = next(d for d in self.suite['datasets'] if d['id'] == 'parallel_lanes')
        q = next(q for q in self.suite['questions'] if q['id'] == 'Q07')
        q = q | {'query': next(o['text'] for o in dataset['originals'] if o['ref'] == 'o_side')}
        base = self.folder / 'late-check'
        with exam.isolated(base):
            model = pipe.OfflineVectors()
            refs, _ = pipe.seed(base / 'seed', dataset, self.suite['contract']['seed_format']['settings'], None, model)
            with pipe.open_copy(base / 'seed', base / 'copy', model) as chat:
                release = threading.Event()
                assembled = chat.prompt
                model.on_query = lambda: release.wait(3)

                def assemble(*args, **kwargs):
                    release.set()
                    self.assertTrue(chat.caretaker.prelit[q['member']].wait(2))
                    return assembled(*args, **kwargs)

                with patch.object(chat, 'prompt', side_effect=assemble):
                    late = pipe.preflight(chat, [q], 'parallel')[0][0]
                timing = late['timing']
                self.assertFalse(timing['wait_log']['members'][0]['caught_up'])
                self.assertTrue(timing['finished_after_wait'])
                self.assertTrue(timing['over_500ms'])
                self.assertEqual(timing['at_wait_end']['originals'], [])
                self.assertIn(refs['original', 'o_side']['id'], [i for i, _ in timing['at_prompt_assembly']['originals']])
                self.assertNotIn('found_originals', pipe.layers.trace_of(late['prompt'])[0])

    def test_real_old_original_neighbors_are_checked_and_wrong_lane_fails(self):
        from . import pipeline as pipe

        dataset = next(d for d in self.suite['datasets'] if d['id'] == 'parallel_lanes')
        q = next(q for q in self.suite['questions'] if q['id'] == 'Q07')
        q = {k: v for k, v in q.items() if not k.startswith('recent_')} | {
            'query': next(o['text'] for o in dataset['originals'] if o['ref'] == 'o_side')}
        base = self.folder / 'neighbor-check'
        with exam.isolated(base):
            model = pipe.OfflineVectors()
            refs, _ = pipe.seed(base / 'seed', dataset, self.suite['contract']['seed_format']['settings'], None, model)
            with pipe.open_copy(base / 'seed', base / 'copy', model) as chat:
                result = pipe.preflight(chat, [q], 'parallel')[0][0]
                first, second = exam.auto_result(pipe, chat, q, refs, result)
                self.assertEqual((first['status'], second['status']), ('pass', 'pass'))
                rows = second['payload_evidence']['originals']
                self.assertTrue(any(r['neighbor_of'] for r in rows))
                self.assertTrue(all(r['lane'] == q['lane'] for r in rows))
                changed = result['prompt']._with(opening=result['prompt'].opening.replace('「海报试色」', '「另一个栏」'))
                first, second = exam.auto_result(pipe, chat, q, refs, result | {'prompt': changed})
                self.assertEqual((first['status'], second['status']), ('pass', 'fail'))
                self.assertTrue(second['payload_evidence']['unexpected_originals'])

    def test_import_requires_matching_payload_and_complete_human_scores(self):
        row = self.rows['Q01']
        answer = dict(question_id='Q01', backend=row['backend'], payload_sha256=row['payload_sha256'],
                      answer='人工评分接口的自测占位。')
        path = self.folder / 'answers.json'
        for invalid in (answer | {'payload_sha256': '0' * 64}, answer | {'backend': 'plumbing_only'},
                        answer | {'must_scores': [1, 1, 1]}, answer | {'must_scores': [1, 1, True], 'must_not_hits': [False, False]}):
            exam.write(path, [invalid])
            with self.assertRaises(ValueError):
                exam.grade(self.root, self.folder.name, self.suite, self.suite_hash)
        self.assertFalse((self.folder / 'graded-report.json').exists())
        exam.write(path, [answer])
        _, imported = exam.grade(self.root, self.folder.name, self.suite, self.suite_hash)
        self.assertEqual(imported['questions'][0]['stage3']['answer'], answer['answer'])
        self.assertEqual(imported['questions'][0]['stage3']['status'], 'not_run')
        for verdict, hits in (('pass', [False, False]), ('fail', [False, True])):
            exam.write(path, [answer | {'must_scores': [1, 1, 1], 'must_not_hits': hits}])
            _, graded = exam.grade(self.root, self.folder.name, self.suite, self.suite_hash)
            self.assertEqual(graded['questions'][0]['stage3']['status'], verdict)
            self.assertEqual(graded['questions'][0]['stage3']['violations'], [2] if verdict == 'fail' else [])
            self.assertEqual(graded['questions'][1]['stage3']['status'], 'not_run')
            self.assertEqual(graded['questions'][0]['stage2'], row['stage2'])
        self.assertEqual(json.loads((self.folder / 'report.json').read_text(encoding='utf-8'))['questions'][0]['stage3']['status'], 'not_run')

    def test_only_the_semantic_backend_reaches_loopback_and_never_further(self):
        import socket
        with exam.isolated(self.root):
            with self.assertRaisesRegex(RuntimeError, '禁止联网'):
                socket.create_connection(('127.0.0.1', 9), timeout=1)
        with exam.isolated(self.root, loopback=True):
            for address in (('example.com', 80), ('10.0.0.1', 80)):
                with self.assertRaisesRegex(RuntimeError, '禁止联网'):
                    socket.create_connection(address, timeout=1)
            with self.assertRaises(OSError):  # Reaches the real call: nothing listens on port 9.
                socket.create_connection(('127.0.0.1', 9), timeout=1)

    def test_project_directory_is_rejected(self):
        with self.assertRaises(ValueError):
            exam.scratch_root(exam.SOURCE)

    def test_question_bank_must_sit_beside_the_tool(self):
        self.assertEqual(exam.suite_path('questions.json'), exam.QUESTIONS)
        for name in ('../questions.json', '..\\x.json', 'README.md', 'missing.json'):
            with self.assertRaises(ValueError):
                exam.suite_path(name)


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    parser = argparse.ArgumentParser()
    parser.add_argument('--scratch-root', required=True)
    args = parser.parse_args()
    ExamTests.root = exam.scratch_root(args.scratch_root)
    unittest.main(argv=[sys.argv[0]], verbosity=2)
