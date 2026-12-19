"""GPT's tools (2026-10-27): web search, and file tools Leswi runs inside the bound project only."""
import io
import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from memorynet import chatgpt_signin, connectors, layers, paths
from memorynet.connectors import GPTConnector
from memorynet.gpt_tools import PROJECT_TOOLS, WEB_SEARCH, ProjectTools


class ToolTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name) / 'game'
        (self.root / 'src').mkdir(parents=True)
        (self.root / '.git').mkdir()
        (self.root / 'src' / 'save.gd').write_bytes(b'func save():\r\n\tpass\r\n')
        self.tools = ProjectTools(self.root)

    def test_reading_listing_and_editing_keep_line_endings(self):
        self.assertIn('src/save.gd', self.tools.run('list_files', '{"recursive": true}'))
        self.assertNotIn('.git', self.tools.run('list_files', '{"recursive": true}'))
        self.assertIn('2: \tpass', self.tools.run('read_file', '{"path": "src/save.gd"}'))
        self.assertIn('已修改', self.tools.run('replace_in_file', json.dumps({'path': 'src/save.gd', 'old': 'pass', 'new': 'print("saved")'})))
        self.assertEqual((self.root / 'src' / 'save.gd').read_bytes(), b'func save():\r\n\tprint("saved")\r\n')
        self.tools.run('replace_in_file', json.dumps({'path': 'src/save.gd', 'old': 'print("saved")', 'new': 'print("saved")\nprint("done")'}))
        self.assertEqual((self.root / 'src' / 'save.gd').read_bytes(), b'func save():\r\n\tprint("saved")\r\nprint("done")\r\n')  # no mixed endings
        self.tools.run('write_file', json.dumps({'path': 'docs/new.md', 'content': '# 新文件'}))
        self.assertEqual((self.root / 'docs' / 'new.md').read_text(encoding='utf-8'), '# 新文件')
        self.assertEqual(self.tools.changed, ['src/save.gd', 'src/save.gd', 'docs/new.md'])

    def test_nothing_outside_the_project_and_errors_go_back_as_text(self):
        for args in ({'path': '../outside.txt', 'content': 'x'}, {'path': 'C:/Windows/x.txt', 'content': 'x'}, {'path': '.git/config', 'content': 'x'}):
            with self.subTest(args=args):
                self.assertTrue(self.tools.run('write_file', json.dumps(args)).startswith('错误：'))
        self.assertFalse((self.root.parent / 'outside.txt').exists())
        self.assertIn('出现了 2 次', ProjectTools(self.root).run('replace_in_file', json.dumps({'path': 'src/save.gd', 'old': '\r\n', 'new': '\n'})))
        self.assertIn('没有这个工具', self.tools.run('delete_everything', '{}'))

    def test_a_link_inside_the_project_does_not_lead_out(self):
        # Soft boundary (#76 option A): the file tools follow links and refuse where they end up, not where they start.
        outside = self.root.parent / 'other-project'
        outside.mkdir()
        (outside / 'keep.txt').write_text('原样', encoding='utf-8')
        link = self.root / 'shortcut'
        try:
            if os.name == 'nt':
                import _winapi
                _winapi.CreateJunction(str(outside), str(link))
            else:
                link.symlink_to(outside, target_is_directory=True)
        except (OSError, AttributeError) as exc:
            self.skipTest(f'cannot make a link here: {exc}')
        for name, args in (('write_file', {'path': 'shortcut/keep.txt', 'content': 'x'}),
                           ('replace_in_file', {'path': 'shortcut/keep.txt', 'old': '原样', 'new': 'x'}),
                           ('read_file', {'path': 'shortcut/keep.txt'}), ('list_files', {'path': 'shortcut'})):
            with self.subTest(tool=name):
                self.assertTrue(self.tools.run(name, json.dumps(args)).startswith('错误：'))
        self.assertEqual((outside / 'keep.txt').read_text(encoding='utf-8'), '原样')
        self.assertEqual(self.tools.changed, [])
        os.rmdir(link)  # the junction only, not what it points to

    def test_commands_start_in_the_project_and_only_when_allowed(self):
        if os.name != 'nt':
            self.skipTest('run_command uses Windows PowerShell')
        out = ProjectTools(self.root, commands=True).run('run_command', json.dumps({'command': '(Get-Location).Path'}))
        self.assertTrue(out.startswith('退出码 0'), out)
        self.assertEqual(pathlib.Path(out.splitlines()[1].strip()).resolve(), self.root.resolve())
        self.assertIn('不能运行命令', self.tools.run('run_command', '{"command": "echo x"}'))  # no maximum permissions
        self.assertIn('不能运行命令', ProjectTools(self.root, read_only=True, commands=True).run('run_command', '{"command": "echo x"}'))

    def test_recursive_listing_does_not_enter_an_outside_junction(self):
        outside = self.root.parent / 'other-project'
        outside.mkdir()
        (outside / 'private-name.txt').write_text('private', encoding='utf-8')
        link = self.root / 'shortcut'
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(outside), str(link))
        else:
            link.symlink_to(outside, target_is_directory=True)
        try:
            for recursive in (False, True):
                with self.subTest(recursive=recursive):
                    listing = self.tools.list_files(recursive=recursive)
                    self.assertNotIn('shortcut', listing)
                    self.assertNotIn('private-name', listing)
                    self.assertIn('src/', listing)
        finally:
            os.rmdir(link) if os.name == 'nt' else link.unlink()

    def test_file_tools_refuse_hardlinks_and_leave_the_other_name_unchanged(self):
        outside = self.root.parent / 'keep.txt'
        outside.write_text('original', encoding='utf-8')
        os.link(outside, self.root / 'alias.txt')
        for name, args in (('read_file', {'path': 'alias.txt'}),
                           ('write_file', {'path': 'alias.txt', 'content': 'changed'}),
                           ('replace_in_file', {'path': 'alias.txt', 'old': 'original', 'new': 'changed'})):
            with self.subTest(tool=name):
                self.assertTrue(self.tools.run(name, json.dumps(args)).startswith('错误：'))
        self.assertEqual(outside.read_text(encoding='utf-8'), 'original')
        self.assertEqual(self.tools.changed, [])


def stream(*events):
    lines = []
    for e in events:
        lines += [b'data: ' + json.dumps(e, ensure_ascii=False).encode('utf-8'), b'']
    return io.BytesIO(b'\n'.join(lines) + b'\n')


class LoopTests(unittest.TestCase):
    def test_companion_budget_refits_the_responses_input_after_a_tool_result(self):
        old = '旧事' * 450
        newest = ['用户：' + '新问题' * 3333, '我：' + '新答' * 3500]
        prompt = layers.Layered('角' * 3000, recent=['用户：' + old, '我：' + old] + newest,
                                user='新的一句话', life_parts={'role': 3000, 'message': 5})
        tool = {'type': 'function', 'name': 'inspect', 'description': '查看结果', 'parameters': {'type': 'object'}}
        evidence = '取回的原文' * 240
        replies = [
            stream({'type': 'response.output_item.done', 'item': {'type': 'function_call', 'name': 'inspect',
                                                                  'call_id': 'c1', 'arguments': '{}'}},
                   {'type': 'response.completed', 'response': {'status': 'completed'}}),
            stream({'type': 'response.output_text.delta', 'delta': '续接成功'},
                   {'type': 'response.completed', 'response': {'status': 'completed'}}),
        ]
        sent, sizes = [], []

        def fake_request(url, data=None, token=None, form=False):
            sent.append(json.loads(json.dumps(data)))
            return replies.pop(0)

        with patch.object(chatgpt_signin, '_request', fake_request), patch.object(chatgpt_signin, '_access', lambda: 'test'):
            reply = chatgpt_signin.respond_with_tools(prompt, 'gpt-x', threading.Event(), tools=[tool],
                                                      run_tool=lambda *_: evidence, prompt_count=sizes.append)
        self.assertEqual(reply, '续接成功')
        self.assertEqual(len(sent), 2)
        self.assertTrue(all(sum(s.values()) <= layers.LIFE_PROMPT_BUDGET for s in sizes))
        self.assertIn(old, sent[0]['input'][1]['content'])
        texts = [i['content'] for i in sent[1]['input'] if 'content' in i]
        self.assertTrue(all(old not in value for value in texts))
        self.assertIn(newest[0], texts)
        self.assertIn(newest[1].removeprefix('我：'), texts)
        self.assertEqual(sent[1]['input'][-1]['output'], evidence)

    def test_a_tool_call_is_run_here_and_its_result_sent_back(self):
        sent = []
        replies = [
            stream({'type': 'response.output_item.done', 'item': {'type': 'reasoning', 'id': 'rs_1', 'encrypted_content': 'x'}},
                   {'type': 'response.output_item.done', 'item': {'type': 'function_call', 'name': 'read_file', 'call_id': 'c1',
                                                                   'arguments': '{"path": "a.txt"}'}},
                   {'type': 'response.completed', 'response': {'status': 'completed'}}),
            stream({'type': 'response.output_text.delta', 'delta': '读完了'}, {'type': 'response.completed', 'response': {'status': 'completed'}}),
        ]

        def fake_request(url, data=None, token=None, form=False):
            sent.append(json.loads(json.dumps(data)))
            return replies.pop(0)
        ran = []
        with patch.object(chatgpt_signin, '_request', fake_request), patch.object(chatgpt_signin, '_access', lambda: 'token'):
            text = chatgpt_signin.respond_with_tools('读 a.txt', 'gpt-x', threading.Event(), tools=[WEB_SEARCH] + PROJECT_TOOLS,
                                                     run_tool=lambda name, args: ran.append((name, args)) or '文件内容')
        self.assertEqual(text, '读完了')
        self.assertEqual(ran, [('read_file', '{"path": "a.txt"}')])
        second = sent[1]['input']
        self.assertEqual([i.get('type', 'message') for i in second], ['message', 'reasoning', 'function_call', 'function_call_output'])
        self.assertEqual(second[-1], {'type': 'function_call_output', 'call_id': 'c1', 'output': '文件内容'})
        self.assertEqual(sent[0]['tools'][0], {'type': 'web_search'})
        self.assertFalse(sent[0]['store'])

    def test_chat_gets_web_search_only_and_a_change_round_gets_the_file_tools(self):
        seen = {}

        def fake(prompt, model, cancelled, images=(), tools=(), run_tool=None, **options):
            seen['tools'], seen['runner'] = [t.get('name', t['type']) for t in tools], run_tool
            return '好'
        with patch.object(chatgpt_signin, 'respond_with_tools', fake), tempfile.TemporaryDirectory() as d:
            gpt = GPTConnector()
            gpt.send('你好')
            self.assertEqual((seen['tools'], seen['runner']), (['web_search'], None))
            gpt.send('改一下', project=d)
            # 2026-11-06: the command tool in every approved change round, as Codex and Claude have
            self.assertEqual(seen['tools'], ['web_search', 'list_files', 'read_file', 'search_project', 'write_file', 'replace_in_file', 'run_command'])
            self.assertTrue(seen['runner'] is not None)
        self.assertTrue(GPTConnector.can_change_files)


class SoftBoundaryTests(unittest.TestCase):
    """#76 option A (user decision 2026-11-02): every member's change round starts in the project it was given."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        self.leswi, self.game = self.root / 'leswi', self.root / 'game'
        self.leswi.mkdir()
        self.game.mkdir()
        patcher = patch.object(paths, 'APP_DATA', self.root / 'appdata')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.log = self.root / 'seen.json'
        patcher = patch.dict(os.environ, {'FAKE_CLI_LOG': str(self.log)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_codex_and_claude_change_rounds_run_in_the_given_project(self):
        here = pathlib.Path(__file__).resolve().parent
        for provider, power in (('codex', False), ('claude', True), ('claude', False)):
            with self.subTest(provider=provider, max_power=power):
                shim = self.root / f'{provider}.cmd'
                shim.write_text(f'@"{sys.executable}" "{here / "fake_cli.py"}" {provider} %*\r\n', encoding='utf-8')
                cli = connectors.CLIConnector(provider, exe=str(shim), timeout=20)
                cli.max_power = power
                cli.send('改一下', project=self.game)
                seen = json.loads(self.log.read_text(encoding='utf-8'))
                self.assertEqual(pathlib.Path(seen['cwd']).resolve(), self.game.resolve())
                self.assertEqual(list(self.leswi.iterdir()), [])

    def test_gpt_file_tools_are_rooted_in_the_given_project(self):
        seen = {}

        def fake(prompt, model, cancelled, images=(), tools=(), run_tool=None, **options):
            seen['out'] = run_tool('write_file', json.dumps({'path': '../leswi/x.txt', 'content': 'x'}))
            seen['in'] = run_tool('write_file', json.dumps({'path': 'x.txt', 'content': 'x'}))
            return '好'
        with patch.object(chatgpt_signin, 'respond_with_tools', fake):
            GPTConnector().send('改一下', project=str(self.game))
        self.assertTrue(seen['out'].startswith('错误：'))
        self.assertIn('已写入', seen['in'])
        self.assertEqual([p.name for p in self.game.iterdir()], ['x.txt'])
        self.assertEqual(list(self.leswi.iterdir()), [])
    def test_search_finds_a_word_without_reading_the_whole_file(self):
        tools = ProjectTools(self.game)
        (self.game / '.git').mkdir(exist_ok=True)
        (self.game / '.git' / 'secret.txt').write_text('needle', encoding='utf-8')
        (self.game / 'big.gd').write_text(''.join(f'line {i}\n' for i in range(5000)) + 'func save():\n', encoding='utf-8')
        (self.game / 'bin.dat').write_bytes(b'\x00needle')
        out = tools.run('search_project', json.dumps({'pattern': 'SAVE()'}))
        self.assertIn('big.gd:5001:', out)
        self.assertNotIn('.git', out)
        self.assertIn('没有找到', tools.run('search_project', json.dumps({'pattern': 'nothing-here'})))
        self.assertTrue(tools.run('search_project', '{"pattern": ""}').startswith('错误'))
        self.assertIn('big.gd:5001', ProjectTools(self.game, read_only=True).run('search_project', '{"pattern": "func"}'))


if __name__ == '__main__':
    unittest.main()
