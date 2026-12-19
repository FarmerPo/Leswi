import datetime
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import MemoryNet, chapters, portable
from memorynet.groupchat import GroupChat
from test_caretaker import FakeModels
from test_settings_stats import Echo

SECRET = '只有我知道的暗号-9c2e'


class PortableTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        self.net = MemoryNet(self.root / 'here')
        self.addCleanup(lambda: self.net.db.close())
        self.net.new_turn()
        self.ids = [self.net.record('user', f'{SECRET} 第{i}句') for i in range(300)]  # more than one segment
        self.note = chapters.add_note(self.net, 'claude', '存档前先备份', SECRET, self.ids[0])  # her own note (no cards since 2026-10-31)
        self.net.set_setting('recent_count', 17)
        self.file = self.root / 'me.mnx'

    def test_round_trip_to_another_folder_keeps_everything(self):
        counts = portable.export(self.net, self.file, '正确的口令123')
        self.assertEqual(counts, {'originals': 300, 'nodes': 0})  # 'nodes' counts chapters now
        self.assertNotIn(SECRET.encode('utf-8'), self.file.read_bytes())
        portable.install(self.file, '正确的口令123', self.root / 'there', self.net.protector)
        there = MemoryNet(self.root / 'there')
        self.addCleanup(there.db.close)
        self.assertEqual(there.care_original_text(self.ids[299]), f'{SECRET} 第299句')
        self.assertEqual(there.db.execute('SELECT body FROM self_notes WHERE id=?', (self.note,)).fetchone()[0], SECRET)
        self.assertEqual(there.setting('recent_count'), 17)
        # On arrival everything is plain, like the rest of the user's data since 2026-10-29 (protect.py); only the
        # export file itself is locked (checked above).
        self.assertTrue(list((self.root / 'there' / 'originals').glob('seg-*.mnp')))

    def test_her_page_and_notes_kept_across_spaces_travel_with_one_space_exported(self):
        from memorynet import own
        own.bind(self.net, self.root, False, 'here')
        chapters.take_identity(self.net, 'claude', '<我是谁>跟着我走的那一页</我是谁>')
        chapters.add_note(self.net, 'claude', '换了空间也记得', '写在共用的那一份里')
        portable.export(self.net, self.file, '正确的口令123')
        portable.install(self.file, '正确的口令123', self.root / 'there', self.net.protector)
        there = MemoryNet(self.root / 'there')
        self.addCleanup(there.db.close)
        self.assertEqual(chapters.identity(there, 'claude'), '跟着我走的那一页')
        self.assertIn('换了空间也记得', [r['title'] for r in chapters.own_notes(there, 'claude', 5)])

    def test_wrong_short_or_tampered_is_refused(self):
        portable.export(self.net, self.file, '正确的口令123')
        with self.assertRaisesRegex(ValueError, '口令不对'):
            portable.read(self.file, '错误的口令456')
        with self.assertRaisesRegex(ValueError, '至少'):
            portable.export(self.net, self.root / 'x.mnx', 'short')
        data = bytearray(self.file.read_bytes())
        data[-5] ^= 0xFF
        self.file.write_bytes(bytes(data))
        with self.assertRaisesRegex(ValueError, '口令不对，或者文件已损坏'):
            portable.read(self.file, '正确的口令123')

    def test_never_unpacks_over_existing_memory(self):
        portable.export(self.net, self.file, '正确的口令123')
        with self.assertRaises(FileExistsError):
            portable.install(self.file, '正确的口令123', self.root / 'here', self.net.protector)


class Base(unittest.TestCase):
    def make(self, member):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        chat = GroupChat(pathlib.Path(t.name) / 'c', members={'codex': member}, models=FakeModels(), autosave_seconds=3600,
                         lit_score=0.35, warm_score=0.25, original_score=0.2).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        return chat


class FirstTimeRightTests(Base):
    def test_an_old_remark_reaches_the_round_without_fetching(self):
        member = Echo()
        chat = self.make(member)
        old = chat.net.record('user', '存档前一定要先备份，上次存档坏了我丢了三天进度')
        for i in range(12):
            chat.net.record('user', f'闲聊{i}：今天整理美术素材')
        chat.caretaker.maintain()
        self.assertTrue(chat.caretaker.wait_idle(30))
        chat.send('上次存档坏了丢了几天进度')
        prompt = member.prompts[-1]
        self.assertIn('可能相关的旧原话', prompt.opening)  # version 0.2: part of where we are
        # Old originals carry their own local timestamp too (2026-11-03). Keep the full original assertion.
        created = chat.net.db.execute('SELECT created FROM originals WHERE id=?', (old,)).fetchone()[0]
        stamp = datetime.datetime.fromisoformat(created).astimezone().strftime('%H:%M')
        self.assertIn(f'原话 #{old}（用户，{stamp}）：存档前一定要先备份，上次存档坏了我丢了三天进度', prompt)
        # nothing fetched came after the user's words (version 0.2: the tools list follows them, after a blank line)
        self.assertNotIn('<取记忆>', member.prompts[-1].split('[用户这次说]')[1].split('\n\n[')[0])

    def test_an_old_remark_comes_with_what_was_said_just_before_and_after(self):
        # found 2026-10-28: GPT got "原来gpt会开黄腔啊" without her own typo just before it, which was the whole reason
        member = Echo()
        chat = self.make(member)
        typo = chat.net.record('ai', '救命，我把「记忆网」写成了「色情网」', member='codex')
        laugh = chat.net.record('user', '原来你会开黄腔啊 嘿嘿嘿')
        after = chat.net.record('ai', '别人开黄腔靠铺垫，我靠打错项目名', member='codex')
        for i in range(12):
            chat.net.record('user', f'闲聊{i}：今天整理美术素材')
        user_id = chat.net.record('user', '知道为什么我叫你小黄腔不')
        chat.caretaker.turn_originals[user_id] = [(laugh, 0.8)]
        block = chat.old_originals(user_id)
        self.assertLess(block.index(f'#{typo}'), block.index(f'#{laugh}'))
        self.assertIn('色情网', block)
        self.assertIn(f'#{after}', block)
        self.assertNotIn('闲聊11', block)  # the recent chat is given anyway

    def test_remarks_already_in_recent_chat_are_not_repeated(self):
        member = Echo()
        chat = self.make(member)
        recent = chat.net.record('user', '存档前一定要先备份')
        chat.caretaker.maintain()
        self.assertTrue(chat.caretaker.wait_idle(30))
        chat.send('存档要先备份吗')
        self.assertNotIn(recent, [i for i, _ in chat.caretaker.turn_originals[recent + 1]])

    def test_lit_chapters_lead_to_the_words_as_they_were_said(self):
        # New architecture (2026-10-31): a lit bookmark, and opening it gives the source words themselves.
        member = Echo()
        chat = self.make(member)
        src = chat.net.record('user', '我上次丢了三天进度，所以存档前一定先备份')
        chapter = bookmarked(chat.net, src, '存档前先备份')
        chat.send('存档前先备份')
        self.assertIn(f'第 {chapter} 章', member.prompts[-1])
        self.assertIn(f'用户（原话 #{src}）：我上次丢了三天进度', chapters.open_chapters(chat.net, 'codex', [chapter], chat.label))


def bookmarked(net, rnd, title):
    """A chapter of one round with a written bookmark, as the caretaker would leave it."""
    chapter = net.db.execute("INSERT INTO chapters(title, first_round, last_round, rounds, written, created, updated) "
                             "VALUES(?,?,?,1,1,'','')", (title, rnd, rnd)).lastrowid
    net.db.execute('INSERT INTO chapter_rounds VALUES(?,?)', (chapter, rnd))
    net.db.execute('INSERT INTO chapter_index(rowid, words) VALUES(?,?)', (chapter, chapters.index_text(title)))
    return chapter


class ResumeTests(Base):
    def test_resume_tells_what_is_lit(self):
        # The group board went 2026-11-06 (user decision): resume no longer lists open board items.
        chat = self.make(Echo())
        src = chat.net.record('user', '下一步做存档')
        chapter = bookmarked(chat.net, src, '存档前先备份')
        chat.send('存档前先备份')
        r = chat.resume()
        self.assertIn((chapter, '存档前先备份'), r['lit'])  # what was talked about: chapters, since 2026-10-31
        self.assertEqual(r['tasks'], [])
        self.assertTrue(r['last'])

    def test_a_reopened_container_inherits_the_lighting(self):
        chat = self.make(Echo())
        src = chat.net.record('user', 'x')
        chapter = bookmarked(chat.net, src, '存档前先备份')
        chat.send('存档前先备份')
        chat.net.save()
        again = MemoryNet(chat.net.folder)
        self.addCleanup(again.db.close)
        again.new_turn()
        _, shown, _ = chapters.context(again, 'gpt', '', chat.label)
        self.assertIn(chapter, shown)  # still in use after reopening


if __name__ == '__main__':
    unittest.main()
