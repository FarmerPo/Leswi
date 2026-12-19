"""The statistics page (user request 2026-10-28): numbers only, never a word of the chat; 6/12/24 hours, 7/30 days, all."""
import datetime
import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import dashboard
from memorynet.groupchat import GroupChat
from test_caretaker import FakeModels
from test_settings_stats import Echo


class DashboardTests(unittest.TestCase):
    def test_execution_averages_split_review_from_chat_and_exclude_stops_and_failures(self):
        # Classification fixtures must all be in the selected calendar day, even just after midnight.
        self.check_execution_averages(datetime.datetime(2026, 11, 15, 12).astimezone())

    def test_execution_averages_at_midnight_include_previous_day_in_explicit_range(self):
        for minute, second in ((0, 1), (2, 0), (9, 59)):
            with self.subTest(minute=minute, second=second):
                self.check_execution_averages(datetime.datetime(2026, 11, 15, 0, minute, second).astimezone(), '24h')

    def check_execution_averages(self, now, span='all'):
        from memorynet import progress
        chat = self.make({'codex': Echo()})
        for kind, seconds, status in [('chat', 20, '完成'), ('build', 60, '完成'), ('review', 120, '完成'),
                                      ('build', 600, '失败'), ('chat', 500, '已停止')]:
            eid = progress.create(chat.net, 'codex', 'p', '私密任务', kind=kind, started=now.timestamp()-seconds)
            progress.update(chat.net, eid, ended=now.timestamp(), status=status, reply_id=1 if status == '完成' else None)
        draft = progress.create(chat.net, 'codex', 'p', '未公开的草稿', started=now.timestamp()-300)
        progress.update(chat.net, draft, ended=now.timestamp(), status='完成')
        stats = dashboard.overview(chat, {}, span=span, now=now)['durations']
        total = stats['total']
        self.assertEqual(total['chat'], {'n': 1, 'seconds': 20})
        self.assertEqual(total['work'], {'n': 2, 'seconds': 90})
        self.assertEqual((total['failed'], total['stopped']), (1, 1))
        self.assertNotIn('私密任务', json.dumps(stats, ensure_ascii=False))

    def test_execution_statistics_do_not_double_count_legacy_or_other_spans(self):
        from memorynet import progress
        chat = self.make({'codex': Echo()})
        chat.send('一')
        stats = dashboard.overview(chat, {})['durations']['total']
        self.assertEqual(stats['chat']['n'], 1)
        eid = progress.create(chat.net, 'codex', '', '旧任务', started=1)
        progress.update(chat.net, eid, ended=2, status='完成')
        self.assertEqual(dashboard.overview(chat, {}, '6h')['durations']['total']['chat']['n'], 1)

    def test_registered_review_is_work_and_queued_execution_cannot_reclassify_a_chat(self):
        from memorynet import progress
        chat = self.make({'codex': Echo()})
        chat.send('一')
        eid = chat.net.db.execute('SELECT execution FROM round_stats').fetchone()[0]
        self.assertTrue(eid)
        progress.create(chat.net, 'codex', 'p', '等待审核', kind='review')
        overview = dashboard.overview(chat, {})
        self.assertEqual((overview['members'][0]['chat'], overview['members'][0]['builds']), (1, 0))
        progress.update(chat.net, eid, kind='review')
        overview = dashboard.overview(chat, {})
        self.assertEqual((overview['members'][0]['chat'], overview['members'][0]['builds']), (0, 1))
        self.assertEqual(overview['durations']['total']['work']['n'], 1)

    def make(self, members):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        chat = GroupChat(pathlib.Path(t.name) / 'c', members=members, models=FakeModels(), autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        return chat

    def test_counts_sizes_and_days_without_the_chat_itself(self):
        chat = self.make({'codex': Echo('背包放左下角比较顺手。')})
        chat.send('背包系统怎么做比较好')
        chat.send('存档要不要加密')
        cache = {}
        s = dashboard.overview(chat, cache)
        t = s['totals']
        self.assertEqual(t['messages'], 4)
        self.assertEqual(t['chars'], len('背包系统怎么做比较好') + len('存档要不要加密') + 2 * len('背包放左下角比较顺手。'))
        self.assertEqual(t['together'], 1)
        self.assertEqual(len(s['buckets']), 1)
        day = s['buckets'][0]
        self.assertEqual(day['total_chars'], t['chars'])
        self.assertGreater(day['prompt'], 0)  # what each round sent to the member
        self.assertEqual(s['members'][0]['rounds'], 2)
        shown = json.dumps(s, ensure_ascii=False)
        for words in ('背包系统', '存档要不要', '左下角'):
            self.assertNotIn(words, shown)  # safe to show on a recording
        chat.send('再来一条')
        self.assertEqual(dashboard.overview(chat, cache)['totals']['messages'], 6)  # the cache only grows

    def test_spans_cut_by_time_and_the_total_counts_from_before(self):
        chat = self.make({'codex': Echo('好')})
        chat.send('三天前说的话')
        chat.send('刚才说的话')
        net = chat.net
        old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=3)).isoformat(timespec='seconds')
        net.db.execute('UPDATE originals SET created=? WHERE id IN (1, 2)', (old,))
        net.db.execute('UPDATE round_stats SET at=? WHERE turn=1', (old,))
        s = dashboard.overview(chat, {}, '6h')
        self.assertEqual(len(s['buckets']), 13)  # every half hour, now included
        self.assertEqual(s['buckets'][0]['label'][-2:] in ('00', '30'), True)
        self.assertEqual(s['totals']['span_messages'], 2)  # only today's two
        self.assertEqual(s['members'][0]['rounds'], 1)
        self.assertEqual(s['buckets'][-1]['total_chars'], s['totals']['chars'])  # the line starts from what came before
        self.assertGreater(s['buckets'][0]['total_chars'], 0)
        week = dashboard.overview(chat, {}, '7d')
        self.assertEqual(len(week['buckets']), 7)
        self.assertEqual(week['totals']['span_messages'], 4)
        self.assertEqual(len(dashboard.overview(chat, {}, '24h')['buckets']), 25)
        self.assertEqual(len(dashboard.overview(chat, {}, 'all')['buckets']), 4)  # three days ago to today

    def test_chatting_changing_the_project_and_drawing_are_timed_apart(self):
        # user request 2026-10-28: one 13-minute change round made Codex look like a 98-second talker
        chat = self.make({'codex': Echo()})
        chat.send('一')
        chat.send('二')
        chat.send('三')
        db = chat.net.db
        db.execute("UPDATE round_stats SET seconds=20 WHERE turn IN (1, 2)")
        db.execute("UPDATE round_stats SET seconds=600, kind='build' WHERE turn=3")
        db.execute("UPDATE round_stats SET kind='' WHERE turn=2")  # an older round: no kind kept
        db.execute("INSERT INTO builds(turn, member, project, trigger, git, changes, ok, created) VALUES(2, 'codex', 'p', 't', 0, '{}', 1, 'x')")
        db.execute("UPDATE round_stats SET seconds=900 WHERE turn=2")  # ...that changed the project, by its build record
        s = dashboard.overview(chat, {})
        m = s['members'][0]
        self.assertEqual((m['chat'], m['seconds'], m['builds'], m['build_minutes']), (1, 20, 2, 12.5))
        self.assertEqual((s['totals']['seconds'], s['totals']['builds']), (20, 2))
        self.assertEqual((s['buckets'][0]['seconds'], s['buckets'][0]['build'], s['buckets'][0]['builds']), (20, 12.5, 2))
        summary = chat.stats_summary()[0]
        self.assertEqual((summary['chat_n'], summary['chat_secs'], summary['build_n'], summary['build_secs']), (1, 20, 2, 750))

    def test_older_rounds_without_a_time_take_the_time_of_their_message(self):
        chat = self.make({'codex': Echo()})
        chat.send('一')
        chat.net.db.execute("UPDATE round_stats SET at=''")  # recorded before the time was kept
        self.assertIsNotNone(dashboard.overview(chat, {}, '6h')['buckets'][-1]['prompt'])

    def test_usage_today_per_member_and_over_time_without_receipts(self):
        # roadmap 74 (user 2026-11-05: "做成一个可视化ui", the receipts are not wanted on the page)
        from memorynet import usage_ledger
        chat = self.make({'codex': Echo()})
        self.assertIsNone(dashboard.overview(chat, {})['usage']['since'])  # no ledger yet: nothing, no error
        chat.send('一')
        db = chat.net.db
        usage_ledger.ensure(db)
        now = datetime.datetime.now().astimezone()
        old = (now - datetime.timedelta(days=3)).isoformat(timespec='seconds')
        price = {'m': {'currency': 'CNY', 'hit': 1, 'miss': 2, 'output': 3, 'source': 's', 'checked': '2026-11-05'}}
        usage_ledger.record(db, 'claude', 'subscription', {'cache_read_input_tokens': 800, 'input_tokens': 50,
                                                           'cache_creation_input_tokens': 0, 'output_tokens': 10, 'secret': '回执原文'},
                            model='x', kind='build', at=now.isoformat(timespec='seconds'))
        usage_ledger.record(db, 'deepseek', 'api', {'prompt_cache_hit_tokens': 1_000_000, 'prompt_cache_miss_tokens': 0,
                                                    'completion_tokens': 0}, model='m', at=now.isoformat(timespec='seconds'), prices=price)
        usage_ledger.record(db, 'deepseek', 'api', None, model='m', retry=True, at=now.isoformat(timespec='seconds'), prices=price)
        usage_ledger.record(db, 'claude', 'subscription', {'cache_read_input_tokens': 5, 'input_tokens': 5,
                                                           'cache_creation_input_tokens': 0, 'output_tokens': 5}, model='x', at=old)
        u = dashboard.overview(chat, {}, '24h')['usage']
        self.assertEqual(u['since'], old[:10])
        d = u['today']
        self.assertEqual((d['calls'], d['retries'], d['hit'], d['miss'], d['output'], d['unknown']), (3, 1, 1_000_800, 50, 10, 1))
        # each billing keeps its own money, unpriced calls, tokens and members (never added together, never shared)
        api, sub = d['api'], d['subscription']
        self.assertEqual((api['money'], api['unpriced'], api['calls'], api['members']), ({'CNY': 1.0}, 1, 2, ['deepseek']))
        self.assertEqual((sub['money'], sub['unpriced'], sub['calls'], sub['members']), ({}, 1, 1, ['claude']))
        self.assertEqual((api['hit'], api['miss'], api['output']), (1_000_000, 0, 0))
        self.assertEqual((sub['hit'], sub['miss'], sub['output']), (800, 50, 10))
        self.assertEqual(sub['labels'], [chat.label('claude')])
        self.assertEqual((d['work'], sub['work'], api['work']), (1, 1, 0))
        self.assertEqual([m['member'] for m in u['members']], ['deepseek', 'claude'])  # the day-old row is outside 24h
        self.assertEqual(u['members'][1]['hit'], 800)
        self.assertEqual(u['buckets'][-1], {'claude': [800, 50, 10], 'deepseek': [1_000_000, 0, 0]})
        self.assertEqual(len(u['recent']), 3)
        self.assertIsNone(u['recent'][0]['hit'])  # newest first; a missing receipt stays unknown, not 0
        self.assertEqual([r['work'] for r in u['recent']], [False, False, True])  # 【WORK】 on the build round
        self.assertNotIn('回执原文', json.dumps(u, ensure_ascii=False))
        self.assertEqual(dashboard.overview(chat, {}, 'all')['usage']['total']['calls'], 4)


if __name__ == '__main__':
    unittest.main()
