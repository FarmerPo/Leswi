"""Local-calendar chapters keep exact original membership and the previous format readable."""
import datetime
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from memorynet import chapters, life_chapters as daily
from memorynet.net import MemoryNet
from memorynet.spaces import Spaces
from memorynet.vectors import VectorIndex
from tests.test_caretaker import FakeModels
from tools.reorder_life_chapters import reorder


def local_stamp(day, hour, minute=0):
    return datetime.datetime(2026, 11, day, hour, minute).astimezone(datetime.timezone.utc).isoformat()


def record(net, day, hour, text, *, minute=0, lane='', member=''):
    with patch('memorynet.net._now', return_value=local_stamp(day, hour, minute)):
        return net.record('ai' if member else 'user', text, member=member, lane=lane)


class LifeChapterTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.net = self.open_net('one')

    def open_net(self, name):
        net = MemoryNet(self.root / name)
        self.addCleanup(net.close)
        net.calendar_chapters = True
        return net

    def builder(self, net=None):
        net = net or self.net
        return chapters.Builder(net, FakeModels(), VectorIndex(net.db, net.lock, 'chapter_vectors'))

    def test_each_original_uses_local_time_and_independent_lane(self):
        net = self.net
        before = record(net, 28, 9, '上午聊面试')
        for i in range(13):
            record(net, 28, 21, f'换话题 {i}，晚上聊电影。')
        same = record(net, 29, 2, '过午夜继续')
        early = record(net, 29, 3, '凌晨这句', minute=30)
        late = record(net, 29, 4, '过界后的回复', minute=20, member='test')
        after = record(net, 29, 4, '新天用户消息', minute=30)
        other_lane = record(net, 28, 21, '另一个对话', lane='附栏')
        self.builder().place_pending()
        first, second = chapters.chapter_of_round(net, before), chapters.chapter_of_round(net, after)
        self.assertNotEqual(first, second)
        self.assertEqual(chapters.chapter_of_round(net, same), first)
        self.assertEqual(chapters.chapter_of_round(net, early), first)
        self.assertEqual(chapters.chapter_of_round(net, late), second)
        self.assertNotIn(chapters.chapter_of_round(net, other_lane), (first, second))
        self.assertEqual(daily.details(net.db, first)['day'], '2026-11-28')
        self.assertEqual(daily.details(net.db, second)['day'], '2026-11-29')
        self.assertNotIn('过界后的回复', chapters.open_chapters(net, 'test', [first], str))
        self.assertIn('过界后的回复', chapters.open_chapters(net, 'test', [second], str))
        chapters.index_originals(net)
        hit = chapters.original_search_hits(net, '过界后的回复', 'test', 5)[0]
        self.assertEqual((hit['id'], hit['chapter']), (late, second))
        utc_plus_eight = datetime.timezone(datetime.timedelta(hours=8))
        self.assertEqual(daily.local_day('2026-11-27T20:00:00+00:00', tz=utc_plus_eight), '2026-11-28')
        self.assertEqual(daily.local_day('2026-11-27T19:59:59+00:00', tz=utc_plus_eight), '2026-11-27')
        for name in ('另一个单聊', '群聊'):
            other = self.open_net(name)
            oid = record(other, 28, 21, name + '的独有原话')
            self.builder(other).place_pending()
            self.assertIn(name + '的独有原话', chapters.open_chapters(other, 'test', [chapters.chapter_of_round(other, oid)], str))
            self.assertNotIn(name + '的独有原话', chapters.open_chapters(net, 'test', [first], str))

    def test_each_part_gets_its_own_bookmark_and_verified_references(self):
        net = self.net
        a = record(net, 29, 2, '第一段标记' + '甲' * 14950)
        b = record(net, 29, 3, '第二段标记' + '乙' * 80)
        builder = self.builder()
        self.assertEqual(builder.place_pending(), 2)
        first, second = chapters.chapter_of_round(net, a), chapters.chapter_of_round(net, b)
        self.assertEqual(tuple(net.db.execute('SELECT src,dst,kind FROM chapter_links').fetchone()), (first, second, 'part'))
        prompts = []

        def answer(prompt, _cancel):
            import json
            prompts.append(prompt.split('早前书签：')[0])
            return json.dumps({'标题': '11-29 ' + '约定和情绪细节' * 6, '讲了': ['聊了面试'],
                               '发生了什么': ['面试结束'], '情绪和关系': ['从紧张到安心'],
                               '约定': ['周末一起拍月亮'], '第一次': ['初次面试'],
                               '要记着的': [{'内容': '香菜禁忌', '原话': [a, b, 999999]}],
                               '注意事项': [{'错': '不应写入'}], '结果': '不应显示工作结果'}), 'writer'

        builder.online = answer
        self.assertTrue(builder.write(first))
        self.assertTrue(builder.write(second))
        self.assertIn('第一段标记', prompts[0])
        self.assertNotIn('第二段标记', prompts[0])
        self.assertIn('第二段标记', prompts[1])
        self.assertNotIn('第一段标记', prompts[1])
        for chapter, part, evidence, other in ((first, 1, a, b), (second, 2, b, a)):
            title = chapters.title(net, chapter)
            self.assertTrue(title.startswith('11-28 '))
            self.assertTrue(title.endswith(f'（第 {part} 段）'))
            self.assertLessEqual(len(title), 24)
            card = chapters.bookmark(net, chapter, str)
            for line in ('发生了什么', '情绪和关系', '约定', '第一次', f'香菜禁忌（原话 #{evidence}）'):
                self.assertIn(line, card)
            self.assertNotIn(f'原话 #{other}', card)
            self.assertNotIn('999999', card)
            self.assertNotIn('注意事项', card)
            self.assertNotIn('工作结果', card)
            self.assertIn('面试', chapters.line(net, chapter))
        self.assertEqual(set(chapters.search(net, '香菜禁忌')), {first, second})

    def test_today_is_bookmarked_once_the_chat_has_been_quiet_ten_minutes(self):
        net = self.net
        before = record(net, 28, 21, '昨天的事')
        record(net, 29, 15, '下午好')
        said = record(net, 29, 15, '我在看食谱，等下要去忙', minute=2, member='friend')
        aside = record(net, 29, 15, '附栏这边', minute=8, lane='aside')
        self.builder().place_pending()
        yesterday = chapters.chapter_of_round(net, before)
        today = chapters.chapter_of_round(net, said)
        other = chapters.chapter_of_round(net, aside)

        def at(minute):
            return datetime.datetime(2026, 11, 29, 15, minute).astimezone()

        self.assertEqual(daily.stale(net, 10, now=at(11)), [yesterday])  # 9 minutes since her last line
        self.assertEqual(daily.stale(net, 10, now=at(12)), [today, yesterday])  # the side lane still talks
        self.assertEqual(daily.stale(net, 10, now=at(18)), [other, today, yesterday])
        self.assertTrue(daily.is_today(net.db, today, now=at(18)))
        self.assertFalse(daily.is_today(net.db, yesterday, now=at(18)))
        record(net, 29, 15, '还没放进章节', minute=13)
        self.assertEqual(daily.stale(net, 10, now=at(30)), [yesterday])  # today waits until all of it is placed
        self.builder().place_pending()
        self.assertEqual(daily.stale(net, 10, now=at(30)), [other, today, yesterday])
        self.assertIn('说过打算', daily.LIFE_BOOKMARK_PROMPT)

    def test_review_catches_up_only_chat_days_after_lane_activity(self):
        net = self.net
        for day in (26, 28):
            record(net, day, 21, f'主栏 {day}')
        record(net, 27, 21, '另一个附栏', lane='aside')
        self.assertIsNone(daily.review_candidate(net))
        net.life_review_cutoffs = {'': '2026-12-01'}
        self.assertIsNone(daily.review_candidate(net))  # placement has not happened
        self.builder().place_pending()
        for day in ('2026-11-26', '2026-11-28'):
            self.assertEqual(daily.review_candidate(net), ('', day))
            net.db.execute('INSERT INTO life_chapter_reviewed VALUES(?,?)', ('', day))
        self.assertIsNone(daily.review_candidate(net))
        net.life_review_cutoffs[None] = '2026-12-01'
        self.assertEqual(daily.review_candidate(net), ('aside', '2026-11-27'))

    def test_review_waits_for_a_reply_that_is_still_being_delivered(self):
        net = self.net
        record(net, 28, 21, '上一天最后一个问题')
        with patch('memorynet.net._now', return_value=local_stamp(28, 22)):
            reply = net.record('ai', '两句', member='friend',
                               life_delivery={'parts': ['第一句', '第二句'], 'shown': 1, 'due': 0})
        net.life_review_cutoffs = {'': '2026-11-29'}
        builder = self.builder()
        self.assertEqual(builder.place_pending(), 1)
        self.assertIsNone(daily.review_candidate(net))
        net.move_life_delivery(reply, 2, 0, 'sent')
        self.assertEqual(builder.place_pending(), 1)
        self.assertEqual(daily.review_candidate(net), ('', '2026-11-28'))
        self.assertEqual(net.care_original_text(reply), '第一句\n第二句')

    def test_explicit_reorder_uses_a_new_copy_and_preserves_the_original(self):
        profile = self.root / 'profile'
        spaces = Spaces(profile)
        chat = spaces.create('重排测试群', 'life', life='group', members=['friend', 'another'])['id']
        with_net = MemoryNet(spaces.folder(chat))
        self.addCleanup(with_net.close)
        first = record(with_net, 28, 9, '旧章节第一段')
        second = record(with_net, 28, 21, '旧章节第二段')
        old_builder = self.builder(with_net)
        old = old_builder.place(first)
        self.assertNotEqual(old, old_builder.place(second))
        with_net.db.execute("UPDATE chapters SET title='原书签',written=1 WHERE id=?", (old,))
        with_net.close()

        def snapshot(folder):
            return {f.relative_to(folder): f.read_bytes() for f in folder.rglob('*') if f.is_file()}

        previous = snapshot(profile)
        output = self.root / 'reordered'
        with self.assertRaises(ValueError):
            reorder(profile, chat, profile / 'inside')
        self.assertEqual(reorder(profile, chat, output), 1)
        with self.assertRaises(FileExistsError):
            reorder(profile, chat, output)
        self.assertEqual(snapshot(profile), previous)
        copy = MemoryNet(output, read_only=True)
        self.addCleanup(copy.close)
        self.assertEqual(chapters.chapter_of_round(copy, first), chapters.chapter_of_round(copy, second))
        self.assertEqual(copy.care_original_text(second), '旧章节第二段')
        self.assertEqual(snapshot(output / 'originals'), snapshot(spaces.folder(chat) / 'originals'))

    def test_legacy_bookmark_is_not_changed_or_reassigned(self):
        net = self.net
        net.calendar_chapters = False
        first = record(net, 27, 10, '旧款章节')
        old_reply = record(net, 27, 11, '旧款原话', member='friend')
        record(net, 28, 21, '新一章的原话')
        work = self.builder()
        self.assertEqual(work.rules, daily.Rules(chapters.GAP_SECONDS, chapters.MAX_ROUNDS, chapters.CHAPTER_CHARS,
                                                 chapters.SAME_TOPIC, None, chapters.BOOKMARK_PROMPT))
        old = work.place(first)
        net.db.execute("UPDATE chapters SET title='旧题',written=1,cautions=? WHERE id=?",
                       ('[{"错":"旧问题","原因":"旧原因","解决":"旧解法","原话":[]}]', old))
        net.calendar_chapters = True
        self.builder().place_pending()
        self.assertIsNone(daily.details(net.db, old))
        self.assertIn('注意事项', chapters.bookmark(net, old, str))
        self.assertIn('旧款原话', chapters.open_chapters(net, 'friend', [old], str))
        self.assertIsNone(chapters.chapter_of_round(net, old_reply))
        self.assertNotIn('旧款原话', chapters.open_chapters(net, 'friend', [old + 1], str))
        home = self.open_net('home')
        home.calendar_chapters = False
        home.gap_seconds = 600
        self.assertEqual(self.builder(home).rules, daily.Rules(600, chapters.MAX_ROUNDS, chapters.CHAPTER_CHARS,
                                                             chapters.SAME_TOPIC, None, chapters.BOOKMARK_PROMPT))
