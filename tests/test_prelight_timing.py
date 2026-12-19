"""Request-bound wait measurements; all containers and logs live in system temp."""
import json
import pathlib
import tempfile
import threading
import unittest
from unittest.mock import patch

from memorynet.groupchat import GroupChat
from tests import test_groupchat as helpers


class PrelightTimingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.chat = GroupChat(pathlib.Path(self.temp.name) / 'container',
                              members={}, models=helpers.FakeModels(), autosave_seconds=3600)
        self.chat.caretaker.write_bookmarks = False
        self.chat.caretaker.start()
        self.addCleanup(lambda: (self.chat.caretaker.stop(save=False), self.chat.net.db.close()))
        self.path = self.chat.net.folder / 'prelight_wait.jsonl'

    def rows(self):
        return [json.loads(line) for line in self.path.read_text(encoding='utf-8').splitlines()]

    def prepare(self, text, members=None):
        original = self.chat.net.record('user', text)
        self.chat._prepare(text, members or ['codex'], original, isolated=True)
        return original

    def test_one_append_per_round_shared_request_and_cumulative_points(self):
        self.chat.wait = 2
        first = self.prepare('第一句', ['codex', 'claude'])
        self.prepare('第二句')
        rows = self.rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['user_id'], first)
        self.assertNotEqual(rows[0]['round_id'], rows[1]['round_id'])
        a, b = rows[0]['members']
        self.assertEqual(a['request_id'], b['request_id'])
        self.assertNotEqual(a['request_id'], rows[1]['members'][0]['request_id'])
        self.assertTrue(rows[0]['caught_up'])
        self.assertEqual(a['status'], '完成')
        steps = a['cumulative_ms']
        self.assertLessEqual(steps['embed'], steps['chapters'])
        self.assertLessEqual(steps['chapters'], steps['originals'])
        self.assertGreaterEqual(a['total_ms'], steps['originals'])
        self.assertIn('不能相加', rows[0]['timing_basis'])
        self.assertNotIn('第一句', self.path.read_text(encoding='utf-8'))

    def test_timeout_stays_unfinished_after_late_completion(self):
        gate, entered = threading.Event(), threading.Event()
        embed = self.chat.models.embed

        def blocked(texts, query=False):
            if query and texts == ['等不到']:
                entered.set()
                gate.wait(5)
            return embed(texts, query)

        self.chat.wait = 0.01
        with patch.object(self.chat.models, 'embed', side_effect=blocked):
            try:
                self.prepare('等不到')
                self.assertTrue(entered.wait(2))
                saved = self.path.read_bytes()
                row = self.rows()[0]
                self.assertFalse(row['caught_up'])
                self.assertEqual(row['members'][0]['status'], '没跑完')
                self.assertIsNone(row['members'][0]['cumulative_ms'])
                self.assertIsNone(row['members'][0]['total_ms'])
            finally:
                gate.set()
                self.assertTrue(self.chat.caretaker.wait_idle(5))
        self.assertEqual(self.path.read_bytes(), saved)

    def test_mismatched_event_never_uses_the_shared_last_timing(self):
        done = threading.Event()
        done.prelight_key = (-1, '另一轮')
        done.prelight_id = 'other-request'
        done.prelight_result = {'completed': True, 'cumulative_ms': {'embed': 999}, 'total_ms': 999}
        done.set()
        self.chat.caretaker.status['last_prelight_ms'] = {'embed': 999}
        with patch.object(self.chat.caretaker, 'prelight', return_value=done):
            self.prepare('这一轮')
        row = self.rows()[0]['members'][0]
        self.assertEqual(row['status'], '没跑完')
        self.assertIsNone(row['cumulative_ms'])

    def test_failure_and_stop_signal_are_not_successful_retrievals(self):
        self.chat.models.down = True
        events = []
        self.chat.on_event = lambda kind, data: events.append((kind, data))
        self.prepare('失败')
        self.assertEqual(self.rows()[0]['members'][0]['status'], '没跑完')
        # The developer note must not say "caught up" while the log says unfinished (found 11-20).
        self.assertFalse(next(d for k, d in events if k == 'memory')['caught_up'])
        done = threading.Event()
        original = self.chat.net.record('user', '停止')
        done.prelight_key = (original, '停止')
        done.set()  # Shutdown can set the event without running the retrieval.
        with patch.object(self.chat.caretaker, 'prelight', return_value=done):
            self.chat._prepare('停止', ['codex'], original, isolated=True)
        self.assertFalse(self.rows()[1]['caught_up'])

    def test_wait_uses_the_returned_event_when_the_lane_is_replaced(self):
        first, later = threading.Event(), threading.Event()
        first.set()
        self.chat.caretaker.prelit['codex'] = later
        self.assertTrue(self.chat.caretaker.wait_prelit('codex', 0, done=first))
        self.assertFalse(self.chat.caretaker.wait_prelit('codex', 0))

    def test_log_write_failure_does_not_break_the_round(self):
        self.path.mkdir()
        notices = []
        self.chat.on_event = lambda kind, data: notices.append((kind, data))
        self.prepare('照常继续')
        self.assertIn(('notice', {'text': '这轮等待耗时未能保存。'}), notices)


if __name__ == '__main__':
    unittest.main()
