import datetime
from contextlib import closing
import json
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet.groupchat import GroupChat
from memorynet.members import APIMember, BUILT_IN, KeyStore, Registry, all_members
from test_caretaker import FakeModels
from test_groupchat import FakeMember


class FakeAPI(BaseHTTPRequestHandler):
    """An OpenAI-compatible /chat/completions, like DeepSeek's."""
    seen = []
    status = 200
    script = []  # messages to answer with, in order (tool calls); empty: echo

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])).decode('utf-8'))
        FakeAPI.seen.append({'path': self.path, 'auth': self.headers.get('Authorization'), 'body': body})
        if FakeAPI.status != 200:
            self.send_response(FakeAPI.status)
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"Authentication Fails"}}')
            return
        first = body['messages'][0]['content']
        message = FakeAPI.script.pop(0) if FakeAPI.script else \
            {'role': 'assistant', 'content': 'DeepSeek 收到：' + (first if isinstance(first, str) else first[0]['text'])[-6:]}
        reply = {'model': 'deepseek-flash-1017', 'choices': [{'message': message}]}
        data = json.dumps(reply, ensure_ascii=False).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class MemberDefaultsTests(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        from memorynet import paths
        self.enterContext(patch.object(paths, 'APP_DATA', self.root))
        self.registry = Registry()

    def test_fresh_start_creates_no_members_and_remembers_the_first_addition(self):
        with closing(GroupChat(models=FakeModels())) as chat:
            self.assertEqual(chat.members, {})
            self.assertEqual(chat.enabled, set())
            self.assertEqual(set(self.registry.hidden()), set(BUILT_IN))
        with closing(GroupChat(models=FakeModels())) as chat:
            self.assertEqual(chat.members, {})
        self.registry.set_hidden('claude', False)
        self.assertEqual(set(all_members()), {'claude'})

    def test_zero_members_can_open_spaces_and_read_existing_work_and_life_chats(self):
        from memorynet.web import WebApp
        from memorynet.net import MemoryNet
        with closing(GroupChat(models=FakeModels())) as chat:
            app = WebApp(chat)
            self.assertEqual(app.state()['members'], [])
            self.assertTrue(all(m['hidden'] for m in app.settings()['builtin']))
            spaces = app.act('space', {'do': 'create', 'name': '测试空间'})['spaces']
            work = next(s['id'] for s in spaces if s['name'] == '测试空间')
            single = chat.spaces.ensure_single('former', '旧单聊')['id']
            group = chat.spaces.create('旧群聊', 'life', life='group', members=['former', 'other'])['id']
            with self.assertRaisesRegex(ValueError, '陪伴成员'):
                app.act('space', {'do': 'create_group', 'name': '新群聊', 'members': ['former', 'other']})
            for space in (work, single, group):
                with self.subTest(space=space):
                    with closing(MemoryNet(chat.spaces.folder(space))) as saved:
                        saved.record('user', '原来的聊天')
                    app.switch_to(space)
                    room = app.view
                    self.assertEqual(app.state()['members'], [])
                    self.assertTrue(any(row['text'] == '原来的聊天' for row in room.history_page()))
                    with self.assertRaisesRegex(RuntimeError, '添加成员|没有可用的成员'):
                        room.send('暂存的草稿')
                    self.assertFalse(any(row['text'] == '暂存的草稿' for row in room.history_page()))

    def test_existing_members_space_list_or_container_keep_the_legacy_defaults(self):
        for marker in ('members.json', 'spaces.json', 'spaces.mns', 'container/net.db',
                       'container/net.mnc', 'container/originals', 'spaces', 'life-chats'):
            with self.subTest(marker=marker):
                folder = self.root / marker.replace('/', '-')
                path = folder / marker
                path.parent.mkdir(parents=True)
                path.write_text('[]', encoding='utf-8')
                registry = Registry(folder)
                self.assertEqual(set(all_members(registry)), set(BUILT_IN))
                self.assertFalse((folder / 'members-hidden.json').exists())


class APIMemberTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        self.server = HTTPServer(('127.0.0.1', 0), FakeAPI)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        FakeAPI.seen, FakeAPI.status, FakeAPI.script = [], 200, []
        self.keys = KeyStore(self.root / 'accounts')
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def member(self):
        return APIMember('deepseek', 'DeepSeek', self.url, 'deepseek-chat', self.keys, mention=r'deepseek|深度求索')

    def test_the_key_is_sealed_and_sent_only_as_the_bearer(self):
        self.keys.save('deepseek', 'sk-test-1234567890')
        self.assertNotIn(b'sk-test', (self.root / 'accounts' / 'api-deepseek.key').read_bytes())
        self.assertEqual(self.member().send('你好，深度求索'), 'DeepSeek 收到：好，深度求索')  # the stand-in echoes the last 6 characters
        seen = FakeAPI.seen[-1]
        self.assertEqual((seen['path'], seen['auth']), ('/chat/completions', 'Bearer sk-test-1234567890'))
        self.assertEqual(seen['body']['model'], 'deepseek-chat')

    def test_no_key_bad_key_and_files(self):
        with self.assertRaisesRegex(RuntimeError, '还没有填 API 密钥'):
            self.member().send('你好')
        self.keys.save('deepseek', 'sk-wrong-123456')
        FakeAPI.status = 401
        with self.assertRaisesRegex(RuntimeError, '密钥无效'):
            self.member().send('你好')
        self.assertEqual(self.member().status(), (True, '已填密钥 · API'))

    def test_http_error_response_is_closed_after_reporting(self):
        import io
        import urllib.error
        self.keys.save('deepseek', 'fake-test-key')
        body = io.BytesIO(b'fake unauthorized response')
        error = urllib.error.HTTPError(self.url, 401, 'Unauthorized', {}, body)
        with patch('memorynet.members.urllib.request.urlopen', side_effect=error):
            with self.assertRaisesRegex(RuntimeError, '密钥无效'):
                self.member().send('检查错误清理')
        self.assertTrue(body.closed)

    def test_images_are_described_not_sent_to_a_text_only_member(self):
        self.keys.save('deepseek', 'sk-test-1234567890')
        self.member().send('看图', images=[('a.png', b'\x89PNG', 'png')])
        content = FakeAPI.seen[-1]['body']['messages'][0]['content']
        self.assertIsInstance(content, str)
        self.assertIn('看不到图片内容', content)
        seeing = APIMember('deepseek', 'DeepSeek', self.url, 'deepseek-flash', self.keys, vision=True)
        seeing.send('看图', images=[('a.png', b'\x89PNG', 'png')])
        parts = FakeAPI.seen[-1]['body']['messages'][0]['content']
        self.assertEqual([p['type'] for p in parts], ['text', 'image_url'])
        self.assertTrue(parts[1]['image_url']['url'].startswith('data:image/png;base64,'))

    @staticmethod
    def call(name, arguments, cid='c1'):
        return {'role': 'assistant', 'content': '', 'tool_calls': [{'id': cid, 'type': 'function',
                                                                    'function': {'name': name, 'arguments': json.dumps(arguments, ensure_ascii=False)}}]}

    def test_same_rights_as_gpt_read_in_chat_change_when_building(self):
        """User decision 2026-10-27: an API member reads the bound project in a chat round and changes it in a change round."""
        self.keys.save('deepseek', 'sk-test-1234567890')
        project = self.root / 'game'
        project.mkdir()
        (project / 'save.gd').write_text('func save(): pass\n', encoding='utf-8')
        FakeAPI.script = [self.call('read_file', {'path': 'save.gd'}), {'role': 'assistant', 'content': '看过了，存档函数是空的。'}]
        member = self.member()
        self.assertEqual(member.send('看看存档', read=str(project)), '看过了，存档函数是空的。')
        first, second = FakeAPI.seen[-2]['body'], FakeAPI.seen[-1]['body']
        self.assertEqual({t['function']['name'] for t in first['tools']}, {'list_files', 'read_file', 'search_project'})  # chat round: read only
        self.assertIn('func save(): pass', second['messages'][-1]['content'])
        self.assertEqual(second['messages'][-1]['tool_call_id'], 'c1')
        self.assertEqual(member.last_model, 'deepseek-flash-1017')

        FakeAPI.script = [self.call('write_file', {'path': 'save.gd', 'content': 'x'}), {'role': 'assistant', 'content': '改不了。'}]
        member.send('改一下', read=str(project))
        self.assertIn('只能读', FakeAPI.seen[-1]['body']['messages'][-1]['content'])
        self.assertEqual((project / 'save.gd').read_text(encoding='utf-8'), 'func save(): pass\n')

        FakeAPI.script = [self.call('write_file', {'path': 'inventory.gd', 'content': 'var slots = 30\n'}), {'role': 'assistant', 'content': '加好了。'}]
        self.assertEqual(member.send('开始制作背包', project=str(project)), '加好了。')
        self.assertEqual((project / 'inventory.gd').read_text(encoding='utf-8'), 'var slots = 30\n')
        self.assertTrue(member.can_change_files)

    def deepseek(self):
        """The DeepSeek preset, its address pointed at the stand-in (the switch only applies to DeepSeek's own service)."""
        patcher = patch('memorynet.connector_deepseek.DEEPSEEK_HOSTS', ('api.deepseek.com', '127.0.0.1'))
        patcher.start()
        self.addCleanup(patcher.stop)
        return APIMember('deepseek', 'DeepSeek', self.url, 'deepseek-flash', self.keys, vision=True)

    def test_deepseek_changes_files_with_pro_and_chats_and_looks_with_flash(self):
        """User decision 2026-11-01: Pro (text only) when changing files, Flash for chat and pictures; per call."""
        self.keys.save('deepseek', 'sk-test-1234567890')
        project = self.root / 'game'
        project.mkdir()
        member = self.deepseek()
        member.send('你好')
        self.assertEqual(FakeAPI.seen[-1]['body']['model'], 'deepseek-flash')
        member.send('看看', read=str(project))
        self.assertEqual(FakeAPI.seen[-1]['body']['model'], 'deepseek-flash')
        FakeAPI.script = [self.call('write_file', {'path': 'a.gd', 'content': 'x\n'}), {'role': 'assistant', 'content': '写好了。'}]
        member.send('写一下', project=str(project))
        self.assertEqual([s['body']['model'] for s in FakeAPI.seen[-2:]], ['deepseek-v4-pro'] * 2)
        self.assertEqual(member.model, 'deepseek-flash')  # shared setting untouched: another round may be chatting
        self.assertEqual(member.last_model, 'deepseek-flash-1017')  # what the service said it used is recorded
        # a change round with a picture stays on the model that can see it, and the picture is really sent
        member.send('照图改', project=str(project), images=[('a.png', b'\x89PNG', 'png')])
        body = FakeAPI.seen[-1]['body']
        self.assertEqual(body['model'], 'deepseek-flash')
        self.assertEqual([p['type'] for p in body['messages'][0]['content']], ['text', 'image_url'])
        self.assertEqual(member.request('看图', [('a.png', b'\x89PNG', 'png')])['model'], 'deepseek-flash')

    def test_a_pinned_model_wins_over_the_switch(self):
        self.keys.save('deepseek', 'sk-test-1234567890')
        project = self.root / 'game'
        project.mkdir()
        member = self.deepseek()
        member.model = 'deepseek-v4-pro'  # the user pinned Pro: chat with it too, pictures described in words
        member.send('看图', images=[('a.png', b'\x89PNG', 'png')])
        body = FakeAPI.seen[-1]['body']
        self.assertEqual(body['model'], 'deepseek-v4-pro')
        self.assertIn('看不到图片内容', body['messages'][0]['content'])
        member.model = 'deepseek-flash-0901'  # some other pinned version: used for changing files as well
        member.send('写一下', project=str(project))
        self.assertEqual(FakeAPI.seen[-1]['body']['model'], 'deepseek-flash-0901')
        member.model = 'deepseek-flash'  # unpinned (groupchat puts the configured model back): switching again
        member.send('写一下', project=str(project))
        self.assertEqual(FakeAPI.seen[-1]['body']['model'], 'deepseek-v4-pro')

    def test_a_model_chosen_in_settings_wins_even_when_it_is_flash(self):
        """User request 2026-11-03: a model chosen in settings is used exactly as chosen; a chosen Flash is a choice,
        not the automatic switch's default. groupchat sets `pinned` from the saved choice (versions.Pins.chosen)."""
        self.keys.save('deepseek', 'sk-test-1234567890')
        project = self.root / 'game'
        project.mkdir()
        member = self.deepseek()
        member.pinned = True  # the user chose Flash in settings (the channel default, but an explicit choice)
        member.send('写一下', project=str(project))
        self.assertEqual(FakeAPI.seen[-1]['body']['model'], 'deepseek-flash')  # a change round stays Flash
        member.model = 'deepseek-v4-pro'  # the user chose Pro instead
        member.send('写一下', project=str(project))
        self.assertEqual(FakeAPI.seen[-1]['body']['model'], 'deepseek-v4-pro')
        # a chosen Pro with pictures: pictures are described, not sent (Pro is text-only)
        member.send('照图改', project=str(project), images=[('a.png', b'\x89PNG', 'png')])
        body = FakeAPI.seen[-1]['body']
        self.assertEqual(body['model'], 'deepseek-v4-pro')
        self.assertIn('看不到图片内容', body['messages'][0]['content'])
        # unchoosing returns the automatic switch
        member.pinned = False
        member.model = 'deepseek-flash'
        member.send('写一下', project=str(project))
        self.assertEqual(FakeAPI.seen[-1]['body']['model'], 'deepseek-v4-pro')

    def test_a_change_round_with_pictures_tells_the_user_it_used_flash(self):
        """User request 2026-11-01: changing files with pictures runs on Flash; the reply says so, the prompt never."""
        self.keys.save('deepseek', 'sk-test-1234567890')
        project = self.root / 'game'
        project.mkdir()
        member = self.deepseek()
        picture = [('a.png', b'\x89PNG', 'png')]
        notice = member.model_notice(str(project), picture)
        self.assertIn('deepseek-flash', notice)
        self.assertIn('图片', notice)
        self.assertIsNone(member.model_notice(str(project)))  # Pro as usual: nothing to say
        self.assertIsNone(member.model_notice(None, picture))  # a chat with pictures is Flash anyway
        member.model = 'deepseek-v4-pro'  # pinned: no switch happened
        self.assertIsNone(member.model_notice(str(project), picture))
        member.model = 'deepseek-flash'
        chat =GroupChat(self.root / 'c', members={'deepseek': member}, models=FakeModels(), autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        events = []
        chat.on_event = lambda kind, data: events.append((kind, data))
        chat.busy['deepseek'] = {'images': picture}
        stats = {'sent_chars': 0, 'fetches': 0}
        with patch.object(member, 'send', return_value='照图改好了。') as send:
            reply = chat.converse('deepseek', '照图改', stats, project=str(project))
        self.assertNotIn('flash', str(send.call_args.args[0]).lower())  # the member is never told its model
        self.assertEqual(stats['model_notice'], notice)
        chat.busy.pop('deepseek')
        with patch.object(chat, 'note_model'):
            chat._finish('deepseek', dict(stats, reply=reply), 1)
        kinds = [kind for kind, data in events]
        self.assertEqual(events[kinds.index('reply') + 1:][0], ('notice', {'text': notice}))  # right below her reply
        self.assertNotIn('deepseek-flash', events[kinds.index('reply')][1]['text'])
        events.clear()
        stats = {'sent_chars': 0, 'fetches': 0}
        with patch.object(member, 'send', return_value='改好了。'):
            chat.converse('deepseek', '改', stats, project=str(project))
        self.assertNotIn('model_notice', stats)

    def test_other_services_never_switch_model(self):
        self.keys.save('deepseek', 'sk-test-1234567890')
        project = self.root / 'game'
        project.mkdir()
        other = APIMember('deepseek', '代理', self.url, 'deepseek-flash', self.keys)  # same model name, not DeepSeek's service
        other.send('写一下', project=str(project))
        self.assertEqual(FakeAPI.seen[-1]['body']['model'], 'deepseek-flash')

    def test_a_change_round_may_use_more_tool_calls_than_a_chat(self):
        self.keys.save('deepseek', 'sk-test-1234567890')
        project = self.root / 'game'
        project.mkdir()
        member = self.member()
        # alternating arguments: the same call over and over is stopped as going in circles (test_shell_loop)
        FakeAPI.script = [self.call('list_files', {'recursive': i % 2 == 1}, f'c{i}') for i in range(APIMember.MAX_STEPS)]
        # a chat round used up gets the wrap-up answer in words too (2026-11-06), not a bare error
        self.assertTrue(member.send('看看', read=str(project)).startswith(f'（工具已用满 {APIMember.MAX_STEPS} 轮，查看停在这里'))
        FakeAPI.script = [self.call('list_files', {'recursive': i % 2 == 1}, f'c{i}') for i in range(APIMember.MAX_STEPS + 5)] + [
            {'role': 'assistant', 'content': '做完了。'}]
        self.assertEqual(member.send('写一下', project=str(project)), '做完了。')
        # 2026-11-06 (shared shell): with going-in-circles stopped in code, the cap is only the last insurance
        self.assertEqual(APIMember.CHANGE_STEPS, 150)
        # used up in a change round: the wrap-up answer still has a tool call and no words -> stopped with an error
        FakeAPI.script = [self.call('list_files', {'recursive': i % 2 == 1}, f'c{i}') for i in range(APIMember.CHANGE_STEPS + 1)]
        with self.assertRaisesRegex(RuntimeError, f'超过 {APIMember.CHANGE_STEPS} 轮'):
            member.send('写一下', project=str(project))

    def test_a_change_round_that_uses_up_its_tools_still_says_what_it_did(self):
        """2026-11-01: DeepSeek was cut off right after its last change with no word on it. The last tool round
        still runs, then one answer in words only; a tool call in that answer is not run."""
        self.keys.save('deepseek', 'sk-test-1234567890')
        project = self.root / 'game'
        project.mkdir()
        member = self.member()
        steps = APIMember.CHANGE_STEPS
        FakeAPI.script = [self.call('list_files', {'recursive': i % 2 == 1}, f'c{i}') for i in range(steps - 1)] + [
            self.call('write_file', {'path': 'last.gd', 'content': 'x\n'}, 'last'),
            {'role': 'assistant', 'content': '改了 last.gd；没做完：存档；没验：测试没跑。'}]
        reply = member.send('写一下', project=str(project))
        self.assertEqual((project / 'last.gd').read_text(encoding='utf-8'), 'x\n')  # the last round's change was made
        self.assertIn(f'用满 {steps} 轮', reply)
        self.assertTrue(reply.endswith('改了 last.gd；没做完：存档；没验：测试没跑。'))
        self.assertEqual(len(FakeAPI.seen), steps + 1)
        last = FakeAPI.seen[-1]['body']
        self.assertEqual(last['tool_choice'], 'none')
        self.assertEqual(last['messages'][-1]['role'], 'user')
        self.assertIn('不能再调用工具', last['messages'][-1]['content'])
        # the wrap-up answers with words and a tool call anyway: the words are kept, the call is not run
        FakeAPI.seen = []
        FakeAPI.script = [self.call('list_files', {'recursive': i % 2 == 1}, f'c{i}') for i in range(steps)] + [
            dict(self.call('write_file', {'path': 'sneaky.gd', 'content': 'y\n'}, 'w'), content='就到这里。')]
        self.assertTrue(member.send('写一下', project=str(project)).endswith('就到这里。'))
        self.assertFalse((project / 'sneaky.gd').exists())
        self.assertEqual(len(FakeAPI.seen), steps + 1)

    def test_stopping_during_the_last_tool_round_sends_no_wrap_up(self):
        from memorynet.gpt_tools import ProjectTools
        self.keys.save('deepseek', 'sk-test-1234567890')
        project = self.root / 'game'
        project.mkdir()
        cancelled = threading.Event()
        run, count = ProjectTools.run, []

        def counting(tools, name, arguments):
            count.append(name)
            if len(count) == APIMember.CHANGE_STEPS:
                cancelled.set()  # the user presses stop while the last tool runs
            return run(tools, name, arguments)
        FakeAPI.script = [self.call('list_files', {'recursive': i % 2 == 1}, f'c{i}') for i in range(APIMember.CHANGE_STEPS)]
        with patch.object(ProjectTools, 'run', counting), self.assertRaisesRegex(RuntimeError, '已停止'):
            self.member().send('写一下', cancelled=cancelled, project=str(project))
        self.assertEqual(len(FakeAPI.seen), APIMember.CHANGE_STEPS)

    def test_any_compatible_service_can_be_added_but_never_over_plain_http(self):
        registry = Registry(self.root, self.keys)
        with self.assertRaisesRegex(ValueError, 'https'):
            registry.add_custom('通义', 'http://api.example.com/v1', 'qwen-x', 'sk-test-1234567890')
        mid = registry.add_custom('本机模型', 'http://127.0.0.1:11434/v1', 'local-7b', 'none-needed')
        other = registry.add_custom('通义', 'https://api.example.com/v1/', 'qwen-x', 'sk-test-1234567890', vision=True)
        built = registry.build()
        self.assertEqual((built[other].label, built[other].base_url, built[other].vision), ('通义', 'https://api.example.com/v1', True))
        self.assertIn(mid, built)
        self.assertNotIn('sk-test', (self.root / 'members.json').read_text(encoding='utf-8'))

    def test_registry_adds_and_removes_without_secrets_in_its_file(self):
        registry = Registry(self.root, self.keys)
        registry.add_preset('deepseek', 'sk-test-1234567890')
        self.assertNotIn('sk-test', (self.root / 'members.json').read_text(encoding='utf-8'))
        built = registry.build()
        self.assertEqual(built['deepseek'].label, 'DeepSeek')
        registry.remove('deepseek')
        self.assertEqual(registry.build(), {})
        self.assertIsNone(self.keys.load('deepseek'))

    def test_built_in_members_can_all_be_hidden_without_disabling_api_members(self):
        registry = Registry(self.root, self.keys)
        registry.set_hidden('codex', True)
        registry.set_hidden('gpt', True)
        self.assertEqual(sorted(all_members(registry)), ['claude'])
        registry.set_hidden('claude', True)
        self.assertEqual(all_members(registry), {})
        registry.add_preset('deepseek', 'sk-test-1234567890')
        self.assertEqual(sorted(all_members(registry)), ['deepseek'])
        with self.assertRaises(KeyError):
            registry.set_hidden('deepseek', True)  # only built-in members are hidden; API members are removed
        registry.set_hidden('codex', False)
        self.assertEqual(sorted(all_members(registry)), ['codex', 'deepseek'])

    def test_gpt_or_claude_by_key_is_the_same_member_one_way_at_a_time(self):
        # user 2026-11-18: one AI is one member; the key replaces her sign-in, removing it switches her back
        from memorynet.members import all_members
        from memorynet.connectors import CLIConnector, GPTConnector
        registry = Registry(self.root, self.keys)
        asked = []
        member = registry.add_preset('openai', 'sk-test-1234567890',
                                     models=lambda url, key: asked.append((url, key)) or ['text-embedding-3', 'gpt-7', 'gpt-6.1'])
        self.assertEqual((member, asked), ('gpt', [('https://api.openai.com/v1', 'sk-test-1234567890')]))
        everyone = all_members(registry)
        self.assertIsInstance(everyone['gpt'], APIMember)
        self.assertEqual((everyone['gpt'].label, everyone['gpt'].model), ('GPT', 'gpt-6.1'))
        self.assertIsInstance(everyone['claude'], CLIConnector)
        self.assertNotIn('openai', everyone)
        registry.remove('gpt')
        self.assertIsInstance(all_members(registry)['gpt'], GPTConnector)
        self.assertIsNone(self.keys.load('gpt'))
        # the preset's model is gone: the first of its family the service lists, never an embedding model
        registry.add_preset('anthropic', 'sk-ant-test-123456', models=lambda url, key: ['claude-haiku-5-5', 'claude-opus-6'])
        self.assertEqual(all_members(registry)['claude'].model, 'claude-opus-6')
        registry.add_preset('grok', 'xai-test-12345678', models=lambda url, key: ['text-embed'])
        self.assertEqual(registry.build()['grok'].model, 'grok-4')

    def test_gemini_is_a_member_of_her_own(self):
        # user 2026-11-22: Gemini gets its own entry. Google lists "models/gemini-…": an embedding or speech model
        # listed first must not be picked, the preset's model is used.
        registry = Registry(self.root, self.keys)
        asked = []
        member = registry.add_preset('gemini', 'AIza-test-1234567890', models=lambda url, key: asked.append(url)
                                     or ['models/embedding-001', 'models/gemini-embedding-001', 'models/gemini-flash-latest'])
        self.assertEqual((member, asked), ('gemini', ['https://generativelanguage.googleapis.com/v1beta/openai']))
        gemini = registry.build()['gemini']
        self.assertEqual((gemini.label, gemini.model, gemini.vision), ('Gemini', 'gemini-flash-latest', True))
        self.assertRegex('叫 gemini 来看看', gemini.mention)

    def test_a_member_is_kept_only_with_a_model_that_answers(self):
        # Codex 11-22: gemini-2.5-flash was kept though closed to new users; she showed connected and could not answer.
        # One message is tried before keeping her; the next model of the preset is tried when the first cannot answer.
        from memorynet.members import PRESETS
        registry = Registry(self.root, self.keys)
        self.assertNotEqual(PRESETS['gemini']['model'], 'gemini-2.5-flash')
        tried = []

        def only_lite(url, key, model):
            tried.append(model)
            if model != 'gemini-3.5-flash-lite':
                raise LookupError(404)
        registry.add_preset('gemini', 'AIza-test-1234567890', models=lambda u, k: ['models/gemini-2.5-flash'], chat=only_lite)
        self.assertEqual(tried, ['gemini-flash-latest', 'gemini-3.5-flash-lite'])
        self.assertEqual(registry.build()['gemini'].model, 'gemini-3.5-flash-lite')
        self.assertNotIn('also', registry.added()[0])
        # nothing answers (closed, or no quota: 429): not kept, the old key and model stay
        with self.assertRaisesRegex(ValueError, '试发一句话没有成功'):
            registry.add_preset('gemini', 'AIza-new-1234567890', models=lambda u, k: [], chat=lambda u, k, m: (_ for _ in ()).throw(LookupError(429)))
        self.assertEqual((self.keys.load('gemini'), registry.build()['gemini'].model), ('AIza-test-1234567890', 'gemini-3.5-flash-lite'))
        # a refused key says so; a service not reached is not taken as "cannot answer"

        def refuse(url, key, model):
            raise PermissionError('密钥不对')
        with self.assertRaises(PermissionError):
            registry.add_preset('kimi', 'sk-test-1234567890', models=lambda u, k: ['kimi-k2'], chat=refuse)

        def down(url, key, model):
            raise OSError('timed out')
        with self.assertRaisesRegex(ValueError, '连不上 Kimi'):
            registry.add_preset('kimi', 'sk-test-1234567890', models=lambda u, k: ['kimi-k2'], chat=down)
        self.assertNotIn('kimi', [i['id'] for i in registry.added()])
        # Ollama on this computer is not asked this way (it says itself which models can chat)
        registry.add_preset('ollama', '', models=lambda u, k: ['qwen3:8b'], can_chat=lambda u, m: True, chat=refuse)

    def test_a_busy_server_tries_the_next_model_and_is_not_blamed_on_the_network(self):
        # User 11-24: gemini-flash-latest gave 503 with a good key; the backup model was not tried and she was told
        # to check her network
        import io
        import urllib.error
        registry = Registry(self.root, self.keys)
        tried = []

        def busy_first(url, key, model):
            tried.append(model)
            if model == 'gemini-flash-latest':
                raise urllib.error.HTTPError(url, 503, 'Service Unavailable', {}, io.BytesIO(b''))
        registry.add_preset('gemini', 'AIza-test-1234567890', models=lambda u, k: [], chat=busy_first)
        self.assertEqual(tried, ['gemini-flash-latest', 'gemini-3.5-flash-lite'])
        self.assertEqual(registry.build()['gemini'].model, 'gemini-3.5-flash-lite')

        def all_busy(url, key, model):
            raise urllib.error.HTTPError(url, 503, 'Service Unavailable', {}, io.BytesIO(b''))
        with self.assertRaises(ValueError) as said:
            registry.add_preset('gemini', 'AIza-new-1234567890', models=lambda u, k: [], chat=all_busy)
        self.assertIn('503', str(said.exception))
        self.assertNotIn('检查一下网络', str(said.exception))
        self.assertEqual(self.keys.load('gemini'), 'AIza-test-1234567890')

        # another error code is named; a timeout says so
        def odd(url, key, model):
            raise urllib.error.HTTPError(url, 402, 'Payment Required', {}, io.BytesIO(b''))
        with self.assertRaisesRegex(ValueError, '402'):
            registry.add_preset('kimi', 'sk-test-1234567890', models=lambda u, k: ['kimi-k2'], chat=odd)

        def slow(url, key, model):
            raise TimeoutError('timed out')
        with self.assertRaisesRegex(ValueError, '30 秒'):
            registry.add_preset('kimi', 'sk-test-1234567890', models=lambda u, k: ['kimi-k2'], chat=slow)
        self.assertNotIn('kimi', [i['id'] for i in registry.added()])

    def test_try_chat_tells_a_refused_key_from_a_closed_model(self):
        import io
        import urllib.error
        from unittest import mock
        from memorynet.members import try_chat
        for code, error in ((401, PermissionError), (403, LookupError), (404, LookupError), (429, LookupError), (500, urllib.error.HTTPError)):
            failure = urllib.error.HTTPError('u', code, 'x', {}, io.BytesIO(b''))
            with mock.patch('urllib.request.urlopen', side_effect=failure), self.assertRaises(error):
                try_chat('https://example.com/v1', 'k', 'm')
        # Codex 11-22: a 200 with no answer in it was taken as answered
        answer = {'choices': [{'message': {'role': 'assistant', 'content': 'hi'}}]}
        said = lambda content: json.dumps({'choices': [{'message': {'role': 'assistant', 'content': content}}]}).encode()
        # Codex 11-22 again: an empty or non-text `content` was taken as answered too
        for body, error in ((b'{"choices": []}', LookupError), (b'not json', LookupError), (b'[]', LookupError),
                            (said(''), LookupError), (said('  \n'), LookupError), (said(None), LookupError),
                            (said(42), LookupError), (said([{'type': 'text', 'text': 'hi'}]), LookupError),
                            (b'{"choices": [{"message": {"role": "assistant"}}]}', LookupError),
                            (json.dumps(answer).encode(), None)):
            reply = mock.MagicMock()
            reply.__enter__.return_value.read.return_value = body
            with mock.patch('urllib.request.urlopen', return_value=reply) as sent:
                if error:
                    with self.assertRaises(error):
                        try_chat('https://example.com/v1', 'k', 'm')
                else:
                    try_chat('https://example.com/v1', 'k', 'm')
            # Codex 11-22: o-series models refuse max_tokens; the try is shaped like a real message, with no token cap
            request = json.loads(sent.call_args[0][0].data)
            self.assertEqual(set(request), {'model', 'messages'})

    def test_a_new_key_or_a_custom_service_is_kept_only_when_it_answers(self):
        # Codex 11-22: a refused key filled in again was kept; the custom way is checked the same
        registry = Registry(self.root, self.keys)
        registry.add_preset('kimi', 'sk-old-1234567890')

        def refuse(url, key, model):
            raise PermissionError('密钥不对')
        with self.assertRaises(PermissionError):
            registry.replace_key('kimi', 'sk-bad-1234567890', models=lambda u, k: ['kimi-k2'], chat=refuse)
        with self.assertRaisesRegex(ValueError, '试发一句话没有成功'):
            registry.replace_key('kimi', 'sk-bad-1234567890', models=lambda u, k: [], chat=lambda u, k, m: (_ for _ in ()).throw(LookupError(429)))
        self.assertEqual(self.keys.load('kimi'), 'sk-old-1234567890')
        registry.replace_key('kimi', 'sk-new-1234567890', models=lambda u, k: [], chat=lambda u, k, m: None)
        self.assertEqual(self.keys.load('kimi'), 'sk-new-1234567890')
        with self.assertRaises(KeyError):
            registry.replace_key('nobody', 'sk-new-1234567890')
        with self.assertRaises(PermissionError):
            registry.add_custom('Other', 'https://api.example.com/v1', 'm1', 'sk-x-1234567890', chat=refuse)
        self.assertNotIn('other', [i['id'] for i in registry.added()])
        registry.add_custom('Local', 'http://127.0.0.1:8000/v1', 'm1', 'local-no-key', chat=refuse)  # this computer: not asked
        self.assertIn('local', [i['id'] for i in registry.added()])

    def test_a_member_not_set_up_is_not_invited_until_she_is(self):
        # user 2026-11-22: "接入几个显示几个". Not installed / not signed in / no key: out of both rooms' invitations;
        # connected later, back in, but only where it was taken out (a box the user unticked stays unticked).
        from types import SimpleNamespace
        from memorynet.members import follow_status
        here, there = SimpleNamespace(enabled={'codex', 'claude'}), SimpleNamespace(enabled={'claude'})
        follow_status((here, there, None), 'codex', False, '未安装')
        follow_status((here, there), 'claude', False, '连接超时')  # a passing failure keeps her
        self.assertEqual((here.enabled, there.enabled), ({'claude'}, {'claude'}))
        follow_status((here, there), 'codex', True, '已登录')
        self.assertEqual((here.enabled, there.enabled), ({'codex', 'claude'}, {'claude'}))
        follow_status((here, there), 'claude', False, '未登录')
        there.enabled.add('claude')  # the user ticks her again meanwhile
        follow_status((here, there), 'claude', True, '已登录')
        self.assertEqual((here.enabled, there.enabled), ({'codex', 'claude'}, {'claude'}))

    def test_a_refused_key_is_not_kept_and_ollama_needs_no_key(self):
        registry = Registry(self.root, self.keys)

        def refuse(url, key):
            raise PermissionError('密钥不对')
        with self.assertRaises(PermissionError):
            registry.add_preset('kimi', 'sk-test-1234567890', models=refuse)
        self.assertEqual((registry.added(), self.keys.load('kimi')), ([], None))
        with self.assertRaisesRegex(ValueError, 'Ollama'):
            registry.add_preset('ollama', '', models=lambda url, key: [])  # running, but no model pulled yet

        def down(url, key):
            raise OSError('refused')
        with self.assertRaisesRegex(ValueError, '打开 Ollama'):
            registry.add_preset('ollama', '', models=down)
        registry.add_preset('ollama', '', models=lambda url, key: ['qwen3:8b'], can_chat=lambda url, m: True)
        built = registry.build()['ollama']
        self.assertEqual((built.base_url, built.model), ('http://127.0.0.1:11434/v1', 'qwen3:8b'))
        self.assertTrue(built.status()[0])

    def test_an_unchecked_key_keeps_the_old_way_and_ollama_skips_embedding_models(self):
        registry = Registry(self.root, self.keys)
        registry.add_preset('openai', 'sk-old-1234567890', models=lambda url, key: ['gpt-6.1'])

        def timeout(url, key):
            raise TimeoutError('slow')
        for broken in (timeout, lambda url, key: (_ for _ in ()).throw(ValueError('not json'))):
            with self.assertRaisesRegex(ValueError, '没有保存'):
                registry.add_preset('openai', 'sk-new-1234567890', models=broken)
            with self.assertRaisesRegex(ValueError, '没有保存'):
                registry.add_preset('kimi', 'sk-new-1234567890', models=broken)
        self.assertEqual(self.keys.load('gpt'), 'sk-old-1234567890')
        self.assertEqual([i['id'] for i in registry.added()], ['gpt'])
        self.assertIsNone(self.keys.load('kimi'))
        with self.assertRaisesRegex(ValueError, '能聊天的模型'):
            registry.add_preset('ollama', '', models=lambda url, key: ['embeddinggemma', 'nomic-embed-text'])
        registry.add_preset('ollama', '', models=lambda url, key: ['embeddinggemma', 'qwen3:8b'],
                            can_chat=lambda url, m: True)
        self.assertEqual(registry.build()['ollama'].model, 'qwen3:8b')

    def test_ollama_must_say_a_model_can_chat(self):
        """The real /api/show query, against a stand-in Ollama: an embedding model without 'embed' in its name is
        not picked, and a server that does not say keeps the old connection."""
        from memorynet.members import can_chat_locally
        said = {'bge-m3': ['embedding'], 'llama3': ['completion', 'tools'], 'mystery': None}

        class Show(BaseHTTPRequestHandler):
            def do_POST(self):
                model = json.loads(self.rfile.read(int(self.headers['Content-Length'])))['model']
                if model == 'broken':
                    self.send_error(500)
                    return
                body = json.dumps({} if said.get(model) is None else {'capabilities': said[model]}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        server = HTTPServer(('127.0.0.1', 0), Show)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}/v1'
        self.assertEqual([can_chat_locally(url, m) for m in ('bge-m3', 'llama3', 'mystery', 'broken')],
                         [False, True, None, None])
        registry = Registry(self.root, self.keys)
        ask = lambda base, m: can_chat_locally(url, m)
        registry.add_preset('openai', 'sk-old-1234567890', models=lambda u, k: ['gpt-6.1'])
        with self.assertRaisesRegex(ValueError, '能聊天的模型'):
            registry.add_preset('ollama', '', models=lambda u, k: ['bge-m3'], can_chat=ask)
        for unsure in (['mystery'], ['bge-m3', 'broken']):
            with self.assertRaisesRegex(ValueError, '没有保存'):
                registry.add_preset('ollama', '', models=lambda u, k: unsure, can_chat=ask)
        self.assertEqual([i['id'] for i in registry.added()], ['gpt'])
        registry.add_preset('ollama', '', models=lambda u, k: ['bge-m3', 'mystery', 'llama3'], can_chat=ask)
        self.assertEqual(registry.build()['ollama'].model, 'llama3')

    def test_a_new_way_of_connecting_drops_the_old_model_choice(self):
        from memorynet.versions import Pins
        pins = Pins(self.root)
        (self.root / 'pins.json').write_text('{"gpt": "gpt-old"}', encoding='utf-8')
        pins.set('claude', 'claude-opus-5-5', 'max', home_effort='high')
        pins.set('deepseek', 'deepseek-v4-pro', 'high')
        pins.clear('gpt')
        pins.clear('claude')
        self.assertEqual(pins.all(), {'deepseek': 'deepseek-v4-pro'})
        self.assertNotIn('claude', pins.choices())

    def test_an_api_member_joins_the_group_by_its_own_name(self):
        self.keys.save('deepseek', 'sk-test-1234567890')
        chat = GroupChat(self.root / 'c', members={'codex': FakeMember('codex'), 'deepseek': self.member()}, models=FakeModels(),
                         autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        self.assertEqual(list(chat.send('DeepSeek，你好')), ['deepseek'])
        # Her identity is in the system message; the current materials precede the original user line.
        messages = FakeAPI.seen[-1]['body']['messages']
        self.assertEqual(messages[0]['role'], 'system')
        self.assertIn('我是 DeepSeek', messages[0]['content'])
        # the user's line says when it was said (user 2026-11-02), like every recent line
        said = chat.net.db.execute("SELECT created FROM originals WHERE speaker='user' ORDER BY id DESC LIMIT 1").fetchone()[0]
        said = datetime.datetime.fromisoformat(said).astimezone()
        self.assertEqual(messages[-1]['role'], 'user')
        materials, line = messages[-1]['content'].split('\n\n[用户这条消息]\n', 1)
        self.assertTrue(materials.startswith('[软件提供的当轮材料]\n'))
        self.assertIn('本轮交付文件夹：', materials)
        self.assertNotIn('本轮交付文件夹：', messages[0]['content'])
        self.assertEqual(line, f'用户（{said:%H:%M}）：DeepSeek，你好')
        self.assertEqual(chat.invited('深度求索和 Codex 看看'), ['codex', 'deepseek'])
        FakeAPI.status = 401
        result = chat.send('DeepSeek 在吗')
        self.assertIn('密钥无效', result['deepseek']['error'])
        self.assertEqual(chat.recent_errors()[0]['retried'], 0)  # a bad key is not retried


class CodexByKeyTest(unittest.TestCase):
    """Codex by API key (user 2026-11-19): her own Codex home in Leswi's accounts folder, the user's ~/.codex untouched."""
    def setUp(self):
        from memorynet import paths
        self.root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(paths, 'APP_DATA', self.root / 'appdata'))
        from memorynet.connectors import CLIConnector
        self.codex = CLIConnector('codex', exe='codex.exe')

    def fake_login(self, code=0, said=b'', trial_code=0, trial_text='hi', trial_timeout=False):
        calls = []

        def run(args, input=None, env=None, **kw):
            calls.append({'args': args, 'input': input, 'home': env.get('CODEX_HOME')})
            if 'exec' in args:
                self.assertTrue(pathlib.Path(env['CODEX_HOME'], 'auth.json').is_file())
                if trial_timeout:
                    raise subprocess.TimeoutExpired(args, kw['timeout'])
                events = json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': trial_text}})
                return type('R', (), {'returncode': trial_code, 'stdout': events.encode('utf-8'), 'stderr': said})()
            if code == 0:
                pathlib.Path(env['CODEX_HOME'], 'auth.json').write_text('{}')
            return type('R', (), {'returncode': code, 'stdout': b'', 'stderr': said})()
        return calls, run

    def test_key_goes_on_stdin_into_her_own_home_and_back(self):
        from memorynet import connector_codex
        self.assertFalse(self.codex.by_key)
        self.assertEqual(self.codex.billing, 'subscription')
        self.assertNotEqual(self.codex.env().get('CODEX_HOME'), str(connector_codex.key_home()))
        calls, run = self.fake_login()
        with patch('memorynet.connectors.subprocess.run', run):
            self.codex.login_with_key(' sk-test-12345678 ')
        self.assertEqual(calls[0]['input'], b'sk-test-12345678')
        self.assertIn('--with-api-key', calls[0]['args'])
        self.assertFalse(any('sk-test' in str(a) for a in calls[0]['args']))  # never on the command line
        self.assertIn('exec', calls[1]['args'])
        self.assertIn('--ephemeral', calls[1]['args'])
        self.assertEqual(calls[1]['home'], calls[0]['home'])
        self.assertNotIn(b'sk-test', calls[1]['input'])
        home = connector_codex.key_home()
        self.assertEqual(pathlib.Path(calls[0]['home']).parent, home.parent)  # logged in beside her home, then moved in
        self.assertFalse(pathlib.Path(calls[0]['home']).exists())
        self.assertIn('accounts', home.parts)  # members' file tools refuse it (gpt_tools._secret)
        self.assertTrue(self.codex.by_key)
        self.assertEqual(self.codex.env()['CODEX_HOME'], str(home))
        self.assertEqual(connector_codex.home(), home)  # her drawn pictures are looked for there
        self.assertEqual(self.codex.billing, 'api')
        self.codex.forget_key()
        self.assertFalse(home.exists())
        self.assertFalse(self.codex.by_key)
        self.assertEqual(self.codex.billing, 'subscription')

    def test_refused_key_leaves_nothing_and_is_not_repeated(self):
        from memorynet import connector_codex
        calls, run = self.fake_login(code=1, said=b'bad key sk-test-12345678')
        with patch('memorynet.connectors.subprocess.run', run), self.assertRaises(RuntimeError) as caught:
            self.codex.login_with_key('sk-test-12345678')
        self.assertNotIn('sk-test-12345678', str(caught.exception))
        self.assertFalse(connector_codex.key_home().exists())
        self.assertFalse(self.codex.by_key)
        with self.assertRaises(ValueError):
            self.codex.login_with_key('short')

    def test_a_refused_new_key_keeps_the_key_she_had(self):
        # Codex review 2026-11-19: a failed login used to delete her whole key home, the working key with it
        from memorynet import connector_codex
        calls, run = self.fake_login()
        with patch('memorynet.connectors.subprocess.run', run):
            self.codex.login_with_key('sk-old-12345678')
        (connector_codex.key_home() / 'auth.json').write_text('old key')
        calls, run = self.fake_login(code=1, said=b'bad key')
        with patch('memorynet.connectors.subprocess.run', run), self.assertRaisesRegex(RuntimeError, '原来的登录没动'):
            self.codex.login_with_key('sk-new-12345678')
        self.assertEqual((connector_codex.key_home() / 'auth.json').read_text(), 'old key')
        self.assertTrue(self.codex.by_key)
        self.assertEqual([p.name for p in connector_codex.key_home().parent.iterdir()], ['codex-key'])  # no leftovers
        calls, run = self.fake_login()
        with patch('memorynet.connectors.subprocess.run', run):
            self.codex.login_with_key('sk-new-12345678')
        self.assertEqual((connector_codex.key_home() / 'auth.json').read_text(), '{}')  # an accepted key replaces it
        self.assertEqual([p.name for p in connector_codex.key_home().parent.iterdir()], ['codex-key'])

    def test_a_failed_trial_leaves_the_existing_login_in_place(self):
        from memorynet import connector_codex
        home = connector_codex.key_home()
        for old in (None, 'old key'):
            if old:
                home.mkdir(exist_ok=True)
                (home / 'auth.json').write_text(old)
            for trial in ({'trial_code': 1}, {'trial_text': ' \n'}, {'trial_text': None}, {'trial_timeout': True}):
                with self.subTest(old=bool(old), trial=trial):
                    calls, run = self.fake_login(said=b'sk-test-12345678', **trial)
                    with patch('memorynet.connectors.subprocess.run', run), self.assertRaisesRegex(RuntimeError, '试发') as caught:
                        self.codex.login_with_key('sk-test-12345678')
                    self.assertNotIn('sk-test-12345678', str(caught.exception))
                    self.assertFalse(pathlib.Path(calls[0]['home']).exists())
                    if old:
                        self.assertEqual((home / 'auth.json').read_text(), old)
                    else:
                        self.assertFalse(home.exists())


class ChangedWayOfConnectingTest(unittest.TestCase):
    def test_the_open_connection_forgets_the_old_model_effort_and_lists(self):
        # Codex review 2026-11-19: only the file was cleared; the live connection kept the old way's model and effort
        root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        codex = FakeMember('codex')
        codex.model, codex.effort = None, ''
        chat = GroupChat(root / 'c', members={'codex': codex}, models=FakeModels(), autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        chat.model_options['codex'] = [{'model': 'gpt-old', 'label': 'gpt-old', 'efforts': [{'value': 'high', 'label': '高'}]}]
        chat.set_model_choice('codex', 'gpt-old', 'high', validate=True)
        chat.home_efforts[('codex', 'gpt-old')] = ['high']
        self.assertEqual((codex.model, codex.effort, codex.pinned), ('gpt-old', 'high', True))
        chat.forget_model_choice('codex')
        self.assertEqual((codex.model, codex.effort, codex.pinned), (None, '', False))
        self.assertNotIn('codex', chat.pins.choices())
        self.assertNotIn('codex', chat.model_options)
        self.assertEqual(chat.home_efforts, {})
        chat.forget_model_choice('nobody')  # a member not in the group: nothing to forget, no error


if __name__ == '__main__':
    unittest.main()
