"""The plugin entry (user decision 2026-10-27): one format for whatever later users plug in. Plugins are code, so a
user's or a member's plugin runs only after the user approves it as it is; drawing is a capability, and who draws
follows the user's words, else the default, else the picker on the request card."""
import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet.groupchat import GroupChat
from memorynet.plugins import Plugins
from test_caretaker import FakeModels

PNG = b'\x89PNG\r\n\x1a\n' + b'0' * 32
ENGINE = '''
class Engine:
    model = 'fake-draw-1'
    def __init__(self, context):
        self.calls = []
    def available(self):
        return True, ''
    def draw(self, brief, references, count, transparent, cancelled):
        self.calls.append((brief, count, transparent))
        return [(f'p{i}.png', PNG, 'png') for i in range(count)]

PNG = %r

def create(context):
    return Engine(context)
''' % PNG


def write_plugin(root, pid, manifest, code=ENGINE):
    folder = pathlib.Path(root) / 'plugins' / pid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'plugin.json').write_text(json.dumps(dict({'id': pid, 'entry': 'plugin.py'}, **manifest), ensure_ascii=False), encoding='utf-8')
    if code is not None:
        (folder / 'plugin.py').write_text(code, encoding='utf-8')
    return folder


class Member:
    def __init__(self, name, replies=(), can_draw=False):
        self.label, self.replies, self.can_draw = name, list(replies), can_draw
        self.prompts, self.drew = [], 0

    def send(self, prompt, cancelled=None, **options):
        self.prompts.append(prompt)
        if 'drawn' in options:
            self.drew += 1
            options['drawn'].append(('a.png', PNG, 'png'))
            return '画好了。'
        return self.replies.pop(0) if self.replies else '好'

    def status(self):
        return True, '可用'


class PluginTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        self.book = Plugins(self.root / 'plugins', context={'members': {}})

    def state(self, pid):
        return self.book.get(pid)['state']

    def test_built_in_images2_is_on_and_names_codex(self):
        p = self.book.get('images2')
        self.assertEqual((p['state'], p['type'], p['capability'], p['member']), ('on', 'capability', 'draw', 'codex'))

    def test_a_users_plugin_runs_only_after_approval_and_a_change_asks_again(self):
        folder = write_plugin(self.root, 'fake', {'name': '假画师', 'type': 'capability', 'capability': 'draw'})
        self.book.load()
        self.assertEqual((self.state('fake'), 'fake' in self.book.loaded), ('pending', False))
        self.book.set_state('fake', True)
        self.assertIn('fake', self.book.engines('draw'))
        (folder / 'plugin.py').write_text(ENGINE + '\n# changed\n', encoding='utf-8')
        self.book.load()
        self.assertEqual((self.state('fake'), 'fake' in self.book.loaded), ('pending', False))

    def test_a_broken_plugin_is_reported_never_fatal(self):
        write_plugin(self.root, 'bad', {'name': '坏的', 'type': 'capability', 'capability': 'draw'}, code='raise RuntimeError("坏了")')
        self.book.set_state('bad', True)
        self.assertIn('坏了', self.book.get('bad')['problem'])
        write_plugin(self.root, 'odd', {'name': '奇怪', 'type': 'capability', 'capability': 'teleport'})
        self.assertIn('不认识的能力', self.book.get('odd')['problem'])

    def test_member_plugins_load_and_personas_are_reserved(self):
        code = 'class C:\n    label = "小助手"\n    def send(self, prompt, cancelled=None, **o):\n        return "好"\n    def status(self):\n        return True, ""\n' \
               'def create(context):\n    return C()\n'
        write_plugin(self.root, 'helper', {'name': '小助手', 'type': 'member'}, code=code)
        write_plugin(self.root, 'fish', {'name': '大肥鱼', 'type': 'persona'}, code=None)
        self.book.set_state('helper', True)
        self.book.set_state('fish', True)
        self.assertEqual(self.book.members()['helper'].label, '小助手')
        self.assertNotIn('fish', self.book.loaded)  # listed, not run yet


class DrawingTests(unittest.TestCase):
    def make(self, members, plugin=True):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        root = pathlib.Path(t.name)
        if plugin:
            write_plugin(root, 'fake', {'name': '假画师', 'type': 'capability', 'capability': 'draw'})
        self.events = []
        chat = GroupChat(root / 'c', members=members, models=FakeModels(), autosave_seconds=3600,
                         on_event=lambda k, d: self.events.append((k, d))).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        if plugin:
            chat.plugins.set_state('fake', True)
        return chat

    def test_codex_draws_while_the_images2_plugin_is_on(self):
        chat = self.make({'codex': Member('codex', can_draw=True), 'claude': Member('claude')}, plugin=False)
        self.assertEqual(chat.drawers(), ['codex'])
        chat.plugins.set_state('images2', False)
        self.assertEqual(chat.drawers(), [])

    def test_the_picked_plugin_draws_and_the_default_comes_first(self):
        # Before 2026-11-10 the plugin named in the text took the message (tests/retired/drawing_by_words_2026_11_10.py);
        # now the user picks on the 画图 card, which asks for the drawing round as below.
        codex = Member('codex', can_draw=True)
        chat = self.make({'codex': codex, 'claude': Member('claude')})
        self.assertEqual(chat.drawers(), ['codex', 'plugin:fake'])
        result = chat.send('用假画师画一只透明背景的猫', way=('draw', ['plugin:fake']))
        engine = chat.plugins.engines('draw')['fake']
        self.assertEqual((codex.drew, len(engine.calls), engine.calls[0][2]), (0, 1, True))
        self.assertEqual(len(chat.gallery.all()), 1)
        self.assertEqual(chat.net.db.execute("SELECT member, model FROM originals WHERE speaker='ai'").fetchone()[:], ('plugin:fake', 'fake-draw-1'))
        self.assertEqual(chat.label('plugin:fake'), '假画师')
        self.assertIn('plugin:fake', result)
        chat.set_default_drawer('plugin:fake')
        self.assertEqual(chat.drawers(), ['plugin:fake', 'codex'])
        chat.send('画一张森林背景')  # words alone: nobody draws
        self.assertEqual((codex.drew, len(engine.calls)), (0, 1))
        chat.send('Codex 画一张森林背景', way=('draw', ['codex']))
        self.assertEqual((codex.drew, len(engine.calls)), (1, 1))

    def test_the_request_card_offers_every_drawer_and_the_users_pick_draws(self):
        ask = '我画个示意图。<用技能>{"技能":"画图","请求":"16:9 背包界面"}</用技能>'
        codex = Member('codex', can_draw=True)
        chat = self.make({'codex': codex, 'claude': Member('claude', [ask])})
        chat.send('Claude 背包界面怎么排')
        card = [d for k, d in self.events if k == 'skill_request'][-1]
        self.assertEqual([d['id'] for d in card['drawers']], ['codex', 'plugin:fake'])
        chat.answer_skill(card['id'], True, 'plugin:fake')
        engine = chat.plugins.engines('draw')['fake']
        self.assertEqual((codex.drew, len(engine.calls)), (0, 1))
        self.assertIn('16:9 背包界面', engine.calls[0][0])


if __name__ == '__main__':
    unittest.main()
