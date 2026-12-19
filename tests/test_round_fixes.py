"""Fixes of 2026-11-06 (user: results over process, no chains): a fetch in a change round's final report never
reruns the build; chat text leaves approval to the card."""
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_groupchat  # the module, so its own tests are not collected here again


class Scripted:
    """A member that answers from a list, one reply per call, and keeps what each call was sent."""
    can_change_files = can_read_project = True

    def __init__(self, label, replies):
        self.label, self.replies, self.calls = label, list(replies), []

    def send(self, prompt, cancelled=None, **options):
        self.calls.append((str(prompt), options))
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]

    def status(self):
        return True, '可用'


class RoundFixTests(unittest.TestCase):
    make = test_groupchat.GroupChatTests.make

    def test_a_fetch_in_a_change_rounds_report_never_runs_the_build_again(self):
        member = Scripted('Codex', ['改好了，测试通过。<取记忆>{"搜索":["存档"]}</取记忆>'])
        chat, _ = self.make({'codex': member})
        with tempfile.TemporaryDirectory() as project:
            for block in ('<取记忆>{"搜索":["存档"]}</取记忆>', '<查资料>{"搜索":"存档"}</查资料>', '<取图>画廊1</取图>'):
                with self.subTest(block=block):
                    member.calls.clear()
                    member.replies = ['改好了，测试通过。' + block]
                    reply = chat.converse('codex', '改一下存档', project=project)
                    self.assertEqual(reply, '改好了，测试通过。')  # the finished work and its report stand
                    self.assertEqual(len(member.calls), 1)  # the change round ran once
        # a chat round still gets what she asked for, as before
        member.calls.clear()
        member.replies = ['<取记忆>{"搜索":["存档"]}</取记忆>', '找到了。']
        self.assertEqual(chat.converse('codex', '存档怎么做的'), '找到了。')
        self.assertEqual(len(member.calls), 2)

    def test_a_fetch_before_any_change_is_run_when_her_steps_are_tracked(self):
        # Found 2026-11-23: one line written before an attachment fetch, nothing changed yet; the fetch was dropped
        # and the round ended on that line.
        class Tracked(Scripted):
            reports_progress = True

            def __init__(self, label, replies, steps):
                super().__init__(label, replies)
                self.steps = list(steps)

            def send(self, prompt, cancelled=None, **options):
                if self.steps and options.get('progress'):
                    options['progress'](self.steps.pop(0))
                return super().send(prompt, cancelled, **options)

        block = '<取记忆>{"搜索":["存档"]}</取记忆>'
        with tempfile.TemporaryDirectory() as project:
            member = Tracked('Codex', ['两份一起取。' + block, '补好了。'], ['读 a.py'])
            chat, _ = self.make({'codex': member})
            chat.busy['codex'] = {}  # a real round has her entry; progress writes into it
            self.assertEqual(chat.converse('codex', '补一下', project=project), '补好了。')
            self.assertEqual(len(member.calls), 2)
            # once she has written, a fetch in the report is still taken out and the round is not run again
            member = Tracked('Codex', ['改好了。' + block, '不该再来'], ['修改项目文件 a.py'])
            chat, _ = self.make({'codex': member})
            chat.busy['codex'] = {}
            self.assertEqual(chat.converse('codex', '改一下', project=project), '改好了。')
            self.assertEqual(len(member.calls), 1)

    def test_a_mixed_language_refusal_leaves_the_card_waiting(self):
        # Codex review 2026-12-06: "不要 go ahead" and "Don't 确认开工 yet" were taken as the card's 同意.
        member = Scripted('Codex', ['好'])
        chat, events = self.make({'codex': member, 'claude': Scripted('Claude', ['好'])})
        user_id = chat.net.record('user', '改一下存档')
        request = {'id': 'r1', 'member': 'codex', 'label': 'Codex', 'what': '改存档',
                   'text': '改一下存档', 'user_id': user_id, 'files': None, 'project': ''}
        for text in ('不要 go ahead', "Don't 确认开工 yet", 'They approved.', 'Don\'t click “确认开工” yet.',
                     'What does “确认开工” do?', 'Claude approved.', "What does '确认开工' do?"):
            with self.subTest(text=text), patch.object(chat, 'continue_build') as build_round:
                chat.build_requests['r1'] = request
                chat.send(text)
                self.assertEqual(chat.build_requests, {'r1': request})
                build_round.assert_not_called()
        self.assertNotIn(('build_answered', {'id': 'r1'}), events)

    def test_card_only_approval_with_two_pending_requests(self):
        members = {'codex': Scripted('Codex', ['好']), 'claude': Scripted('Claude', ['好'])}
        chat, events = self.make(members)
        for key, member in members.items():
            task = f'请 {member.label} 查存档'
            chat.build_requests[key] = {'id': key, 'member': key, 'label': member.label, 'what': task,
                                        'text': task, 'user_id': chat.net.record('user', task), 'files': None, 'project': ''}
        started = threading.Event()
        with patch.object(chat, 'continue_build', side_effect=lambda *a, **k: started.set()) as run:
            for text in ('确认开工之后会改哪些文件？', '同意', 'Go ahead', '好的 go ahead', 'Codex go ahead'):
                with self.subTest(text=text):
                    chat.send(text)
                    self.assertEqual(set(chat.build_requests), set(members))
                    run.assert_not_called()
            chat.answer_build('codex', True)
            self.assertTrue(started.wait(5))
            self.assertEqual(run.call_args.args[:3], ('codex', '请 Codex 查存档', '请 Codex 查存档'))
        self.assertEqual(set(chat.build_requests), {'claude'})
        self.assertTrue(any(m.calls for m in members.values()))


if __name__ == '__main__':
    unittest.main()
