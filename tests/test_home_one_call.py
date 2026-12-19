"""At home, one waking is one call (user 2026-11-10, "在家这一轮，定下来的做法").

What is locked here:
  - the yard taking her instruction ends the round; what follows it in the same answer is not run;
  - only an answer on the spot (a refusal, what a query found, a call written so it was not understood) asks her again,
    at most twice more;
  - only home_say is heard and shown over her head; her other words are kept as her thoughts;
  - a closed home never wakes anyone (a waking asked for, one already queued, a late receipt, a recovery, a wait whose
    time passed while it was closed);
  - "go to the bed, lie down, stay five minutes": the minutes start when the last step is done and wake her once;
  - woken while her body is still under way, she can change her mind: the old one is stopped, the new one follows;
  - she is told where she is, who is near and what the places are called;
  - her effort at home goes with the home request; the work effort is never switched.

Real Home/HomeRound/GroupChat code; model answers are scripted, so this is not a real-member or real-window check.
Every database lives in the system temporary directory.
"""
import json
import pathlib
import tempfile
import time
import types
import unittest
from unittest.mock import patch

from memorynet import companion, connectors, groupchat, homecall, homenet, members, model_choices, paths, versions
from tests.test_caretaker import FakeModels
from tests.test_home_do_and_wait import ACTIONS, ScriptedMember, tool

SCENE = {'places': ['客厅', '前面空地'], 'rooms': [{'owner': 'claude', 'name': 'Claude的房间'}],
         'user': {'where': '前面空地', 'pos': [0.5, 2.0]},
         'people': [{'member': 'claude', 'where': 'Claude的房间', 'pose': '坐下', 'walking': False, 'pos': [-10.6, -6.8]},
                    {'member': 'gpt', 'where': '客厅', 'pose': '', 'walking': True, 'pos': [-10.0, -6.0]}],
         'things': [{'label': '床', 'where': 'Claude的房间'}, {'label': '沙发', 'where': '客厅'}]}


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-home-one-call-', dir=tempfile.gettempdir())
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name)
        for target in (paths, groupchat):
            patcher = patch.object(target, 'APP_DATA' if target is paths else 'data_dir',
                                   self.folder if target is paths else (lambda: self.folder))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.member = ScriptedMember('Claude')
        self.chat = groupchat.GroupChat(folder=self.folder / 'work', members={'claude': self.member},
                                        models=FakeModels())
        self.addCleanup(self.chat.close)
        self.home = homenet.Home(self.folder / 'home', wake=lambda m, reason, gen=0: self.chat.home_wake(m, reason, gen))
        self.addCleanup(self.home.close)
        self.page = self.home.open_page()
        self.chat.home_backend, self.chat.home_actions = self.home, list(ACTIONS)
        patcher = patch.object(self.chat, '_home_worker_start')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.events = []
        self.chat.on_event = lambda kind, data: self.events.append((kind, dict(data)))

    def commands(self):
        return self.home.poll_commands(self.page)

    def originals(self):
        net = self.home.net('claude')
        with net.lock:
            return [net.care_original_text(r[0]) for r in net.db.execute('SELECT id FROM originals ORDER BY id')]

    def said(self):
        return [i['say'] for kind, data in self.events if kind == 'yard_output' for i in data['items'] if 'say' in i]

    def queued(self):
        items = []
        while not self.chat.home_queues['claude'].empty():
            items.append(self.chat.home_queues['claude'].get_nowait())
        return items


class OneCallTests(Base):
    def test_only_queued_user_speech_in_the_same_opening_shares_a_waking(self):
        for text in ('第一句', '第二句'):
            self.home.happened('addressed', 'user', text, target='claude')
            self.chat.home_wake('claude', '用户在家里对你说话')
        self.assertEqual(len(self.queued()), 1)
        view = self.home.take_pending('claude')
        self.assertIn('第一句', view)
        self.assertIn('第二句', view)
        self.chat.home_wake('claude', '用户在家里对你说话')
        self.chat.home_wake('claude', '用户在家里对你说话', stay=self.home.stay, space='elsewhere')
        self.assertEqual(len(self.queued()), 2)

    def test_a_waiting_poll_returns_when_speech_is_ready(self):
        from memorynet import web
        from tests.test_home_together import YardApp
        import threading
        app = YardApp(self.home)
        app.hub = type('Hub', (), {'put': lambda *a: None})()
        entered = threading.Event()
        wait = self.home.output_ready.wait
        def waiting(timeout):
            entered.set()
            return wait(timeout)
        def answer():
            entered.wait(2)
            web.WebApp.on_engine_event(app, 'yard_output', {'member': 'claude', 'items': [{'say': '到了'}]})
        worker = threading.Thread(target=answer)
        with patch.object(self.home.output_ready, 'wait', waiting):
            worker.start()
            out = app.yard_command('poll', {'page': self.page, 'wait': True})
            worker.join(3)
        self.assertTrue(entered.is_set())
        self.assertTrue(out['waited'])
        self.assertEqual(out['said'], [{'member': 'claude', 'text': '到了'}])
        self.assertFalse(app.yard_command('poll', {'page': self.page})['said'])
        self.assertTrue(self.home.submit('claude', {'go': '前门'}))
        self.assertTrue(self.home.output_ready.is_set())

    def test_the_yard_taking_it_ends_the_round_and_what_follows_is_not_run(self):
        self.member.answers.append(tool('home_say', text='我去客厅。', to='user') + tool('home_do', steps=[{'go': '客厅'}])
                                   + tool('home_say', text='这句在指令后面'))
        self.chat._home_round('claude', '用户在家里对你说话')
        self.assertEqual(len(self.member.prompts), 1)  # one call: no second one to tell her "已提交"
        self.assertEqual([c['go'] for c in self.commands()], ['客厅'])
        self.assertEqual(self.said(), ['我去客厅。'])  # said before the instruction: heard; after it: not run
        self.assertFalse(self.chat.call_workers)

    def test_a_refusal_is_answered_in_the_same_round_and_she_can_correct_it(self):
        self.member.answers.extend([tool('home_do', steps=[{'act': '挥挥'}]), tool('home_do', steps=[{'act': '挥手'}])])
        self.chat._home_round('claude', '用户在家里对你说话')
        self.assertEqual(len(self.member.prompts), 2)
        self.assertIn('没有这个动作', self.member.prompts[1])
        self.assertEqual([c['act'] for c in self.commands()], ['挥手'])

    def test_asking_again_stops_after_two_more_calls_and_says_so(self):
        brakes = []
        self.home.on_brake = brakes.append
        self.member.answers.extend([tool('home_do', steps=[{'act': '飞走'}])] * 5)
        self.chat._home_round('claude', '用户在家里对你说话')
        self.assertEqual(len(self.member.prompts), 3)
        self.assertEqual(len(brakes), 1)
        self.assertEqual(self.commands(), [])

    def test_words_only_said_aloud_end_the_round_without_another_call(self):
        self.member.answers.append(tool('home_say', text='我在呢', to='user'))
        self.chat._home_round('claude', '用户在家里对你说话')
        self.assertEqual(len(self.member.prompts), 1)
        self.assertEqual(self.said(), ['我在呢'])

    def test_speech_expression_needs_no_extra_action_or_round(self):
        from memorynet import web
        from tests.test_home_together import YardApp
        app = YardApp(self.home)
        app.hub = type('Hub', (), {'put': lambda *a: None})()
        self.member.answers.append(tool('home_say', text='我在呢', to='user', expression='smile'))
        self.chat._home_round('claude', '用户在家里对你说话')
        self.assertEqual(len(self.member.prompts), 1)
        self.assertFalse(self.commands())
        for kind, data in self.events:
            if kind == 'yard_output':
                web.WebApp.on_engine_event(app, kind, data)
        self.assertEqual(app.yard_said, [{'member': 'claude', 'text': '我在呢', 'expression': 'smile'}])

    def test_her_other_words_are_thoughts_not_speech(self):
        self.member.answers.append('外面好安静，我先不动。')
        self.chat._home_round('claude', '用户在家里对你说话')
        self.assertEqual(self.said(), [])
        self.assertFalse([d for k, d in self.events if k == 'yard_reply'])
        self.assertIn('（心里想）外面好安静，我先不动。', self.originals())
        self.assertNotIn('外面好安静，我先不动。', self.originals())  # never kept as something she said

    def test_a_call_written_the_wrong_way_is_refused_on_the_spot_not_shown(self):
        # 11-10: DeepSeek's home_find came out as raw code over her head, and nothing was done
        self.member.answers.extend(['```\n<家中工具>{"name":"home_find","arguments":{"what":"挥手"}}</家中工具>\n```',
                                    tool('home_do', steps=[{'go': '客厅'}])])
        self.chat._home_round('claude', '用户在家里对你说话')
        self.assertEqual(len(self.member.prompts), 2)
        self.assertIn('写法没认出来', self.member.prompts[1])
        self.assertEqual(self.said(), [])
        self.assertFalse(any('home_find' in t for t in self.originals()))  # not kept as her thought either
        self.assertEqual([c['go'] for c in self.commands()], ['客厅'])

    def test_a_block_whose_arguments_are_not_json_is_answered_in_the_same_round(self):
        self.member.answers.extend(['<家中工具>{name:home_go,arguments:{to:客厅}}</家中工具>', tool('home_do', steps=[{'go': '客厅'}])])
        self.chat._home_round('claude', '用户在家里对你说话')
        self.assertEqual(len(self.member.prompts), 2)
        self.assertIn('不是 JSON', self.member.prompts[1])
        self.assertEqual([c['go'] for c in self.commands()], ['客厅'])

    def test_home_find_is_kept_and_not_required(self):
        self.member.answers.append(tool('home_do', steps=[{'act': '挥手'}]))  # straight to it, no query first
        self.chat._home_round('claude', '用户在家里对你说话')
        self.assertEqual(len(self.member.prompts), 1)
        self.assertIn('home_find', homecall.ADMITTED)
        self.member.answers.extend([tool('home_find', what='打招呼'), tool('home_do', steps=[{'act': '点头'}])])
        self.chat._home_round('claude', '又找你')
        self.assertIn('找到', self.member.prompts[-1])  # what it found is given back in the same round

    def test_words_to_another_member_wake_her(self):
        # Codex's review 11-10: home_say to someone put the words in her pending, but woke nobody
        wakes = []
        self.home.wake = lambda m, reason, gen=0: wakes.append((m, reason))
        call = homecall.HomeRound(self.home, 'claude', ACTIONS)
        self.assertEqual(call.run('home_say', {'text': '过来看看', 'to': 'gpt'}), '说了。')
        self.assertEqual(wakes, [('gpt', 'Claude在家里对你说话')])
        self.assertIn('过来看看', self.home.take_pending('gpt'))
        call.run('home_say', {'text': '自言自语'})
        call.run('home_say', {'text': '你好', 'to': 'user'})
        self.assertEqual(len(wakes), 1)  # said to no one, or to the user: nobody is woken

    def test_speech_is_shown_only_from_home_say(self):
        from memorynet import web
        app = web.WebApp.__new__(web.WebApp)
        app.home_lock, app.yard_said, app.hub = __import__('threading').RLock(), [], type('H', (), {'put': lambda *a: None})()
        app.on_engine_event('yard_output', {'member': 'claude', 'items': [{'go': '客厅', 'id': 'x'}, {'say': '来了', 'to': 'user'}]})
        self.assertEqual(app.yard_said, [{'member': 'claude', 'text': '来了'}])


class ClosedHomeWakesNobodyTests(Base):
    """User 2026-11-10: closing the home is a pause -- nobody is woken, by any of the ways a waking can come."""
    def close(self):
        self.home.close_page(self.page, destroyed=True)
        self.assertFalse(self.home.is_open())

    def test_a_waking_asked_for_while_closed_is_kept_not_run(self):
        self.close()
        self.chat.home_wake('claude', '用户在家里对你说话')
        self.assertEqual(self.queued(), [])
        self.assertIn('用户在家里对你说话', self.home.take_pending('claude'))  # told at her next waking instead

    def test_a_waking_queued_before_closing_does_not_run_after(self):
        self.chat.home_wake('claude', '走到了')
        item, = self.queued()
        self.close()
        self.chat._home_round(item['home'], item['reason'], item['gen'], item['epoch'])
        self.assertEqual(self.member.prompts, [])  # no model call at all

    def test_a_late_receipt_and_a_recovery_after_closing_wake_nobody(self):
        command = self.home.submit('claude', {'go': '客厅'})
        self.close()
        self.home.command_result(self.page, command['id'], 'arrived', closing=True)  # with the page's goodbye
        self.home.wake_event('claude', 'addressed', {'message': 1}, '有人找你', 'message', '1')
        self.chat._free('claude')  # her queue stops: recover_wakes looks again
        self.assertEqual(self.queued(), [])
        self.assertEqual(self.member.prompts, [])

    def test_closed_while_she_answers_her_calls_are_not_run_nor_asked_about_again(self):
        # Codex's review 11-10: the closing refused her call, and she was asked twice more about it
        def closing(prompt):
            self.home.close_page(self.page, destroyed=True)
            return tool('home_do', steps=[{'act': '飞走'}]) + tool('home_do', steps=[{'go': '客厅'}])
        self.member.answers.append(closing)
        self.chat._home_round('claude', '用户在家里对你说话')
        self.assertEqual(len(self.member.prompts), 1)
        self.assertEqual(self.home.ledger.execute('SELECT count(*) FROM commands').fetchone()[0], 0)
        self.assertEqual(self.queued(), [])

    def test_a_waking_queued_before_closing_does_not_run_after_the_home_is_opened_again(self):
        self.chat.home_wake('claude', '走到了')
        item, = self.queued()
        self.close()
        self.page = self.home.open_page()  # opened again before the queue got to it
        self.assertTrue(self.home.is_open())
        self.chat._home_round(item['home'], item['reason'], item['gen'], item['epoch'], item.get('stay'))
        self.assertEqual(self.member.prompts, [])
        self.assertIn('走到了', self.home.take_pending('claude'))  # told at her next waking instead

    def test_what_was_waiting_to_wake_her_at_closing_is_only_told_after_opening(self):
        command = self.home.submit('claude', {'go': '客厅'})
        self.home.command_result(self.page, command['id'], 'arrived')  # its waking is handed to the queue
        self.queued()
        self.close()
        self.page = self.home.open_page()
        self.chat._free('claude')  # her queue stops: recover_wakes looks again
        self.assertEqual(self.queued(), [])
        self.assertIn('已到达', self.home.take_pending('claude'))
        self.home.wait('claude', '躺一会儿', '起来', at=time.time() + 60)
        self.assertEqual(self.home.due(now=time.time() + 61), ['claude'])
        self.home.dispatch_wakes('claude')  # a new waking is not held up by the old one
        self.assertEqual(len(self.queued()), 1)

    def test_a_wait_whose_time_passed_while_closed_rings_for_nobody_and_keeps_its_time_left(self):
        now = time.time()
        self.home.wait('claude', '躺一会儿', '起来', at=now + 300, now=now)
        self.home.leave_home(at=now + 100)  # closed with 200 s left
        self.assertEqual(self.queued(), [])
        self.home._come_home(now=now + 1000)  # opened again much later
        at = self.home.suspension('claude')['wake_condition']['at']
        self.assertAlmostEqual(at, now + 1200, delta=1)  # still 200 s left
        self.assertEqual(self.home.due(now=now + 1100), [])
        self.assertEqual(self.home.due(now=now + 1201), ['claude'])


class HoldAndChangeOfMindTests(Base):
    def test_lie_down_and_stay_five_minutes_wakes_her_once_when_the_time_is_up(self):
        self.member.answers.append(tool('home_do', steps=[{'go': '床'}, {'act': '坐下'}], minutes=5, intent='去床上，待五分钟'))
        self.chat._home_round('claude', '用户在家里对你说话')
        go, = self.commands()
        self.home.command_result(self.page, go['id'], 'arrived')
        act, = self.commands()
        before = time.time()
        self.home.command_result(self.page, act['id'], 'done')
        self.assertEqual(self.queued(), [])  # done, but not woken: she said five minutes
        plan = self.home.suspension('claude')
        self.assertEqual((plan['kind'], plan['status']), ('wait', 'pending'))
        self.assertGreaterEqual(plan['wake_condition']['at'], before + 300 - 1)
        self.assertEqual(self.home.due(now=before + 200), [])
        self.assertEqual(self.home.due(now=before + 301), ['claude'])
        self.home.dispatch_wakes('claude')
        woken, = self.queued()
        self.assertIn('时间到了', woken['reason'])

    def test_minutes_must_be_more_than_nothing(self):
        call = homecall.HomeRound(self.home, 'claude', ACTIONS)
        for bad in (0, -1, 'x', True, float('nan')):
            self.assertIn('错误', call.run('home_do', {'steps': [{'act': '挥手'}], 'minutes': bad}))
        self.assertEqual(self.commands(), [])

    def test_woken_on_the_way_she_can_change_her_mind_without_being_refused(self):
        self.member.answers.append(tool('home_do', steps=[{'go': '客厅'}]))
        self.chat._home_round('claude', '用户在家里对你说话')
        old, = self.commands()
        self.member.answers.append(tool('home_do', steps=[{'go': 'user'}]))
        self.chat._home_round('claude', '用户在家里对你说话')
        self.assertEqual(len(self.member.prompts), 2)  # taken, not refused: no second call in that round
        self.assertEqual(self.home.poll_cancellations(self.page), [old['id']])  # the old walk is asked to stop
        self.home.confirm_cancel(self.page, old['id'])
        new, = self.commands()
        self.assertEqual(new['go'], 'user')  # and the new one follows by itself
        self.assertEqual(self.queued(), [])  # the stopping woke nobody
        self.home.command_result(self.page, new['id'], 'arrived')
        self.assertEqual(len(self.queued()), 1)  # its own ending does

    def test_the_old_one_finishing_first_also_lets_the_new_one_start(self):
        self.member.answers.append(tool('home_do', steps=[{'go': '客厅'}]))
        self.chat._home_round('claude', 'x')
        old, = self.commands()
        self.member.answers.append(tool('home_do', steps=[{'act': '挥手'}]))
        self.chat._home_round('claude', 'y')
        self.home.command_result(self.page, old['id'], 'arrived')  # arrived before the stop reached the page
        new, = self.commands()
        self.assertEqual(new['act'], '挥手')
        self.assertEqual(self.queued(), [])

    def test_woken_on_the_way_she_can_change_her_mind_to_waiting(self):
        # Codex's review 11-10: "wait five minutes" instead of the walk was refused three times, no wait was made,
        # and the stopped walk woke her once more
        self.member.answers.append(tool('home_do', steps=[{'go': '客厅'}]))
        self.chat._home_round('claude', 'x')
        old, = self.commands()
        self.member.answers.append(tool('home_wait', intent='就在这儿等五分钟', then='再看', minutes=5))
        self.chat._home_round('claude', '用户在家里对你说话')
        self.assertEqual(len(self.member.prompts), 2)  # taken in one call
        self.assertEqual(self.home.poll_cancellations(self.page), [old['id']])
        self.assertEqual(self.home.suspension('claude')['kind'], 'body_sequence')  # not yet: the walk is still stopping
        before = time.time()
        self.home.confirm_cancel(self.page, old['id'])
        plan = self.home.suspension('claude')
        self.assertEqual((plan['kind'], plan['status'], plan['intent_text']), ('wait', 'pending', '就在这儿等五分钟'))
        self.assertGreaterEqual(plan['wake_condition']['at'], before + 300 - 1)  # counted from the stop
        self.assertEqual(self.queued(), [])  # the stopping woke nobody
        self.assertEqual(self.commands(), [])
        self.assertEqual(self.home.due(now=before + 301), ['claude'])

    def test_minutes_to_stay_are_kept_when_the_last_step_ends_as_the_home_closes(self):
        # Codex's review 11-10: the last step's "done" came with the page's goodbye, and the five minutes were lost
        self.member.answers.append(tool('home_do', steps=[{'act': '坐下'}], minutes=5, intent='坐五分钟'))
        self.chat._home_round('claude', 'x')
        act, = self.commands()
        self.home.command_result(self.page, act['id'], 'done', closing=True)
        self.home.close_page(self.page, destroyed=True)
        self.assertEqual(self.queued(), [])
        told = self.home.take_pending('claude')
        self.assertIn('保持 5 分钟', told)
        self.page = self.home.open_page()
        plan = self.home.suspension('claude')
        self.assertEqual((plan['kind'], plan['status']), ('wait', 'pending'))
        self.assertGreaterEqual(plan['wake_condition']['at'], time.time() + 300 - 5)  # the five minutes still to come
        self.assertEqual(self.home.due(), [])

    def test_closing_drops_a_change_of_mind_still_waiting(self):
        self.member.answers.append(tool('home_do', steps=[{'go': '客厅'}]))
        self.chat._home_round('claude', 'x')
        self.member.answers.append(tool('home_do', steps=[{'go': 'user'}]))
        self.chat._home_round('claude', 'y')
        self.home.close_page(self.page, destroyed=True)
        self.page = self.home.open_page()
        self.assertEqual(self.commands(), [])
        self.assertEqual(self.queued(), [])


class SceneTests(Base):
    def test_she_is_told_where_she_is_who_is_near_and_what_places_are_called(self):
        self.home.keep_scene(self.page, SCENE)
        self.member.answers.append('先坐着。')
        self.chat._home_round('claude', '用户在家里对你说话')
        prompt = self.member.prompts[0]
        self.assertIn('我在我的房间', prompt)  # (her own name reads 我)
        self.assertIn('姿势：坐下', prompt)
        self.assertIn('GPT（', prompt)  # within 3 m
        self.assertIn('用户在前面空地', prompt)
        # (11-10) the places' names are the map, with the unchanging part before her memory; what is where is only
        # what is where she is, after what she sees
        self.assertIn('前面空地', prompt.split('【家里的地方】')[1].split('【记忆】')[0])
        self.assertLess(prompt.index('【家里的地方】'), prompt.index('【记忆】'))
        self.assertIn('床', prompt.split('【这里】')[1])
        # what is here is for this waking; where she was and who was near is kept as what she saw
        kept = '\n'.join(self.originals())
        self.assertIn('姿势：坐下', kept)
        self.assertNotIn('这里有', kept)

    def test_another_page_or_rubbish_does_not_set_the_scene(self):
        self.home.keep_scene('another-page', SCENE)
        self.home.keep_scene(self.page, 'not a scene')
        self.assertIn('还没传过来', self.home.scene_for('claude')[0])
        self.home.keep_scene(self.page, {'people': [{'member': 'claude', 'pos': ['x', 1]}, 'junk'], 'things': [1]})
        view, _ = self.home.scene_for('claude')
        self.assertIn('我在院子里', homenet.as_mine(view, ['Claude']))


class HomeAndWorkApartTests(Base):
    """B2 (user 2026-11-11): one loop runs both rounds; the two scenes never cross. A work round gets neither the home
    tools nor what the yard reported, and runs no home call; a home round gets none of the work's tools or notices."""
    def test_a_work_round_gets_no_home_tools_or_reports_and_runs_none(self):
        self.home.defer('claude', '院子回报：已经走到客厅', 0)
        self.member.answers.append('好的。' + tool('home_do', steps=[{'go': '客厅'}]) + tool('home_say', text='工作里说的'))
        self.chat.send('Claude，今天先看测试。')
        self.assertEqual(len(self.member.prompts), 1)
        prompt = str(self.member.prompts[0])
        for home_only in ('<家中工具>', 'home_do', 'home_say', '已经走到客厅', homecall.THOUGHT, '【家里的地方】'):
            self.assertNotIn(home_only, prompt)
        self.assertEqual(self.commands(), [])
        self.assertFalse([d for k, d in self.events if k == 'yard_output'])
        self.assertIn('已经走到客厅', self.home.take_pending('claude'))  # still kept for her next waking at home

    def test_a_home_round_gets_no_work_tools_or_notices_and_runs_none(self):
        self.chat.keep_notice('发布没过，请看测试', member='claude')
        self.member.answers.append('<取记忆>{"搜索":["发布"]}</取记忆>' + tool('home_say', text='我在家。'))
        self.chat._home_round('claude', '用户在家里对你说话')
        self.assertEqual(len(self.member.prompts), 1)  # a work fetch written at home is not run: no second call
        prompt = self.member.prompts[0]
        for work_only in ('发布没过', '[软件告诉你', '<取记忆>{', '接力单', '<要动手>'):
            self.assertNotIn(work_only, prompt)
        self.assertFalse([d for k, d in self.events if k == 'fetch'])
        with self.chat.net.lock:
            untold = self.chat.net.db.execute("SELECT count(*) FROM notices WHERE member='claude' AND told=0").fetchone()[0]
        self.assertEqual(untold, 1)  # the work notice waits for her next work round
        self.assertEqual(self.said(), ['我在家。'])


class HomeEffortTests(Base):
    def test_the_home_effort_goes_with_the_home_request_and_the_work_one_is_untouched(self):
        conn = connectors.CLIConnector('codex')
        conn.effort, conn.model = 'high', 'gpt-x'
        with model_choices.asked_effort('low'):
            args = conn.args(pathlib.Path(self.folder / 'out.txt'))
        self.assertIn('model_reasoning_effort="low"', args)
        self.assertEqual(conn.effort, 'high')
        self.assertIn('model_reasoning_effort="high"', conn.args(pathlib.Path(self.folder / 'out.txt')))
        api = members.APIMember('deepseek', 'DeepSeek', 'https://api.deepseek.com', 'deepseek-flash', None)
        with model_choices.asked_effort('low'):
            self.assertEqual(api.thinking_options(), {'thinking': {'type': 'enabled'}, 'reasoning_effort': 'low'})
        self.assertEqual(api.thinking_options(), {})  # thinking stays on at home: low, not "关闭思考"

    def test_low_by_default_only_when_her_model_takes_it(self):
        listed = [model_choices.option('m', ('low', 'high'))]
        self.member.model = 'm'
        with patch.object(model_choices, 'available', return_value=listed):
            self.assertEqual(self.chat.home_effort_of('claude'), 'low')
        self.chat.home_efforts.clear()
        with patch.object(model_choices, 'available', return_value=[model_choices.option('m', ('high',))]):
            self.assertEqual(self.chat.home_effort_of('claude'), '')  # not known to take low: the channel's default
        self.chat.home_efforts.clear()
        with patch.object(model_choices, 'available', side_effect=OSError('offline')):
            self.assertEqual(self.chat.home_effort_of('claude'), '')
        with patch.object(model_choices, 'available', return_value=listed):
            self.assertEqual(self.chat.home_effort_of('claude'), 'low')  # asked again, not stuck on the failure

    def test_a_companion_sends_with_the_lowest_effort_that_thinks(self):
        self.assertEqual(model_choices.lowest_effort(model_choices.option('m', ('none', 'low', 'high'))['efforts']), 'low')
        self.assertEqual(model_choices.lowest_effort(['high', 'minimal', 'medium']), 'minimal')
        self.assertEqual(model_choices.lowest_effort(['none']), '')  # never "关闭思考": the channel's default
        self.member.model = 'm'
        with patch.object(model_choices, 'available', return_value=[model_choices.option('m', ('medium', 'high'))]):
            self.assertEqual(self.chat.companion_effort_of('claude'), 'medium')
        self.chat.home_efforts.clear()
        with patch.object(model_choices, 'available', side_effect=OSError('offline')):
            self.assertEqual(self.chat.companion_effort_of('claude'), '')
        seen = []
        base = types.SimpleNamespace(effort='high')
        base.send = lambda prompt, cancelled=None, **_: seen.append(model_choices.effort(base)) or '好。'
        her = companion.Companion(types.SimpleNamespace(name='她', avatar=None), base, lambda: 'low')
        her.send('x')
        self.assertEqual((seen, base.effort), (['low'], 'high'))  # the work effort left as it is
        self.chat.companions['她'] = her
        self.assertNotIn('她', self.chat.members)
        self.assertEqual(self.chat.effort_of('她'), 'low')  # her chat not open, not in this group: still what was sent
        self.chat.members['她'] = her
        self.assertEqual(self.chat.effort_of('她'), 'low')  # her answer is recorded with what was sent, not 'high'

    def test_the_channel_default_model_is_looked_up_by_the_model_it_answers_with(self):
        gpt = connectors.GPTConnector()
        gpt.model = None
        self.chat.work_members['gpt'] = gpt
        listed = [model_choices.option('', label='使用渠道默认模型'), model_choices.option('g', ('minimal', 'low'))]
        signin = types.SimpleNamespace(default_model=lambda: 'g', model_options=lambda: listed)
        with patch.object(connectors.GPTConnector, 'module', return_value=signin):
            self.assertEqual(self.chat.companion_effort_of('gpt'), 'minimal')
        self.chat.home_efforts.clear()
        signin.default_model = lambda: (_ for _ in ()).throw(OSError('offline'))
        with patch.object(connectors.GPTConnector, 'module', return_value=signin):
            self.assertEqual(self.chat.companion_effort_of('gpt'), '')  # not known now: the channel's default
        codex = connectors.CLIConnector('codex')
        codex.model = None
        self.chat.work_members['codex'] = codex
        listed = [dict(model_choices.option('c', ('low', 'high')), default=True), model_choices.option('set', ('medium',))]
        with patch.object(model_choices, 'codex_configured_model', side_effect=['', 'set', 'set', '']) as configured, \
             patch.object(model_choices, 'available', return_value=listed) as asked:
            self.assertEqual(self.chat.companion_effort_of('codex'), 'low')  # nothing set: the list's recommendation
            self.assertEqual(self.chat.companion_effort_of('codex'), 'medium')  # a live edit to Codex's settings
            self.assertEqual(self.chat.companion_effort_of('codex'), 'medium')
            self.assertEqual(self.chat.companion_effort_of('codex'), 'low')  # the setting was removed
        self.assertEqual((configured.call_count, asked.call_count), (4, 2))  # only model capabilities are reused
        self.chat.home_efforts.clear()
        with patch.object(model_choices, 'codex_configured_model', return_value='set'), \
             patch.object(model_choices, 'available', return_value=listed):
            self.assertEqual(self.chat.companion_effort_of('codex'), 'medium')  # her settings' model, not the recommended one
        self.chat.home_efforts.clear()
        with patch.object(model_choices, 'codex_configured_model', return_value='custom'), \
             patch.object(model_choices, 'available', return_value=listed):
            self.assertEqual(self.chat.companion_effort_of('codex'), '')  # a model the list does not know: Codex decides
        self.chat.home_efforts.clear()
        with patch.object(model_choices, 'codex_configured_model', side_effect=ValueError('offline')), \
             patch.object(model_choices, 'available', return_value=listed):
            self.assertEqual(self.chat.companion_effort_of('codex'), '')  # settings not read: Codex decides
        self.assertNotIn(('codex', None), self.chat.home_efforts)  # asked again next time

    def test_the_home_round_sends_with_its_own_effort(self):
        seen = []
        self.member.answers.append(lambda prompt: seen.append(model_choices.effort(self.member)) or '好。')
        self.member.effort = 'high'
        with patch.object(self.chat, 'home_effort_of', return_value='low'):
            self.chat._home_round('claude', 'x')
        self.assertEqual((seen, self.member.effort), (['low'], 'high'))
        timing = [json.loads(l) for l in (self.folder / 'home' / 'timing.jsonl').read_text(encoding='utf-8').splitlines()]
        self.assertEqual(timing[-1]['effort'], 'low')
        self.assertEqual(len(timing[-1]['calls']), 1)

    def test_the_home_effort_is_kept_beside_the_work_one(self):
        pins = versions.Pins(self.folder / 'pins')
        pins.set('gpt', 'm', 'high', home_effort='low')
        pins.set('gpt', 'm', 'medium')  # a change of the work effort keeps the home one
        self.assertEqual(pins.choices()['gpt'], {'model': 'm', 'effort': 'medium', 'home_effort': 'low'})
        self.assertEqual(model_choices.home_effort(pins.choices()['gpt'], ['low', 'high']), 'low')
        self.assertEqual(model_choices.home_effort({}, [{'value': 'low'}]), 'low')
        self.assertEqual(model_choices.home_effort({'home_effort': 'max'}, ['low']), '')


if __name__ == '__main__':
    unittest.main()
