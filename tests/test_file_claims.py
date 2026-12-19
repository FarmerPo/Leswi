"""File ownership, isolated writes and summary action assignments, without real accounts."""
import json
import contextlib
import os
import pathlib
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from memorynet import build, progress, release
from memorynet.checkpoint import find_git
from memorynet.notes import visible_part
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_build import Base


class ConcurrentWriteTests(Base):
    def setUp(self):
        super().setUp()
        self.room = self.make({'codex': self.fake('codex'), 'claude': self.fake('claude')})
        self.enterContext(patch.object(self.room, '_call_reviewer'))
        self.runs = {}
        self.room.members['codex'].send = self.write
        for file in ('a.txt', 'b.txt', 'c.txt'):
            (self.project / file).write_text('', encoding='utf-8')
        self.addCleanup(self.finish_workers)

    def finish_workers(self):
        for run in self.runs.values():
            run['finish'].set()
        self.until(lambda: not self.room.assignment_jobs and not self.room.space_holds)

    def until(self, check):
        deadline = time.monotonic() + 120
        while not check():
            if time.monotonic() >= deadline:
                self.fail('并行动手状态没有在等待时限内到达')
            time.sleep(.02)

    def start(self, lane, file, with_follower=False):
        marker = f'[本次测试只写 {lane}]'
        run = self.runs[marker] = {'started': threading.Event(), 'finish': threading.Event(), 'file': file}
        planning = f'请生成分工卡。{marker}。先出卡，等我点确认开工。'
        origin = self.room.net.record('user', planning, lane=lane)
        steps = [{'编号': lane, '成员': 'codex', '验收人': 'claude', '文件': [file], '做什么': marker}]
        if with_follower:
            steps.append({**steps[0], '编号': '后续', '做什么': '依赖前一棒', '等谁': [lane]})
        self.room._offer_assignments(steps, ['codex', 'claude'], planning, origin, team=True)
        card = next(card for card in self.room.build_request_cards() if card['user_id'] == origin)
        self.room.answer_build(card['id'], True)
        run['job'] = next(job for job in self.room.assignment_jobs if job['what'] == marker)
        return run

    def write(self, prompt, cancelled=None, **options):
        user = getattr(prompt, 'user', str(prompt))
        marker = next(marker for marker in self.runs if marker in user)
        run = self.runs[marker]
        run['prompt'] = user
        run['copy'] = pathlib.Path(options['project'])
        path = run['copy'] / run['file']
        run['before'] = path.read_text(encoding='utf-8')
        path.write_text(run['before'] + marker, encoding='utf-8')
        run['started'].set()
        while not run['finish'].wait(.02):
            if cancelled.is_set():
                raise RuntimeError('已停止')
        return '已完成'

    def test_free_mode_runs_disjoint_jobs_together_then_merges_for_the_followup(self):
        chat = self.room
        self.stub_checkpoints()
        chat.set_mode('free')
        chat.set_all_power(True)
        ready = {name: threading.Event() for name in ('数值', '素材', '接入')}
        finish_inputs = threading.Event()
        snapshots = {}
        calls = []
        plan = [{'编号': '数值', '成员': 'claude', '做什么': '数值', '文件': ['a.txt']},
                {'编号': '素材', '成员': 'codex', '做什么': '素材', '文件': ['b.txt']},
                {'编号': '接入', '成员': 'claude', '做什么': '接入', '文件': ['c.txt'], '等谁': ['数值', '素材']}]

        def answer(member, prompt, stats, project, **options):
            job = (chat._task_entry(member) or {}).get('progress_job')
            if not job:
                return ('开始分工。<分工>' + json.dumps(plan, ensure_ascii=False)
                        + '</分工><交给>{"成员":"codex","做什么":"又派一次素材"}</交给>')
            task = job['what']
            copy = pathlib.Path(project)
            snapshots[task] = tuple((copy / file).read_text(encoding='utf-8') for file in ('a.txt', 'b.txt'))
            ready[task].set()
            if task != '接入' and not finish_inputs.wait(20):
                raise RuntimeError('测试未释放前置任务')
            (copy / job['ticket'][1][0]).write_text(task, encoding='utf-8')
            return '已完成'

        chat.on_event = lambda kind, data: calls.append(data) if kind == 'call' else None
        with patch.object(chat, 'converse', side_effect=answer):
            result = chat.send('@Claude 现在请把项目拆给不同成员一起做。', lane='制作')
            try:
                self.assertFalse(result['claude']['handoff'])
                self.assertTrue(ready['数值'].wait(12) and ready['素材'].wait(12))
                self.assertFalse(ready['接入'].is_set())
                self.assertFalse(calls)
            finally:
                finish_inputs.set()
                self.until(lambda: not chat.assignment_jobs and not chat.space_holds)
        self.assertTrue(ready['接入'].is_set())
        self.assertEqual(snapshots['接入'], ('数值', '素材'))
        self.assertEqual((self.project / 'c.txt').read_text(encoding='utf-8'), '接入')

    @unittest.skipUnless(find_git(), 'git is not installed on this machine')
    def test_same_member_can_write_disjoint_files_and_undo_only_one(self):
        a = self.start('甲', 'a.txt')
        self.assertTrue(a['started'].wait(10))
        b = self.start('乙', 'b.txt')
        self.assertTrue(b['started'].wait(10))
        approved, separator, earlier = b['prompt'].partition('[规划时的原话和接力材料，仅供执行参考]')
        self.assertTrue(separator)
        self.assertIn('[已确认开工]', approved)
        self.assertIn('[本次测试只写 乙]', approved)
        self.assertNotIn('先出卡', approved)
        self.assertIn('先出卡，等我点确认开工', earlier)
        c = self.start('丙', 'c.txt')
        self.assertTrue(c['started'].wait(10))
        copies = {run['copy'] for run in (a, b, c)}
        self.assertEqual(len(copies), 3)
        self.assertNotIn(self.project, copies)
        cards = self.room.progress_state()
        self.assertEqual(cards['members'][0]['claimed_files'], ['a.txt'])
        self.assertEqual([task['claimed_files'] for task in cards['parallel']], [['b.txt'], ['c.txt']])
        d = self.start('丁', 'a.txt')
        self.until(lambda: d['job'].get('task_entry', {}).get('progress_waits'))
        self.assertFalse(d['started'].is_set())
        a['finish'].set()
        self.assertTrue(a['job']['done'].wait(120))
        self.assertTrue(d['started'].wait(15))
        self.assertEqual(d['before'], '[本次测试只写 甲]')
        b['finish'].set()
        self.assertTrue(b['job']['done'].wait(120))
        c['finish'].set()
        self.assertTrue(c['job']['done'].wait(120))
        self.assertTrue(all(run['job']['ok'] for run in (a, b, c)))
        with self.assertRaisesRegex(RuntimeError, '正在运行'):
            self.room.rollback(a['job']['evidence']['build'])
        # Stop the waiting writer's copy before trying to undo the first one's merged change.
        d['job']['task_entry']['cancel'].set()
        self.assertTrue(d['job']['done'].wait(15))
        self.room.rollback(a['job']['evidence']['build'])
        self.assertEqual((self.project / 'a.txt').read_text(encoding='utf-8'), '')
        self.assertEqual((self.project / 'b.txt').read_text(encoding='utf-8'), '[本次测试只写 乙]')
        self.assertEqual((self.project / 'c.txt').read_text(encoding='utf-8'), '[本次测试只写 丙]')

    def test_same_file_waits_and_stop_releases_only_the_selected_copy(self):
        self.stub_checkpoints()
        a = self.start('甲', 'a.txt')
        self.assertTrue(a['started'].wait(10))
        b = self.start('乙', 'a.txt')
        self.until(lambda: b['job'].get('task_entry', {}).get('progress_waits'))
        self.assertFalse(b['started'].is_set())
        self.assertFalse(a['job']['task_entry'].get('progress_waits'))
        eid = a['job']['execution_id']
        self.room.stop_execution(eid)
        self.assertTrue(a['job']['done'].wait(15))
        self.assertTrue(b['started'].wait(10))
        self.assertEqual(b['before'], '')
        self.assertFalse(b['job']['task_entry']['cancel'].is_set())
        self.assertEqual(list(self.room.file_claims.values()), [['a.txt']])
        b['finish'].set()
        self.assertTrue(b['job']['done'].wait(15))
        self.assertTrue(b['job']['ok'])
        self.assertEqual((self.project / 'a.txt').read_text(encoding='utf-8'), '[本次测试只写 乙]')

    def test_scoped_job_waiting_for_its_lane_does_not_block_another_lane(self):
        self.stub_checkpoints()
        read = self.room._register_task('codex', {'lane': '甲', 'task': '只读核对'})
        self.addCleanup(self.room._free, 'codex', read)
        a = self.start('甲', 'a.txt')
        self.until(lambda: self.room.build_waiters)
        b = self.start('乙', 'b.txt')
        self.assertTrue(b['started'].wait(10))
        self.assertFalse(a['started'].is_set())
        self.room._free('codex', read)
        self.assertTrue(a['started'].wait(10))
        self.assertFalse(b['finish'].is_set())

    def test_stop_keeps_the_other_active_claim_and_copy(self):
        self.stub_checkpoints()
        a = self.start('甲', 'a.txt', with_follower=True)
        self.assertTrue(a['started'].wait(10))
        b = self.start('乙', 'b.txt')
        self.assertTrue(b['started'].wait(10))
        c = self.start('丙', 'c.txt')
        self.assertTrue(c['started'].wait(10))
        self.room.stop_execution(a['job']['execution_id'])
        self.assertTrue(a['job']['done'].wait(15))
        self.until(lambda: len(self.room.assignment_jobs) == 2)
        self.assertCountEqual(list(self.room.file_claims.values()), [['b.txt'], ['c.txt']])
        self.assertEqual((self.project / 'a.txt').read_text(encoding='utf-8'), '')
        for run, lane in ((b, '乙'), (c, '丙')):
            self.assertFalse(run['job']['task_entry']['cancel'].is_set())
            self.assertTrue(run['copy'].is_dir())
            run['finish'].set()
            self.assertTrue(run['job']['done'].wait(15))
            self.assertTrue(run['job']['ok'])
            self.assertEqual((self.project / run['file']).read_text(encoding='utf-8'), f'[本次测试只写 {lane}]')

    def test_writer_can_review_then_plan_and_start_another_lane_without_stopping_it(self):
        self.stub_checkpoints()
        room = self.room
        writer = self.start('原任务', 'a.txt')
        self.assertTrue(writer['started'].wait(10))
        review_started = threading.Event()
        marker = '[本次测试只写 新任务]'
        new = self.runs[marker] = {'started': threading.Event(), 'finish': threading.Event(), 'file': 'b.txt'}
        room.members['codex'].max_power = True
        room.members['claude'].send = lambda *args, **options: '2 + 3 = 5'
        dispatch_review = type(room)._call_reviewer.__get__(room)
        room._call_reviewer.side_effect = lambda job: dispatch_review(job) if job['ticket'][0] == 'claude' else None

        def send(prompt, cancelled=None, **options):
            if '你是这一棒的验收人' in str(prompt):
                self.assertIn('2 + 3 = 5', str(prompt))
                self.assertIsNone(options.get('project'))
                self.assertIsNone(options.get('project_gate'))
                review_started.set()
                if not cancelled.wait(20):
                    raise RuntimeError('test did not stop the review')
                raise RuntimeError('已停止')
            user = getattr(prompt, 'user', str(prompt))
            if '请规划新的文件任务' in user and '[已确认开工]' not in user:
                self.assertIsNone(options.get('project'))
                self.assertIsNone(options.get('project_gate'))
                plan = [{'编号': 'B', '成员': 'codex', '做什么': marker, '文件': ['b.txt'], '验收人': 'claude'}]
                return ('先等你确认。<要动手>{"做什么":"现在写文件"}</要动手>'
                        '<交给>{"成员":"claude","做什么":"现在交付"}</交给>'
                        '<接力单>' + json.dumps(plan, ensure_ascii=False) + '</接力单>')
            return self.write(prompt, cancelled, **options)

        room.members['codex'].send = send
        origin = room.net.record('user', '请交付算式', lane='验收栏')
        room._offer_assignments([{'成员': 'claude', '做什么': '交付算式', '只读': True, '验收人': 'codex'}],
                                ['codex', 'claude'], '请交付算式', origin, team=True)
        [readonly_card] = room.build_request_cards()
        room.answer_build(readonly_card['id'], True)
        self.assertTrue(review_started.wait(10))
        with room.busy_lock:
            original, review = room._live_tasks('codex')
            self.assertIs(original, writer['job']['task_entry'])
            self.assertEqual(review['progress_kind'], 'review')
        eid = review['execution_id']
        metadata = json.loads(progress.get(room.net, eid)['metadata'])
        self.assertEqual(tuple(metadata['relay_review']), tuple(review['relay_review']))
        with self.assertRaisesRegex(ValueError, '正在忙'):
            room.send('请规划新的文件任务', way=('team', ['codex']), lane='验收栏')
        room.send('请规划新的文件任务', way=('team', ['codex']), lane='新任务')
        [new_card] = room.build_request_cards()
        self.assertTrue(new_card['team_plan'])
        self.assertEqual(new_card['lane'], '新任务')
        self.assertFalse(new['started'].is_set())
        self.assertEqual(room.assignment_jobs, [writer['job']])
        self.assertEqual(list(room.file_claims.values()), [['a.txt']])
        room.answer_build(new_card['id'], True)
        self.assertTrue(new['started'].wait(10))
        new_job = next(job for job in room.assignment_jobs if job['what'] == marker)
        self.assertFalse(review['cancel'].is_set())
        room.stop_execution(eid)
        self.until(lambda: progress.get(room.net, eid)['status'] == '已停止')
        self.assertFalse(writer['job']['task_entry']['cancel'].is_set())
        self.assertFalse(new_job['task_entry']['cancel'].is_set())
        for run, job, lane in ((writer, writer['job'], '原任务'), (new, new_job, '新任务')):
            run['finish'].set()
            self.assertTrue(job['done'].wait(10))
            self.assertTrue(job['ok'])
            self.assertEqual((self.project / run['file']).read_text(encoding='utf-8'), f'[本次测试只写 {lane}]')

    def test_busy_file_writer_can_also_deliver_readonly_team_leg(self):
        self.stub_checkpoints()
        room = self.room
        writer = self.start('动手栏', 'a.txt')
        self.assertTrue(writer['started'].wait(10))
        readonly_options = []

        def send(prompt, cancelled=None, **options):
            if '[团队只读任务] 核对算式' in getattr(prompt, 'user', str(prompt)):
                readonly_options.append(options)
                return '2 + 3 = 5'
            return self.write(prompt, cancelled, **options)

        room.members['codex'].send = send
        room.members['claude'].send = lambda *args, **options: '验收通过<交给>{"审核结果":"通过"}</交给>'
        dispatch_review = type(room)._call_reviewer.__get__(room)
        room._call_reviewer.side_effect = lambda job: dispatch_review(job) if job['readonly'] else None
        origin = room.net.record('user', '请核对算式', lane='只读栏')
        room._offer_assignments([{'成员': 'codex', '做什么': '核对算式', '只读': True, '验收人': 'claude'}],
                                ['codex', 'claude'], '请核对算式', origin, team=True)
        [card] = room.build_request_cards()
        self.assertFalse(readonly_options)
        room.answer_build(card['id'], True)
        run = next(rid for rid, run in room.relay.snapshot()['runs'].items() if run['scoped_lane'] == '只读栏')
        self.until(lambda: room.relay.step(run, 0)[0]['review'] == '通过')
        [options] = readonly_options
        self.assertIsNone(options.get('project'))
        self.assertIsNone(options.get('project_gate'))
        self.assertEqual(room.relay.step(run, 0)[0]['output']['交付'], '2 + 3 = 5')
        self.assertFalse(writer['job']['done'].is_set())


class FileClaimTests(Base):
    def chat(self):
        return self.make({'codex': self.fake('codex'), 'claude': self.fake('claude')})

    def test_free_mode_delegates_three_jobs_from_one_member_reply(self):
        chat = self.chat()
        chat.set_mode('free')
        chat.set_all_power(True)
        plan = [{'编号': '数值', '成员': 'claude', '做什么': '制作数值表', '文件': ['data.json']},
                {'编号': '素材', '成员': 'codex', '做什么': '制作素材', '文件': ['art.svg']},
                {'编号': '接入', '成员': 'claude', '做什么': '接入游戏', '文件': ['readme.txt'], '等谁': ['数值', '素材']}]
        prompts = []

        def answer(member, prompt, *args, **options):
            prompts.append(str(prompt))
            return '我已拆好任务。<分工>' + json.dumps(plan, ensure_ascii=False) + '</分工>'

        with patch.object(chat, 'converse', side_effect=answer), patch.object(chat, '_space_thread') as start:
            result = chat.send('@Claude 项目交给你推进，怎么分配由你定。', lane='制作')
        self.assertEqual(list(result), ['claude'])
        self.assertEqual(start.call_count, 3, result)
        first, second, final = chat.assignment_jobs
        self.assertFalse(first['needs'] or second['needs'])
        self.assertEqual(final['needs'], [first, second])
        self.assertIn('如果用户把多项工作交给你统筹', prompts[0])
        claude = next(m for m in chat.progress_state()['members'] if m['member'] == 'claude')
        [queued] = [n for n in claude['next'] if n['task'] == '接入游戏']
        self.assertEqual((queued['lane'], queued['after']), ('制作', ['claude', 'codex']))
        chat.stop_round()

    def test_a_later_writer_waits_for_an_unspecified_whole_project_claim(self):
        chat = self.chat()
        self.assertEqual(chat._claim_builder('codex'), 'codex')
        self.assertIsNone(chat.file_claims['codex'])
        self.assertIsNone(chat._claim_builder('claude', ['b.py']))
        chat._release_claim('codex')
        self.assertEqual(chat._claim_builder('claude', ['b.py']), 'claude')
        self.assertEqual(chat.file_claims['claude'], ['b.py'])
        chat._release_claim('claude')

    def test_a_later_writer_only_waits_for_an_overlapping_claim(self):
        chat = self.chat()
        self.assertEqual(chat._claim_builder('codex', ['a.py']), 'codex')
        self.assertEqual(chat._claim_builder('claude', ['b.py']), 'claude')
        self.assertEqual(chat.file_claims, {'codex': ['a.py'], 'claude': ['b.py']})
        chat._release_claim('claude')
        self.assertIsNone(chat._claim_builder('claude', ['a.py']))
        chat._release_claim('codex')

    def test_build_summary_reports_empty_and_merged_changes_and_keeps_notice(self):
        chat = self.chat()
        reports = []
        chat.on_event = lambda k, d: reports.append(d['text']) if k == 'notice' else None
        for changed in (False, True):
            def write(member, prompt, project):
                if changed:
                    (pathlib.Path(project) / 'readme.txt').write_text('新内容', encoding='utf-8')
                return self.outcome()
            chat.busy['codex'] = {'build_waits': ['Claude（文件排队）', 'GPT（前置任务）']}
            chat._claim_builder('codex', ['readme.txt'])
            with patch.object(chat, '_timed', side_effect=write):
                result = chat._build('codex', '', '')
            self.assertEqual(result['unmerged_files'], [])
            self.assertIn('动手结果：完成', reports[-1])
            self.assertIn('修改 readme.txt' if changed else '没有文件改动', reports[-1])
            self.assertIn('未合回文件：无', reports[-1])
            self.assertIn('曾等待：Claude（文件排队）、GPT（前置任务）', reports[-1])
            self.assertEqual(chat.notices()[-1]['text'], reports[-1])

    def test_build_summary_is_kept_once_when_the_window_also_keeps_notices(self):
        """Found 2026-11-02: the same build result line showed twice, kept by the room and again by the window."""
        from memorynet.web import WebApp
        chat = self.chat()
        chat.on_event = lambda k, d: WebApp.keep_event(chat, k, d)
        chat._claim_builder('codex', ['readme.txt'])
        with patch.object(chat, '_timed', return_value=self.outcome()):
            chat._build('codex', '', '')
        self.assertEqual(sum('动手结果' in n['text'] for n in chat.notices()), 1)

    def test_build_summary_reports_discarded_changes_after_stop_and_failure(self):
        chat = self.chat()
        reports = []
        chat.on_event = lambda k, d: reports.append(d['text']) if k == 'notice' else None
        for stopped in (False, True):
            chat._cancel('codex').clear()
            chat._claim_builder('codex', ['readme.txt'])
            def write(member, prompt, project):
                (pathlib.Path(project) / 'readme.txt').write_text('未合回', encoding='utf-8')
                if stopped:
                    chat._cancel(member).set()
                raise RuntimeError('工具中断')
            with patch.object(chat, '_timed', side_effect=write):
                chat._build('codex', '', '')
            self.assertIn('动手结果：' + ('停止' if stopped else '失败'), reports[-1])
            self.assertIn('修改 readme.txt；未合回：readme.txt', reports[-1])
            self.assertNotIn('全部合回', reports[-1])
            self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), '原来的内容')

    def test_setup_failure_reports_unknown_instead_of_all_merged(self):
        chat = self.chat()
        with patch.object(chat, '_scoped_change', side_effect=OSError('不能创建副本')):
            chat._claim_builder('codex', ['readme.txt'])
            chat._build('codex', '', '')
        text = chat.notices()[-1]['text']
        self.assertIn('动手结果：失败', text)
        self.assertIn('合回情况未能核实', text)
        self.assertNotIn('全部合回', text)
        chat._report_build('codex', {'build': {'changes': {}, 'problem': '改动后的记录失败'}})
        text = chat.notices()[-1]['text']
        self.assertIn('文件改动未能核实', text)
        self.assertNotIn('没有文件改动', text)

    def test_stopped_call_is_not_recorded_as_call_failure_or_pending(self):
        chat = self.chat()
        for stopped in (False, True):
            chat._cancel('codex').clear()
            asked = chat.net.record('user', '修改说明')
            chat.busy['codex'] = {'since': asked}
            def interrupt(*args, **kwargs):
                if stopped:
                    chat._cancel('codex').set()
                raise RuntimeError('工具中断')
            with patch.object(chat.members['codex'], 'send', side_effect=interrupt):
                result = chat._timed('codex', '', str(self.project))
            self.assertIn('error', result)
            history = chat.dispatch_history(asked)
            if stopped:
                self.assertIn('动手）：已按要求停止', history)
                self.assertNotIn('调用失败', history)
                self.assertNotIn('仍在进行', history)
            else:
                self.assertIn('调用失败，未确认送达', history)

    def test_stopped_queued_round_reports_wait_without_calling_member(self):
        chat = self.chat()
        chat.busy['claude'] = {'since': 1}
        chat._claim_builder('codex', ['readme.txt'])
        queued = threading.Event()
        chat.on_event = lambda k, d: queued.set() if k == 'build_blocked' else None
        with patch.object(chat, '_prepare', return_value={'claude': ''}), patch.object(chat, '_build') as run:
            worker = threading.Thread(target=lambda: chat._round('', ['claude'], 1, [], {},
                change={'member': 'claude', 'files': ['readme.txt'], 'request': '修改说明'}))
            worker.start()
            try:
                self.assertTrue(queued.wait(3))
            finally:
                chat.stop_round('claude')
                worker.join(5)
                chat._release_claim('codex')
            self.assertFalse(worker.is_alive())
            run.assert_not_called()
        report = chat.notices()[-1]['text']
        self.assertIn('动手结果：停止', report)
        self.assertIn('没有文件改动', report)
        self.assertIn('曾等待：Codex（文件排队）', report)

    def reserve(self, chat, dependent=False, files=('readme.txt', 'readme.txt')):
        items = [{'成员': 'codex', '做什么': '第一', '文件': [files[0]]},
                 {'成员': 'claude', '做什么': '第二', '文件': [files[1]]}]
        if dependent:
            items[1]['等谁'] = ['codex']
        with patch.object(chat, '_offer_build') as offer:
            chat._offer_assignments(items, ['codex', 'claude'], '', 1)
        return [call.kwargs['job'] for call in offer.call_args_list]

    def test_assignments_reserve_all_positions_before_any_offer(self):
        chat = self.chat()
        seen = []
        with patch.object(chat, '_offer_build', side_effect=lambda *a, **kw: seen.append(list(chat.claim_queue))):
            jobs = [{'成员': m, '做什么': '修改', '文件': ['readme.txt']} for m in ('codex', 'claude')]
            chat._offer_assignments(jobs, ['codex', 'claude'], '', 1)
        self.assertEqual([[m for m, _ in queue] for queue in seen], [['codex', 'claude']] * 2)
        chat.stop_round()
        self.assertEqual(chat.claim_queue, [])

    def test_reserved_order_delays_model_and_copies_merged_predecessor(self):
        chat = self.chat()
        first, second = self.reserve(chat, dependent=True)
        called, blocked = [], threading.Event()
        chat.on_event = lambda kind, data: blocked.set() if kind == 'build_blocked' else None
        def write(member, prompt, project):
            path = pathlib.Path(project) / 'readme.txt'
            called.append((member, path.read_text(encoding='utf-8')))
            path.write_text(called[-1][1] + ('第一' if member == 'codex' else '第二'), encoding='utf-8')
            return self.outcome('完成')
        with contextlib.ExitStack() as stack:
            # A fake checkpoint store (2026-11-06: Codex is always fixed on now, and a round with maximum
            # permissions never changes anything without a checkpoint).
            store = stack.enter_context(patch('memorynet.changes.Shadow')).return_value
            store.available = True
            store.snapshot.side_effect = lambda label: label
            store.skipped = store.unsaved = []
            store.changes.return_value = {'added': [], 'modified': ['readme.txt'], 'deleted': []}
            stack.enter_context(patch.object(chat, '_prepare', side_effect=lambda text, invited, uid: {invited[0]: ''}))
            stack.enter_context(patch.object(chat, 'prompt', return_value=''))
            stack.enter_context(patch.object(chat, '_timed', side_effect=write))
            stack.enter_context(patch.object(chat, '_finish', side_effect=lambda m, future, uid: future.result()))
            stack.enter_context(patch.object(chat, '_record_stats'))
            stack.enter_context(patch.object(chat, '_wind_down'))
            def run(member, job):
                chat._round('', [member], 1, [], {}, change={'member': member, 'files': ['readme.txt'],
                            'request': '修改', 'job': job})
            worker = threading.Thread(target=run, args=('claude', second))
            worker.start()
            try:
                self.assertTrue(blocked.wait(3))
                self.assertEqual(called, [])
                run('codex', first)
            finally:
                if not first['ok']:
                    chat.stop_round()
                worker.join(5)
            self.assertFalse(worker.is_alive())
        self.assertEqual([m for m, _ in called], ['codex', 'claude'])
        self.assertTrue(called[1][1].endswith('第一'))
        self.assertTrue((self.project / 'readme.txt').read_text(encoding='utf-8').endswith('第一第二'))
        self.assertTrue(first['ok'] and second['ok'])
        chat.stop_round()

    def test_reserved_disjoint_job_can_acquire_before_slow_predecessor(self):
        chat = self.chat()
        first, second = self.reserve(chat, files=('a.txt', 'b.txt'))
        self.assertEqual(chat._claim_builder('claude', ['b.txt'], job=second), 'claude')
        self.assertEqual(chat._claim_builder('codex', ['a.txt'], job=first), 'codex')
        chat._release_claim('codex')
        chat._release_claim('claude')
        chat.stop_round()

    def test_dependency_failure_and_stop_never_call_following_round(self):
        for stopped in (False, True):
            with self.subTest(stopped=stopped):
                chat = self.chat()
                first, second = self.reserve(chat, dependent=True)
                notices = []
                chat.on_event = lambda k, d: notices.append(d.get('text', ''))
                if stopped:
                    chat.stop_round('codex')
                else:
                    chat._finish_assignment(first)
                with patch.object(chat, '_round') as run:
                    chat.continue_build('claude', '', '', 1, ['readme.txt'], second)
                run.assert_not_called()
                self.assertTrue(any('任务已暂停' in text for text in notices))
                self.assertEqual(chat.claim_queue, [])
                self.assertEqual(chat.assignment_jobs, [])

    def test_stop_without_dependency_releases_position_for_next_job(self):
        chat = self.chat()
        first, second = self.reserve(chat)
        chat.stop_round('codex')
        self.assertTrue(first['done'].is_set())
        self.assertEqual(chat._claim_builder('claude', ['readme.txt'], job=second), 'claude')
        chat._release_claim('claude')
        chat.stop_round()

    def test_dependency_waits_without_calling_then_runs_after_success(self):
        chat = self.chat()
        first, second = self.reserve(chat, dependent=True, files=('a.txt', 'b.txt'))
        waiting = threading.Event()
        chat.on_event = lambda kind, data: waiting.set() if kind == 'build_blocked' else None
        with patch.object(chat, '_continue_build') as run:
            worker = threading.Thread(target=chat.continue_build, args=('claude', '', '', 1, ['b.txt'], second))
            worker.start()
            try:
                self.assertTrue(waiting.wait(3))
                run.assert_not_called()
                first['ok'] = True
            finally:
                chat._finish_assignment(first)
                worker.join(3)
            self.assertFalse(worker.is_alive())
            run.assert_called_once()
        self.assertEqual(chat.assignment_jobs, [])

    def test_permission_approval_rejoins_before_waiting_dependant(self):
        chat = self.chat()
        first, second = self.reserve(chat, dependent=True)
        with patch.object(chat, 'starts_directly', return_value=False):
            rid = chat._offer_build('codex', '', '', 1, ['readme.txt'], job=first)
        with patch('memorynet.groupchat.threading.Thread.start'):
            chat.answer_build(rid, True)
        self.assertIs(chat.claim_queue[0], first['ticket'])
        self.assertIs(chat.claim_queue[1], second['ticket'])
        self.assertEqual(chat._claim_builder('codex', ['readme.txt'], job=first), 'codex')
        chat._release_claim('codex')
        chat.stop_round()

    def test_dependency_failure_removes_following_permission_card(self):
        chat = self.chat()
        first, second = self.reserve(chat, dependent=True)
        notices = []
        chat.on_event = lambda k, d: notices.append(d.get('text', ''))
        with patch.object(chat, 'starts_directly', return_value=False):
            rid = chat._offer_build('claude', '', '', 1, ['readme.txt'], job=second)
        chat._finish_assignment(first)
        self.assertNotIn(rid, chat.build_requests)
        self.assertTrue(second['done'].is_set())
        self.assertTrue(any('任务已暂停' in text for text in notices))
        self.assertEqual(chat.claim_queue, [])

    def test_godot_imports_stay_archived_while_the_next_assignment_uses_the_merged_files(self):
        self.stub_checkpoints()
        chat = self.chat()
        first, second = self.reserve(chat, dependent=True, files=('play.gd', 'mix.gd'))
        (self.project / '.gitignore').write_text('out/', encoding='utf-8')
        (self.project / 'out').mkdir()
        (self.project / 'out/preview.png').write_bytes(b'preview')
        for name in ('project.godot', 'a.png', 'a.png.import', 'table.csv'):
            (self.project / name).write_bytes(b'original')
        extras = ['a.png.import', 'out/preview.png.import', 'play.gd.uid', 'table.csv.import', 'table.名称.translation']

        def write(member, prompt, project):
            work = pathlib.Path(project)
            if member == 'codex':
                (work / 'play.gd').write_bytes(b'play')
                for name in extras:
                    (work / name).write_bytes(b'generated')
            else:
                self.assertEqual((work / 'play.gd').read_bytes(), b'play')
                self.assertEqual((work / 'a.png.import').read_bytes(), b'original')
                self.assertFalse((work / 'play.gd.uid').exists())
                (work / 'mix.gd').write_bytes(b'mix')
            return self.outcome()

        with patch.object(chat, '_prepare', side_effect=lambda text, invited, uid: {invited[0]: ''}), \
                patch.object(chat, '_timed', side_effect=write), patch.object(chat, '_wind_down'):
            chat._continue_job('codex', '', '播放', 1, ['play.gd'], first)
            self.assertTrue(first['ok'], first.get('reason'))
            self.assertCountEqual(first['evidence']['unmerged_files'], extras)
            self.assertFalse(second['stopped'].is_set())
            chat._continue_job('claude', '', '整合', 1, ['mix.gd'], second)
        self.assertTrue(second['ok'], second.get('reason'))
        self.assertEqual((self.project / 'mix.gd').read_bytes(), b'mix')
        [archive] = (self.project / '.memorynet/unmerged-changes').glob('*.zip')
        import zipfile
        with zipfile.ZipFile(archive) as saved:
            for name in extras:
                self.assertEqual(saved.read('files/' + name), b'generated')

    def test_godot_detection_requires_sources_and_keeps_deletions_and_existing_ids_blocking(self):
        before = {'a.png', 'b.png', 'play.gd', 'table.csv'}
        added = ['a.png.import', 'missing.png.import', 'missing.gd.uid', 'orphan.translation',
                 'table.csv.import', 'table.translation', 'table.名称.translation']
        changes = dict(added=added, modified=['play.gd.uid'], deleted=['b.png.import'])
        unmerged = added + changes['modified'] + changes['deleted']
        self.assertFalse(build.godot_sidecars(before, ['done'], {'done'}, changes, unmerged))
        before.add('project.godot')
        self.assertFalse(build.godot_sidecars(before, ['missing'], set(), changes, unmerged))
        self.assertEqual(build.godot_sidecars(before, ['done'], {'done'}, changes, unmerged),
                         {'a.png.import', 'table.csv.import', 'table.名称.translation'})

    def test_godot_conflicting_claim_and_unrelated_changes_still_stop_the_dependency(self):
        self.stub_checkpoints()
        for name in ('project.godot', 'a.png', 'b.png'):
            (self.project / name).write_bytes(b'original')
        for conflict in (True, False):
            with self.subTest(conflict=conflict):
                chat = self.chat()
                first, second = self.reserve(chat, dependent=True, files=('a.png.import', 'mix.gd'))
                def write(member, prompt, project):
                    work = pathlib.Path(project)
                    (work / 'a.png.import').write_bytes(b'mine')
                    (work / 'b.png.import').write_bytes(b'generated')
                    if conflict:
                        (self.project / 'a.png.import').write_bytes(b'theirs')
                    else:
                        (work / 'extra.gd').write_bytes(b'unclaimed')
                    return self.outcome()
                with patch.object(chat, '_prepare', return_value={'codex': ''}), \
                        patch.object(chat, '_timed', side_effect=write), patch.object(chat, '_wind_down'):
                    chat._continue_job('codex', '', '导入', 1, ['a.png.import'], first)
                self.assertFalse(first['ok'])
                self.assertTrue(second['stopped'].is_set())
                self.assertIn('a.png.import' if conflict else 'extra.gd', first['reason'])
                self.assertEqual((self.project / 'a.png.import').read_bytes(), b'theirs' if conflict else b'mine')
                if not conflict:
                    self.assertNotIn('b.png.import', first['reason'])
                self.assertIn('b.png.import', first['evidence']['unmerged_files'])
                self.assertFalse((self.project / 'b.png.import').exists())

    def test_unmerged_result_pauses_dependency_even_without_call_error(self):
        chat = self.chat()
        first, second = self.reserve(chat, dependent=True)
        outcome = dict(self.outcome('完成'), unmerged_files=['other.txt'])
        with patch.object(chat, '_prepare', return_value={'codex': ''}), \
                patch.object(chat, 'prompt', return_value=''), patch.object(chat, '_build', return_value=outcome), \
                patch.object(chat, '_finish', return_value={}), patch.object(chat, '_record_stats'), \
                patch.object(chat, '_wind_down'):
            try:
                chat._round('', ['codex'], 1, [], {}, change={'member': 'codex', 'files': ['readme.txt'],
                            'request': '修改', 'job': first})
            finally:
                chat._release_claim('codex')  # The mocked builder does not own normal cleanup.
                chat._finish_assignment(first)
        self.assertFalse(first['ok'])
        self.assertTrue(second['stopped'].is_set())
        self.assertTrue(second['done'].is_set())
        self.assertEqual(chat.claim_queue, [])

    def test_permission_wait_rejection_and_start_failure_release_reservations(self):
        chat = self.chat()
        first, second = self.reserve(chat)
        with patch.object(chat, 'starts_directly', return_value=False):
            rid = chat._offer_build('codex', '', '', 1, ['readme.txt'], job=first)
        json.dumps(chat.build_requests[rid])  # State sent on a UI refresh remains JSON serializable.
        self.assertEqual([m for m, _ in chat.claim_queue], ['claude'])
        chat.answer_build(rid, False)
        self.assertTrue(first['done'].is_set())
        chat.stop_round()
        with patch.object(chat, 'starts_directly', return_value=True), \
                patch('memorynet.groupchat.threading.Thread.start', side_effect=RuntimeError('模拟线程启动失败')):
            with self.assertRaisesRegex(RuntimeError, '模拟线程启动失败'):
                chat._offer_assignments([{'成员': m, '做什么': '修改', '文件': ['readme.txt']}
                                         for m in ('codex', 'claude')], ['codex', 'claude'], '', 1)
        self.assertEqual(chat.claim_queue, [])
        self.assertEqual(chat.assignment_jobs, [])

    def test_preparation_error_and_queued_stop_clean_up_jobs(self):
        chat = self.chat()
        first, second = self.reserve(chat)
        with patch.object(chat, 'history', side_effect=RuntimeError('模拟准备失败')):
            with self.assertRaisesRegex(RuntimeError, '模拟准备失败'):
                chat.continue_build('codex', '', '', 1, ['readme.txt'], first)
        self.assertTrue(first['done'].is_set())
        chat.stop_round('claude')
        with patch.object(chat, '_round') as run:
            chat.continue_build('claude', '', '', 1, ['readme.txt'], second)
        run.assert_not_called()
        self.assertEqual(chat.claim_queue, [])
        self.assertEqual(chat.assignment_jobs, [])

    def test_invalid_dependency_never_offers_partial_plan(self):
        chat = self.chat()
        for needs in (['claude'], ['unknown'], 'codex', [1]):
            with self.subTest(needs=needs), patch.object(chat, '_offer_build') as offer:
                chat._offer_assignments([{'成员': 'codex', '做什么': '修改', '等谁': needs}], ['codex'], '', 1)
                offer.assert_not_called()
                self.assertEqual(chat.claim_queue, [])

    def test_disjoint_claims_and_exclusive_fallback(self):
        chat = self.chat()
        self.assertEqual(chat._claim_builder('codex', ['a.py']), 'codex')
        self.assertEqual(chat._claim_builder('claude', ['b.py']), 'claude')
        chat._release_claim('claude')
        self.assertIsNone(chat._claim_builder('claude', ['A.py']))
        self.assertIsNone(chat._claim_builder('claude', ['a.py/child.txt']))
        self.assertIsNone(chat._claim_builder('claude'))
        chat._release_claim('codex')
        self.assertEqual(chat._claim_builder('claude'), 'claude')
        self.assertIsNone(chat._claim_builder('codex', ['a.py']))
        chat._release_claim('claude')
        self.assertEqual(chat.file_claims, {})

    def test_paths_are_normalized_and_invalid_scope_is_rejected(self):
        self.assertEqual(build.claim_paths(self.project, ['sub/../a.py', 'a.py']), ['a.py'])
        for files in ([], ['../escape.py'], [str(self.project / 'a.py')], ['*.py'], ['.'], ['.git/config']):
            with self.subTest(files=files), self.assertRaises(ValueError):
                build.claim_paths(self.project, files)

    def test_missing_claims_allow_marked_new_and_hint_likely_places(self):
        (self.project / 'memorynet' / 'webui').mkdir(parents=True)
        (self.project / 'memorynet' / 'webui' / 'app.js').write_text('', encoding='utf-8')
        (self.project / 'vendor').mkdir()
        (self.project / 'vendor' / 'app.js').write_text('', encoding='utf-8')
        check = lambda files, new=None: build.missing_claims(
            self.project, build.claim_paths(self.project, files), new)
        self.assertIsNone(check(['memorynet/webui/app.js', 'readme.txt']))
        self.assertIsNone(check(['MemoryNet\\WebUI\\App.JS']))  # case and slashes do not matter
        self.assertIsNone(check(['new/thing.py'], ['new/thing.py']))
        self.assertIsNone(check(['New/Thing.py'], ['new\\thing.py']))
        problem = check(['webui/app.js'])
        self.assertIn('webui/app.js', problem)
        self.assertIn('memorynet/webui/app.js', problem)
        self.assertNotIn('vendor/app.js', problem)  # big vendored folders are not searched
        self.assertNotIn('可能是', check(['nowhere.py']))
        self.assertIsNone(build.missing_claims(self.project, None))
        self.assertIsNone(build.missing_claims('', ['a.py']))
        for new in ('a.py', [1], ['other.py']):
            with self.subTest(new=new), self.assertRaises(ValueError):
                check(['a.py'], new)

    def test_conflicting_job_waits_then_acquires(self):
        chat = self.chat()
        chat._claim_builder('codex', ['a.py'])
        result = []
        worker = threading.Thread(target=lambda: result.append(chat._claim_builder('claude', ['a.py'], wait=True)))
        worker.start()
        time.sleep(0.15)
        self.assertTrue(worker.is_alive())
        chat._release_claim('codex')
        worker.join(3)
        self.assertEqual(result, ['claude'])
        chat._release_claim('claude')

    def test_conflicting_waiters_keep_arrival_order(self):
        chat = self.chat()
        chat._claim_builder('codex', ['a.py'])
        order, queued = [], {m: threading.Event() for m in ('claude', 'gpt')}
        chat.on_event = lambda kind, data: queued[data['member']].set() if kind == 'build_blocked' else None
        def job(member):
            if chat._claim_builder(member, ['a.py'], wait=True):
                order.append(member)
                chat._release_claim(member)
        workers = []
        for member in ('claude', 'gpt'):
            worker = threading.Thread(target=job, args=(member,))
            workers.append(worker)
            worker.start()
            self.assertTrue(queued[member].wait(3))
        chat._release_claim('codex')
        for worker in workers:
            worker.join(3)
            self.assertFalse(worker.is_alive())
        self.assertEqual(order, ['claude', 'gpt'])
        self.assertEqual(chat.claim_queue, [])

    def test_stop_cancels_wait_without_releasing_the_active_writer(self):
        chat = self.chat()
        chat._claim_builder('codex', ['a.py'])
        result = []
        worker = threading.Thread(target=lambda: result.append(chat._claim_builder('claude', ['a.py'], wait=True)))
        worker.start()
        chat.stop_round('claude')
        worker.join(3)
        self.assertEqual(result, [None])
        self.assertEqual(chat.file_claims, {'codex': ['a.py']})
        chat._release_claim('codex')

    def test_claim_wait_survives_old_timeout(self):
        chat = self.chat()
        chat._claim_builder('codex', ['a.py'])
        queued, checked = threading.Event(), threading.Event()
        clock = [0]
        chat.on_event = lambda k, d: queued.set() if k == 'build_blocked' else None
        def check():
            checked.set()
        with patch('memorynet.groupchat.time.monotonic', side_effect=lambda: clock[0]), \
                patch.object(chat, '_warn_stalled_claims', side_effect=check):
            result = []
            worker = threading.Thread(target=lambda: result.append(chat._claim_builder('claude', ['a.py'], wait=True)))
            self.addCleanup(chat.stop_round)
            worker.start()
            self.assertTrue(queued.wait(3))
            clock[0] = 121
            self.assertTrue(checked.wait(3))
            self.assertTrue(worker.is_alive())
            chat._release_claim('codex')
            worker.join(3)
        self.assertEqual(result, ['claude'])
        self.assertEqual(chat.claim_queue, [])
        chat._release_claim('claude')

    def test_same_member_wait_survives_old_timeout_then_runs(self):
        chat = self.chat()
        chat.busy['codex'] = {'task': '前一件'}
        checked = threading.Event()
        def check():
            checked.set()
        user_id = chat.net.record('user', '改说明')
        with patch('memorynet.groupchat.time.time', side_effect=[0, 121, 242, 363, 484, 605]), \
                patch.object(chat, '_warn_stalled_claims', side_effect=check), \
                patch.object(chat, '_round', return_value='接着做') as run:
            result = []
            worker = threading.Thread(target=lambda: result.append(chat.continue_build('codex', '改说明', '改说明', user_id)))
            self.addCleanup(chat.stop_round)
            worker.start()
            self.assertTrue(checked.wait(3))
            self.assertTrue(worker.is_alive())
            chat._free('codex')
            worker.join(3)
        self.assertEqual(result, ['接着做'])
        run.assert_called_once()
        self.assertEqual(chat.build_waiters, [])
        self.assertNotIn('codex', chat.busy)

    def test_stop_cleans_same_member_wait_without_starting_it(self):
        chat = self.chat()
        chat.busy['codex'] = {'task': '前一件'}
        checked = threading.Event()
        with patch.object(chat, '_warn_stalled_claims', side_effect=checked.set), patch.object(chat, '_round') as run:
            worker = threading.Thread(target=lambda: chat.continue_build('codex', '', '', 1))
            worker.start()
            self.assertTrue(checked.wait(3))
            chat.stop_round('codex')
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(chat.build_waiters, [])
        run.assert_not_called()

    def test_quiet_work_warns_nothing_and_stop_retains_live_writer(self):
        # 2026-11-06: the heartbeat hint is gone (the question is whether the round is alive, not how long it is
        # quiet), so an hour of silence warns nothing, and a stop keeps the files while the writer is still running.
        chat = self.chat()
        events = []
        chat.on_event = lambda k, d: events.append((k, d))
        chat._claim_builder('codex', ['a.py'])
        chat.claim_activity['codex']['updated'] -= 3600
        chat._warn_stalled_claims()
        chat._warn_stalled_claims()
        self.assertEqual(events, [])
        chat.stop_round('codex')
        self.assertIn('codex', chat.file_claims)
        chat._release_claim('codex')

    def test_dead_writer_requires_manual_stop_to_release(self):
        chat = self.chat()
        worker = threading.Thread(target=lambda: chat._claim_builder('codex', ['a.py']))
        worker.start()
        worker.join(3)
        chat._warn_stalled_claims()
        self.assertIn('codex', chat.file_claims)
        chat.stop_round('codex')
        self.assertEqual(chat.file_claims, {})
        self.assertEqual(chat.claim_activity, {})

    def test_release_drains_claims_and_blocks_new_claims_until_done(self):
        chat = self.chat()
        chat._claim_builder('codex', ['a.py'])
        waiting, publishing, finish, done = (threading.Event() for _ in range(4))
        chat.on_event = lambda k, d: waiting.set() if k == 'release_start' else None
        def publish(**kwargs):
            self.assertEqual(chat.file_claims, {})
            publishing.set()
            finish.wait(5)
            return {'ok': True}
        def released(*args):
            done.set()
        with patch.object(release, 'publish_apart', side_effect=publish), patch.object(chat, '_release_done', side_effect=released):
            chat.start_release(self.project)
            self.assertTrue(waiting.wait(3))
            self.assertFalse(publishing.is_set())
            self.assertIsNone(chat._claim_builder('claude', ['b.py']))
            result = []
            worker = threading.Thread(target=lambda: result.append(chat._claim_builder('claude', ['b.py'], wait=True)))
            self.addCleanup(chat.stop_round)
            worker.start()
            chat._release_claim('codex')
            self.assertTrue(publishing.wait(3))
            self.assertTrue(worker.is_alive())
            self.assertEqual(chat.file_claims, {})
            finish.set()
            self.assertTrue(done.wait(3))
            worker.join(3)
        self.assertEqual(result, ['claude'])
        self.assertEqual(chat.release_pending, 0)
        chat._release_claim('claude')

    def test_failed_release_reopens_claims(self):
        chat = self.chat()
        done = threading.Event()
        with patch.object(release, 'publish_apart', side_effect=RuntimeError('模拟发布失败')), \
                patch.object(chat, '_release_done', side_effect=lambda *args: done.set()):
            chat.start_release(self.project)
            self.assertTrue(done.wait(3))
        self.assertEqual(chat.release_pending, 0)
        self.assertEqual(chat._claim_builder('codex', ['a.py']), 'codex')
        chat._release_claim('codex')

    def test_overlapping_releases_keep_gate_closed_until_both_finish(self):
        chat = self.chat()
        started = threading.Event()
        finishes = [threading.Event(), threading.Event()]
        done, calls = [], []
        def publish(**kwargs):
            index = len(calls)
            calls.append(True)
            started.set()
            finishes[index].wait(5)
            return {'ok': True}
        with patch.object(release, 'publish_apart', side_effect=publish), \
                patch.object(chat, '_release_done', side_effect=lambda *args: done.append(True)):
            chat.start_release(self.project)
            self.assertTrue(started.wait(3))
            chat.start_release(self.project)
            self.assertEqual(chat.release_pending, 2)
            finishes[0].set()
            deadline = time.monotonic() + 3
            while not done and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(len(done), 1)
            self.assertEqual(chat.release_pending, 1)
            self.assertIsNone(chat._claim_builder('codex', ['a.py']))
            finishes[1].set()
            deadline = time.monotonic() + 3
            while len(done) != 2 and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(len(done), 2)
        self.assertEqual(chat.release_pending, 0)

    def outcome(self, reply='做好了'):
        return dict(reply=reply, prompt_chars=0, sent_chars=0, fetches=0, seconds=0.0)

    def test_only_claimed_changes_merge_and_checkpoint_can_rollback(self):
        chat = self.chat()
        seen, notices = [], []
        chat.on_event = lambda k, d: notices.append(d['text']) if k == 'notice' else None
        def write(member, prompt, project):
            work = pathlib.Path(project)
            seen.append(work)
            self.assertNotEqual(work, self.project)
            self.assertIn(str(work), prompt)
            (work / 'readme.txt').write_text('新内容', encoding='utf-8')
            (work / 'unclaimed.txt').write_text('不应合回', encoding='utf-8')
            return self.outcome()
        chat._claim_builder('codex', ['readme.txt'])
        with patch.object(chat, '_timed', side_effect=write):
            result = chat._build('codex', str(self.project), '改说明')
        self.assertNotIn('error', result)
        self.assertFalse((self.project / 'unclaimed.txt').exists())
        self.assertEqual(result['build']['changes']['modified'], ['readme.txt'])
        self.assertEqual(result['unmerged_files'], ['unclaimed.txt'])
        self.assertTrue(any('改了但未合回的文件：unclaimed.txt' in text for text in notices))
        self.assertEqual(chat.file_claims, {})
        self.assertFalse(seen[0].exists())
        if result['build']['git']:
            chat.rollback(result['build']['id'])
            self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), '原来的内容')

    def test_failure_stop_and_exception_discard_copy_and_release(self):
        chat = self.chat()
        for mode in ('error', 'stop', 'exception'):
            with self.subTest(mode=mode):
                chat._cancel('codex').clear()
                chat._claim_builder('codex', ['readme.txt'])
                def write(member, prompt, project):
                    (pathlib.Path(project) / 'readme.txt').write_text('不能合回', encoding='utf-8')
                    if mode == 'exception':
                        raise RuntimeError('模拟异常')
                    if mode == 'stop':
                        chat.stop_round('codex')
                        return self.outcome()
                    return dict(self.outcome(), error=RuntimeError('模拟失败'))
                with patch.object(chat, '_timed', side_effect=write):
                    result = chat._build('codex', '', '')
                self.assertIn('error', result)
                if mode != 'exception':
                    self.assertEqual(result['unmerged_files'], ['readme.txt'])
                self.assertEqual(chat.file_claims, {})
                self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), '原来的内容')

    def test_copy_still_in_use_keeps_the_stop_result_and_is_cleared_later(self):
        # Found 2026-10-30: after stopping Codex, WinError 32 on removing the copy replaced "已停止".
        chat = self.chat()
        chat.COPY_RETRY_SECONDS = ()
        real_rmtree, locked, copies = shutil.rmtree, [True], []
        def rmtree(path, ignore_errors=False, **kwargs):
            if locked[0] and pathlib.Path(path).name.startswith('leswi-build-'):
                if ignore_errors:
                    return
                raise PermissionError(32, '另一个程序正在使用此文件，进程无法访问。')
            return real_rmtree(path, ignore_errors=ignore_errors, **kwargs)
        def write(member, prompt, project):
            copies.append(pathlib.Path(project).parent)
            chat.stop_round('codex')
            return self.outcome()
        stranger = pathlib.Path(tempfile.mkdtemp(prefix='leswi-build-'))  # someone else's copy, not written down
        self.addCleanup(real_rmtree, stranger, True)
        chat._claim_builder('codex', ['readme.txt'])
        with patch('memorynet.groupchat.shutil.rmtree', side_effect=rmtree), patch.object(chat, '_timed', side_effect=write):
            result = chat._build('codex', '', '')
            self.addCleanup(real_rmtree, copies[0], True)
            self.assertTrue(str(result['error']).startswith('已停止'))
            self.assertEqual(chat.file_claims, {})
            self.assertTrue(copies[0].exists())
            self.assertEqual(chat._leftovers(), [str(copies[0])])
            chat._clear_leftovers()  # still in use when Leswi opens: stays written down
            self.assertEqual(chat._leftovers(), [str(copies[0])])
            locked[0] = False
            chat._clear_leftovers()
        self.assertFalse(copies[0].exists())
        self.assertEqual(chat._leftovers(), [])
        self.assertTrue(stranger.exists())

    def test_a_round_with_a_project_gets_its_own_scratch_folder_removed_when_it_ends(self):
        # User 2026-11-16: trials go into a folder named by the execution, in the app folder, and Leswi removes it.
        from memorynet import changes, progress
        chat = self.chat()
        seen = {}
        def answer(member, prompt, stats, project, show, files):
            seen['prompt'] = prompt
            folder = chat.root / changes.SCRATCH / 'run1'
            seen['there'] = folder.is_dir()
            if not project:
                return {'reply': '好'}
            (folder / 'sub').mkdir()
            (folder / 'sub' / 'trial.txt').write_text('x', encoding='utf-8')
            os.chmod(folder / 'sub' / 'trial.txt', stat.S_IREAD)  # read-only files go too
            if seen.get('fail'):
                raise RuntimeError('模拟失败')
            return {'reply': '好'}
        token = progress.CURRENT.set((chat.net, 'codex', 'run1'))
        self.addCleanup(progress.CURRENT.reset, token)
        with patch.object(chat, '_converse_with_delivery', side_effect=answer):
            chat._converse('codex', '开始', project=str(self.project))
            self.assertTrue(seen['there'])
            self.assertIn('本轮实验文件夹：' + str(chat.root / changes.SCRATCH / 'run1'), seen['prompt'])
            self.assertFalse((chat.root / changes.SCRATCH / 'run1').exists())
            seen['fail'] = True
            with self.assertRaises(RuntimeError):
                chat._converse('codex', '开始', project=str(self.project))
            self.assertFalse((chat.root / changes.SCRATCH / 'run1').exists())   # a failed round's folder goes too
            chat._converse('codex', '聊聊')   # no project: no folder, nothing said about one
        self.assertFalse(seen['there'])
        self.assertNotIn('实验文件夹', seen['prompt'])
        self.assertEqual(chat._leftovers(), [])

    def test_a_scratch_folder_still_in_use_is_written_down_and_removed_at_next_start(self):
        from memorynet import changes
        chat = self.chat()
        chat.COPY_RETRY_SECONDS = ()
        real_rmtree, locked = shutil.rmtree, [True]
        def rmtree(path, *args, **kwargs):
            if locked[0]:
                raise PermissionError(32, '另一个程序正在使用此文件，进程无法访问。')
            return real_rmtree(path, *args, **kwargs)
        stranger = chat.root / changes.SCRATCH / 'not-written-down'
        stranger.mkdir(parents=True)
        with patch('memorynet.groupchat.shutil.rmtree', side_effect=rmtree):
            with chat.round_scratch('codex') as folder:
                (folder / 'a.txt').write_text('x', encoding='utf-8')
            self.assertTrue(folder.exists())
            self.assertEqual(chat._leftovers(), [str(folder)])
            chat._clear_leftovers()
            self.assertEqual(chat._leftovers(), [str(folder)])
            locked[0] = False
            chat._clear_leftovers()
        self.assertFalse(folder.exists())
        self.assertEqual(chat._leftovers(), [])
        self.assertTrue(stranger.exists())   # only what was written down
        self.assertFalse(hasattr(changes, 'sweep_temp'))   # the guess from file times is gone (user 2026-11-16)

    def test_copy_is_retried_after_a_wait(self):
        chat = self.chat()
        chat.COPY_RETRY_SECONDS = (0.3,)
        folder = pathlib.Path(tempfile.mkdtemp(prefix='leswi-build-'))
        self.addCleanup(shutil.rmtree, folder, True)
        real_rmtree = shutil.rmtree
        with patch('memorynet.groupchat.shutil.rmtree'):
            self.assertFalse(chat._drop_copy(str(folder)))
        self.assertEqual(chat._leftovers(), [str(folder)])
        deadline = time.monotonic() + 3
        while folder.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(folder.exists())
        while chat._leftovers() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(chat._leftovers(), [])
        self.assertIs(shutil.rmtree, real_rmtree)

    def test_stopping_is_not_shown_as_an_error_of_a_pinned_version(self):
        # Found 2026-10-30: pressing stop showed "如果这个版本已经停用…" in red.
        chat = self.chat()
        events = []
        chat.on_event = lambda k, d: events.append((k, d))
        asked = chat.net.record('user', 'Codex 改一下')
        with patch.object(chat.pins, 'all', return_value={'codex': 'some-model'}):
            chat._cancel('codex').set()
            stopped = chat._finish('codex', {'error': RuntimeError('已停止，独立副本没有合回项目。')}, asked)
            chat._cancel('codex').clear()
            failed = chat._finish('codex', {'error': RuntimeError('模拟失败')}, asked)
        shown = [d for k, d in events if k == 'error']
        self.assertTrue(stopped['stopped'])
        self.assertNotIn('停用', stopped['error'])
        self.assertTrue(shown[0]['stopped'])
        self.assertEqual(shown[0]['text'], '已按你的要求停止，独立副本没有合回项目。')
        self.assertFalse(shown[1]['stopped'])
        self.assertIn('如果这个版本已经停用', shown[1]['text'])
        self.assertIn('如果这个版本已经停用', failed['error'])

    def test_parallel_work_has_separate_records(self):
        chat = self.chat()
        barrier = threading.Barrier(2)
        def write(member, prompt, project):
            barrier.wait(5)
            (pathlib.Path(project) / (member + '.txt')).write_text(member, encoding='utf-8')
            return self.outcome()
        results = {}
        workers = []
        for member in ('codex', 'claude'):
            chat._claim_builder(member, [member + '.txt'])
            workers.append(threading.Thread(target=lambda m=member: results.update({m: chat._build(m, '', '')})))
        with patch.object(chat, '_timed', side_effect=write):
            for worker in workers:
                worker.start()
            # Real git checkpoints contend with other test processes; this checks record ownership,
            # not a thirty-second performance target. Keep the mocks active until both writers finish.
            deadline = time.monotonic() + 120
            for worker in workers:
                worker.join(max(0, deadline - time.monotonic()))
            for worker in workers:
                self.assertFalse(worker.is_alive())
        self.assertEqual(sorted(results), ['claude', 'codex'])
        for member, result in results.items():
            self.assertNotIn('error', result)
            self.assertEqual(result['build']['changes'], {'added': [member + '.txt'], 'modified': [], 'deleted': []})
        if results['codex']['build']['git']:
            chat.rollback(results['codex']['build']['id'])
            self.assertFalse((self.project / 'codex.txt').exists())
            self.assertEqual((self.project / 'claude.txt').read_text(encoding='utf-8'), 'claude')
        self.assertEqual(chat.file_claims, {})

    def test_external_edit_on_different_lines_is_merged(self):
        chat = self.chat()
        (self.project / 'readme.txt').write_text('一\n二\n三\n四\n五\n', encoding='utf-8')
        chat._claim_builder('codex', ['readme.txt'])
        def write(member, prompt, project):
            (pathlib.Path(project) / 'readme.txt').write_text('成员改一\n二\n三\n四\n五\n', encoding='utf-8')
            (self.project / 'readme.txt').write_text('一\n二\n三\n四\n用户改五\n', encoding='utf-8')
            return self.outcome()
        with patch.object(chat, '_timed', side_effect=write):
            result = chat._build('codex', '', '')
        self.assertNotIn('error', result)
        self.assertEqual(result['unmerged_files'], [])
        self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), '成员改一\n二\n三\n四\n用户改五\n')
        self.assertEqual(chat.file_claims, {})

    def test_external_edit_is_preserved(self):
        chat = self.chat()
        chat._claim_builder('codex', ['readme.txt'])
        def write(*args):
            (self.project / 'readme.txt').write_text('用户改的', encoding='utf-8')
            return self.outcome()
        with patch.object(chat, '_timed', side_effect=write):
            result = chat._build('codex', '', '')
        self.assertNotIn('error', result)
        self.assertEqual(result['unmerged_files'], [])
        self.assertEqual((self.project / 'readme.txt').read_text(encoding='utf-8'), '用户改的')
        self.assertEqual(chat.file_claims, {})

    def test_unmerged_notice_includes_modified_deleted_and_exception_changes(self):
        chat = self.chat()
        (self.project / 'other.txt').write_text('旧内容', encoding='utf-8')
        (self.project / 'deleted.txt').write_text('保留', encoding='utf-8')
        notices = []
        chat.on_event = lambda k, d: notices.append(d['text']) if k == 'notice' else None
        chat._claim_builder('codex', ['readme.txt'])
        def write(member, prompt, project):
            work = pathlib.Path(project)
            (work / 'other.txt').write_text('新的内容', encoding='utf-8')
            (work / 'deleted.txt').unlink()
            raise RuntimeError('模拟调用异常')
        with patch.object(chat, '_timed', side_effect=write):
            result = chat._build('codex', '', '')
        self.assertIn('error', result)
        self.assertEqual(len(notices), 2)  # The unmerged warning and the final result are both retained.
        self.assertIn('deleted.txt、other.txt', notices[0])
        self.assertIn('动手结果：失败', notices[1])
        self.assertIn('未合回：deleted.txt、other.txt', notices[1])
        self.assertEqual((self.project / 'other.txt').read_text(encoding='utf-8'), '旧内容')
        self.assertTrue((self.project / 'deleted.txt').exists())
        import zipfile
        with zipfile.ZipFile(result['unmerged_archive']) as saved:
            self.assertEqual(saved.read('files/other.txt').decode(), '新的内容')
            self.assertEqual(json.loads(saved.read('说明.json'))['成员删除的文件'], ['deleted.txt'])

    def test_prompt_setup_exception_releases_unsubmitted_claim(self):
        chat = self.chat()
        change = {'member': 'codex', 'files': ['readme.txt'], 'request': '修改说明', 'able': []}
        with patch.object(chat, '_prepare', return_value={'codex': ''}), \
                patch.object(chat, 'prompt', side_effect=RuntimeError('模拟提示准备失败')):
            with self.assertRaisesRegex(RuntimeError, '模拟提示准备失败'):
                chat._round('修改说明', ['codex'], 1, [], {}, change=change)
        self.assertEqual(chat.file_claims, {})
        self.assertEqual(chat.claim_queue, [])

    def test_invalid_assignment_never_starts_partial_plan(self):
        chat = self.chat()
        jobs = [{'成员': 'codex', '做什么': '改说明', '文件': ['readme.txt']},
                {'成员': 'unknown', '做什么': '错误成员'}]
        with patch.object(chat, '_offer_build') as offer:
            chat._offer_assignments(jobs, ['codex', 'claude'], '', 1)
        offer.assert_not_called()

    def test_invalid_assignment_does_not_fall_back_to_summary_author(self):
        chat = self.chat()
        reply = '分工有误。<分工>坏格式</分工><要动手>{"做什么":"不能回退执行"}</要动手>'
        with patch.object(chat, '_timed', return_value=self.outcome(reply)), patch.object(chat, '_offer_build') as offer:
            result = chat.send('大家一起商量一下')
        offer.assert_not_called()
        self.assertNotIn('<分工>', result['claude']['text'])

    def test_approved_scoped_job_runs_through_the_real_round_path(self):
        chat = self.chat()
        events = []
        chat.on_event = lambda kind, data: events.append((kind, data))
        user_id = chat.net.record('user', '改说明')
        with patch.object(chat, 'starts_directly', return_value=False):  # the card path (Codex is fixed on now)
            rid = chat._offer_build('codex', '改说明', '改说明', user_id, ['readme.txt'])
        self.assertEqual(chat.build_requests[rid]['files'], ['readme.txt'])
        chat.answer_build(rid, True)
        row = self.wait_built(chat)
        self.assertEqual(row['member'], 'codex')
        self.assertFalse((self.project / 'made_by_codex.txt').exists())
        self.assertEqual(chat.file_claims, {})
        self.assertEqual(chat.claim_queue, [])

    def test_assignments_are_hidden_but_code_examples_are_visible(self):
        block = '<分工>[{"成员":"codex","做什么":"改说明"}]</分工>'
        self.assertEqual(visible_part('正文\n' + block), '正文')
        example = '`' + block + '`'
        self.assertEqual(build.take_assignments(example), (example, None))
        self.assertIn('<分工>', visible_part(example))
