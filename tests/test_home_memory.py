"""At home she wakes up as herself (user 2026-11-10, "在家醒来带上她自己").

What is locked here:
  - her page and notes at home follow the source work network: written on either side, there on the other;
  - the page shows how much of it she has used ("353 / 800 字"); it holds up to 800 characters;
  - legacy home pages and notes with no work network stay archived instead of joining a current network;
  - her home net's rounds are placed into chapters and bookmarked by the work nets' caretaker, cut at 10 minutes;
  - an empty memory shows no control character.

Real Home/Caretaker/GroupChat code; local models and member answers are scripted, so this is not a real-window check.
Every database lives in the system temporary directory.
"""
import datetime
import pathlib
import tempfile
import time
import unittest

from memorynet import MemoryNet, chapters, homenet, own
from tests.test_caretaker import FakeModels
from tests.test_home_do_and_wait import tool
from tests.test_home_one_call import Base as OneCallBase

LABEL = lambda m: '用户' if m == 'user' else m.title()  # noqa: E731


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-home-memory-', dir=tempfile.gettempdir())
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.addCleanup(own.close_all)
        self.work = MemoryNet(self.root / 'development')
        self.addCleanup(self.work.close)
        own.bind(self.work, self.root, False, 'development')

    def home(self, **options):
        home = homenet.Home(self.root / 'home', label=LABEL, **options)
        self.addCleanup(home.close)
        if home.own_root is not None:
            home.work_spaces = lambda: ('development', 'game')
            for member in ('claude', 'codex'):
                home.connect_space(member, 'development', at_home=True)
        return home


class SameSelfTests(Base):
    def test_her_page_and_notes_are_the_work_ones_both_ways(self):
        page = '我' * 353
        chapters.take_identity(self.work, 'claude', f'<我是谁>{page}</我是谁>')
        chapters.add_note(self.work, 'claude', '改代码先查地图', '先跑代码地图。', None)
        home = self.home(own_root=self.root)
        text = chapters.memory(home.net('claude'), 'claude', '', LABEL).text
        self.assertIn('我自己写的（353 / 800 字）：\n' + page, text)
        self.assertIn('改代码先查地图：先跑代码地图。', text)
        net = home.net('claude')
        chapters.add_note(net, 'claude', '树下的书', '看到第三章。', net.record('ai', '（心里想）看书', member='claude'))
        chapters.take_identity(net, 'claude', '<我是谁>在家写的</我是谁>')
        self.assertIn('树下的书', [row['title'] for row in chapters.own_notes(self.work, 'claude')])
        self.assertNotIn('树下的书', chapters.memory(home.net('claude', 'game'), 'claude', '', LABEL).text)
        self.assertEqual(chapters.identity(self.work, 'claude'), '在家写的')
        self.assertNotIn('改代码先查地图', chapters.memory(home.net('codex'), 'codex', '', LABEL).text)  # hers alone

    def test_the_page_holds_eight_hundred_characters(self):
        chapters.take_identity(self.work, 'claude', '<我是谁>' + '字' * 900 + '</我是谁>')
        self.assertEqual(len(chapters.identity(self.work, 'claude')), 800)
        self.assertIn('（800 / 800 字）', chapters.identity_block(self.work, 'claude'))
        self.assertIn('最多 800 字', chapters.IDENTITY_HOW)

    def test_unassigned_legacy_home_memory_is_preserved_without_entering_work(self):
        before = self.home()  # her home net as it was: page and notes in it
        net = before.net('claude')
        chapters.take_identity(net, 'claude', '<我是谁>家里那一页</我是谁>')
        chapters.add_note(net, 'claude', '家里记的', '院子里有棵大树。', None)
        chapters.take_identity(before.net('codex'), 'codex', '<我是谁>Codex 家里那一页</我是谁>')
        before.close()
        chapters.take_identity(self.work, 'claude', '<我是谁>工作那一页</我是谁>')
        home = self.home(own_root=self.root)
        text = chapters.memory(home.net('claude'), 'claude', '', LABEL).text
        self.assertIn('工作那一页', text)
        self.assertNotIn('家里那一页', text)  # newer or not, the page she has at work stays
        self.assertNotIn('家里记的：院子里有棵大树。', text)
        self.assertEqual(chapters.identity(self.work, 'codex'), '')
        legacy = MemoryNet(self.root / 'home' / 'claude', read_only=True)
        self.addCleanup(legacy.close)
        self.assertEqual(chapters.identity(legacy, 'claude'), '家里那一页')
        self.assertEqual(chapters.own_notes(legacy, 'claude')[0]['body'], '院子里有棵大树。')


class ChapterTests(Base):
    def age(self, net, minutes):
        """Everything said so far happened `minutes` earlier."""
        with net.lock:
            for oid, created in net.db.execute('SELECT id, created FROM originals').fetchall():
                when = datetime.datetime.fromisoformat(created) - datetime.timedelta(minutes=minutes)
                net.db.execute('UPDATE originals SET created=? WHERE id=?', (when.isoformat(timespec='seconds'), oid))

    def test_home_rounds_are_cut_at_ten_minutes_and_bookmarked_by_the_caretaker(self):
        models = FakeModels()
        models.answers = [('', {'标题': '在树下看书', '讲了': ['在树下看书'], '结果': '', '一句话': '我在大树下看了一会儿书。'})]
        home = self.home(own_root=self.root, models=models)
        net = home.net('claude')
        self.assertIn(('claude', 'development'), home.keepers)
        home.waking('claude', '', '大树下。', '用户对Claude说：在干嘛呢')
        net.record('ai', '（心里想）我在树下看书。', member='claude')
        self.age(net, 30)
        home.waking('claude', '', '大树下。', '闹钟')
        net.record('ai', '（心里想）去书架换一本。', member='claude')
        self.age(net, 15)
        home.waking('claude', '', '书架前。', '用户对Claude说：回来啦')
        end = time.monotonic() + 20
        while time.monotonic() < end:
            with net.lock:
                placed = net.db.execute('SELECT count(*) FROM chapters').fetchone()[0]
                written = net.db.execute("SELECT count(*) FROM chapters WHERE title='在树下看书'").fetchone()[0]
            if placed >= 2 and written >= 1:
                break
            time.sleep(0.2)
        self.assertEqual(placed, 2)  # 30 minutes apart: two chapters; the newest round waits until it is finished
        self.assertGreaterEqual(written, 1)
        self.assertIn('在树下看书', chapters.memory(net, 'claude', '看书', LABEL).text)
        home.stop_keepers()
        self.assertEqual(home.keepers, {})


class EmptyMemoryTests(OneCallBase):
    def test_an_empty_memory_shows_no_control_character(self):
        self.member.answers.append(tool('home_say', text='我在呢', to='user'))
        self.chat._home_round('claude', '用户在家里对你说话')
        prompt = self.member.prompts[0]
        self.assertIn('【记忆】\n（没有带来记忆）', prompt)
        self.assertFalse([c for c in prompt if ord(c) < 32 and c not in '\n\t'])


if __name__ == '__main__':
    unittest.main()
