"""Reading opened up (user 2026-11-06: "直接放开读取软件约束吧", "只要我最大权限开了 就完全放手"): a member's tools read
anywhere by an absolute path, accounts and keys excepted; at maximum permissions they write anywhere too. Without
reach (the preview server's own checks) nothing leaves the folder."""
import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from memorynet.gpt_tools import ProjectTools, _secret


class ReachTests(unittest.TestCase):
    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp(prefix='leswi-reach-'))
        self.project = self.base / 'game'
        self.elsewhere = self.base / 'yard'
        (self.project / '.git').mkdir(parents=True)
        self.elsewhere.mkdir()
        (self.project / '.git' / 'HEAD').write_text('ref: main', encoding='utf-8')
        (self.elsewhere / 'dyn.html').write_text('<p>院子</p>', encoding='utf-8')

    def call(self, tools, name, **args):
        return tools.run(name, json.dumps(args, ensure_ascii=False))

    def test_reading_goes_anywhere_by_an_absolute_path(self):
        tools = ProjectTools(self.project, read_only=True, reach=True)
        self.assertIn('院子', self.call(tools, 'read_file', path=str(self.elsewhere / 'dyn.html')))
        self.assertIn('dyn.html', self.call(tools, 'list_files', path=str(self.elsewhere)))
        self.assertIn('dyn.html:1', self.call(tools, 'search_project', pattern='院子', path=str(self.elsewhere)))
        self.assertIn('ref: main', self.call(tools, 'read_file', path='.git/HEAD'))  # inside the project too

    def test_writing_outside_needs_maximum_permissions(self):
        target = str(self.elsewhere / 'new.txt')
        plain = ProjectTools(self.project, commands=True, reach=True)
        self.assertIn('只能改绑定的项目文件夹里的文件', self.call(plain, 'write_file', path=target, content='x'))
        free = ProjectTools(self.project, commands=True, reach=True, free=True)
        self.assertIn('已写入', self.call(free, 'write_file', path=target, content='x'))
        self.assertEqual((self.elsewhere / 'new.txt').read_text(encoding='utf-8'), 'x')

    def test_the_checkpoint_folder_is_never_written(self):
        free = ProjectTools(self.project, commands=True, reach=True, free=True)
        self.assertIn('不让动', self.call(free, 'write_file', path='.memorynet/x', content='x'))

    def test_accounts_and_logins_are_never_read(self):
        accounts = self.base / 'AIWorkbench' / 'MemoryNet-new' / 'accounts'
        accounts.mkdir(parents=True)
        (accounts / 'api-deepseek.key').write_text('secret', encoding='utf-8')
        free = ProjectTools(self.project, commands=True, reach=True, free=True)
        self.assertIn('账号、密钥', self.call(free, 'read_file', path=str(accounts / 'api-deepseek.key')))
        self.assertIn('账号、密钥', self.call(free, 'write_file', path=str(accounts / 'x.key'), content='x'))
        self.assertTrue(_secret(pathlib.Path.home() / '.codex' / 'auth.json'))
        self.assertTrue(_secret(pathlib.Path.home() / '.claude' / '.credentials.json'))
        self.assertFalse(_secret(self.elsewhere / 'dyn.html'))

    def test_without_reach_nothing_leaves_the_folder(self):
        confined = ProjectTools(self.project, read_only=True)  # the preview server's own file checks
        self.assertIn('只能操作绑定的项目文件夹里的文件', self.call(confined, 'read_file', path=str(self.elsewhere / 'dyn.html')))
        self.assertIn('不让动', self.call(confined, 'read_file', path='.git/HEAD'))


if __name__ == '__main__':
    unittest.main()
