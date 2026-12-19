"""Compare the prompts captured at the connector with the expected snapshots."""
import contextlib
import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from memorynet import chapters, layers, prompt, rounds
from memorynet.net import MemoryNet
from test_fewer_tokens import Base
from test_settings_stats import Echo


class Connector(Echo):
    def send(self, prompt, cancelled=None, **_):
        return super().send(prompt, cancelled)


class PromptSnapshots(Base):
    def test_english_work_material_keeps_originals_and_delivers_notices_once(self):
        member = Connector()
        chat = self.make({'codex': member})
        chat.prompt_english = lambda: True
        project = self.root / 'project'
        (project / '起点').mkdir(parents=True)
        (project / '起点' / '项目记录.md').write_text('# 项目记录\n', encoding='utf-8')
        chat.set_project(project)
        chapters.set_standing(chat.net, ['保留这条约定原文'])
        chat.keep_notice('保留这条旧通知原文', member='codex')
        with chat.net.lock:
            chat.net.db.execute('ALTER TABLE notices DROP COLUMN text_en')
        with contextlib.closing(MemoryNet(chat.net.folder, protector=chat.net.protector)) as reopened:
            self.assertIsNone(reopened.db.execute('SELECT text_en FROM notices').fetchone()['text_en'])
        chat.keep_notice('这条是双语通知', member='codex', english_text='This notice has both languages.')
        self.assertIn('这条是双语通知', chat.notices_block('codex'))

        chat.send('麻烦看一下', targets=['codex'])
        prompt = member.prompts[-1]
        self.assertIn('Our standing agreements:\n保留这条约定原文', prompt.base)
        self.assertIn('[Unfinished multi-round work] 起点/项目记录.md', prompt.opening)
        self.assertIn('[One-time software notices about your previous project work]', prompt.opening)
        self.assertIn('保留这条旧通知原文', prompt.opening)
        self.assertIn('This notice has both languages.', prompt.opening)
        self.assertNotIn('这条是双语通知', prompt.opening)
        self.assertIn('麻烦看一下', prompt.user)

        chat.send('再看一下', targets=['codex'])
        self.assertNotIn('保留这条旧通知原文', member.prompts[-1].opening)
        self.assertNotIn('This notice has both languages.', member.prompts[-1].opening)

    def test_only_ordinary_claude_chat_marks_recent_dialogue_for_separate_delivery(self):
        claude, codex = Connector(), Connector()
        claude.provider, claude.label, codex.provider = 'claude', 'Claude', 'codex'
        chat = self.make({'claude': claude, 'codex': codex})
        chat.send('早上好', targets=['claude'])
        self.assertTrue(claude.prompts[-1].claude_chat)
        chat.send('请规划团队任务', way=('team', ['claude']))
        self.assertFalse(claude.prompts[-1].claude_chat)
        chat.send('你好', targets=['codex'])
        self.assertFalse(codex.prompts[-1].claude_chat)

    def test_claude_chat_shortens_repeated_guidance_and_keeps_the_handoff_entry(self):
        claude, codex = Connector(), Connector()
        claude.provider, claude.label, claude.native_memory = 'claude', 'Claude', True
        chat = self.make({'claude': claude, 'codex': codex})
        project = self.root / 'project'
        project.mkdir()
        chat.set_project(project)

        chat.send('早上好', targets=['claude'])
        sent = str(claude.prompts[-1])
        self.assertIn('交下一棒调用 handoff', sent)
        self.assertIn('可交给的成员标识：codex', sent)
        self.assertIn('普通搜索不搜工作记录', sent)
        for omitted in ('都忙就排队', '逐行对比', '<接力单>', '默认写完自测', 'scope="home"', 'note_self'):
            self.assertNotIn(omitted, sent)

        chat.send('请规划团队任务', way=('team', ['claude']))
        self.assertIn('<接力单>', claude.prompts[-1])
        self.assertIn('默认写完自测', claude.prompts[-1])
        build_prompt = chat.prompt('claude', ['claude'], '修改说明', '', [], builder='claude', claude_chat=True)
        self.assertIn('默认写完自测', build_prompt)

        claude.native_memory = False
        chat.send('再说一句', targets=['claude'])
        fallback = claude.prompts[-1]
        self.assertIn('<交给>{"成员":"成员标识","做什么":"交代"}</交给>', fallback)

    def test_bookmarks_and_notices_are_located_without_rebuilding_the_opening(self):
        chat = self.make({'claude': Connector()})
        project = self.root / 'project'
        project.mkdir()
        chat.set_project(project)
        chat._leswi_note = lambda *, english=False: '[软件版本] 测试版本'
        chat.notices_block = lambda _member, *, english=False: '[软件告诉你，只说这一次] 测试通知'
        chat.recent_changes = lambda _member, *, english=False: '[最近改动] 测试文件'
        memories = chapters.join_memory('常驻约定', '本轮书签')
        sent = chat.prompt('claude', ['claude'], '看一下', memories, [])
        start, end = sent.delivery_span
        self.assertEqual(sent.opening[start:end], '本轮书签\n\n[软件告诉你，只说这一次] 测试通知')
        self.assertEqual(sent.opening[:start], '[软件版本] 测试版本\n\n')
        self.assertEqual(sent.opening[end:], '\n\n[最近改动] 测试文件')
        self.assertIn('常驻约定', sent.base)

    def test_ordinary_claude_chat_sends_the_home_line_in_the_message_not_the_system_prompt(self):
        from memorynet.connector_claude import chat_parts
        claude = Connector()
        claude.provider = 'claude'
        chat = self.make({'claude': claude})
        memories = chapters.join_memory('常驻约定', '本轮书签')
        systems = []
        for line in ('家里最近（刚才）：看书', '家里最近（刚才）：我在桌前干了一阵工作群的活'):
            chat.home_lately = lambda _member, trace=None, line=line, *, english=False: line
            sent = chat.prompt('claude', ['claude'], '你好', memories, [], claude_chat=True)
            system, message = chat_parts(sent)
            self.assertNotIn(line, system)
            self.assertIn('本轮书签\n\n' + line, message)
            start, end = sent.delivery_span
            self.assertTrue(sent.opening[start:end].startswith('本轮书签'))  # bookmarks still open the span
            systems.append(system)
        self.assertEqual(systems[0], systems[1])  # a new home line keeps the same session
        other = chat.prompt('claude', ['claude'], '你好', memories, [])
        self.assertIn('本轮书签\n\n家里最近', other.opening)

    def test_work_connectors_keep_turn_material_out_of_fixed_instructions(self):
        import threading
        from memorynet import chatgpt_signin, connector_claude
        from memorynet.attachments import FILE_HOW
        from memorynet.connector_deepseek import APIMember
        from memorynet.connectors import CLIConnector
        from tests.test_usage_receipts import sse

        names = {'codex': 'Codex', 'claude': 'Claude', 'gpt': 'GPT', 'deepseek': 'DeepSeek'}
        members = {key: Connector() for key in names}
        for key, member in members.items():
            member.provider, member.label = key, names[key]
        chat = self.make(members)
        project = self.root / 'project'
        project.mkdir()
        api = APIMember('deepseek', 'DeepSeek', 'http://127.0.0.1:1', 'fixture', None)
        cancelled = threading.Event()
        for key, label in names.items():
            for working in (False, True):
                with self.subTest(member=key, working=working), chat.pinned(str(project) if working else ''):
                    fixed = []
                    for index in (1, 2):
                        chat.notices_block = lambda _member, *, english=False: f'当轮通知{index}'
                        chat.home_lately = lambda _member, trace=None, *, english=False: f'生活近况{index}'
                        own = f'{label}：原来由我说{index}'
                        recent = ['用户：上一句话', own] + (['用户：附件5-1 文件.txt'] if index == 2 else [])
                        sent = chat.prompt(key, list(names) if working else [key], '只回复收到',
                                           chapters.join_memory('自己的长期记忆', f'相关书签{index}'), recent,
                                           builder=key if working else None, ordinary_chat=not working,
                                           claude_chat=key == 'claude' and not working)
                        sent = layers.add_delivery_folder(sent, f'本轮交付路径{index}', chat.project())
                        if key in ('codex', 'claude'):
                            system, message = sent.cli_parts()
                            if key == 'claude':
                                connector = CLIConnector('claude', exe='claude.exe')
                                _, path, message = connector_claude.prepare(
                                    connector, sent, True, system, message, 'claude.exe', self.root,
                                    self.root / 'out.txt', (), (), chat.project(), self.root, False, False, {})
                                system = path.read_text(encoding='utf-8')
                            self.assertIn(f'我：原来由我说{index}', message)
                        elif key == 'gpt':
                            events = ({'type': 'response.output_text.delta', 'delta': '收到'},
                                      {'type': 'response.completed', 'response': {'status': 'completed'}})
                            with patch.object(chatgpt_signin, '_sent', return_value=contextlib.nullcontext(sse(*events))) as send:
                                chatgpt_signin.respond_with_tools(sent, 'fixture', cancelled)
                            request = send.call_args.args[1]
                            system = request['input'][0]['content']
                            self.assertEqual(request['instructions'], chatgpt_signin.FIXED_INSTRUCTIONS)
                            self.assertIn({'role': 'assistant', 'content': f'原来由我说{index}'}, request['input'])
                            message = '\n'.join(item['content'] for item in request['input'][1:])
                        else:
                            messages = api.messages(sent)
                            system = messages[0]['content']
                            self.assertIn({'role': 'assistant', 'content': f'原来由我说{index}'}, messages)
                            message = '\n'.join(item['content'] for item in messages[1:])
                        fixed.append(system)
                        self.assertIn('自己的长期记忆', system)
                        for fixed_style in ('leswi-bars', 'attachment:1', '做完后用中文报告', '代码照旧用代码块'):
                            self.assertNotIn(fixed_style, system)
                        if working:
                            self.assertIn('只修改这个项目里与本次要求有关的文件', system)
                            self.assertIn('不要读取或输出账号凭证', system)
                        for current in (f'相关书签{index}', f'当轮通知{index}', f'生活近况{index}', f'本轮交付路径{index}'):
                            self.assertNotIn(current, system)
                            self.assertEqual(message.count(current), 1)
                        self.assertEqual(FILE_HOW in message, index == 2)
                        self.assertNotIn(FILE_HOW, system)
                        self.assertTrue(message.endswith('只回复收到'))
                    self.assertEqual(*fixed)

    def test_ordinary_claude_attachment_help_does_not_change_system_prompt(self):
        from memorynet.attachments import FILE_HOW
        from memorynet.connector_claude import chat_parts
        claude = Connector()
        claude.provider = 'claude'
        chat = self.make({'claude': claude})
        args = ('claude', ['claude'], '看看', '')
        system, _ = chat_parts(chat.prompt(*args, [], claude_chat=True))
        with_file = chat.prompt(*args, ['我：已交付附件5-1 说明.txt'], claude_chat=True)
        later, message = chat_parts(with_file)
        self.assertEqual(system, later)
        self.assertIn(FILE_HOW, message)

    def capture(self):
        codex, claude = Connector(), Connector()
        codex.provider = 'codex'
        claude.label, claude.native_memory = 'Claude', True
        codex.can_change_files = claude.can_change_files = True
        chat = self.make({'codex': codex, 'claude': claude})
        project = self.root / 'project'
        project.mkdir()
        private = self.root / 'private'
        private.mkdir()
        root = str(self.root)
        chat.user_said = lambda _member: '09:15'
        chat.home_lately = lambda _member, trace=None, *, english=False: '[家里最近] 看书'
        chat._leswi_note = lambda *, english=False: '[软件版本] 测试版本'
        chat.notices_block = lambda _member, *, english=False: '[软件告诉你] 测试通知'
        chat.recent_changes = lambda _member, *, english=False: '[最近改动] 更新一页'
        chat.skills.prompt_block = lambda *, native=False, english=False: '[技能] 测试技能'
        chat.mcp_servers_for = lambda **_: {'paint': {'label': '测试绘图', 'paid': True}}
        chat.mcp_root = self.root
        chat.round_scratch = lambda _: contextlib.nullcontext(self.root / 'scratch')
        invited = ['codex', 'claude']
        source = ({'scope': 'work', 'chapters': [2]},)
        memories = layers.Traced('自己的记忆' + chapters.OPENING_MARK + '这轮的记忆', source)
        recent = ['用户（09:10）：你好', 'Codex（09:11）：我在', '用户（09:12）：附件1-1 note.txt，图1-2 pic.png']
        out = {}

        def keep(name, sent):
            fields = {key: getattr(sent, key) for key in ('base', 'opening', 'recent', 'user', 'tail', 'mark', 'said')}
            fields.update(text=str(sent), system=sent.system(), message=sent.message(True), turns=sent.turns(),
                          memory_trace=sent.memory_trace)
            out[name] = json.loads(json.dumps(fields, ensure_ascii=False).replace(
                json.dumps(root)[1:-1], '[测试目录]'))

        def assemble(member='codex', **kwargs):
            return chat.prompt(member, invited, '看看项目', memories, recent, **kwargs)

        def send(name, member='codex', work=None, **kwargs):
            connector = chat.members[member]
            count = len(connector.prompts)
            chat.converse(member, assemble(member, **kwargs), project=work)
            self.assertEqual(len(connector.prompts), count + 1)
            keep(name, connector.prompts[-1])

        delivery = SimpleNamespace(instruction=lambda *, english=False: f'[文件交付] 本轮目录：{self.root / "delivery"}')
        files = SimpleNamespace(opening=lambda _request, *, english=False: '\n[本轮附件] 固定附件', take=lambda *_, **__: None)
        with patch.object(prompt, 'LESWI_HOME', '[软件目录]'), \
                patch.object(rounds, 'round_delivery', return_value=contextlib.nullcontext(delivery)), \
                patch.object(rounds, 'RoundFiles', return_value=contextlib.nullcontext(files)), \
                patch.object(rounds.preview, 'session', return_value=SimpleNamespace(
                    info=lambda: {'url': 'http://localhost/preview/'})):
            send('no-project')
            chat.set_project(project)
            send('chat-tags', change={'able': invited}, attached='[本轮看到图片]')
            send('chat-native', member='claude', change={'able': invited})
            send('build', work=str(project), builder='codex', change={'request': '看看项目\n改目录'})
            send('bystander', member='claude', builder='codex')
            send('publishing', change={'publishing': True})
            send('image-only', change={'unasked': True})
            for style in ('summary', 'discuss', 'conclude', 'rollcall'):
                send(style, style=style, drafts='测试意见')
            last_round = [{'member': 'codex', 'text': '先核对'}, {'member': 'claude', 'text': '再动手'}]
            with patch.object(chat, '_prepare', return_value=dict.fromkeys(invited, memories)), \
                    patch.object(chat, '_finish', return_value={}), patch.object(chat, '_wind_down'), \
                    patch.object(chat, '_record_stats'):
                chat._summarize('看看项目', invited, None, recent, {}, '', ['codex'], last_round)
                keep('summary-assignment', codex.prompts[-1])

            # Use the real late additions, including replacement across the full layered prompt.
            def capture_change(member, sent, directory=None, **_):
                chat.converse(member, sent, project=directory)
                return {'reply': '好的。'}

            action = assemble(builder='codex', change={'request': f'检查 {project}'},
                              attached=f'[附件路径] {project}')
            with patch.object(chat, '_timed', side_effect=capture_change), \
                    patch.object(chat, '_change', side_effect=lambda *_, action, **__: action()), \
                    patch('memorynet.changes.tempfile.mkdtemp', return_value=str(private)):
                outcome = chat._scoped_change('codex', action, '测试', ['a.txt'])
                self.assertNotIn('error', outcome)
                keep('scoped-build', codex.prompts[-1])
                with patch('memorynet.changes.Shadow', return_value=SimpleNamespace(available=True)), \
                        patch('memorynet.changes.release.publishing', return_value=False):
                    chat._free_change('codex', assemble(), '测试')
                    keep('free-build', codex.prompts[-1])
                    with patch.object(chat, '_full_round', return_value=True):
                        chat._free_change('codex', assemble(), '测试')
                        keep('free-power-already-said', codex.prompts[-1])
                with patch('memorynet.changes.release.publishing', return_value=True):
                    chat._free_change('codex', action, '测试')
                    keep('free-held', codex.prompts[-1])

            guest_folder = self.root / 'guest-persona'
            guest_folder.mkdir()
            guest = SimpleNamespace(persona=SimpleNamespace(folder=guest_folder, name='小伴', core=lambda: '自己的身份'))
            with patch.dict(chat.companions, {'claude': guest}), \
                    patch.object(chat, '_her_net', return_value=contextlib.nullcontext((chat.net, None))), \
                    patch.object(prompt.companion, 'mood_text', return_value='今天平静'), \
                    patch.object(chat, 'memory_for', return_value=SimpleNamespace(text=memories)), \
                    patch.object(chat, '_recent_lines', return_value=recent):
                send('guest-at-work', member='claude')
        return out

    def test_sent_prompts_match_the_work_layout_snapshots(self):
        actual = self.capture()
        self.assertEqual(actual.keys(), BASELINE.keys())
        for name, fields in actual.items():
            with self.subTest(scene=name):
                data = json.dumps(fields, ensure_ascii=False, sort_keys=True).encode('utf-8')
                self.assertEqual(hashlib.sha256(data).hexdigest(), BASELINE[name])


# Work prompts include the question-card instruction, the reply-language line (双语优化 2026-12-06)
# the long-job start-note rule (2026-12-08), and the work-only Mermaid and layout hints (2026-12-10).
BASELINE = {
    'no-project': '94ba93fa07d1f4f3a20dc6bb0a04de2ae1f619a73931b6f09eb378c721b1dfcb',
    'chat-tags': '5a6e8ee17d57216277284cad946ffb10e414e3415a95ccefe1dd8515a469cffa',
    # Native work prompts include the open_item and request_addon_install instructions.
    'chat-native': '5cd8871806e81870f5b15bbd82c11e0151417851f3157dfa79574083400e2c1d',
    'build': '069b73d4ce9064021bcd1ec95f88390262376390002d7374238f037551421b44',
    'bystander': '9774bc03e98773b929e8adbde24be41076e3b7f9759b7082591c616512068410',
    'publishing': '7a5db68c160ccca890a0de422f438a424a120114784250dd94fc77a32c99728f',
    'image-only': '812f4d95170b4f9ec99cd58865b632ef3b8399af185e32e0aa479a66f325ea21',
    'summary': '16757d10afebb8c22c21be2f84bcbdd068c93c0d21e9034cd74e0495a19479ad',
    'discuss': 'e6a566db7f6c2f4d579137d881d36c963477e3cb133dd5af138d56ee40e1f63f',
    'conclude': '8522f77eb97c06160cfc06f5bc399de52f4034c078647602d4f023e3450e3ff1',
    'rollcall': 'e897075c9245c2f9fb348052028126bbdfe1b37c058787724b197868cabd07eb',
    'summary-assignment': 'bfb0de8d2e78bfc70ffd0c11b7a928ce0cc6e7abf7ab8a92a43c542484632099',
    'scoped-build': 'ea780ba5905528918eaea7986369f13c5df2d57d6b5f6cd01eb19119886e1e23',
    'free-build': 'd1033227a409a3211930ccf53bba4236ed9208db46c1275760267c7c8adab6bb',
    'free-power-already-said': '027632070128c694c1b7c15edc37e1fae984b081df2ea8737862b20520cc5eef',
    'free-held': '7fde91291dce7b00f5ddc4da6943210d6640afc04fd188ec7c1dbce082248f37',
    # The guest receives the same evidence boundary as the life area's interaction guidance.
    'guest-at-work': '454ed67389e2422b286ddee675f21090b49a9f06f7a71101b3f3f6adf1d7e1af',
}
