import json
import pathlib
import re
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import MemoryNet
from memorynet.groupchat import GroupChat
from test_caretaker import FakeModels
from test_fetch import Scripted


class Echo:
    label = 'Codex'

    def __init__(self, reply='好的。'):
        self.reply, self.prompts = reply, []

    def send(self, prompt, cancelled=None):
        self.prompts.append(prompt)
        return self.reply

    def status(self):
        return True, '可用'


class Base(unittest.TestCase):
    def make(self, members):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.folder = pathlib.Path(t.name) / 'c'
        chat = GroupChat(self.folder, members=members, models=FakeModels(), autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        return chat

    def recent_block(self, prompt):
        return '\n'.join(prompt.recent)  # version 0.2: the last rounds, as layers.Layered keeps them


class SettingsTests(Base):
    def test_defaults_and_they_travel_with_the_container(self):
        chat = self.make({'codex': Echo()})
        self.assertEqual({k: chat.net.setting(k) for k in chat.net.DEFAULTS},
                         # 2026-10-31: recent chat by rounds, and the record opened wider to the members (user decision);
                         # expanding cards, the old own-history share and sinking went with the card net
                         {'recent_count': 10, 'recent_chars': 0, 'message_chars': 4000, 'memory_chars': 3000, 'memory_chars_max': 6000, 'dev_mode': 0,
                          'recent_rounds': 4, 'fetch_rounds': 4, 'fetch_cli_calls': 12, 'fetch_search': 4, 'fetch_originals': 12, 'gallery_mb': 2048})
        chat.net.set_setting('recent_count', 25)
        chat.net.set_setting('fetch_cli_calls', 17)
        chat.net.save()
        again = MemoryNet(self.folder)
        self.addCleanup(again.db.close)
        self.assertEqual(again.setting('recent_count'), 25)
        self.assertEqual(again.setting('fetch_cli_calls'), 17)
        self.assertEqual(again.setting('fetch_rounds'), 4)
        with self.assertRaises(ValueError):
            chat.net.set_setting('recent_count', -1)

    def test_recent_rounds_decide_how_much_chat_goes_out(self):
        # By rounds since 2026-10-31: a round is a user message and every reply to it.
        member = Echo()
        chat = self.make({'codex': member})
        chat.caretaker.chapters.place_pending = lambda *a, **k: 0  # the rounds setting alone (whole chapter: test_chapters)
        for i in range(30):
            chat.net.record('user', f'第{i}句')
        # 25 rounds: one of them ("现在", sent in the first step) has a reply, so 26 lines; 0 turns recent chat off
        for count, expect in ((10, 10), (25, 26), (0, 0)):
            with self.subTest(count=count):
                chat.net.set_setting('recent_rounds', count)
                chat.send('现在')
                block = self.recent_block(member.prompts[-1])
                heads = re.compile(r'(用户|我)（\d\d:\d\d）：')  # with the time it was said since 2026-11-02
                self.assertEqual(len([x for x in block.splitlines() if heads.match(x)]), expect)  # one line each

    def test_long_messages_are_cut_with_a_way_back_to_the_full_text(self):
        member = Echo()
        chat = self.make({'codex': member})
        long_id = chat.net.record('user', '长' * 5000)
        chat.net.set_setting('message_chars', 100)
        chat.send('看看')
        block = self.recent_block(member.prompts[-1])
        self.assertIn(f'已截断，全文 5000 字，可按原话 #{long_id} 取全文', block)
        self.assertNotIn('长' * 101, block)

    def test_total_budget_keeps_the_newest_messages(self):
        member = Echo()
        chat = self.make({'codex': member})
        for i in range(10):
            chat.net.record('user', f'消息{i}' + '字' * 50)
        chat.net.set_setting('recent_chars', 200)
        chat.send('看看')
        block = self.recent_block(member.prompts[-1])
        self.assertIn('消息9', block)
        self.assertNotIn('消息0', block)
        self.assertLessEqual(len(block), 260)

    def test_the_memory_budget_is_applied(self):
        # Bookmarks since 2026-10-31: twenty long ones on the same words never stretch past the most.
        member = Echo()
        chat = self.make({'codex': member})
        net = chat.net
        for i in range(20):
            rnd = net.record('user', f'地图规则{i}')
            chapter = net.db.execute("INSERT INTO chapters(title, covers, first_round, last_round, rounds, written, created, updated) "
                                     "VALUES(?,?,?,?,1,1,'','')", (f'地图规则{i}', json.dumps(['说明' * 80]), rnd, rnd)).lastrowid
            net.db.execute('INSERT INTO chapter_rounds VALUES(?,?)', (chapter, rnd))
            net.db.execute('INSERT INTO chapter_index(rowid, words) VALUES(?,?)', (chapter, '地图 图规 规则'))
        net.set_setting('memory_chars', 800)
        net.set_setting('memory_chars_max', 1200)
        chat.send('地图规则')
        memory = member.prompts[-1].opening.split('之前聊过的')[1].split('\n\n')[0]  # version 0.2: one line per stage
        self.assertLessEqual(len(memory), 1200)  # what this round found may stretch the tray, never past the most
        self.assertIn('章没列出', memory)  # what did not fit is counted, never dropped in silence


class StatsTests(Base):
    def test_every_member_every_round_is_measured_with_the_settings_in_force(self):
        chat = self.make({'codex': Echo(), 'claude': Scripted('<取记忆>{"搜索":["地图"]}</取记忆>', '好。')})
        chat.net.set_setting('recent_count', 7)
        chat.send('地图怎么做')
        rows = {r['member']: dict(r) for r in chat.net.db.execute('SELECT * FROM round_stats')}
        self.assertEqual(set(rows), {'codex', 'claude'})
        self.assertEqual((rows['codex']['fetches'], rows['claude']['fetches']), (0, 1))
        self.assertGreater(rows['claude']['sent_chars'], rows['claude']['prompt_chars'])  # the fetch re-sent the prompt
        self.assertEqual(json.loads(rows['codex']['settings'])['recent_count'], 7)
        self.assertTrue(all(r['ok'] == 1 and r['corrected'] is None for r in rows.values()))

    def test_failures_are_measured_too(self):
        class Broken(Echo):
            def send(self, prompt, cancelled=None):
                raise RuntimeError('额度用完')
        chat = self.make({'codex': Broken()})
        chat.send('你好')
        self.assertEqual(chat.net.db.execute('SELECT ok FROM round_stats').fetchone()[0], 0)

    def test_a_round_the_user_stopped_is_not_a_failure(self):
        # user request 2026-10-28: four "failures" were all rounds the user stopped or ended by closing Leswi
        class Raises:
            def __init__(self, text):
                self.text, self.label = text, 'x'

            def send(self, prompt, cancelled=None, **o):
                raise RuntimeError(self.text)

            def status(self):
                return True, ''
        chat = self.make({'codex': Raises('已停止。'), 'claude': Raises('额度用完了'), 'gpt': Echo()})
        chat.send('一')
        chat.send('二')
        s = {r['member']: r for r in chat.stats_summary()}
        self.assertEqual((s['codex']['fail_rate'], s['codex']['stop_rate']), (0, 1))
        self.assertEqual((s['claude']['fail_rate'], s['claude']['stop_rate']), (1, 0))
        self.assertEqual((s['gpt']['fail_rate'], s['gpt']['stop_rate']), (0, 0))

    def test_summary_per_member(self):
        chat = self.make({'codex': Echo(), 'claude': Scripted('<取记忆>{"搜索":["x"]}</取记忆>', '好。', '好。')})
        chat.send('一')
        chat.send('二')
        summary = {r['member']: r for r in chat.stats_summary()}
        self.assertEqual(summary['claude']['n'], 2)
        self.assertAlmostEqual(summary['claude']['fetch_rate'], 0.5)
        self.assertAlmostEqual(summary['codex']['fetch_rate'], 0.0)
        self.assertEqual(summary['codex']['judged'], 0)  # the next message no longer judges a round (removed 2026-10-31)
        self.assertEqual(len(chat.stats_summary(last=1)), 2)


if __name__ == '__main__':
    unittest.main()
