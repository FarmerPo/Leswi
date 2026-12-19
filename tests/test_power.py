"""Maximum permissions, only in change rounds (user decision 2026-10-27): a switch per member, off by default."""
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import build
from memorynet.connectors import CLIConnector
from memorynet.groupchat import GroupChat
from test_caretaker import FakeModels


class PowerTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)

    def make(self):
        chat = GroupChat(self.root / 'c', members={'codex': CLIConnector('codex'), 'claude': CLIConnector('claude')},
                         models=FakeModels(), autosave_seconds=3600)
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        return chat

    def test_claude_gets_every_tool_only_when_changing_and_switched_on(self):
        chat = self.make()
        claude = chat.members['claude']
        self.assertNotIn('--dangerously-skip-permissions', claude.args('out', write=True))  # off by default
        chat.set_power('claude', True)
        self.assertEqual(chat.power_members()['claude'], {'on': True})
        change = claude.args('out', write=True)
        self.assertIn('--dangerously-skip-permissions', change)
        self.assertEqual(change[change.index('--tools') + 1], 'default')
        for chat_round in (claude.args('out'), claude.args('out', read='C:/game')):  # chatting stays read-only
            self.assertNotIn('--dangerously-skip-permissions', chat_round)
            self.assertNotIn('default', chat_round)
        again = self.make()
        self.assertTrue(again.members['claude'].max_power)  # remembered on this computer

    def test_codex_has_her_own_switch_like_everyone(self):
        # User 2026-11-22: "codex应该跟你们一样勾选才有最大权限". Before, her full permissions were fixed on.
        chat = self.make()
        self.assertEqual(chat.power_members()['codex'], {'on': False})  # off at first, like everyone
        chat.set_power('codex', True)
        self.assertTrue(chat.starts_directly('codex') and chat.power_of('codex'))
        chat.set_power('codex', False)
        self.assertEqual(chat.power_members()['codex'], {'on': False})
        self.assertFalse(chat.power_of('codex'))
        self.assertFalse(chat.starts_directly('codex'))  # off: her change waits for the user's 同意 like the others
        self.assertFalse(self.make().members['codex'].max_power)  # remembered on this computer
        chat.set_power('claude', True)
        self.assertFalse(chat.power_of('codex'))  # another member's switch never turns hers on
        # her sandbox does not change: full access once changing (her Windows sandbox breaks folder permissions)
        self.assertIn('danger-full-access', chat.members['codex'].args('out', write=True))
        self.assertIn('read-only', chat.members['codex'].args('out'))

    def test_one_button_for_every_work_member_never_the_companion(self):
        import json
        from memorynet import companion
        from memorynet.connectors import GPTConnector
        from memorynet.members import APIMember, KeyStore
        from memorynet.spaces import Spaces
        keys = KeyStore(self.root / 'accounts')
        deepseek = APIMember('deepseek', 'DeepSeek', 'https://api.example.com', 'deepseek-flash', keys)
        folder = self.root / 'plugins' / 'dafeiyu'
        folder.mkdir(parents=True)
        (folder / 'plugin.json').write_text(json.dumps({'id': 'dafeiyu', 'name': '大肥鱼', 'type': 'persona', 'model': 'deepseek'}), encoding='utf-8')
        (folder / 'persona.md').write_text('你是大肥鱼。', encoding='utf-8')
        chat = GroupChat(members={'codex': CLIConnector('codex'), 'claude': CLIConnector('claude'), 'gpt': GPTConnector(),
                                  'deepseek': deepseek}, models=FakeModels(), spaces=Spaces(self.root), autosave_seconds=3600)
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        chat.plugins.set_state('dafeiyu', True)
        chat.refresh_companions()
        self.assertFalse(chat.power_on())
        self.assertTrue(chat.set_all_power(True))
        self.assertEqual(sorted(chat.power_members()), ['claude', 'codex', 'deepseek', 'gpt'])
        self.assertNotIn('dafeiyu', chat.power_members())
        self.assertTrue(chat.work_members['gpt'].max_power and deepseek.max_power)
        sent = []
        deepseek._call = lambda payload, cancelled: sent.append(payload) or {'content': '好'}
        deepseek.send('开始', project=str(self.root))
        self.assertIn('run_command', [t['function']['name'] for t in sent[-1]['tools']])
        deepseek.send('看看', read=str(self.root))
        self.assertNotIn('run_command', [t['function']['name'] for t in sent[-1]['tools']])  # chatting: read only
        chat.companions['dafeiyu'].send('在吗')
        self.assertNotIn('tools', sent[-1])  # the companion borrows the chat only, never tools
        self.assertFalse(chat.set_all_power(False))

    def test_the_command_tool_runs_in_the_project_only_when_allowed(self):
        from memorynet.gpt_tools import ProjectTools
        self.assertIn('不能运行命令', ProjectTools(self.root).run('run_command', '{"command": "echo hi"}'))
        self.assertIn('只能读', ProjectTools(self.root, read_only=True, commands=True).run('write_file', '{"path": "a", "content": "x"}'))
        out = ProjectTools(self.root, commands=True).run('run_command', '{"command": "Write-Output 你好; Get-Location"}')
        self.assertIn('退出码 0', out)
        self.assertIn('你好', out)
        self.assertIn(str(self.root.resolve()), out)

    def test_the_change_rules_say_what_she_may_do(self):
        full = build.builder_prompt('Claude', 'C:/game', True, True)
        self.assertIn('可以运行命令', full)
        self.assertIn('不要改系统设置', full)
        plain = build.builder_prompt('Claude', 'C:/game', False)
        self.assertIn('没有命令行', plain)
        for prompt in (full, plain, build.builder_prompt('小新', 'C:/game', True)):
            self.assertIn('放到项目文件夹外面', prompt)
            self.assertIn('原因', prompt)


if __name__ == '__main__':
    unittest.main()
