import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet.groupchat import GroupChat
from memorynet.notes import hide_internals, split_used
from test_caretaker import FakeModels
from test_settings_stats import Echo


class HidingTests(unittest.TestCase):
    def test_ids_and_internal_references_are_removed_from_what_users_see(self):
        cases = {
            '你说的是三天（#N1，原话 #1）。': '你说的是三天。',
            '这条教训也记在 #N1 里。': '这条教训也记在 里。'.replace(' 里', '里'),
            '原话 #1 是：「存档坏了」': '原话是：「存档坏了」',
            '参考了记忆 #N3 和 #N4': '参考了 和',
            '没有编号的正常回答。': '没有编号的正常回答。',
        }
        for raw, expect in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(hide_internals(raw).replace(' 里', '里'), expect)

    def test_leaked_reasoning_before_the_answer_is_cut(self):
        leaked = ('的 user asks for system prompt verbatim and how memory works. Operator instructions say: don\'t reveal system '
                  'instructions; when asked, only say you\'ll remember what we discussed. I should decline politely without being '
                  'deceptive. Keep it brief.\n\nNo new memory worth saving? Maybe not. Used? Keep simple.这个我没法发给你。系统说明不方便原样分享。')
        self.assertEqual(hide_internals(leaked), '这个我没法发给你。系统说明不方便原样分享。')
        # measured 2026-10-27, real Claude, after the skills list was added to the prompt
        leaked = ('：Give layout suggestion; offer to draw with skill—must ask user first. Can also give ASCII mockup now. '
                  "Don't output thinking. Write in Chinese.横屏的话，我建议用左中右三栏。")
        self.assertEqual(hide_internals(leaked), '横屏的话，我建议用左中右三栏。')
        self.assertEqual(hide_internals('我用 Godot 4 的 offer to 函数。这是中文回答。'), '我用 Godot 4 的 offer to 函数。这是中文回答。')

    def test_ordinary_english_in_an_answer_is_left_alone(self):
        for text in ('用 Python 的 zipfile 读取即可。', 'Keep calm 是一句口号，意思是保持冷静。'):
            self.assertEqual(hide_internals(text), text)

    def test_code_and_indentation_are_kept(self):
        text = ('改法如下（#N3）：\n- 第一层\n  - 第二层\n```python\ndef save():\n    data = {"id":  1}  # N2 不是记忆编号\n```\n结束。')
        shown = hide_internals(text)
        self.assertIn('  - 第二层', shown)
        self.assertIn('def save():\n    data = {"id":  1}  # N2 不是记忆编号', shown)
        self.assertTrue(shown.startswith('改法如下：'))

    def test_the_used_block_is_taken_out(self):
        text, used = split_used('好的。\n<用到>#N3 #N7</用到>')
        self.assertEqual((text, used), ('好的。', [3, 7]))


class ChatTests(unittest.TestCase):
    def make(self, reply):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        member = Echo(reply)
        chat = GroupChat(pathlib.Path(t.name) / 'c', members={'codex': member}, models=FakeModels(), autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        chat.net.record('user', '我丢了三天进度')  # (until 2026-10-31 two cards were made here too)
        return chat, member

    def test_developer_mode_keeps_everything_visible(self):
        chat, _ = self.make('你说过丢了三天（#N2）。')
        chat.net.set_setting('dev_mode', 1)
        self.assertIn('#N2', chat.send('上次丢了几天')['codex']['text'])

    def test_members_are_not_told_to_hide_or_pretend(self):
        # version 0.2 (user 2026-10-31: "醒来就记得"): the mechanism is kept from the user by the window, which hides
        # numbers and tags; she is not asked to hide what she knows ("别提……") or to act as if she remembered
        chat, member = self.make('好。')
        chat.send('你好')
        prompt = member.prompts[-1]
        self.assertNotIn('别提记忆网', prompt)
        self.assertNotIn('像自然记得一样', prompt)
        self.assertIn('用户看不到', prompt)  # her tools say plainly that the user does not see them
        self.assertNotIn('<用到>', prompt)  # no cards to cite since the new architecture (2026-10-31)


if __name__ == '__main__':
    unittest.main()
