import contextlib
import datetime as dt
import json
import pathlib
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from memorynet import companion, companion_appointments, companion_recall, life_browse, life_experiences, own, textindex
from memorynet.groupchat import GroupChat
from memorynet.spaces import Spaces
from tests import test_companion as helpers


MEMBER = 'dafeiyu'


class CompanionFirstBatchTests(unittest.TestCase):
    def open_life(self):
        root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        helpers.write_persona(root)
        model = helpers.Model()
        chat = GroupChat(members={'deepseek': model}, models=helpers.FakeModels(), spaces=Spaces(root),
                         autosave_seconds=3600).start()
        self.addCleanup(chat.close)
        chat.plugins.set_state(MEMBER, True)
        chat.refresh_companions()
        chat.switch_space(chat.spaces.single_of(MEMBER)['id'])
        chat.pulse.features('instant_reply', True)
        # Keep the scripted appointment and diary replies focused on the feature under test.
        for name in ('topics', 'self_life', 'diary', 'typing_typos'):
            chat.pulse.features(name, False)
        return chat, model

    def send(self, chat, model, text, **kwargs):
        reply = chat.send(text, targets=[MEMBER], **kwargs)[MEMBER]
        self.assertIsNone(reply.get('error'), reply)
        self.assertTrue(reply.get('text'), reply)
        return model.prompts[-1][0]

    def seed_imports(self, net, bodies):
        store = own.of(net)
        with store.lock:
            db = store.db
            chat = db.execute('INSERT INTO external_chats(member,digest,title,speaker,user,turns,total) '
                              'VALUES(?,?,?,?,?,1,1) RETURNING id', (MEMBER, 'fake', '测试记录', '鱼', '我')).fetchone()[0]
            db.execute('INSERT INTO imported_memory_spaces VALUES(?,?)', (chat, net.own_space))
            for i, body in enumerate(bodies, 1):
                row = db.execute('INSERT INTO external_memory(chat,part,title,body,evidence) VALUES(?,?,?,?,?) RETURNING id',
                                 (chat, i, f'旧记忆 {i}', body, str(i))).fetchone()[0]
                db.execute('INSERT INTO external_memory_index(rowid,words) VALUES(?,?)', (row, textindex.index_text(body)))

    def test_51_state_line_matches_upstream_at_all_boundaries(self):
        path = pathlib.Path(__file__).parent / 'fixtures' / 'companion_time_upstream.json'
        for sample in json.loads(path.read_text(encoding='utf-8')):
            with self.subTest(sample=sample):
                at = dt.datetime.fromisoformat(sample['at'])
                ms = sample['idleMs']
                elapsed = dt.timedelta(milliseconds=ms) if ms is not None else None
                self.assertEqual(companion.state_line(at, elapsed), sample['expected'].replace('虚拟时间', '本地时间'))

    def test_52_only_current_lane_user_originals_count(self):
        chat, model = self.open_life()
        now = dt.datetime.now(dt.timezone.utc)
        lane = '小栏'
        with patch('memorynet.net._now', return_value=(now - dt.timedelta(days=8)).isoformat()):
            chat.net.record('user', '隔了八天的对话', lane=lane)
        chat.net.record('user', '今天在主栏聊天')
        chat.net.record('user', '从工作群抄回的话', session='at_work', lane=lane)
        chat.net.record('ai', '刚才成员说过话', member=MEMBER, lane=lane)
        with patch('memorynet.net._now', return_value=(now - dt.timedelta(minutes=10)).isoformat()):
            hidden = chat.net.record('user', '隐藏的聊天', lane=lane)
        chat.net.db.execute('INSERT INTO hidden_rounds(round) VALUES(?)', (hidden,))
        prompt = self.send(chat, model, '我回来了', lane=lane)
        self.assertIn('距上次说话 很久', prompt.opening)
        self.assertIn('[好久没聊]', prompt.opening)
        self.assertNotIn('[此刻状态]', prompt.base)
        self.assertNotIn('[好久没聊]', self.send(chat, model, '接着聊', lane=lane).opening)
        prompt = self.send(chat, model, '主栏继续说')
        self.assertNotIn('距上次说话', prompt.opening)
        self.assertNotIn('[好久没聊]', prompt.opening)

    def test_52_reunion_stops_at_six_hours(self):
        now = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)
        old = now - dt.timedelta(days=7)
        self.assertTrue(companion.reunion_line(now, old, now - dt.timedelta(hours=5, minutes=59, seconds=59)))
        self.assertEqual(companion.reunion_line(now, old, now - dt.timedelta(hours=6)), '')
        self.assertEqual(companion.reunion_line(now, now - dt.timedelta(minutes=10), now), '')

    def test_55_hint_only_above_retrieved_memories(self):
        chat, model = self.open_life()
        self.seed_imports(chat.net, ['帮过邻居找小猫咪。'])
        self.assertNotIn(companion.MEMORY_HINT, self.send(chat, model, '你最近怎么样了').opening)
        prompt = self.send(chat, model, '猫怎么样了')
        self.assertEqual(prompt.opening.count(companion.MEMORY_HINT), 1)
        self.assertLess(prompt.opening.index(companion.MEMORY_HINT), prompt.opening.index('帮过邻居找小猫'))

    def test_56_current_then_newest_context_with_32_term_cap(self):
        prior = ['铜钟古塔回声绵延山谷深处迷雾', '杏花春雨江南画舫船灯倒影', '葡萄果园葡萄藤架蝴蝶舞动', '遥远北极冰川极光如梦']
        current, merged, _, expr = companion_recall.query('那只猫后来呢', prior)
        self.assertEqual(current, ('那只猫后来',))
        self.assertEqual(len(merged), 5)
        words = expr.split(' OR ')
        self.assertEqual(words[:4], ['"那只"', '"只猫"', '"猫后"', '"后来"'])
        self.assertEqual(len(words), 32)
        self.assertIn('"铜钟"', words)
        self.assertNotIn('"北极"', words)
        self.assertEqual(companion_recall.query('abcdefghijkl', prior)[1], ('abcdefghijkl', *prior[:2]))
        long_input = ' '.join(f'place{i}' for i in range(40))
        capped = companion_recall.query(long_input, prior)[3].split(' OR ')
        self.assertEqual(capped, [f'"place{i}"' for i in range(32)])

    def test_56_appendix_with_upstream_words(self):
        with contextlib.closing(sqlite3.connect(':memory:')) as db:
            db.execute("CREATE VIRTUAL TABLE recall USING fts5(words, content='')")
            bodies = ['你最近怎么样', '你最近怎么样了', '那个视频挺好笑', '我家小猫今天吐了', '猫咪打翻了水杯']
            db.executemany('INSERT INTO recall VALUES (?)', ((textindex.index_text(body),) for body in bodies))

            def hits(expr):
                return [r[0] for r in db.execute('SELECT rowid FROM recall WHERE recall MATCH ? '
                                                 'ORDER BY rank, rowid DESC LIMIT 20', (expr,))] if expr else []

            for question, old_hits, parts, new_hits in [
                ('上次那个怎么样了', [2, 3, 1], (), []), ('上次那个梗', [3], ('梗',), []),
                ('猫怎么样了', [2, 1], ('猫',), [5, 4]), ('你最近怎么样了', [2, 1], (), []),
                ('那只猫后来怎么样了', [2, 1], ('那只猫后来',), []), ('最近面试怎么样了', [2, 1], ('面试',), []),
                ('那个后来怎么样了', [2, 3, 1], ('后来',), []), ('我跟那个朋友吃饭', [3], ('跟', '朋友吃饭'), []),
                ('把这事告诉他', [], ('把', '告诉'), []),
            ]:
                with self.subTest(question=question):
                    _, merged, _, expr = companion_recall.query(question, [])
                    self.assertEqual(merged, parts)
                    self.assertEqual(hits(expr), new_hits)
                    self.assertEqual(hits(textindex.match_query(question)), old_hits)
            prior = ['我带它去了医院', '它一天没吃饭', '我家小猫今天吐了', '我今天干了什么']
            _, merged, _, expr = companion_recall.query('你最近怎么样了', prior)
            self.assertEqual(merged, ('带它去了医院', '天没吃饭', '家小猫今天吐', '今天'))
            self.assertEqual(hits(expr), [4])
        self.assertEqual(companion_recall.query('方才 金刚 上回', [])[:3], (('金刚',), ('金刚',), 3))

    def test_56_followup_recall_uses_visible_prior_text_in_the_same_lane(self):
        chat, model = self.open_life()
        self.seed_imports(chat.net, ['你最近怎么样了', '我家小猫今天吐了'])
        chat.net.record('user', '我家小猫今天吐了', lane='养猫')
        prompt = self.send(chat, model, '你最近怎么样了')
        self.assertNotIn('[你导入的旧聊天记忆', prompt.opening)
        prompt = self.send(chat, model, '你最近怎么样了', lane='养猫')
        self.assertIn('我家小猫今天吐了', prompt.opening)
        self.assertNotIn('旧记忆 1', prompt.opening)

    def test_56_recent_experiences_timezone_ranking_and_two_imports(self):
        chat, model = self.open_life()
        store = own.of(chat.net)
        space = chat.net.own_space
        utc = dt.timezone.utc
        east8 = dt.timezone(dt.timedelta(hours=8))
        now = dt.datetime(2026, 12, 1, 12, tzinfo=east8)
        self.seed_imports(chat.net, ['那只猫后来喜欢在窗边睡觉', '那只猫后来学会开门'])

        def add(title, time, *, progress='', owner=MEMBER, room=space, source='user', correction=''):
            with store.lock:
                ref = store.db.execute('SELECT COALESCE(MAX(ref), 0) + 1 FROM life_experiences').fetchone()[0]
                store.db.execute('INSERT INTO life_experiences(member,source,space,ref,day,at,title,status,progress,correction) '
                                 'VALUES(?,?,?,?,?,?,?,?,?,?)', (owner, source, room, ref, '2026-11-01', time, title, 'active',
                                                                 progress, correction))
            return ref

        def matches(current, merged, days):
            with store.lock:
                return life_experiences.recent_matches(store.db, MEMBER, space, current, merged, now=now, days=days, hidden={hidden})

        twenty_hours_ago = (now - dt.timedelta(hours=20)).astimezone(utc)
        add('那只猫后来被邻居领养了', twenty_hours_ago.isoformat())
        add('那只猫后来带了项圈', twenty_hours_ago.replace(tzinfo=None).isoformat())
        add('后来我们去吃火锅', now.isoformat())
        add('那只猫', now.isoformat(), progress='后来睡了')
        add('只含最近', now.isoformat())
        add('那只猫后来被放跑了', (now - dt.timedelta(days=4)).astimezone(utc).isoformat())
        add('那只猫后来去了月球', 'bad timestamp')
        add('那只猫后来去了别屋', now.isoformat(), room='other')
        add('那只猫后来回到主人家', now.isoformat(), owner='other')
        add('那只猫后来不存在', now.isoformat(), correction='已纠正')
        add('那只猫后来做梦', now.isoformat(), source='own')
        hidden = add('那只猫后来被藏起来', now.isoformat())
        for at in (now, now.astimezone(utc)):
            recent, imported = own.life_recall(chat.net, MEMBER, '刚才那只猫后来怎么样了', [], now=at, hidden={hidden})
            self.assertIn('被邻居领养', recent)
            self.assertIn('带了项圈', recent)
            self.assertEqual(imported.count('旧记忆 '), 2)
        current, merged, days, _ = companion_recall.query('最近那只猫后来怎么样了', [])
        self.assertEqual({row['title'] for row in matches(current, merged, days)}, {'那只猫后来被邻居领养了', '那只猫后来带了项圈'})
        add('那只猫后来见到兽医', (now - dt.timedelta(days=2)).astimezone(utc).isoformat())
        self.assertIn('那只猫后来见到兽医', {row['title'] for row in matches(current, merged, days)})
        older_topic = '竹林秋色'
        add(older_topic, now.isoformat())
        prior = ['竹林秋色 旭日 故乡 旅程', '雪松 寒鸦 冰湖 天鹅', '白露 长风 山岳 黄沙', '灯火 宵夜 红茶 清溪']
        current, merged, days, _ = companion_recall.query('最近那只猫后来怎么样了', prior)
        self.assertGreater(len(merged), 12)
        self.assertEqual(matches(current, merged, days)[-1]['title'], older_topic)
        long_question = '最近 ' + ' '.join(f'term{i}' for i in range(13))
        self.assertEqual(own.life_recall(chat.net, MEMBER, long_question, prior, now=now)[0], '')
        for i in range(21):
            add(f'那只猫后来经过第 {i} 个村子', now.isoformat())
        self.assertEqual(len(matches(current, merged, days)), 20)
        recall = own.life_recall
        with patch.object(own, 'life_recall', side_effect=lambda *args, **kw: recall(*args, **(kw | {'now': now}))):
            prompt = self.send(chat, model, '最近那只猫后来怎么样了')
        self.assertLess(prompt.opening.index('[最近和用户聊过的事]'), prompt.opening.index('[你导入的旧聊天记忆'))
        self.assertIn('进行中', prompt.opening)
        self.assertEqual(prompt.opening.count('旧记忆 '), 2)

    def test_link_ask_reaches_the_find_she_just_told(self):
        # Codex review 2026-12-03: one merged query let two older, wordier finds crowd out the one she had just told
        chat, model = self.open_life()
        store = own.of(chat.net)
        local = dt.datetime.now().astimezone()
        with store.lock:
            life_browse.save(store.db, MEMBER, local, [
                {'在哪': '小红书', '看到什么': '潮间带寄居蟹搬家赶海攻略', '我怎么想': '寄居蟹换壳赶海退潮礁石', '链接': 'https://example.com/crab'},
                {'在哪': 'B站', '看到什么': '深海鮟鱇鱼发光纪录片', '我怎么想': '鮟鱇鱼深海发光好吓人', '链接': 'https://example.com/fish'},
                {'在哪': '微博', '看到什么': '纸箱猫爬架', '我怎么想': '想做一个', '链接': 'https://example.com/cat'}])
            # a second browse (one browse keeps at most three)
            life_browse.save(store.db, MEMBER, local, [
                {'在哪': '知乎', '看到什么': '那个东西为什么会发光', '我怎么想': '', '链接': 'https://example.com/glow'}])
        chat.net.record('user', '我周末想去潮间带赶海，看寄居蟹换壳，退潮礁石')
        chat.net.record('ai', '我前两天在B站看了深海鮟鱇鱼发光纪录片，好吓人', member=MEMBER)
        chat.net.record('ai', '对了，我今天在微博刷到有人用纸箱做猫爬架', member=MEMBER)
        def finds(text):
            return self.send(chat, model, text).opening.split('[你自己最近刷到过的]\n')[1].splitlines()[:2]
        self.assertIn('https://example.com/cat', finds('链接发我')[0])
        # Codex re-review: vague words (那个/东西/刚才) are cleaned per line, so they cannot pull in an unrelated find
        self.assertIn('https://example.com/cat', finds('刚才那个东西的链接发我')[0])
        # the user's own words name an older find: that one leads
        self.assertIn('https://example.com/fish', finds('鮟鱇鱼纪录片的链接发我')[0])

    def test_63_mood_guard_is_sent_even_when_the_member_is_angry(self):
        chat, model = self.open_life()
        companion.take_mood(chat.net, MEMBER, '<心情>{"心情":"生气","强度":1,"原因":"打翻了茶"}</心情>')
        prompt = self.send(chat, model, '我最近很难受')
        self.assertIn('[你现在的心情] 生气', prompt.opening)
        self.assertIn(companion.MOOD_GUARD, prompt.opening)
        self.assertNotIn('[你现在的心情]', prompt.base)

    def test_61_mood_is_offered_once_and_same_label_does_not_reset_it(self):
        chat, model = self.open_life()
        companion.take_mood(chat.net, MEMBER, '<心情>{"心情":"开心","原因":"花开了"}</心情>')
        model.replies = ['花开了，我有点开心。<心情>{"心情":"开心","强度":1}</心情>', '你看，窗边也亮了。']
        first = self.send(chat, model, '今天怎么样')
        self.assertIn('这是新心情', first.opening)
        prompt = self.send(chat, model, '我也来看看')
        self.assertNotIn('这是新心情', prompt)
        self.assertIn('只体现在语气里', prompt.opening)
        self.assertIn('也可以用个贴切的表情', prompt.opening)
        self.assertEqual(first.base, prompt.base)

    def test_62_four_changes_same_label_and_next_day(self):
        chat, _ = self.open_life()
        net = chat.net
        now = dt.datetime.fromisoformat('2026-12-01T15:59:59+00:00').timestamp()

        def write(label, strength=.5, when=now):
            value = json.dumps({'心情': label, '强度': strength}, ensure_ascii=False)
            companion.take_mood(net, MEMBER, f'<心情>{value}</心情>', now=when)
            return companion.mood(net, MEMBER)

        self.assertIsNone(write('开心')['flips'])
        for n, label in enumerate(('低落', '犯懒', '生气', '想念'), 1):
            self.assertEqual(write(label)['flips'], {'day': '2026-12-01', 'flips': n})
        self.assertEqual(write('开心')['心情'], '想念')
        self.assertEqual(write('想念', strength=1)['强度'], 1)
        self.assertEqual(write('开心', when=now + 1)['flips'], {'day': '2026-12-02', 'flips': 1})

    def test_64_pacing_waits_for_delivery_before_using_new_mood(self):
        chat, _ = self.open_life()
        chat.pulse.features('instant_reply', False)
        net = chat.net
        companion.take_mood(net, MEMBER, '<心情>{"心情":"生气","强度":1}</心情>')
        revision = companion.mood(net, MEMBER)['revision']
        for interrupt in (True, False):
            oid = chat._record_round_answer(MEMBER, '我在听。\n慢慢说。', net.record, None, ('', ''), mood_offer=revision)
            job = net.life_delivery_job()
            self.assertEqual(job['shown'], 0)
            self.assertEqual(job['pace'], 1.7)
            self.assertFalse(companion.mood(net, MEMBER)['said'])
            chat._end_life_delivery(net, chat.space_id, job['due'], interrupt=interrupt)
            self.assertEqual(companion.mood(net, MEMBER)['said'], not interrupt)
            if not interrupt:
                self.assertEqual(net.care_original_text(oid), '我在听。')
        self.assertEqual(net.life_delivery_job()['shown'], 1)

    def test_71_lived_guidance_stays_in_the_stable_prefix(self):
        chat, model = self.open_life()
        for text in ('我今天出门了', '然后走到小河边'):
            prompt = self.send(chat, model, text)
            self.assertEqual(prompt.base.count(companion.LIVED), 1)
            self.assertNotIn(companion.LIVED, prompt.opening)

    def appointment_send(self, chat, model, at, text, answer='我在听。', **data):
        at = at.astimezone(dt.timezone.utc)
        model.replies = [answer + (f'<约定>{json.dumps(data, ensure_ascii=False)}</约定>' if data else '')]
        with (patch('memorynet.prompt.datetime', wraps=dt) as prompt_clock,
              patch('memorynet.life_delivery.time', wraps=time) as delivery_clock,
              patch('memorynet.net._now', return_value=at.isoformat())):
            prompt_clock.datetime.now.return_value = at
            delivery_clock.time.return_value = at.timestamp()
            reply = chat.send(text, targets=[MEMBER])[MEMBER]
        self.assertIsNone(reply.get('error'), reply)
        self.assertNotIn('<约定>', reply['text'])
        return model.prompts[-1][0]

    def appointment_rows(self, chat):
        with chat.net.own.lock:
            return chat.net.own.db.execute('SELECT * FROM companion_appointments ORDER BY id').fetchall()

    def test_8_only_delivered_reminder_and_relevant_ack_complete_appointment(self):
        chat, model = self.open_life()
        first = dt.datetime(2026, 12, 1, 11).astimezone()
        due = first + dt.timedelta(days=2)
        appointment = {'事项': '面试', '日期': due.date().isoformat(), '原话': 1, '逐字引用': '后天面试'}
        prompt = self.appointment_send(chat, model, first, '我后天面试。', 新约定=[appointment])
        self.assertIn('当前用户原话编号为 1', prompt.opening)
        rid = self.appointment_rows(chat)[0]['id']
        early = self.appointment_send(chat, model, due - dt.timedelta(days=1), '在吗')
        self.assertNotIn('[到期的约定', early.opening)

        screened = self.appointment_send(chat, model, due, '早呀', 提及=[{'编号': rid, '逐字引用': '面试顺利'}])
        self.assertIn('[到期的约定', screened.opening)
        self.assertIn('面试', screened.opening)
        self.assertIsNone(self.appointment_rows(chat)[0]['mentioned'])
        mention = {'编号': rid, '逐字引用': '面试顺利呀'}
        self.appointment_send(chat, model, due, '在做什么', '今天面试顺利呀。', 提及=[mention])
        hours = dt.timedelta(hours=6)
        off_topic = self.appointment_send(chat, model, due + hours - dt.timedelta(seconds=1), '外面下雨了')
        self.assertIn('[等用户接话的约定]', off_topic.opening)
        self.assertNotIn('[到期的约定', off_topic.opening)
        resurfaced = self.appointment_send(chat, model, due + hours, '我回来啦')
        self.assertIn('[到期的约定', resurfaced.opening)
        self.appointment_send(chat, model, due + hours, '面试挺顺利的。', 接话=[{'编号': rid, '逐字引用': '面试挺顺利'}])
        final = self.appointment_send(chat, model, due + 2 * hours, '你在吗')
        self.assertNotIn('[到期的约定', final.opening)
        self.assertNotIn('[等用户接话的约定]', final.opening)
        self.assertEqual(self.appointment_rows(chat)[0]['done'], 1)

    def test_english_companion_localizes_prompts_with_the_same_appointment_fields(self):
        chat, model = self.open_life()
        chat.prompt_english = lambda: True
        chat.pulse.features('stickers', True)
        at = dt.datetime(2026, 12, 1, 11).astimezone()
        text = '今天要交稿'
        prompt = self.appointment_send(chat, model, at, text, 新约定=[
            {'事项': '交稿', '日期': at.date().isoformat(), '原话': 1, '逐字引用': text}])
        self.assertIn('[Record appointments]', prompt.opening)
        self.assertIn('<约定>{"新约定":[...]}</约定>', prompt.opening)
        self.assertIn('[Your stickers]', prompt.opening)
        self.assertIn(text, prompt.user)

        due = self.appointment_send(chat, model, at, '忙完了')
        self.assertIn('[Due appointments you can mention naturally]', due.opening)
        self.assertIn('交稿', due.opening)
        self.assertEqual(self.appointment_rows(chat)[0]['source'], 1)
        group = chat.life_prompt(MEMBER, [MEMBER], text, '', [], before=['另一位的原话'])
        self.assertIn('Replies already sent after the user’s message:\n另一位的原话', group.user)
        ping = chat.life_prompt(MEMBER, [MEMBER], '', '', [], ping='跟用户聊聊', topic='晚上的月亮')
        self.assertIn('[Possible topic] 晚上的月亮', ping.user)

    def test_8_delayed_mention_waits_until_its_bubble_is_visible(self):
        chat, model = self.open_life()
        first = dt.datetime(2026, 12, 1, 11).astimezone()
        self.appointment_send(chat, model, first, '今天要交稿', 新约定=[
            {'事项': '交稿', '日期': first.date().isoformat(), '原话': 1, '逐字引用': '今天要交稿'}])
        rid = self.appointment_rows(chat)[0]['id']
        chat.pulse.features('instant_reply', False)
        for interrupted in (True, False):
            with patch('memorynet.companion_rhythm.first_wait', return_value=2):
                self.appointment_send(chat, model, first, '忙完了', '我在呢。\n交稿加油！',
                                      提及=[{'编号': rid, '逐字引用': '交稿加油'}])
            job = chat.net.life_delivery_job()
            chat._end_life_delivery(chat.net, chat.space_id, job['due'])
            self.assertIsNone(self.appointment_rows(chat)[0]['mentioned'])
            job = chat.net.life_delivery_job()
            chat._end_life_delivery(chat.net, chat.space_id, job['due'], interrupt=interrupted)
            row = self.appointment_rows(chat)[0]
            self.assertEqual(row['mentioned'], None if interrupted else job['due'])
            self.assertEqual(row['reply'], None if interrupted else job['original'])

    def test_8_daily_review_backfills_with_evidence_and_deduplicates(self):
        chat, model = self.open_life()
        at = dt.datetime(2026, 12, 1, 11).astimezone()
        source_at = at.astimezone(dt.timezone.utc).isoformat()
        source = '明天考试，后天交稿。'
        exam = {'事项': '考试', '日期': '2026-12-02', '原话': 1, '逐字引用': '明天考试'}
        self.appointment_send(chat, model, at, source, 新约定=[exam])
        model.replies = [json.dumps({'新约定': [dict(exam, 事项='考 试'),
                                              dict(exam, 事项='交稿', 日期='2026-12-03', 逐字引用='后天交稿'),
                                              dict(exam, 事项='没有的事', 原话=400)]}, ensure_ascii=False)]
        self.assertTrue(chat._review_life_member(chat.net, MEMBER, '2026-12-01', '',
                                                 {1: ['用户', source, '2026-12-01']}, {1: (source, source_at)}, threading.Event()))
        self.assertIn(companion_appointments.REGISTER, model.prompts[-1][0])
        self.assertEqual([(r['content'], r['day'], r['source']) for r in self.appointment_rows(chat)],
                         [('考试', '2026-12-02', 1), ('交稿', '2026-12-03', 1)])
        chat.net.db.execute('INSERT INTO hidden_rounds(round) VALUES(1)')
        prompt = self.appointment_send(chat, model, at + dt.timedelta(days=2), '你在吗')
        self.assertNotIn('[到期的约定', prompt.opening)

    def test_8_proactive_retry_backoff_and_success_in_original_lane(self):
        chat, model = self.open_life()
        first = dt.datetime(2026, 12, 1, 11).astimezone()
        lane = '学校'
        source = '后天面试'
        with patch('memorynet.net._now', return_value=first.isoformat()):
            oid = chat.net.record('user', source, lane=lane)
        with chat.net.own.lock:
            companion_appointments.learn(chat.net.own.db, MEMBER, chat.space_id, lane,
                                         [{'事项': '面试', '日期': '2026-12-03', '时间': '12:30', '原话': oid, '逐字引用': source}],
                                         {oid: (source, first.isoformat())})
        row = self.appointment_rows(chat)[0]
        now = row['send_at']
        with patch.object(chat.pulse, 'due', return_value=None):
            self.assertIsNone(chat.companion_tick(now - 1))
            chat.pulse.features('proactive', False)
            self.assertIsNone(chat.companion_tick(now))
            self.assertEqual(model.prompts, [])
            chat.pulse.features('proactive', True)
            for index, delay in enumerate(companion_appointments.RETRY_MINUTES):
                model.replies = ['今天风挺大。']  # No mention; do not post a different topic.
                self.assertEqual(chat.companion_tick(now), 'appointment')
                now += delay * 60
                self.assertEqual(self.appointment_rows(chat)[0]['failures'], index + 1)
                self.assertIsNone(chat.companion_tick(now - 1))
            model.replies = [f'祝你面试顺利！<约定>{{"提及":[{{"编号":{row["id"]},"逐字引用":"面试顺利"}}]}}</约定>']
            self.assertEqual(chat.companion_tick(now), 'appointment')
            reminder = self.appointment_rows(chat)[0]
            self.assertEqual(reminder['mentioned'], now)
            self.assertEqual(chat.net.care_original(reminder['reply'])['lane'], lane)
            self.assertEqual(chat.net.care_original_text(reminder['reply']), '祝你面试顺利！')
            self.assertIsNone(chat.companion_tick(now + 6 * 3600))
        self.assertEqual(len(model.prompts), 7)

    def test_8_reschedule_and_cancel_before_any_reminder(self):
        chat, model = self.open_life()
        at = dt.datetime(2026, 12, 1, 11).astimezone()
        initial = {'事项': '面试', '日期': '2026-12-02', '原话': 1, '逐字引用': '明天面试'}
        self.appointment_send(chat, model, at, '明天面试。', 新约定=[initial])
        rid = self.appointment_rows(chat)[0]['id']
        next_time = dt.datetime(2026, 12, 3, 14).timestamp()
        prompt = self.appointment_send(chat, model, at, '面试改到后天下午两点。', 新约定=[
            dict(initial, 编号=rid, 事项='求职会面', 日期='2026-12-03', 时间='14:00', 原话=3,
                 逐字引用='面试改到后天下午两点')])
        self.assertIn('[已有约定，只用于登记和更新]', prompt.opening)
        self.assertIn('面试', prompt.opening)
        old, moved = self.appointment_rows(chat)
        self.assertEqual((old['done'], moved['done'], moved['send_at']), (1, 0, next_time))
        with chat.net.own.lock:
            db = chat.net.own.db
            self.assertFalse(companion_appointments.outgoing(db, old['send_at']))
            self.assertEqual([r['id'] for r in companion_appointments.outgoing(db, next_time)], [moved['id']])
        self.appointment_send(chat, model, at, '面试取消了。', 新约定=[
            {'编号': moved['id'], '取消': True, '原话': 5, '逐字引用': '面试取消了'}])
        with chat.net.own.lock:
            db = chat.net.own.db
            companion_appointments.learn(db, MEMBER, chat.space_id, '', [initial], {1: ('明天面试。', at.isoformat())})
            self.assertFalse(companion_appointments.outgoing(db, next_time))
        prompt = self.appointment_send(chat, model, dt.datetime.fromtimestamp(next_time), '吃过饭了')
        self.assertNotIn('[到期的约定', prompt.opening)
        self.assertTrue(all(r['done'] for r in self.appointment_rows(chat)))

    def test_8_later_clock_replaces_date_only_schedule(self):
        chat, model = self.open_life()
        at = dt.datetime(2026, 12, 1, 11).astimezone()
        self.appointment_send(chat, model, at, '明天交稿。', 新约定=[
            {'事项': '交稿', '日期': '2026-12-02', '原话': 1, '逐字引用': '明天交稿'}])
        old = self.appointment_rows(chat)[0]
        self.assertEqual(old['send_at'], dt.datetime(2026, 12, 2, 9).timestamp())
        self.appointment_send(chat, model, at, '交稿时间是下午三点。', 新约定=[
            {'编号': old['id'], '时间': '15:00', '原话': 3, '逐字引用': '交稿时间是下午三点'}])
        (updated,) = self.appointment_rows(chat)
        due = dt.datetime(2026, 12, 2, 15).timestamp()
        self.assertEqual((updated['id'], updated['source'], updated['due'], updated['send_at']), (old['id'], 3, due, due))
        with chat.net.own.lock:
            db = chat.net.own.db
            self.assertFalse(companion_appointments.outgoing(db, old['send_at']))
            self.assertFalse(companion_appointments.unsent(db, old, due))
        prompt = self.appointment_send(chat, model, dt.datetime.fromtimestamp(due), '在吗')
        self.assertIn('15:00', prompt.opening)
        self.assertIn('[到期的约定', prompt.opening)

    def test_8_same_appointment_named_again_next_day_keeps_one_schedule(self):
        chat, model = self.open_life()
        at = dt.datetime(2026, 12, 1, 19).astimezone()
        item = {'事项': '考试', '日期': '2026-12-03', '时间': '10:00', '原话': 1, '逐字引用': '后天十点考试'}
        self.appointment_send(chat, model, at, '后天十点考试。', 新约定=[item])
        (old,) = self.appointment_rows(chat)
        prompt = self.appointment_send(chat, model, at + dt.timedelta(days=1), '明天十点那场笔试我准备好了。', 新约定=[
            dict(item, 编号=old['id'], 事项='笔试', 原话=3, 逐字引用='明天十点那场笔试')])
        self.assertIn('考试', prompt.opening)
        (current,) = self.appointment_rows(chat)
        self.assertEqual(tuple(current), tuple(old))

    def test_8_same_day_reschedule_takes_precedence_over_ack(self):
        chat, model = self.open_life()
        at = dt.datetime(2026, 12, 1, 10).astimezone()
        self.appointment_send(chat, model, at, '今天十点碰面。', 新约定=[
            {'事项': '碰面', '日期': '2026-12-01', '时间': '10:00', '原话': 1, '逐字引用': '今天十点碰面'}])
        rid = self.appointment_rows(chat)[0]['id']
        self.appointment_send(chat, model, at, '在吗', '碰面顺利。', 提及=[{'编号': rid, '逐字引用': '碰面顺利'}])
        quote = '碰面改到下午三点'
        self.appointment_send(chat, model, at, quote + '。', 接话=[{'编号': rid, '逐字引用': quote}], 新约定=[
            {'编号': rid, '时间': '15:00', '原话': 5, '逐字引用': quote}])
        (current,) = self.appointment_rows(chat)
        self.assertEqual((current['id'], current['done'], current['mentioned']), (rid, 0, None))
        self.assertEqual(current['send_at'], dt.datetime(2026, 12, 1, 15).timestamp())

    def test_8_daily_review_can_cancel_an_appointment_missed_by_the_chat_reply(self):
        chat, model = self.open_life()
        at = dt.datetime(2026, 12, 1, 11).astimezone()
        self.appointment_send(chat, model, at, '明天交稿。', 新约定=[
            {'事项': '交稿', '日期': '2026-12-02', '原话': 1, '逐字引用': '明天交稿'}])
        (row,) = self.appointment_rows(chat)
        cancellation = '交稿取消了。'
        self.appointment_send(chat, model, at, cancellation)
        model.replies = [json.dumps({'新约定': [{'编号': row['id'], '取消': True, '原话': 3,
                                                 '逐字引用': '交稿取消了'}]}, ensure_ascii=False)]
        self.assertTrue(chat._review_life_member(chat.net, MEMBER, '2026-12-01', '',
                                                 {3: ['用户', cancellation, '2026-12-01']},
                                                 {3: (cancellation, at.isoformat())}, threading.Event()))
        self.assertIn('[已有约定，只用于登记和更新]', model.prompts[-1][0])
        self.assertEqual(self.appointment_rows(chat)[0]['done'], 1)

    def test_8_old_reminders_expire_at_the_four_am_boundary(self):
        chat, model = self.open_life()
        at = dt.datetime(2026, 12, 1, 11).astimezone()
        self.appointment_send(chat, model, at, '今天面试，还要交稿。', 新约定=[
            {'事项': name, '日期': '2026-12-01', '原话': 1, '逐字引用': '今天面试，还要交稿'}
            for name in ('面试', '交稿')])
        sent, unsent = self.appointment_rows(chat)
        self.appointment_send(chat, model, at, '早呀', '祝面试顺利。', 提及=[
            {'编号': sent['id'], '逐字引用': '面试顺利'}])
        before = dt.datetime(2026, 12, 2, 3, 59)
        boundary = dt.datetime(2026, 12, 2, 4)
        prompt = self.appointment_send(chat, model, before, '你在吗')
        self.assertIn('[到期的约定', prompt.opening)
        self.assertIn('[等用户接话的约定]', prompt.opening)
        prompt = self.appointment_send(chat, model, boundary, '早上好')
        self.assertNotIn('[到期的约定', prompt.opening)
        self.assertNotIn('[等用户接话的约定]', prompt.opening)
        self.assertNotIn('交稿', prompt.opening)
        with chat.net.own.lock:
            db = chat.net.own.db
            self.assertEqual([row['id'] for row in companion_appointments.outgoing(db, before.timestamp())], [unsent['id']])
            self.assertFalse(companion_appointments.outgoing(db, boundary.timestamp()))

    def test_9_diary_topic_only_reaches_the_next_successful_private_round(self):
        chat, model = self.open_life()
        chat.pulse.features('diary', True)
        local = dt.datetime(2026, 12, 1, 23, 30).astimezone()
        day = local.date().isoformat()
        private = chat.space_id
        other = chat.spaces.create('另一处单聊', 'life', life='single', members=[MEMBER])['id']
        group = chat.spaces.create('生活群', 'life', life='group', members=[MEMBER, 'nuomi'])['id']
        hint = '[昨晚日记里想聊的事]'
        topic = '问问那盆茉莉花'
        with patch('memorynet.net._now', return_value=local.astimezone(dt.timezone.utc).isoformat()):
            chat.net.record('user', '我在窗边放了盆茉莉。')
        model.replies = [f'今天想起窗边的花。\n<明天想聊>{topic}</明天想聊>']
        cancel = threading.Event()
        chat._life_diary(chat.net, local.timestamp(), cancel)
        chat._life_diary(chat.net, local.timestamp(), cancel)
        self.assertEqual(len(model.prompts), 1)
        self.assertIn('<明天想聊>一句话</明天想聊>', model.prompts[0][0])
        self.assertEqual(own.diary_entries(chat.net.own, MEMBER), [{'day': day, 'body': '今天想起窗边的花。'}])
        self.assertEqual(life_experiences.diary_topic(chat.net, MEMBER, day), topic)
        self.assertEqual(life_experiences.diary_topic(chat.net, 'nuomi', day), '')

        with patch('memorynet.prompt.datetime', wraps=dt) as clock:
            clock.datetime.now.return_value = local.astimezone(dt.timezone.utc)
            self.assertNotIn(hint, self.send(chat, model, '晚安'))
            for hour, minute in ((0, 0), (3, 59)):
                morning = (local + dt.timedelta(days=1)).replace(hour=hour, minute=minute)
                clock.datetime.now.return_value = morning.astimezone(dt.timezone.utc)
                self.assertNotIn(hint, self.send(chat, model, '凌晨好'))
                self.assertEqual(life_experiences.diary_topic(chat.net, MEMBER, day), topic)
            morning = morning.replace(hour=4, minute=0)
            clock.datetime.now.return_value = morning.astimezone(dt.timezone.utc)
            self.assertNotIn(hint, chat.life_prompt(MEMBER, [MEMBER], '预览', '', []))
            self.assertNotIn(hint, chat.life_prompt(MEMBER, [MEMBER], '', '', [], ping='主动聊聊'))
            for space in (other, group):
                chat.switch_space(space)
                self.assertNotIn(hint, self.send(chat, model, '早晨好'))
            chat.switch_space(private)
            chat.pulse.features('diary', False)
            self.assertNotIn(hint, self.send(chat, model, '早晨好'))
            chat.pulse.features('diary', True)
            chat.pulse.features('enabled', False)
            with patch.object(life_experiences, 'diary_topic', wraps=life_experiences.diary_topic) as read_topic:
                self.assertNotIn(hint, self.send(chat, model, '早晨好'))
                read_topic.assert_not_called()
            chat.pulse.features('enabled', True)
            with patch.object(model, 'send', side_effect=RuntimeError('额度测试')):
                self.assertTrue(chat.send('在吗', targets=[MEMBER])[MEMBER].get('error'))
            self.assertEqual(life_experiences.diary_topic(chat.net, MEMBER, day), topic)
            prompt = self.send(chat, model, '又见面了', lane='随便聊')
            self.assertIn(hint, prompt.opening)
            self.assertIn(topic, prompt.opening)
            self.assertNotIn(hint, prompt.base)
            self.assertNotIn(hint, self.send(chat, model, '说说别的吧'))

            own.claim_diary(chat.net, MEMBER, '2026-12-02')
            own.save_diary(chat.net, MEMBER, '2026-12-02', '明天也留了话题。', topic='去看山', space=private)
            clock.datetime.now.return_value = (morning + dt.timedelta(days=2)).astimezone(dt.timezone.utc)
            self.assertNotIn(hint, self.send(chat, model, '过两天再说'))
        with contextlib.closing(sqlite3.connect(own.file(chat.spaces.root, True))) as db:
            self.assertEqual(db.execute('SELECT topic_shown FROM chat_diary ORDER BY day').fetchall(), [(1,), (0,)])

    def test_9_diary_topic_survives_failed_writes_and_is_consumed_by_a_saved_pending_reply(self):
        chat, model = self.open_life()
        chat.pulse.features('diary', True)
        chat.pulse.features('instant_reply', False)
        day, topic = '2026-12-01', '问问那盆茉莉花'
        own.claim_diary(chat.net, MEMBER, day)
        own.save_diary(chat.net, MEMBER, day, '记了一件事。', topic=topic, space=chat.space_id)
        with patch('memorynet.prompt.datetime', wraps=dt) as clock, \
                patch('memorynet.companion_rhythm.first_wait', return_value=60):
            clock.datetime.now.return_value = dt.datetime(2026, 12, 2, 8).astimezone(dt.timezone.utc)
            with patch('memorynet.life._save_life_original', side_effect=OSError('模拟写入失败')) as save:
                failed = chat.send('在吗', targets=[MEMBER])[MEMBER]
                self.assertTrue(failed.get('error'))
                self.assertEqual(save.call_count, 2)
            self.assertIn(topic, model.prompts[0][0].opening)
            self.assertEqual(life_experiences.diary_topic(chat.net, MEMBER, day), topic)

            saved = chat.send('再说一次', targets=[MEMBER])[MEMBER]
            self.assertIsNone(saved.get('error'), saved)
            self.assertEqual(saved['text'], '')
            job = chat.net.life_delivery_job()
            self.assertEqual(job['original'], saved['id'])
            self.assertEqual(job['parts'], ['嗯嗯，我在听。'])
            self.assertIn(topic, model.prompts[-1][0].opening)
            self.assertEqual(life_experiences.diary_topic(chat.net, MEMBER, day), '')

    def test_9_existing_diary_gets_no_topic_after_migration(self):
        path = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())) / 'diary.db'
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE daily_diary(member TEXT NOT NULL, day TEXT NOT NULL, "
                       "body TEXT NOT NULL DEFAULT '', PRIMARY KEY(member, day))")
            db.execute('INSERT INTO daily_diary VALUES(?,?,?)', (MEMBER, '2026-12-01', '旧日记'))
        store = own.Store(path)
        self.assertEqual(own.diary_entries(store, MEMBER), [{'day': '2026-12-01', 'body': '旧日记'}])
        with store.lock:
            self.assertEqual(tuple(store.db.execute('SELECT topic, topic_space, topic_shown FROM daily_diary').fetchone()),
                             ('', '', 0))
