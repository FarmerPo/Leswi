"""One line on what she did last on the other side, home or work (elsewhere.py; user 2026-11-19: "家里的你跟
工作上的你是同一个个体"). A pointer and one sentence, nothing carried over; it fades."""
import datetime
import pathlib
import tempfile
import types
import unittest

from memorynet import homenet
from memorynet.elsewhere import line as elsewhere
from memorynet.net import MemoryNet
from memorynet.prompt import PromptMixin
from tests.test_home_one_call import Base


def chapter(net, cid, title, first, line=''):
    with net.lock:
        net.db.execute("INSERT INTO chapters(id,title,first_round,last_round,rounds,written,created,updated,line) "
                       "VALUES(?,?,?,?,1,?,'','',?)", (cid, title, first, first, 1 if title else 0, line))
        net.db.execute('INSERT INTO chapter_rounds(chapter,round) VALUES(?,?)', (cid, first))
        net.db.commit()


class ElsewhereTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-elsewhere-')
        self.addCleanup(temp.cleanup)
        self.home = homenet.Home(pathlib.Path(temp.name) / 'home')
        self.addCleanup(self.home.close)
        self.work = MemoryNet(pathlib.Path(temp.name) / 'work', None)
        self.addCleanup(self.work.close)
        self.label = self.home.label

    def later(self, **kw):
        return datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(**kw)

    def test_work_gets_the_home_chapter_she_was_in_as_her_own(self):
        net = self.home.net('claude')
        first = self.home.record_input('claude', '醒来：用户走到Claude面前')
        net.record('ai', 'Claude说：你来啦', member='claude')
        chapter(net, 3, '和用户在院子里', first, '用户把Claude抱起来，夸Claude好看。')
        line = elsewhere(net, self.work, 'claude', self.label, '家里', now=self.later(minutes=40))
        self.assertEqual(line, '家里最近（40 分钟前）：第 3 章《和用户在院子里》：用户把我抱起来，夸我好看。')

    def test_before_a_bookmark_her_own_last_words_and_never_someone_elses(self):
        net = self.home.net('claude')
        self.home.record_input('claude', '醒来：下雨了')
        net.record('ai', 'Claude说：进屋躲雨吧', member='claude')
        line = elsewhere(net, self.work, 'claude', self.label, '家里', now=self.later(minutes=5))
        self.assertEqual(line, '家里最近（5 分钟前）：我最后说的：“我说：进屋躲雨吧”')
        self.assertEqual(elsewhere(net, self.work, 'gpt', self.label, '家里'), '')  # nothing of hers there

    def test_it_fades_after_two_chapters_here_or_a_day(self):
        net = self.home.net('claude')
        self.home.record_input('claude', '醒来：闹钟')
        net.record('ai', 'Claude说：起来了', member='claude')
        self.assertTrue(elsewhere(net, self.work, 'claude', self.label, '家里', now=self.later(hours=23)))
        self.assertEqual(elsewhere(net, self.work, 'claude', self.label, '家里', now=self.later(hours=25)), '')
        rounds = [self.work.record('user', f'第 {cid} 件事') for cid in (1, 2)]
        for cid, rnd in zip((1, 2), rounds):
            chapter(self.work, cid, f'事 {cid}', rnd)
        def begun(cid, at):
            with self.work.lock:
                self.work.db.execute('UPDATE originals SET created=? WHERE id=?', (at, rounds[cid - 1]))
                self.work.db.commit()
        begun(1, '2000-01-01T00:00:00+00:00')  # begun here before her home words: does not count
        begun(2, self.later(minutes=1).isoformat())
        self.assertTrue(elsewhere(net, self.work, 'claude', self.label, '家里', now=self.later(minutes=2)))
        begun(1, self.later(minutes=1).isoformat())  # two chapters lived here since
        self.assertEqual(elsewhere(net, self.work, 'claude', self.label, '家里', now=self.later(minutes=2)), '')

    def test_a_work_round_reads_only_a_home_net_already_open(self):
        # opening one starts its caretaker: not for one line every work round
        room = types.SimpleNamespace(home_backend=self.home, members={'claude': None, 'gpt': None}, net=self.work,
                                     label=self.label)
        self.assertEqual(PromptMixin.home_lately(room, 'claude'), '')
        self.assertEqual(self.home.nets, {})
        self.home.record_input('claude', '醒来：闹钟')
        self.home.net('claude').record('ai', 'Claude说：起来了', member='claude')
        self.assertIn('家里最近（刚才）：我最后说的', PromptMixin.home_lately(room, 'claude'))
        room.home_backend = None
        self.assertEqual(PromptMixin.home_lately(room, 'claude'), '')


class BothSidesTests(Base):
    """Real GroupChat and Home; the member's answers are scripted (not a real-member or real-window check)."""
    def test_waking_at_home_her_memory_ends_with_what_she_did_last_at_work(self):
        net = self.chat.net
        rnd = net.record('user', '把托盘做了')
        net.record('ai', 'Claude：托盘做好了。', member='claude')
        chapter(net, 9, '托盘', rnd, 'Claude做好了托盘，等发布。')
        self.member.answers.append('先坐着。')
        self.chat._home_round('claude', '用户在家里对你说话')
        memory = self.member.prompts[0].split('【记忆】')[1].split('【当前要做的事】')[0]
        self.assertIn('工作上最近（刚才）：第 9 章《托盘》：我做好了托盘，等发布。', memory)

    def test_a_work_prompt_carries_the_home_line_after_where_we_are(self):
        self.home.record_input('claude', '醒来：用户走过来')
        self.home.net('claude').record('ai', 'Claude说：你来啦', member='claude')
        prompt = str(self.chat.prompt('claude', ['claude'], '在吗', '', []))
        self.assertIn('家里最近（刚才）：我最后说的：“我说：你来啦”', prompt)

    def test_trace_labels_the_other_side_in_both_directions_without_copying_its_text(self):
        self.chat.net.set_setting('dev_mode', 1)
        work = self.chat.net
        rnd = work.record('user', '提到托盘')
        work.record('ai', 'Claude：托盘做好了。', member='claude')
        chapter(work, 9, '托盘', rnd, '等发布。')
        self.member.answers.append('先坐着。')
        self.chat._home_round('claude', '用户在家里对你说话')
        home_delivery = next(data for kind, data in self.events if kind == 'memory_delivery')
        self.assertTrue(home_delivery['home'])
        self.assertTrue(home_delivery['confirmed'])
        self.assertEqual(home_delivery['sources'][1], {'scope': 'work', 'cross': True, 'chapters': [9]})
        self.assertNotIn('托盘', repr(home_delivery))

        self.home.record_input('claude', '用户走过来')
        last = self.home.net('claude').record('ai', 'Claude：你来啦。', member='claude')
        self.member.answers.append('在。')
        self.chat.send('在吗', targets=['claude'])
        work_delivery = [data for kind, data in self.events if kind == 'memory_delivery'][-1]
        self.assertFalse(work_delivery['home'])
        self.assertTrue(work_delivery['confirmed'])
        self.assertEqual(work_delivery['sources'][1], {'scope': 'home', 'cross': True, 'originals': [last]})
        self.assertNotIn('你来啦', repr(work_delivery))
