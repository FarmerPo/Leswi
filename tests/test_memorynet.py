"""The container: the words on disk at once, old containers converted, every original checked by its hash, reads by
quota, no call that hands out everything. Since 2026-10-31 there are no cards in it (user: "以前的那个卡片这个功能完全
删除，不留任何卡片在系统里"); the card tests are in tests/retired/test_memorynet_cards.py."""
import json
import pathlib
import random
import statistics
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from memorynet import MemoryNet, QuotaExceeded, chapters
from memorynet.textindex import index_text, tokens

SECRET = '只有我和大肥鱼知道的暗号-7f3a'


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name) / 'container'
        self.net = MemoryNet(self.root)
        self.addCleanup(self.net.db.close)
        self.net.new_turn()

    def said(self, text, speaker='user'):
        return self.net.record(speaker, text, member='' if speaker == 'user' else 'claude')


class TextIndexTests(unittest.TestCase):
    def test_chinese_is_split_so_short_words_match_long_phrases(self):
        self.assertIn('存档', tokens('存档系统容易丢数据'))
        self.assertEqual(tokens('Godot 存档'), ['godot', '存档'])


def add_old_cards(net, src):
    """The old card net as a container from before 2026-10-31 had it: a note of hers, a caretaker draft for her,
    a pinned standing agreement and an ordinary card."""
    net.db.execute('CREATE TABLE nodes(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL, '
                   'trust TEXT NOT NULL, status TEXT NOT NULL, members TEXT NOT NULL, weight REAL NOT NULL, scenes TEXT NOT NULL, '
                   'pinned INTEGER NOT NULL, sources TEXT NOT NULL, created_turn INTEGER NOT NULL, updated_turn INTEGER NOT NULL, '
                   "self_author TEXT NOT NULL DEFAULT '')")
    net.db.execute('CREATE TABLE edges(src INTEGER, dst INTEGER, kind TEXT)')
    rows = [('self', '我查得太快', '没看完日志就下结论', 'claude', '', 0, 'member'),
            ('self', '用户认可了Claude', '用户说：很好', 'claude', '', 0, 'draft'),
            ('constraint', '改存档前先备份', '', '', 'always', 1, ''),
            ('decision', '存档用 SQLite', '', '', '', 0, '')]
    for kind, title, body, member, scenes, pinned, author in rows:
        net.db.execute("INSERT INTO nodes(kind,title,body,trust,status,members,weight,scenes,pinned,sources,created_turn,"
                       "updated_turn,self_author) VALUES(?,?,?,'ai','active',?,0.5,?,?,?,0,0,?)",
                       (kind, title, body, member, scenes, pinned, json.dumps([src]), author))


class ContainerTests(Base):
    def test_every_change_is_on_disk_at_once_in_a_plain_file(self):
        # User decision 2026-10-29: no encryption of the net for now; every change written as it happens.
        src = self.said(SECRET)
        again = MemoryNet(self.root, read_only=True)  # no save in between: what another reader sees is on disk
        self.addCleanup(again.db.close)
        self.assertEqual(again.read_original('claude', [src])[0]['text'], SECRET)
        self.assertTrue((self.root / 'net.db').read_bytes().startswith(b'SQLite format'))
        segments = b''.join(p.read_bytes() for p in (self.root / 'originals').glob('*.mnp'))
        self.assertIn(SECRET.encode('utf-8'), segments)  # the originals are plain too (protect.py)

    def make_old_box(self, folder):
        """A net as Leswi kept it before 2026-10-29: one encrypted box, net.mnc, with the old cards in it."""
        net = MemoryNet(folder)
        src = net.record('user', '旧容器里的话')
        add_old_cards(net, src)
        net.save()
        data = net.db.serialize()
        net.db.close()
        for name in ('net.db', 'net.db-wal', 'net.db-shm'):
            if (folder / name).exists():
                (folder / name).unlink()
        from memorynet.protect import default_protector
        (folder / 'net.mnc').write_bytes(default_protector().seal(data))  # sealed to the Windows account, as it was

    def test_an_old_encrypted_box_is_converted_once_and_kept_and_its_cards_retired(self):
        folder = self.root.parent / 'old'
        self.make_old_box(folder)
        box = (folder / 'net.mnc').read_bytes()
        net = MemoryNet(folder)
        self.addCleanup(net.db.close)
        self.assertTrue((folder / 'net.db').exists())
        # The box is left untouched: the backup, and what an older version opens if the user goes back to one.
        self.assertEqual((folder / 'net.mnc').read_bytes(), box)
        self.assertEqual(net.care_original_text(1), '旧容器里的话')
        tables = {r[0] for r in net.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertFalse(tables & set(chapters.CARD_TABLES))  # no card left (user decision 2026-10-31)
        # her own note and the user's standing agreement are carried over; the caretaker's draft and the card are not
        self.assertEqual([tuple(r) for r in net.db.execute('SELECT member, title, body FROM self_notes')],
                         [('claude', '我查得太快', '没看完日志就下结论')])
        self.assertEqual(chapters.standing(net)[0], ['改存档前先备份'])
        net.db.close()
        again = MemoryNet(folder)  # converted once: the file is used from now on, the box is not read again
        self.addCleanup(again.db.close)
        self.assertEqual(again.db.execute('SELECT count(*) FROM self_notes').fetchone()[0], 1)  # not copied twice
        self.assertEqual((folder / 'net.mnc').read_bytes(), box)

    def test_a_damaged_old_box_changes_nothing(self):
        folder = self.root.parent / 'old'
        self.make_old_box(folder)
        box = folder / 'net.mnc'
        box.write_bytes(box.read_bytes()[:-20] + b'x' * 20)
        before = box.read_bytes()
        with self.assertRaises((PermissionError, ValueError)):
            MemoryNet(folder)
        self.assertEqual(box.read_bytes(), before)
        self.assertFalse((folder / 'net.db').exists())

    def test_cards_in_a_plain_container_are_retired_when_it_opens(self):
        src = self.said('旧话')
        add_old_cards(self.net, src)
        self.net.db.close()
        again = MemoryNet(self.root)
        self.addCleanup(again.db.close)
        tables = {r[0] for r in again.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn('nodes', tables)
        self.assertEqual(again.db.execute('SELECT count(*) FROM self_notes').fetchone()[0], 1)

    def test_close_shuts_the_database_only_under_the_lock_and_twice_is_harmless(self):
        # Found 2026-11-12: closing the connection under a query another thread was running took the whole process
        # down (access violation, no output). close() waits for the lock; a second close changes nothing.
        net, held = self.net, []

        class Watched:  # the real connection, telling whether its closer holds the net's lock
            def __init__(self, db):
                self.db = db

            def __getattr__(self, name):
                return getattr(self.db, name)

            def __enter__(self):
                return self.db.__enter__()

            def __exit__(self, *exc):
                return self.db.__exit__(*exc)

            def close(self):
                free = []

                def try_lock():  # from another thread: the lock is free unless the closer holds it
                    free.append(net.lock.acquire(blocking=False))
                    if free[0]:
                        net.lock.release()
                probe = threading.Thread(target=try_lock)
                probe.start()
                probe.join()
                held.append(not free[0])
                self.db.close()

        self.said('关之前说的话')
        net.db = Watched(net.db)
        net.close()
        self.assertEqual(held, [True], '数据库在没拿锁时被关掉了')
        self.assertTrue(net.closed)
        net.close()
        self.assertEqual(held, [True])  # the second close did not touch the connection again

    def test_originals_live_in_segments_outside_the_index(self):
        ids = [self.said(f'第 {i} 句') for i in range(600)]
        self.net.save()
        self.assertGreaterEqual(len(list((self.root / 'originals').glob('seg-*.mnp'))), 3)
        again = MemoryNet(self.root, read_quota=10, read_only=True)
        self.addCleanup(again.db.close)
        self.assertEqual([r['text'] for r in again.read_original('gpt', [ids[0], ids[300], ids[599]])],
                         ['第 0 句', '第 300 句', '第 599 句'])

    def test_changed_original_is_detected_by_its_hash(self):
        src = self.said('原始说法')
        self.net.db.execute('UPDATE originals SET hash=? WHERE id=?', ('0' * 64, src))
        with self.assertRaisesRegex(RuntimeError, '哈希不符'):
            self.net.read_original('gpt', [src])


class StandingTests(Base):
    def test_the_user_writes_the_agreements_and_every_member_gets_them_bounded(self):
        chapters.set_standing(self.net, ['  改存档前先备份 ', '', '回复用中文'])
        self.assertEqual(chapters.standing(self.net)[0], ['改存档前先备份', '回复用中文'])
        self.assertIn('我们约好的：\n改存档前先备份\n回复用中文', chapters.memory(self.net, 'codex', '', str).text)
        chapters.set_standing(self.net, ['字' * 400] * 6)
        lines, over = chapters.standing(self.net)
        self.assertEqual((len(lines), over), (4, 2))  # 2000 characters at most; what did not fit is counted


class ConstraintTests(Base):
    def test_original_reads_have_a_per_turn_quota_and_are_logged(self):
        self.net.set_setting('fetch_originals', 4)  # the quota is the user's setting (default widened 2026-10-31)
        ids = [self.said(f'原话{i}') for i in range(6)]
        self.net.read_original('claude', ids[:4])
        with self.assertRaises(QuotaExceeded):
            self.net.read_original('claude', ids[4:5])
        self.net.read_original('gpt', ids[4:5])  # each member has its own quota
        self.net.new_turn()
        self.net.read_original('claude', ids[4:6])
        actions = [(r['actor'], r['action']) for r in self.net.access_log()]
        self.assertIn(('claude', 'read_refused'), actions)

    def test_there_is_no_call_that_hands_out_the_whole_history(self):
        public = {n for n in dir(self.net) if not n.startswith('_')}
        for banned in ('dump', 'export', 'all_nodes', 'list_nodes', 'history', 'list_originals'):
            self.assertNotIn(banned, public)
        self.assertFalse(any(isinstance(getattr(self.net, n), (str, pathlib.Path)) and 'mnc' in str(getattr(self.net, n)) for n in public))


class SpeedTests(unittest.TestCase):
    """What a member gets each round must not slow down as the record grows (user: speed must never regress)."""
    WORDS = ['存档', '战斗', '地图', '角色', '技能', '背包', '任务', '对话', '音效', '美术', '关卡', '商店', '敌人', '剧情', '动画', '网络']

    def build(self, root, rounds):
        net = MemoryNet(root)
        net.new_turn()
        rng = random.Random(7)
        with net.lock:
            for i in range(0, rounds, 6):  # a chapter every six rounds, with a written bookmark
                first = net.record('user', f'原话 {i} ' + rng.choice(self.WORDS))
                a, b = rng.sample(self.WORDS, 2)
                c = net.db.execute("INSERT INTO chapters(title, covers, outcome, first_round, last_round, rounds, written, created, updated) "
                                   "VALUES(?,?,?,?,?,1,1,'','')", (f'{a}{b}问题{i}', '[]', f'定了{a}', first, first)).lastrowid
                net.db.execute('INSERT INTO chapter_rounds VALUES(?,?)', (c, first))
                net.db.execute('INSERT INTO chapter_index(rowid, words) VALUES(?,?)', (c, index_text(f'{a}{b}问题 定了{a}')))
        return net

    def measure(self, net, rounds=40):
        rng = random.Random(1)
        times = []
        for i in range(rounds):
            if i % 4 == 0:
                net.new_turn()
            started = time.perf_counter()
            chapters.memory(net, rng.choice(['gpt', 'claude', 'codex']), rng.choice(self.WORDS) + rng.choice(self.WORDS) + '怎么处理', str)
            times.append((time.perf_counter() - started) * 1000)
        return statistics.median(times)

    def test_each_round_stays_fast_when_the_record_grows_tenfold(self):
        with tempfile.TemporaryDirectory() as t:
            results = []
            for name, size in (('s', 2000), ('l', 20000)):
                net = self.build(pathlib.Path(t) / name, size)
                results.append(self.measure(net))
                net.db.close()
        small, large = results
        print(f'\n  memory per round, median: 2k rounds {small:.1f} ms, 20k rounds {large:.1f} ms')
        self.assertLess(large, 30)
        self.assertLess(large, small * 3 + 2)  # ten times the record must not cost anywhere near ten times


class PowerCutTests(unittest.TestCase):
    def test_messages_survive_a_sudden_power_cut(self):
        with tempfile.TemporaryDirectory() as t:
            folder = pathlib.Path(t) / 'c'
            net = MemoryNet(folder)
            net.record('user', '第一句')
            net.save()  # the last regular save
            started = time.perf_counter()
            for i in range(300):  # crosses into a second segment
                net.record('user' if i % 2 else 'ai', f'断电前的第{i}句', member='' if i % 2 else 'codex')
            per_message_ms = (time.perf_counter() - started) * 1000 / 300
            net.db.close()  # power cut: no save since the first message
            again = MemoryNet(folder)
            # Since 2026-10-29 the index is on disk as it is written too (net.db): nothing needs recovering.
            self.assertEqual(again.recovered, 0)
            self.assertEqual(again.db.execute('SELECT count(*) FROM originals').fetchone()[0], 301)
            self.assertEqual(again.care_original_text(301), '断电前的第299句')
            self.assertEqual(again.read_original('codex', [2])[0]['member'], 'codex')  # hash checks out
            self.assertEqual(again.record('user', '恢复后的新话'), 302)
            again.db.close()
            last = MemoryNet(folder)
            self.assertEqual((last.recovered, last.db.execute('SELECT count(*) FROM originals').fetchone()[0]), (0, 302))
            last.db.close()
            self.assertLess(per_message_ms, 50)
            print(f'\n  writing each message at once: {per_message_ms:.1f} ms per message')


if __name__ == '__main__':
    unittest.main()
