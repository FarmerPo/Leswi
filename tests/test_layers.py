"""The prompt in three layers (user decision 2026-10-31: "醒来就记得这些东西"): what she knows, where we are, and the
user's line with nothing after it. Each kind of member receives them the way its service allows."""
import json
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import connector_claude, layers, paths, rounds
from memorynet.accounting import Accounting
from memorynet.connectors import CLIConnector
from memorynet.deliveries import Delivery
from memorynet.members import APIMember, KeyStore


def sample():
    return layers.Layered('我是 Claude，在用户的 AI 群聊里。', '之前聊过的：\n第 3 章 存档：定了先备份',
                          ['用户（原话 #5）：存档怎么办', '我（原话 #6）：先备份。', 'Codex（原话 #7）：同意'], '那就这么定')


class LayeredTests(unittest.TestCase):
    def test_one_text_keeps_every_layer_and_the_user_line_comes_last(self):
        prompt = sample()
        self.assertTrue(str(prompt).endswith('[用户这次说]\n那就这么定'))
        for part in ('我是 Claude', '第 3 章 存档', '我（原话 #6）：先备份。'):
            self.assertIn(part, prompt)
        self.assertNotIn('刚才：', prompt)  # user 2026-11-02: no heading, every line says who and when
        self.assertLess(prompt.index('我是 Claude'), prompt.index('之前聊过的'))
        self.assertLess(prompt.index('之前聊过的'), prompt.index('用户（原话 #5）'))

    def test_the_user_line_says_when_it_was_said(self):
        # user 2026-11-02: "我这次说的这句也要带上时间"
        prompt = layers.Layered('底子', '', ['用户（09:13）：存档怎么办', '我（09:14）：先备份。', 'Codex（09:15）：同意'],
                                '那就这么定', said='09:20')
        self.assertTrue(str(prompt).endswith('[用户这次说]\n用户（09:20）：那就这么定'))
        self.assertEqual(prompt.message(), '用户（09:20）：那就这么定')
        self.assertEqual(prompt.turns()[2], 'Codex（09:15）：同意\n用户（09:20）：那就这么定')  # named once, not twice
        self.assertTrue(layers.extend(prompt, '\n\n[原话]').message().startswith('用户（09:20）：那就这么定'))
        quiet = layers.Layered('底子', '', [], '[你们之间的聊天] 接着说', mark='', said='09:20')
        self.assertEqual(quiet.turns()[2], '[你们之间的聊天] 接着说')  # not the user speaking: no user head

    def test_her_own_lines_are_her_turns_and_the_others_speak_with_names(self):
        lead, turns, last = sample().turns()
        self.assertEqual(lead, [])
        self.assertEqual(turns, [('user', '用户（原话 #5）：存档怎么办'), ('assistant', '先备份。')])
        self.assertEqual(last, 'Codex（原话 #7）：同意\n用户：那就这么定')  # the others after her, then the user, one message

    def test_a_conversation_never_opens_with_her(self):
        prompt = layers.Layered('底子', '', ['我（原话 #2）：早', '用户（原话 #3）：嗯'], '在吗')
        lead, turns, last = prompt.turns()
        self.assertEqual(lead, ['我：早'])
        self.assertEqual(turns, [])
        self.assertEqual(last, '用户（原话 #3）：嗯\n用户：在吗')

    def test_what_a_fetch_brings_comes_after_the_user_line_and_keeps_the_layers(self):
        prompt = layers.extend(sample(), '\n\n[第 3 章的原话]\n……')
        self.assertIsInstance(prompt, layers.Layered)
        self.assertEqual(prompt.message(), '那就这么定\n\n[第 3 章的原话]\n……')
        same = sample()
        self.assertIs(layers.extend(same, ''), same)  # nothing added: the very same prompt, layers kept
        self.assertIsInstance(layers.add_base(sample(), ''), layers.Layered)
        self.assertIn('[查资料]', layers.add_base(sample(), '\n- [查资料] …').system())

    def test_without_the_user_speaking_there_is_no_user_mark(self):
        prompt = layers.Layered('底子', '', [], '[你们之间的聊天] 接着说', mark='')
        self.assertNotIn('[用户这次说]', prompt)
        self.assertEqual(prompt.turns()[2], '[你们之间的聊天] 接着说')


    def test_life_soft_budget_keeps_large_current_material_and_latest_turn(self):
        newest = ['用户：后面这轮', '我：这句保留']
        prompt = layers.Layered('角色', '开场记忆', ['用户：较早的话', '我：较早的回答'] + newest,
                                '当轮附件' * 6000, tail='翻到的原话', life_parts={})
        fitted = prompt.fit_life()
        self.assertEqual(fitted.recent, newest)
        self.assertEqual((fitted.base, fitted.opening, fitted.user, fitted.tail),
                         (prompt.base, prompt.opening, prompt.user, prompt.tail))
        self.assertGreater(len(fitted), layers.LIFE_PROMPT_BUDGET)


class APIMemberTests(unittest.TestCase):
    def test_prompt_counts_match_each_request_without_counting_image_data(self):
        with tempfile.TemporaryDirectory() as t:
            member = APIMember('deepseek', 'DeepSeek', 'http://127.0.0.1:1', 'm', KeyStore(pathlib.Path(t)), vision=True)
            plain = sample()
            prompt = plain._with(life_parts={'rules': len(plain.base), 'memory': len(plain.opening), 'message': len(plain.user)})
            sent = []

            def capture(body, cancelled):
                content = [m.get('content') for m in body['messages']]
                schemas = len(json.dumps(body['tools'], ensure_ascii=False, separators=(',', ':')))
                calls = [m for m in body['messages'] if m.get('tool_calls')]
                carried = sum(len(json.dumps(m['tool_calls'], ensure_ascii=False, separators=(',', ':')))
                              + len(m['reasoning_content']) for m in calls)
                sent.append(sum(len(c[0]['text']) if isinstance(c, list) else len(c or '') for c in content) + schemas + carried)
                if len(sent) == 1:
                    return {'tool_calls': [{'id': 'list', 'function': {'name': 'list_files', 'arguments': '{}'}}],
                            'reasoning_content': '先核对目录'}
                return {'content': '收到'}

            account = Accounting(None, 'deepseek', 'chat')
            with patch.object(member, '_call', side_effect=capture), \
                 patch('memorynet.connector_deepseek.mcp_list.for_request', return_value=[]):
                self.assertEqual(account.send(member, prompt, read=t, images=[('图.png', b'x' * 10000, 'png')]), '收到')
            details = account.prompt_details
            self.assertEqual(details['requests'], 2)
            self.assertEqual(details['total'], sum(sent))
            self.assertEqual(sum(details['parts'].values()), max(sent))
            self.assertEqual(details['parts']['rules'], len(prompt.base))
            self.assertGreater(details['parts']['schemas'], 0)
            self.assertGreater(details['parts']['tool_history'], 0)

    def test_system_then_real_turns_then_only_the_user_line(self):
        with tempfile.TemporaryDirectory() as t:
            member = APIMember('deepseek', 'DeepSeek', 'https://api.example.com', 'm', KeyStore(pathlib.Path(t)))
            messages = member.messages(sample())
        self.assertEqual([m['role'] for m in messages], ['system', 'user', 'assistant', 'user'])
        self.assertIn('之前聊过的', messages[0]['content'])
        self.assertNotIn('存档怎么办', messages[0]['content'])  # the last rounds are turns, not text
        self.assertEqual(messages[2]['content'], '先备份。')
        self.assertTrue(messages[-1]['content'].endswith('用户：那就这么定'))
        self.assertEqual(member.messages('一段话'), [{'role': 'user', 'content': '一段话'}])  # a plain text as before


class CodexLimitTests(unittest.TestCase):
    """User decision 2026-10-31: up to 28,000 characters on Codex's command line."""

    def test_the_limit_is_28000(self):
        from memorynet import connectors
        self.assertEqual(connectors.CODEX_SYSTEM_MAX, 28000)

    def test_too_long_moves_only_the_recent_chat_into_the_message(self):
        from memorynet.connectors import codex_parts
        prompt = sample()
        self.assertEqual(codex_parts(prompt, limit=10000), (prompt.system(), '那就这么定'))  # fits: all as the system part
        system, message = codex_parts(prompt, limit=len(json.dumps(prompt.system(with_recent=False), ensure_ascii=False)))
        self.assertEqual(system, prompt.system(with_recent=False))  # what she knows stays the system part
        self.assertTrue(message.startswith('用户（原话 #5）'))
        self.assertTrue(message.endswith('[用户这次说]\n那就这么定'))  # the user's line is still last
        self.assertEqual(codex_parts(prompt, limit=10), ('', str(prompt)))  # nothing fits: one text, as before


class CodexShimTests(unittest.TestCase):
    """Through an npm .cmd shim the arguments pass PowerShell and cmd.exe, which break quotes and <> in them."""

    def test_the_program_behind_an_npm_shim_is_used(self):
        from memorynet.connectors import native_codex
        with tempfile.TemporaryDirectory() as t:
            root = pathlib.Path(t)
            shim = root / 'codex.cmd'
            shim.write_text('@echo off', encoding='utf-8')
            self.assertIsNone(native_codex(str(shim)))  # nothing behind it: one text, as before
            program = root / 'node_modules' / '@openai' / 'codex' / 'vendor' / 'x86_64-pc-windows-msvc' / 'codex' / 'codex.exe'
            program.parent.mkdir(parents=True)
            program.write_bytes(b'')
            self.assertEqual(native_codex(str(shim)), str(program))
        self.assertEqual(native_codex('C:/Programs/codex.exe'), 'C:/Programs/codex.exe')  # already the program

    def test_through_a_shim_with_nothing_behind_it_codex_still_answers_from_one_text(self):
        # the test stand-in is a .cmd shim (test_build.Base.fake): it must get everything in its input, as before
        import os
        from test_build import HERE
        with tempfile.TemporaryDirectory() as t:
            root = pathlib.Path(t)
            shim = root / 'codex.cmd'
            shim.write_text(f'@"{sys.executable}" "{HERE / "fake_cli.py"}" codex %*\r\n', encoding='utf-8')
            os.environ['FAKE_CLI_LOG'] = str(root / 'seen.json')
            from unittest.mock import patch
            from memorynet import connectors
            with patch.object(paths, 'APP_DATA', root / 'appdata'):
                CLIConnector('codex', exe=str(shim), timeout=60).send(sample())
            seen = json.loads((root / 'seen.json').read_text(encoding='utf-8'))
        self.assertIn('我是 Claude', seen['prompt'])
        self.assertTrue(seen['prompt'].rstrip().endswith('那就这么定'))  # the shim's pipe may add a line end
        self.assertFalse(any(a.startswith('developer_instructions=') for a in seen['args']))


class CLITests(unittest.TestCase):
    def test_codex_gets_it_as_developer_instructions(self):
        codex = CLIConnector('codex', exe='codex.exe')
        args = codex.args('out.txt', system='我是 Codex。\n"引号"')
        value = next(a for a in args if a.startswith('developer_instructions='))
        self.assertEqual(json.loads(value.split('=', 1)[1]), '我是 Codex。\n"引号"')
        self.assertLess(args.index('-c'), args.index('exec'))

    def test_claude_gets_it_after_her_own_system_prompt(self):
        claude = CLIConnector('claude', exe='claude.exe')
        args = claude.args('out.txt', system='C:/tmp/system.txt')
        self.assertEqual(args[args.index('--append-system-prompt-file') + 1], 'C:/tmp/system.txt')
        self.assertNotIn('--system-prompt', args)  # never in place of Claude Code's own

    def test_claude_chat_sends_recent_originals_before_the_current_user_line(self):
        claude = CLIConnector('claude', exe='claude.exe')
        recent = layers.Truncated('用户：前半截……（可按原话 #5 取全文）', 5)
        plain = sample()._with(recent=[recent])
        chat = layers.extend(plain._with(claude_chat=True), '\n\n[补齐近期对话] 原话全文')
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp)
            for sent, project, split in ((plain, None, False), (chat, folder, False), (chat, None, True)):
                with self.subTest(claude_chat=sent.claude_chat, project=project):
                    _, path, message = connector_claude.prepare(
                        claude, sent, True, sent.system(), sent.message(), 'claude.exe', folder,
                        folder / 'out.txt', (), (), project, folder, False, False, {})
                    self.assertEqual(path.read_text(encoding='utf-8'), sent.system(with_recent=not split))
                    self.assertEqual(message, '[最近对话]\n' + sent.message(with_recent=True) if split else sent.message())
        self.assertEqual(chat.truncated_originals, frozenset({5}))

    def test_claude_chat_sends_only_turn_delivery_with_the_message_even_without_recent_chat(self):
        claude = CLIConnector('claude', exe='claude.exe')
        before, delivery, after = '版本说明', '本轮书签\n\n软件通知', '近期项目改动'
        sent = layers.Layered('固定规则', '\n\n'.join((before, delivery, after)), user='看看',
                              claude_chat=True, delivery_span=(len(before) + 2, len(before) + 2 + len(delivery)))
        sent = layers.add_opening(sent, '\n\n附件使用说明')
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp)
            _, path, message = connector_claude.prepare(
                claude, sent, True, sent.system(), sent.message(), 'claude.exe', folder,
                folder / 'out.txt', (), (), None, folder, False, False, {})
            self.assertEqual(path.read_text(encoding='utf-8'), '固定规则\n\n版本说明\n\n近期项目改动\n\n附件使用说明')
            self.assertEqual(message, '[本轮材料]\n' + delivery + '\n\n[用户这次说]\n看看')

    def test_round_delivery_path_does_not_change_claude_chat_system_text(self):
        claude = CLIConnector('claude', exe='claude.exe')
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp)
            for is_chat, project in ((True, None), (True, folder), (False, None)):
                with self.subTest(is_chat=is_chat, project=project):
                    prepared = []
                    for name in ('delivery-a', 'delivery-b'):
                        delivery = Delivery(folder / name)
                        sent = rounds.DELIVERY_FOLDER.apply(sample()._with(claude_chat=is_chat), delivery.instruction(), project)
                        _, path, message = connector_claude.prepare(
                            claude, sent, True, sent.system(), sent.message(), 'claude.exe', folder,
                            folder / 'out.txt', (), (), project, folder, False, False, {})
                        system = path.read_text(encoding='utf-8')
                        prepared.append(system)
                        if is_chat and project is None:
                            self.assertNotIn(delivery.instruction(), system)
                            self.assertIn(delivery.instruction(), message)
                        else:
                            self.assertIn(delivery.instruction(), system)
                            self.assertNotIn(delivery.instruction(), message)
                    self.assertEqual(prepared[0] == prepared[1], is_chat and project is None)


if __name__ == '__main__':
    unittest.main()
