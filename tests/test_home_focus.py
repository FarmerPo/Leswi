"""A stretch of focus at home (user 2026-11-14, the home route's tenth piece; homefocus.py).

Real Home/HomeRound/GroupChat code; the model's answers are scripted, so this is not real-member or window acceptance.
Every database lives in the system temporary directory.
"""
import json
import pathlib
import tempfile
import unittest
from collections import deque
from unittest.mock import patch

from memorynet import chapters, groupchat, homecall, homefocus, homenet, homeuser, paths
from tests.test_caretaker import FakeModels

ACTIONS = ['挥手', '坐下']
BOOK = '示例书'  # the yard's sample book: 9 pages, page 2 starts with 第一页


def tool(name, **arguments):
    return '<家中工具>' + json.dumps({'name': name, 'arguments': arguments}, ensure_ascii=False) + '</家中工具>'


class Member:
    """Answers in order; an answer may be a callable (prompt, cancelled) -> text, or raise."""
    def __init__(self):
        self.label, self.prompts, self.answers = 'Claude', [], deque()

    def send(self, prompt, cancelled=None):
        self.prompts.append(prompt)
        if not self.answers:
            raise AssertionError('Unexpected model invocation')
        answer = self.answers.popleft()
        return answer(prompt, cancelled) if callable(answer) else answer

    def status(self):
        return True, '隔离测试成员'


class FocusToolTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-home-focus-', dir=tempfile.gettempdir())
        self.addCleanup(temp.cleanup)
        self.home = homenet.Home(pathlib.Path(temp.name), wake=lambda *args: None)
        self.addCleanup(self.home.close)
        self.home.open_page()
        self.call = homecall.HomeRound(self.home, 'claude', ACTIONS)

    def focus_list(self):
        row = self.home.net('claude').db.execute('SELECT focus FROM home_plan WHERE id=1').fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def test_what_is_refused_starts_nothing(self):
        for args, said in [({'about': '看看'}, 'home_wait'), ({'how': '等', 'about': '等走到'}, 'home_wait'),
                           ({'how': '想'}, 'about'), ({'how': '读书', 'about': '读', 'book': '没有这本'}, '院子里的一天'),
                           ({'how': '想', 'about': '记忆', 'interrupt': '随便'}, '勿扰'), ({'continue': True}, '没有')]:
            text = self.call.run('home_focus', args)
            self.assertTrue(text.startswith('错误'), text)
            self.assertIn(said, text)
        self.assertIsNone(homefocus.current(self.home.net('claude')))
        self.assertFalse(self.call.suspended)

    def test_starting_sets_who_may_wake_her_on_her_one_list(self):
        self.assertIn('开始专心', self.call.run('home_focus', {'how': '想', 'about': '记忆是什么'}))
        self.assertTrue(self.call.suspended and self.call.focused)
        self.assertEqual(self.focus_list(), ['user', 'world'])  # default: the user and the world (daylight, dark)
        self.assertEqual(self.home.happened('addressed', 'gpt', 'GPT对Claude说：来玩', target='claude'), [])  # waits
        self.assertEqual(self.home.happened('weather', 'world', '天黑了', perceivers={'claude': '看见'}), ['claude'])
        self.call.run('home_focus', {'how': '想', 'about': '记忆是什么', 'interrupt': '勿扰'})
        self.assertEqual(self.focus_list(), [])
        self.assertEqual(self.home.happened('weather', 'world', '天亮了', perceivers={'claude': '看见'}), [])
        self.assertEqual(self.home.happened('addressed', 'user', '用户对Claude说：在想什么', target='claude'), [])
        self.assertTrue(homeuser.user_did(self.home, 'touched', 'claude', '摸了摸Claude的头',
                                          {'claude': '看见'}))  # a touch from the user: always
        self.call.run('home_focus', {'how': '想', 'about': '记忆是什么', 'interrupt': '可以打断'})
        self.assertIsNone(self.focus_list())
        self.assertEqual(self.home.happened('addressed', 'gpt', 'GPT对Claude说：来玩', target='claude'), ['claude'])

    def test_the_tool_text_lists_the_books_but_no_motion_names(self):
        text = json.dumps(homecall.tools(ACTIONS), ensure_ascii=False)
        self.assertIn('《院子里的一天》', text)
        self.assertIn('home_focus', homecall.instruction())


class FocusRunTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-home-focus-run-', dir=tempfile.gettempdir())
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name)
        for target in (paths, groupchat):
            patcher = patch.object(target, 'APP_DATA' if target is paths else 'data_dir',
                                   self.folder if target is paths else (lambda: self.folder))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.member = Member()
        self.chat = groupchat.GroupChat(folder=self.folder / 'work', members={'claude': self.member}, models=FakeModels())
        self.home = homenet.Home(self.folder / 'home', wake=lambda *args: self.chat.home_wake(*args))
        self.addCleanup(self.home.close)
        self.home.open_page()
        self.chat.home_backend, self.chat.home_actions = self.home, list(ACTIONS)
        patcher = patch.object(self.chat, '_home_worker_start')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.chat.close)
        self.brakes = []
        self.home.on_brake = self.brakes.append
        self.chat.on_event = lambda kind, data: None
        self.net = self.home.net('claude')

    def queued(self):
        items = []
        while not self.chat.home_queues['claude'].empty():
            items.append(self.chat.home_queues['claude'].get_nowait()['reason'])
        return items

    def mine(self):
        ids = [r[0] for r in self.net.db.execute("SELECT id FROM originals WHERE speaker='ai' ORDER BY id")]
        return [self.net.care_original_text(i) for i in ids]

    def test_reading_goes_on_page_by_page_until_she_says_done(self):
        self.member.answers.extend([
            '想读会儿书。' + tool('home_focus', how='读书', about='读完这本', book='院子里的一天'),
            '封面。' + tool('focus_on', note='刚开始', page=2),
            '向日葵先醒。' + tool('focus_on', note='第一页讲早上', page=3),
            '读完了。' + tool('focus_done', note='记得是下次还能接上。')])
        self.chat._home_round('claude', '用户在家里对你说话')
        self.assertEqual(len(self.member.prompts), 4)  # one waking, then three steps of one stretch
        self.assertIn('第 1/9 页', self.member.prompts[1])
        self.assertIn('第 2/9 页', self.member.prompts[2])
        self.assertIn('向日葵', self.member.prompts[2])  # the page itself, as she goes
        self.assertIn('第一页讲早上', self.member.prompts[3])  # her own note carries her on
        self.assertIn('（专心做完）读书：读完这本\n笔记：记得是下次还能接上。', self.mine())
        self.assertIsNone(homefocus.current(self.net))
        self.assertEqual(self.net.db.execute('SELECT page FROM home_bookmarks WHERE book=?', (BOOK,)).fetchone()[0], 2)
        self.assertEqual(self.queued(), ['专心的事做完了'])  # woken at the end, with what waited
        self.assertIsNone(self.net.db.execute('SELECT focus FROM home_plan WHERE id=1').fetchone()[0])
        # the next time she reads it, it opens where she was
        homefocus.begin(self.home, 'claude', {'how': '读书', 'about': '再读', 'book': BOOK})
        self.assertIn('第 3/9 页', homefocus.step_prompt(homefocus.current(self.net), ''))

    def test_a_member_waits_but_the_user_interrupts_at_once_and_she_goes_on_later(self):
        def gpt_then_user(prompt, cancelled):
            self.assertEqual(self.home.happened('addressed', 'gpt', 'GPT对Claude说：拍照吗', target='claude'), [])
            self.assertFalse(cancelled.is_set())  # a member finding her waits for the end
            woken = self.home.happened('addressed', 'user', '用户对Claude说：吃饭了', target='claude')
            for member in woken:
                homenet.call_wake(self.home.wake, member, '用户在家里对你说话', 0)
            self.assertTrue(cancelled.is_set())  # the user's words stop the call under way
            raise RuntimeError('stopped')
        self.member.answers.extend([
            tool('home_focus', how='想', about='家是什么'),
            '先想想。' + tool('focus_on', note='家是有人等你的地方'),
            gpt_then_user])
        self.chat._home_round('claude', '闹钟')
        focus = homefocus.current(self.net)
        self.assertEqual((focus['status'], focus['note']), ('paused', '家是有人等你的地方'))  # how far she got, kept
        self.assertTrue(any(t.startswith('（专心停下）被打断了') for t in self.mine()))
        self.assertEqual(self.queued(), ['用户在家里对你说话'])
        self.assertEqual(self.brakes, [])
        # the waking that interrupted her: what waited and where she stopped are in front of her
        self.member.answers.extend([tool('home_focus', **{'continue': True}),
                                    '接着想。' + tool('focus_done', note='家是有人等你回来的地方。')])
        self.chat._home_round('claude', '用户在家里对你说话')
        waking = self.member.prompts[3]
        self.assertIn('【停在半路的专心】', waking)
        self.assertIn('家是有人等你的地方', waking)
        self.assertIn('GPT对我说：拍照吗', waking)
        self.assertIn('家是有人等你的地方', self.member.prompts[4])  # picked up where she stopped
        self.assertEqual(self.queued(), ['专心的事做完了'])

    def test_going_round_in_place_is_stopped_but_no_length_is(self):
        same = '还是这样想。' + tool('focus_on', note='一样')
        self.member.answers.extend([tool('home_focus', how='想', about='绕圈'), same, same, same, same])
        self.chat._home_round('claude', '闹钟')
        self.assertEqual(len(self.member.prompts), 1 + 1 + homefocus.IDLE)  # the first one moved; then three in place
        self.assertEqual(homefocus.current(self.net)['status'], 'paused')
        self.assertEqual(len(self.brakes), 1)
        self.assertIn('原地打转', self.brakes[0]['text'])
        self.assertEqual(self.queued(), [])  # a fault is said in the window, it wakes nobody

    def test_a_long_stretch_that_moves_on_is_never_cut(self):
        steps = [f'第 {i} 步。' + tool('focus_on', note=f'想到第 {i} 层') for i in range(40)]
        self.member.answers.extend([tool('home_focus', how='想', about='很长的问题')] + steps +
                                   [tool('focus_done', note='想通了。')])
        self.chat._home_round('claude', '闹钟')
        self.assertEqual(len(self.member.prompts), 42)
        self.assertEqual(self.brakes, [])
        self.assertIn('（专心做完）想问题：很长的问题\n笔记：想通了。', self.mine())

    def test_calls_failing_again_and_again_stop_it_with_progress_kept(self):
        def broken(prompt, cancelled):
            raise RuntimeError('网络断了')
        self.member.answers.extend([tool('home_focus', how='上网', about='查查向日葵'),
                                    tool('focus_on', note='查到一半')] + [broken] * homefocus.FAILS)
        with patch.object(homefocus, 'RETRY_SECONDS', 0):
            self.chat._home_round('claude', '闹钟')
        self.assertIn(homefocus.WEB_HOW, self.member.prompts[1])  # the web: her own search, look only
        focus = homefocus.current(self.net)
        self.assertEqual((focus['status'], focus['note']), ('paused', '查到一半'))
        self.assertEqual(len(self.brakes), 1)
        self.assertIn('没调用成功', self.brakes[0]['text'])

    def touch(self):
        self.assertTrue(homeuser.user_did(self.home, 'touched', 'claude', '摸了摸Claude的头', {'claude': '看见'}))

    def test_a_touch_before_the_stretch_has_its_signal_still_interrupts_it(self):
        def starting(prompt, cancelled):
            self.touch()  # queued while the waking round is still going, before homefocus.run registers its signal
            return tool('home_focus', how='想', about='来不及开始')
        self.member.answers.append(starting)
        self.chat._home_round('claude', '闹钟')
        self.assertEqual(len(self.member.prompts), 1)  # no step of the stretch was called
        self.assertEqual(homefocus.current(self.net)['status'], 'paused')
        self.assertTrue(any(t.startswith('（专心停下）被打断了') for t in self.mine()))
        self.assertEqual(len(self.queued()), 1)

    def test_an_answer_coming_back_as_she_is_interrupted_is_not_taken_as_done(self):
        def done_but_touched(prompt, cancelled):
            self.touch()
            self.assertTrue(cancelled.is_set())
            return '想完了。' + tool('focus_done', note='晚到的笔记')  # the call came back anyway
        self.member.answers.extend([tool('home_focus', how='想', about='同时'),
                                    '先想。' + tool('focus_on', note='想到一半'), done_but_touched])
        self.chat._home_round('claude', '闹钟')
        focus = homefocus.current(self.net)
        self.assertEqual((focus['status'], focus['note']), ('paused', '想到一半'))
        self.assertFalse(any('晚到的笔记' in t for t in self.mine()))
        self.assertEqual(len(self.queued()), 1)  # the touch only, no "done" waking

    def test_tools_failing_again_and_again_stop_it_though_the_words_change(self):
        wrong = [f'换个说法第 {i} 次。' + tool('focus_on', page=99) for i in range(homefocus.FAILS)]
        self.member.answers.extend([tool('home_focus', how='读书', about='翻页', book=BOOK)] + wrong +
                                   ['还有' + tool('focus_on', page=98)])
        self.chat._home_round('claude', '闹钟')
        self.assertEqual(len(self.member.prompts), 1 + homefocus.FAILS)
        self.assertEqual(homefocus.current(self.net)['status'], 'paused')
        self.assertEqual(len(self.brakes), 1)
        self.assertIn('工具都没用成', self.brakes[0]['text'])
        self.assertEqual(self.queued(), [])

    def test_no_tool_again_and_again_is_a_failing_tool_too(self):
        self.member.answers.extend([tool('home_focus', how='想', about='不写工具')] +
                                   [f'只说话第 {i} 次。' for i in range(homefocus.FAILS)])
        self.chat._home_round('claude', '闹钟')
        self.assertEqual(len(self.member.prompts), 1 + homefocus.FAILS)
        self.assertIn('工具都没用成', self.brakes[0]['text'])

    def test_each_step_carries_who_she_is_the_same_every_time(self):
        chapters.take_identity(self.net, 'claude', '<我是谁>我是在院子里看书的那个。</我是谁>')
        self.member.answers.extend([tool('home_focus', how='想', about='我是谁'),
                                    '一。' + tool('focus_on', note='第一层'), '二。' + tool('focus_done', note='完')])
        self.chat._home_round('claude', '闹钟')
        first, second = self.member.prompts[1], self.member.prompts[2]
        self.assertIn('我是在院子里看书的那个。', first)
        head = first[:first.index('你在家，正在专心')]
        self.assertTrue(head.startswith('【记忆】'))
        self.assertTrue(second.startswith(head))  # taken once: the same, so the prompt does not grow

    def test_the_home_closing_stops_it_half_way_and_wakes_nobody(self):
        def closing(prompt, cancelled):
            self.home.leave_home('closed')
            self.assertTrue(cancelled.is_set())
            raise RuntimeError('stopped')
        self.member.answers.extend([tool('home_focus', how='想', about='关门'), closing])
        self.chat._home_round('claude', '闹钟')
        self.assertEqual(homefocus.current(self.net)['status'], 'paused')
        self.assertTrue(any(t.startswith('（专心停下）家关上了') for t in self.mine()))
        self.assertEqual(self.queued(), [])


    def test_a_stretch_left_going_on_by_a_run_that_ended_is_told_as_stopped(self):
        homefocus.begin(self.home, 'claude', {'how': '想', 'about': '没想完的事'})  # Leswi ended under it
        self.member.answers.append('先不接着了。')
        self.chat._home_round('claude', '闹钟')
        self.assertIn('【停在半路的专心】', self.member.prompts[0])
        self.assertIn('没想完的事', self.member.prompts[0])
        self.assertEqual(homefocus.current(self.net)['status'], 'paused')
        self.assertTrue(any(t.startswith('（专心停下）软件关掉过一次') for t in self.mine()))


if __name__ == '__main__':
    unittest.main()
