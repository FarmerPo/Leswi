"""Per-member home queues; real engine and threads, scripted answers, temporary data only."""
import json
import pathlib
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from memorynet import groupchat, homenet, paths
from tests.test_caretaker import FakeModels
from tests.test_home_do_and_wait import ACTIONS, ScriptedMember, tool


class HomeParallelTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-home-parallel-', dir=tempfile.gettempdir())
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name)
        for target, attribute, value in ((paths, 'APP_DATA', self.folder),
                                         (groupchat, 'data_dir', lambda: self.folder)):
            patcher = patch.object(target, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.members = {m: ScriptedMember(m) for m in ('claude', 'gpt', 'codex', 'deepseek')}
        self.chat = groupchat.GroupChat(folder=self.folder / 'work', members=self.members, models=FakeModels())
        self.home = homenet.Home(self.folder / 'home')
        self.home.open_page()
        self.chat.home_backend, self.chat.home_actions = self.home, ACTIONS
        self.events = []
        self.chat.on_event = lambda kind, data: self.events.append((kind, data))
        self.release = threading.Event()
        self.addCleanup(self.cleanup_engines)

    def cleanup_engines(self):
        self.release.set()
        self.chat.close()
        self.home.close()

    def wait_until(self, predicate):
        deadline = time.monotonic() + 5
        while not predicate() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(predicate())

    def timings(self):
        path = self.folder / 'home' / 'timing.jsonl'
        with self.home.lock:
            return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []

    def test_four_members_start_together_and_one_members_later_rounds_keep_fifo(self):
        entered = {m: threading.Event() for m in self.members}
        later = []
        for member, connector in self.members.items():
            def answer(_prompt, member=member):
                entered[member].set()
                self.release.wait(5)
                return tool('home_say', text=member)
            connector.answers.append(answer)
        self.members['claude'].answers.extend([
            lambda p: later.append('第二次' if '第二次' in p else '顺序错误') or '好。',
            lambda p: later.append('第三次' if '第三次' in p else '顺序错误') or '好。'])
        for member in self.members:
            self.chat.home_wake(member, '一起醒来')
        for event in entered.values():
            self.assertTrue(event.wait(3), 'A different member was blocked by the first home round')
        self.assertEqual(self.chat.home_running, set(self.members))
        self.chat.home_wake('claude', '第二次')
        self.chat.home_wake('claude', '第三次')
        self.assertEqual(len(self.members['claude'].prompts), 1)
        time.sleep(0.05)
        self.release.set()
        self.wait_until(lambda: len(self.timings()) == 6)
        self.assertEqual(later, ['第二次', '第三次'])
        self.assertTrue(self.chat.call_queue.empty())
        self.assertFalse(self.chat.call_workers)
        records = self.timings()
        second = next(r for r in records if r['reason'] == '第二次')
        self.assertGreaterEqual(second['queued'], 0.05)
        self.assertEqual({r['member'] for r in records}, set(self.members))
        self.assertFalse([e for kind, e in self.events if kind == 'error'])

    def test_a_running_work_call_does_not_hold_up_another_members_home_round(self):
        work_started, home_started, work_finished = threading.Event(), threading.Event(), threading.Event()
        work_order = []
        def work(*args):
            work_order.append(args[2])
            if len(work_order) == 1:
                work_started.set()
                self.release.wait(5)
            else:
                work_finished.set()
        self.members['gpt'].answers.append(lambda p: home_started.set() or '好。')
        with patch.object(self.chat, '_call_round', side_effect=work):
            self.chat.call_queue.put(('codex', 'claude', '工作交接', 1, self.chat.space_id, time.time(), {}))
            self.chat._call_worker_start()
            self.assertTrue(work_started.wait(3))
            self.chat.call_queue.put(('codex', 'deepseek', '下一棒', 1, self.chat.space_id, time.time(), {}))
            self.chat.home_wake('gpt', '用户在家说话')
            self.assertTrue(home_started.wait(3))
            self.assertEqual(work_order, ['工作交接'])
            self.release.set()
            self.assertTrue(work_finished.wait(3))
            self.assertEqual(work_order, ['工作交接', '下一棒'])
            self.wait_until(lambda: len(self.timings()) == 1)

    def test_a_queue_waiting_for_the_same_members_work_rechecks_closed_home(self):
        entry = {'task': '工作还没结束'}
        self.chat.busy['claude'] = entry
        self.members['gpt'].answers.append('我在。')
        self.chat.home_wake('claude', '工作忙时收到')
        self.chat.home_wake('gpt', '别人的工作不挡我')
        self.wait_until(lambda: len(self.timings()) == 1)
        self.assertEqual(self.members['claude'].prompts, [])
        self.home.leave_home()
        self.home.open_page()
        self.chat._free('claude', entry)
        self.wait_until(lambda: len(self.home.net('claude').db.execute('SELECT text FROM home_pending').fetchall()) == 1)
        self.assertEqual(self.members['claude'].prompts, [])

    def test_close_cancels_and_waits_for_every_home_worker_before_database_close(self):
        entered = {m: threading.Event() for m in ('claude', 'gpt')}
        for member in entered:
            def answer(_prompt, member=member):
                entered[member].set()
                self.release.wait(5)
                return tool('home_say', text='迟到的回复')
            self.members[member].answers.append(answer)
            self.chat.home_wake(member, '关闭测试')
        self.assertTrue(all(e.wait(3) for e in entered.values()))
        stop = self.chat._stop_calls
        with patch.object(self.chat, '_stop_calls', side_effect=lambda: stop(timeout=0.02)), \
                patch.object(self.chat.net, 'close', wraps=self.chat.net.close) as closed:
            self.chat.close()
            closed.assert_not_called()
        self.assertTrue(all(self.chat._cancel(m).is_set() for m in entered))
        self.assertEqual(self.chat.net.db.execute('SELECT 1').fetchone()[0], 1)
        self.release.set()
        self.assertTrue(stop(timeout=3))
        self.assertTrue(all(not w.is_alive() for w in self.chat.home_workers.values()))
        self.assertFalse([e for kind, e in self.events if kind == 'yard_output'])

    def test_free_does_not_recover_a_waking_already_taken_by_her_home_worker(self):
        entry = {'task': '工作'}
        self.chat.busy['claude'] = entry
        self.home.wake = self.chat.home_wake
        self.members['claude'].answers.append('收到。')
        taken = threading.Event()
        run = self.chat._home_round
        def held(*args, **kwargs):
            taken.set()
            self.release.wait(5)
            return run(*args, **kwargs)
        with patch.object(self.chat, '_home_round', side_effect=held), \
                patch.object(self.home, 'recover_wakes', wraps=self.home.recover_wakes) as recover:
            self.home.wake_event('claude', 'addressed', {'message': 1}, '有人找你', 'message', '1')
            self.assertTrue(taken.wait(3))
            self.chat._free('claude', entry)
            recover.assert_not_called()
            self.assertTrue(self.chat.home_queues['claude'].empty())
            self.release.set()
            self.wait_until(lambda: len(self.timings()) == 1)
        self.assertEqual(len(self.members['claude'].prompts), 1)
        self.assertEqual(self.home.wake_events('claude')[0]['status'], 'delivered')

    def test_timing_keeps_refusal_reasons_and_does_not_count_find_as_a_mistake(self):
        answers = ['```' + tool('home_say', text='例子') + '```',
                   '<家中工具>{坏 JSON}</家中工具>',
                   tool('home_do', steps=['客厅']),
                   tool('home_do', steps=[{'act': '不存在的动作'}]),
                   tool('home_find', what='挥手')]
        for number, answer in enumerate(answers):
            self.members['claude'].answers.extend([answer, '好。'])
            self.chat._home_round('claude', '拒绝测试' + str(number))
        records = self.timings()
        for record, message in zip(records, ('写法没认出来', '不是 JSON 对象', '每一步写成', '没有这个动作')):
            self.assertEqual(record['asked_again'], 1)
            self.assertIn(message, record['refusals'][0])
        self.assertEqual(records[-1]['asked_again'], 1)
        self.assertEqual(records[-1]['refusals'], [])

    def test_an_idle_existing_home_worker_does_not_prevent_lost_callback_recovery(self):
        self.members['claude'].answers.extend(['先醒一次。', '找我的事收到。'])
        self.chat.home_wake('claude', '先醒一次')
        self.wait_until(lambda: len(self.timings()) == 1 and self.chat.home_queues['claude'].unfinished_tasks == 0)
        self.home.wake = lambda *args, **kwargs: None
        self.home.wake_event('claude', 'addressed', {'message': 1}, '找你的事', 'message', '1')
        self.home.wake = self.chat.home_wake
        entry = {'task': '结束工作'}
        self.chat.busy['claude'] = entry
        self.chat._free('claude', entry)
        self.wait_until(lambda: len(self.timings()) == 2)
        self.assertEqual(self.home.wake_events('claude')[0]['status'], 'delivered')


if __name__ == '__main__':
    unittest.main()
