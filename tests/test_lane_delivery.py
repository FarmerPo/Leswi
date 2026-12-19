"""Regression tests at the receiving end of side-thread chat and ordinary drawing (12-14)."""
import unittest
from unittest.mock import patch

from memorynet import chapters, chat_continuity, lane_background, layers
from tests import test_groupchat


class LaneDelivery(unittest.TestCase):
    def setUp(self):
        self.drawer = test_groupchat.FakeMember('Codex', reply='好了。')
        self.drawer.can_draw = True
        self.drawer.send = lambda prompt, *_args, **_options: self.drawer.prompts.append(prompt) or '好了。'
        self.chat, self.events = test_groupchat.GroupChatTests.make(self, {'codex': self.drawer})
        self.net = self.chat.net
        self.net.set_setting('recent_rounds', 0)
        self.net.set_setting('dev_mode', 1)
        # Keep the writer from regrouping the fixture. Use the real prelight path with deterministic vector hits.
        self.enterContext(patch.object(self.chat.caretaker, '_chapters'))
        self.semantic = self.enterContext(patch.object(self.chat.caretaker.chapter_vectors, 'search', return_value=[]))
        self.words = self.enterContext(patch.object(self.chat.caretaker.original_vectors, 'search', return_value=[]))

    def book(self, title, line='', lane=''):
        first = self.net.record('user', title, lane=lane)
        with self.net.lock:
            chapter = self.net.db.execute(
                'INSERT INTO chapters(title, line, first_round, last_round, rounds, written, created, updated) '
                "VALUES(?, ?, ?, ?, 1, 1, '', '')", (title, line, first, first)).lastrowid
            self.net.db.execute('INSERT INTO chapter_rounds VALUES(?, ?)', (chapter, first))
            self.net.db.execute('INSERT INTO chapter_index(rowid, words) VALUES(?, ?)', (chapter, chapters.index_text(title)))
        return chapter, first

    def send(self, text, draw=False):
        self.events.clear()
        options = {'way': ('draw', ['codex']), 'fresh': True} if draw else {'targets': ['codex']}
        count = len(self.drawer.prompts)
        self.chat.send(text, lane='分支', **options)
        self.assertEqual(len(self.drawer.prompts), count + 1)
        return str(self.drawer.prompts[-1])

    def delivered(self):
        return next(data for kind, data in self.events if kind == 'memory_delivery')['sources'][0]

    def test_keyword_cannot_promote_a_snapshot_to_a_live_bookmark(self):
        main, _ = self.book('紫铜罗盘', 'OLD_A')
        self.net.record('user', '开始', lane='分支')
        self.net.db.execute("UPDATE chapters SET line='NEW_B' WHERE id=?", (main,))
        self.assertIn(main, chapters.search(self.net, '紫铜罗盘'))
        prompt = self.send('紫铜罗盘')
        self.assertIn('OLD_A', prompt)
        self.assertNotIn('NEW_B', prompt)
        self.assertIn(lane_background.INTRO, prompt)
        self.assertEqual(self.delivered()['chapters'], [main])
        self.assertIn('NEW_B', chapters.open_chapters(self.net, 'codex', [main], self.chat.label, lane='分支'))
        self.assertIn('NEW_B', self.send('接着说'))
        for _ in range(chapters.IN_USE_TURNS + 1):
            self.net.new_turn()
        self.assertNotIn('NEW_B', self.send('紫铜罗盘'))

    def test_semantic_hits_and_retained_lights_cannot_reveal_a_hidden_chapter(self):
        main, first = self.book('深海坐标', 'PRIVATE_A')
        self.net.record('user', '开始', lane='分支')
        self.semantic.return_value = [(main, 1.0)]
        self.assertIn('PRIVATE_A', self.send('先讨论'))
        self.assertTrue(self.semantic.called)
        self.net.db.execute('INSERT INTO hidden_rounds(round) VALUES(?)', (first,))
        self.assertNotIn('PRIVATE_A', self.send('往下说'))
        self.semantic.return_value = []
        self.assertNotIn('PRIVATE_A', self.send('继续'))
        self.assertNotIn(main, self.delivered()['chapters'])

    def test_related_chapters_do_not_bypass_slots_or_visibility(self):
        old, _ = self.book('外圈线索')
        main, first = self.book('不能跟来的关联章')
        for n in range(3):
            self.book('主栏其他' + str(n))
        self.book('附栏工作', lane='分支')  # no room to borrow main
        self.net.db.execute("INSERT INTO chapter_links VALUES(?, ?, 'same')", (old, main))
        self.semantic.return_value = [(old, 1.0)]
        prompt = self.send('找线索')
        self.assertIn('外圈线索', prompt)
        self.assertNotIn('不能跟来的关联章', prompt)
        self.net.db.execute('INSERT INTO hidden_rounds(round) VALUES(?)', (first,))
        self.assertNotIn('不能跟来的关联章', self.send('再找找'))

    def test_main_changes_cannot_arrive_as_vector_hits_or_neighbouring_words(self):
        _, earlier = self.book('旧坐标')
        self.net.record('user', '开始', lane='分支')
        later, after = self.book('POST_FORK_LINE', 'NEW_SUMMARY')
        self.semantic.return_value = [(later, 1.0)]
        self.words.return_value = [(earlier, 1.0), (after, 1.0)]
        prompt = self.send('再找找')
        self.assertNotIn('POST_FORK_LINE', prompt)
        self.assertNotIn('NEW_SUMMARY', prompt)
        self.assertNotIn(after, self.delivered()['originals'])
        self.assertIn('POST_FORK_LINE', chapters.open_chapters(self.net, 'codex', [later], self.chat.label, lane='分支'))

    def test_drawing_keeps_own_instructions_and_tracks_only_what_was_sent(self):
        oldest, _ = self.book('OLDER_BACKGROUND', '甲' * 740)
        newest, _ = self.book('NEWER_BACKGROUND', '乙' * 550)
        own, _ = self.book('附栏配色', '丙' * 300 + 'KEEP_MY_BLUE', lane='分支')
        for dev in (0, 1):
            with self.subTest(dev=dev):
                self.net.set_setting('dev_mode', dev)
                prompt = self.send('画一张图', draw=True)
                self.assertIn('KEEP_MY_BLUE', prompt)
                self.assertNotIn('OLDER_BACKGROUND', prompt)
                self.assertLess(prompt.index('NEWER_BACKGROUND'), prompt.index('KEEP_MY_BLUE'))
                excerpt = prompt.split('[可能相关的记忆，只作参考]\n')[1].split('\n\n[')[0]
                self.assertLessEqual(len(excerpt), 1200)
                if dev:
                    self.assertEqual(self.delivered()['chapters'], [newest, own])
                    self.assertNotIn(oldest, self.delivered()['chapters'])

    def test_drawing_drops_unwritten_background_before_own_retrieved_words(self):
        self.net.record('user', 'UNWRITTEN' + '甲' * 140)
        own = self.net.record('user', 'SIDE_ORIGINAL', lane='分支')
        _, neighbour = self.book('画图任务', '乙' * 1050, lane='分支')
        self.words.return_value = [(own, 1.0)]
        prompt = self.send('画一张图', draw=True)
        self.assertIn('SIDE_ORIGINAL', prompt)
        self.assertIn(f'原话 #{neighbour}', prompt)
        self.assertNotIn('UNWRITTEN', prompt)
        self.assertEqual(self.delivered()['originals'], [own, neighbour])

    def test_partial_unwritten_background_keeps_the_newest_original_and_its_reference(self):
        self.net.record('user', 'DROP_WORDS' + '甲' * 145)
        keep = self.net.record('user', 'KEEP_WORDS')
        own, _ = self.book('自己的设计', '乙' * 1040, lane='分支')
        prompt = self.send('画一张图', draw=True)
        self.assertNotIn('DROP_WORDS', prompt)
        self.assertIn('KEEP_WORDS', prompt)
        self.assertEqual(self.delivered()['chapters'], [own])
        self.assertEqual(self.delivered()['originals'], [keep])

    def test_four_own_chapters_do_not_make_a_frozen_hit_live_again(self):
        main, _ = self.book('借过的章', 'AT_FORK')
        for i in range(4):
            self.book(f'工作进展{i}', lane='分支')
        self.net.db.execute("UPDATE chapters SET line='AFTER_FORK' WHERE id=?", (main,))
        self.semantic.return_value = [(main, 1.0)]
        prompt = self.send('接着说')
        self.assertNotIn('AT_FORK', prompt)
        self.assertNotIn('AFTER_FORK', prompt)
        self.assertNotIn(main, self.delivered()['chapters'])

    def test_incremental_keeps_the_source_when_an_older_snapshot_returns(self):
        for heading in (lane_background.INTRO, lane_background.INTRO_EN):
            with self.subTest(heading=heading):
                text = '第 9 章 OLD_A'
                opening = heading + '\n' + text
                prompt = layers.Layered('固定规则', opening, [], '本轮消息', delivery_span=(0, len(opening)),
                                        bookmark_groups=[(heading, {9: text})])
                sent = chat_continuity.incremental(prompt, set(), {9: '第 9 章 NEW_B'})
                self.assertIn(heading, sent.opening)
                self.assertIn(text, sent.opening)
                self.assertNotIn('以本轮为准', sent.opening)
                self.assertNotIn(text, chat_continuity.incremental(prompt, set(), {9: text}).opening)
