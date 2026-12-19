"""The home (homenet.py; user decisions 2026-11-07). Her home net is a real memory net."""
import pathlib
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from memorynet import chapters, homenet


class HomeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-home-')
        self.addCleanup(temp.cleanup)
        self.home = homenet.Home(pathlib.Path(temp.name))
        self.addCleanup(self.home.close)

    def originals(self, member):
        net = self.home.net(member)
        rows = net.db.execute('SELECT id, speaker, member, session FROM originals ORDER BY id').fetchall()
        return [(r['speaker'], r['member'], net.care_original_text(r['id'])) for r in rows]

    def test_her_home_net_is_a_memory_net_cut_at_ten_minutes(self):
        net = self.home.net('claude')
        self.assertEqual(net.gap_seconds, 600)
        self.home.happened('touched', 'user', '用户摸了摸Claude的头', target='claude', perceivers={'claude': '看见'})
        self.home.waking('claude', '', '树下，用户站在我面前。', '用户摸了摸Claude的头')
        self.home.happened('say', 'claude', 'Claude说：别闹', perceivers={})
        said = self.originals('claude')
        self.assertEqual(said[0][:2], ('user', chapters.HOME_INPUT))  # a waking opens a round: what reached her
        self.assertIn('感觉到：用户摸了摸Claude的头', said[0][2])  # stored by name; she reads it as 我
        self.assertEqual(said[1], ('ai', 'claude', 'Claude说：别闹'))
        rnd = chapters.round_of(net, 2)
        self.assertTrue(chapters.round_text(net, rnd, self.home.label).startswith('眼前'))
        chapters.index_originals(net)  # what the caretaker does for every net
        self.assertTrue(chapters.search_originals(net, '别闹', self.home.label, 'claude'))  # searchable like any net

    def test_until_they_are_connected_only_the_ledger_is_written(self):
        # 2026-11-07: the yard reports what happened before any member lives there
        self.home.logged('touched', 'user', '用户摸了摸Claude的头', target='claude', perceivers={'claude': '感觉到', 'gpt': '看见'})
        self.assertEqual(self.home.nets, {})  # nobody's own net was even opened
        self.assertFalse(any(p.name in ('claude', 'gpt') for p in self.home.folder.iterdir()))
        (_, _, kind, who, what, target, perceived), = self.home.recent()
        self.assertEqual((kind, who, target, perceived), ('touched', 'user', 'claude', {'claude': '感觉到', 'gpt': '看见'}))

    def test_passing_by_waits_being_spoken_to_wakes(self):
        self.assertEqual(self.home.happened('walk', 'codex', 'Codex 从Claude左边走过', perceivers={'claude': '看见'}), [])
        self.assertEqual(self.home.happened('addressed', 'user', '用户对Claude说：在干嘛呢', target='claude'), ['claude'])
        self.assertEqual(self.home.happened('weather', 'world', '开始下小雨', perceivers={'claude': '看见', 'gpt': '听见'}),
                         ['claude', 'gpt'])
        self.assertEqual(self.home.happened('arrived', 'gpt', 'GPT走到了DeepSeek面前', target='deepseek',
                                            perceivers={'deepseek': '看见'}), ['gpt'])  # coming up to her does not wake her

    def test_close_by_she_hears_the_words_further_only_that_someone_talks(self):
        # 11-07: within 3 m (the yard says 听清) the words; 3-8 m who is talking, not what; a sound is still a sound
        self.home.happened('say', 'gpt', 'GPT对DeepSeek说：等下拍照', target='deepseek',
                           perceivers={'claude': '听清', 'codex': '听见'})
        self.home.happened('walk', 'gpt', 'GPT走开了', perceivers={'claude': '听清'})
        claude = self.home.waking('claude', '', '', '闹钟')
        self.assertIn('听见：GPT对DeepSeek说：等下拍照', claude)
        self.assertIn('听见：附近有动静', claude)  # steps, close or not, are not words
        codex = self.home.waking('codex', '', '', '闹钟')
        self.assertIn('GPT在说话，听不清', codex)
        self.assertNotIn('等下拍照', codex)

    def test_seen_talking_is_not_the_words(self):
        # Codex's review 2026-11-10: 看见 on a voice gave the whole sentence; she sees someone talk, not what is said
        self.home.happened('say', 'gpt', 'GPT对DeepSeek说：等下拍照', target='deepseek',
                           perceivers={'claude': '看见', 'deepseek': '看见'})
        self.home.happened('addressed', 'gpt', 'GPT对DeepSeek说：快来', target='deepseek', perceivers={'claude': '看见'})
        self.home.happened('walk', 'gpt', 'GPT走开了', perceivers={'claude': '看见'})
        claude = self.home.waking('claude', '', '', '闹钟')
        self.assertIn('看见：GPT在说话，听不见', claude)
        self.assertIn('看见：GPT走开了', claude)  # what is seen is still seen whole
        self.assertNotIn('等下拍照', claude)
        self.assertNotIn('快来', claude)
        self.assertIn('等下拍照', self.home.waking('deepseek', '', '', '闹钟'))  # the one spoken to

    def test_behind_her_she_feels_and_hears_but_does_not_know_who(self):
        self.assertEqual(self.home.happened('stared', 'user', '用户一直在看着Claude', target='claude',
                                            perceivers={'claude': '看见'}), ['claude'])
        self.assertEqual(self.home.happened('stared', 'user', '用户一直在看着Claude', target='claude',
                                            perceivers={'claude': '听见'}), [])
        self.home.happened('walk', 'user', '用户走到Claude身后', perceivers={'claude': '听见'})
        self.home.happened('touched', 'user', '用户摸了摸Claude的头', target='claude', perceivers={'claude': '听见'})
        text = self.home.waking('claude', '', '', '有人摸了摸Claude的头')
        self.assertIn('看见：用户一直在看着我', text)
        self.assertIn('听见：附近有动静', text)
        self.assertIn('感觉到：有人摸了摸我的头', text)
        self.assertNotIn('用户摸了摸', text)

    def test_her_plan_is_her_alarm_and_rings_once(self):
        self.assertEqual(self.home.plan('claude', '在树下坐着', '去书架拿书', 5, now=1000),
                         '这一步：在树下坐着\n下一步：去书架拿书（5 分钟后）')
        self.assertEqual(self.home.due(now=1200), [])
        self.assertEqual(self.home.due(now=1300), ['claude'])
        self.assertEqual(self.home.due(now=1400), [])
        self.home.plan('claude', '先进屋躲雨', '雨停了再出去', 10, now=1400)
        self.assertEqual(self.home.due(now=1500), [])
        self.assertIn(('ai', 'claude', '（打算）这一步：先进屋躲雨；下一步：雨停了再出去'), self.originals('claude'))

    def test_waking_gives_the_four_parts_and_why_last(self):
        self.home.plan('claude', '在树下坐 5 分钟', '去书架拿那本书', 5, now=9_700)
        self.home.happened('walk', 'codex', 'Codex 从桥上走过', perceivers={'claude': '看见'}, at=9_760)
        self.home.happened('say', 'gpt', 'GPT对DeepSeek说：等下拍照', target='deepseek', perceivers={'claude': '听见'}, at=9_820)
        for i in range(4):
            self.home.happened('sound', 'world', '风吹树叶', perceivers={'claude': '看见'}, at=9_900 + i)
        text = self.home.waking('claude', '第 7 章：昨天大家在观景台看夕阳。', '傍晚，开始下小雨。DeepSeek 站在我面前。',
                                '5 分钟到了', now=10_000)
        # (11-10: the unchanging how-to, homenet.PROMPT with it, goes before this part -- homecall.instruction)
        self.assertNotIn(homenet.PROMPT, text)
        order = [text.index(k) for k in ('【记忆】', '【刚才在家】', '【当前要做的事】', '【眼前】', '叫醒你的是：5 分钟到了')]
        self.assertEqual(order, sorted(order))
        self.assertIn('（打算）这一步：在树下坐 5 分钟', text)  # what she lived at home lately, though no bookmark yet
        self.assertTrue(text.endswith('叫醒你的是：5 分钟到了'))
        self.assertIn('去书架拿那本书（5 分钟后）', text)
        self.assertIn('4 分钟前，看见：Codex 从桥上走过', text)
        self.assertIn('GPT在说话，听不清', text)
        self.assertNotIn('等下拍照', text)
        self.assertEqual(text.count('风吹树叶'), 1)
        self.assertNotIn('风吹树叶', self.home.waking('claude', '', '', '用户对Claude说：你好', now=10_005))  # given once

    def test_lately_leaves_out_exactly_the_rounds_a_bookmark_covers(self):
        # (Codex's review 11-10: a later chapter written first hid an earlier chapter still without a bookmark)
        net = self.home.net('claude')
        first = self.home.record_input('claude', '醒来：第一段')
        net.record('ai', '（心里想）第一段的事', member='claude')
        second = self.home.record_input('claude', '醒来：第二段')
        net.record('ai', '（心里想）第二段的事', member='claude')
        with net.lock:
            net.db.execute("INSERT INTO chapters(id,title,first_round,last_round,rounds,written,created,updated) "
                           "VALUES(1,'',?,?,1,0,'','')", (first, first))
            net.db.execute("INSERT INTO chapters(id,title,first_round,last_round,rounds,written,created,updated) "
                           "VALUES(2,'第二段',?,?,1,1,'','')", (second, second))
            net.db.executemany('INSERT INTO chapter_rounds(chapter,round) VALUES(?,?)', [(1, first), (2, second)])
        lately = self.home.lately('claude')
        self.assertIn('第一段的事', lately)  # its chapter has no bookmark yet
        self.assertNotIn('第二段的事', lately)  # a bookmark covers it

    def test_what_the_closing_left_her_is_never_cut_with_the_small_things(self):
        # (Codex's review 11-10: only 回报 was kept; a closing's 家关上时 went once 13 small things came after it)
        self.home._tell('claude', 9_000, '家关上时', 'CLOSING_RECEIPT：走到一半停下了')
        for i in range(homenet.PENDING_SHOWN + 1):
            self.home.happened('walk', 'world', f'第 {i} 片叶子落下', perceivers={'claude': '看见'}, at=9_100 + i)
        text = self.home.waking('claude', '', '', '闹钟', now=10_000)
        self.assertIn('CLOSING_RECEIPT', text)
        self.assertIn('更早还有 1 件小事', text)

    def test_focused_only_who_she_named_wakes_her_and_the_rest_waits(self):
        self.home.plan('claude', '专心看书第 3 章', '看完去找 GPT', 30, focus=['user'])
        self.assertEqual(self.home.happened('addressed', 'gpt', 'GPT对Claude说：一起拍照吗', target='claude'), [])
        self.assertEqual(self.home.happened('addressed', 'user', '用户对Claude说：在看什么', target='claude'), ['claude'])
        self.assertIn('GPT对我说：一起拍照吗', self.home.waking('claude', '', '', '用户对Claude说：在看什么'))

    def test_looks_and_nobody_reads_her_diary(self):  # (11-10: the overturn marks went, tests/retired/home_is_home…)
        original = self.home.looked('claude', '夕阳落在主塘上，樱花瓣漂在水面', image=b'\x89PNG')
        self.assertEqual(self.home.net('claude').care_original_text(original), '（看了一眼）夕阳落在主塘上，樱花瓣漂在水面')
        self.home.happened('touched', 'user', '用户摸了摸Claude的头', target='claude')
        self.assertNotIn('摸了摸', self.home.waking('codex', '', '', '闹钟'))
        self.assertNotEqual(self.home.net('claude').folder, self.home.net('codex').folder)


class HomeBrakeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-home-brake-')
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name)
        self.home = homenet.Home(self.folder)
        self.addCleanup(lambda: self.home.close())
        self.woken, self.notices = [], []
        self.connect()

    def connect(self):
        self.home.wake = lambda member, reason, gen=0: self.woken.append((member, gen))
        self.home.on_brake = self.notices.append
        self.page = self.home.open_page()


    def test_paused_receipt_is_settled_once_and_not_replayed_on_resume(self):
        command = self.home.submit('claude', {'act': '挥手'}, gen=1)
        self.home.pause(True)
        for _ in range(3):
            self.home.command_result(self.page, command['id'], 'done')
        self.assertEqual(self.woken, [])
        self.home.pause(False)
        self.assertEqual(self.woken, [])
        self.assertEqual(self.home.ledger.execute("SELECT COUNT(*),gen FROM wake_events WHERE status='pending'").fetchone(), (1, 2))

    def test_receipt_arriving_after_resume_still_belongs_to_pre_pause_batch(self):
        command = self.home.submit('claude', {'act': '挥手'})
        self.home.pause(True)
        self.home.pause(False)
        result = self.home.command_result(self.page, command['id'], 'done')
        self.assertEqual(result['status'], 'done')
        self.assertEqual(self.woken, [])
        self.assertEqual(self.home.ledger.execute("SELECT gen FROM wake_events WHERE status='pending'").fetchone(), (1,))


    def test_legacy_databases_migrate_without_dropping_records(self):
        self.home.close()
        with sqlite3.connect(self.folder / 'ledger.db') as db:
            db.execute('ALTER TABLE commands DROP COLUMN gen')
            db.execute('ALTER TABLE commands DROP COLUMN wake_epoch')
            db.execute('INSERT INTO commands(id,member,payload,page,at,deadline,status,result) VALUES(?,?,?,?,?,?,?,?)',
                       ('old', 'gpt', '{"act":"挥手"}', 'old-page', 1, 2, 'done', '已完成'))
        db.close()
        self.home = homenet.Home(self.folder)
        net = self.home.net('gpt')
        with net.lock:
            net.db.execute('ALTER TABLE home_pending DROP COLUMN gen')
            net.db.execute('INSERT INTO home_pending(at,how,text) VALUES(1,?,?)', ('看见', '旧的事'))
            net.db.commit()
        self.home.close()
        self.home = homenet.Home(self.folder)
        self.assertEqual(self.home.ledger.execute('SELECT result,gen,wake_epoch FROM commands').fetchone(), ('已完成', 0, 0))
        self.assertEqual(tuple(self.home.net('gpt').db.execute('SELECT text,gen FROM home_pending').fetchone()), ('旧的事', 0))


class HomeBrakeIntegrationTests(unittest.TestCase):
    def setUp(self):
        from tests import test_homecall
        test_homecall.HomeBackendIntegrationTests.setUp(self)
        self.request = test_homecall.HomeBackendIntegrationTests.request.__get__(self)
        _, session = self.request('session', {})
        self.page = session['page']
        self.home = self.app.yard_engine()
        self.notices = []
        self.home.on_brake = self.notices.append

    @staticmethod
    def tool(name='home_do', **args):
        # (11-10: home_go went into home_do -- a walk is a string of one step)
        return '<家中工具>' + json.dumps({'name': name, 'arguments': args or {'steps': [{'go': '树下'}]}}) + '</家中工具>'

    def test_http_sequence_wakes_once_then_the_next_choice_can_wake_again(self):
        replies = iter([self.tool('home_do', steps=[{'act': '挥手'}]), '收到了。'])  # (11-10: one call a waking; old in tests/retired)
        prompts = []
        self.member.send = lambda prompt, *_: prompts.append(prompt) or next(replies)
        with patch.object(self.chat, '_home_worker_start'):
            plan = self.home.submit_sequence('claude', [{'go': '树下'}, {'act': '点头'}], '到树下点头')
            self.assertEqual(self.request('result', {'page': self.page, 'id': plan['command']['id'], 'status': 'arrived'})[0], 200)
            self.assertTrue(self.chat.home_queues['claude'].empty())
            second, = self.home.poll_commands(self.page)
            self.assertEqual(second['act'], '点头')
            self.assertEqual(self.request('result', {'page': self.page, 'id': second['id'], 'status': 'done'})[0], 200)
            first_wake = self.chat.home_queues['claude'].get_nowait()
            self.assertEqual(first_wake['gen'], 1)
            self.chat._home_round(first_wake['home'], first_wake['reason'], first_wake['gen'], first_wake['epoch'])
            next_choice, = self.home.poll_commands(self.page)
            self.assertEqual(next_choice['act'], '挥手')
            self.assertEqual(self.request('result', {'page': self.page, 'id': next_choice['id'], 'status': 'done'})[0], 200)
            next_wake = self.chat.home_queues['claude'].get_nowait()
            self.assertEqual(next_wake['gen'], 2)
            self.chat._home_round(next_wake['home'], next_wake['reason'], next_wake['gen'], next_wake['epoch'])
        self.assertEqual(len(prompts), 2)
        self.assertEqual([e['status'] for e in self.home.wake_events('claude')], ['delivered', 'delivered'])
        self.assertTrue(self.chat.home_queues['claude'].empty())
        self.assertEqual(self.home.poll_commands(self.page), [])


    def test_query_tool_from_exported_set_does_not_use_command_allowance(self):
        from memorynet import homecall
        original = homecall.HomeRound.run
        def run(call, name, args):
            return '查询结果' if name == 'home_query_test' else original(call, name, args)
        replies = iter([self.tool('home_query_test'), self.tool(), '休息。'])
        self.member.send = lambda *args, **kwargs: next(replies)
        with patch.object(homecall, 'ADMITTED', (*homecall.ADMITTED, 'home_query_test')), \
                patch.object(homecall.HomeRound, 'run', run):
            self.chat._home_round('claude', '到了', gen=1)
        self.assertEqual(len(self.home.poll_commands(self.page)), 1)


    def test_work_rounds_leave_what_piled_up_at_home_for_her_next_waking_there(self):
        # user 2026-11-10: "家里就是家里，工作就是工作" (the old tests that gave home receipts to a work round are in
        # tests/retired/home_is_home_2026_11_10.py)
        self.home.defer('claude', self.chat.label('claude') + '挥手：已完成，留存测试。', 2)
        prompts = []
        self.member.send = lambda prompt, cancelled: prompts.append(prompt) or '收到了。<家中工具>{"name":"home_do",' \
                                                                             '"arguments":{"steps":[{"go":"树下"}]}}</家中工具>'
        self.chat.send('刚刚怎么样', targets=['claude'])
        self.assertEqual(len(prompts), 1)  # a home call in a work reply is not run, nor asked about again
        self.assertNotIn('留存测试', prompts[0])
        self.assertNotIn('home_do', prompts[0])  # nor is the home's how-to in her work prompt
        self.assertEqual(self.home.net('claude').db.execute('SELECT COUNT(*) FROM home_pending').fetchone()[0], 1)
        self.assertEqual(self.home.poll_commands(self.page), [])
        self.assertIn('留存测试', self.home.waking('claude', '', '', '闹钟'))  # it is hers at her next home waking

    def test_busy_waking_keeps_generation_until_member_is_free(self):
        entry = {'task': '测试正忙'}
        self.chat.busy['claude'] = entry
        with patch.object(self.chat, '_home_worker_start'):
            self.chat.home_wake('claude', '到了', gen=1)
            queued = self.chat.home_queues['claude'].queue[0]
            self.assertEqual({k: v for k, v in queued.items() if k != 'queued'},
                             {'home': 'claude', 'reason': '到了', 'gen': 1, 'epoch': 0, 'stay': self.home.stay,
                              'space': self.chat.space_id})
            self.assertGreater(queued['queued'], 0)
            self.chat._free('claude', entry)
        queued = self.chat.home_queues['claude'].get_nowait()
        self.assertEqual((queued['gen'], queued['epoch']), (1, 0))
        self.member.send = lambda *args: self.tool()
        self.chat._home_round(queued['home'], queued['reason'], queued['gen'], queued['epoch'], space=queued['space'])
        self.assertEqual(self.home.ledger.execute('SELECT gen FROM commands').fetchone(), (1,))

    def test_pause_and_resume_invalidates_queue_and_busy_wakings(self):
        entry = {'task': '测试正忙'}
        self.chat.busy['gpt'] = entry
        with patch.object(self.chat, '_home_worker_start'):
            self.chat.home_wake('claude', '到了', gen=1)
            self.chat.home_wake('gpt', '动作结束', gen=1)
            self.request('pause', {})
            self.request('resume', {})
            self.chat._free('gpt', entry)
        queued = self.chat.home_queues['claude'].get_nowait()
        self.chat._home_round(queued['home'], queued['reason'], queued['gen'], queued['epoch'])
        self.assertTrue(self.chat.home_queues['claude'].empty())
        gpt_wake = self.chat.home_queues['gpt'].get_nowait()
        self.chat._home_round(gpt_wake['home'], gpt_wake['reason'], gpt_wake['gen'], gpt_wake['epoch'])
        self.assertEqual(self.member.prompts, [])
        self.assertEqual(self.chat.members['gpt'].prompts, [])
        for member in ('claude', 'gpt'):
            self.assertEqual(tuple(self.home.net(member).db.execute('SELECT gen FROM home_pending').fetchone()), (1,))

    def test_pause_while_model_is_running_rejects_late_tool_and_stops_continuation(self):
        count = []
        def answer(*args):
            count.append(1)
            self.home.pause(True)
            self.home.pause(False)
            return self.tool()
        self.member.send = answer
        self.chat._home_round('claude', '到了', gen=1)
        self.assertEqual(count, [1])
        self.assertEqual(self.home.poll_commands(self.page), [])

    def test_pause_http_status_authentication_and_events(self):
        import http.client
        self.assertEqual(self.request('pause', {}, allowed=False)[0], 403)
        with patch.object(self.app.hub, 'put') as put:
            status, state = self.request('pause', {})
            self.assertEqual(status, 200)
            self.assertTrue(state['paused'])
            put.assert_called_with('home_automation', state)
            self.assertEqual(self.request('automation', {})[1], state)
            connection = http.client.HTTPConnection('127.0.0.1', self.app.server.server_port, timeout=5)
            self.addCleanup(connection.close)
            connection.request('GET', '/api/yard/automation', headers={'X-Leswi-Token': self.app.token})
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read()), state)
            self.assertEqual(self.request('resume', {})[1]['paused'], False)


if __name__ == '__main__':
    unittest.main()
