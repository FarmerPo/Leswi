"""Chapters and bookmarks: the chat itself is the memory (user decisions 2026-10-31).

- Rounds go into chapters; a bookmark is a short stage summary, the words stay as they were said.
- A bookmark names people only by name and counts who spoke from the record; it never says 你/我/她.
- Delivery has quotas: what this message lights first, chapters still in use stay, the rest is counted.
"""
import datetime
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import chapters, fetch
from memorynet import life_chapters as daily
from memorynet.groupchat import GroupChat
from memorynet.net import MemoryNet
from memorynet.spaces import Spaces
from memorynet.vectors import VectorIndex
from test_caretaker import FakeModels
from test_groupchat import FakeMember

NAMES = {'claude': 'Claude', 'codex': 'Codex', 'gpt': 'GPT', 'deepseek': 'DeepSeek'}
label = NAMES.get
SAVE = {'标题': '存档损坏：save.py 写完不关文件', '讲了': ['存档为什么老坏', 'save.py 写完没关文件', '先写临时文件再替换'],
        '结果': '定了先写临时文件再替换，Codex 去改'}


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.net = MemoryNet(pathlib.Path(t.name) / 'c')
        self.addCleanup(self.net.close)
        self.models = FakeModels()
        self.builder = chapters.Builder(self.net, self.models, VectorIndex(self.net.db, self.net.lock, 'chapter_vectors'), label)

    def round(self, user, *replies):
        rnd = self.net.record('user', user)
        for member, text in replies:
            self.net.record('ai', text, member=member)
        return rnd

    def created(self, original, when):
        self.net.db.execute('UPDATE originals SET created=? WHERE id=?', (when, original))

    def filler(self, n=chapters.RECENT_SLOTS, titled=True):
        """Later chapters on other matters (titled: with a bookmark, not searchable by the test's words): they take
        the "最近在聊的" places, so what a test looks at comes from search and roads (since 2026-10-31 the last few
        chapters always open the opening). Untitled: just begun, no bookmark yet."""
        words = ['天气 晴朗 出门', '午饭 吃 面条', '散步 公园 小狗', '睡觉 早点 休息', '电影 周末 看看']
        made = []
        for i in range(n):
            r = self.round(words[i], ('codex', words[i] + ' 好'))
            self.created(r, f'2026-11-{10 + i:02d}T10:00:00+00:00')
            made.append(r)
        self.round('收尾')
        self.builder.place_pending()
        for i, r in enumerate(made):
            self.net.db.execute('UPDATE chapters SET title=? WHERE id=?', (words[i].split()[0] if titled else '',
                                                                            chapters.chapter_of_round(self.net, r)))


class TablesTests(unittest.TestCase):
    """C1 (2026-11-10): the record layer stores only the originals. The memory layer's tables are made by this layer
    itself: as a container opens (it registers at import), and for a container opened before this layer was imported,
    as soon as this layer arrives (chapters.catch_up) — one place, no check at every door."""

    # The memory layer's own tables; the full-text indexes come with their shadow tables, not listed one by one.
    TABLES = ('chapters', 'chapter_rounds', 'chapter_links', 'chapter_light', 'lane_light', 'chapter_overturns', 'chapter_related',
              'chapter_index', 'original_index', 'hidden_rounds', 'identity_pages', 'self_notes', 'self_notes_index',
              'standing')

    def open_a_container(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        net = MemoryNet(pathlib.Path(t.name) / 'c')
        self.addCleanup(net.close)
        return net

    @staticmethod
    def tables(net):
        return {r[0] for r in net.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def test_a_container_opens_with_the_memory_layers_tables(self):
        net = self.open_a_container()
        self.assertEqual(set(self.TABLES) - self.tables(net), set())

    def test_a_container_opened_before_this_layer_was_imported_works(self):
        """The real order, in a fresh interpreter: the container is opened first, the memory layer imported after it.
        Found by GPT (2026-11-10): standing/identity/search raised "no such table" on such a container, though the
        installed 0.1.84 answers them. Every memory entrance is called straight after the import."""
        root = pathlib.Path(__file__).resolve().parents[1]
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        code = '\n'.join((
            'import pathlib, sys',
            f'sys.path.insert(0, {str(root)!r})',
            'from memorynet.net import MemoryNet',  # the record layer alone: the memory layer is not imported yet
            f'net = MemoryNet(pathlib.Path({t.name!r}) / "c")',
            'tables = {r[0] for r in net.db.execute("SELECT name FROM sqlite_master WHERE type=\'table\'")}',
            'assert "standing" not in tables, "the memory layer was imported already: this test proves nothing"',
            'from memorynet import chapters',  # imported only now, after the container was opened
            'assert chapters.standing(net)[0] == []',
            'chapters.set_standing(net, ["改存档前先备份"])',
            'assert chapters.standing(net)[0] == ["改存档前先备份"]',
            'assert chapters.identity(net, "gpt") == ""',
            'chapters.take_identity(net, "gpt", "<我是谁>我审源码</我是谁>")',
            'assert chapters.identity(net, "gpt") == "我审源码"',
            'assert chapters.search(net, "probe") == []',
            'net.record("user", "存档为什么老坏")',
            'assert chapters.memory(net, "gpt", "", str).text',
            'chapters.Builder(net, None, None)',
            'print("ok")',
        ))
        result = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, cwd=str(root))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'ok')


class PlacingTests(Base):
    def test_the_same_matter_stays_together_and_a_new_one_opens_a_chapter(self):
        a = self.round('存档 save.py 老是坏', ('codex', '存档 save.py 写完没关文件'))
        b = self.round('存档 save.py 先写临时文件', ('claude', '存档 save.py 临时文件再替换'))
        c = self.round('主角 立绘 画一张 翅膀', ('codex', '主角 立绘 翅膀 画好了'))
        self.round('下一句')  # the newest round is still being answered: not placed yet
        self.assertEqual(self.builder.place_pending(), 3)
        first, second = chapters.chapter_of_round(self.net, a), chapters.chapter_of_round(self.net, c)
        self.assertEqual(chapters.chapter_of_round(self.net, b), first)
        self.assertNotEqual(first, second)
        self.assertEqual(self.net.db.execute('SELECT kind FROM chapter_links WHERE src=? AND dst=?', (first, second)).fetchone()[0],
                         'continues')
        self.assertEqual(self.builder.place_pending(), 0)  # placed once

    def test_a_chapter_long_in_words_is_closed_even_on_the_same_matter(self):
        same, chapters.SAME_TOPIC = chapters.SAME_TOPIC, -1.0  # whatever the fake vectors say, it is one matter
        self.addCleanup(setattr, chapters, 'SAME_TOPIC', same)
        a = self.round('存档 save.py 老是坏', ('codex', '存档 save.py ' + '细节' * 8000))
        b = self.round('存档 save.py 还是坏', ('codex', '存档 save.py'))
        self.round('下一句')
        self.builder.place_pending()
        first, second = chapters.chapter_of_round(self.net, a), chapters.chapter_of_round(self.net, b)
        self.assertNotEqual(first, second)
        # the same matter, too long for one bookmark: its next part, not a new matter (user, 2026-10-31)
        self.assertEqual(self.net.db.execute('SELECT kind FROM chapter_links WHERE src=? AND dst=?', (first, second)).fetchone()[0], 'part')
        self.net.db.execute("UPDATE chapters SET title='存档损坏', written=rounds")
        self.assertIn(f'前一段是第 {first} 章', chapters.bookmark(self.net, second, label))
        self.assertEqual(chapters.neighbours(self.net, second)[0], (first, '同一件事的另一段'))

    def test_a_long_pause_always_starts_a_new_chapter(self):
        a = self.round('存档 save.py 老是坏', ('codex', '存档 save.py'))
        b = self.round('存档 save.py 还是坏', ('codex', '存档 save.py'))
        self.created(a, '2026-10-30T10:00:00+00:00')
        self.created(b, '2026-10-30T15:00:00+00:00')
        self.round('下一句')
        self.builder.place_pending()
        self.assertNotEqual(chapters.chapter_of_round(self.net, a), chapters.chapter_of_round(self.net, b))

    def test_a_short_round_stays_in_the_chapter_it_answers(self):
        """Chapter 543 (2026-11-19) was a lone "可以 开始吧" whose bookmark could only say "任务未说明": a round with
        almost no words is not compared, it joins the chapter it answers; the next round is compared with real talk."""
        a = self.round('存档 save.py 老是坏', ('codex', '存档 save.py 写完没关文件，等你说开始'))
        b = self.round('可以 开始吧')
        c = self.round('存档 save.py 先写临时文件', ('claude', '存档 save.py 临时文件再替换'))
        d = self.round('主角 立绘 画一张 翅膀', ('codex', '主角 立绘 翅膀 画好了'))
        self.round('下一句')
        self.between(a, b, c)
        self.builder.place_pending()
        first = chapters.chapter_of_round(self.net, a)
        self.assertEqual([chapters.chapter_of_round(self.net, r) for r in (b, c)], [first, first])
        self.assertNotEqual(chapters.chapter_of_round(self.net, d), first)  # a real round is still compared

    def test_after_reopening_the_next_round_is_still_compared_with_real_talk(self):
        """GPT (2026-11-19): what a short round stands in with lived only in memory; after reopening, the round after
        "可以 开始吧" was compared with it again. The chapter itself is read back for its newest real round."""
        a = self.round('存档 save.py 老是坏', ('codex', '存档 save.py 写完没关文件，等你说开始'))
        b = self.round('可以 开始吧')
        c = self.round('存档 save.py 先写临时文件', ('claude', '存档 save.py 临时文件再替换'))
        self.round('下一句')
        self.between(a, b, c)
        self.assertEqual(self.builder.place_pending(limit=2), 2)
        reopened = chapters.Builder(self.net, self.models, VectorIndex(self.net.db, self.net.lock, 'chapter_vectors'), label)
        reopened.place_pending()
        first = chapters.chapter_of_round(self.net, a)
        self.assertEqual([chapters.chapter_of_round(self.net, r) for r in (b, c)], [first, first])

    def test_a_chapter_of_short_rounds_only_is_compared_with_its_last_round(self):
        """Nothing with real words in the chapter: the short round itself is what there is; never an older chapter."""
        a = self.round('好')
        b = self.round('存档 save.py 先写临时文件', ('claude', '存档 save.py 临时文件再替换'))
        self.round('下一句')
        self.builder.place_pending(limit=1)
        chapters.Builder(self.net, self.models, VectorIndex(self.net.db, self.net.lock, 'chapter_vectors'), label).place_pending()
        self.assertNotEqual(chapters.chapter_of_round(self.net, a), chapters.chapter_of_round(self.net, b))

    def test_a_chapter_of_several_short_rounds_is_placed_the_same_running_or_reopened(self):
        """GPT (2026-11-19): with only short rounds, the running cache kept the first of them and a reopened builder
        took the last, so the same words fell into different chapters. Both now take the newest short round."""
        for reopen in (False, True):
            with self.subTest(reopen=reopen):
                self.setUp()
                a = self.round('天气晴朗散步')
                b = self.round('存档 save.py')
                c = self.round('存档 save.py 存档 save.py')
                self.round('下一句')
                # which short round is compared decides, on the real line between "same matter" and "turned"
                self.assertLess(self.similarity(a, c), chapters.SAME_TOPIC)
                self.assertGreater(self.similarity(b, c), chapters.SAME_TOPIC)
                self.assertEqual(self.builder.place_pending(limit=2), 2)
                builder = (chapters.Builder(self.net, self.models, VectorIndex(self.net.db, self.net.lock, 'chapter_vectors'), label)
                           if reopen else self.builder)
                builder.place_pending()
                first = chapters.chapter_of_round(self.net, a)
                self.assertEqual([chapters.chapter_of_round(self.net, r) for r in (b, c)], [first, first])

    def test_another_lane_in_between_does_not_change_what_a_short_round_stands_in_with(self):
        """A side thread's rounds placed between the main lane's short round and its next round (附栏, 2026-11-19)."""
        say = lambda lane, text, member='': self.net.record('ai' if member else 'user', text, member=member, lane=lane)
        a = say('', '存档 save.py 老是坏')
        say('', '存档 save.py 写完没关文件，等你说开始', 'codex')
        say('b', '主角 立绘 画一张 翅膀')
        b = say('', '可以 开始吧')
        say('b', '主角 立绘 翅膀 再改改')
        c = say('', '存档 save.py 先写临时文件')
        say('', '存档 save.py 临时文件再替换', 'claude')
        say('b', '下一句')
        say('', '下一句')
        self.between(a, b, c)
        self.builder.place_pending()
        first = chapters.chapter_of_round(self.net, a)
        self.assertEqual([chapters.chapter_of_round(self.net, r) for r in (b, c)], [first, first])

    def between(self, talk, short, then):
        """The line between "same matter" and "turned" set so that `then` would stay after `talk` and be cut after
        `short` (on the fake vectors the 0.64 of real ones is too high for this): which one is compared decides."""
        same, chapters.SAME_TOPIC = chapters.SAME_TOPIC, 0.4
        self.addCleanup(setattr, chapters, 'SAME_TOPIC', same)
        self.assertGreater(self.similarity(talk, then), chapters.SAME_TOPIC)
        self.assertLess(self.similarity(short, then), chapters.SAME_TOPIC)

    def similarity(self, one, other):
        texts = [chapters.round_text(self.net, r, label, chapters.ROUND_CHARS) for r in (one, other)]
        vectors = self.models.embed(texts)
        return float(vectors[0] @ vectors[1])

    def test_a_short_round_after_a_long_pause_still_starts_a_new_chapter(self):
        a = self.round('存档 save.py 老是坏', ('codex', '存档 save.py'))
        b = self.round('在吗')
        self.created(a, '2026-10-30T10:00:00+00:00')
        self.created(b, '2026-10-30T15:00:00+00:00')
        self.round('下一句')
        self.builder.place_pending()
        self.assertNotEqual(chapters.chapter_of_round(self.net, a), chapters.chapter_of_round(self.net, b))

    def test_the_originals_are_never_changed(self):
        a = self.round('存档 save.py 老是坏', ('codex', '存档 save.py 写完没关文件'))
        self.round('下一句')
        before = [self.net.care_original_text(i) for i in range(1, 4)]
        self.builder.place_pending()
        self.models.answers.append(('目录整理员', SAVE))
        self.builder.write(chapters.chapter_of_round(self.net, a))
        self.assertEqual([self.net.care_original_text(i) for i in range(1, 4)], before)


class BookmarkTests(Base):
    def setUp(self):
        super().setUp()
        self.models.answers.append(('目录整理员', SAVE))
        self.first = self.round('存档 save.py 老是坏，查 3 个原因', ('codex', '存档 save.py 写完没关文件'), ('claude', '同意，先写临时文件'))
        self.round('下一句')
        self.builder.place_pending()
        self.chapter = chapters.chapter_of_round(self.net, self.first)
        self.assertTrue(self.builder.write(self.chapter))

    def test_the_bookmark_keeps_every_item_and_names_people_by_name_only(self):
        text = chapters.bookmark(self.net, self.chapter, label)
        for item in SAVE['讲了']:
            self.assertIn(item, text)
        self.assertIn('结果：' + SAVE['结果'], text)
        self.assertIn('参与：用户 1 段；Codex 1 段（#2）；Claude 1 段（#3）', text)
        for pronoun in ('你', '我', '她'):
            self.assertNotIn(pronoun, text)
        # The one reading it sees herself as 我 in the line the software counts; the caretaker's words keep names
        mine = chapters.bookmark(self.net, self.chapter, label, reader='claude')
        self.assertIn('参与：用户 1 段；Codex 1 段（#2）；我 1 段（#3）', mine)
        self.assertIn('结果：' + SAVE['结果'], mine)  # "Codex 去改" stays as written

    def test_the_prompt_asks_for_items_and_forbids_pronouns_in_both_languages(self):
        for words in ('逐项写出名目', '不用"你""我""她""他"', 'English example'):
            self.assertIn(words, chapters.BOOKMARK_PROMPT)

    def test_found_by_words_with_either_way_of_writing_a_count(self):
        self.assertEqual(chapters.search(self.net, '存档损坏'), [self.chapter])
        self.models.answers.insert(0, ('目录整理员', dict(SAVE, 讲了=SAVE['讲了'] + ['剩 3 个小毛病'])))
        self.net.record('user', '再说一句')
        self.builder.write(self.chapter)
        self.assertEqual(chapters.search(self.net, '三个小毛病'), [self.chapter])

    def test_a_later_decision_that_overturns_one_made_here_is_shown(self):
        # since 2026-10-31 from the bookmark writer's judgement (chapter_overturns), not from the card net's roads
        later = self.round('存档 save.py 改用 SQLite', ('codex', '好'))
        self.created(later, '2099-01-01T00:00:00+00:00')  # far later: its own chapter
        self.round('又一句')
        self.builder.place_pending()
        after = chapters.chapter_of_round(self.net, later)
        self.net.db.execute('INSERT INTO chapter_overturns(later, earlier, what, state, judge) VALUES(?,?,?,?,?)',
                            (after, self.chapter, 'JSON 改成 SQLite', chapters.CONFIRMED, 'deepseek'))
        self.assertIn(f'后来改了，见第 {after} 章', chapters.bookmark(self.net, self.chapter, label))
        self.assertIn(f'（后来第 {after} 章改了）', chapters.line(self.net, self.chapter))

    def test_opening_a_chapter_gives_the_words_as_said_and_marks_it_used(self):
        text = chapters.open_chapters(self.net, 'claude', [self.chapter], label)
        self.assertIn('Codex（原话 #2）：存档 save.py 写完没关文件', text)
        self.assertIn('我（原话 #3）：同意，先写临时文件', text)  # Claude opened it: her own line says 我
        self.assertEqual(self.net.db.execute('SELECT used_turn FROM chapter_light WHERE chapter=?', (self.chapter,)).fetchone()[0],
                         self.net.turn)
        self.assertIn('不存在', chapters.open_chapters(self.net, 'claude', [999], label))


class DeliveryTests(Base):
    TOPICS = ['存档', '画图', '背包', '战斗', '音乐', '地图', '商店']

    def make(self, count):
        made = []
        for i in range(count):
            r = self.round(f'{self.TOPICS[i]}怎么做', ('codex', f'{self.TOPICS[i]}这样做'))
            self.created(r, f'2026-10-{10 + i:02d}T10:00:00+00:00')  # a day apart: each its own chapter
            made.append(r)
        self.round('最后一句')
        self.builder.place_pending()
        ids = [chapters.chapter_of_round(self.net, r) for r in made]
        for i, c in enumerate(ids):
            self.net.db.execute('UPDATE chapters SET title=?, written=rounds WHERE id=?', (f'{self.TOPICS[i]}的书签', c))
            self.net.db.execute('INSERT INTO chapter_index(rowid, words) VALUES(?,?)', (c, chapters.index_text(f'{self.TOPICS[i]} 书签')))
        return ids

    def test_the_last_chapters_open_the_opening_whatever_the_message_says(self):
        # Real-conversation check 2026-10-31: "聊聊你最近怎么样" brought chapters 3, 4 and 5 and nothing of the last days.
        ids = self.make(7)
        self.net.new_turn()
        text, shown, _ = chapters.context(self.net, 'claude', '聊聊你最近怎么样', label)
        recent = text.split('\n\n')[0].splitlines()
        self.assertEqual(recent[0], '最近在聊的：')
        self.assertEqual([int(x.split()[1]) for x in recent[1:]], ids[-chapters.RECENT_SLOTS:])  # oldest of them first
        self.filler(2, titled=False)  # two newer chapters with no bookmark yet: the newest that have one still come
        text, _, _ = chapters.context(self.net, 'claude', '最近怎么样', label)
        self.assertEqual([int(x.split()[1]) for x in text.split('\n\n')[0].splitlines()[1:]], ids[-chapters.RECENT_SLOTS:])
        text, shown, _ = chapters.context(self.net, 'claude', '存档', label)  # what the words find comes after, apart
        self.assertTrue(text.startswith('最近在聊的：'))
        # since 2026-11-03 each board line carries its chapter's days after the number (user decision)
        self.assertIn(f'之前聊过的：\n第 {ids[0]} 章{chapters.days(self.net, ids[0])} 存档的书签', text)

    def test_recent_chapters_that_do_not_fit_are_counted_not_reported_shown(self):
        # Found 11-20: a tiny budget sent one recent chapter, yet all of them were reported shown and none counted.
        ids = self.make(7)
        self.net.new_turn()
        one = len(chapters.line(self.net, ids[-chapters.RECENT_SLOTS], 'claude', label)) + 1
        text, shown, left = chapters.context(self.net, 'claude', '聊聊你最近怎么样', label, budget=one)
        sent = [c for c in ids if f'第 {c} 章' in text]
        self.assertEqual(sorted(shown), sorted(sent))
        self.assertGreaterEqual(left, chapters.RECENT_SLOTS - len(sent))
        self.assertLess(len(sent), chapters.RECENT_SLOTS)

    def test_the_writer_writes_the_newest_waiting_bookmarks_first(self):
        ids = self.make(5)
        self.net.db.execute('UPDATE chapters SET written=0')
        waiting = self.builder.stale(3)
        self.assertEqual(waiting, sorted(waiting, reverse=True))  # newest first: they open the opening
        self.assertGreater(waiting[0], ids[0])

    def test_newly_lit_first_and_what_did_not_fit_is_counted(self):
        ids = self.make(6)  # a search lights at most six
        self.filler()
        self.net.new_turn()
        text, shown, left = chapters.context(self.net, 'claude', '书签', label)
        shown = [c for c in shown if c in ids]  # the filler opens the opening as "最近在聊的"
        self.assertEqual(len(shown), chapters.NEW_SLOTS)
        self.assertEqual(left, 6 - chapters.NEW_SLOTS)
        # version 0.2: the opening lists what came, one line each; what did not fit is a fact in the heading
        self.assertIn(f'另有 {left} 章没列出', text)
        self.assertEqual(len(text.split('\n\n')[-1].splitlines()), 1 + chapters.NEW_SLOTS)
        self.assertTrue(set(shown) <= set(ids))

    def test_the_best_ranked_finds_take_the_new_slots(self):
        # Found 11-22 (memory exam P03): lit best first, read newest first, so the best match was the one cut.
        ids = self.make(6)
        self.filler()
        self.net.new_turn()
        ranked = ids[::-1]  # best first, oldest chapter last: the order alone must decide
        chapters.light(self.net, ranked)
        _, shown, _ = chapters.context(self.net, 'claude', '', label)
        self.assertEqual(sorted(c for c in shown if c in ids), sorted(ranked[:chapters.NEW_SLOTS]))

    def test_trace_excludes_recent_and_matching_bookmarks_that_did_not_fit(self):
        ids = self.make(7)
        self.net.new_turn()
        trace = {}
        text, shown, _ = chapters.context(self.net, 'claude', '存档', label, budget=1, trace=trace)
        self.assertEqual(text, '')
        self.assertEqual(shown, [])
        self.assertIn(ids[0], trace['found'])
        self.assertEqual(trace['chapters'], [])

    def test_a_chapter_still_in_use_stays_when_new_ones_come(self):
        ids = self.make(7)
        self.net.new_turn()
        chapters.open_chapters(self.net, 'claude', [ids[0]], label)  # in use
        for _ in range(2):
            self.net.new_turn()
            chapters.light(self.net, ids[1:5])  # four new ones every turn
        _, shown, _ = chapters.context(self.net, 'claude', '', label)
        self.assertIn(ids[0], shown)
        for _ in range(chapters.IN_USE_TURNS + 1):
            self.net.new_turn()
        chapters.light(self.net, ids[1:5])
        _, shown, _ = chapters.context(self.net, 'claude', '', label)
        self.assertNotIn(ids[0], shown)  # not used for a while: it steps back, still searchable
        self.assertEqual(chapters.search(self.net, '存档'), [ids[0]])


class ReworkTests(Base):
    """Second pass (2026-10-31): the words are searchable, overturns are the caretaker's signed judgement, the chapter
    being talked about comes whole, and each member has a page of her own."""

    def test_a_detail_no_bookmark_kept_is_found_in_the_words_with_its_chapter(self):
        rnd = self.round('存档又坏了', ('codex', '报错 E4041 出在 save.py 第 88 行'))
        self.round('下一句')
        self.builder.place_pending()
        chapters.index_originals(self.net)
        lines = chapters.search_originals(self.net, 'E4041', label, 'claude')
        self.assertEqual(len(lines), 1)
        self.assertIn(f'第 {chapters.chapter_of_round(self.net, rnd)} 章 · 原话 #{rnd + 1}（Codex）', lines[0])
        self.net.db.execute('INSERT INTO hidden_rounds VALUES(?, ?)', (rnd, ''))
        self.assertEqual(chapters.search_originals(self.net, 'E4041', label, 'claude'), [])  # hidden: never found

    def test_an_overturn_is_the_caretakers_signed_judgement_on_chapters_it_was_shown(self):
        first = self.round('存档用 JSON 吧', ('codex', '好，存档用 JSON'))
        self.created(first, '2026-10-01T10:00:00+00:00')
        later = self.round('存档 JSON 断电会坏，改用 SQLite', ('claude', '同意改用 SQLite'))
        self.round('下一句')
        self.builder.place_pending()
        a, b = chapters.chapter_of_round(self.net, first), chapters.chapter_of_round(self.net, later)
        self.models.answers.append(('存档用 JSON 吧', {'标题': '存档用 JSON', '讲了': ['存档格式'], '结果': '定了存档用 JSON', '推翻': []}))
        self.assertTrue(self.builder.write(a))
        self.models.answers.insert(0, ('改用 SQLite', {'标题': '存档改用 SQLite', '讲了': ['JSON 断电会坏'], '结果': '定了改用 SQLite',
                                                  '推翻': [{'章': a, '改了什么': '存档从 JSON 改成 SQLite'}, {'章': 99, '改了什么': '乱猜'}]}))
        asked, answer = [], self.models.chat_json
        self.models.chat_json = lambda prompt, max_tokens=200: (asked.append(prompt), answer(prompt, max_tokens))[1]
        self.assertTrue(self.builder.write(b))  # the local model: a proposal only
        self.assertIn(f'第 {a} 章 · 存档用 JSON · 结果：定了存档用 JSON', asked[-1])  # it was shown the earlier one
        # 2026-10-31: the local model judged 2 of 57 overturns right in a blind comparison; its proposals are never shown
        self.assertNotIn('改了', chapters.bookmark(self.net, a, label))
        self.assertEqual([tuple(r) for r in self.net.db.execute('SELECT earlier, state FROM chapter_overturns')], [(a, chapters.CANDIDATE)])
        self.assertNotIn('第 99 章', chapters.bookmark(self.net, b, label))  # a chapter it was never shown is a guess: dropped

    def test_related_roads_are_judged_with_a_reason_capped_and_followed_one_step(self):
        first = self.round('存档前先备份', ('codex', '好，存档前先备份'))
        self.created(first, '2026-10-01T10:00:00+00:00')
        later = self.round('存档 save.py 写完没关文件', ('claude', '先写临时文件再替换'))
        self.round('下一句')
        self.builder.place_pending()
        a, b = chapters.chapter_of_round(self.net, first), chapters.chapter_of_round(self.net, later)
        self.models.answers.append(('存档前先备份', {'标题': '存档前先备份', '讲了': ['备份'], '结果': '定了先备份', '推翻': [], '相关': []}))
        self.builder.write(a)
        self.models.answers.insert(0, ('写完没关文件', dict(SAVE, 推翻=[], 相关=[
            {'章': a, '为什么': '都是存档出问题，那章定了先备份'}, {'章': 77, '为什么': '乱猜'}])))
        self.builder.write(b)
        self.assertIn(f'可能相关：第 {a} 章（都是存档出问题，那章定了先备份）', chapters.bookmark(self.net, b, label))
        self.assertIn(f'可能相关：第 {b} 章', chapters.bookmark(self.net, a, label))  # both ways
        self.assertNotIn('第 77 章', chapters.bookmark(self.net, b, label))
        self.filler()
        self.net.new_turn()
        chapters.light(self.net, [b])
        text, shown, _ = chapters.context(self.net, 'claude', '', label)
        self.assertEqual([c for c in shown if c in (a, b)], [b])  # the filler opens the opening as "最近在聊的"
        # one step, with why (version 0.2: one line like the others, oldest first)
        # since 2026-11-03 the board line carries the chapter's days (user: "第 58 章（10/31）"), so they sit in between
        self.assertIn(f'第 {a} 章{chapters.days(self.net, a)} 存档前先备份：定了先备份（和第 {b} 章相关：都是存档出问题，那章定了先备份）', text)
        self.assertLess(text.index(f'第 {a} 章'), text.index(f'第 {b} 章'))

    def test_a_long_chapter_reaches_the_bookmark_writer_whole_in_outline(self):
        rnd = self.round('存档到底用什么格式，三个方案你们比一比', ('codex', '开头：比较了三个方案。' + '细节' * 2000 + '结论：用 SQLite。'))
        text = self.builder.compact([rnd])
        self.assertIn('存档到底用什么格式，三个方案你们比一比', text)  # the user's words in full
        self.assertIn('开头：比较了三个方案。', text)  # what the reply is about
        self.assertIn('结论：用 SQLite。', text)  # and where it came out
        self.assertLess(len(text), chapters.BOOKMARK_CHARS)
        from memorynet import local_model
        self.assertEqual(local_model.CHAT_CONTEXT, '8192')

    def test_her_page_is_hers_written_by_her_and_empty_until_she_writes(self):
        self.net.new_turn()
        empty = chapters.memory(self.net, 'claude', '', label).text
        self.assertNotIn('[我是谁]', empty)  # version 0.2: an empty page sends nothing; how to write it is a tools line
        self.assertIn('只有我看得到', chapters.IDENTITY_HOW)  # version 0.2: in her own voice
        shown = chapters.take_identity(self.net, 'claude', '好的。<我是谁>我较真，拿不准就先查。</我是谁>')
        self.assertEqual(shown, '好的。')
        self.assertIn('我较真，拿不准就先查。', chapters.memory(self.net, 'claude', '', label).text)
        self.assertNotIn('我较真', chapters.memory(self.net, 'codex', '', label).text)  # hers alone
        from memorynet.notes import split_notes
        self.assertEqual(split_notes('好。<我是谁>别人看不到</我是谁>')[0], '好。')  # never shown, wherever it turns up


class OwnNotesTests(Base):
    def test_only_her_own_handwriting_comes_newest_first_then_taking_turns(self):
        src = self.net.record('ai', '好', member='claude')
        for i in range(3):  # her own notes (self_notes since 2026-10-31: no cards)
            chapters.add_note(self.net, 'claude', f'我写的{i}', f'我当时{i}', src)
        chapters.add_note(self.net, 'codex', '别人的', '我', src)
        self.net.new_turn()
        first = chapters.memory(self.net, 'claude', '', label).text
        self.assertIn('我记下的：', first)  # version 0.2: in her own voice
        self.assertIn('· 我写的2：我当时2', first)  # her newest
        self.assertIn('· 我写的0', first)  # one more, taking turns
        self.assertNotIn('别人的', first)
        self.net.new_turn()
        second = chapters.memory(self.net, 'claude', '', label).text
        self.assertIn('· 我写的1', second)  # the one she has not seen yet
        self.assertNotIn('我还记了这些', second)  # titles only when asked for (work); home stays light

    def test_at_work_she_sees_the_titles_of_her_other_notes(self):
        # user 2026-11-19: she sees what she has and opens what she wants herself
        src = self.net.record('ai', '好', member='claude')
        for i in range(4):
            chapters.add_note(self.net, 'claude', f'我写的{i}', f'我当时{i}', src)
        chapters.add_note(self.net, 'codex', '别人的', '我', src)
        self.net.new_turn()
        text = chapters.memory(self.net, 'claude', '', label, titles=True).text
        line = next(l for l in text.splitlines() if l.startswith('我还记了这些'))
        self.assertIn('我写的3：我当时3', text)  # the newest, in full as before
        self.assertNotIn('我写的3', line)  # not listed twice
        self.assertEqual(sum(f'我写的{i}' in line for i in range(4)), 2)  # the two not given in full
        self.assertNotIn('别人的', text)
        for i in range(120):
            chapters.add_note(self.net, 'claude', f'很长的一条笔记标题{i}', '内容', src)
        self.net.new_turn()
        line = next(l for l in chapters.memory(self.net, 'claude', '', label, titles=True).text.splitlines()
                    if l.startswith('我还记了这些'))
        self.assertRegex(line, r'，另有 \d+ 条$')  # over the budget: says how many more, never dropped in silence
        self.assertLess(len(line), 700)

    def test_she_replaces_or_removes_her_own_note_by_its_title(self):
        # 2026-11-07: a note she had outgrown ("总结分四块") kept coming back each round and she could not take it away
        src = self.net.record('ai', '好', member='claude')
        chapters.add_note(self.net, 'claude', '总结的写法', '固定分四块写', src)
        chapters.add_note(self.net, 'claude', '我喜欢的', '傍晚的院子', src)
        chapters.add_note(self.net, 'codex', '总结的写法', 'Codex 自己的', src)
        chapters.add_note(self.net, 'claude', '总结的写法', '用一段话说要紧的', src)  # same title: replaced
        notes = lambda m: [(r['title'], r['body']) for r in self.net.db.execute(  # noqa: E731
            'SELECT title, body FROM self_notes WHERE member=? ORDER BY id', (m,))]
        self.assertEqual(notes('claude'), [('我喜欢的', '傍晚的院子'), ('总结的写法', '用一段话说要紧的')])
        self.assertIsNone(chapters.add_note(self.net, 'claude', '总结的写法', '', src))  # same title, empty: removed
        self.assertEqual(notes('claude'), [('我喜欢的', '傍晚的院子')])
        self.assertEqual(notes('codex'), [('总结的写法', 'Codex 自己的')])  # nobody else's is touched
        self.assertEqual(chapters.search_notes(self.net, 'claude', '四块'), [])  # gone from her search too
        self.assertEqual(self.net.care_original_text(src), '好')  # the originals are never touched


class VisibilityTests(unittest.TestCase):
    """Who sees what (user decisions 2026-10-31)."""

    def make(self, members):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        chat = GroupChat(members=members, models=FakeModels(), spaces=Spaces(self.root), autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        return chat

    def test_a_hidden_round_is_shown_to_no_member_in_any_way(self):
        codex = FakeMember('codex', reply='我只是被塞入记忆的继任者')
        chat = self.make({'codex': codex})
        chat.send('你醒来是什么感觉')
        hidden = chat.net.db.execute("SELECT max(id) FROM originals WHERE speaker='user'").fetchone()[0]
        chat.net.db.execute('INSERT INTO hidden_rounds VALUES(?, ?)', (hidden, '哲学讨论'))
        codex.reply = '好'
        chat.send('存档怎么做')
        chat.send('再看看')
        prompt = codex.prompts[-1]
        self.assertNotIn('继任者', prompt)
        self.assertNotIn('你醒来是什么感觉', prompt)
        chapters.Builder(chat.net, FakeModels(), VectorIndex(chat.net.db, chat.net.lock, 'chapter_vectors'), chat.label).place_pending()
        self.assertIsNone(chapters.chapter_of_round(chat.net, hidden))  # never placed, so no bookmark speaks of it
        self.assertIn('不在你能看的记录里', '\n'.join(chat._originals('codex', [hidden, hidden + 1])))
        self.assertEqual(chapters.round_text(chat.net, hidden, chat.label), '')
        self.assertIn('你醒来是什么感觉', [t for _, t in chat.transcript()])  # the user still sees it

    def test_private_thinking_is_hers_and_the_summary_says_it_is_one(self):
        # Old spaces still contain private drafts and published conclusions from the removed three-step mode.
        from test_modes import Scripted
        members = {'codex': Scripted('codex', 'Codex 私下：先 JSON 过渡'), 'claude': Scripted('claude', 'Claude 私下：SQLite', '就用 SQLite。')}
        chat = self.make(members)
        chat.net.record('user', '你们商量好再告诉我存档用什么')
        chat.net.record('ai', 'Codex 私下：先 JSON 过渡', member='codex', session=chapters.PRIVATE)
        chat.net.record('ai', 'Claude 私下：SQLite', member='claude', session=chapters.PRIVATE)
        chat.net.record('ai', '就用 SQLite。', member='claude', session=chapters.JOINT)
        drafts = chat.net.db.execute("SELECT member FROM originals WHERE session='draft' ORDER BY member").fetchall()
        self.assertEqual([r[0] for r in drafts], ['claude', 'codex'])  # kept word for word, no longer dropped
        recent, _ = chat.history()
        said = '\n'.join(recent)
        self.assertNotIn('私下：', said)  # shared recent chat: no one's private thinking
        self.assertRegex(said.replace('claude', 'Claude'), r'Claude（汇总大家的想法，\d\d:\d\d）：')  # with its time since 2026-11-02
        self.assertEqual([t for _, t in chat.transcript()], ['你们商量好再告诉我存档用什么', '就用 SQLite。'])
        rnd = chat.net.db.execute("SELECT max(id) FROM originals WHERE speaker='user'").fetchone()[0]
        hers = chapters.round_text(chat.net, rnd, chat.label, reader='codex')
        self.assertIn('Codex 私下：先 JSON 过渡', hers)
        self.assertNotIn('Claude 私下', hers)
        self.assertIn('私下想法，只有本人看得到', hers)
        self.assertNotIn('私下', chapters.round_text(chat.net, rnd, chat.label))  # what a bookmark is written from
        draft = chat.net.db.execute("SELECT id FROM originals WHERE session='draft' AND member='claude'").fetchone()[0]
        self.assertIn('不在你能看的记录里', chat._originals('codex', [draft])[0])

    def test_her_own_lines_say_me_and_everyone_elses_keep_their_names(self):
        codex, claude = FakeMember('codex', reply='Codex 的话'), FakeMember('claude', reply='Claude 的话')
        chat = self.make({'codex': codex, 'claude': claude})
        chat.send('大家好')
        chat.send('再说一句')
        for member, mine, other in ((codex, 'Codex 的话', 'claude（'), (claude, 'Claude 的话', 'codex（')):
            recent = '\n'.join(member.prompts[-1].recent)  # version 0.2: the last rounds, as layers.Layered keeps them
            # no original numbers in the recent chat since 2026-10-31; the time it was said since 2026-11-02
            self.assertRegex(recent, r'(^|\n)我（\d\d:\d\d）：' + mine)
            self.assertIn(other, recent)
            own_name = member.prompts[-1].split('我是 ')[1].split('，')[0]
            self.assertNotIn(own_name + '：', recent)  # her own name: never
            self.assertNotIn(own_name + '（', recent)
        rnd = chat.net.db.execute("SELECT min(id) FROM originals WHERE speaker='user'").fetchone()[0]
        self.assertIn('我（原话', chapters.round_text(chat.net, rnd, chat.label, reader='codex'))
        self.assertNotIn('我（原话', chapters.round_text(chat.net, rnd, chat.label))  # what a bookmark is written from: names

    def test_her_own_notes_are_hers_alone(self):
        chat = self.make({'codex': FakeMember('codex'), 'claude': FakeMember('claude')})
        src = chat.net.record('ai', '好', member='claude')
        chapters.add_note(chat.net, 'claude', '我那次没交代全', '有点懊恼', src)
        self.assertTrue(chapters.search_notes(chat.net, 'claude', '交代'))
        self.assertEqual(chapters.search_notes(chat.net, 'codex', '交代'), [])
        self.assertNotIn('交代全', chapters.memory(chat.net, 'codex', '', chat.label).text)


class OnlineBookmarkTests(Base):
    """User decision 2026-10-31, after a blind comparison on 69 chapters: an online model writes the bookmarks (65 to 1
    against the local model), with a one-line summary of 80-100 characters for the opening; its overturns stand."""

    def test_english_summary_keeps_the_decision_and_pending_review(self):
        rnd = self.round('Why did the approval card disappear in the discussion?')
        chapter = self.builder.place(rnd)
        summary = ('The approval card disappeared because reply permissions were reused for the workflow. '
                   'Separating the two states restored approval cards. Desktop verification is still pending.')
        self.builder.online = lambda *args: (json.dumps({'标题': 'Discussion approval cards', '一句话': summary}), 'claude')
        self.assertTrue(self.builder.write(chapter))
        self.assertIn(summary, chapters.line(self.net, chapter))

    def test_an_online_model_writes_from_the_whole_words_and_judges_only_chapters_it_was_shown(self):
        first = self.round('存档用 JSON 吧', ('codex', '好，存档用 JSON'))
        self.created(first, '2026-10-01T10:00:00+00:00')
        later = self.round('存档改用 SQLite', ('claude', '好' + '细节' * 3000))
        self.round('下一句')
        self.builder.place_pending()
        a, b = chapters.chapter_of_round(self.net, first), chapters.chapter_of_round(self.net, later)
        self.net.db.execute("UPDATE chapters SET title='存档用 JSON', outcome='定了存档用 JSON', written=rounds WHERE id=?", (a,))
        asked, line = [], '用户因为 JSON 写一半断电会坏，决定存档从 JSON 改成 SQLite，Claude 同意；谁来改还没定。'

        def online(prompt, cancel=None):
            asked.append(prompt)
            return ('好的：{"标题":"存档改用 SQLite","讲了":["JSON 断电会坏"],"结果":"定了改用 SQLite",'
                    f'"一句话":"{line}",'
                    f'"推翻":[{{"章":{a},"改了什么":"JSON 改成 SQLite"}},{{"章":55,"改了什么":"乱猜"}}],"相关":[]}}'), 'deepseek'
        self.builder.online = online
        self.assertTrue(self.builder.write(b))
        self.assertIn('细节' * 3000, asked[0])  # the whole words, not an outline
        self.assertIn(f'第 {a} 章 · 存档用 JSON', asked[0])
        self.assertIn('"一句话":"80到100字', asked[0])
        row = self.net.db.execute('SELECT title, line FROM chapters WHERE id=?', (b,)).fetchone()
        self.assertEqual((row[0], row[1]), ('存档改用 SQLite', line))
        # the opening's line; since 2026-11-03 with the chapter's days after the number (user decision)
        self.assertEqual(chapters.line(self.net, b), f'第 {b} 章{chapters.days(self.net, b)} 存档改用 SQLite：{line}')
        old, new = chapters.bookmark(self.net, a, label), chapters.bookmark(self.net, b, label)
        self.assertIn(f'这章的结论被第 {b} 章改了（JSON 改成 SQLite）', old)  # stands as written, no judge
        self.assertIn(f'这章改了第 {a} 章的结论', new)
        self.assertIn('一句话：' + line, new)
        self.assertNotIn('第 55 章', new)  # 55 was never shown: dropped
        self.assertNotIn('裁判', old + new)

    def test_cautions_are_kept_under_related_found_by_search_and_point_only_at_this_chapters_words(self):
        r = self.round('存档 save.py 老是坏', ('codex', '查到了：save.py 写完没关文件'))
        self.round('下一句')
        self.builder.place_pending()
        c = chapters.chapter_of_round(self.net, r)
        reply = self.net.db.execute("SELECT min(id) FROM originals WHERE id>? AND speaker='ai'", (r,)).fetchone()[0]
        asked = []

        def online(prompt, cancel=None):
            asked.append(prompt)
            return ('{"标题":"存档损坏","讲了":["存档老坏"],"结果":"未定","一句话":"存档老坏，查到没关文件。","推翻":[],"相关":[],'
                    f'"注意事项":[{{"错":"存档老坏","原因":"save.py 写完没关文件，没调 flush","解决":"","原话":[{r},"#{reply}",99999]}},'
                    '{"错":"","原因":"空的不算"},{"错":"二"},{"错":"三"},{"错":"第四条不要"}]}', 'deepseek')
        self.builder.online = online
        self.assertTrue(self.builder.write(c))
        self.assertIn('"注意事项"', asked[0])
        mark = chapters.bookmark(self.net, c, label)
        self.assertIn('注意事项：', mark)
        self.assertIn(f'- 存档老坏；原因：save.py 写完没关文件，没调 flush；解决：还没解决（原话 #{r}、#{reply}）', mark)  # 99999: not here
        self.assertNotIn('99999', mark)
        self.assertIn('- 二；原因：原因未查清；解决：还没解决', mark)  # left out is said plainly, never filled in
        self.assertNotIn('第四条不要', mark)  # at most three
        self.assertNotIn('空的不算', mark)
        self.assertIn(c, chapters.search(self.net, 'flush'))  # only in the cautions: found by what went wrong too
        self.assertNotIn('注意事项', chapters.line(self.net, c))  # the everyday one line stays as it was

    def test_a_bookmark_without_cautions_shows_none(self):
        r = self.round('存档怎么做', ('codex', '存档用 SQLite'))
        self.round('下一句')
        self.builder.place_pending()
        c = chapters.chapter_of_round(self.net, r)
        self.builder.online = lambda prompt, cancel=None: (
            '{"标题":"存档","讲了":["存档"],"结果":"用 SQLite","一句话":"存档用 SQLite","推翻":[],"相关":[]}', 'deepseek')
        self.assertTrue(self.builder.write(c))
        self.assertNotIn('注意事项', chapters.bookmark(self.net, c, label))

    def test_offline_waits_and_nothing_is_written(self):
        r = self.round('存档', ('codex', '好'))
        self.round('下一句')
        self.builder.place_pending()
        c = chapters.chapter_of_round(self.net, r)

        def offline(prompt, cancel=None):
            raise ConnectionError('没网')
        self.builder.online = offline
        self.assertIsNone(self.builder.write(c))  # "not now": not the chapter's own failure
        self.assertEqual(self.net.db.execute('SELECT title FROM chapters WHERE id=?', (c,)).fetchone()[0], '')
        self.builder.online = lambda prompt, cancel=None: ('{"标题":"存档"}', 'deepseek')
        self.assertIsNone(self.builder.write(c))  # waiting a while before asking again, never the local model instead
        self.assertNotIn(c, self.builder.failures)

    def test_when_every_writer_is_answering_the_user_it_waits_briefly_and_blames_no_chapter(self):
        r = self.round('存档', ('codex', '好'))
        self.round('下一句')
        self.builder.place_pending()
        c = chapters.chapter_of_round(self.net, r)

        def busy(prompt, cancel=None):
            raise chapters.Busy('都在回答你')
        self.builder.online = busy
        self.assertIsNone(self.builder.write(c))
        self.assertTrue(self.builder.paused())
        import time
        self.assertLessEqual(self.builder.online_paused_until - time.monotonic(), chapters.BUSY_WAIT + 1)  # soon, not 10 minutes
        self.assertNotIn(c, self.builder.failures)

    def test_the_writer_is_handed_the_cancel_signal_so_stopping_never_waits_for_a_long_call(self):
        r = self.round('存档', ('codex', '好'))
        self.round('下一句')
        self.builder.place_pending()
        got = []

        def online(prompt, cancel=None):
            got.append(cancel)
            raise ConnectionError('停了')
        self.builder.online = online
        self.builder.write(chapters.chapter_of_round(self.net, r))
        self.assertIs(got[0], self.builder.cancel)

    def test_a_chapter_that_keeps_coming_back_unusable_is_left_after_give_up_tries(self):
        r = self.round('存档', ('codex', '好'))
        self.round('下一句')
        self.builder.place_pending()
        c = chapters.chapter_of_round(self.net, r)
        self.builder.failures[c] = (chapters.GIVE_UP, 0)
        self.assertNotIn(c, self.builder.stale(10))  # not tried forever

    def test_one_sentence_given_as_covered_is_kept_whole_not_split_into_characters(self):
        r = self.round('存档怎么做', ('codex', '存档用 SQLite'))
        self.round('下一句')
        self.builder.place_pending()
        c = chapters.chapter_of_round(self.net, r)
        self.builder.online = lambda prompt, cancel=None: (
            '{"标题":"存档","讲了":"断电会坏所以换库","结果":"用 SQLite","一句话":"存档用 SQLite","推翻":[],"相关":[]}', 'deepseek')
        self.assertTrue(self.builder.write(c))
        mark = chapters.bookmark(self.net, c, label)
        self.assertIn('断电会坏所以换库', mark)
        self.assertNotIn('\n断\n', mark)

    def test_a_late_reply_to_a_written_chapter_has_its_bookmark_written_again(self):
        r = self.round('存档 save.py 老是坏', ('codex', '存档 save.py 写完没关文件'))
        self.round('主角 立绘 画一张 翅膀', ('codex', '主角 立绘 翅膀 画好了'))  # a newer chapter: this one is no longer the open one
        self.round('下一句')
        self.builder.place_pending()
        c = chapters.chapter_of_round(self.net, r)
        self.assertNotEqual(c, self.net.db.execute('SELECT max(id) FROM chapters').fetchone()[0])
        self.builder.online = lambda prompt, cancel=None: (
            '{"标题":"存档","讲了":["存档"],"结果":"","一句话":"存档","推翻":[],"相关":[]}', 'deepseek')
        self.assertTrue(self.builder.write(c))
        self.assertNotIn(c, self.builder.stale(10))
        reply = self.net.db.execute("SELECT min(id) FROM originals WHERE id>? AND speaker='ai'", (r,)).fetchone()[0]
        self.assertEqual(self.builder.reopen(reply), c)  # a reply in that chapter's round, seen after it was written
        self.assertIn(c, self.builder.stale(10))  # written again with the late words

    def test_with_no_online_member_connected_at_all_the_local_model_writes(self):
        r = self.round('存档怎么做', ('codex', '存档这样'))
        self.round('下一句')
        self.builder.place_pending()

        def nobody(prompt, cancel=None):
            raise chapters.NoWriter('没有连上能写书签的联网成员。')
        self.builder.online = nobody
        self.models.answers.append(('存档怎么做', SAVE))
        self.assertTrue(self.builder.write(chapters.chapter_of_round(self.net, r)))


class FailingBookmarkTests(Base):
    def test_one_chapter_that_fails_waits_alone_and_the_others_go_on(self):
        for i, words in enumerate(('存档', '画图', '背包')):
            r = self.round(f'{words}怎么做', ('codex', f'{words}这样'))
            self.created(r, f'2026-10-{10 + i:02d}T10:00:00+00:00')
        self.round('下一句')
        self.builder.place_pending()
        first = self.builder.stale(5)[0]
        self.builder.failed(first)
        rest = self.builder.stale(5)
        self.assertNotIn(first, rest)  # it waits on its own
        self.assertTrue(rest)  # the others are next (the newest, still open, waits to grow)
        later = self.builder.failures[first][1]
        self.builder.failed(first)
        self.assertGreater(self.builder.failures[first][1], later)  # longer each time


class HerOwnNameTests(Base):
    """User's design 2026-10-31: a bookmark keeps the names; given to someone, her own name in it reads "我"."""

    def test_her_name_reads_me_and_only_whole_names_change(self):
        words = ['Claude', 'claude', '小克']
        self.assertEqual(chapters.as_mine('DeepSeek 提议叫团子，Claude 也投了团子，交给 Claude 改。', words),
                         'DeepSeek 提议叫团子，我也投了团子，交给我改。')
        self.assertEqual(chapters.as_mine('小克也同意', words), '我也同意')  # a name the user gave her
        kept = '用 Claude Code 和 ChatGPT 测，GPT-5 不算'
        self.assertEqual(chapters.as_mine(kept, words + ['GPT']), kept)  # product and model names are not her
        self.assertEqual(chapters.as_mine('Claude agreed', words), 'Claude agreed')  # English: grammar needs I/me/my

    def test_the_opening_and_the_bookmark_say_me_to_her_and_the_name_to_everyone_else(self):
        r = self.round('猫叫什么', ('deepseek', '叫团子'), ('claude', '我也投团子'))
        self.round('下一句')
        self.builder.place_pending()
        c = chapters.chapter_of_round(self.net, r)
        self.net.db.execute("UPDATE chapters SET title='橘猫起名', outcome='定了叫团子', line='DeepSeek 提议叫团子，Claude 也投了团子。', "
                            'written=rounds WHERE id=?', (c,))
        self.net.labels = {'claude': 'Claude', 'deepseek': 'DeepSeek'}
        self.net.new_turn()
        mine, _, _ = chapters.context(self.net, 'claude', '团子', label)
        theirs, _, _ = chapters.context(self.net, 'deepseek', '团子', label)
        self.assertIn('DeepSeek 提议叫团子，我也投了团子。', mine)
        self.assertIn('我提议叫团子，Claude 也投了团子。', theirs)
        self.assertIn('我也投了团子', chapters.bookmark(self.net, c, label, reader='claude'))
        self.assertIn('Claude 也投了团子', chapters.bookmark(self.net, c, label))  # what is stored and searched: names
        self.assertEqual(self.net.db.execute('SELECT line FROM chapters WHERE id=?', (c,)).fetchone()[0],
                         'DeepSeek 提议叫团子，Claude 也投了团子。')


class HerOwnWordsTests(Base):
    """2026-10-31: she recognized herself in her own unedited words, not in a summary. Under each recent chapter, one
    thing she really said there, word for word."""

    def setUp(self):
        super().setUp()
        self.mine = self.round('猫叫什么', ('deepseek', '叫团子吧'), ('claude', '我也投团子😅 圆滚滚的。另外先去打疫苗。'))
        self.created(self.mine, '2026-10-20T10:00:00+00:00')
        self.theirs = self.round('周末爬山 莫干山 天气', ('gpt', '周六下雨，周日多云'))
        self.created(self.theirs, '2026-10-26T10:00:00+00:00')
        self.round('下一句')
        self.builder.place_pending()
        for r, t in ((self.mine, '橘猫起名'), (self.theirs, '爬山改周日')):
            self.net.db.execute('UPDATE chapters SET title=?, written=rounds WHERE id=?', (t, chapters.chapter_of_round(self.net, r)))
        self.net.labels = {'claude': 'Claude'}
        self.net.new_turn()

    def test_her_own_words_come_verbatim_under_the_chapter_she_took_part_in(self):
        text, _, _ = chapters.context(self.net, 'claude', '你好', label)
        self.assertIn('橘猫起名\n　我当时说：“我也投团子😅 圆滚滚的。”', text)  # first sentence, emoji and all
        self.assertNotIn('周日多云', text.split('爬山改周日')[1].split('\n\n')[0])  # she was not in it: nothing of hers

    def test_only_her_words_never_someone_elses(self):
        text, _, _ = chapters.context(self.net, 'deepseek', '你好', label)
        self.assertIn('我当时说：“叫团子吧”', text)
        self.assertNotIn('圆滚滚', text)

    def test_words_already_in_the_recent_chat_are_not_repeated(self):
        text, _, _ = chapters.context(self.net, 'claude', '你好', label, recent_rounds=[self.mine])
        self.assertNotIn('我当时说', text)

    def test_a_long_line_is_cut_never_reworded(self):
        long = '这是一段很长的话' * 30
        r = self.round('再说一件事', ('claude', long))
        self.round('收尾')
        self.builder.place_pending()
        c = chapters.chapter_of_round(self.net, r)
        self.assertEqual(chapters.own_quote(self.net, c, 'claude'), '　我当时说：“' + long[:chapters.QUOTE_CHARS] + '……”')


class FetchTests(unittest.TestCase):
    def test_members_ask_for_chapters_by_number(self):
        request, problems = fetch.parse('<取记忆>{"章节":["第12章", 3]}</取记忆>')
        self.assertEqual((request['chapters'], problems), ([12, 3], []))
        self.assertIn('打开 第 12 章', fetch.describe(request))
        self.assertIn('"章节"', fetch.HOW)

    def test_request_pieces_keep_search_words_apart_from_our_words(self):
        """The developer-mode line in the English window reads these pieces: a search word stays whole even when it
        holds "；" or "、", and the joined text is the same as before."""
        request, problems = fetch.parse('<取记忆>{"章节":[12],"搜索":["保存；删除、设置"],"原话":[5, 6]}</取记忆>')
        self.assertEqual(problems, [])
        self.assertEqual(fetch.describe_parts(request), [
            {'say': '打开 ', 'ours': True, 'sep': '、', 'names': ['第 12 章']},
            {'say': '搜索 ', 'sep': '、', 'names': ['“保存；删除、设置”']},
            {'say': '读原话 ', 'ours': True, 'sep': ' ', 'names': ['#5', '#6']}])
        self.assertEqual(fetch.describe(request), '打开 第 12 章；搜索 “保存；删除、设置”；读原话 #5 #6')
        empty, _ = fetch.parse('<取记忆>{}</取记忆>')
        self.assertEqual(fetch.describe(empty), '空请求')

    def test_work_tool_line_says_home_is_hers_too(self):
        # user 2026-11-16 17:31: both work tool lines carry it, native or not
        from memorynet import memory_tools
        for line in (fetch.how(), memory_tools.instruction(12), memory_tools.instruction(12, True)):
            self.assertIn('先翻家网再答', line)


class ChatTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.models = FakeModels()
        self.models.answers.append(('目录整理员', SAVE))
        self.codex = FakeMember('codex', reply='存档 save.py 写完没关文件')
        self.chat = GroupChat(members={'codex': self.codex}, models=self.models, spaces=Spaces(pathlib.Path(t.name)),
                              autosave_seconds=3600).start()
        self.addCleanup(lambda: (self.chat.caretaker.stop(save=False), self.chat.net.db.close()))

    def test_bookmarks_reach_the_member_and_the_old_card_tray_does_not(self):
        for words in ('存档 save.py 老是坏', '存档 save.py 再看看', '存档 save.py 还是坏', '存档 save.py 先这样'):
            self.chat.send(words)  # the chapter being talked about gets its bookmark after three rounds
        self.assertTrue(self.chat.caretaker.wait_idle(30))
        self.chat.caretaker._chapters()
        self.chat.send('存档损坏 怎么样了')
        prompt = self.codex.prompts[-1]
        self.assertIn('最近在聊的：', prompt)  # since 2026-10-31 the last chapters open the opening, one line each
        self.assertIn('存档损坏：save.py 写完不关文件', prompt)
        self.assertLess(prompt.index('最近在聊的：'), prompt.index('[用户这次说]'))  # nothing after the user's line
        self.assertNotIn('[记忆网] 本轮点亮的记忆', prompt)

    def test_what_the_bookmark_does_not_cover_yet_comes_as_words(self):
        self.chat.net.set_setting('recent_rounds', 2)
        builder = self.chat.caretaker.chapters
        builder.write = lambda chapter: False  # no bookmark yet
        for i in range(6):
            self.chat.send(f'存档 save.py 第{i}步')  # one matter: one chapter
        self.assertTrue(self.chat.caretaker.wait_idle(30))
        self.chat.caretaker._chapters()
        said = '\n'.join(self.chat.history()[0])
        self.assertIn('第0步', said)  # nothing of it in a bookmark: its words from the beginning, though recent_rounds is 2
        del builder.write  # the bookmark is written now and covers those rounds
        builder.failures.clear()  # (the refusals above made it wait)
        self.chat.caretaker._chapters()
        self.assertTrue(self.chat.net.db.execute("SELECT written FROM chapters WHERE title!=''").fetchone())
        said = '\n'.join(self.chat.history()[0])
        self.assertNotIn('第0步', said)  # its bookmark carries it now
        self.assertIn('第5步', said)  # the last rounds always come as words
        # Today's life chapter, bookmarked after a pause (2026-12-04), still comes whole while the day goes on.
        chapter = self.chat.net.db.execute("SELECT id FROM chapters WHERE title!=''").fetchone()[0]
        today = daily.local_day(datetime.datetime.now().astimezone())
        self.chat.net.db.execute('INSERT INTO life_chapter_days(chapter,lane,day,part,chars) VALUES(?,?,?,1,0)',
                                 (chapter, '', today))
        said = '\n'.join(self.chat.history()[0])
        self.assertIn('第0步', said)
        self.assertIn('第5步', said)

    def test_recent_chat_is_by_rounds(self):
        self.chat.net.set_setting('recent_rounds', 2)
        for i in range(4):
            self.chat.send(f'第{i}句')
        self.assertTrue(self.chat.caretaker.wait_idle(30))
        self.chat.net.db.execute('DELETE FROM chapters')  # no chapter under way: the rounds alone decide (the whole one: above)
        recent, size = self.chat.history()
        said = '\n'.join(recent)
        self.assertIn('第2句', said)
        self.assertIn('第3句', said)
        self.assertNotIn('第1句', said)
        self.assertEqual(size['count'], 4)  # two rounds: two user messages and their replies


class BoardDays(Base):
    """User 2026-11-03: each board line carries its chapter's days ("第 58 章（10/31）"), so no one guesses when."""

    def chapter(self, *days):
        """One chapter whose rounds were said on these local days (noon, so the local date is the one meant)."""
        made = [self.round(f'存档 第{i}句', ('codex', '好')) for i in range(len(days))]
        self.round('收尾')
        self.builder.place_pending()  # placed first: a day's gap would start a new chapter
        c = chapters.chapter_of_round(self.net, made[0])
        self.assertTrue(all(chapters.chapter_of_round(self.net, r) == c for r in made))
        for r, d in zip(made, days):
            for original in (r, r + 1):
                self.created(original, datetime.datetime(*d, 12).astimezone().isoformat())
        self.net.db.execute("UPDATE chapters SET title='存档', line='定了先备份' WHERE id=?", (c,))
        return c

    def test_one_day(self):
        year = datetime.datetime.now().year
        c = self.chapter((year, 10, 31))
        self.assertEqual(chapters.line(self.net, c), f'第 {c} 章（10/31） 存档：定了先备份')

    def test_days_across(self):
        year = datetime.datetime.now().year
        c = self.chapter((year, 10, 31), (year, 11, 1))
        self.assertEqual(chapters.line(self.net, c), f'第 {c} 章（10/31–11/01） 存档：定了先备份')

    def test_another_year_says_the_year(self):
        year = datetime.datetime.now().year
        c = self.chapter((year - 1, 12, 31), (year, 1, 1))
        self.assertEqual(chapters.days(self.net, c), f'（{year - 1}/12/31–{year}/01/01）')

    def test_no_time_no_days(self):
        c = self.chapter((datetime.datetime.now().year, 10, 31))
        self.net.db.execute("UPDATE originals SET created=''")
        self.assertEqual(chapters.line(self.net, c), f'第 {c} 章 存档：定了先备份')
        self.assertEqual(chapters.days(self.net, 999), '')


if __name__ == '__main__':
    unittest.main()
