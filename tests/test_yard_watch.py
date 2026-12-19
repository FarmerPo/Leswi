"""The home window's text monitor (web_yard.watch, user 2026-11-16): what it says comes from the software's own records."""
import json
import pathlib
import queue
import tempfile
import threading
import time
import unittest

from memorynet import web_yard


class FakeHome:
    def __init__(self, folder, open_=True, paused=False, desks=()):
        self.folder, self.lock, self.desks = pathlib.Path(folder), threading.Lock(), {m: {'since': 0} for m in desks}
        self._open, self._paused = open_, paused

    def is_open(self):
        return self._open

    def automation(self):
        return {'paused': self._paused, 'epoch': 0}


class FakeChat:
    def __init__(self, home, busy, cards=(), waiting=None):
        self.home_backend, self.busy, self.busy_lock = home, busy, threading.Lock()
        self.members = {'claude': None, 'codex': None, 'gpt': None, 'deepseek': None}
        self.home_queues = {m: queue.Queue() for m in self.members}
        for member, n in (waiting or {}).items():
            for _ in range(n):
                self.home_queues[member].put({})
        self.cards = list(cards)

    def label(self, member):
        return member.upper()

    def progress_state(self):
        return {'members': self.cards}


class YardWatchTests(unittest.TestCase):
    def test_each_member_is_shown_from_the_records(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as folder:
            (pathlib.Path(folder) / 'timing.jsonl').write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in [
                {'member': 'deepseek', 'reason': '旧的', 'at': now - 900, 'calls': [[0, 1]], 'end': 5},
                {'member': 'deepseek', 'reason': '用户在家里对你说话', 'at': now - 300, 'calls': [[0, 2], [3, 4]], 'end': 20,
                 'error': '超时'},
            ]) + '\nnot json\n' + json.dumps({'command': 'c1', 'member': 'deepseek', 'taken': now - 5}) + '\n', encoding='utf-8')
            home = FakeHome(folder, desks=['codex'])
            clock = {'reason': '用户摸了摸她的头', 'calls': [[0.1, 2.0]]}
            busy = {'claude': {'home': True, 'task': '在家收到指令回报', 'started': now - 12, 'clock': clock},
                    'codex': {'task': '坐垫', 'execution_id': 'e1'}}
            cards = [{'member': 'codex', 'execution': {'seconds': 90, 'activity': '正在跑测试：tests.test_yard_cache',
                                                      'title': '坐垫', 'pulse': {'kind': 'model', 'seconds': 7},
                                                      'inactive_seconds': 75}}]
            out = web_yard.watch(FakeChat(home, busy, cards, waiting={'claude': 2, 'gpt': 1}))
        rows = {r['member']: r for r in out['members']}
        self.assertTrue(out['home_open'])
        self.assertFalse(out['paused'])
        claude = rows['claude']
        self.assertEqual((claude['state'], claude['doing'], claude['calls'], claude['queued']), ('在家想事', '用户摸了摸她的头', 1, 1))
        self.assertAlmostEqual(claude['seconds'], 12, delta=2)
        codex = rows['codex']
        self.assertEqual((codex['state'], codex['thinking'], codex['quiet']), ('在桌前干活', 7, 75))
        self.assertIn('test_yard_cache', codex['doing'])
        self.assertEqual(rows['gpt']['state'], '排队')
        deepseek = rows['deepseek']
        self.assertEqual(deepseek['state'], '空闲')
        self.assertEqual((deepseek['last_home']['calls'], deepseek['last_home']['error']), (2, '超时'))
        self.assertAlmostEqual(deepseek['last_home']['ago'], 280, delta=3)

    def test_a_closed_or_missing_home_says_so(self):
        with tempfile.TemporaryDirectory() as folder:
            closed = web_yard.watch(FakeChat(FakeHome(folder, open_=False, paused=True), {}))
        self.assertFalse(closed['home_open'])
        self.assertTrue(closed['paused'])
        none = web_yard.watch(FakeChat(None, {}))
        self.assertFalse(none['home_open'])
        self.assertEqual({r['state'] for r in none['members']}, {'空闲'})

    def test_the_page_loads_the_monitor_outside_the_baked_yard(self):
        from memorynet import yard_cache
        yard = pathlib.Path(web_yard.__file__).with_name('webui') / 'yard'
        self.assertIn('src="./yard_watch.js"', (yard / 'dyn.html').read_text(encoding='utf-8'))
        self.assertNotIn('yard_watch.js', yard_cache.sources(yard))


if __name__ == '__main__':
    unittest.main()
