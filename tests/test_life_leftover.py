"""Today's words in a life chat are remembered the same day (Codex review 2026-12-04): what the bookmark says to keep in
mind reaches a proactive turn, and a chat the room has left still gets its bookmark once it has gone quiet."""
import datetime
import json
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import chapters, life_chapters, life_leftover, model_choices, web
from memorynet.groupchat import GroupChat
from memorynet.net import MemoryNet
from memorynet.spaces import Spaces
from memorynet.vectors import VectorIndex
from test_caretaker import FakeModels

NOTE = '大肥鱼上午在看番茄炒蛋的食谱'
BOOKMARK = json.dumps({'标题': '午饭', '讲了': ['聊了午饭'], '一句话': '聊了午饭吃什么',
                       '要记着的': [{'内容': NOTE, '原话': []}]}, ensure_ascii=False)


class Writer:
    writes_bookmarks = True

    def __init__(self, label):
        self.label, self.model, self.calls = label, 'test-writer', []

    def status(self):
        return True, '可用'

    def send(self, prompt, cancelled=None, **o):
        self.calls.append(prompt)
        return BOOKMARK


class LeftoverTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        for member, label in (('dafeiyu', '大肥鱼'), ('nuomi', '糯米')):
            folder = self.root / 'plugins' / member
            folder.mkdir(parents=True)
            (folder / 'plugin.json').write_text(json.dumps({'id': member, 'name': label, 'type': 'persona',
                                                            'model': 'deepseek'}), encoding='utf-8')
            (folder / 'persona.md').write_text('听用户说话。', encoding='utf-8')
        self.writer = Writer('DeepSeek')
        chat = GroupChat(members={'deepseek': self.writer}, models=FakeModels(), spaces=Spaces(self.root),
                         autosave_seconds=3600)
        for name in ('topics', 'self_life', 'diary', 'typing_typos'):
            chat.pulse.features(name, False)
        for member in ('dafeiyu', 'nuomi'):
            chat.plugins.set_state(member, True)
        chat.refresh_companions()
        self.app = web.WebApp(chat)
        chat.start()
        self.app.hub.put = lambda kind, data: None
        self.addCleanup(chat.close)
        self.room = chat.sibling
        # The offline writer now declares the model capabilities a real connection supplies.
        self.room.model_options['deepseek'] = [model_choices.option(self.writer.model, ('low', 'high'))]
        self.fish = chat.spaces.single_of('dafeiyu')['id']
        self.nuomi = chat.spaces.single_of('nuomi')['id']
        self.app.switch_to(self.fish)
        self.room.caretaker.chapters.online_paused_until = float('inf')  # only the writer under test writes

    def talk(self, net):
        net.record('user', '中午吃什么好')
        net.record('ai', '我在看番茄炒蛋的食谱，等下做', member='dafeiyu')
        for i in range(10):  # her words roll past the last eight lines a proactive turn sees
            net.record('user' if i % 2 else 'ai', f'后来又聊了别的 {i}', member='' if i % 2 else 'dafeiyu')

    def wait_settled(self, seconds=20):
        end = time.monotonic() + seconds
        while (self.room.leftover['timers'] or self.room.leftover['writing']) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(self.room.leftover['timers'] or self.room.leftover['writing'])

    def test_a_proactive_turn_reads_what_todays_bookmark_keeps_in_mind(self):
        net = self.room.net
        self.talk(net)
        builder = chapters.Builder(net, FakeModels(), VectorIndex(net.db, net.lock, 'chapter_vectors'))
        builder.place_pending()
        builder.online = lambda prompt, cancel=None: (BOOKMARK, 'deepseek')
        (chapter,) = [c for c, in net.db.execute('SELECT id FROM chapters')]
        self.assertTrue(builder.write(chapter))
        self.assertNotIn('食谱', chapters.line(net, chapter))  # the one-line summary leaves it out
        recent = '\n'.join(self.room._recent_lines(net))
        self.assertNotIn('食谱', recent)
        memories = self.room.memory_for('dafeiyu', '随便聊聊', net=net).text  # what companion_say gives her
        self.assertIn('番茄炒蛋的食谱', str(memories))
        with net.lock:  # yesterday's details stay in the bookmark only, as before
            net.db.execute("UPDATE life_chapter_days SET day='2000-01-01' WHERE chapter=?", (chapter,))
        self.assertNotIn('番茄炒蛋的食谱', str(self.room.memory_for('dafeiyu', '随便聊聊', net=net).text))

    def test_a_chat_left_before_it_went_quiet_is_bookmarked_without_coming_back(self):
        self.talk(self.room.net)
        folder = self.room.net.folder
        with patch.object(life_chapters, 'IDLE_SECONDS', 0), patch.object(life_leftover, 'MARGIN', 0.3):
            self.app.switch_to(self.nuomi)
            self.assertIn(self.fish, self.room.leftover['timers'])
            end = time.monotonic() + 20  # a borrowed net takes the timer off and puts it back: not yet settled then
            while not self.writer.calls and time.monotonic() < end:
                time.sleep(0.05)
            self.wait_settled()
        self.assertEqual(self.room.space_id, self.nuomi)  # never switched back
        self.assertEqual(len(self.writer.calls), 1)
        self.assertIn('番茄炒蛋', self.writer.calls[0])
        left = MemoryNet(folder, read_only=True)
        self.addCleanup(left.close)
        (chapter,) = [c for c, in left.db.execute('SELECT id FROM chapters')]
        self.assertTrue(chapters.title(left, chapter).endswith('午饭'))
        self.assertIn(NOTE, life_chapters.details(left.db, chapter)['details'])

    def test_coming_back_first_leaves_it_to_the_chat_itself(self):
        self.talk(self.room.net)
        with patch.object(life_leftover, 'MARGIN', 30):
            self.app.switch_to(self.nuomi)
            timer = self.room.leftover['timers'][self.fish]
            self.app.switch_to(self.fish)
        self.assertEqual(self.room.leftover['timers'], {})
        timer.join(2)
        self.assertFalse(timer.is_alive())
        self.assertEqual(self.writer.calls, [])

    def test_a_writer_at_work_gives_up_when_the_chat_is_opened(self):
        self.talk(self.room.net)
        entered = threading.Event()

        def slow(prompt, cancelled=None, **o):
            entered.set()
            cancelled.wait(20)
            raise RuntimeError('已停止')
        self.writer.send = slow
        with patch.object(life_chapters, 'IDLE_SECONDS', 0), patch.object(life_leftover, 'MARGIN', 0.1):
            self.app.switch_to(self.nuomi)
            self.assertTrue(entered.wait(10))
            started = time.monotonic()
            self.app.switch_to(self.fish)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual((self.room.leftover['timers'], self.room.leftover['writing']), ({}, {}))
        self.assertEqual(self.room.space_id, self.fish)

    def test_the_quiet_stretch_counts_from_the_last_word_not_from_leaving(self):
        self.talk(self.room.net)
        nine = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=9)).isoformat()
        with self.room.net.lock:
            self.room.net.db.execute('UPDATE originals SET created=?', (nine,))
        self.app.switch_to(self.nuomi)
        delay = self.room.leftover['timers'][self.fish].due - time.time()
        self.assertLess(delay, life_chapters.IDLE_SECONDS - 500)  # about one minute left, not ten more
        self.assertGreater(delay, 30)

    def test_borrowing_the_net_or_a_refused_switch_keeps_the_timer(self):
        self.talk(self.room.net)
        with patch.object(life_leftover, 'MARGIN', 60):
            self.app.switch_to(self.nuomi)
            with self.room._life_net(self.fish) as (net, life):  # a write into it while it is not open
                self.assertIsNone(life)
            self.assertIn(self.fish, self.room.leftover['timers'])
            self.room.space_holds = 1  # something still drawing here: the switch is refused
            with self.assertRaises(RuntimeError):
                self.room.switch_space(self.fish)
            self.room.space_holds = 0
            self.assertIn(self.fish, self.room.leftover['timers'])
            self.assertEqual(self.room.space_id, self.nuomi)

    def test_opening_a_life_chat_excludes_a_temporary_borrow_during_settle(self):
        self.app.switch_to(self.nuomi)
        settle = life_leftover.settle
        borrowed = []

        def check_settle(room, space_id=None):
            if space_id == self.fish:
                def try_borrow():
                    with room._try_life_lock() as held:
                        borrowed.append(held)
                contender = threading.Thread(target=try_borrow)
                contender.start()
                contender.join()
            return settle(room, space_id)

        with patch.object(life_leftover, 'settle', check_settle):
            self.room.switch_space(self.fish)
            self.room.switch_space(self.nuomi)
            work = self.room.sibling
            self.room.close_room()
            other = work.room(self.fish)
        self.assertEqual(other.space_id, self.fish)
        self.assertEqual(borrowed, [False, False])

    def test_borrowing_after_an_offline_attempt_keeps_the_retry(self):
        self.talk(self.room.net)
        ago = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=1)).isoformat()
        with self.room.net.lock:
            self.room.net.db.execute('UPDATE originals SET created=?', (ago,))

        def offline(*args, **kwargs):
            raise RuntimeError('模拟离线')

        self.writer.send = offline
        with patch.object(life_chapters, 'IDLE_SECONDS', 30), patch.object(life_leftover, 'MARGIN', 0.1):
            self.app.switch_to(self.nuomi)
            end = time.monotonic() + 10
            while time.monotonic() < end:
                timer = self.room.leftover['timers'].get(self.fish)
                if timer and timer.tries == life_leftover.TRIES - 1:
                    break
                time.sleep(0.02)
            else:
                self.fail('后台整理离线后没有排定重试')
            with self.room._life_net(self.fish):
                pass
            retry = self.room.leftover['timers'][self.fish]
            self.assertEqual(retry.tries, timer.tries)
            self.assertAlmostEqual(retry.due, timer.due, delta=0.1)

            with self.room._life_net(self.fish) as (net, _):
                net.record('ai', '有新的聊天内容', member='dafeiyu')
            refreshed = self.room.leftover['timers'][self.fish]
            self.assertEqual(refreshed.tries, life_leftover.TRIES)
            self.assertGreater(refreshed.due, time.time() + 25)

    def test_a_writer_that_does_not_stop_keeps_the_chat_closed_until_it_has(self):
        self.talk(self.room.net)
        entered, release = threading.Event(), threading.Event()

        def stuck(prompt, cancelled=None, **o):  # like the local model: deaf to the cancel
            entered.set()
            release.wait(20)
            return BOOKMARK
        self.writer.send = stuck
        with patch.object(life_chapters, 'IDLE_SECONDS', 0), patch.object(life_leftover, 'MARGIN', 0.1), \
                patch.object(life_leftover, 'JOIN_SECONDS', 0.5):
            self.app.switch_to(self.nuomi)
            self.assertTrue(entered.wait(10))
            with self.assertRaisesRegex(RuntimeError, '后台整理'):
                self.room.switch_space(self.fish)
            self.assertEqual(self.room.space_id, self.nuomi)  # the net is not opened beside the writer
            self.assertIn(self.fish, self.room.leftover['writing'])
            release.set()
            end = time.monotonic() + 10
            while self.room.leftover['writing'] and time.monotonic() < end:
                time.sleep(0.05)
            self.room.switch_space(self.fish)
        self.assertEqual(self.room.space_id, self.fish)
        self.assertEqual(self.room.leftover['timers'], {})

    def test_no_local_model_writes_behind_the_chat(self):
        self.talk(self.room.net)
        local = []
        with patch.object(self.room.models, 'chat_json', lambda prompt, **k: local.append(prompt)), \
                patch.object(self.room, '_writers', lambda life=None: []), \
                patch.object(life_chapters, 'IDLE_SECONDS', 0), patch.object(life_leftover, 'MARGIN', 0.1), \
                patch.object(life_leftover, 'TRIES', 1):
            self.app.switch_to(self.nuomi)
            self.assertIn(self.fish, self.room.leftover['timers'])
            self.wait_settled()
        self.assertFalse([p for p in local if '番茄' in p])


if __name__ == '__main__':
    unittest.main()
