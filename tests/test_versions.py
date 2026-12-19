"""Model families, recorded versions and pinned models."""
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import versions
from memorynet.groupchat import GroupChat
from test_caretaker import FakeModels

LONG = '我建议先把存档写到临时文件，再改名覆盖，这样断电也不会坏。备份留一份上一次的。'


class Member:
    def __init__(self, name, model='', fail=False):
        self.label, self.last_model, self.model, self.fail = name, model, None, fail
        self.prompts = []

    def send(self, prompt, cancelled=None, **options):
        self.prompts.append(prompt)
        if self.fail:
            raise RuntimeError('模型不存在')
        return LONG

    def status(self):
        return True, '可用'


class FamilyTests(unittest.TestCase):
    def test_only_another_maker_is_a_big_change(self):  # user decision 2026-10-28
        for old, new in (('claude-opus-5-5', 'claude-opus-6'), ('claude-opus-5-5', 'claude-sonnet-6'),
                         ('gpt-6-astra', 'gpt-6.1-astra'), ('gpt-6.1-sol', 'gpt-6.1-terra'),
                         ('gpt-6.1-sol', 'o3'), ('o4-mini', 'codex-mini-latest'), ('chatgpt-4o-latest', 'gpt-6'),
                         ('us.anthropic.claude-opus-5-5', 'claude-haiku-5-5'), ('deepseek-chat', 'deepseek-reasoner'),
                         ('gemini-3-pro', 'gemini-3-flash')):
            self.assertFalse(versions.big_change(old, new), (old, new))
        for old, new in (('gpt-6-astra', 'deepseek-chat'), ('claude-opus-5-5', 'gpt-6.1-sol'),
                         ('o3', 'claude-sonnet-5-5'), ('deepseek-chat', 'gemini-3-pro')):
            self.assertTrue(versions.big_change(old, new), (old, new))


class PinsTests(unittest.TestCase):
    def test_a_chosen_model_is_remembered_even_when_it_matches_the_channel_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            pins = versions.Pins(pathlib.Path(tmp))
            self.assertIsNone(pins.chosen('deepseek'))
            self.assertEqual(pins.all(), {})
            pins.set('deepseek', 'deepseek-flash')  # the channel default, but explicitly chosen: still a choice
            self.assertEqual(pins.chosen('deepseek'), 'deepseek-flash')
            self.assertEqual(pins.all(), {'deepseek': 'deepseek-flash'})
            pins.set('deepseek', '')  # back on the channel default: no longer a choice
            self.assertIsNone(pins.chosen('deepseek'))
            self.assertEqual(pins.all(), {})


class ChatTests(unittest.TestCase):
    def make(self, members, root=None):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(root or t.name)
        chat = GroupChat(self.root / 'c', members=members, models=FakeModels(), autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        return chat

    def test_an_upgrade_from_the_same_maker_only_records_the_version(self):
        gpt = Member('gpt', model='gpt-6.1-sol')
        chat = self.make({'gpt': gpt})
        chat.send('GPT 存档怎么做')
        gpt.last_model = 'gpt-6.1-terra'
        chat.send('GPT 背包呢')
        self.assertEqual(chat.net._meta('model:gpt'), 'gpt-6.1-terra')
        chat.send('GPT 继续')
        self.assertNotIn('你最近在群里说过的话', gpt.prompts[-1])  # no handover of any kind since 2026-10-31
        self.assertNotIn('gpt-6.1', gpt.prompts[-1])  # and she is never told

    def test_a_pinned_version_is_used_kept_and_named_when_it_fails(self):
        claude = Member('claude')
        chat = self.make({'claude': claude})
        chat.pin_model('claude', 'claude-opus-5-5')
        self.assertEqual(claude.model, 'claude-opus-5-5')
        again = Member('claude')
        chat2 = GroupChat(self.root / 'c2', members={'claude': again}, models=FakeModels(), autosave_seconds=3600)
        self.addCleanup(lambda: (chat2.caretaker.stop(save=False), chat2.net.db.close()))
        self.assertEqual(again.model, 'claude-opus-5-5')  # applied when Leswi opens
        claude.fail = True
        result = chat.send('Claude 你好')
        self.assertIn('固定在 claude-opus-5-5', result['claude']['error'])
        chat.pin_model('claude', '')
        self.assertIsNone(claude.model)


if __name__ == '__main__':
    unittest.main()
