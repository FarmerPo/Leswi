"""Every work round shares writable tools, checkpoints and cancellable file claims."""
import json
import pathlib
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_build import Base
from memorynet import progress
from memorynet.connectors import CLIConnector
from memorynet.checkpoint import Shadow, find_git


class Member:
    can_change_files = can_read_project = True
    max_power = True

    def __init__(self, label):
        self.label, self.calls = label, []
        self.decision = {"继续": True}
        self.reply = '完成'
        self.target = 'readme.txt'

    def send(self, prompt, cancelled=None, **options):
        self.calls.append((prompt, options))
        if '[排队之后的群聊，逐条原文]' in prompt:
            return json.dumps(self.decision, ensure_ascii=False)
        if options.get('project'):
            (pathlib.Path(options['project']) / self.target).write_text(self.label, encoding='utf-8')
        return self.reply


class RoundPowerTests(Base):
    def setUp(self):
        super().setUp()
        # A fake checkpoint store: no user store or real login is accessed.
        checkpoint = patch('memorynet.changes.Shadow')
        self.shadow = checkpoint.start().return_value
        self.addCleanup(checkpoint.stop)
        self.shadow.available = True
        self.shadow.snapshot.side_effect = lambda label: label
        self.shadow.skipped = self.shadow.unsaved = []
        self.shadow.changes.return_value = {'added': [], 'modified': ['readme.txt'], 'deleted': []}

    def chat(self):
        return self.make({'claude': Member('Claude'), 'codex': Member('Codex')})

    def readme(self):
        return (self.project / 'readme.txt').read_text(encoding='utf-8')

    def background(self, chat, member, text):
        results = []
        worker = threading.Thread(target=lambda: results.append(chat._timed(member, text)))
        worker.start()
        return worker, results

    def test_chat_works_in_the_project_after_a_checkpoint_without_copy_or_lock(self):
        # User decision 2026-11-02: no private copy, no lock; a checkpoint before is what undoes a clash
        chat = self.chat()
        member = chat.members['claude']
        original, seen, notices = member.send, {}, []
        chat.on_event = lambda kind, data: notices.append(data['text']) if kind == 'notice' else None
        def send(prompt, cancelled=None, **options):
            seen.update(claims=dict(chat.file_claims), building=chat.building, writers=set(chat.writers),
                        snapshots=[c.args[0] for c in self.shadow.snapshot.call_args_list])
            return original(prompt, cancelled, **options)
        member.send = send
        with patch('memorynet.groupchat.shutil.copytree') as copytree:
            result = chat._timed('claude', '看看存档')
        copytree.assert_not_called()
        self.assertNotIn('error', result)
        self.assertEqual(pathlib.Path(member.calls[0][1]['project']).resolve(), self.project.resolve())
        self.assertIn('[本轮权限]', member.calls[0][0])
        self.assertEqual(seen, {'claims': {}, 'building': None, 'writers': {'claude'}, 'snapshots': ['改动前']})
        self.assertEqual(self.readme(), 'Claude')
        self.assertEqual((result['build']['before'], result['build']['after']), ('改动前', '改动后'))
        self.assertEqual(chat.net.db.execute('SELECT COUNT(*) FROM builds').fetchone()[0], 1)
        self.assertTrue(any('动手结果：完成' in t and '修改 readme.txt' in t for t in notices))
        self.assertFalse(chat.file_claims)
        self.assertFalse(chat.writers)

    def test_work_streams_only_the_opening_and_marks_it_for_retention(self):
        chat = self.chat()
        member = chat.members['claude']
        member.streams = member.reports_progress = True
        member.reply = '已经处理好了。<记忆>[]</记忆>'
        original, events, during = member.send, [], []
        chat.on_event = lambda kind, data: events.append((kind, data))
        def send(prompt, cancelled=None, **options):
            options['on_text']('我先看绑定项目，')
            options['on_text']('再检查存档。')
            options['progress']('读取 readme.txt')
            options['on_text']('已经读到了，正在改。')
            options['progress']('改 readme.txt')
            options['on_text']('改完了，开始测试。<记忆>[]</记忆>')
            during.extend(data['text'] for kind, data in events if kind == 'partial')
            return original(prompt, cancelled, **options)
        member.send = send
        with patch('memorynet.groupchat.time.monotonic', side_effect=iter(range(10 ** 6))):
            result = chat.send('看看存档', targets=['claude'])['claude']
        self.assertEqual(pathlib.Path(member.calls[0][1]['project']).resolve(), self.project.resolve())
        self.assertEqual(during, ['我先看绑定项目，', '我先看绑定项目，再检查存档。'])
        self.assertTrue(all(data['opening'] for kind, data in events if kind == 'partial'))
        self.assertTrue(any(kind == 'build_progress' for kind, _ in events))
        self.assertEqual(result['text'], '已经处理好了。')
        replies = [data['text'] for kind, data in events if kind == 'reply']
        self.assertEqual(replies, [result['text']])
        kinds = [kind for kind, _ in events]
        self.assertLess(kinds.index('partial'), kinds.index('reply'))

    def test_work_interjections_reopen_a_new_paragraph_until_the_next_tool(self):
        from memorynet.progress import INBOX
        for provider in ('claude', 'gpt', 'deepseek'):
            with self.subTest(provider=provider):
                chat = self.chat()
                member = chat.members['claude']
                member.provider = provider
                member.streams = member.reports_progress = True
                original, events = member.send, []
                chat.on_event = lambda kind, data: events.append((kind, data))
                def send(prompt, cancelled=None, **options):
                    text, tool = options['on_text'], options['progress']
                    text('先核对文件。')
                    tool('读取 readme.txt')
                    text('这段进度不进气泡。')
                    for index in range(2):
                        rid = f'opening-{provider}-{index}'
                        inbox = INBOX.get()
                        chat.interject('claude', inbox.eid, '改用方案二', rid)
                        items = inbox.take()
                        self.assertIn(rid, [key for key, _ in items])
                        if provider == 'claude':
                            text('还没确认收到插话，仍不能显示。')
                            inbox.delivered([rid])
                        text(f'收到第 {index + 1} 条，')
                        text('按方案二继续。')
                        if provider != 'claude':
                            inbox.delivered([rid])  # API acknowledgement is after its streamed response.
                        tool('读取 readme.txt')
                        text('继续测试的进度不进气泡。')
                    return original(prompt, cancelled, **options)
                member.send = send
                with patch('memorynet.groupchat.time.monotonic', side_effect=iter(range(10 ** 6))):
                    result = chat.send('看看存档', targets=['claude'])['claude']
                self.assertNotIn('error', result, result)
                shown = [d['text'] for k, d in events if k == 'partial']
                self.assertEqual(shown[-1], '先核对文件。\n\n收到第 1 条，按方案二继续。\n\n收到第 2 条，按方案二继续。')
                self.assertTrue(all(d['opening'] for k, d in events if k == 'partial'))
                self.assertFalse(any('进度' in s or '还没确认' in s for s in shown))
                self.assertEqual([d['text'] for k, d in events if k == 'reply'], [result['text']])

    def test_last_step_interjection_keeps_acknowledgement_without_retaining_the_final_report(self):
        from memorynet.progress import INBOX
        for provider in ('claude', 'gpt', 'deepseek'):
            with self.subTest(provider=provider):
                chat = self.chat()
                member = chat.members['claude']
                member.provider = provider
                member.streams = member.reports_progress = True
                member.reply = '正式完成报告。<记忆>[]</记忆>'
                events, original = [], member.send
                chat.on_event = lambda kind, data: events.append((kind, data))
                def send(prompt, cancelled=None, **options):
                    text, tool = options['on_text'], options['progress']
                    text('先核对文件。')
                    tool('读取 readme.txt')
                    inbox = INBOX.get()
                    rid = 'last-step-' + provider
                    chat.interject('claude', inbox.eid, '最后一条补充', rid)
                    self.assertIn(rid, [key for key, _ in inbox.take()])
                    if provider == 'claude':
                        inbox.delivered([rid])
                    text('收到最后一条补充。\n\n')
                    # No tool/progress callback follows: the real final body is streamed, not just returned.
                    text('正式完成')
                    text('报告。<记忆>[]</记忆>')
                    if provider != 'claude':
                        inbox.delivered([rid])
                    return original(prompt, cancelled, **options)
                member.send = send
                with patch('memorynet.groupchat.time.monotonic', side_effect=iter(range(10 ** 6))):
                    result = chat.send('看看存档', targets=['claude'])['claude']
                self.assertNotIn('error', result, result)
                opening = [d['text'] for k, d in events if k == 'partial'][-1]
                self.assertEqual(opening, '先核对文件。\n\n收到最后一条补充。')
                self.assertNotIn('正式完成报告', opening)
                self.assertEqual([d['text'] for k, d in events if k == 'reply'], ['正式完成报告。'])
                self.assertLess(max(i for i, (k, _) in enumerate(events) if k == 'partial'),
                                next(i for i, (k, _) in enumerate(events) if k == 'reply'))

    def test_journal_only_tool_signal_freezes_work_but_keeps_panel_prose(self):
        chat = self.chat()
        member = chat.members['claude']
        member.streams = member.records_work = True
        original, events = member.send, []
        chat.on_event = lambda kind, data: events.append((kind, data))
        def send(prompt, cancelled=None, **options):
            self.assertNotIn('progress', options)  # GPT reports tool calls through the journal.
            options['on_text']('先核对文件。')
            journal = options['journal']
            journal.event('工具调用', {'id': 'c1', 'name': 'read_file', 'arguments': '{"path":"readme.txt"}'})
            options['on_text']('正在测试，不放气泡。')
            journal.event('回复', {'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': '正在测试，不放气泡。'}]}]})
            active = next(e for e in chat.progress_state()['executions'] if e['ended'] is None)
            self.assertEqual(active['said'], '正在测试，不放气泡。')
            return original(prompt, cancelled, **options)
        member.send = send
        with patch('memorynet.groupchat.time.monotonic', side_effect=iter(range(10 ** 6))):
            result = chat.send('看看存档', targets=['claude'])['claude']
        self.assertNotIn('error', result, result)
        self.assertEqual([d['text'] for k, d in events if k == 'partial'], ['先核对文件。'])

    def test_real_gpt_tool_loop_streams_an_interjection_before_its_late_acknowledgement(self):
        from memorynet import chatgpt_signin
        from memorynet.connectors import GPTConnector
        from memorynet.progress import INBOX
        from tests.test_gpt_tools import stream
        chat = self.make({'gpt': GPTConnector('gpt-test')})
        chat.members['gpt'].max_power = True
        events, sent = [], []
        chat.on_event = lambda kind, data: events.append((kind, data))
        done = {'type': 'response.completed', 'response': {'status': 'completed'}}
        def reply(text, call_id=None, writing=False):
            pieces = [{'type': 'response.output_text.delta', 'delta': part} for part in text]
            if call_id:
                pieces.append({'type': 'response.output_item.done', 'item': {
                    'type': 'function_call', 'name': 'write_file' if writing else 'read_file', 'call_id': call_id,
                    'arguments': '{"path":"readme.txt","content":"已改好"}' if writing else '{"path":"readme.txt"}'}})
            return stream(*pieces, done)
        responses = [reply(['先核对文件。'], 'c1', writing=True), reply(['收到，', '改用方案二。'], 'c2'), reply(['已经完成。'])]
        def request(url, data=None, **kwargs):
            sent.append(data)
            if len(sent) == 1:
                inbox = INBOX.get()
                chat.interject('gpt', inbox.eid, '改用方案二', 'real-gpt-opening')
            if len(sent) == 2:
                inbox = INBOX.get()
                chat.interject('gpt', inbox.eid, '最后一步补充', 'real-gpt-final')
            if len(sent) == 3:
                self.assertTrue(any('最后一步补充' in str(item) for item in data['input']))
                self.assertEqual([d['text'] for k, d in events if k == 'partial'][-1], '先核对文件。\n\n收到，改用方案二。')
            return responses.pop(0)
        with patch.object(chatgpt_signin, '_request', request), \
                patch.object(chatgpt_signin, '_access', return_value='test-only'), \
                patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}), \
                patch('memorynet.groupchat.time.monotonic', side_effect=iter(range(10 ** 6))):
            result = chat.send('请修改 readme，写成「已改好」', targets=['gpt'])['gpt']
        self.assertNotIn('error', result, result)
        self.assertEqual(result['text'], '已经完成。')
        self.assertEqual([d['text'] for k, d in events if k == 'partial'][-1], '先核对文件。\n\n收到，改用方案二。')
        self.assertEqual([d['text'] for k, d in events if k == 'reply'], ['已经完成。'])
        self.assertEqual(chat.net.db.execute('SELECT status FROM progress_inbox WHERE id=?', ('real-gpt-final',)).fetchone()[0], '已送达')
        self.assertEqual(len(sent), 3)
        self.assertFalse(responses)
        self.assertEqual(chat.net.db.execute('SELECT status FROM progress_inbox WHERE id=?', ('real-gpt-opening',)).fetchone()[0], '已送达')

    def test_drawing_and_hidden_rounds_do_not_receive_a_stream_callback(self):
        chat = self.chat()
        member, events = chat.members['claude'], []
        member.streams = True
        chat.on_event = lambda kind, data: events.append((kind, data))
        for show, drawn, project in [(False, None, str(self.project)), (True, [], None)]:
            with self.subTest(show=show, drawn=drawn):
                chat.busy['claude'] = {'drawn': drawn} if drawn is not None else {}
                self.assertEqual(chat.converse('claude', '写一段回复', project=project, show=show), member.reply)
                self.assertNotIn('on_text', member.calls[-1][1])
        self.assertFalse(any(kind == 'partial' for kind, _ in events))
        chat.busy.clear()

    def test_publishing_answers_now_read_only_without_checkpoints_or_actions(self):
        for external in (False, True):
            with self.subTest(external=external):
                chat = self.chat()
                chat.release_pending = 0 if external else 1
                chat.members['claude'].reply = '照常聊天<要动手>{"做什么":"改文件"}</要动手>'
                with patch('memorynet.groupchat.release.publishing', return_value=external), \
                        patch.object(chat, '_offer_build') as request:
                    outcome = chat._timed('claude', '想看什么书', show=True)
                    result = chat._finish('claude', outcome, chat.net.record('user', '想看什么书'))
                self.assertNotIn('error', outcome)
                self.assertEqual(result['text'], '照常聊天')
                self.assertIsNone(result['wants_build'])
                request.assert_not_called()
                prompt, options = chat.members['claude'].calls[-1]
                self.assertIn('正在打包发布', prompt)
                self.assertIn('不能改文件', prompt)
                self.assertNotIn('project', options)
                self.assertEqual(options['read'], str(self.project))
                self.assertEqual(self.readme(), '原来的内容')
                self.assertFalse(chat.writers)
                self.assertFalse(chat.file_claims)
                self.assertEqual(chat.net.db.execute('SELECT COUNT(*) FROM builds').fetchone()[0], 0)
        self.shadow.snapshot.assert_not_called()

    def test_publish_starting_after_initial_gate_still_answers_read_only(self):
        chat = self.chat()
        with patch('memorynet.groupchat.release.publishing', side_effect=[False, True]):
            outcome = chat._timed('claude', '看看')
        self.assertEqual(outcome['reply'], '完成')
        self.assertTrue(outcome['project_held'])
        self.assertNotIn('project', chat.members['claude'].calls[-1][1])
        self.assertEqual(self.readme(), '原来的内容')
        self.shadow.snapshot.assert_not_called()
        self.assertFalse(chat.writers)

    def test_chat_with_an_explicit_edit_request_during_publish_still_answers(self):
        chat = self.chat()
        chat.release_pending = 1
        chat.members['claude'].reply = '正在发布，这轮先回答'
        with patch.object(chat, '_claim_builder', wraps=chat._claim_builder) as claim:
            result = chat.send('Claude 帮我改一下 readme', targets=['claude'])
        self.assertEqual(result['claude']['text'], '正在发布，这轮先回答')
        self.assertIsNone(claim.call_args.args[0])
        self.assertEqual(self.readme(), '原来的内容')
        self.shadow.snapshot.assert_not_called()

    def test_publish_ending_before_the_answer_does_not_reenable_writes_this_round(self):
        chat = self.chat()
        chat.release_pending = 1
        claim = chat._claim_builder
        def finished_publishing(*args, **kwargs):
            chat.release_pending = 0
            return claim(*args, **kwargs)
        with patch.object(chat, '_claim_builder', side_effect=finished_publishing):
            result = chat.send('Claude 帮我改一下 readme', targets=['claude'])
        self.assertEqual(result['claude']['text'], '完成')
        prompt, options = chat.members['claude'].calls[-1]
        self.assertIn('[本轮只读] 正在打包发布', prompt)
        self.assertNotIn('project', options)
        self.assertEqual(options['read'], str(self.project))
        self.assertEqual(self.readme(), '原来的内容')
        self.shadow.snapshot.assert_not_called()
        self.assertFalse(chat.writers)
        self.assertFalse(chat.file_claims)

    def test_plain_chat_reads_from_the_empty_chat_folder(self):
        # User 2026-11-17: chat with no project may read files too (read-only), e.g. a skill's full SKILL.md.
        chat = self.make({'claude': Member('Claude'), 'codex': Member('Codex')}, project=False)
        chat.send('Claude 读一下 unslop 技能', targets=['claude'])
        _prompt, options = chat.members['claude'].calls[-1]
        self.assertNotIn('project', options)
        folder = pathlib.Path(options['read'])
        self.assertEqual(folder, self.root / 'appdata' / 'work' / 'chat')
        self.assertTrue(folder.is_dir())
        self.assertEqual(list(folder.iterdir()), [])

    def test_a_picture_alone_is_not_an_order(self):
        # User 2026-11-10: "@Claude" with only a pasted picture and maximum permissions on, she started work on it.
        # Now that round is read-only and she asks what the picture is for.
        from memorynet.attachments import Attachment
        from test_attachments import PNG
        chat = self.chat()
        routes = []
        chat.on_event = lambda kind, data: routes.append(data['route']) if kind == 'user' else None
        pasted = lambda: [Attachment('粘贴的图片1.png', PNG, 'png')]
        for text in ('@Claude', '@Claude ', 'Claude，', '@Claude 。'):
            with self.subTest(text=text):
                chat.send(text, targets=['claude'], attachments=pasted())
                prompt, options = chat.members['claude'].calls[-1]
                self.assertIn('[只贴了图]', prompt)
                self.assertNotIn('[本轮动手]', prompt)
                self.assertNotIn('[本轮权限]', prompt)
                self.assertNotIn('project', options)
                self.assertIn('｜只读', routes[-1])
        self.assertEqual(self.readme(), '原来的内容')
        self.shadow.snapshot.assert_not_called()
        self.assertEqual(chat.net.db.execute('SELECT COUNT(*) FROM builds').fetchone()[0], 0)
        chat.send('@Claude 看看这张图的配色', targets=['claude'], attachments=pasted())  # words with it: a usual round
        self.assertNotIn('[只贴了图]', chat.members['claude'].calls[-1][0])
        chat.send('@Claude', targets=['claude'])  # no picture: not this case either
        self.assertNotIn('[只贴了图]', chat.members['claude'].calls[-1][0])

    def test_a_picture_sent_from_the_window_with_no_words_is_not_an_order(self):
        # Codex review 2026-11-10: the window filled the empty text with its own "请看附件。", so the round got write access.
        from memorynet import web
        from memorynet.attachments import Attachment
        from test_attachments import PNG
        chat = self.chat()
        app = web.WebApp(chat)
        app.uploads['u1'] = Attachment('粘贴的图片1.png', PNG, 'png')
        q = app.hub.subscribe(app.hub.seq)
        app.act('send', {'text': '', 'attachments': ['u1']})
        seen = []
        while not any(e['kind'] in ('done', 'failed') for e in seen):
            seen.append(q.get(timeout=10))
        self.assertIn('｜只读', next(e['data']['route'] for e in seen if e['kind'] == 'user'))
        calls = [c for m in chat.members.values() for c in m.calls]
        self.assertTrue(calls)
        for prompt, options in calls:
            self.assertIn('[只贴了图]', prompt)
            self.assertNotIn('project', options)
        self.assertEqual(self.readme(), '原来的内容')
        self.shadow.snapshot.assert_not_called()

    def test_a_picture_alone_in_a_discussion_asks_and_assigns_nothing(self):
        # Codex review 2026-11-10: a name and a picture without a question must not start work.
        from memorynet.attachments import Attachment
        from test_attachments import PNG
        chat = self.chat()
        chat.set_mode('discuss')
        for member in chat.members.values():
            member.reply = '<分工>[{"成员":"codex","做什么":"照图改 readme"}]</分工><要动手>{"做什么":"照图改"}</要动手>'
        with patch.object(chat, '_offer_assignments') as assign, patch.object(chat, '_offer_build') as build, \
                patch.object(chat, '_prepare', return_value={m: '' for m in chat.members}):
            chat.send('Claude，', attachments=[Attachment('粘贴的图片1.png', PNG, 'png')])
        assign.assert_not_called()
        build.assert_not_called()
        prompts = [prompt for m in chat.members.values() for prompt, _ in m.calls]
        self.assertEqual(len(prompts), 1)  # only the named member
        for prompt in prompts:
            self.assertIn('[只贴了图]', prompt)
            self.assertNotIn('只写分工', prompt)
        self.assertEqual(self.readme(), '原来的内容')
        self.shadow.snapshot.assert_not_called()

    def test_deepseek_with_maximum_permissions_works_with_pro_from_the_start(self):
        # User 2026-11-06 (E3): her change model differs from her chat model; with maximum permissions she no longer
        # answers read-only on flash first and asks for a second round: the full round runs on pro at once.
        from memorynet.members import APIMember
        member = APIMember('deepseek', 'DeepSeek', 'https://api.deepseek.com', 'deepseek-flash', None)
        member.max_power = True
        chat = self.make({'deepseek': member})
        seen = []
        def call(body, cancelled, on_text=None):
            seen.append(body)
            (self.project / 'readme.txt').write_text('已改好', encoding='utf-8')
            return {'content': '改好了'}
        member._call = call
        outcome = chat._timed('deepseek', '改一下 readme', show=True)
        self.assertEqual(outcome['reply'], '改好了')
        self.assertEqual([b['model'] for b in seen], ['deepseek-v4-pro'])
        self.assertTrue(outcome['build']['id'])
        self.shadow.snapshot.assert_called()
        self.assertEqual(self.readme(), '已改好')
        self.assertFalse(chat.writers)

    def test_deepseek_switches_after_a_real_write_request_in_the_same_round(self):
        from memorynet.members import APIMember
        member = APIMember('deepseek', 'DeepSeek', 'https://api.deepseek.com', 'deepseek-flash', None)
        member.max_power = True
        models, events = [], []
        target = self.project / 'test.py'

        def call(body, cancelled, on_text=None):
            models.append(body['model'])
            if len(models) in (1, 2):
                self.assertFalse(target.exists())
                return {'tool_calls': [{'id': str(len(models)), 'function': {'name': 'write_file',
                        'arguments': '{"path":"test.py","content":"CHECK = 1"}'}}]}
            self.assertEqual(target.read_text(encoding='utf-8'), 'CHECK = 1')
            return {'content': '改好了'}

        member._call = call
        chat = self.make({'deepseek': member})
        chat.on_event = lambda kind, data: events.append(kind)
        with patch.object(chat, '_offer_build') as request, \
                patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}):
            result = chat.send('请新建 test.py，写 CHECK = 1', targets=['deepseek'])
        request.assert_not_called()
        self.assertEqual(models, ['deepseek-flash', 'deepseek-v4-pro', 'deepseek-v4-pro'])
        self.assertEqual(result['deepseek']['text'], '改好了')
        self.assertTrue(chat.last_build()['id'])
        self.assertNotIn('build_request', events)

    def test_deepseek_keeps_the_message_picture_and_stays_on_flash(self):
        # Review 67: the change round rebuilt her pictures as empty, so a message with a picture went to v4-pro unseen.
        import struct
        from memorynet.attachments import Attachment
        from memorynet.members import APIMember
        png = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR' + struct.pack('>II', 1, 1) + b'\x08\x02\x00\x00\x00'
        member = APIMember('deepseek', 'DeepSeek', 'https://api.deepseek.com', 'deepseek-flash', None, vision=True)
        member.max_power = True
        bodies = []
        def call(body, cancelled, on_text=None):
            bodies.append(body)
            (self.project / 'readme.txt').write_text('已改好', encoding='utf-8')
            return {'content': '完成'}
        member._call = call
        chat = self.make({'deepseek': member})
        with patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}):
            chat.send('照这张图改一下', targets=['deepseek'], attachments=[Attachment('look.png', png, 'png')])
        self.assertEqual([b['model'] for b in bodies], ['deepseek-flash'])
        self.assertIn('image_url', json.dumps(bodies[-1]['messages'], ensure_ascii=False))
        self.assertEqual(self.readme(), '已改好')

    def test_plain_answer_records_and_shows_nothing(self):
        chat = self.chat()
        events = []
        chat.on_event = lambda kind, data: events.append(kind)
        chat.members['claude'].send = lambda prompt, cancelled=None, **options: '只是回答'
        self.shadow.changes.return_value = {'added': [], 'modified': [], 'deleted': []}
        result = chat._timed('claude', '存档怎么做的？')
        self.assertEqual(result['reply'], '只是回答')
        self.assertNotIn('build', result)
        self.assertEqual(chat.net.db.execute('SELECT COUNT(*) FROM builds').fetchone()[0], 0)
        self.assertNotIn('build_start', events)
        self.assertNotIn('build_done', events)
        self.assertNotIn('notice', events)
        self.assertFalse(chat.writers)

    def test_chat_goes_on_while_planned_work_holds_the_whole_project(self):
        chat = self.chat()
        events = []
        chat.on_event = lambda kind, data: events.append(kind)
        chat._claim_builder('claude', None)  # a planned step with no files named holds everything
        try:
            worker, results = self.background(chat, 'codex', '改 readme')
            worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertNotIn('error', results[0])
            self.assertEqual(self.readme(), 'Codex')
            self.assertNotIn('build_blocked', events)
            self.assertEqual(chat.file_claims, {'claude': None})
        finally:
            chat._release_claim('claude')

    def test_checkpoint_failure_answers_read_only(self):
        chat = self.chat()
        self.shadow.snapshot.side_effect = RuntimeError('磁盘满')
        outcome = chat._timed('claude', '看看')
        self.assertNotIn('error', outcome)
        prompt, options = chat.members['claude'].calls[0]
        self.assertEqual(len(chat.members['claude'].calls), 1)
        self.assertNotIn('project', options)
        self.assertEqual(options['read'], str(self.project))
        self.assertIn('[本轮只读] 改动前的存档没有建好', prompt)
        self.assertNotIn('[本轮权限]', prompt)
        self.assertEqual(self.readme(), '原来的内容')
        self.assertFalse(chat.writers)

    def test_missing_checkpoint_support_answers_read_only(self):
        chat = self.chat()
        self.shadow.available = False
        outcome = chat._timed('claude', '看看')
        self.assertNotIn('error', outcome)
        prompt, options = chat.members['claude'].calls[0]
        self.assertNotIn('project', options)
        self.assertIn('[本轮只读] 自动存档不可用', prompt)
        self.assertEqual(self.readme(), '原来的内容')

    def test_two_members_changing_at_once_both_go_on_and_each_record_names_the_other(self):
        chat = self.chat()
        chat.members['codex'].target = 'codex.txt'
        started, finish = threading.Event(), threading.Event()
        original = chat.members['claude'].send
        def slow(prompt, cancelled=None, **options):
            started.set()
            finish.wait(5)
            return original(prompt, cancelled, **options)
        chat.members['claude'].send = slow
        notices = []
        chat.on_event = lambda kind, data: notices.append(data['text']) if kind == 'notice' else None
        worker, results = self.background(chat, 'claude', '改 readme')
        try:
            self.assertTrue(started.wait(5))
            codex = chat._timed('codex', '改 codex.txt')  # not held back by Claude, who is still working
            self.assertTrue((self.project / 'codex.txt').exists())
            self.assertEqual(codex['build']['shared'], ['claude'])
        finally:
            finish.set()
            worker.join(5)
        self.assertEqual(results[0]['build']['shared'], ['codex'])
        self.assertEqual(self.readme(), 'Claude')
        self.assertEqual(sum('也在改项目' in t for t in notices), 2)
        self.assertEqual(sum('这次和 Codex 的改动混在一起，不能单独退回。' in t for t in notices), 1)
        self.assertFalse(chat.writers)
        # User decision 2026-11-02: a mixed round is never undone on its own (Codex: it would undo the other's work)
        for build_id, other in ((results[0]['build']['id'], 'Codex'), (codex['build']['id'], 'Claude')):
            row = chat.net.db.execute('SELECT * FROM builds WHERE id=?', (build_id,)).fetchone()
            self.assertEqual(chat.mixed_with(row), f'这次和 {other} 的改动混在一起，不能单独退回。')
            with self.assertRaises(RuntimeError) as refused:
                chat.rollback(build_id)
            self.assertIn('不能单独退回', str(refused.exception))
        self.shadow.rollback.assert_not_called()
        self.assertEqual(chat.net.db.execute('SELECT SUM(rolled_back) FROM builds').fetchone()[0], 0)

    def test_one_group_message_starts_all_writers_after_one_checkpoint(self):
        members = {name: Member(label) for name, label in
                   (('claude', 'Claude'), ('codex', 'Codex'), ('gpt', 'GPT'), ('deepseek', 'DeepSeek'))}
        chat = self.make(members)
        chat.set_mode('free')
        arrived = threading.Barrier(len(members))
        starts = {}

        def connect(label, original):
            def send(prompt, cancelled=None, **options):
                if options.get('project'):
                    net, _, eid = progress.CURRENT.get()
                    starts[label] = ([call.args[0] for call in self.shadow.snapshot.call_args_list], set(chat.writers),
                                     progress.get(net, eid)['kind'])
                    arrived.wait(5)
                    progress.record(net, eid, '动手改', '写入文件')
                return original(prompt, cancelled, **options)
            return send

        for name, member in members.items():
            member.target = name + '.txt'
            member.send = connect(name, member.send)
        results = chat.send('@Claude @Codex @GPT @DeepSeek 晚上好', lane='demo')
        self.assertEqual(set(results), set(members))
        self.assertTrue(all(result.get('text') == '完成' for result in results.values()), results)
        self.assertEqual(starts, {name: (['改动前'], set(members), 'chat') for name in members})
        self.assertEqual([call.args[0] for call in self.shadow.snapshot.call_args_list], ['改动前'] + ['改动后'] * 4)
        rows = chat.net.db.execute('SELECT member, shared FROM builds').fetchall()
        self.assertEqual(len(rows), len(members))
        for row in rows:
            self.assertEqual(set(json.loads(row['shared'])), set(members) - {row['member']})
        self.assertEqual({row['kind'] for row in chat.net.db.execute('SELECT kind FROM executions')}, {'build'})
        self.assertFalse(chat.writers)

    def test_group_chat_without_file_changes_keeps_chat_executions(self):
        chat = self.chat()
        chat.set_mode('free')
        for member in chat.members.values():
            member.send = lambda prompt, cancelled=None, **options: '晚上好'
        self.shadow.changes.return_value = {'added': [], 'modified': [], 'deleted': []}
        results = chat.send('@Claude @Codex 晚上好', lane='demo')
        self.assertEqual({name: result.get('text') for name, result in results.items()}, {'claude': '晚上好', 'codex': '晚上好'})
        self.assertEqual(dict(chat.net.db.execute('SELECT member, kind FROM executions').fetchall()),
                         {'claude': 'chat', 'codex': 'chat'})
        self.assertEqual([call.args[0] for call in self.shadow.snapshot.call_args_list], ['改动前', '改动后', '改动后'])

    def test_shared_checkpoint_wait_is_visible_on_the_chat_execution(self):
        chat = self.make({name: Member(name) for name in ('claude', 'codex', 'gpt')})
        chat.set_mode('free')
        self.assertEqual(chat._claim_builder('gpt', ['readme.txt']), 'gpt')
        waiting = threading.Event()
        show_wait = chat._show_write_wait

        def record_wait(*args):
            show_wait(*args)
            waiting.set()

        worker = threading.Thread(target=chat.send, args=('@Claude @Codex 晚上好',), kwargs={'lane': 'demo'})
        with patch.object(chat, '_show_write_wait', side_effect=record_wait):
            worker.start()
            try:
                self.assertTrue(waiting.wait(5))
                cards = [card for card in chat.progress_state()['members'] if card['waits']]
                self.assertTrue(cards)
                for card in cards:
                    self.assertEqual(card['lane'], 'demo')
                    self.assertEqual(card['execution']['kind'], 'chat')
                    self.assertEqual((card['waits'][0]['holder'], card['waits'][0]['reason']), ('gpt', '文件排队'))
                self.shadow.snapshot.assert_not_called()
            finally:
                chat._release_claim('gpt')
                worker.join(15)
        self.assertFalse(worker.is_alive())
        self.assertFalse(any(card['waits'] for card in chat.progress_state()['members']))

    def test_failed_group_checkpoint_answers_read_only_without_retrying_for_each_member(self):
        chat = self.chat()
        chat.set_mode('free')
        self.shadow.snapshot.side_effect = RuntimeError('磁盘满')
        results = chat.send('@Claude @Codex 晚上好', lane='demo')
        self.assertEqual({name: result.get('text') for name, result in results.items()}, {'claude': '完成', 'codex': '完成'})
        self.shadow.snapshot.assert_called_once_with('改动前')
        for member in chat.members.values():
            (prompt, options), = member.calls
            self.assertIn('改动前的存档没有建好', prompt)
            self.assertNotIn('project', options)
        self.assertFalse(chat.writers)
        self.assertEqual(self.readme(), '原来的内容')

    def test_a_round_alone_and_older_records_can_still_be_undone(self):
        chat = self.chat()
        self.shadow.rollback.return_value = {'restored': ['readme.txt']}
        alone = chat._timed('claude', '改 readme')
        self.assertEqual(alone['build']['mixed'], '')
        chat.rollback(alone['build']['id'])
        self.shadow.rollback.assert_called_once_with('改动前', '改动后')
        chat.net.db.execute("INSERT INTO builds(turn, member, project, trigger, git, before, after, changes, ok, created) "
                            "VALUES(0,'codex',?,'旧的',1,'a','b','{}',1,'2026-11-01 10:00:00')", (str(self.project),))
        older = chat.net.db.execute('SELECT * FROM builds ORDER BY id DESC LIMIT 1').fetchone()
        self.assertEqual(chat.mixed_with(older), '')  # rows from before the column: not mixed
        chat.rollback(older['id'])
        self.assertEqual(self.shadow.rollback.call_count, 2)

    def test_a_member_is_counted_as_changing_before_her_first_checkpoint(self):
        # One who finishes while another's first checkpoint is taken may still write after it: she must be named.
        chat = self.chat()
        seen = []
        self.shadow.snapshot.side_effect = lambda label: seen.append((label, set(chat.writers))) or label
        chat._timed('claude', '改 readme')
        self.assertEqual(seen[0], ('改动前', {'claude'}))

    def test_release_waits_for_a_chat_that_is_changing_the_project(self):
        from memorynet import release
        chat = self.chat()
        chat.writers['claude'] = set()
        waiting, publishing, done = threading.Event(), threading.Event(), threading.Event()
        chat.on_event = lambda k, d: waiting.set() if k == 'release_start' else None
        def publish(**kwargs):
            publishing.set()
            return {'ok': True}
        with patch.object(release, 'publish_apart', side_effect=publish), \
                patch.object(chat, '_release_done', side_effect=lambda *args: done.set()):
            chat.start_release(self.project)
            self.assertTrue(waiting.wait(3))
            self.assertFalse(publishing.wait(0.5))
            chat.writers.pop('claude')
            self.assertTrue(publishing.wait(3))
            self.assertTrue(done.wait(3))

    def test_every_discussion_turn_is_read_only_even_with_maximum_permissions(self):
        # 讨论 (user 2026-11-16) only talks: the opener and each turn handed on are read-only, as 合作's steps are.
        chat = self.chat()
        chat.set_mode('discuss')
        chat.select_discussion('', list(chat.members))
        for connector in chat.members.values():
            connector.reply = '<要动手>{"做什么":"改说明"}</要动手>'
        held = threading.Event()
        chat.on_event = lambda kind, data: held.set() if kind == 'call_held' else None
        chat.send('存档怎么做')
        self.assertTrue(held.wait(8))
        self.assertEqual(sum(len(m.calls) for m in chat.members.values()), len(chat.members))
        for member in chat.members.values():
            for prompt, options in member.calls:
                self.assertNotIn('project', options)
                self.assertNotIn('[本轮权限]', prompt)
        self.assertFalse(chat.build_request_cards())
        self.assertEqual(self.readme(), '原来的内容')
        self.assertEqual(self.shadow.snapshot.call_count, 0)
        self.assertFalse(chat.writers)

    def test_discussion_members_can_request_a_build_without_write_access(self):
        chat = self.chat()
        chat.set_mode('discuss')
        chat.select_discussion('', ['claude', 'codex'])
        chat.set_all_power(False)
        for member, connector in chat.members.items():
            connector.reply = '建议更新。<要动手>{"做什么":"更新 ' + member + ' 的说明"}</要动手>'
        held = threading.Event()
        chat.on_event = lambda kind, data: held.set() if kind == 'call_held' else None
        readonly = {}
        converse = chat.converse

        def observe(member, *args, **kwargs):
            readonly[member] = chat._project_readonly(member)
            return converse(member, *args, **kwargs)

        with patch.object(chat, 'converse', side_effect=observe):
            chat.send('请先讨论怎么更新说明，再申请开工。')
            self.assertTrue(held.wait(8))

        cards = chat.build_request_cards()
        self.assertEqual(len(cards), 2)
        self.assertEqual({card['member']: card['what'] for card in cards},
                         {'claude': '更新 claude 的说明', 'codex': '更新 codex 的说明'})
        self.assertEqual(len({card['user_id'] for card in cards}), 1)
        self.assertEqual(readonly, {'claude': True, 'codex': True})
        for connector in chat.members.values():
            prompt, options = connector.calls[-1]
            self.assertIn('[申请开工]', prompt)
            self.assertNotIn('project', options)
        self.assertEqual(self.readme(), '原来的内容')
        self.shadow.snapshot.assert_not_called()

    def test_direct_write_waits_while_another_member_holds_a_scoped_claim(self):
        chat = self.chat()
        other = self.project / 'other.txt'
        other.write_text('Claude', encoding='utf-8')
        events = []
        chat.on_event = lambda kind, data: events.append(kind)
        self.assertEqual(chat._claim_builder('claude', ['other.txt']), 'claude')
        waiting = threading.Event()
        with patch.object(chat, '_show_write_wait', side_effect=lambda *_: waiting.set()):
            worker, results = self.background(chat, 'codex', '改 readme')
            try:
                self.assertTrue(waiting.wait(5))
                self.assertEqual(self.readme(), '原来的内容')
                self.assertFalse(chat.members['codex'].calls)
                self.assertEqual(chat.file_claims, {'claude': ['other.txt']})
            finally:
                chat._release_claim('claude')
                worker.join(15)
        self.assertFalse(worker.is_alive())
        self.assertNotIn('error', results[0])
        self.assertEqual(self.readme(), 'Codex')
        self.assertNotIn('build_blocked', events)
        self.assertEqual(other.read_text(encoding='utf-8'), 'Claude')
        self.assertEqual(chat.file_claims, {})

    def test_scoped_claim_waits_for_an_existing_direct_writer(self):
        chat = self.chat()
        writing, finish = threading.Event(), threading.Event()
        original = chat.members['claude'].send
        def write(prompt, cancelled=None, **options):
            writing.set()
            if not finish.wait(10):
                raise RuntimeError('test did not release the direct writer')
            return original(prompt, cancelled, **options)
        chat.members['claude'].send = write
        worker, results = self.background(chat, 'claude', '改 readme')
        entry = {'write_owner': ('codex', object()), 'cancel': threading.Event()}
        try:
            self.assertTrue(writing.wait(5))
            with chat._task_scope({'codex': entry}):
                self.assertIsNone(chat._claim_builder('codex', ['other.txt']))
                self.assertEqual(entry['progress_waits'][0]['holder'], 'claude')
                self.assertFalse(chat.file_claims)
        finally:
            finish.set()
            worker.join(15)
        self.assertFalse(worker.is_alive())
        self.assertNotIn('error', results[0])
        with chat._task_scope({'codex': entry}):
            self.assertEqual(chat._claim_builder('codex', ['other.txt']), 'codex')
            self.assertEqual(chat.file_claims, {entry['write_owner']: ['other.txt']})
            chat._release_claim('codex')

    @unittest.skipUnless(find_git(), 'git is not installed on this machine')
    def test_full_chat_real_checkpoint_can_be_rolled_back(self):
        chat = self.chat()
        with patch('memorynet.changes.Shadow', Shadow):
            outcome = chat._timed('claude', '按要求更新存档说明')
            self.assertNotIn('error', outcome)
            self.assertTrue(outcome['build']['before'])
            self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), 'Claude')
            chat.rollback(outcome['build']['id'])
        self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), '原来的内容')
        self.assertFalse((self.project / '.git').exists())

    def test_power_off_preserves_read_only_and_no_checkpoint(self):
        chat = self.chat()
        chat.members['claude'].max_power = False
        chat._timed('claude', '看看存档')
        self.assertNotIn('project', chat.members['claude'].calls[0][1])
        self.assertEqual(chat.members['claude'].calls[0][1]['read'], str(self.project))
        self.shadow.snapshot.assert_not_called()
        self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), '原来的内容')

    def test_queued_work_just_starts_without_a_check_call(self):
        # User 2026-11-06 (E2): no extra model call asking whether the queued work was "overturned" (any answer but
        # exact JSON failed the step); queued work starts when its turn comes, and the user can stop it.
        chat = self.chat()
        since = chat.net.record('user', '修存档')
        dependency = {'done': threading.Event(), 'ok': True, 'ticket': ('claude', None)}
        job = {'ticket': ('codex', None), 'needs': [dependency], 'project': str(self.project),
               'done': threading.Event(), 'stopped': threading.Event(), 'ok': False}
        chat.assignment_jobs.append(job)
        chat.claim_queue.append(job['ticket'])
        waiting = threading.Event()
        chat.on_event = lambda kind, data: waiting.set() if kind == 'build_blocked' else None
        worker = threading.Thread(target=lambda: chat.continue_build('codex', '修存档', '修存档', since, job=job))
        worker.start()
        try:
            self.assertTrue(waiting.wait(5))
            dependency['done'].set()
            worker.join(5)
            self.assertFalse(worker.is_alive())
            calls = chat.members['codex'].calls
            self.assertEqual(len(calls), 1)  # the change round itself, nothing before it
            self.assertNotIn('[排队之后的群聊，逐条原文]', calls[0][0])
            self.assertEqual(pathlib.Path(calls[0][1]['project']).resolve(), self.project.resolve())
            self.assertTrue(job['ok'])
            self.assertTrue(job['done'].is_set())
            self.assertFalse(chat.assignment_jobs)
            self.assertFalse(chat.claim_queue)
            self.assertEqual(self.readme(), 'Codex')
        finally:
            chat._cancel('codex').set()
            dependency['done'].set()
            worker.join(5)

    def test_prompt_grants_capability_without_inventing_an_edit_order(self):
        from memorynet import build
        prompt = build.power_prompt('Claude', str(self.project))
        self.assertIn('讨论和拥有权限不等于要求你修改', prompt)
        self.assertNotIn('用户要求你', prompt)

    def test_each_member_has_full_cli_tools_only_through_writable_round(self):
        for provider in ('codex', 'claude'):
            cli = CLIConnector(provider)
            cli.max_power = True
            args = cli.args('out', write=True)
            self.assertIn('danger-full-access' if provider == 'codex' else '--dangerously-skip-permissions', args)

    def test_codex_follows_the_one_button_whatever_one_other_switch_says(self):
        # 2026-11-06 (D4): Codex has no switch of her own; the window's one button counts for her. Turning one other
        # member off must not drop her out of full rounds; turning the button off makes her ask again (a card).
        chat = self.chat()
        chat.members['codex'].provider = 'codex'
        chat.set_all_power(True)
        self.assertTrue(chat._full_round('codex'))
        chat.set_power('claude', False)
        self.assertFalse(chat.power_on())  # the window's one button shows not all on
        self.assertTrue(chat._full_round('codex'))
        self.assertTrue(chat.starts_directly('codex'))
        self.assertFalse(chat._full_round('claude'))
        chat.set_all_power(False)
        self.assertFalse(chat._full_round('codex'))
        self.assertFalse(chat.starts_directly('codex'))
        self.assertFalse(chat._full_round('claude'))
        self.assertFalse(chat.starts_directly('claude'))


if __name__ == '__main__':
    unittest.main()
