"""Prompt boundaries and corrections to historical statistics."""
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet.groupchat import GroupChat
from memorynet.spaces import Spaces
from test_caretaker import FakeModels
from test_groupchat import FakeMember


class Base(unittest.TestCase):
    def make(self, members, models=None):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        chat = GroupChat(members=members, models=models or FakeModels(), spaces=Spaces(pathlib.Path(t.name)), autosave_seconds=3600)
        chat.gallery.thumbnailer = lambda raw: b'T'
        chat.start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        return chat


class MemoryJudgmentTests(Base):
    def test_members_are_not_told_how_to_think(self):
        # version 0.2 (user 2026-10-31: "要改就大刀阔斧的改"): [你和用户] and [规则] told her what she is like and how
        # to weigh things; her own page and her own words say that now. Hard limits stay in the software.
        member = FakeMember('codex')
        chat = self.make({'codex': member})
        chat.send('你好')
        prompt = member.prompts[-1]
        # RULES itself was deleted 2026-10-31 (unused); its words are checked below
        for words in ('[你和用户]', '[规则]', '不是只会照办的工具'):
            self.assertNotIn(words, prompt)


class RequestJudgmentTests(Base):
    def test_only_an_existing_correction_is_undone(self):
        chat = self.make({'codex': FakeMember('codex')})
        chat.send('这一关怎么样')
        chat.send('不对劲啊，这一关太难了')
        marks = lambda: [r[0] for r in chat.net.db.execute('SELECT corrected FROM round_stats ORDER BY turn')]
        self.assertEqual(marks(), [None, None])
        # Simulate the flag left by the old automatic judge.
        chat.net.db.execute('UPDATE round_stats SET corrected=1 WHERE turn=1')
        chat.send('这不是纠正，我只是说关卡难')
        self.assertEqual(marks(), [0, None, None])
        self.assertEqual([m['kind'] for m in chat.misjudges()], ['correction_wrong'])


if __name__ == '__main__':
    unittest.main()
