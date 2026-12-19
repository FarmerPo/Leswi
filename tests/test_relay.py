"""Durable relay and automatic picture handoff, using temporary data and fake members."""
import copy
import json
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from memorynet import memory_tools, relay, relay_resume
from memorynet.calls import MAX_REWORK
from memorynet.attachments import Attachment

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_build import Base
from test_attachments import PNG


class ReviewerCapabilityTests(unittest.TestCase):
    def test_gpt_and_api_members_can_review(self):
        # found 2026-11-23: GPT named as reviewer refused the whole plan, so the card never appeared
        from memorynet.connector_gpt import GPTConnector
        from memorynet.connector_deepseek import APIMember
        for cls in (GPTConnector, APIMember):
            self.assertTrue(cls.can_run_commands, cls.__name__)


class JournalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = pathlib.Path(temp.name) / 'relay.json'
        self.journal = relay.Relay(self.path)

    def test_restart_preserves_outputs_and_does_not_replay_unfinished_work(self):
        rid = self.journal.create('project', [{'member': 'codex'}, {'member': 'claude'}])
        self.journal.update(rid, 0, status='完成', output={'图片': ['画廊7']})
        self.assertTrue(self.journal.start(rid, 1))
        reopened = relay.Relay(self.path)
        run = reopened.snapshot()['runs'][rid]
        self.assertEqual(run['steps'][0]['output'], {'图片': ['画廊7']})
        self.assertEqual(run['steps'][1]['status'], '待核实')
        self.assertFalse(reopened.start(rid, 1))

    def test_halt_and_discussion_are_persistent_and_idempotent(self):
        rid = self.journal.create('project', [{'member': 'codex'}])
        self.journal.halt(rid, '失败')
        self.assertTrue(self.journal.discuss_failure(rid))
        self.assertFalse(relay.Relay(self.path).discuss_failure(rid))
        self.assertFalse(self.journal.start(rid, 0))

    def test_step_limit_and_active_run_reject_without_overwriting(self):
        for items in ([], [{}] * (relay.MAX_STEPS + 1)):
            with self.assertRaises(ValueError):
                self.journal.create('project', items)
        self.journal.create('project', [{}])
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.journal.create('project', [{}])
        self.assertEqual(self.path.read_bytes(), before)

    def test_readonly_team_and_whole_project_team_can_overlap_only_in_different_lanes(self):
        read = [{'member': 'codex', 'readonly': True}]
        write = [{'member': 'claude', 'files': None}]
        for first, second in ((read, write), (write, read)):
            with self.subTest(first=first):
                journal = relay.Relay(self.path.with_name(f"relay-{first[0]['member']}.json"))
                journal.create('project', first, scoped_lane='甲')
                with self.assertRaises(ValueError):
                    journal.create('project', second, scoped_lane='甲')
                journal.create('project', second, scoped_lane='乙')
                with self.assertRaises(ValueError):
                    journal.create('project', write, scoped_lane='丙')

    def test_result_is_explicit_and_code_examples_are_not_actions(self):
        text = '好了<接力结果>{"图片":["画廊7"],"文件":["a.py"],"需拍板":true}</接力结果>'
        shown, value = relay.take_result(text)
        self.assertEqual(shown, '好了')
        self.assertEqual(value['图片'], ['画廊7'])
        self.assertTrue(value['需拍板'])
        self.assertNotIn('过程', value)
        example = '```\n' + text + '\n```'
        self.assertEqual(relay.take_result(example), (example, {}))
        _, value = relay.take_result('<接力结果>{"图片":[],"过程":"12-08 Codex\\n 车轮改圆；成品 画廊9"}</接力结果>')
        self.assertEqual(value['过程'], '12-08 Codex 车轮改圆；成品 画廊9')
        with self.assertRaises(ValueError):
            relay.take_result('<接力结果>{"过程":["一行"]}</接力结果>')
        for value in ('最近一张', '画廊0', '../secret'):
            with self.assertRaises(ValueError):
                relay.pictures([value])

    def test_plan_parses_repeated_member_steps_but_not_code_examples(self):
        text = '<接力单>[{"编号":"搭建","成员":"codex","做什么":"搭建"},' \
               '{"编号":"汇合","成员":"codex","做什么":"汇合","等谁":["搭建"]}]</接力单>'
        shown, plan = relay.take_plan(text)
        self.assertEqual(shown, '')
        self.assertEqual([step['编号'] for step in plan], ['搭建', '汇合'])
        self.assertTrue(all(step['接力'] for step in plan))
        example = '```\n' + text + '\n```'
        self.assertEqual(relay.take_plan(example), (example, None))


class RelayTests(Base):
    def chat(self):
        return self.make({'codex': self.fake('codex'), 'claude': self.fake('claude')})

    def reserve(self, chat, pictures=None, card=False):
        items = [{'成员': 'codex', '做什么': '第一棒', '文件': ['a.txt'], '新建': ['a.txt'], '接力': True},
                 {'成员': 'claude', '做什么': '第二棒', '文件': ['b.txt'], '新建': ['b.txt'], '等谁': ['codex']}]
        if pictures is not None:
            items[1]['图片'] = pictures
        with patch('memorynet.groupchat.threading.Thread.start'), patch.object(chat, 'starts_directly', return_value=not card):
            chat._offer_assignments(items, ['codex', 'claude'], '已经同意的任务', 1)
            if not card:
                chat.answer_build(next(iter(chat.build_requests)), True)
        return list(chat.assignment_jobs)

    def test_confirmed_step_is_continued_in_its_lane_without_another_write_judgment(self):
        chat = self.chat()
        chat.set_all_power(True)
        first, second = self.reserve(chat)
        chat.caretaker.models.answers.append(('当前对话里一个已经确认的接力步骤', {'续做': True, '步骤': 2}))
        with patch.object(chat, '_round') as round_:
            chat.send('开始第二步', targets=['claude'])
            chat.send('继续做', targets=['claude'])
        round_.assert_not_called()
        self.assertEqual(chat.assignment_jobs, [first, second])
        self.assertFalse(chat.build_requests)
        self.assertIsNone(relay_resume.find(chat, '@Claude 继续做', '另一个附栏', ['claude']))

    def test_starting_second_step_reports_which_review_is_blocking_it_in_the_same_lane(self):
        chat = self.chat()
        chat.set_all_power(True)
        original = chat.net.record('user', '安排两步', lane='甲')
        items = [{'编号': '准备', '成员': 'codex', '验收人': 'claude', '做什么': '准备资料', '只读': True},
                 {'编号': '实现', '成员': 'claude', '做什么': '实现方案', '文件': ['readme.txt'], '等谁': ['准备']}]
        with patch('memorynet.groupchat.threading.Thread.start'):
            chat._offer_assignments(items, ['codex', 'claude'], '安排两步', original, confirmed=True, team=True)
        first, second = chat.assignment_jobs
        rid = first['relay'][0]
        chat.relay.update(rid, 0, status='完成')
        chat.caretaker.models.answers.append(('当前对话里一个已经确认的接力步骤', {'续做': True, '步骤': 2}))
        with patch.object(chat, '_round') as ordinary, patch.object(chat, 'on_event') as emit:
            chat.send('开始第二步', targets=['claude'], lane='甲')
        ordinary.assert_not_called()
        event, = [call.args[1] for call in emit.call_args_list if call.args[0] == 'notice']
        self.assertEqual((event['kind'], event['lane']), ('relay_feedback', '甲'))
        self.assertIn('等 Claude 验收第 1 步', event['text'])
        saved, = [row for row in chat.notices(lane='甲') if row['kind'] == 'relay_feedback']
        self.assertEqual((saved['after'], saved['text']), (event['after'], event['text']))
        self.assertEqual(chat.relay.step(rid, 1)[0]['status'], '等待')
        self.assertEqual(second['ticket'], ('claude', ['readme.txt']))
        self.assertEqual(chat.assignment_jobs, [first, second])
        self.assertFalse(chat.build_requests)

        with patch.object(relay_resume, 'continue_message') as resume, patch.object(chat, 'judge') as judge, \
                patch.object(chat, '_round', return_value={}) as ordinary:
            for text in ('@Claude 开始第二步', '@Claude 第二步直接动手改，不用再确认。', '@Claude 第二步改完交给 Codex 验收。'):
                chat.send(text, targets=['codex'], lane='甲')
        resume.assert_not_called()
        judge.assert_not_called()
        self.assertEqual([(call.args[0], call.args[1]) for call in ordinary.call_args_list], [
            ('@Claude 开始第二步', ['claude']),
            ('@Claude 第二步直接动手改，不用再确认。', ['claude']),
            ('@Claude 第二步改完交给 Codex 验收。', ['claude']),
        ])
        self.assertEqual(chat.relay.step(rid, 1)[0]['status'], '等待')
        self.assertEqual(chat.assignment_jobs, [first, second])

    def test_resume_card_reuses_step_scope_reviewer_and_later_dependencies(self):
        chat = self.chat()
        chat.set_all_power(True)
        origin = chat.net.record('user', '按三步执行', lane='甲')
        members = ['claude', 'codex']
        work = '每日安排和日记：' + '后续细节' * 100
        items = [
            {'编号': '导入', '成员': 'codex', '验收人': 'claude', '文件': ['a.txt'], '新建': ['a.txt'], '做什么': '导入'},
            {'编号': '日程', '成员': 'claude', '验收人': 'codex', '文件': ['b.txt'], '新建': ['b.txt'],
             '做什么': work, '等谁': ['导入']},
            {'编号': '续聊', '成员': 'codex', '验收人': 'claude', '文件': ['b.txt'], '新建': ['b.txt'],
             '做什么': '续聊', '等谁': ['日程']},
        ]
        with patch('memorynet.groupchat.threading.Thread.start'):
            chat._offer_assignments(items, members, '按三步执行', origin, confirmed=True, team=True)
        original = chat.assignment_jobs[0]['relay'][0]
        chat._halt_relay(original, '等待扩大认领')
        chat.caretaker.models.answers.append(('当前对话里一个已经确认的接力步骤', {'续做': True, '步骤': 2}))
        with patch.object(chat, '_round') as round_:
            chat.send('开始第二步', targets=['claude'], lane='甲')
        round_.assert_not_called()
        self.assertFalse(chat.assignment_jobs)
        [card] = chat.build_request_cards()
        self.assertEqual(card['lane'], '甲')
        self.assertEqual(card['resume']['step'], 2)
        self.assertEqual(card['resume']['unverified'], ['导入'])
        restored, later = card['relay_items']
        self.assertEqual((restored['成员'], restored['验收人'], restored['文件'], restored['新建'], restored['做什么']),
                         ('claude', 'codex', ['b.txt'], ['b.txt'], work))
        self.assertEqual(later['等谁'], ['日程'])
        with patch('memorynet.groupchat.threading.Thread.start'):
            chat.answer_build(card['id'], True)
        first, next_job = chat.assignment_jobs
        self.assertEqual(first['ticket'], ('claude', ['b.txt']))
        self.assertEqual(next_job['needs'], [first])
        resumed = first['relay'][0]
        runs = chat.relay.snapshot()['runs']
        self.assertEqual(runs[original]['steps'][1]['resumed_to'], resumed)
        self.assertEqual(runs[resumed]['steps'][0]['ordinal'], 2)

    def test_godot_imports_do_not_request_scope_unless_explicitly_needed(self):
        self.stub_checkpoints()
        for name in ('project.godot', 'a.png'):
            (self.project / name).write_bytes(b'original')

        def write(member, prompt, project):
            (pathlib.Path(project) / 'a.txt').write_bytes(b'done')
            (pathlib.Path(project) / 'a.png.import').write_bytes(b'generated')
            return dict(reply='完成', seconds=0, sent_chars=0, prompt_chars=0, fetches=0)

        for key in ('', '文件', '扩展文件'):
            with self.subTest(key=key):
                chat = self.chat()
                first, second = self.reserve(chat)
                handoff = {key: ['a.png.import']} if key else {}
                with patch.object(chat, '_prepare', return_value={'codex': ''}), \
                        patch.object(chat, '_timed', side_effect=write), patch.object(chat, '_wind_down'), \
                        patch.object(chat, '_finish', return_value={'relay_result': handoff}), \
                        patch.object(chat, '_call_reviewer') as review:
                    chat._continue_job('codex', '原任务', '第一棒', 1, ['a.txt'], first)
                self.assertEqual(first['ok'], not key)
                self.assertEqual(second['stopped'].is_set(), bool(key))
                self.assertEqual(review.called, not key)
                self.assertEqual(first['extra_files'], ['a.png.import'] if key else [])
                self.assertEqual(bool(chat.build_request_cards()), bool(key))
                self.assertFalse((self.project / 'a.png.import').exists())
                chat.stop_round()

    def test_scope_expansion_holds_only_additional_paths_even_at_maximum_permission(self):
        chat = self.chat()
        chat.set_all_power(True)
        first, second = self.reserve(chat)
        stats = dict(reply='还需要额外文件', seconds=0, sent_chars=0, prompt_chars=0, fetches=0,
                     unmerged_files=['extra.txt'])
        with patch.object(chat, '_prepare', return_value={'codex': ''}), \
                patch.object(chat, '_build', return_value=stats), \
                patch.object(chat, '_finish', return_value={'relay_result': {'扩展文件': ['extra.txt', 'a.txt']},
                                                           'handoff': {'target': 'claude', 'what': '现在交给她'}}), \
                patch.object(chat, '_wind_down') as handoff, patch.object(chat, '_record_stats'):
            chat._continue_job('codex', '原任务', '第一棒', 1, ['a.txt'], first)
        self.assertEqual(handoff.call_args.args[2]['handoff'], {})
        self.assertFalse(first['ok'])
        self.assertTrue(second['stopped'].is_set())
        self.assertFalse(chat.assignment_jobs)
        [card] = chat.build_request_cards()
        self.assertEqual(card['resume']['added'], ['extra.txt'])
        self.assertEqual(card['relay_items'][0]['文件'], ['a.txt', 'extra.txt'])
        self.assertEqual(card['relay_items'][0]['验收人'], 'claude')
        self.assertFalse((self.project / 'extra.txt').exists())
        chat.caretaker.models.answers.append(('当前对话里一个已经确认的接力步骤', {'续做': True, '步骤': 1}))
        chat.send('继续做', targets=['codex'])
        self.assertEqual(chat.build_request_cards(), [card])
        with patch('memorynet.groupchat.threading.Thread.start'):
            chat.answer_build(card['id'], True)
        self.assertEqual(chat.assignment_jobs[0]['ticket'], ('codex', ['a.txt', 'extra.txt']))

    def test_start_recovers_a_halted_step_that_only_edits_existing_files(self):
        chat = self.chat()
        (self.project / 'a.txt').write_text('original', encoding='utf-8')
        origin = chat.net.record('user', '修改已有文件', lane='甲')
        items = [{'成员': 'codex', '验收人': 'claude', '文件': ['a.txt'], '做什么': '修改已有文件'}]
        with patch('memorynet.groupchat.threading.Thread.start'):
            chat._offer_assignments(items, ['codex', 'claude'], '修改已有文件', origin, confirmed=True, team=True)
        first, = chat.assignment_jobs
        chat._halt_relay(first['relay'][0], '待续做')
        chat.caretaker.models.answers.append(('当前对话里一个已经确认的接力步骤', {'续做': True, '步骤': 1}))
        chat.send('开始', targets=['codex'], lane='甲')
        card, = chat.build_request_cards()
        item, = card['relay_items']
        self.assertEqual((card['lane'], item['成员'], item['验收人'], item['文件'], item['新建']),
                         ('甲', 'codex', 'claude', ['a.txt'], []))
        with patch('memorynet.groupchat.threading.Thread.start'):
            chat.answer_build(card['id'], True)
        job, = chat.assignment_jobs
        self.assertEqual(job['ticket'], ('codex', ['a.txt']))

    def test_assignment_records_scope_dependencies_and_independent_reviewer(self):
        chat = self.chat()
        first, second = self.reserve(chat)
        run = chat.relay.snapshot()['runs'][first['relay'][0]]
        self.assertEqual(run['project'], chat.project())
        self.assertEqual(run['steps'][0]['files'], ['a.txt'])
        self.assertEqual(run['steps'][0]['reviewer'], 'claude')
        self.assertEqual(run['steps'][1]['needs'], ['codex'])
        chat.stop_round()
        self.assertEqual(chat.assignment_jobs, [])
        self.assertEqual(chat.claim_queue, [])
        self.assertTrue(chat.relay.snapshot()['runs'][second['relay'][0]]['halted'])

    def test_same_member_can_return_for_a_later_numbered_step(self):
        chat = self.chat()
        items = [{'编号': '搭建', '成员': 'codex', '做什么': '搭建', '文件': ['a.txt'], '新建': ['a.txt'], '接力': True},
                 {'编号': '汇合', '成员': 'codex', '做什么': '汇合', '文件': ['b.txt'], '新建': ['b.txt'], '等谁': ['搭建']}]
        with patch('memorynet.groupchat.threading.Thread.start'):
            chat._offer_assignments(items, ['codex', 'claude'], '', 1)
            chat.answer_build(next(iter(chat.build_requests)), True)
        first, second = chat.assignment_jobs
        self.assertEqual(second['needs'], [first])
        chat.stop_round()

    def test_one_card_approves_whole_relay_and_rejection_stops_all(self):
        for accept in (False, True):
            chat = self.chat()
            self.assertEqual(self.reserve(chat, card=True), [])
            self.assertEqual(chat.relay.snapshot()['runs'], {})
            self.assertEqual(len(chat.build_requests), 1)
            request_id = next(iter(chat.build_requests))
            self.assertEqual(chat.claim_queue, [])
            with patch('memorynet.groupchat.threading.Thread.start') as start:
                chat.answer_build(request_id, accept)
            self.assertEqual(start.call_count, 2 if accept else 0)
            if accept:
                self.assertEqual(len(chat.assignment_jobs), 2)
                self.assertEqual(chat.claim_queue, [job['ticket'] for job in chat.assignment_jobs])
                chat.stop_round()
            else:
                self.assertEqual(chat.relay.snapshot()['runs'], {})
                self.assertEqual(chat.claim_queue, [])
            self.assertEqual(chat.assignment_jobs, [])
            self.assertEqual(chat.build_requests, {})

    def test_maximum_permissions_still_require_durable_card_before_any_job(self):
        chat = self.chat()
        items = [{'成员': 'codex', '做什么': '第一棒', '文件': ['a.txt'], '新建': ['a.txt'], '接力': True}]
        events = []
        def event(kind, data):
            if kind == 'build_request':
                saved = json.loads(chat.relay.path.read_text(encoding='utf-8'))
                self.assertIn(data['id'], saved['requests'])
                self.assertEqual(saved['runs'], {})
                events.append(data)
        chat.on_event = event
        with patch.object(chat, 'starts_directly', return_value=True), patch('memorynet.groupchat.threading.Thread.start') as start:
            chat._offer_assignments(items, ['codex', 'claude'], '', 1)
            start.assert_not_called()
            self.assertEqual(chat.assignment_jobs, [])
            self.assertEqual(chat.claim_queue, [])
            self.assertEqual(len(events), 1)
            rid = events[0]['id']
            # Reload the journal and card as a new process would; approval still has not happened.
            chat.relay = relay.Relay(chat.relay.path)
            chat.build_requests = copy.deepcopy(chat.relay.snapshot()['requests'])
            self.assertFalse(chat.relay.recovered)
            chat.answer_build(rid, True)
            self.assertEqual(start.call_count, 1)
            self.assertEqual(chat.relay.snapshot()['requests'], {})
            self.assertEqual(len(chat.relay.snapshot()['runs']), 1)
            with self.assertRaises(KeyError):
                chat.answer_build(rid, True)
        chat.stop_round()

    def test_normal_close_and_reopen_restores_unapproved_card(self):
        chat = self.chat()
        self.reserve(chat, card=True)
        rid = next(iter(chat.build_requests))
        chat.close()
        reopened = self.chat()
        self.assertIn(rid, reopened.build_requests)
        self.assertEqual(reopened.relay.snapshot()['runs'], {})
        self.assertEqual(reopened.assignment_jobs, [])
        with patch('memorynet.groupchat.threading.Thread.start') as start:
            reopened.answer_build(rid, True)
            self.assertEqual(start.call_count, 2)
        reopened.stop_round()

    def test_member_without_command_capability_is_not_a_reviewer(self):
        from types import SimpleNamespace
        chat = self.chat()
        chat.members['claude'] = SimpleNamespace(can_change_files=True)
        chat._offer_assignments([{'成员': 'codex', '做什么': '写文件', '接力': True}],
                                ['codex', 'claude'], '', 1)
        self.assertEqual(chat.build_requests, {})
        self.assertEqual(chat.relay.snapshot()['runs'], {})

    def test_changed_plan_requires_new_card_and_old_approval_is_invalid(self):
        chat = self.chat()
        self.reserve(chat, card=True)
        old = next(iter(chat.build_requests))
        items = [{'成员': 'codex', '做什么': '改过的任务', '接力': True}]
        with patch('memorynet.groupchat.threading.Thread.start') as start:
            chat._offer_assignments(items, ['codex', 'claude'], '', 1)
            self.assertEqual(len(chat.build_requests), 1)
            self.assertNotIn(old, chat.build_requests)
            with self.assertRaises(KeyError):
                chat.answer_build(old, True)
            start.assert_not_called()
        chat.stop_round()
        self.assertEqual(relay.Relay(chat.relay.path).snapshot()['requests'], {})

    def test_reviewer_is_capability_based_without_builtin_member_names(self):
        chat = self.make({'writer': self.fake('codex'), 'tester': self.fake('claude')})
        items = [{'成员': 'writer', '做什么': '写文件', '接力': True}]
        with patch('memorynet.groupchat.threading.Thread.start'):
            chat._offer_assignments(items, ['writer', 'tester'], '', 1)
            chat.answer_build(next(iter(chat.build_requests)), True)
        run = next(iter(chat.relay.snapshot()['runs'].values()))
        self.assertEqual(run['steps'][0]['reviewer'], 'tester')
        chat.stop_round()

    def test_no_eligible_or_invalid_explicit_reviewer_stops_before_card(self):
        chat = self.chat()
        notices = []
        chat.on_event = lambda kind, data: notices.append(data.get('text', ''))
        for reviewer, invited, capable in ((None, ['codex'], True), ('codex', ['codex', 'claude'], True),
                                           ('missing', ['codex', 'claude'], True), ('claude', ['codex'], True),
                                           ('claude', ['codex', 'claude'], False), (None, ['codex', 'claude'], False)):
            with self.subTest(reviewer=reviewer, invited=invited, capable=capable):
                item = {'成员': 'codex', '做什么': '写文件', '接力': True}
                if reviewer is not None:
                    item['验收人'] = reviewer
                with patch.object(chat.members['claude'], 'can_run_commands', capable):
                    chat._offer_assignments([item], invited, '', 1)
                self.assertEqual(chat.build_requests, {})
                self.assertEqual(chat.assignment_jobs, [])
                self.assertEqual(chat.claim_queue, [])
                self.assertEqual(chat.relay.snapshot()['runs'], {})
                self.assertIn('没有合格的验收人', notices[-1])
        del chat.members['claude']
        chat._offer_assignments([{'成员': 'codex', '做什么': '写文件', '接力': True}], ['codex', 'claude'], '', 1)
        self.assertEqual(chat.build_requests, {})

    def test_approval_revalidates_reviewer_and_bound_project(self):
        chat = self.chat()
        for changed_project in (False, True):
            self.reserve(chat, card=True)
            rid = next(iter(chat.build_requests))
            with patch('memorynet.groupchat.threading.Thread.start') as start:
                if changed_project:  # roadmap 20: the plan's project was taken off the list (a mere switch keeps it)
                    chat.remove_project(chat.project())
                    chat.answer_build(rid, True)
                else:
                    with patch.object(chat.members['claude'], 'can_run_commands', False):
                        chat.answer_build(rid, True)
                start.assert_not_called()
            self.assertEqual(chat.relay.snapshot()['runs'], {})
            self.assertEqual(chat.build_requests, {})

    def test_relay_claims_must_exist_or_be_marked_new(self):
        # 2026-11-01: a plan named webui/app.js while the file is memorynet/webui/app.js; the member then
        # could not touch it. Relay plans now stop before the card; plain assignments may still create files.
        chat = self.chat()
        notices = []
        chat.on_event = lambda kind, data: notices.append(data.get('text', '')) if kind == 'notice' else None
        (self.project / 'memorynet' / 'webui').mkdir(parents=True)
        (self.project / 'memorynet' / 'webui' / 'app.js').write_text('', encoding='utf-8')
        def offer(files, new=None, relay_plan=True):
            item = {'成员': 'codex', '做什么': '改文件', '文件': files}
            if relay_plan:
                item['接力'] = True
            if new is not None:
                item['新建'] = new
            chat._offer_assignments([item], ['codex', 'claude'], '', 1)
        offer(['webui/app.js'])
        self.assertEqual(chat.build_requests, {})
        self.assertIn('webui/app.js 在项目里找不到，可能是：memorynet/webui/app.js', notices[-1])
        offer(['readme.txt', 'other.txt'], new=['readme.txt'])  # only the marked one may be missing
        self.assertEqual(chat.build_requests, {})
        self.assertIn('other.txt 在项目里找不到', notices[-1])
        offer(['a.txt'], new=['b.txt'])
        self.assertIn('"新建"里的文件也必须写在"文件"里', notices[-1])
        before = len(notices)
        offer(['README.TXT', 'Memorynet\\WebUI\\app.js', 'new.txt'], new=['new.txt'])
        self.assertEqual(len(chat.build_requests), 1)
        self.assertEqual(len(notices), before)
        # Checked again on approval: the file went away while the card waited
        (self.project / 'readme.txt').unlink()
        with patch('memorynet.groupchat.threading.Thread.start') as start:
            chat.answer_build(next(iter(chat.build_requests)), True)
            start.assert_not_called()
        self.assertIn('readme.txt 在项目里找不到', notices[-1].lower())
        self.assertEqual(chat.relay.snapshot()['runs'], {})
        # A plain assignment is not a relay: an unmarked new file is still allowed
        before = len(notices)
        with patch('memorynet.groupchat.threading.Thread.start'):
            offer(['brand_new.txt'], relay_plan=False)
        self.assertEqual(len(chat.assignment_jobs), 1)
        self.assertFalse(any('找不到' in n for n in notices[before:]))
        chat.stop_round()

    def test_automatic_two_step_pipeline_merges_files_and_delivers_generated_picture(self):
        chat = self.chat()
        chat.gallery.thumbnailer = lambda raw: raw
        task = chat.gallery.start_task('交接图', 1, '交接图')
        seen, finished = [], threading.Event()
        def first_send(prompt, cancel, **options):
            (pathlib.Path(options['project']) / 'a.txt').write_text('已合回', encoding='utf-8')
            item = chat.gallery.add(task, 1, [('seven.png', PNG)])[0]
            return '完成<接力结果>{"图片":["画廊' + str(item['id']) + '"],"文件":["a.txt"]}</接力结果>'
        def second_send(prompt, cancel, **options):
            if '[排队之后的群聊，逐条原文]' in prompt:
                self.assertNotIn('project', options)
                self.assertIn('完成', prompt)
                return '{"继续":true}'
            work = pathlib.Path(options['project'])
            self.assertEqual((work / 'a.txt').read_text(encoding='utf-8'), '已合回')
            seen.extend(options['images'])
            (work / 'b.txt').write_text('已接力', encoding='utf-8')
            return '完成'
        finish = chat._finish_assignment
        workers = []
        continue_job = chat._continue_job
        def tracked_job(*args, **kwargs):
            workers.append(threading.current_thread())
            return continue_job(*args, **kwargs)
        def finish_and_signal(job):
            finish(job)
            if not chat.assignment_jobs:
                finished.set()
        items = [{'编号': '产出', '成员': 'codex', '做什么': '产出图', '文件': ['a.txt'], '新建': ['a.txt'], '接力': True},
                 {'编号': '接图', '成员': 'claude', '做什么': '接图', '文件': ['b.txt'], '新建': ['b.txt'], '等谁': ['产出']}]
        with patch.object(chat, 'starts_directly', return_value=False), \
                patch.object(chat, '_prepare', side_effect=lambda text, invited, uid: {invited[0]: ''}), \
                patch.object(chat, 'prompt', side_effect=lambda member, invited, text, *a, **kw: text), \
                patch.object(chat, '_wind_down'), patch.object(chat, '_finish_assignment', side_effect=finish_and_signal), \
                patch.object(chat, '_continue_job', side_effect=tracked_job), \
                patch.object(chat, '_call_reviewer', side_effect=lambda job: chat.relay.update(*job['relay'], review='通过')), \
                patch('memorynet.changes.Shadow') as shadow, \
                patch.object(chat.members['codex'], 'send', side_effect=first_send), \
                patch.object(chat.members['claude'], 'send', side_effect=second_send), \
                patch.object(chat, 'send', side_effect=AssertionError('不依赖用户再发消息')):
            # A checkpoint is there (2026-11-06: Codex is always fixed on now, and a round with maximum permissions
            # never changes anything without one; a fake store, no user data touched).
            store = shadow.return_value
            store.available = True
            store.snapshot.side_effect = lambda label: label
            store.skipped = store.unsaved = []
            store.changes.return_value = {'added': [], 'modified': [], 'deleted': []}
            chat._offer_assignments(items, ['codex', 'claude'], '已批准的接力', 1)
            self.assertEqual(seen, [])
            self.assertEqual(len(chat.build_requests), 1)
            chat.answer_build(next(iter(chat.build_requests)), True)
            try:
                self.assertTrue(finished.wait(10), '接力没有自动结束')
            finally:
                # Assignment completion precedes the worker's final cleanup/reviewer dispatch.
                # Keep its patches, database and project alive until both workers have returned.
                if not finished.is_set():
                    chat.stop_round()
                for worker in workers:
                    worker.join(10)
                    if worker.is_alive():
                        chat.stop_round()
                        worker.join(10)  # bounded: a stuck worker must fail the test, never hang the whole run
                        self.fail('接力线程没有结束')
                self.assertTrue(chat._stop_calls(), '接力后的审核调用没有结束')
            self.assertEqual(len(workers), 2)
        run = next(iter(chat.relay.snapshot()['runs'].values()))
        self.assertEqual([s['status'] for s in run['steps']], ['完成', '完成'])
        self.assertEqual(run['steps'][1]['delivered'], ['画廊2'])
        self.assertEqual(seen, [('seven.png', PNG, 'png')])
        self.assertEqual((self.project / 'b.txt').read_text(encoding='utf-8'), '已接力')

    def test_success_invokes_next_member_with_exact_picture_without_user_send(self):
        chat = self.chat()
        first, second = self.reserve(chat)
        first['ok'], first['output'] = True, {'图片': ['画廊7'], '文件': ['a.txt']}
        chat._finish_assignment(first)
        chat.relay.update(*first['relay'], review='通过')  # its 验收人 said so (user 2026-11-23)
        attached, called = [], []
        def picture(key):
            attached.append(key)
            return Attachment('exact.png', b'exact-seven', 'image/png')
        def answer(*args, **kwargs):
            called.append(chat.busy['claude'].copy())
            self.assertIn('画廊7', args[0])
            self.assertIn('a.txt', args[0])
            second['ok'] = True
            return {}
        with patch.object(chat, '_reference_attachment', side_effect=picture), patch.object(chat, '_round', side_effect=answer), \
                patch.object(chat, 'send', side_effect=AssertionError('不需要用户发消息')):
            chat.continue_build('claude', '任务', '第二棒', 1, ['b.txt'], second)
        self.assertEqual(attached, [('gallery', 7)])
        self.assertEqual(called[0]['images'], [('exact.png', b'exact-seven', 'image/png')])
        self.assertEqual(chat.assignment_jobs, [])

    def test_missing_picture_stops_before_call_and_never_uses_recent_picture(self):
        chat = self.chat()
        first, second = self.reserve(chat, ['画廊999'])
        first['ok'] = True
        chat._finish_assignment(first)
        chat.relay.update(*first['relay'], review='通过')
        with patch.object(chat, '_round') as run, patch.object(chat, 'recent_pictures') as recent:
            with self.assertRaises(KeyError):
                chat.continue_build('claude', '任务', '第二棒', 1, ['b.txt'], second)
        run.assert_not_called()
        recent.assert_not_called()
        self.assertEqual(chat.busy_members(), {})
        self.assertTrue(chat.relay.snapshot()['runs'][second['relay'][0]]['halted'])

    def test_failure_stops_even_independent_jobs_and_only_reports_once(self):
        chat = self.chat()
        first, second = self.reserve(chat)
        second['needs'] = []
        entry = chat._register_task('claude', {'progress_job': second})
        second['task_entry'] = entry
        events = []
        chat.on_event = lambda kind, data: events.append(data.get('text', ''))
        chat._finish_assignment(first)
        chat._finish_assignment(first)
        self.assertTrue(second['stopped'].is_set())
        self.assertTrue(entry['cancel'].is_set())
        self.assertEqual(sum('接力已停止' in text for text in events), 1)
        self.assertEqual(chat.assignment_jobs, [])

    def test_actual_connector_options_and_delivery_receipt_are_recorded(self):
        chat = self.chat()
        first, second = self.reserve(chat)
        rid, index = first['relay']
        chat.busy['codex'] = {'relay': first['relay'], 'relay_pictures': ['画廊7'],
                              'images': [('seven.png', b'seven', 'image/png')]}
        with patch.object(chat.members['codex'], 'send', return_value='收到') as send:
            chat.converse('codex', '软件接力')
        self.assertEqual(send.call_args.kwargs['images'], [('seven.png', b'seven', 'image/png')])
        step = chat.relay.snapshot()['runs'][rid]['steps'][index]
        self.assertEqual(step['attempted'], ['画廊7'])
        self.assertEqual(step['delivered'], ['画廊7'])
        chat.relay.update(rid, index, delivered=[])
        with patch.object(chat.members['codex'], 'send', side_effect=RuntimeError('失败')):
            with self.assertRaises(RuntimeError):
                chat.converse('codex', '软件接力')
        self.assertEqual(chat.relay.snapshot()['runs'][rid]['steps'][index]['delivered'], [])
        chat.stop_round()

    def test_needs_decision_and_unmerged_changes_block_success(self):
        for outcome, handoff in (({'unmerged_files': ['a.txt']}, {}), ({}, {'需拍板': True}),
                                 ({'build': {'problem': '合回未核实'}}, {})):
            chat = self.chat()
            first, second = self.reserve(chat)
            stats = dict(outcome, reply='完成', seconds=0, sent_chars=0, prompt_chars=0, fetches=0)
            with patch.object(chat, '_prepare', return_value={'codex': ''}), \
                    patch.object(chat, '_build', return_value=stats), \
                    patch.object(chat, '_finish', return_value={'relay_result': handoff}), \
                    patch.object(chat, '_wind_down'), patch.object(chat, '_record_stats'):
                chat._round('', ['codex'], 1, [], 0,
                            change={'member': 'codex', 'files': ['a.txt'], 'job': first, 'request': '任务'})
            self.assertFalse(first['ok'])
            chat._release_claim('codex')
            chat._finish_assignment(first)
            self.assertTrue(second['stopped'].is_set())

    def test_malformed_result_requests_decision_instead_of_silent_continuation(self):
        chat = self.chat()
        notices = []
        chat.on_event = lambda kind, data: notices.append(data.get('text', ''))
        with patch.object(chat, 'note_model'):
            result = chat._finish('codex', {'reply': '已做<接力结果>{"图片":["最近一张"]}</接力结果>'}, 1)
        self.assertTrue(result['relay_result']['需拍板'])
        self.assertNotIn('<接力结果>', result['text'])
        self.assertTrue(any('接力内容没有执行，需要核实' in text for text in notices))

    def test_stopped_worker_records_late_unmerged_evidence_without_resuming(self):
        chat = self.chat()
        first, second = self.reserve(chat)
        def stopped_build(*args):
            chat.stop_round()
            return {'reply': '中断', 'unmerged_files': ['a.txt'], 'error': RuntimeError('已停止')}
        with patch.object(chat, '_prepare', return_value={'codex': ''}), \
                patch.object(chat, '_build', side_effect=stopped_build), patch.object(chat, '_finish', return_value={}), \
                patch.object(chat, '_record_stats'), patch.object(chat, '_wind_down'):
            chat._round('', ['codex'], 1, [], 0,
                        change={'member': 'codex', 'files': ['a.txt'], 'job': first, 'request': '任务'})
        chat._release_claim('codex')
        run = chat.relay.snapshot()['runs'][first['relay'][0]]
        self.assertEqual(run['steps'][0]['status'], '停止')
        self.assertEqual(run['steps'][0]['evidence']['unmerged_files'], ['a.txt'])
        self.assertTrue(run['halted'])

    # 验收 (user 2026-11-23): the leg after waits for 通过; 需修改 sends it back, at most MAX_REWORK times.
    def finished_first(self, chat):
        first, second = self.reserve(chat)
        first['ok'] = True
        with patch.object(chat, '_call_reviewer'):
            chat._finish_assignment(first)
        return first, second

    def test_next_leg_starts_only_after_the_reviewer_passes(self):
        chat = self.chat()
        first, second = self.finished_first(chat)
        self.assertEqual(chat.relay.step(*first['relay'])[0]['review'], '待验收')
        started = threading.Event()
        def answer(*args, **kwargs):
            started.set()
            second['ok'] = True
            return {}
        # The review gate is under test. Record the next review request without starting a CLI in the fixture's project.
        with patch.object(chat, '_round', side_effect=answer), patch.object(chat, '_call_reviewer') as review:
            worker = threading.Thread(target=chat.continue_build, args=('claude', '任务', '第二棒', 1, ['b.txt'], second))
            worker.start()
            try:
                self.assertFalse(started.wait(0.6), '验收还没给结果，后一棒就开始了')
                chat._relay_verdict('claude', first['relay'], '通过', '')
                self.assertTrue(started.wait(5), '验收通过后后一棒没有开始')
            finally:
                if not started.is_set():
                    second['stopped'].set()
                worker.join(5)
            self.assertFalse(worker.is_alive(), '接力线程没有结束')
            review.assert_called_once_with(second)
        self.assertEqual(chat.relay.step(*first['relay'])[0]['review'], '通过')

    def test_needs_changes_goes_back_to_the_member_then_stops_after_the_limit(self):
        chat = self.chat()
        first, second = self.finished_first(chat)
        notices = []
        chat.on_event = lambda kind, data: notices.append(data.get('text', ''))
        sent = []
        with patch.object(chat, '_space_thread', side_effect=lambda fn, *args, **kw: sent.append(args)):
            for n in range(1, MAX_REWORK + 1):
                chat._relay_verdict('claude', first['relay'], '需修改', f'第{n}次：边界没处理')
                step = chat.relay.step(*first['relay'])[0]
                self.assertEqual((step['rework'], step['status'], step['review']), (n, '等待', '待验收'))
                self.assertEqual(sent[-1][0], 'codex')
                self.assertIn(f'第{n}次：边界没处理', sent[-1][2])
                self.assertEqual(sent[-1][4], ['a.txt'])
                self.assertEqual(sent[-1][5]['relay'], first['relay'])
            chat._relay_verdict('claude', first['relay'], '需修改', '还是不行')
        self.assertEqual(len(sent), MAX_REWORK)
        _step, halted = chat.relay.step(*first['relay'])
        self.assertTrue(halted)
        self.assertTrue(second['stopped'].is_set())
        self.assertTrue(any(f'已退回修改 {MAX_REWORK} 次' in text for text in notices))
        chat.stop_round()

    def test_a_reworked_leg_calls_the_same_reviewer_again(self):
        chat = self.chat()
        first, _second = self.finished_first(chat)
        sent = []
        with patch.object(chat, '_space_thread', side_effect=lambda fn, *args, **kw: sent.append(args)):
            chat._relay_verdict('claude', first['relay'], '需修改', '再改')
        rework = sent[0][5]
        rework['ok'] = True
        with patch.object(chat, '_take_call', return_value=True) as take, patch.object(chat, '_deliver_calls'):
            chat._finish_assignment(rework)
        self.assertEqual(take.call_args.args[:2], ('codex', 'claude'))
        self.assertEqual(take.call_args.kwargs['context']['relay'], first['relay'])
        self.assertIn('审核结果', take.call_args.args[2])
        chat.stop_round()

    def test_dry_handoff_does_not_block_the_relay_sheets_reviewer(self):
        chat = self.chat()
        first, _ = self.finished_first(chat)
        chat.busy['codex'] = {'call_hop': 1, 'return_to': 'claude'}
        key = (chat.space_id, 'codex')
        chat._call_gates = {key: {'hop': 1}}
        stats = {}
        tools = memory_tools.MemoryTools(chat, 'codex', stats)
        self.assertIn('不存在', tools.run('handoff', {'成员': 'x', '做什么': '复核'}))
        self.assertIn('已登记', tools.run('handoff', {'成员': 'claude', '做什么': '交回结果'}))
        self.assertEqual(chat._call_gates[key], {'hop': 1})
        saved = chat._finish('codex', dict(stats, reply='本棒完成。'), None)
        self.assertEqual(saved['handoff']['back'], '交回结果')
        with patch.object(chat, '_take_call', return_value=True) as take, patch.object(chat, '_deliver_calls'):
            chat._call_reviewer(first)
        take.assert_called_once()
        self.assertEqual(take.call_args.args[:2], ('codex', 'claude'))
        self.assertEqual(take.call_args.kwargs['context']['relay'], first['relay'])

    def test_reviewer_round_result_decides_and_prose_user_does_not_stop(self):
        chat = self.chat()
        first, _second = self.finished_first(chat)
        events = []
        chat.on_event = lambda kind, data: events.append((kind, data))
        entry = chat.busy['claude'] = {'task': '验收', 'progress_kind': 'review', 'call_hop': 1,
                                       'called_by': 'codex', 'relay_review': first['relay']}
        chat._taken({'claude': entry})
        with patch.object(chat, '_relay_verdict') as verdict:
            chat._wind_down('claude', '', {'text': '@用户 看过了，没问题。<交给>{"审核结果":"通过"}</交给>'}, 0)
        verdict.assert_called_once()
        self.assertEqual(verdict.call_args.args[:3], ('claude', first['relay'], '通过'))
        self.assertFalse([d for k, d in events if k == 'call_stopped' and d['reason'] == '交给用户等决定'])
        chat.stop_round()

    def test_reviewer_round_without_result_leaves_a_card_to_ask_again(self):
        chat = self.chat()
        first, second = self.finished_first(chat)
        entry = chat.busy['claude'] = {'task': '验收', 'return_task': '验收第一棒', 'progress_kind': 'review',
                                       'call_hop': 1, 'called_by': 'codex', 'relay_review': first['relay']}
        chat._taken({'claude': entry})
        chat._wind_down('claude', '', {'text': '看了一下。'}, 0)
        cards = chat.held_call_cards()
        self.assertEqual([(c['reason'], c['to']) for c in cards], [('没给验收结果', 'claude')])
        self.assertIn('没给出通过还是需修改', cards[0]['text'])
        self.assertFalse(chat.relay.step(*first['relay'])[1])  # still waiting, not stopped
        self.assertFalse(second['stopped'].is_set())
        chat.stop_round()

    def test_leg_handed_to_the_user_waits_with_a_card_for_the_reviewer(self):
        chat = self.chat()
        first, _second = self.reserve(chat)
        first['ok'] = True
        chat._call_gates = {(chat.space_id, 'codex'): {'user': True}}
        with patch.object(chat, '_take_call') as take:
            chat._finish_assignment(first)
        take.assert_not_called()
        self.assertEqual([(c['reason'], c['to']) for c in chat.held_call_cards()], [('没给验收结果', 'claude')])
        chat.stop_round()

    def test_repair_handoff_preserves_the_pending_review_for_the_step_owner(self):
        chat = self.make({'codex': self.fake('codex'), 'claude': self.fake('claude'), 'gpt': self.fake('claude')})
        first, _ = self.finished_first(chat)
        ref = first['relay']
        chat.busy['codex'] = {'relay': ref}
        with patch.object(chat, '_take_call', return_value=True) as take:
            self.assertTrue(chat._call_at('codex', '先修弹窗。', {'target': 'gpt', 'what': '修弹窗'}))
            repair = take.call_args.kwargs['context']
            self.assertEqual(repair['relay_followup'], ref)
            self.assertNotIn('relay', repair)
            entry = {'return_to': 'codex', 'return_task': '修弹窗', 'relay_followup': ref}
            self.assertTrue(chat._hand_back('gpt', entry, '已经修好。', note='返修完成，请复测。'))
            self.assertEqual(take.call_args.kwargs['context']['relay_followup'], ref)
            chat.busy['codex'] = {'relay_followup': ref}
            self.assertTrue(chat._call_at('codex', '复测过了。', {'target': 'claude', 'what': '验收复测'}))
            review = take.call_args.kwargs['context']
            self.assertEqual(review['relay'], ref)
            self.assertEqual(review['kind'], 'review')
        chat.stop_round()

    def test_stale_review_card_or_queued_call_cannot_restart_an_accepted_step(self):
        chat = self.chat()
        first, _ = self.finished_first(chat)
        ref = first['relay']
        entry = {'relay_review': ref, 'called_by': 'codex', 'task': '验收'}
        for _ in range(2):
            chat._relay_review_missing('claude', entry)
        self.assertEqual(len(chat.held_call_cards()), 1)
        card = chat.held_call_cards()[0]
        queued = chat.held_calls[card['id']][7]
        chat._relay_verdict('claude', ref, '通过', '')
        self.assertFalse(chat.held_call_cards())
        with self.assertRaisesRegex(ValueError, '验收状态已更新'):
            chat.resume_call(card['id'])
        with patch.object(chat, '_answer_call') as answer:
            chat._call_round('codex', 'claude', '验收', context=queued)
        answer.assert_not_called()
        chat.stop_round()

    # Codex and GPT reviews 2026-11-23: a rework must not wait on the leg that waits for it, must hand on its own output,
    # and a review that will never come must stop the sheet instead of leaving the next leg waiting.
    def send_back(self, chat, first):
        sent = []
        with patch.object(chat, '_space_thread', side_effect=lambda fn, *args, **kw: sent.append(args)):
            chat._relay_verdict('claude', first['relay'], '需修改', '再改')
        return sent[0][5]

    def test_a_rework_claims_its_files_before_the_leg_that_waits_for_it(self):
        for later, files in (('codex', ['b.txt']), ('claude', ['a.txt'])):  # same member; same file
            with self.subTest(later=later):
                chat = self.chat()
                items = [{'编号': '一', '成员': 'codex', '做什么': '第一棒', '文件': ['a.txt'], '新建': ['a.txt'],
                          '验收人': 'claude', '接力': True},
                         {'编号': '二', '成员': later, '做什么': '第二棒', '文件': files, '新建': files, '等谁': ['一']}]
                with patch('memorynet.groupchat.threading.Thread.start'), patch.object(chat, 'starts_directly', return_value=True):
                    chat._offer_assignments(items, ['codex', 'claude'], '已经同意的任务', 1)
                    chat.answer_build(next(iter(chat.build_requests)), True)
                first, second = chat.assignment_jobs
                first['ok'] = True
                with patch.object(chat, '_call_reviewer'):
                    chat._finish_assignment(first)
                rework = self.send_back(chat, first)
                self.assertIn(second['ticket'], chat.claim_queue)  # the later leg still holds its place
                self.assertEqual(chat._claim_builder('codex', rework['ticket'][1], job=rework), 'codex')
                chat._release_claim('codex')
                chat.stop_round()

    def test_a_rework_of_a_leg_without_files_keeps_the_whole_project(self):
        chat = self.chat()
        first, _second = self.finished_first(chat)
        chat.relay.update(*first['relay'], files=None)
        self.assertIsNone(self.send_back(chat, first)['ticket'][1])
        chat.stop_round()

    def test_the_next_leg_gets_what_the_passed_rework_handed_over(self):
        chat = self.chat()
        first, second = self.reserve(chat)
        first['ok'], first['output'] = True, {'图片': ['画廊7'], '文件': ['old-output.txt']}
        with patch.object(chat, '_call_reviewer'):
            chat._finish_assignment(first)
        rework = self.send_back(chat, first)
        rework['ok'], rework['output'] = True, {'图片': ['画廊8'], '文件': ['new-output.txt']}
        with patch.object(chat, '_take_call', return_value=True), patch.object(chat, '_deliver_calls'):
            chat._finish_assignment(rework)
        chat._relay_verdict('claude', first['relay'], '通过', '')
        attached, prompts = [], []
        def picture(key):
            attached.append(key)
            return Attachment('p.png', b'p', 'image/png')
        def answer(*args, **kwargs):
            prompts.append(args[0])
            second['ok'] = True
            return {}
        with patch.object(chat, '_reference_attachment', side_effect=picture), patch.object(chat, '_round', side_effect=answer):
            chat.continue_build('claude', '任务', '第二棒', 1, ['b.txt'], second)
        self.assertIn('new-output.txt', prompts[0])
        self.assertNotIn('old-output.txt', prompts[0])
        self.assertEqual(attached, [('gallery', 8)])

    def test_a_reworked_leg_is_reviewed_only_by_the_one_who_sent_it_back(self):
        chat = self.make({'codex': self.fake('codex'), 'claude': self.fake('claude'), 'gpt': self.fake('claude')})
        first, _second = self.finished_first(chat)
        for pinned, expected in ((True, 'claude'), (False, ['claude', 'gpt'])):
            chat.pending_calls.clear()
            chat._take_call('codex', 'claude', '验收', context={'kind': 'review', 'relay': first['relay'],
                                                                'pinned': pinned, 'authors': ['codex']})
            self.assertEqual(chat.pending_calls['codex'][-1][0], expected)
        chat.stop_round()

    def test_a_queued_review_taken_back_stops_the_sheet(self):
        chat = self.chat()
        first, second = self.finished_first(chat)
        chat.call_queue.put(('codex', 'claude', '验收', 1, chat.space_id, time.time(),
                             {'id': 'queued-review', 'relay': first['relay'], 'kind': 'review'}))
        chat.cancel_handoff('queued-review')
        self.assertTrue(chat.relay.step(*first['relay'])[1])
        self.assertTrue(second['stopped'].is_set())

    def test_a_review_with_nobody_left_to_take_it_stops_the_sheet(self):
        chat = self.chat()
        first, second = self.finished_first(chat)
        chat._call_round('codex', ['nobody'], '验收', context={'relay': first['relay'], 'kind': 'review'})
        self.assertTrue(chat.relay.step(*first['relay'])[1])
        self.assertTrue(second['stopped'].is_set())

    def test_a_refused_result_still_stops_for_the_user(self):
        chat = self.chat()
        chat.busy['claude'] = {'progress_kind': 'review', 'call_hop': 1}
        _shown, action = chat._read_handoff(
            'claude', '@用户 看过了。<交给>{"审核结果":"通过","审核结果":"需修改"}</交给>')
        self.assertEqual(action.get('reason'), '交给用户等决定')
        self.assertNotIn('review_result', action)
        chat.busy.pop('claude')

    def test_a_leg_handed_to_the_user_with_its_reviewer_gone_stops_without_a_card(self):
        chat = self.chat()
        first, second = self.reserve(chat)
        chat.relay.update(*first['relay'], reviewer='nobody')
        first['ok'] = True
        chat._call_gates = {(chat.space_id, 'codex'): {'user': True}}
        chat._finish_assignment(first)
        self.assertEqual(chat.held_call_cards(), [])
        self.assertTrue(chat.relay.step(*first['relay'])[1])
        self.assertTrue(second['stopped'].is_set())

    def test_a_relay_sheet_written_in_the_chat_becomes_one_card(self):
        # 2026-11-23: "Codex 修 → Claude 验收 → 通过就根治" lived only in the chat; written as a sheet it is one card
        chat = self.chat()
        plan = [{'编号': '修', '成员': 'codex', '做什么': '修两处', '文件': ['a.txt'], '新建': ['a.txt'], '验收人': 'claude', '接力': True},
                {'编号': '根治', '成员': 'codex', '做什么': '根治', '文件': ['a.txt'], '新建': ['a.txt'], '等谁': ['修'],
                 '接力': True}]
        # a plain <分工> in the chat stays as it was: nothing happens from it
        self.assertFalse(chat._offer_chat_plan({'claude': {'assignments': [{'成员': 'codex', '做什么': '改'}]}},
                                               ['claude'], '', 1))
        self.assertEqual(chat.build_requests, {})
        with patch('memorynet.groupchat.threading.Thread.start') as start:
            self.assertTrue(chat._offer_chat_plan({'claude': {'assignments': plan}}, ['claude'], '按这个顺序来', 1))
            start.assert_not_called()
        cards = [r for r in chat.build_requests.values() if 'relay_items' in r]
        self.assertEqual(len(cards), 1)
        self.assertEqual([i['验收人'] for i in cards[0]['relay_items']], ['claude', 'claude'])
        self.assertEqual(chat.assignment_jobs, [])

    def test_team_mode_asks_one_planner_then_holds_the_plan_for_approval(self):
        from tests.test_calls import Talking

        planner, partner = Talking('Claude'), Talking('Codex')
        for member in (planner, partner):
            member.can_change_files = member.can_run_commands = member.max_power = True
        chat = self.make({'claude': planner, 'codex': partner})
        chat.set_mode('team')
        planner.reply = ('请选 A 本地文件，或 B 在线来源。'
                         '<要动手>{"做什么":"先改文件"}</要动手>'
                         '<交给>{"成员":"codex","做什么":"马上开工"}</交给>')
        with patch.object(chat, '_free_change') as change:
            result = chat.send('整理现有资料，给我安排一个团队任务。')
            change.assert_not_called()
        self.assertIn('请选 A', result['claude']['text'])
        self.assertEqual(result['claude']['handoff'], {})
        self.assertIn('团队任务', planner.prompts[-1])
        self.assertIn('{"文件":["说明.txt"],"新建":["说明.txt"]}', planner.prompts[-1])
        self.assertFalse(partner.prompts)
        self.assertFalse(chat.build_requests)
        self.assertFalse(chat.assignment_jobs)

        plan = [{'编号': 'A', '成员': 'claude', '做什么': '整理说明', '文件': ['a.txt'], '新建': ['a.txt'], '验收人': 'codex'},
                {'编号': 'B', '成员': 'codex', '做什么': '核对清单', '文件': ['b.txt'], '新建': ['b.txt'], '验收人': 'claude'},
                {'编号': 'C', '成员': 'claude', '做什么': '合并交付', '等谁': ['A', 'B'], '验收人': 'codex'}]
        planner.reply = '按你选的本地文件做。<接力单>' + json.dumps(plan, ensure_ascii=False) + '</接力单>'
        chat.send('选 A。')
        [card] = chat.build_request_cards()
        self.assertEqual([step['编号'] for step in card['relay_items']], ['A', 'B', 'C'])
        self.assertEqual(card['relay_items'][-1]['等谁'], ['A', 'B'])
        self.assertFalse(chat.assignment_jobs)
        self.assertFalse(partner.prompts)
        with patch.object(chat, '_space_thread') as dispatch:
            chat.answer_build(card['id'], True)
        self.assertEqual(dispatch.call_count, 3)
        self.assertEqual(chat.assignment_jobs[2]['needs'], chat.assignment_jobs[:2])

    def test_auto_single_leg_cards_wait_for_confirmation_even_for_readonly_work(self):
        from tests.test_calls import Talking

        members = {name: Talking(name.title()) for name in ('codex', 'claude', 'gpt')}
        for member in members.values():
            member.can_change_files = member.can_run_commands = member.max_power = True
        chat = self.make(members)
        chat.set_mode('auto')
        local = chat.caretaker.models
        original = local.chat_json
        decision = {'方式': '团队任务', '成员': ['gpt'], '明确要求派工': True}
        self.enterContext(patch.object(local, 'chat_json',
                          side_effect=lambda prompt, **kw: decision if '群聊调度员' in prompt else original(prompt, **kw)))
        common = {'编号': 'A', '成员': 'codex', '做什么': '新建 a.txt', '文件': ['a.txt'], '新建': ['a.txt'], '验收人': 'claude'}
        cases = (
            ('甲', 'codex', '@Codex 请出一张只有一棒的团队分工卡，先出卡，等我确认开工。', common),
            ('乙', 'claude', '@Claude 请出一张只有一棒的只读分工卡，等我点确认开工。', {
                '编号': 'R', '成员': 'claude', '做什么': '读取三个文件', '只读': True, '验收人': 'codex'}),
            ('丙', 'codex', '@Codex 请分配工作，把新建 b.txt 交给你，GPT 验收，等我确认。', {
                **common, '做什么': '新建 b.txt', '文件': ['b.txt'], '新建': ['b.txt'], '验收人': 'gpt'}),
        )
        for lane, name, message, leg in cases:
            planner = members[name]
            planner.reply = ('先等确认。<要动手>{"做什么":"现在写文件"}</要动手>'
                             '<接力单>' + json.dumps([leg], ensure_ascii=False) + '</接力单>')
            decision['成员'] = [name]
            result = chat.send(message.split(' ', 1)[1], lane=lane)
            self.assertEqual(list(result), [name])
            self.assertIsNone(planner.offered[-1].get('project'))
            self.assertIsNone(planner.offered[-1].get('project_gate'))
            self.assertFalse(chat.assignment_jobs)
            self.assertFalse(chat.file_claims)
        cards = {card['lane']: card for card in chat.build_request_cards()}
        self.assertEqual(set(cards), {'甲', '乙', '丙'})
        self.assertTrue(all(card['team_plan'] for card in cards.values()))
        [read] = cards['乙']['relay_items']
        self.assertTrue(read['只读'])
        self.assertNotIn('文件', read)
        self.assertFalse(any((self.project / f).exists() for f in ('a.txt', 'b.txt')))
        self.assertFalse(members['gpt'].prompts)

        decision.update({'方式': '单人', '成员': ['codex'], '明确要求派工': False})
        members['codex'].reply = '在对应回复下方。'
        chat.send('@Codex 昨天那张分工卡的确认开工按钮在哪？', lane='丁')
        self.assertEqual({card['id'] for card in chat.build_request_cards()}, {card['id'] for card in cards.values()})
        self.assertFalse(chat.assignment_jobs)

        with patch.object(chat, '_space_thread') as dispatch:
            for lane in ('甲', '乙', '丙'):
                chat.answer_build(cards[lane]['id'], True)
        self.assertEqual(dispatch.call_count, 3)
        self.assertEqual([job['readonly'] for job in chat.assignment_jobs], [False, True, False])
        self.assertEqual([ticket[1] for ticket in chat.claim_queue], [['a.txt'], ['b.txt']])

    def test_auto_team_choice_is_clicked_and_continues_the_same_plan(self):
        from tests.test_calls import Talking

        planner, partner = Talking('Claude'), Talking('Codex')
        for member in (planner, partner):
            member.can_change_files = member.can_run_commands = member.max_power = True
        chat = self.make({'claude': planner, 'codex': partner})
        chat.set_mode('auto')
        team = {'方式': '团队任务', '成员': ['claude']}
        real_chat = chat.caretaker.models.chat_json
        self.enterContext(patch.object(chat.caretaker.models, 'chat_json',
                                       side_effect=lambda prompt, **kw: team if '群聊调度员' in prompt else real_chat(prompt, **kw)))
        planner.reply = ('有两种写法。<团队选择>{"问题":"用哪种语言？","选项":[{"标题":"中文","说明":"中文交付"},'
                         '{"标题":"英文","说明":"英文交付"}]}</团队选择>')
        chat.send('请安排两个人分别整理材料，再找人验收。')
        [choice] = chat.build_request_cards()
        self.assertEqual(choice['team_choice']['options'][0]['label'], '中文')
        self.assertEqual(chat.net.care_original_text(choice['reply_id']), '有两种写法。')
        self.assertFalse(chat.assignment_jobs)
        self.assertFalse(partner.prompts)
        with self.assertRaisesRegex(ValueError, '选项'):
            chat.answer_team(choice['id'], 8)
        self.assertIn(choice['id'], chat.build_requests)
        planner.reply = ('可以确认分工。<接力单>[{"编号":"A","成员":"codex","做什么":"用中文写结果",'
                         '"文件":["a.txt"],"验收人":"claude"}]</接力单>')
        other = chat._register_task('claude', {'task': '在另一个附栏工作', 'lane': '其他附栏'})
        self.addCleanup(chat._free, 'claude', other)
        with patch.object(chat, '_space_thread', side_effect=lambda fn, *a, **kw: fn(*a)):
            chat.answer_team(choice['id'], 0)
            [repair] = chat.build_request_cards()
            self.assertEqual(repair['team_choice']['kind'], 'repair')
            self.assertIn('a.txt', repair['team_choice']['question'])
            self.assertFalse(chat.assignment_jobs)
            planner.reply = planner.reply.replace('"文件":["a.txt"]', '"文件":["a.txt"],"新建":["a.txt"]')
            chat.answer_team(repair['id'], 0)
        [plan] = chat.build_request_cards()
        self.assertTrue(plan['team_plan'])
        self.assertEqual(chat.net.care_original_text(plan['reply_id']), '可以确认分工。')
        self.assertGreater(plan['reply_id'], choice['reply_id'])
        self.assertEqual(plan['project'], str(self.project))
        self.assertIn('整理材料', planner.prompts[-1])
        self.assertIn('中文', planner.prompts[-1])
        self.assertIn('[软件校验反馈]', planner.prompts[-1])
        self.assertIn('中文', chat.build_requests[plan['id']]['text'])
        self.assertNotIn('软件校验反馈', chat.build_requests[plan['id']]['text'])
        self.assertEqual(chat._live_tasks('claude'), (other,))
        self.assertFalse(chat.assignment_jobs)
        with self.assertRaises(KeyError):
            chat.answer_team(choice['id'], 0)
        with patch.object(chat, '_space_thread') as dispatch:
            chat.answer_build(plan['id'], True)
        dispatch.assert_called_once()
        self.assertEqual(chat.assignment_jobs[0]['project'], str(self.project))

    def test_busy_reviewer_can_review_while_two_read_tasks_run_and_stop_is_local(self):
        from memorynet import progress
        from tests.test_calls import Talking

        author = Talking('Codex', reply='交付识别码 B-25<接力结果>{"过程":"过程：起点/像素车.md 交付 B-25"}</接力结果>')
        reviewer = Talking('Claude')
        reviewer.native_memory = True
        chat = self.make({'codex': author, 'claude': reviewer}, project=False)
        working, working_elsewhere, reviewing, release, stopped = (threading.Event() for _ in range(5))
        cancels, review_prompts = {}, []

        def answer(prompt, cancelled=None, **options):
            if '你是这一棒的验收人' in str(prompt):
                review_prompts.append(prompt.user)
                self.assertIn('交付识别码 B-25', str(prompt))
                self.assertNotIn('执行记录缺少完整存档', str(prompt))
                if 'review' in cancels:
                    return '验收通过<交给>{"审核结果":"通过"}</交给>'
                cancels['review'] = cancelled
                reviewing.set()
                if not cancelled.wait(6):
                    raise RuntimeError('test did not stop the review')
                stopped.set()
                raise RuntimeError('已停止')
            elsewhere = '另一附栏只读任务' in getattr(prompt, 'user', str(prompt))
            cancels['elsewhere' if elsewhere else 'work'] = cancelled
            (working_elsewhere if elsewhere else working).set()
            if not release.wait(15):
                raise RuntimeError('test never released the read task')
            return '另一附栏交付' if elsewhere else '原任务交付'

        reviewer.send = answer
        threads = [threading.Thread(target=chat.send, args=(text,), kwargs={'lane': lane}, daemon=True)
                   for text, lane in [('@claude 原任务', '甲'), ('@claude 另一附栏只读任务', '丙')]]
        self.addCleanup(lambda: [thread.join(16) for thread in threads if thread.ident is not None])
        self.addCleanup(release.set)
        threads[0].start()
        self.assertTrue(working.wait(5))
        threads[1].start()
        self.assertTrue(working_elsewhere.wait(5))
        user = chat.net.record('user', '团队任务', lane='乙')
        chat._offer_assignments([{'成员': 'codex', '做什么': '交付结果', '只读': True, '验收人': 'claude'}],
                                ['codex', 'claude'], '团队任务', user, confirmed=True, team=True)
        self.assertTrue(reviewing.wait(5))
        with chat.busy_lock:
            primary, extra, review = chat._live_tasks('claude')
        self.assertIsNot(cancels['work'], cancels['review'])
        self.assertIsNot(cancels['elsewhere'], cancels['review'])
        eid = review['execution_id']
        row = progress.get(chat.net, eid)
        self.assertEqual(row['kind'], 'review')
        self.assertEqual(progress.get(chat.net, row['parent'])['member'], 'codex')
        self.assertTrue(chat.stop_execution(eid)['ok'])
        with chat.busy_lock:
            review.pop('stop_timer').cancel()
            progress.update(chat.net, eid, stop_deadline=time.time() - 1)
        chat._stop_execution_due(chat.net, 'claude', eid)
        self.assertTrue(stopped.wait(5))
        self.assertFalse(cancels['work'].is_set())
        self.assertFalse(cancels['elsewhere'].is_set())
        self.assertIs(chat.busy_members()['claude'], primary)
        self.assertFalse(release.is_set())
        end = time.monotonic() + 5
        while not chat.held_call_cards() and time.monotonic() < end:
            time.sleep(.02)
        [retry] = chat.held_call_cards()
        [(rid, run)] = chat.relay.snapshot()['runs'].items()
        chat._relay_verdict('codex', (rid, 0), '通过', '作者不能通过自己的验收')
        self.assertEqual(chat.relay.step(rid, 0)[0]['review'], '待验收')
        chat.resume_call(retry['id'])
        end = time.monotonic() + 5
        while chat.relay.step(rid, 0)[0]['review'] != '通过' and time.monotonic() < end:
            time.sleep(.02)
        step, halted = chat.relay.step(rid, 0)
        self.assertFalse(halted)
        self.assertEqual(step['reviewed_by'], 'claude')
        self.assertIs(chat.busy_members()['claude'], primary)
        self.assertFalse(cancels['work'].is_set())
        self.assertFalse(cancels['elsewhere'].is_set())
        self.assertIn(extra, chat._live_tasks('claude'))
        release.set()
        for thread in threads:
            thread.join(5)
            self.assertFalse(thread.is_alive())
        for prompt in review_prompts:
            self.assertIn('调用 handoff({"review_result":"通过"})', prompt)
            self.assertIn('[本棒过程]\n过程：起点/像素车.md 交付 B-25', prompt)

    def test_chat_review_in_the_same_lane_is_readonly_and_leaves_original_task_running(self):
        from memorynet import progress
        from tests.test_calls import Talking

        reviewer = Talking('Codex')
        reviewer.max_power = reviewer.can_change_files = reviewer.can_run_commands = True
        author = Talking('Claude', reply='那是讨论旧的验收流程。')
        chat = self.make({'codex': reviewer, 'claude': author})
        original = chat._register_task('codex', {'lane': '测试1', 'task': '写报告', 'started': time.time()})
        self.addCleanup(chat._free, 'codex', original)
        chat.send('@Claude 说说旧的验收流程。', targets=['claude'], lane='测试1')
        author.reply = '已交付核对结果：2 + 3 = 5。'
        result = chat.send('@Claude 请交付核对结果。', targets=['claude'], lane='测试1')['claude']
        start, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def answer(prompt, cancelled=None, **options):
            self.assertIn('2 + 3 = 5', str(prompt))
            self.assertIsNone(options.get('project'))
            self.assertIsNone(options.get('project_gate'))
            start.set()
            if not cancelled.wait(10) and not release.is_set():
                raise RuntimeError('test did not stop the review')
            raise RuntimeError('已停止')

        reviewer.send = answer
        notices, received = [], []
        chat.on_event = lambda kind, data: (notices if kind == 'notice' else received).append(data) if kind in ('notice', 'user') else None
        model = chat.caretaker.models
        choose = model.chat_json
        def classify(prompt, **kw):
            if '本附栏已回复候选' in prompt:
                self.assertIn('2 + 3 = 5', prompt)
                self.assertNotIn('讨论旧的验收流程', prompt)
                self.assertTrue(any(d['lane'] == '测试1' and d['text'] == '@Codex 验收一下' for d in received))
                return {'是': True}
            return choose(prompt, **kw)

        with patch.object(model, 'chat_json', side_effect=classify) as judge:
            self.assertFalse(chat._chat_review('@Codex 那份验收通过了吗？', 'codex', '测试1'))
            from memorynet import routing
            for text in ('review', 'review 一下', 'please re-review', '请验收', 'can you verify'):
                self.assertTrue(routing.REVIEW_LATEST.fullmatch(text), text)
            for text in ('what is a code review?', 'review that', 'please re-review this',
                         'Review Claude 刚交的那版', 'can you verify the fix'):
                self.assertFalse(chat._chat_review('@Codex ' + text, 'codex', '测试1'), text)
            judge.assert_not_called()
            self.assertFalse(start.is_set())
            for text in ('@Codex 验收一下', '@Codex review一下'):  # no Latin word edge before 一下 (Codex review)
                notices.clear()
                chat.send(text, lane='测试2')
                self.assertTrue(any('哪一份交付' in n['text'] and n['lane'] == '测试2' for n in notices), text)
            self.assertFalse(start.is_set())
            chat.send('@Codex 验收一下', lane='测试1')
            self.assertTrue(start.wait(5))
        main, review = chat._live_tasks('codex')
        self.assertIs(main, original)
        eid = review['execution_id']
        row = progress.get(chat.net, eid)
        self.assertEqual(row['kind'], 'review')
        self.assertEqual(progress.get(chat.net, row['parent'])['reply_id'], result['id'])
        chat.stop_execution(eid)
        with chat.busy_lock:
            review.pop('stop_timer').cancel()
            progress.update(chat.net, eid, stop_deadline=time.time() - 1)
        chat._stop_execution_due(chat.net, 'codex', eid)
        self.assertTrue(review['cancel'].is_set())
        self.assertFalse(original['cancel'].is_set())
        self.assertEqual(chat.lane_waiting('codex'), [])

    def test_review_shortcut_routes_a_visible_text_delivery_without_a_selector(self):
        from tests.test_calls import Talking

        chat = self.make({'gpt': Talking('GPT', reply='核对完成，三项结果一致。'), 'claude': Talking('Claude')})
        result = chat.send('@GPT 交付核对结果。', targets=['gpt'], lane='验收栏')['gpt']
        with patch.object(chat.caretaker.models, 'chat_json', side_effect=RuntimeError('unavailable')) as judge, \
                patch.object(chat, '_take_call') as take, patch.object(chat, '_deliver_calls'):
            chat.send('@Claude 验收', lane='验收栏')
        judge.assert_not_called()
        take.assert_called_once()
        self.assertEqual(take.call_args.args[:2], ('gpt', 'claude'))
        self.assertIn('核对完成，三项结果一致。', take.call_args.args[2])
        context = take.call_args.kwargs['context']
        self.assertEqual((context['parent'], context['lane'], context['readonly']),
                         (result['execution_id'], '验收栏', True))

    def test_review_shortcut_follows_the_latest_reply_even_when_its_request_is_old(self):
        from memorynet import progress
        from tests.test_calls import Talking

        chat = self.make({'codex': Talking('Codex'), 'gpt': Talking('GPT'), 'claude': Talking('Claude')})
        start = chat.net.record('user', '请修复唤醒')
        chat.net.record('user', '补充一')
        chat.net.record('user', '补充二')
        other = chat.send('@GPT 讨论安装方案')['gpt']['execution_id']
        chat.net.record('user', '继续讨论')
        reply = chat.net.record('ai', '唤醒已修复，测试通过。', member='codex')
        parent = progress.create(chat.net, 'codex', chat.project(), '修复唤醒', start, kind='build',
                                 metadata={'changes': {'modified': ['calls.py']}})
        progress.update(chat.net, parent, reply_id=reply)
        progress.finish(chat.net, parent, '完成')
        # Recording a handoff updates the older execution's end time, not its position in the chat.
        progress.record(chat.net, other, '交审核', '已交给：Claude', at=time.time() + 1)
        progress.metadata(chat.net, other, handoff_id='old', review_handoff=True, handoff_status='已停止')
        with patch.object(chat.call_queue, 'put') as queued, patch.object(chat, '_review_diff', return_value='唤醒对比') as diff:
            for _ in range(3):
                chat.send('@Claude 验收一下')
        queued.assert_called_once()
        author, reviewer, what, _, _, _, context = queued.call_args.args[0]
        self.assertEqual((author, reviewer, context['parent']), ('codex', 'claude', parent))
        self.assertIn('唤醒已修复', what)
        self.assertEqual(context['review_diff'], '唤醒对比')
        self.assertEqual(diff.call_args.args[0]['id'], parent)
        self.assertEqual(json.loads(progress.get(chat.net, other)['metadata'])['handoff_id'], 'old')

    def test_review_shortcut_does_not_recover_a_late_reply_from_a_hidden_round(self):
        from memorynet import progress
        from tests.test_calls import Talking

        chat = self.make({'codex': Talking('Codex'), 'claude': Talking('Claude')})
        start = chat.net.record('user', '较早的请求')
        for _ in range(4):
            chat.net.record('user', '补充')
        hidden = chat.net.record('user', '本轮隐藏')
        reply = chat.net.record('ai', '该回复已隐藏', member='codex')
        parent = progress.create(chat.net, 'codex', chat.project(), '较早的请求', start)
        progress.update(chat.net, parent, reply_id=reply)
        progress.finish(chat.net, parent, '完成')
        chat.net.db.execute('INSERT INTO hidden_rounds(round) VALUES(?)', (hidden,))
        with patch.object(chat, '_take_call') as take, patch.object(chat.net, 'care_original_text') as read:
            chat.send('@Claude 验收一下')
        take.assert_not_called()
        self.assertNotIn(reply, [c.args[0] for c in read.call_args_list])

    def test_review_shortcut_does_not_guess_another_author_when_the_latest_reply_is_unclear(self):
        from tests.test_calls import Talking

        chat = self.make({'gpt': Talking('GPT'), 'codex': Talking('Codex', reply='核对结果一致。'),
                          'claude': Talking('Claude')})
        older = chat.send('@GPT 交付安装说明')['gpt']
        chat._keep_files(older['id'], [('安装说明.md', b'old')])
        chat.send('@Codex 说说核对结果')
        with patch.object(chat.caretaker.models, 'chat_json', side_effect=RuntimeError('unavailable')), \
                patch.object(chat, '_take_call') as take, patch.object(chat, 'on_event') as emit:
            chat.send('@Claude 验收一下')
        take.assert_not_called()
        self.assertTrue(any(kind == 'notice' and '哪一份交付' in event['text']
                            for kind, event in (c.args for c in emit.call_args_list)))

    def test_review_shortcut_can_retry_a_stopped_review_once(self):
        from memorynet import progress
        from tests.test_calls import Talking

        reviewer = Talking('Claude', reply='核对完成。')
        chat = self.make({'codex': Talking('Codex', reply='交付内容甲。'), 'claude': reviewer})
        parent = chat.send('@Codex 交付结果')['codex']['execution_id']

        def stop(prompt, cancelled=None, **options):
            cancelled.set()
            raise RuntimeError('已停止')

        with patch.object(chat.call_queue, 'put') as queued:
            chat.send('@Claude 验收一下')
            first = queued.call_args.args[0]
            with patch.object(reviewer, 'send', side_effect=stop), patch.object(chat, 'keep_notice') as notice:
                chat._call_round(*first)
            notice.assert_any_call('Claude 开始按你的要求验收 Codex 的交付。', 'call_started', lane='')
            self.assertEqual(chat._call_receipt(first[6]), '已停止')
            queued.assert_called_once()
            queued.reset_mock()
            chat.send('@Claude 验收一下')
            chat.send('@Claude 验收一下')
            queued.assert_called_once()
            retry = queued.call_args.args[0]
            self.assertEqual(retry[:3], first[:3])
            self.assertEqual((retry[6]['parent'], retry[6]['readonly']), (parent, True))
            stopped = retry[6]['resume_of']
            with patch.object(chat, '_space_thread'), self.assertRaisesRegex(ValueError, '已经安排'):
                chat.resume_execution(stopped)
            chat._call_round(*first)
            chat._call_round(*retry)
            self.assertEqual(chat._call_receipt(retry[6]), '已处理')
            resumed = json.loads(progress.get(chat.net, stopped)['metadata'])['resumed_execution']
            self.assertEqual(progress.get(chat.net, resumed)['parent'], parent)
            chat.send('@Claude 验收一下')
            queued.assert_called_once()
        self.assertEqual(len(reviewer.prompts), 1)
        self.assertIn('交付内容甲', str(reviewer.prompts[0]))

    def test_written_review_instructions_go_to_member_even_with_an_existing_handoff(self):
        from memorynet import progress
        from tests.test_calls import Talking

        reviewer = Talking('Claude', reply='已逐项核对。')
        chat = self.make({'codex': Talking('Codex', reply='旧交付已完成。'), 'claude': reviewer})
        lane = '验收栏'
        old = chat.send('@Codex 交付旧版核对结果。', lane=lane)['codex']['execution_id']
        receipt = {'handoff_id': 'previous-review', 'handoff_status': '进行中', 'review_handoff': True}
        progress.metadata(chat.net, old, **receipt)
        models = chat.caretaker.models
        for text in ('@Claude 请验收共享开发版。在独立副本逐项核对缓存，回报命中 token。先别发布。',
                     '@Claude 请验收共享开发版。\n1. 跑切换和弹窗。\n2. 核对 GPT 直登缓存。\n先别发布。'):
            with self.subTest(text=text), patch.object(chat, 'judge', return_value=True), \
                    patch.object(models, 'chat_json', return_value={'交付': 1}) as select, \
                    patch.object(chat, '_take_call') as take, patch.object(chat, 'on_event') as emit:
                result = chat.send(text, lane=lane)
                self.assertEqual(result['claude']['text'], '已逐项核对。')
                self.assertEqual(reviewer.prompts[-1].user, text)
                self.assertFalse(any('本附栏已回复候选' in call.args[0] for call in select.call_args_list))
                take.assert_not_called()
                self.assertFalse(any(kind == 'notice' and event.get('kind') == 'review_feedback'
                                     for kind, event in (call.args for call in emit.call_args_list)))
                current = json.loads(progress.get(chat.net, old)['metadata'])
                self.assertEqual({key: current[key] for key in receipt}, receipt)

    def test_review_shortcut_resumes_a_handoff_stopped_at_the_chain_limit_once(self):
        from memorynet import progress
        from tests.test_calls import Talking

        chat = self.make({'gpt': Talking('GPT'), 'claude': Talking('Claude'), 'codex': Talking('Codex')})
        for reopened in (False, True):
            with self.subTest(reopened=reopened):
                lane = f'验收栏-{reopened}'
                chat.net.record('user', '核对测试', lane=lane)
                origin = chat.net.record('ai', '交给 GPT 核对', member='codex', lane=lane)
                reply = chat.net.record('ai', '报告已交付，三项通过。', member='gpt', lane=lane)
                parent = progress.create(chat.net, 'gpt', chat.project(), '核对结果', origin, kind='build')
                progress.update(chat.net, parent, reply_id=reply)
                context = {'id': f'old-review-{reopened}', 'parent': parent, 'lane': lane, 'kind': 'review'}
                chat._call_receipt(context, '等待')
                progress.metadata(chat.net, parent, review_handoff=True)
                progress.finish(chat.net, parent, '完成')
                chat._hold_call('gpt', ['codex', 'claude'], '审核交付', chat.CALL_CHAIN + 1, context=context)
                if reopened:
                    chat.held_calls.clear()
                with patch.object(chat.caretaker.models, 'chat_json', side_effect=RuntimeError('unavailable')) as judge, \
                        patch.object(chat.call_queue, 'put') as queued, patch.object(chat, '_call_worker_start'):
                    chat.send('@Claude 验收', lane=lane)
                    chat.send('@Claude 验收', lane=lane)
                judge.assert_not_called()
                queued.assert_called_once()
                author, reviewer, what, hop, _, _, review = queued.call_args.args[0]
                self.assertEqual((author, reviewer, hop), ('gpt', 'claude', 1))
                self.assertIn('报告已交付，三项通过。', what)
                self.assertEqual((review['parent'], review['lane'], review['readonly']), (parent, lane, True))
                self.assertEqual(review['id'] == context['id'], not reopened)
                self.assertEqual(chat.held_call_cards(), [])

    def test_named_review_request_keeps_the_selected_project_when_old_delivery_is_elsewhere(self):
        from tests.test_calls import Talking

        reviewer = Talking('Claude', reply='副本测试回执')
        author = Talking('Codex', reply='开发目录的交付')
        chat = self.make({'codex': author, 'claude': reviewer})
        lane = '测试'
        chat.send('@Codex 交付开发目录的结果。', targets=['codex'], lane=lane)
        copy = self.root / 'Leswi-B2'
        copy.mkdir()
        selected = chat.add_project(copy)
        projects = []
        send = reviewer.send

        def answer(prompt, cancelled=None, **options):
            projects.append(chat.project())
            return send(prompt, cancelled, **options)

        reviewer.send = answer
        chat.caretaker.models.answers.append(('本附栏已回复候选', {'交付': 1}))
        with patch.object(chat, 'judge', return_value=True), patch.object(chat, '_deliver_calls'):
            result = chat.send('@Claude 在当前选择的副本运行验收测试。', targets=['claude'],
                               project=selected['id'], lane=lane)
        self.assertEqual(projects, [str(copy)])
        self.assertEqual(result['claude']['text'], '副本测试回执')

    def test_latest_chat_review_uses_the_attached_delivery_once_despite_checkpoint_rows(self):
        from memorynet import progress
        from tests.test_calls import Talking

        reviewer = Talking('DeepSeek')
        author = Talking('Claude', reply='施工单已附在这条消息下。')
        chat = self.make({'deepseek': reviewer, 'claude': author})
        lane = '测试1'
        result = chat.send('@Claude 交付施工单。', lane=lane)['claude']
        parent = progress.get(chat.net, result['execution_id'])
        for name in ('草稿甲', '草稿乙'):
            checkpoint = progress.create(chat.net, 'claude', parent['project'], name, parent['user_id'],
                                         kind='build', metadata={'checkpoint': {'file_scope': []}, 'reply': name})
            progress.finish(chat.net, checkpoint, '完成')
        file_key = f"附件{result['id']}-1"
        chat._keep_files(result['id'], [('施工单.md', '实际施工约定是蓝鲸七号。'.encode('utf-8'))])
        author.reply = '分工定了，先等施工单验收。'
        chat.send('@Claude 分工交给 GPT。', lane=lane)
        prompts, finished = [], threading.Event()

        def answer(prompt, cancelled=None, **options):
            prompts.append(str(prompt))
            if len(prompts) == 1:
                return '<取附件>' + json.dumps({'文件': file_key}, ensure_ascii=False) + '</取附件>'
            return '施工单核对完了。'

        def observe(kind, data):
            if kind == 'reply' and data.get('member') == 'deepseek':
                finished.set()

        reviewer.send = answer
        chat.on_event = observe
        with patch.object(chat.caretaker.models, 'chat_json', return_value={'是': False}):
            chat.send('@DeepSeek 验收', lane=lane)
        self.assertTrue(finished.wait(5))
        with chat.net.lock:
            review = chat.net.db.execute("SELECT kind, parent FROM executions WHERE member='deepseek' ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual((review['kind'], review['parent']), ('review', result['execution_id']))
        self.assertEqual(len(prompts), 2)
        self.assertIn(file_key, prompts[0])
        self.assertIn('施工单.md', prompts[0])
        self.assertNotIn('草稿甲', prompts[0])
        self.assertIn('实际施工约定是蓝鲸七号。', prompts[1])

    def test_review_shortcut_can_find_a_delivery_started_by_another_member(self):
        from memorynet import progress
        from tests.test_calls import Talking

        chat = self.make({'deepseek': Talking('DeepSeek'), 'claude': Talking('Claude')})
        lane = '施工讨论'

        def deliver(tab, name):
            chat.net.record('user', '先整理压测问题', lane=tab)
            handoff = chat.net.record('ai', '交给 Claude 整理草稿', member='deepseek', lane=tab)
            reply = chat.net.record('ai', '问题单草稿已附上，等压测跑完再补。', member='claude', lane=tab)
            execution = progress.create(chat.net, 'claude', chat.project(), '整理问题单', handoff, kind='build',
                                        metadata={'incoming_handoff_id': 'handoff'})
            chat._keep_files(reply, [(name, b'delivery')])
            progress.update(chat.net, execution, reply_id=reply)
            progress.finish(chat.net, execution, '完成')
            return execution, reply

        execution, reply = deliver(lane, '陪伴压测问题单_草稿.md')
        deliver('另一个附栏', '其他问题单.md')
        with patch.object(chat, '_take_call') as take, patch.object(chat, '_deliver_calls'):
            chat.send('@DeepSeek 验收一下', lane=lane)
        take.assert_called_once()
        author, reviewer, instruction = take.call_args.args
        context = take.call_args.kwargs['context']
        self.assertEqual((author, reviewer), ('claude', 'deepseek'))
        self.assertEqual((context['parent'], context['lane'], context['readonly']), (execution, lane, True))
        self.assertIn(f'附件{reply}-1 · 陪伴压测问题单_草稿.md', instruction)
        self.assertNotIn('其他问题单.md', instruction)

    def test_single_member_read_task_waits_for_user_review(self):
        from memorynet import web_progress
        from tests.test_calls import Talking

        author = Talking('Codex', reply='用户验收的交付')
        chat = self.make({'codex': author}, project=False)
        user = chat.net.record('user', '团队只读任务')
        task = {'成员': 'codex', '做什么': '独立交付', '只读': True, '接力': True}
        with self.assertRaisesRegex(ValueError, '没有合格的验收人'):
            chat._offer_assignments([{**task, '验收人': 'codex'}], ['codex'], '任务', user, confirmed=True, team=True)
        chat._offer_assignments([task], ['codex'], '任务', user, confirmed=True, team=True)
        [rid] = chat.relay.snapshot()['runs']
        end = time.monotonic() + 5
        while chat.relay.step(rid, 0)[0]['status'] != '完成' and time.monotonic() < end:
            time.sleep(.02)
        step, _ = chat.relay.step(rid, 0)
        self.assertEqual((step['reviewer'], step['review']), ('用户', '待验收'))
        self.assertEqual(step['output']['交付'], '用户验收的交付')
        self.assertEqual(len(author.prompts), 1)
        self.assertTrue(web_progress.act(chat, 'progress_user_review', {'relay': rid, 'index': 0, 'accepted': True})['ok'])
        self.assertEqual(chat.relay.step(rid, 0)[0]['review'], '通过')

    def test_team_research_can_review_and_pass_results_without_a_project(self):
        from tests.test_calls import Talking

        class Researcher(Talking):
            def send(self, prompt, cancelled=None, **options):
                if '你是这一棒的验收人' in prompt:
                    self.reply = '符合要求。<交给>{"审核结果":"通过"}</交给>'
                elif '[团队只读任务]' in prompt:
                    self.reply = '唯一资料结果' if '初查资料' in prompt else '汇总收到资料'
                return super().send(prompt, cancelled, **options)

        planner, partner = Researcher('Claude'), Researcher('Codex')
        chat = self.make({'claude': planner, 'codex': partner}, project=False)
        chat.set_mode('auto')
        real_chat = chat.caretaker.models.chat_json
        self.enterContext(patch.object(chat.caretaker.models, 'chat_json',
            side_effect=lambda prompt, **kw: {'方式': '团队任务', '成员': ['claude']}
            if '群聊调度员' in prompt else real_chat(prompt, **kw)))
        planner.reply = ('安排好了。<接力单>[{"编号":"A","成员":"codex","做什么":"初查资料","只读":true,"验收人":"claude"},'
                         '{"编号":"B","成员":"claude","做什么":"汇总资料","只读":true,"验收人":"codex","等谁":["A"]}]</接力单>')
        chat.send('请派人初查资料，独立验收后汇总给我。')
        [plan] = chat.build_request_cards()
        self.assertEqual(plan['project'], '')
        self.assertFalse(partner.prompts)
        chat._call_gates[(chat.space_id, 'codex')] = {'reason': '上一轮已停止'}
        chat.answer_build(plan['id'], True)
        end = time.monotonic() + 12
        while time.monotonic() < end:
            [run] = chat.relay.snapshot()['runs'].values()
            if all(step['review'] == '通过' for step in run['steps']):
                break
            time.sleep(.02)
        self.assertEqual([s['review'] for s in run['steps']], ['通过', '通过'], run)
        self.assertEqual(run['steps'][0]['output']['交付'], '唯一资料结果')
        self.assertIn('唯一资料结果', next(p for p in planner.prompts if '[团队只读任务] 汇总资料' in p))
        self.assertTrue(all('project' not in options for m in (planner, partner) for options in m.offered))

    def test_file_plan_with_no_project_asks_for_a_project_before_approval(self):
        from tests.test_calls import Talking

        planner, partner = Talking('Claude'), Talking('Codex')
        for member in (planner, partner):
            member.can_change_files = member.can_run_commands = True
        chat = self.make({'claude': planner, 'codex': partner})
        chat.set_project('')
        plan = ('<接力单>[{"编号":"A","成员":"codex","做什么":"写结果",'
                '"文件":["a.txt"],"新建":["a.txt"],"验收人":"claude"}]</接力单>')
        planner.reply = plan
        chat.send('新建文件', way=('team', ['claude']))
        [choice] = chat.build_request_cards()
        self.assertEqual(choice['team_choice']['kind'], 'project')
        self.assertFalse(chat.assignment_jobs)
        with patch.object(chat, '_space_thread', side_effect=lambda fn, *a, **kw: fn(*a)):
            chat.answer_team(choice['id'], 0)
        [approved_next] = chat.build_request_cards()
        self.assertEqual(approved_next['project'], str(self.project))
        self.assertEqual(chat.project(), '')
        self.assertFalse(chat.assignment_jobs)
