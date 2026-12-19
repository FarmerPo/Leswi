"""A woken member answers with her own body (homecall.py; prepared 2026-11-07, not wired in yet)."""
import pathlib
import tempfile
import unittest
import concurrent.futures
import http.client
import json
import threading
import time
from unittest.mock import patch

from memorynet import homecall, homenet
from memorynet import web
from memorynet.groupchat import GroupChat

ACTIONS = ['挥手', '点头', '害羞', '坐下']


class HomeCallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-homecall-')
        self.addCleanup(temp.cleanup)
        self.home = homenet.Home(pathlib.Path(temp.name))
        self.addCleanup(self.home.close)
        self.page = self.home.open_page()

    def test_walking_steps_never_wake_anyone(self):
        for step in range(8):
            self.assertEqual(self.home.happened('step', 'claude', 'Claude走了一小步',
                                              perceivers={'gpt': '看见', 'codex': '听见'}), [])

    def test_others_small_movements_and_words_are_kept_without_waking(self):
        for kind, text, target in [('act', 'Claude挥了挥手', ''), ('step', 'Claude路过', ''),
                                   ('say', 'Claude在自言自语', ''), ('addressed', 'Claude对DeepSeek说：早', 'deepseek')]:
            self.assertEqual(self.home.happened(kind, 'claude', text, target=target,
                                              perceivers={'gpt': '看见', 'codex': '听见'}),
                             ['deepseek'] if kind == 'addressed' else [])
        self.assertIn('Claude路过', self.home.waking('gpt', '', '', '闹钟'))

    def test_names_are_not_listed_but_a_wrong_one_comes_back_with_a_few_candidates(self):
        # user 2026-11-09: no names in the instructions, and not a bare "no such action" either -- a few candidates,
        # never the whole list, and never one played for her.
        for action in ACTIONS:  # (11-10: home_act went into home_do)
            self.assertNotIn(action, json.dumps(homecall.tools(ACTIONS), ensure_ascii=False))
            self.assertNotIn(action, homenet.PROMPT + homecall.instruction())
        library = homecall.actions(pathlib.Path(homecall.__file__).resolve().parent / 'webui' / 'yard' / 'motions_lib.js')
        call = homecall.HomeRound(self.home, 'gpt', library)
        wrong = call.run('home_do', {'steps': [{'act': '飞走'}]})
        self.assertIn('没有这个动作', wrong)
        for action in library:
            self.assertNotIn(action, wrong)  # nothing like it: no list to pick from
        near = call.run('home_do', {'steps': [{'act': '挥挥'}]})
        self.assertIn('没有这个动作', near)
        self.assertIn('挥手', near)  # a near miss comes back with what it could have been
        self.assertLessEqual(len([n for n in library if n in near]), 5)  # a few, not the library
        self.assertNotIn('点头', near)  # and not the rest of it either
        self.assertEqual(call.out, [])  # neither one was submitted
        self.assertNotIn('home_look', homecall.instruction())  # (11-10: home_say, home_plan opened; old one in tests/retired)
        for opened in ('home_say', 'home_plan'):
            self.assertIn(opened, homecall.instruction())
            self.assertIn(opened, homecall.ADMITTED)
        self.assertNotIn('home_look', homecall.ADMITTED)

    def test_the_yard_library_gives_actions_and_leaves_the_base_layer_underneath(self):
        library = pathlib.Path(homecall.__file__).resolve().parent / 'webui' / 'yard' / 'motions_lib.js'
        names = homecall.actions(library)
        self.assertIn('挥手', names)
        self.assertGreater(len(names), 10)
        for underneath in ('待机', '蹲着', '女走', '女走B', '普通走', '旧版走路', '原样走'):
            self.assertNotIn(underneath, names)  # what she does underneath, not something she picks
        call = homecall.HomeRound(self.home, 'gpt', names)
        self.assertIn('没有这个动作', call.run('home_do', {'steps': [{'act': '女走'}]}))
        self.assertEqual(call.out, [])

    def test_a_name_she_got_wrong_is_kept_in_a_log(self):
        call = homecall.HomeRound(self.home, 'gpt', ACTIONS)
        call.run('home_do', {'steps': [{'act': '飞走'}]})
        call.run('home_do', {'steps': [{'act': '挥挥'}]})
        log = self.home.folder / 'yard_motion_misses.jsonl'
        lines = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
        self.assertEqual([line['name'] for line in lines], ['飞走', '挥挥'])
        self.assertEqual(lines[0]['member'], 'gpt')
        self.assertIn('at', lines[0])

    def test_asking_what_she_can_do_submits_nothing_and_wakes_nobody(self):
        wakes = []
        self.home.wake = lambda member, reason: wakes.append(member)
        call = homecall.HomeRound(self.home, 'claude', homecall.actions(
            pathlib.Path(homecall.__file__).resolve().parent / 'webui' / 'yard' / 'motions_lib.js'))
        answer = call.run('home_find', {'what': '跟人打招呼'})
        self.assertIn('打招呼', answer)
        self.assertIn('最多回 5 个', answer)
        hugging = call.run('home_find', {'what': '抱'})
        listed = [line for line in hugging.splitlines() if line.startswith('- ')]
        self.assertTrue(1 <= len(listed) <= 5)  # at most five at once
        self.assertIn('（亲近）', hugging)  # each with its one line and its category
        self.assertIn('没找到', call.run('home_find', {'what': '飞上天'}))
        self.assertIn('错误', call.run('home_find', {}))
        self.assertEqual(call.out, [])  # a question, not a command
        self.assertEqual(wakes, [])
        self.assertEqual(self.home.poll_commands(self.page), [])

    def test_her_plan_carries_on_step_by_step_and_walking_wakes_her_on_arrival(self):
        # 11-07, the user's example: scenery for 5 minutes, then go and talk with DeepSeek.
        gpt = homecall.HomeRound(self.home, 'gpt', ACTIONS, perceivers=lambda: {'deepseek': '看见'})
        gpt.run('home_plan', {'step': '看风景', 'next': '去找 DeepSeek 聊天', 'after_minutes': 5})
        self.home.plan('gpt', '看风景', '去找 DeepSeek 聊天', 5, now=1000)
        self.assertEqual(self.home.due(now=1301), ['gpt'])
        self.assertIn('下一步：去找 DeepSeek 聊天', self.home.waking('gpt', '', '', '5 分钟到了', now=1301))
        self.assertIn('已提交', gpt.run('home_do', {'steps': [{'go': 'deepseek'}]}))
        self.assertEqual(gpt.out[-1], {'go': 'deepseek', 'id': gpt.out[-1]['id'], 'member': 'gpt', 'status': 'submitted'})
        wakes = []
        self.home.wake = lambda member, reason: wakes.append(member)
        self.home.command_result(self.page, gpt.out[-1]['id'], 'arrived', 'GPT走到了DeepSeek面前',
                                 perceivers={'deepseek': '看见'})
        self.assertEqual(wakes, ['gpt'])  # only the issuer wakes on arrival
        self.assertTrue(self.home.waking('gpt', '', '', '我走到了DeepSeek面前', now=1331).endswith('我走到了DeepSeek面前'))
        self.home.waking('deepseek', '', '', '')  # (what she saw of GPT coming, told)
        gpt.run('home_say', {'text': '在干嘛呢？', 'to': 'deepseek'})  # spoken to: DeepSeek is woken, reads it about 我
        self.assertIn('GPT对我说：在干嘛呢？', self.home.waking('deepseek', '', '', 'GPT对DeepSeek说：在干嘛呢？'))

    def test_what_she_chose_is_carried_out_and_told_to_who_can_perceive_it(self):
        call = homecall.HomeRound(self.home, 'claude', ACTIONS, perceivers=lambda: {'codex': '听见', 'gpt': '看见'})
        self.assertIn('已提交', call.run('home_do', {'steps': [{'act': '害羞', 'target': 'user'}]}))
        command = call.out[-1]
        self.assertEqual(self.home.recent(), [])  # submitting is not an action that happened
        self.home.command_result(self.page, command['id'], 'done', '动作回报测试', perceivers={'codex': '听见', 'gpt': '看见'})
        self.assertIn('没有这个动作', call.run('home_do', {'steps': [{'act': '飞走'}]}))
        self.assertEqual(call.run('home_say', '{"text": "别摸啦", "to": "user"}'), '说了。')
        self.assertEqual(self.home.happened('addressed', 'gpt', 'GPT对Claude说：你好', target='claude'), ['claude'])
        self.assertIn('没有这个工具', call.run('home_look', {'what': '夕阳'}))  # (11-10: not opened, its part went)
        self.assertEqual(call.run('home_plan', {'step': '先坐回树下', 'next': '等大家来拍照', 'after_minutes': 5}),
                         '记下了，5 分钟后叫醒你。')
        self.assertEqual(call.out, [dict(act='害羞', target='user', id=command['id'], member='claude', status='submitted'),
                                    {'say': '别摸啦', 'to': 'user'}])
        claude = self.home.waking('claude', '', '', '闹钟')
        self.assertIn('下一步：等大家来拍照（5 分钟后）', claude)
        self.assertIn('动作回报测试', claude)
        gpt = self.home.waking('gpt', '', '', '闹钟')
        self.assertIn('看见：Claude做动作害羞', gpt)
        self.assertNotIn('已完成', gpt)
        self.assertNotIn('动作回报测试', gpt)
        self.assertIn('看见：Claude在说话，听不见', gpt)  # GPT sees her talk; not heard, not the words (11-10)
        self.assertNotIn('别摸啦', gpt)
        codex = self.home.waking('codex', '', '', '闹钟')  # Codex, behind: a voice she knows
        self.assertNotIn('做动作害羞', codex)
        self.assertNotIn('动作回报测试', codex)
        self.assertIn('听见：Claude在说话，听不清', codex)
        self.assertNotIn('别摸啦', codex)

    def test_focused_she_is_woken_only_by_who_she_said(self):
        # 11-07, the user: reading, at the computer, thinking hard -- she may ask not to be disturbed, her own choice
        call = homecall.HomeRound(self.home, 'claude', ACTIONS)
        # (user 11-14: the world -- daylight and dark -- is on the list by default, like the user; old expectation was
        # 用户 alone. Leaving it out keeps it out, as before.)
        self.assertEqual(call.run('home_plan', {'step': '专心看书第 3 章', 'next': '看完去找 GPT', 'after_minutes': 30,
                                                'focus': True}), '记下了，30 分钟后叫醒你；专心期间可叫醒你的是 用户、天亮天黑；用户在院子里的广播也会叫醒你。')
        self.assertEqual(self.home.happened('weather', 'world', '天黑了', perceivers={'claude': '看见'}), ['claude'])
        self.home.take_pending('claude')
        call.run('home_plan', {'step': '专心看书第 3 章', 'next': '看完去找 GPT', 'after_minutes': 30, 'focus': True,
                               'except': ['user']})
        self.assertEqual(self.home.happened('addressed', 'gpt', 'GPT对Claude说：一起拍照吗', target='claude'), [])
        self.assertEqual(self.home.happened('weather', 'world', '开始下雨', perceivers={'claude': '看见'}), [])
        self.assertEqual(self.home.happened('addressed', 'user', '用户对Claude说：在看什么', target='claude'), ['claude'])
        text = self.home.waking('claude', '', '', '用户对Claude说：在看什么')
        self.assertIn('GPT对我说：一起拍照吗', text)  # kept, given now
        self.assertIn('开始下雨', text)
        call.run('home_plan', {'step': '跟用户聊天'})  # a new plan without focus: anyone wakes her again
        self.assertEqual(self.home.happened('addressed', 'gpt', 'GPT对Claude说：好了吗', target='claude'), ['claude'])


    def test_concurrent_duplicate_receipts_and_late_success_settle_only_once(self):
        wakes = []
        self.home.wake = lambda member, reason: wakes.append(member)
        call = homecall.HomeRound(self.home, 'claude', ACTIONS)
        call.run('home_do', {'steps': [{'go': '不存在的目标'}]})
        command = call.out[-1]['id']
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(lambda _: self.home.command_result(self.page, command, 'failed', '目标不存在'), range(3)))
        self.assertEqual(sum(r['accepted'] for r in results), 1)
        late = self.home.command_result(self.page, command, 'arrived')
        self.assertFalse(late['accepted'])
        self.assertEqual(late['status'], 'failed')
        self.assertIn('目标不存在', late['result'])
        self.assertEqual(wakes, ['claude'])

    def test_progress_wrong_session_and_mismatched_result_cannot_wake(self):
        wakes = []
        self.home.wake = lambda member, reason: wakes.append(member)
        command = self.home.submit('gpt', {'go': '树下'})['id']
        for _ in range(5):
            self.assertFalse(self.home.command_result(self.page, command, 'step')['accepted'])
        for page, key, status in [('fake', command, 'arrived'), (self.page, 'fake', 'arrived'),
                                   (self.page, command, 'done'), (self.page, command, 'unknown')]:
            with self.assertRaises(ValueError):
                self.home.command_result(page, key, status)
        self.assertEqual(wakes, [])
        self.assertEqual(len(self.home.poll_commands(self.page)), 1)


    def test_unconnected_page_and_bad_arguments_do_not_submit(self):
        self.home.close_page(self.page)
        call = homecall.HomeRound(self.home, 'gpt', ACTIONS)
        self.assertIn('未连接', call.run('home_do', {'steps': [{'go': '树下'}]}))
        self.assertIn('错误', call.run('home_go', '[]'))
        self.assertIn('错误', call.run('home_move', {'what': '椅子', 'to': '树下', 'turn': float('inf')}))
        self.assertEqual(call.out, [])


class HomeBackendIntegrationTests(unittest.TestCase):
    def setUp(self):
        from tests.test_caretaker import FakeModels
        from tests.test_groupchat import FakeMember
        temp = tempfile.TemporaryDirectory(prefix='leswi-home-backend-')
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name)
        patcher = patch.object(web, 'data_dir', return_value=self.folder)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.member = FakeMember('claude', reply='收到回报，先休息。')
        self.chat = GroupChat(folder=self.folder / 'work', members={'claude': self.member, 'gpt': FakeMember('gpt')},
                              models=FakeModels())
        self.app = web.WebApp(self.chat)
        def close():
            self.chat.close()
            if self.app._homenet:
                self.app._homenet.close()
        self.addCleanup(close)
        # (11-14: opening the home wakes each one once, "我回到了家" -- tests/test_home_user_wake.py; left out here, where
        # what is checked is that a receipt wakes only its issuer)
        patcher = patch('memorynet.homeuser.welcome', return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app.serve()
        self.addCleanup(self.app.server.server_close)
        self.addCleanup(self.app.server.shutdown)

    def request(self, path, body, allowed=True):
        connection = http.client.HTTPConnection('127.0.0.1', self.app.server.server_port, timeout=5)
        try:
            connection.request('POST', '/api/yard/' + path, json.dumps(body).encode(),
                               {'X-Leswi-Token': self.app.token} if allowed else {})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_http_submission_receipt_wakes_only_issuer_in_home_net(self):
        status, session = self.request('session', {})
        self.assertEqual(status, 200)
        self.assertIn('挥手', self.chat.home_actions)  # loaded from the actual served yard library
        command_tag = '<家中工具>{"name":"home_do","arguments":{"steps":[{"go":"树下"}]}}</家中工具>'
        replies = iter([command_tag])
        self.member.send = lambda *args, **kwargs: next(replies)
        # (11-10: a home call is run in a home waking only; a work reply's is not -- "家里就是家里，工作就是工作")
        self.chat._home_round('claude', '用户对Claude说：去树下')
        status, pending = self.request('poll', {'page': session['page']})
        self.assertEqual(status, 200)
        self.assertEqual(len(pending['commands']), 1)
        command = pending['commands'][0]
        done = threading.Event()
        prompts = []
        def answer(prompt, cancelled):
            prompts.append(prompt)
            done.set()
            return '我到了。'
        self.member.send = answer
        receipt = {'page': session['page'], 'id': command['id'], 'status': 'arrived', 'member': 'gpt'}
        for _ in range(3):
            self.assertEqual(self.request('result', receipt)[0], 200)
        self.assertTrue(done.wait(5))
        self.chat._stop_calls()
        self.assertEqual(len(prompts), 1)
        self.assertIn('已到达', prompts[0])
        self.assertEqual(self.chat.members['gpt'].prompts, [])
        with self.chat.net.lock:
            self.assertEqual(self.chat.net.db.execute('SELECT COUNT(*) FROM originals').fetchone()[0], 0)
        with self.chat.home_backend.net('claude').lock:
            net = self.chat.home_backend.net('claude')
            # (11-10: not said aloud, so her thought -- the old assertion is in tests/retired)
            self.assertIn('（心里想）我到了。', [net.care_original_text(r[0]) for r in net.db.execute('SELECT id FROM originals')])

    def test_words_at_home_wake_her_and_her_answer_reaches_the_home(self):
        # User 2026-11-10 (second piece): what the user says to her in the open home wakes her in her home net, and what
        # she answers shows over her head in the home window -- it comes with the window's next poll, once.
        _, session = self.request('session', {})
        done, prompts = threading.Event(), []
        def answer(prompt, cancelled):
            prompts.append(prompt)
            done.set()
            return '我在这儿呢。'
        self.member.send = answer
        self.assertEqual(self.request('happened', {'kind': 'addressed', 'target': 'claude', 'text': '在干嘛呢',
                                                   'perceivers': {'claude': '听清'}})[0], 200)
        self.assertTrue(done.wait(5))
        self.chat._stop_calls()
        self.assertEqual(len(prompts), 1)
        self.assertIn('用户对我说：在干嘛呢', prompts[0])  # what reached her, in her own words' person
        self.assertIn('叫醒你的是：用户在家里对你说话', prompts[0])
        self.assertEqual(self.chat.members['gpt'].prompts, [])  # nobody else was woken
        with self.chat.net.lock:  # not a work round: nothing in the work net
            self.assertEqual(self.chat.net.db.execute('SELECT COUNT(*) FROM originals').fetchone()[0], 0)
        net = self.chat.home_backend.net('claude')
        with net.lock:  # (11-10: words not said with home_say are her thoughts, not shown -- old ones in tests/retired)
            self.assertIn('（心里想）我在这儿呢。', [net.care_original_text(r[0]) for r in net.db.execute('SELECT id FROM originals')])
        status, polled = self.request('poll', {'page': session['page']})
        self.assertEqual((status, polled['said']), (200, []))
        # A stale page is not given it, and a new home window does not get what was said while none was open.
        self.app.on_engine_event('yard_reply', {'member': 'claude', 'text': '还在吗'})
        self.assertNotIn('还在吗', json.dumps(self.request('poll', {'page': 'stale'})[1], ensure_ascii=False))
        _, again = self.request('session', {'previous': session['page'], 'destroyed': True})
        self.assertEqual(self.request('poll', {'page': again['page']})[1]['said'], [])

    def test_session_refuses_a_stopped_list_of_the_wrong_kind(self):
        for wrong in (False, 0, '', {}, None, 'page', [''], [1], ['p'] * 21):
            self.assertEqual(self.request('session', {'stopped': wrong})[0], 400, wrong)
        self.assertEqual(self.request('session', {})[0], 200)
        self.assertEqual(self.request('session', {'stopped': []})[0], 200)
        self.assertEqual(self.request('session', {'stopped': ['some-old-page']})[0], 200)

    def test_session_auth_disconnect_settings_and_speech_protection(self):
        self.assertEqual(self.request('session', {}, allowed=False)[0], 403)
        self.assertEqual(self.request('session', [])[0], 400)
        _, session = self.request('session', {})
        spoken = []  # (11-10: words to her wake her now; the old "must not wake" is in tests/retired)
        self.chat.home_wake = lambda member, reason, gen=0: spoken.append((member, reason, gen))
        self.assertEqual(self.request('happened', {'kind': 'addressed', 'target': 'claude', 'text': '你好'})[0], 200)
        self.assertEqual(spoken, [('claude', '用户在家里对你说话', 0)])
        wakes = []
        self.chat.home_wake = lambda member, reason: wakes.append(member)
        self.chat.home_tool('claude', 'home_do', {'steps': [{'act': '挥手'}]})
        self.assertEqual(self.request('disconnect', {'page': 'stale'})[0], 200)
        self.assertEqual(wakes, [])
        self.assertEqual(self.request('disconnect', {'page': session['page']})[0], 200)
        self.assertEqual(wakes, [])
        self.assertEqual(self.app.yard_engine().wake_events('claude')[0]['reason'], 'result_unknown')
        self.app.yard_engine().release_page_wakes(session['page'])
        self.assertEqual(wakes, ['claude'])
        with patch.object(self.app, 'settings', return_value={'ok': True}):
            self.app.act('settings', {'values': {'home_command_timeout': 45}})
        self.assertEqual(self.app.yard_engine().command_timeout, 45)
        with patch.object(self.app, 'settings', return_value={}):
            with self.assertRaises(ValueError):
                self.app.act('settings', {'values': {'home_command_timeout': 0}})

    def test_code_examples_are_not_executed_and_busy_member_receives_deferred_waking(self):
        self.request('session', {})
        self.assertEqual(self.chat._home_tools('claude', '`<家中工具>{"name":"home_do","arguments":{"steps":[{"go":"树下"}]}}</家中工具>`'), [])
        entry = {'task': '测试正忙'}
        self.chat.busy['claude'] = entry
        with patch.object(self.chat, '_home_worker_start'):
            self.chat.home_wake('claude', '走到了')
        self.assertEqual(self.member.prompts, [])
        epoch = self.chat.home_backend.automation()['epoch']  # the real pause batch, not a guessed 0
        stay = self.chat.home_backend.stay  # (the opening of the home it was asked in: Codex's review 11-10)
        self.assertEqual(self.chat.home_queues['claude'].qsize(), 1)
        with patch.object(self.chat, '_home_worker_start'):
            self.chat._free('claude', entry)
        queued = self.chat.home_queues['claude'].get_nowait()
        self.assertGreater(queued.pop('queued'), 0)
        self.assertEqual(queued, {'home': 'claude', 'reason': '走到了', 'gen': 0, 'epoch': epoch, 'stay': stay,
                                  'space': self.chat.space_id})
        self.assertIsInstance(queued['gen'], int)  # a number carried through, not the request worded as a dict
        self.assertIsInstance(queued['epoch'], int)

    def test_woken_member_can_submit_the_next_action_without_recording_it_as_done(self):
        _, session = self.request('session', {})
        self.chat.home_wake = lambda member, reason: None
        self.chat.home_tool('claude', 'home_do', {'steps': [{'go': '树下'}]})
        command = self.app.yard_engine().poll_commands(session['page'])[0]
        self.app.yard_engine().command_result(session['page'], command['id'], 'arrived')
        tag = '<家中工具>{"name":"home_do","arguments":{"steps":[{"act":"挥手"}]}}</家中工具>'
        answers = iter([tag])  # (11-10: one call -- the yard took it and the round ended; old one in tests/retired)
        prompts = []
        def answer(prompt, cancelled):
            prompts.append(prompt)
            return next(answers)
        self.member.send = answer
        self.chat._home_round('claude', '已经走到树下。')
        pending = self.app.yard_engine().poll_commands(session['page'])
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]['act'], '挥手')
        self.assertNotEqual(command['id'], pending[0]['id'])
        self.assertEqual(pending[0]['status'], 'submitted')
        self.assertEqual(len(prompts), 1)
        self.assertFalse(self.chat.call_workers)

    def test_stopping_a_home_round_blocks_late_tool_output(self):
        _, session = self.request('session', {})
        def answer(prompt, cancelled):
            self.assertIn('claude', self.chat.home_running)
            cancelled.set()
            return '<家中工具>{"name":"home_do","arguments":{"steps":[{"go":"树下"}]}}</家中工具>'
        self.member.send = answer
        self.chat._home_round('claude', '被打断了。')
        self.assertEqual(self.app.yard_engine().poll_commands(session['page']), [])
        self.assertIn('已停止', self.chat.home_tool('claude', 'home_do', {'steps': [{'go': '树下'}]}))


if __name__ == '__main__':
    unittest.main()
