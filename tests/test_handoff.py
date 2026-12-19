"""Work passing between members (2026-10-27): every member can read the bound project in chat rounds and is told
where it is and what was changed lately; and the user chooses which members work together."""
import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import modes
from memorynet.connectors import CLIConnector
from memorynet.gpt_tools import ProjectTools
from memorynet.groupchat import GroupChat
from memorynet.spaces import Spaces
from test_caretaker import FakeModels
from test_groupchat import FakeMember

ALL = ['codex', 'claude', 'gpt']


class Reader(FakeMember):
    can_read_project = True

    def send(self, prompt, cancelled=None, read=None):
        self.read = read
        return super().send(prompt, cancelled)


class ReadTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        self.project = self.root / 'game'
        self.project.mkdir()
        (self.project / 'inventory.gd').write_text('class_name Inventory', encoding='utf-8')

    def test_members_read_the_project_and_know_what_changed(self):
        gpt = Reader('gpt', reply='看过了')
        chat = GroupChat(members={'gpt': gpt}, models=FakeModels(), spaces=Spaces(self.root / 'data'), autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        chat.set_project(self.project)
        with chat.net.lock:
            chat.net.db.execute('INSERT INTO builds(turn, member, project, trigger, git, changes, ok, created) VALUES(1,?,?,?,1,?,1,?)',
                                ('codex', chat.project(), '新建背包', json.dumps({'added': ['inventory.gd'], 'deleted': [], 'modified': []}),
                                 '2026-10-27 15:02:00'))
        chat.send('GPT 看一下 Codex 刚做的那个文件')
        self.assertEqual(gpt.read, str(self.project.resolve()))
        prompt = gpt.prompts[-1]
        self.assertIn('我们的项目在 ' + str(self.project.resolve()), prompt)  # in her own voice since 2026-10-31
        self.assertIn('我能看里面的文件（只读）', prompt)
        self.assertIn('最近的改动：Codex（10-27 15:02）新建 inventory.gd', prompt)

    def test_each_kind_of_member_reads_without_being_able_to_write(self):
        claude = ' '.join(CLIConnector('claude').args('o', read='D:/game'))
        self.assertIn('--tools=Read,Glob,Grep,WebSearch,WebFetch,ToolSearch --add-dir D:/game', claude)
        self.assertIn('--allowedTools Read,Glob,Grep,WebSearch,WebFetch,ToolSearch', claude)
        self.assertNotIn('Edit', claude)
        self.assertIn('read-only', CLIConnector('codex').args('o', read='D:/game'))
        tools = ProjectTools(self.project, read_only=True)
        self.assertIn('class_name Inventory', tools.run('read_file', '{"path": "inventory.gd"}'))
        self.assertIn('只能读', tools.run('write_file', '{"path": "x.gd", "content": "x"}'))
        self.assertFalse((self.project / 'x.gd').exists())


class JointMembersTests(unittest.TestCase):
    def plan(self, text, mode='auto', named=(), pool=None):
        model = FakeModels()
        model.answers = [('群聊调度员', {'方式': '合作', '成员': ALL})]
        return modes.plan(text, mode, ALL, list(named), [], joint_pool=pool, model=model)

    def test_the_users_choice_of_who_works_together(self):
        self.assertEqual(self.plan('你们商量好再告诉我'), ('discuss', ALL))  # nothing chosen: everyone ticked
        self.assertEqual(self.plan('你们商量好再告诉我', pool=['claude', 'gpt']), ('discuss', ['claude', 'gpt']))
        self.assertEqual(self.plan('Codex，和大家商量一下', named=['codex'], pool=['claude', 'gpt']), ('discuss', ['codex', 'claude', 'gpt']))
        self.assertEqual(self.plan('Codex 和 GPT 商量一下', named=['codex', 'gpt'], pool=['claude', 'gpt']), ('discuss', ['codex', 'gpt']))
        self.assertEqual(self.plan('存档用什么格式', mode='discuss', pool=['claude', 'gpt']), ('discuss', ['claude', 'gpt']))
        self.assertEqual(self.plan('Claude 你说', mode='discuss', named=['claude'], pool=['claude', 'gpt']), ('discuss', ['claude']))
        self.assertEqual(modes.plan('@Claude 你说', 'joint', ALL, ['claude'], [], joint_pool=['claude', 'gpt'], at=['claude']),
                         ('single', ['claude']))

    def test_it_is_kept_and_checked(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        chat = GroupChat(members={m: FakeMember(m) for m in ALL}, models=FakeModels(), spaces=Spaces(pathlib.Path(t.name)), autosave_seconds=3600)
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        self.assertEqual(chat.joint_members(), [])
        chat.set_mode('discuss')
        chat.select_discussion('', ['gpt', 'claude'])
        self.assertEqual(chat.joint_members(), ['gpt', 'claude'])
        with self.assertRaises(ValueError):
            chat.select_discussion('', ['nobody'])
        self.assertEqual(chat.discussion_state()['']['members'], ['gpt', 'claude'])
        self.assertIn('gpt、claude', chat.preview('存档用什么格式')['line'])


if __name__ == '__main__':
    unittest.main()
