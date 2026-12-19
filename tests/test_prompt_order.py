"""What stays the same comes first (user 2026-11-14, and again 2026-11-23: "那个不变的放在最前面 最容易变的放后面"):
a service reuses the unchanged opening of a prompt, so what changes every round (her notes taking turns, Leswi's
version and starts, the delivery folder) comes after it, and what the prompt says once is not said twice."""
import json
import pathlib
import shutil
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import chapters, chat_continuity, worklog
from memorynet.attachments import FILE_HOW
from memorynet.prompt import TOOLS_HEAD
from test_fewer_tokens import Base
from test_settings_stats import Echo


def shared_from_the_start(a, b):
    """How much of the two prompts is the same from the start: a service caches exactly that part."""
    limit = min(len(a), len(b))
    i = 0
    while i < limit and a[i] == b[i]:
        i += 1
    return a[:i]


def build_lately(chat):
    """One build lately, so the prompt has a line about what changed since she last spoke."""
    with chat.net.lock:
        chat.net.db.execute('INSERT INTO builds(turn, member, project, trigger, git, changes, ok, created) '
                            'VALUES(1,?,?,?,1,?,1,?)',
                            ('claude', chat.project(), '改', json.dumps({'added': [], 'deleted': [],
                                                                        'modified': ['new.gd']}),
                             '2999-01-01 10:00:00'))


class OrderTests(Base):
    def test_her_notes_and_the_delivery_folder_come_after_what_stays(self):
        member = Echo()
        chat = self.make({'codex': member})
        chapters.add_note(chat.net, 'codex', '先核对', '下结论前先看原文')
        chat.send('Codex，在吗')
        prompt = member.prompts[-1]
        self.assertIn('先核对', prompt.opening)
        self.assertNotIn('先核对', prompt.base)
        self.assertIn('[文件交付] 做好的文档', prompt.base)  # the how-to stays
        self.assertNotIn('leswi-delivery-', prompt.base)  # the random folder does not
        self.assertIn('leswi-delivery-', prompt.opening)
        self.assertNotIn(FILE_HOW, str(prompt))  # no attachment in the talk: no how-to for one

    def test_the_review_rule_stays_in_the_unchanging_part(self):
        # Review guidance belongs to work rounds, in the stable part of the prompt.
        member = Echo()
        chat = self.make({'codex': member, 'claude': Echo()})
        project = self.root / 'game'
        project.mkdir()
        chat.set_project(project)
        rule = ('默认写完自测即可；只有改用户记忆数据、发布流程、删除操作才找一人单独审一轮；'
                '全套只在发布时跑一次。')
        chat.send('Codex，在吗')
        self.assertNotIn(rule, str(member.prompts[-1]))
        prompt = chat.prompt('codex', ['codex'], '改一下', '', [], builder='codex',
                             change={'member': 'codex', 'able': [], 'request': ''})
        self.assertIn(rule, prompt.base)
        self.assertNotIn(rule, prompt.opening)

    def test_start_notes_rule_stays_and_open_notes_come_before_the_round(self):
        # 起点纸条 (user 2026-12-08): the rule never changes, the list of open jobs only when one opens or closes.
        chat = self.make({'codex': Echo()})
        project = self.root / 'game'
        (project / '起点').mkdir(parents=True)
        (project / '起点' / '像素车.md').write_text('# 起点：像素车\n', encoding='utf-8')
        (project / '起点' / '旧图标.md').write_text('# 起点：旧图标\n状态：已收尾\n', encoding='utf-8')
        # Her words quoting 已收尾 are not the status line.
        (project / '起点' / '首页.md').write_text('# 起点：首页\n原话 #12：先别标已收尾\n', encoding='utf-8')
        chat.set_project(project)
        prompt = chat.prompt('codex', ['codex'], '像素车接着改', '', [], builder='codex',
                             change={'member': 'codex', 'able': [], 'request': ''})
        self.assertIn('[长活起点]', prompt.base)
        self.assertIn('起点/像素车.md', prompt.opening)
        self.assertIn('起点/首页.md', prompt.opening)
        self.assertNotIn('像素车.md', prompt.base)
        self.assertNotIn('旧图标', str(prompt))  # a closed job is not offered again
        self.assertLess(prompt.opening.index('起点/像素车.md'), prompt.opening.index('像素车接着改')
                        if '像素车接着改' in prompt.opening else len(prompt.opening))

    def test_a_continuous_session_hears_when_the_open_jobs_change(self):
        chat = self.make({'codex': Echo()})
        project = self.root / 'game'
        (project / '起点').mkdir(parents=True)
        note = project / '起点' / '像素车.md'
        note.write_text('# 起点：像素车\n过程\n', encoding='utf-8')
        (project / '起点' / '首页.md').write_text('# 起点：首页\n', encoding='utf-8')
        chat.set_project(project)

        def turn(previous):
            prompt = chat.prompt('codex', ['codex'], '聊聊别的', '', [], ordinary_chat=True)
            return chat_continuity.incremental(prompt, set(), {}, previous).opening, prompt.project_material()

        _, first = turn(None)
        self.assertIn('起点/像素车.md', first['start_notes'])
        with note.open('a', encoding='utf-8') as f:
            f.write('- 12-08 Codex 改了车轮，成品 附件1-1\n')
        sent, unchanged = turn(first)
        self.assertNotIn('[没收尾的长活]', sent)  # a new 过程 line neither reorders nor resends the list
        # A round asking two members sends the list in full, untracked: no 无 in front contradicting it.
        both = chat.prompt('codex', ['codex', 'claude'], '一起看看', '', [])
        sent = chat_continuity.incremental(both, set(), {}, first).opening
        self.assertIn('起点/像素车.md', sent)
        self.assertNotIn('[没收尾的长活] 无。', sent)
        note.write_text('# 起点：像素车\n状态：已收尾\n', encoding='utf-8')
        (project / '起点' / '首页.md').write_text('# 起点：首页\n状态：已收尾\n', encoding='utf-8')
        sent, _ = turn(unchanged)
        self.assertIn('[没收尾的长活] 无。', sent)  # the last one closing is said, not left to the old list
        shutil.rmtree(project / '起点')
        sent, removed = turn(unchanged)
        self.assertIn('[没收尾的长活] 无。', sent)
        sent, _ = turn(removed)
        self.assertNotIn('[没收尾的长活]', sent)
        prompt = chat.prompt('codex', ['codex'], '聊聊别的', '', [], ordinary_chat=True)
        self.assertNotIn('[没收尾的长活]', prompt.opening)  # a project never using notes pays nothing

    def test_a_leg_that_could_not_write_the_note_is_found_again_later(self):
        # Codex review 2026-12-08: the last leg delivered B but could not touch the note, which still says A.
        member = Echo()
        chat = self.make({'codex': member, 'claude': Echo()})
        project = self.root / 'game'
        (project / '起点').mkdir(parents=True)
        note = project / '起点' / '像素车.md'
        note.write_text('# 起点：像素车\n过程\n- 12-08 Claude 车轮 A，附件1-1\n', encoding='utf-8')
        chat.set_project(project)
        # Two deliveries for one note, the sheet's first leg finishing last: the newest is told by when it was saved,
        # through the real saving path, not by where the leg sits on the sheet.
        rid = chat.relay.create(str(chat.project()), [
            {'id': 'b', 'member': 'claude', 'reviewer': 'codex', 'files': ['car.png']},
            {'id': 'a2', 'member': 'claude', 'files': ['car.png']}])
        for index, line, at in ((1, '车轮 A2，附件1-2', 100.0), (0, '车轮 B，附件2-1', 200.0)):
            job = {'relay': (rid, index), 'ok': True, 'ticket': ('claude',), 'needs': [], 'request': None,
                   'done': threading.Event(), 'stopped': threading.Event(),  # a Windows-style path is the same note
                   'output': {'过程': f'过程：12-08 Claude 起点\\像素车.md {line}'}}
            with patch.object(chat, '_deliver_calls'), patch('time.time', return_value=at):
                chat._finish_assignment(job)
        for words in ('聊聊天气', '首页按钮换个颜色', '图标的事先放着'):  # unrelated rounds push the handover out
            chat.send('Codex，' + words)
        opening = chat.prompt('codex', ['codex'], '像素车接着改', '', [], builder='codex',
                              change={'member': 'codex', 'able': [], 'request': ''}).opening
        self.assertIn('车轮 B，附件2-1（这一版还没验收通过）', opening)
        self.assertNotIn('车轮 A2', opening)
        with note.open('a', encoding='utf-8') as f:
            f.write('- 12-08 Claude 起点/像素车.md 车轮 B，附件2-10\n')
        opening = chat.prompt('codex', ['codex'], '像素车接着改', '', [], ordinary_chat=True).opening
        self.assertIn('车轮 B，附件2-1（这一版还没验收通过）', opening)
        with note.open('a', encoding='utf-8') as f:  # The matching line may have Markdown and a label.
            f.write('* 过程: 12-08  Claude 起点/像素车.md 车轮 B，附件2-1\n')
        opening = chat.prompt('codex', ['codex'], '像素车接着改', '', [], ordinary_chat=True).opening
        self.assertIn('起点/像素车.md', opening)
        self.assertNotIn('车轮 B', opening)

    def test_the_project_path_is_said_once(self):
        chat = self.make({'codex': Echo()})
        project = self.root / 'game'
        project.mkdir()
        chat.set_project(project)
        prompt = chat.prompt('codex', ['codex'], '改一下', '', [], builder='codex',
                             change={'member': 'codex', 'able': [], 'request': ''}).base
        self.assertIn('[本轮动手]', prompt)
        self.assertEqual(prompt.count(str(chat.project())), 1)
        self.assertNotIn('File scheduling', prompt)


class RecentWorkTests(Base):
    def test_only_work_ended_after_she_last_spoke(self):
        chat = self.make({'codex': Echo()})
        project = self.root / 'game'
        project.mkdir()
        chat.set_project(project)
        old = worklog.Journal(chat.net, 'claude', chat.project(), 1)
        old.finish('旧的收尾')
        chat.net.record('ai', '我看过了', member='codex')
        with chat.net.lock:  # a later ending than her line (both stamped to the second)
            chat.net.db.execute('UPDATE originals SET created=? WHERE member=?', ('2000-01-01T00:00:00+00:00', 'codex'))
        self.assertIn('旧的收尾', chat.recent_changes('codex'))
        with chat.net.lock:
            chat.net.db.execute('UPDATE originals SET created=? WHERE member=?', ('2999-01-01T00:00:00+00:00', 'codex'))
        self.assertEqual(chat.recent_changes('codex'), '')  # nothing new to her
        self.assertIn('旧的收尾', chat.recent_changes())  # without a member, as before


class ChangeRequestTests(Base):
    def test_the_users_words_are_not_copied_into_the_change_rules(self):
        member = Echo()
        chat = self.make({'codex': member})
        project = self.root / 'game'
        project.mkdir()
        chat.set_project(project)
        text = '把背包改成两列' + '，细节' * 50 + '，到此为止'
        prompt = chat.prompt('codex', ['codex'], text, '', [], builder='codex',
                             change={'member': 'codex', 'able': [], 'request': f'{text}\n（你看过后打算：改两列）'})
        self.assertEqual(str(prompt).count('到此为止'), 1)  # once, as her last message
        # this round's own task changes every round, so it rides after the part that stays (user 2026-11-19)
        self.assertIn('（你看过后打算：改两列）', prompt.opening)
        self.assertNotIn('（你看过后打算：改两列）', prompt.base)
        job = chat.prompt('codex', ['codex'], text, '', [], builder='codex',
                          change={'member': 'codex', 'able': [], 'job': {'id': 1},
                                  'request': f'{text}\n（你看过后打算：改两列）'})
        self.assertIn(text[:300], job.opening)  # a handed-over step keeps its whole task


class LeastChangeableFirstTests(Base):
    """user 2026-11-23: "那个不变的放在最前面 最容易变的放后面" — measured on what a service can reuse."""

    def prompts(self, chat, text='提示词怎么排'):
        """The same member, the same memories, the same recent chat: one round that only talks, one that changes
        files. Everything but this round's own rules should be the text both rounds share."""
        chat.send('Codex，在吗')
        recent = chat.history()[0]
        memories = chat.memory_for('codex', text).text
        talk = chat.prompt('codex', ['codex'], text, memories, recent,
                           change={'member': 'codex', 'able': ['codex'], 'request': ''})
        changing = chat.prompt('codex', ['codex'], text, memories, recent, builder='codex',
                               change={'member': 'codex', 'able': [], 'request': '把提示词重排一下'})
        return str(talk), str(changing)

    def test_a_change_round_keeps_the_tools_of_a_talk_round(self):
        chat = self.make({'codex': Echo()})
        project = self.root / 'game'
        project.mkdir()
        chat.set_project(project)
        talk, changing = self.prompts(chat)
        self.assertNotEqual(talk, changing)  # this round's own rules did change
        shared = shared_from_the_start(talk, changing)
        self.assertIn(TOOLS_HEAD, shared)
        self.assertGreater(len(shared), talk.index(TOOLS_HEAD) + len(TOOLS_HEAD))

    def test_the_tools_come_before_this_rounds_own_rules(self):
        chat = self.make({'codex': Echo()})
        project = self.root / 'game'
        project.mkdir()
        chat.set_project(project)
        talk, changing = self.prompts(chat)
        self.assertLess(talk.index(TOOLS_HEAD), talk.index('[本轮只读]'))
        self.assertLess(changing.index(TOOLS_HEAD), changing.index('[本轮动手]'))

    def test_what_this_round_brought_comes_before_what_is_said_once(self):
        # Codex reviewed 2026-11-23: a line said once (a notice, the work since she last spoke) is gone the next
        # round; in front of the memories it takes their prefix with it, so it goes behind them.
        member = Echo()
        chat = self.make({'codex': member})
        project = self.root / 'game'
        project.mkdir()
        chat.set_project(project)
        chapters.add_note(chat.net, 'codex', '先核对', '下结论前先看原文')
        build_lately(chat)
        chat.keep_notice('发布失败，改动还在', member='codex')
        chat.send('Codex，项目怎么样')
        prompt = member.prompts[-1]
        self.assertIn('先核对', prompt.opening)  # the note this round's question brought
        self.assertIn('修改 new.gd', prompt.opening)  # the work that ended since she last spoke
        self.assertIn('[软件告诉你', prompt.opening)  # told once
        self.assertLess(prompt.opening.index('先核对'), prompt.opening.index('修改 new.gd'))
        self.assertLess(prompt.opening.index('先核对'), prompt.opening.index('[软件告诉你'))


class SaidOnceTests(Base):
    """The memories this round's question brought stay the same from the start when a once-only line goes away."""

    def setUp(self):
        super().setUp()
        self.member = Echo()
        self.chat = self.make({'codex': self.member})
        (self.root / 'game').mkdir()
        self.chat.set_project(self.root / 'game')
        chapters.add_note(self.chat.net, 'codex', '先核对', '下结论前先看原文')
        self.chat.send('Codex，在吗')
        self.recent = self.chat.history()[0]
        self.memories = self.chat.memory_for('codex', '提示词怎么排').text

    def said(self):
        return str(self.chat.prompt('codex', ['codex'], '提示词怎么排', self.memories, self.recent,
                                    change={'member': 'codex', 'able': ['codex'], 'request': ''}))

    def test_a_notice_that_goes_away_keeps_the_memories(self):
        without = self.said()
        self.chat.keep_notice('发布失败，改动还在', member='codex')
        with_notice = self.said()
        shared = shared_from_the_start(without, with_notice)
        self.assertIn('先核对', shared)  # the same note both rounds: still a shared prefix
        self.assertNotIn('[软件告诉你', shared)  # the notice is the first thing that differs

    def test_the_work_that_ended_keeps_the_memories(self):
        without = self.said()
        build_lately(self.chat)
        with_work = self.said()
        self.assertIn('修改 new.gd', with_work)
        shared = shared_from_the_start(without, with_work)
        self.assertIn('先核对', shared)
        self.assertNotIn('修改 new.gd', shared)


if __name__ == '__main__':
    unittest.main()
