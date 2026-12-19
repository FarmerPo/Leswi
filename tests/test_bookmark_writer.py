"""Who writes bookmarks and when (GroupChat._online_writer, caretaker writer thread; audit 2026-10-31): never at
the same time as the user is answered, never blocking her own notes, never waiting forever on one call, and with
nobody connected the local model writes instead."""
import pathlib
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import chapters, connectors, layers, model_choices
from memorynet.groupchat import GroupChat
from test_caretaker import FakeModels

BOOKMARK = '{"标题":"存档","讲了":["存档"],"结果":"","一句话":"存档","推翻":[],"相关":[]}'


class Writer:
    writes_bookmarks = True
    billing = 'api'
    model = 'test-writer'

    def __init__(self, name, answer=BOOKMARK, ready=True, hold=0.0, fail=None):
        self.label, self.answer, self.ready, self.hold, self.fail = name, answer, ready, hold, fail
        self.calls, self.servers, self.effort = [], [], 'high'

    def status(self):
        return self.ready, '可用' if self.ready else '没登录'

    def send(self, prompt, cancelled=None, usage=None):
        self.calls.append({'effort': self.effort, 'plain': getattr(self, 'plain', False)})
        self.servers.append(getattr(self, 'mcp_servers', None))  # the list is shared with the copy that writes
        if self.hold and cancelled is not None and cancelled.wait(self.hold):
            raise RuntimeError('已停止')
        if self.fail:
            raise self.fail
        return self.answer


class WriterTests(unittest.TestCase):
    def make(self, members):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        chat = GroupChat(pathlib.Path(t.name) / 'c', members=members, models=FakeModels(), autosave_seconds=3600)
        self.addCleanup(chat.net.db.close)
        chat.model_options = {m: [model_choices.option(c.model, ('none', 'low', 'high'))]
                              for m, c in members.items() if isinstance(c, Writer)}
        return chat

    def test_same_channel_keeps_stable_order_with_minimum_thinking(self):
        members = {'claude': Writer('claude'), 'deepseek': Writer('deepseek')}
        chat = self.make(members)
        self.assertEqual(chat._online_writer('写书签'), (BOOKMARK, 'deepseek'))
        self.assertEqual(members['deepseek'].calls, [{'effort': 'low', 'plain': True}])  # thinking kept on, no tools
        self.assertEqual(members['deepseek'].effort, 'high')  # the user's own choice for her answers is untouched
        self.assertEqual(members['claude'].calls, [])

    def test_a_bookmark_takes_none_of_the_plugins_her_last_round_had(self):
        claude = Writer('claude')
        claude.mcp_servers = {'pxilab': {'url': 'https://example.invalid', 'tools': []}}  # left by her last round
        chat = self.make({'claude': claude})
        chat._online_writer('写书签')
        self.assertEqual(claude.servers, [{}])  # the copy that wrote it
        self.assertIn('pxilab', claude.mcp_servers)  # her own settings are untouched

    def test_with_nobody_logged_in_the_local_model_writes(self):
        chat = self.make({'claude': Writer('claude', ready=False), 'deepseek': Writer('deepseek', ready=False)})
        with self.assertRaises(chapters.NoWriter):
            chat._online_writer('写书签')

    def test_a_writer_answering_the_user_is_not_asked_and_all_busy_waits(self):
        members = {'claude': Writer('claude'), 'deepseek': Writer('deepseek')}
        chat = self.make(members)
        chat.busy['deepseek'] = '回答用户'
        self.assertEqual(chat._online_writer('写书签')[1], 'claude')
        chat.busy['claude'] = '回答用户'
        with self.assertRaises(chapters.Busy):
            chat._online_writer('写书签')
        self.assertEqual(members['deepseek'].calls, [])

    def test_one_call_that_hangs_is_given_up_and_the_next_writer_asked(self):
        members = {'claude': Writer('claude'), 'deepseek': Writer('deepseek', hold=30)}
        chat = self.make(members)
        chat.WRITE_SECONDS = 0.3
        started = time.monotonic()
        self.assertEqual(chat._online_writer('写书签')[1], 'claude')
        self.assertLess(time.monotonic() - started, 5)  # not the 30 seconds it would have hung

    def test_the_caretaker_stopping_gives_up_a_call_in_progress(self):
        chat = self.make({'deepseek': Writer('deepseek', hold=30)})
        cancel = threading.Event()
        threading.Timer(0.3, cancel.set).start()
        started = time.monotonic()
        with self.assertRaises(RuntimeError):
            chat._online_writer('写书签', cancel)
        self.assertLess(time.monotonic() - started, 5)

    def test_the_life_area_uses_only_the_models_its_companions_borrow(self):
        members = {'claude': Writer('claude'), 'deepseek': Writer('deepseek')}
        chat = self.make(members)
        persona = type('P', (), {'model_member': 'claude'})()
        chat.companions = {'dafeiyu': type('C', (), {'persona': persona})()}
        chat.in_life = lambda: True
        self.assertEqual(chat._writers(), ['claude'])  # never DeepSeek, whom no companion uses


class BackgroundWriterTests(unittest.TestCase):
    def test_writing_a_bookmark_never_holds_up_her_own_notes(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        from memorynet.caretaker import Caretaker
        from memorynet.net import MemoryNet
        net = MemoryNet(pathlib.Path(t.name) / 'c')
        care = Caretaker(net, FakeModels(), autosave_seconds=3600)
        entered, release = threading.Event(), threading.Event()

        def slow(prompt, cancel=None):  # an online call that takes minutes
            entered.set()
            release.wait(20)
            return BOOKMARK, 'deepseek'
        care.chapters.online = slow
        care.start()
        self.addCleanup(lambda: (release.set(), care.stop(save=False), net.db.close()))
        for i, words in enumerate(('存档 save.py 老是坏', '主角 立绘 画一张 翅膀', '背包 格子 不够')):
            net.record('user', words)
            net.record('ai', words + ' 好', member='codex')
        net.record('user', '下一句')
        care._chapters(40, 0)
        self.assertTrue(entered.wait(10))  # the writer thread is in its long call
        reply = net.record('ai', '我记一下', member='codex')
        care.observe_reply('codex', reply, [{'kind': 'self', 'title': '别急', 'body': '先看日志'}])
        deadline = time.monotonic() + 5
        while not chapters.own_notes(net, 'codex') and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([r['title'] for r in chapters.own_notes(net, 'codex')], ['别急'])  # while the call still runs
        self.assertFalse(release.is_set())


class SmallFixesTests(unittest.TestCase):
    def test_old_remarks_already_in_the_recent_rounds_are_counted_by_rounds(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        from memorynet.net import MemoryNet
        net = MemoryNet(pathlib.Path(t.name) / 'c')
        self.addCleanup(net.db.close)
        net.set_setting('recent_rounds', 2)
        first = net.record('user', '第一轮')
        second = net.record('user', '第二轮')
        replies = [net.record('ai', f'很长的一轮 {i}', member='codex') for i in range(30)]
        third = net.record('user', '第三轮')
        recent = net.care_recent_rounds()
        self.assertIn(second, recent)
        self.assertTrue(set(replies) <= set(recent))  # thirty replies in one round are still that round
        self.assertIn(third, recent)
        self.assertNotIn(first, recent)
        net.set_setting('recent_rounds', 0)
        self.assertEqual(net.care_recent_rounds(), [third])  # the message being answered is never an "old" remark

    def test_codex_measures_the_whole_command_line_as_windows_gets_it(self):
        prompt = layers.Layered('"' * 12000, user='你好')
        _, message = connectors.codex_parts(prompt)  # the text alone looks short enough
        line = lambda text: connectors.subprocess.list2cmdline(['codex.exe', '-c', 'developer_instructions=' +
                                                                connectors.json.dumps(text, ensure_ascii=False)])
        system, message = connectors.codex_parts(prompt, line=line)  # quoting doubles every quote: too long
        self.assertEqual(system, '')
        self.assertIn('"' * 12000, message)


if __name__ == '__main__':
    unittest.main()
