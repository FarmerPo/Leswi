"""Fewer tokens per round (user 2026-11-02): the group board and the roadmap are the user's, not in every round;
older long messages come as their opening with a way back to the full text; what changed in the project comes
after the part of the prompt that stays the same, and only what she has not seen yet."""
import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet.groupchat import GroupChat, OLDER_MESSAGE_CHARS
from test_caretaker import FakeModels
from test_settings_stats import Echo


class Base(unittest.TestCase):
    def make(self, members):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        chat = GroupChat(self.root / 'c', members=members, models=FakeModels(), autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        return chat


class BoardAndRoadmapTests(Base):
    def test_neither_the_board_nor_the_roadmap_is_in_her_round(self):
        # Both were removed 2026-11-06 (user decision): not even their how-to lines are in her tools any more.
        member = Echo()
        chat = self.make({'codex': member})
        chat.send('Codex，在吗')
        prompt = str(member.prompts[-1])
        for gone in ('还挂着的（群待办', '路线图（大任务', '<挂账>', '<路线图>', '[群待办]'):
            self.assertNotIn(gone, prompt)


class OlderMessagesTests(Base):
    def test_the_newest_round_is_whole_and_older_long_messages_are_cut_with_their_number(self):
        member = Echo()
        chat = self.make({'codex': member})
        old_id = chat.net.record('user', '旧' * 3000)
        chat.net.record('ai', '旧答' * 1500, member='codex')
        new_id = chat.net.record('user', '新' * 3000)
        chat.send('看看')
        block = '\n'.join(member.prompts[-1].recent)
        self.assertIn('新' * 3000, block)  # the newest round in full (within the per-message setting, 4000)
        self.assertNotIn('旧' * (OLDER_MESSAGE_CHARS + 1), block)
        self.assertIn(f'已截断，全文 3000 字，可按原话 #{old_id} 取全文', block)
        self.assertIn('旧答' * (OLDER_MESSAGE_CHARS // 2), block)  # the opening of an older reply is still there
        self.assertNotIn(f'#{new_id} 取全文', block)

    def test_the_users_own_lower_cap_still_wins(self):
        member = Echo()
        chat = self.make({'codex': member})
        chat.net.record('user', '旧' * 3000)
        chat.net.record('user', '新' * 3000)
        chat.net.set_setting('message_chars', 100)
        chat.send('看看')
        block = '\n'.join(member.prompts[-1].recent)
        self.assertNotIn('新' * 101, block)
        self.assertNotIn('旧' * 101, block)


class RecentChangesTests(Base):
    def build(self, chat, member, files, created):
        with chat.net.lock:
            chat.net.db.execute('INSERT INTO builds(turn, member, project, trigger, git, changes, ok, created) VALUES(1,?,?,?,1,?,1,?)',
                                (member, chat.project(), '改', json.dumps({'added': [], 'deleted': [], 'modified': files}), created))

    def test_changes_come_after_the_part_that_stays_and_only_what_she_has_not_seen(self):
        member = Echo()
        chat = self.make({'codex': member})
        project = self.root / 'game'
        project.mkdir()
        chat.set_project(project)
        self.build(chat, 'claude', ['old.gd'], '2000-01-01 10:00:00')  # long before she last spoke
        chat.net.record('ai', '我看过了', member='codex')
        self.build(chat, 'claude', ['new.gd'], '2999-01-01 10:00:00')  # after it
        chat.send('Codex，项目怎么样')
        prompt = member.prompts[-1]
        self.assertIn('修改 new.gd', prompt.opening)
        self.assertNotIn('old.gd', prompt)
        self.assertNotIn('最近的改动', prompt.base)  # the part a service can reuse stays the same after a change
        self.assertIn('我们的项目在 ', prompt.base)

    def test_with_nothing_said_yet_she_gets_the_last_changes(self):
        member = Echo()
        chat = self.make({'codex': member})
        project = self.root / 'game'
        project.mkdir()
        chat.set_project(project)
        self.build(chat, 'claude', ['old.gd'], '2000-01-01 10:00:00')
        self.assertIn('修改 old.gd', chat.recent_changes('codex'))
        self.assertIn('修改 old.gd', chat.project_note())  # older callers still get them in one line


if __name__ == '__main__':
    unittest.main()
