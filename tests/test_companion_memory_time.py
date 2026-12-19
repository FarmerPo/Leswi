import datetime as dt
from contextlib import closing
import json
import pathlib
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace

from memorynet import companion_recall as recall, life_experiences as experiences, own, textindex
from memorynet.net import MemoryNet
from memorynet.vendor import np
from memorynet.vectors import backfill_documents


UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 1, 12, tzinfo=UTC)


class CompanionMemoryTimeTests(unittest.TestCase):
    def store_path(self):
        return pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())) / 'old.db'

    def net(self, store):
        folder = self.enterContext(tempfile.TemporaryDirectory(dir=store.file.parent))
        net = MemoryNet(pathlib.Path(folder))
        self.addCleanup(net.close)
        net.own, net.own_space, net.own_life = store, '当前', True
        return net

    def test_legacy_db_migrates_evidence_without_reindexing_or_rating(self):
        path = self.store_path()
        with closing(sqlite3.connect(path, autocommit=True)) as db:
            db.executescript('''
                CREATE TABLE external_chats(id INTEGER PRIMARY KEY, member TEXT NOT NULL, digest TEXT NOT NULL,
                    title TEXT NOT NULL, speaker TEXT NOT NULL, user TEXT NOT NULL, turns INTEGER NOT NULL,
                    total INTEGER NOT NULL, done INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'saved',
                    UNIQUE(member, digest));
                CREATE TABLE external_line_times(chat INTEGER NOT NULL, line INTEGER NOT NULL, sent_at TEXT NOT NULL,
                    PRIMARY KEY(chat, line));
                CREATE TABLE external_memory(id INTEGER PRIMARY KEY, chat INTEGER NOT NULL, part INTEGER NOT NULL,
                    title TEXT NOT NULL, body TEXT NOT NULL, evidence TEXT NOT NULL, UNIQUE(chat, part));
                CREATE VIRTUAL TABLE external_memory_index USING fts5(words, content='');
                INSERT INTO external_chats VALUES(1,'fish','legacy','旧对话','乙','甲',5,3,3,'done');
                INSERT INTO external_line_times VALUES(1,1,'2026-01-09T00:00:00+08:00'),
                    (1,2,'2026-01-08T18:00:00Z'),(1,3,'2026-01-08T19:00:00'),(1,4,'无效时间'),(1,5,'2026-01-10T00:00:00Z');
                INSERT INTO external_memory VALUES(1,1,1,'混合时区','一只猫咪','1、2'),
                    (2,1,2,'旧时间','猫咪看书','1、2、3'),(3,1,3,'缺时间','另一个话题','4、6');
            ''')
            db.execute('INSERT INTO external_memory_index VALUES(?)', (textindex.index_text('一只猫咪'),))
        for _ in range(2):
            net = self.net(own.Store(path))
            with net.own.lock:
                rows = list(map(tuple, net.own.db.execute('SELECT evidence,occurred_at,importance FROM external_memory ORDER BY id')))
                self.assertEqual(list(map(tuple, net.own.db.execute('SELECT memory_state,review_note,pinned FROM external_memory'))),
                                 [('active', '', 0)] * 3)
                net.own.db.execute('INSERT OR IGNORE INTO imported_memory_spaces VALUES(?,?)', (1, net.own_space))
            self.assertEqual(rows, [('1、2', '2026-01-08T18:00:00+00:00', None),
                                    ('1、2、3', '2026-01-08T19:00:00+00:00', None), ('4、6', None, None)])
            self.assertIn('一只猫咪', own.life_recall(net, 'fish', '猫咪', (), now=NOW)[1])
            self.assertEqual(own.pending_import_intro(net, 'fish', NOW), ('', []))

    def test_upstream_time_formula_and_calendar_boundaries(self):
        def earlier(days):
            return (NOW - dt.timedelta(days=days)).isoformat()

        # dsh-fish-soul lib/soul-memory.js:424–431. Same basis with no reinforcement, emotion or floor.
        for days, expected in ((0, 1), (15, 0.7071067811865476), (30, 0.5), (60, 0.25), (90, 0.125), (-3, 1)):
            self.assertAlmostEqual(recall.time_weight(earlier(days), None, NOW, minimum=0), expected)
            self.assertAlmostEqual(recall.time_weight(earlier(days), 2, NOW, minimum=0), expected)
        self.assertEqual(recall.time_weight(earlier(1095), 5, NOW), 1)
        self.assertEqual(recall.time_weight(earlier(730), None, NOW), 0.1)
        self.assertEqual(recall.time_weight(None, None, NOW), 0.1)

        # dsh-fish-soul lib/soul-memory.js:31–61. Use its UTC+8 clock for these reference values.
        east = dt.timezone(dt.timedelta(hours=8))
        for days, label in ((0, '刚才'), (1, '昨天晚上'), (2, '前天晚上'), (3, '3 天前'), (7, '1 周前'),
                            (30, '1 个多月前'), (60, '2 个月前'), (364, '12 个月前'),
                            (365, '2025年12月'), (425, '2025年10月')):
            self.assertEqual(recall.relative_time(earlier(days), NOW, zone=east), label)
        self.assertEqual(recall.relative_time('2026-12-01T03:00:00Z', NOW, zone=east), '今天上午')
        self.assertEqual(recall.relative_time(None, NOW, zone=east), '时间不明')

    def seed(self, db, space, data):
        db.execute("INSERT INTO external_chats(member,digest,title,speaker,user,turns,total) VALUES('fish','one','旧聊天','乙','甲',7,7)")
        db.execute('INSERT INTO imported_memory_spaces VALUES(?,?)', (1, space))
        for i, (title, age, importance, body) in enumerate(data, 1):
            at = (NOW - dt.timedelta(days=age)).isoformat() if age is not None else None
            db.execute('INSERT INTO external_memory(id,chat,part,title,body,evidence,occurred_at,importance) VALUES(?,1,?,?,?,?,?,?)',
                       (i, i, title, body, str(i), at, importance))
            db.execute('INSERT INTO external_memory_index(rowid,words) VALUES(?,?)', (i, textindex.index_text(body)))

    def test_ranking_and_debug_share_one_path_and_explain_30_90_days(self):
        net = self.net(own.Store(self.store_path()))
        with net.own.lock:
            self.seed(net.own.db, net.own_space, [('近况', 3, None, '猫咪玩球'), ('两年前', 730, None, '猫咪玩球'),
                                   ('重要约定', 1095, 5, '猫咪玩球'), ('上周', 7, 1, '猫咪玩球'),
                                   ('两个月前', 60, 2, '猫咪玩球'), ('无日期', None, None, '猫咪玩球'),
                                   ('别的话题', 1, None, '木桥散步')])
        debug = {}
        normal = own.life_recall(net, 'fish', '猫咪', (), now=NOW)
        self.assertEqual(normal, own.life_recall(net, 'fish', '猫咪', (), now=NOW, debug=debug))
        self.assertIn('3 天前', normal[1])
        self.assertIn('原话 #1', normal[1])
        self.assertEqual([item['title'] for item in debug['imported'] if item['selected']], ['重要约定', '近况'])
        by_title = {item['title']: item for item in debug['imported']}
        self.assertEqual(by_title['两年前']['reason'], '重排第 6，只取前 2 条')
        self.assertEqual(by_title['别的话题']['reason'], '关键词对不上')
        self.assertEqual(by_title['无日期']['weight'], 0.1)
        for half, minimum, expected in ((30, .1, .25), (30, .3, .3), (90, .1, .6299605249474366),
                                         (90, .3, .6299605249474366)):
            own.life_recall(net, 'fish', '猫咪', (), now=NOW, debug=debug, half_life=half, minimum=minimum)
            by_title = {item['title']: item for item in debug['imported']}
            self.assertAlmostEqual(by_title['两个月前']['weight'], expected)
            self.assertAlmostEqual(by_title['两个月前']['score'], -by_title['两个月前']['rank'] * expected)
        self.assertEqual(own.life_recall(net, 'other', '猫咪', (), now=NOW), ('', ''))

    def test_switched_language_recall_keeps_context_and_filters_semantic_hits(self):
        store = own.Store(self.store_path())
        net = self.net(store)
        with store.lock:
            self.seed(store.db, net.own_space, [('私密历史', 1, 3, '私密旧话'), ('收藏记录', 2, 3, '小猫的蓝色项圈'),
                                               ('旧影院', 1, 3, 'What happened next at the cinema'),
                                               ('旧咖啡馆', 1, 3, 'What happened next at the cafe')])
            store.db.execute('UPDATE external_memory SET private=1 WHERE id=1')
            for ref, title in ((1, '隐藏经历'), (2, '邻居领养了小猫')):
                store.db.execute('INSERT INTO life_experiences(member,source,space,ref,day,at,title,status) '
                                 "VALUES('fish','user',?,?,'2026-12-01',?,?,'done')", (net.own_space, ref, NOW.isoformat(), title))
        vector = np.array([1, 0], dtype=np.float32)
        models = SimpleNamespace(embed=lambda texts: [vector if 'What happened' not in text else vector[::-1] for text in texts])
        for table in ('external_memory', 'life_experiences'):
            backfill_documents(store, table, models)
        prior = ('I see.', 'Were you there?', 'Tell me more.', 'The neighbor adopted the kitten.')
        for text in ('后来怎么样了？', 'What happened next?', '那后来 what happened?'):
            with self.subTest(text=text):
                self.assertIn(prior[-1], own.recall_query(text, prior))
                debug = {}
                recent, imported = own.life_recall(net, 'fish', text, prior, now=NOW, hidden={1}, debug=debug, vector=vector)
                self.assertIn('邻居领养了小猫', recent)
                self.assertIn('小猫的蓝色项圈', imported)
                self.assertNotIn('隐藏经历', recent)
                self.assertNotIn('私密旧话', imported)
                json.dumps(debug)

    def test_older_experience_with_more_hits_survives_candidate_limit(self):
        net = self.net(own.Store(self.store_path()))
        with net.own.lock:
            db = net.own.db
            for i in range(21):
                db.execute(
                    "INSERT INTO life_experiences(member,source,space,ref,day,at,title,status) "
                    "VALUES('fish','user','当前',?,'2026-12-01',?,?,'done')",
                    (i + 1, (NOW - dt.timedelta(minutes=22-i)).isoformat(),
                     '灯塔和雾港' if i == 0 else f'灯塔第{i}件事'))
            debug = {}
            matches = experiences.recent_matches(
                db, 'fish', '当前', ('灯塔', '雾港'), ('灯塔', '雾港'),
                now=NOW, days=2, hidden=(), debug=debug)
        self.assertEqual(matches[0]['title'], '灯塔和雾港')
        self.assertTrue(debug['recent'][0]['selected'])
        self.assertNotIn('未进最近', str(debug['recent']))

    def test_common_single_chars_filtered_without_losing_two_cat_hits(self):
        net = self.net(own.Store(self.store_path()))
        bodies = ('跟把猫咪装包', '跟把猫粮取回', '跟把木桥修了', '跟把柚子切开', '买橘子')
        with net.own.lock:
            db = net.own.db
            self.seed(db, net.own_space, [(body, 3, None, body) for body in bodies])
            for i, body in enumerate(bodies, 1):
                db.execute("INSERT INTO life_experiences(member,source,space,ref,day,at,title,status) "
                           "VALUES('fish','user','当前',?,'2026-11-30',?,?,'done')",
                           (i, (NOW - dt.timedelta(hours=20)).isoformat(), body))
        for word in ('跟', '把'):
            debug = {}
            self.assertEqual(own.life_recall(net, 'fish', f'最近 {word}', (), now=NOW, debug=debug), ('', ''))
            self.assertEqual(debug['recent_discarded'], [word])
            self.assertEqual(debug['import_discarded'], [word])
        recent, imported = own.life_recall(net, 'fish', '最近 猫', (), now=NOW)
        for expected in bodies[:2]:
            self.assertIn(expected, recent)
            self.assertIn(expected, imported)
        for excluded in bodies[2:]:
            self.assertNotIn(excluded, recent + imported)

    def test_user_correction_blocks_exact_and_near_rewritten_memory_for_30_days_in_its_space(self):
        store = own.Store(self.store_path())
        title = '每周三晚上去东门图书馆练习日语口语'
        restated = '每周三晚上都会去东门图书馆练习日语口语'
        words = {1: (title, NOW.isoformat()), 2: ('刚才那条存错了，请忘记。', NOW.isoformat()),
                 3: (restated, NOW.isoformat()), 4: (title, NOW.isoformat()), 5: (restated, NOW.isoformat())}

        def memory(ref, text):
            return {'原话': ref, '用户原话': words[ref][0], '事项': text, '状态': '进行中'}

        with store.lock:
            db = store.db
            experiences.remember_user(db, 'fish', '当前', '2026-12-01', [memory(1, title)], words, now=NOW)
            original = db.execute('SELECT id FROM life_experiences').fetchone()[0]
            correction = {'经历': original, '用户编号': 2, '用户原话': words[2][0], '原因': '这条存错了'}
            experiences.apply_corrections(db, 'fish', '当前', [dict(correction, 用户原话='改写的假引文')],
                                          words, {('经历', original)}, now=NOW)
            self.assertEqual(db.execute('SELECT count(*) FROM life_memory_rejections').fetchone()[0], 0)
            experiences.apply_corrections(db, 'fish', '当前', [correction], words, {('经历', original)}, now=NOW)
            self.assertEqual(experiences.recent_rejections(db, 'fish', '当前', NOW), [title])
            self.assertEqual(experiences.recent_rejections(db, 'fish', '当前', NOW, hidden={1}), [])
            later = NOW + dt.timedelta(days=29, hours=23)
            for member, space in (('fish', '当前'), ('other', '当前'), ('fish', '另一间')):
                experiences.remember_user(db, member, space, '2026-12-31', [memory(3, restated), memory(4, title)], words, now=later)
            self.assertEqual(list(map(tuple, db.execute("SELECT ref,correction FROM life_experiences WHERE member='fish' "
                                                        "AND space='当前' ORDER BY id"))), [(1, '这条存错了')])
            self.assertEqual(db.execute("SELECT count(*) FROM life_experiences WHERE member='other' OR space='另一间'").fetchone()[0], 4)
        with own.Store(store.file).lock as reopened:
            db = reopened.db
            experiences.remember_user(db, 'fish', '当前', '2026-12-31', [memory(5, restated)], words,
                                      now=NOW + dt.timedelta(days=30))
            self.assertEqual(list(map(tuple, db.execute("SELECT ref,correction FROM life_experiences WHERE member='fish' "
                                                        "AND space='当前' ORDER BY id"))), [(1, '这条存错了'), (5, '')])
