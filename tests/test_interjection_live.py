"""The user's interjection reaches a working member before her next step, not after the round (user 2026-11-13)."""
import base64
import json
import pathlib
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest.mock import patch

from memorynet import connectors, progress
from memorynet.connector_claude import claude_args
from memorynet.connectors import CLIConnector
from memorynet.gpt_tools import tool_loop
from memorynet.groupchat import GroupChat
from memorynet.spaces import Spaces
from tests.test_caretaker import FakeModels
from tests.test_attachments import PNG
from tests.test_groupchat import FakeMember


class FakeInbox:
    def __init__(self, items):
        self.items, self.got = list(items), []
        self.eid = 'e1'

    def take(self, skip=()):
        return [i for i in self.items if i[0] not in skip and i[0] not in self.got]

    def delivered(self, ids):
        self.got += list(ids)


class ToolLoopTests(unittest.TestCase):
    def test_chat_api_uses_its_existing_image_capability_for_interjections(self):
        from memorynet.connector_deepseek import APIMember
        for vision in (True, False):
            member = APIMember('deepseek', 'DeepSeek', 'https://example.invalid', 'test', None, vision=vision)
            inbox = FakeInbox([('p1', '补图', [('参考.png', PNG, 'png')])])
            token = progress.INBOX.set(inbox)
            try:
                with patch.object(member, '_call', return_value={'content': '收到'}) as call, \
                        patch('memorynet.connector_deepseek.mcp_list.for_request', return_value=[]):
                    member.send('开始')
            finally:
                progress.INBOX.reset(token)
            content = call.call_args.args[0]['messages'][-1]['content']
            if vision:
                self.assertEqual(content[0]['text'], progress.INTERJECTION + '补图')
                self.assertEqual(content[1]['image_url']['url'], 'data:image/png;base64,' + base64.b64encode(PNG).decode())
            else:
                self.assertIn('看不到图片内容', content)
            self.assertEqual(inbox.got, ['p1'])

    def test_image_reaches_next_responses_step(self):
        history = []
        inbox = FakeInbox([('p1', '看这里', [('参考.png', PNG, 'png')])])
        token = progress.INBOX.set(inbox)
        try:
            tool_loop(history, lambda no_tools: ('看到了', []), threading.Event(), responses=True)
        finally:
            progress.INBOX.reset(token)
        text, image = history[0]['content']
        self.assertEqual(text, {'type': 'input_text', 'text': progress.INTERJECTION + '看这里'})
        self.assertEqual(image, {'type': 'input_image', 'image_url': 'data:image/png;base64,' + base64.b64encode(PNG).decode()})
        self.assertEqual(inbox.got, ['p1'])

    def test_interjection_goes_with_the_next_request_and_is_confirmed_after_it(self):
        inbox = FakeInbox([])
        seen = []

        def request(no_tools):
            seen.append([m.get('content') for m in history if m.get('role') == 'user'])
            if len(seen) == 1:
                inbox.items.append(('r1', '改用方案二'))  # the user writes while the first step runs
                return {'content': '', 'tool_calls': [{'id': 'c1', 'function': {'name': 'read_file', 'arguments': '{}'}}]}
            self.assertEqual(inbox.got, [])  # confirmed only once the request carrying it came back
            return {'content': '好，改用方案二。'}
        history = [{'role': 'user', 'content': '开始'}]
        token = progress.INBOX.set(inbox)
        try:
            text = tool_loop(history, request, threading.Event(), lambda name, args: '内容')
        finally:
            progress.INBOX.reset(token)
        self.assertEqual(text, '好，改用方案二。')
        self.assertEqual(seen[0], ['开始'])
        self.assertEqual(seen[1][-1], progress.INTERJECTION + '改用方案二')
        self.assertEqual(inbox.got, ['r1'])

    def test_words_beside_a_handoff_do_not_come_back_after_the_user_takes_them_back(self):
        # Codex 2026-12-02: the corrected final answer still had the withdrawn analysis in front of it.
        inbox = FakeInbox([])
        steps = iter([{'content': '旧结论：选方案一。', 'tool_calls': [
                           {'id': 'c1', 'function': {'name': 'handoff', 'arguments': '{}'}}]},
                      {'content': '更正：改用方案二。'}])

        def request(no_tools):
            step = next(steps)
            if step['content'].startswith('旧'):
                inbox.items.append(('r1', '方案一不对，撤回'))
            return step
        token = progress.INBOX.set(inbox)
        try:
            text = tool_loop([], request, threading.Event(), lambda name, args: '已登记交接')
        finally:
            progress.INBOX.reset(token)
        self.assertEqual(text, '更正：改用方案二。')

    def test_without_an_inbox_nothing_changes(self):
        history = [{'role': 'user', 'content': '开始'}]
        self.assertEqual(tool_loop(history, lambda no_tools: {'content': '好'}, threading.Event()), '好')
        self.assertEqual(len(history), 1)


FAKE_CLI = textwrap.dedent('''
    import json, sys
    def out(event):
        sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\\n"); sys.stdout.flush()
    line = sys.stdin.readline()
    try:
        out(json.loads(line))
    except ValueError:
        pass  # a plain prompt (not live)
    out({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {}}]}})
    second = sys.stdin.readline()
    said = ""
    if second:
        message = json.loads(second)
        out(message)
        said = message["message"]["content"][0]["text"]
    out({"type": "assistant", "message": {"content": [{"type": "text", "text": "收到：" + said}]}})
    out({"type": "result", "result": "收到：" + said, "usage": {}})
    rest = sys.stdin.read()
    sys.exit(0 if rest == "" else 3)
''')


class ClaudeLiveTests(unittest.TestCase):
    def test_one_shot_claude_can_finish_after_the_old_wall_deadline(self):
        with tempfile.TemporaryDirectory(prefix='leswi-live-timeout-') as temp:
            root = pathlib.Path(temp)
            script = root / 'progress.py'
            script.write_text(textwrap.dedent('''
                import json, sys, time
                sys.stdin.read()
                for _ in range(4):
                    time.sleep(.45)
                    print(json.dumps({'type': 'user', 'message': {'content': [
                        {'type': 'tool_result', 'tool_use_id': 'file'}]}}), flush=True)
                print(json.dumps({'type': 'result', 'result': 'Done', 'usage': {}}), flush=True)
            '''), encoding='utf-8')
            member = CLIConnector('claude', exe=sys.executable, timeout=1.2)
            with patch.object(connectors, 'cli_args', return_value=[sys.executable, '-I', str(script)]), \
                    patch.object(member, 'workdir', return_value=root):
                self.assertEqual(member.send('请完成交付'), 'Done')

    def test_live_arguments(self):
        member = CLIConnector('claude')
        args = claude_args(member, 'out.txt', live=True)
        for flag in ('--input-format', '--replay-user-messages'):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index('--output-format') + 1], 'stream-json')
        self.assertNotIn('--replay-user-messages', claude_args(member, 'out.txt'))

    def run_fake(self, inbox, exe='claude.exe', program=FAKE_CLI, journal=None):
        temp = tempfile.TemporaryDirectory(prefix='leswi-live-')
        self.addCleanup(temp.cleanup)
        script = pathlib.Path(temp.name) / 'fake_cli.py'
        script.write_text(program, encoding='utf-8')
        member = CLIConnector('claude', exe=str(pathlib.Path(temp.name) / exe), timeout=60)
        token = progress.INBOX.set(inbox)
        try:
            with patch.object(connectors, 'cli_args', lambda exe, args, stdin=True: [sys.executable, '-I', str(script)] + list(args)), \
                    patch.object(CLIConnector, 'workdir', lambda self: pathlib.Path(temp.name)):
                return member.send('开始干活', journal=journal)
        finally:
            progress.INBOX.reset(token)

    def test_image_is_replayed_with_the_interjection(self):
        inbox = FakeInbox([('p1', '看这里', [('参考.png', PNG, 'png')])])
        program = FAKE_CLI.replace('out(message)', '''assert message["message"]["content"][2]["source"]["data"] == "%s"
    out(message)''' % base64.b64encode(PNG).decode())
        self.assertEqual(self.run_fake(inbox, program=program), '收到：' + progress.INTERJECTION + '看这里')
        self.assertEqual(inbox.got, ['p1'])

    def test_interjection_is_written_mid_work_and_confirmed_by_the_replay(self):
        inbox = FakeInbox([('r1', '换个做法')])
        started = time.monotonic()
        text = self.run_fake(inbox)
        self.assertEqual(text, '收到：' + progress.INTERJECTION + '换个做法')
        self.assertEqual(inbox.got, ['r1'])
        self.assertLess(time.monotonic() - started, 30)

    def test_interjection_after_a_result_while_a_background_probe_is_running(self):
        inbox = FakeInbox([])

        class FakeJournal:
            def event(self, _source, raw):
                if json.loads(raw).get('result') == '后台还在等':
                    inbox.items.append(('report', '先汇报'))
        program = FAKE_CLI.replace('second = sys.stdin.readline()', textwrap.dedent("""\
            out({"type":"user","tool_use_result":{"backgroundTaskId":"probe"}})
            out({"type":"result","result":"后台还在等","usage":{}})
            second = sys.stdin.readline()
            out({"type":"system","subtype":"task_notification","task_id":"probe","status":"completed"})"""))
        self.assertEqual(self.run_fake(inbox, program=program, journal=FakeJournal()),
                         '收到：' + progress.INTERJECTION + '先汇报')
        self.assertEqual(inbox.got, ['report'])

    def test_cmd_wrapper_reads_all_input_first_so_nothing_is_written_mid_work(self):
        inbox = FakeInbox([('r1', '换个做法')])
        text = self.run_fake(inbox, exe='claude.cmd') if sys.platform == 'win32' else None
        if text is not None:
            self.assertEqual(text, '收到：')
            self.assertEqual(inbox.got, [])


class ObservedLive(FakeMember):
    records_work = True
    can_read_project = True

    def __init__(self):
        super().__init__('Codex', reply='做完了')
        self.entered, self.gate, self.heard = threading.Event(), threading.Event(), []

    def send(self, prompt, cancelled=None, **options):
        self.prompts.append(prompt)
        self.entered.set()
        self.gate.wait(5)
        inbox = progress.INBOX.get()
        taken = inbox.take()
        self.heard += [text for _id, text in taken]
        for rid, _ in taken:
            inbox.offered(rid)
        self.sent.set()
        self.ack.wait(5)
        inbox.delivered([rid for rid, _text in taken])
        self.after.set()
        self.go_on.wait(5)
        return '做完了，也按插话改了'


class EngineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-live-engine-')
        self.addCleanup(temp.cleanup)
        root = pathlib.Path(temp.name)
        self.member = ObservedLive()
        self.member.after, self.member.go_on = threading.Event(), threading.Event()
        self.member.sent, self.member.ack = threading.Event(), threading.Event()
        self.events = []
        self.chat = GroupChat(spaces=Spaces(root / 'app'), members={'codex': self.member, 'claude': FakeMember('Claude')},
                              models=FakeModels(), autosave_seconds=3600, on_event=lambda k, d: self.events.append((k, d)))
        self.chat.release_home = root / 'release'
        (root / 'project').mkdir()
        self.chat.set_project(root / 'project')
        self.chat.start()
        self.addCleanup(self.chat.close)

    def test_live_files_are_readable_before_ack_and_kept_once_after_ack(self):
        from memorynet.attachments import from_bytes
        from memorynet.progress_control import Inbox
        chat = self.chat
        entry = chat.busy['codex'] = {'task': '检查', 'started': time.time(), 'since': chat.net.record('user', '检查')}
        chat._taken({'codex': entry})
        eid = entry['execution_id']
        items = {'p': from_bytes('参考.png', PNG), 'f': from_bytes('备注.txt', '要点'.encode()),
                 'd': from_bytes('备注.txt', b'x' * 5000)}
        chat.interject('codex', eid, '补充', 'live-files', uploads=items)
        inbox = Inbox(chat, chat.net, 'codex', eid, entry)
        gate = type('Gate', (), {'attachment_paths': ()})()
        (rid, text, images), = progress.interjections(inbox, gate=gate)
        self.addCleanup(inbox.temp.cleanup)
        self.assertIn('要点', text)
        self.assertEqual(images, [('参考.png', PNG, 'png')])
        self.assertEqual([p.read_bytes() for p in gate.attachment_paths], ['要点'.encode(), b'x' * 5000])
        self.assertIn(str(gate.attachment_paths[1]), text)
        self.assertEqual(len(chat.transcript()), 1)
        self.assertEqual(inbox.take(skip={rid}), [])
        inbox.delivered([rid, rid])
        self.assertEqual(len(chat.transcript()), 2)
        user, = [d for k, d in self.events if k == 'user' and d.get('request_id') == rid]
        self.assertEqual(chat.read_file(user['id'], 1), ('参考.png', PNG))
        self.assertEqual(chat.read_file(user['id'], 3), ('备注.txt', b'x' * 5000))
        self.assertFalse(inbox.take())
        self.assertEqual(chat.net.db.execute('SELECT count(data) FROM progress_inbox_files').fetchone()[0], 0)
        chat._free('codex', entry)

    def test_delivered_mid_round_once_shown_as_delivered_and_not_caught_up_again(self):
        worker = threading.Thread(target=lambda: self.chat.send('@Codex 看代码'))
        worker.start()
        self.assertTrue(self.member.entered.wait(5))
        eid = self.chat.busy['codex']['execution_id']
        self.assertEqual(self.chat.interject('codex', eid, '顺便改标题', 'live-1')['status'], '排队中')
        self.member.gate.set()
        self.assertTrue(self.member.sent.wait(5))
        still_waiting, = self.chat.progress_state()['inbox']
        self.assertEqual((still_waiting['status'], still_waiting['offered'], still_waiting['user_id']), ('排队中', True, None))
        self.member.ack.set()
        self.assertTrue(self.member.after.wait(5))
        self.assertEqual(self.member.heard, ['顺便改标题'])
        card = self.chat.progress_state()['inbox']
        self.assertEqual([(r['id'], r['status']) for r in card], [('live-1', '已送达')])
        said = next(d for k, d in self.events if k == 'user' and d.get('request_id') == 'live-1')
        self.assertEqual(said['text'], '顺便改标题')
        self.assertEqual(self.chat.net.care_original_text(said['id']), '顺便改标题')  # kept as the user's own words
        self.member.go_on.set()
        worker.join(10)
        self.assertFalse(worker.is_alive())
        time.sleep(0.3)
        self.assertEqual(len(self.member.prompts), 1)  # no second round for the same words
        self.assertFalse(any(k == 'catchup_start' for k, _ in self.events))
        self.assertFalse(self.chat.progress_state()['inbox'])  # gone from the panel once her round ended
        self.assertTrue(any(k == 'user' and d.get('request_id') == 'live-1' for k, d in self.events))


if __name__ == '__main__':
    unittest.main()
