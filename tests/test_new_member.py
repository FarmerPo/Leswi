"""A group with none of the built-in members: a member the user added ("小新") and DeepSeek, no Codex, no Claude.
Found 2026-10-29: fixes made for our own four members (folder names, "Codex first") did not carry over to a new user
with new members. Every test here must pass for any member, not only the ones Leswi ships with.

Command permissions follow the connected tool and the user's permission switch, never the member's name."""
import json
import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet.checkpoint import find_git
from memorynet.members import APIMember, KeyStore
from test_build import Base
from test_draw import PNG


class Newcomer(APIMember):
    """An API member the user added, answering like a real one: in a change round it writes one file through Leswi's
    tools; in a read-only round it asks to change files when the user wants that (<要动手>)."""
    def __init__(self, member_id, label, keys, can_draw=False):
        super().__init__(member_id, label, 'https://api.example.com', 'some-model', keys)
        self.prompts, self.can_draw = [], can_draw

    def send(self, prompt, cancelled=None, project=None, images=(), read=None, drawn=None, on_text=None, **options):
        self.prompts.append(prompt)
        if drawn is not None and self.can_draw:  # a member with an image model
            drawn.append(('image-1.png', PNG, 'png'))
            return '画好了。'
        return super().send(prompt, cancelled, project=project, images=images, read=read, drawn=drawn, **options)

    def _call(self, payload, cancelled, on_text=None):
        names = [t['function']['name'] for t in payload.get('tools') or []]
        answers = [m['content'] for m in payload['messages'] if m['role'] == 'tool']
        if 'write_file' in names and not answers:
            args = json.dumps({'path': f'made_by_{self.member_id}.txt', 'content': 'ok'})
            return {'content': '', 'tool_calls': [{'id': '1', 'type': 'function', 'function': {'name': 'write_file', 'arguments': args}}]}
        # version 0.2: what she knows is the system message, the user's line the last one (layers.py)
        prompt = payload['messages'][0]['content']
        said = next(m['content'] for m in reversed(payload['messages']) if m['role'] == 'user')
        answer = '好的'
        permission_needed = any('需要用户确认' in result for result in answers)
        if ('write_file' not in names or permission_needed) and '<要动手>' in prompt and '帮我改' in said:
            answer += '\n<要动手>{"做什么":"按用户说的改"}</要动手>'
        return {'content': answer}


class NewMemberBase(Base):
    def group(self, order=('xiaoxin', 'deepseek'), drawer=False):
        keys = KeyStore(self.root / 'accounts')
        made = {'xiaoxin': Newcomer('xiaoxin', '小新', keys, can_draw=drawer), 'deepseek': Newcomer('deepseek', 'DeepSeek', keys)}
        self.events = []
        chat = self.make({m: made[m] for m in order})
        chat.on_event = lambda k, d: self.events.append((k, d))
        return chat

    def kinds(self):
        return [k for k, _ in self.events]


class NamingTests(NewMemberBase):
    def test_her_name_reaches_her_however_it_is_said(self):
        chat = self.group()
        for text in ('小新，帮我看看', '@小新 看看这个', '小新 你在吗', '小新和DeepSeek，你们怎么看'):
            with self.subTest(text=text):
                self.assertIn('xiaoxin', chat.addressed(text))
        self.assertEqual(chat.invited('小新和DeepSeek，你们怎么看'), ['xiaoxin', 'deepseek'])
        self.assertEqual(chat.addressed('DeepSeek，刚才小新说了什么'), ['deepseek'])  # 小新 is only the topic
        self.assertEqual(list(chat.send('小新，你在吗')), ['xiaoxin'])
        self.assertEqual(list(chat.send('大家好')), ['xiaoxin', 'deepseek'])


class WhoChangesTests(NewMemberBase):
    def test_without_maximum_permissions_she_asks_and_changes_after_the_users_yes(self):
        chat = self.group()
        with patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}):
            chat.send('小新，帮我改一下 readme')
        self.assertFalse((self.project / 'made_by_xiaoxin.txt').exists())
        card = next(d for k, d in self.events if k == 'build_request')
        self.assertEqual(card['member'], 'xiaoxin')
        chat.answer_build(card['id'], True)
        self.wait_built(chat)
        self.assertTrue((self.project / 'made_by_xiaoxin.txt').exists())
        self.assertFalse((self.project / 'made_by_deepseek.txt').exists())

    def test_her_change_prompt_has_her_name_and_the_scratch_rule(self):
        # User 2026-11-11: the words no longer start a change round; her own <要动手> and the user's 同意 do.
        chat = self.group()
        with patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}):
            chat.send('小新，帮我改一下 readme')
        chat.answer_build(next(d for k, d in self.events if k == 'build_request')['id'], True)
        self.wait_built(chat)
        prompt = chat.members['xiaoxin'].prompts[-1]
        self.assertIn('用户要求你（小新）修改项目', prompt)
        self.assertIn('放到项目文件夹外面', prompt)
        for word in ('Codex', 'Claude'):
            self.assertNotIn(word, prompt.split('[本轮动手]')[1].split('我们的项目在')[0])
        chat.set_all_power(True)
        with patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}):
            chat.send('小新，帮我改一下 readme')
        prompt = chat.members['xiaoxin'].prompts[-1]
        self.assertIn('我是 小新', prompt)
        self.assertIn('不用再问用户开不开工', prompt)
        self.assertIn('软件会先核对权限和存档', prompt)
        self.assertEqual(chat.last_build()['member'], 'xiaoxin')


class PowerTests(NewMemberBase):
    def test_every_added_member_has_a_switch_and_the_one_button_covers_them(self):
        chat = self.group()
        self.assertEqual(chat.power_members(), {'xiaoxin': {'on': False}, 'deepseek': {'on': False}})
        self.assertFalse(chat.starts_directly('xiaoxin'))
        self.assertTrue(chat.set_all_power(True))
        self.assertTrue(chat.members['xiaoxin'].max_power and chat.members['deepseek'].max_power)
        self.assertTrue(chat.starts_directly('xiaoxin'))

    def test_with_maximum_permissions_she_starts_without_a_card(self):
        chat = self.group()
        chat.set_all_power(True)
        with patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}):
            chat.send('小新，帮我改一下 readme')
        self.wait_built(chat)
        self.assertTrue((self.project / 'made_by_xiaoxin.txt').exists())
        self.assertNotIn('build_request', self.kinds())

    def test_a_member_on_the_codex_tool_under_another_name_is_told_it_has_a_shell(self):
        # A plugin can return a Codex connector under another id: permissions and prompt must follow the tool.
        xiaoxin = self.python_cli('codex')
        xiaoxin.label = '小新'
        chat = self.make({'xiaoxin': xiaoxin})
        self.assertEqual(chat.power_members()['xiaoxin'], {'on': False})  # a switch like everyone's, off at first (2026-11-22)
        self.events = []
        chat.on_event = lambda k, d: self.events.append((k, d))
        with patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}):
            chat.send('小新，开始制作')
        chat.answer_build(next(d for k, d in self.events if k == 'build_request')['id'], True)
        self.wait_built(chat)  # her own <要动手>, the user's 同意, then her change round on its own thread
        seen = json.loads((self.root / 'seen.json').read_text(encoding='utf-8'))
        self.assertEqual(seen['thread']['sandbox'], 'danger-full-access')   # it does run with full access...
        self.assertIn('用户要求你（小新）修改项目', seen['prompt'])
        self.assertNotIn('没有命令行', seen['prompt'])       # ...so it must not be told it has no shell
        self.assertIn('可以运行命令', seen['prompt'])

    def test_a_member_named_codex_without_command_permissions_is_not_told_it_has_a_shell(self):
        member = self.python_cli('claude')
        member.label = '小新'
        chat = self.make({'codex': member})
        self.events = []
        chat.on_event = lambda k, d: self.events.append((k, d))
        with patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}):
            chat.send('小新，开始制作')
        card = next(d for k, d in self.events if k == 'build_request')
        chat.answer_build(card['id'], True)
        self.wait_built(chat)
        seen = json.loads((self.root / 'seen.json').read_text(encoding='utf-8'))
        self.assertIn('--tools=Read,Edit,Write,Glob,Grep,Bash', seen['args'])
        self.assertNotIn('--dangerously-skip-permissions', seen['args'])
        self.assertIn('用户要求你（小新）修改项目', seen['prompt'])
        self.assertIn('没有命令行', seen['prompt'])
        self.assertNotIn('可以运行命令', seen['prompt'])


@unittest.skipUnless(find_git(), 'git is not installed on this machine')
class CheckpointTests(NewMemberBase):
    def test_her_change_round_is_saved_and_undone_exactly(self):
        chat = self.group()
        chat.set_all_power(True)
        (self.project / 'tmp_test').mkdir()  # her own scratch folder, a name Leswi has never heard of
        (self.project / 'tmp_test' / 'seg.tmp').write_text('x')
        with patch.object(chat.caretaker.models, 'chat_json', return_value={'本轮动作': '动手'}):
            chat.send('小新，帮我改一下 readme')
        built = self.wait_built(chat)
        self.assertEqual((built['member'], built['ok'], built['git']), ('xiaoxin', 1, 1))
        self.assertEqual(json.loads(built['changes'])['added'], ['made_by_xiaoxin.txt'])
        chat.rollback(built['id'])
        self.assertFalse((self.project / 'made_by_xiaoxin.txt').exists())
        self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), '原来的内容')
        self.assertTrue((self.project / 'tmp_test' / 'seg.tmp').exists())
        self.assertFalse((self.project / '.git').exists())


class DrawingTests(NewMemberBase):
    def test_no_one_draws_and_the_user_is_told_so(self):
        chat = self.group()
        chat.set_project('')
        self.assertEqual(chat.drawers(), [])
        results = chat.send('画一张橘猫')
        self.assertEqual(sorted(results), ['deepseek', 'xiaoxin'])  # just chat, nobody is sent off to draw
        chat.members['xiaoxin']._call = lambda payload, cancelled, on_text=None: {
            'content': '我来申请一下。\n<用技能>{"技能":"画图","请求":"一只橘猫","张数":1}</用技能>'}
        chat.send('小新，帮我想办法画一张橘猫')
        self.assertNotIn('skill_request', self.kinds())
        self.assertIn('没有能画图的成员', ' '.join(d.get('text', '') for k, d in self.events if k == 'notice'))

    def test_an_added_member_that_draws_is_the_one_who_draws(self):
        chat = self.group(drawer=True)
        chat.set_project('')
        chat.gallery.thumbnailer = lambda raw: b'T'
        self.assertEqual(chat.drawers(), ['xiaoxin'])
        # a drawing round comes from the 画图 card (user decision 2026-11-10), which picks from drawers()
        self.assertEqual(list(chat.send('画一张橘猫', way=('draw', chat.drawers()[:1]))), ['xiaoxin'])
        self.assertEqual([i['name'] for i in chat.gallery.all()], ['image-1.png'])


if __name__ == '__main__':
    unittest.main()
