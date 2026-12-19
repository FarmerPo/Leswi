"""One member, same lane, independent execution and scoped review repairs."""
import json
import threading
import time
from pathlib import Path
from unittest.mock import patch
from memorynet import progress
from memorynet.checkpoint import Shadow
from tests.test_build import Base
from tests.test_calls import Talking


class ReviewWork(Base):
    def setUp(self):
        super().setUp()
        self.reviewer = Talking('Codex')
        self.reviewer.can_change_files = self.reviewer.max_power = True
        self.room = self.make({'codex': self.reviewer, 'claude': Talking('Claude')})
        self.room._stop_calls()
        self.room.call_stop.clear()
        self.enterContext(patch.object(self.room, '_call_worker_start'))
        self.events = []
        self.room.on_event = lambda k, d: self.events.append((k, d))
        self.path = self.project / 'readme.txt'
        self.calls = []
        self.reviewer.send = self.check
        self.edit = True
        self.main = self.room._register_task('codex', {'task': '另一件事', 'lane': ''})
        self.room._taken({'codex': self.main})
        self.addCleanup(self.room._free, 'codex', self.main)

    def check(self, prompt, cancelled=None, **options):
        self.calls.append((str(prompt), options.get('project'), cancelled, self.room._task_entry('codex')))
        if self.edit and options.get('project'):
            copy = Path(options['project'])
            (copy / self.path.name).write_text('已修复', encoding='utf8')
            (copy / 'extra.txt').write_text('不得合回', encoding='utf8')
        return '检查完毕。<交给>{"审核结果":"通过"}</交给>'

    def queue(self, files=None, shared=False):
        chat = self.room
        author = chat._register_task('claude', {'task': '改说明', 'lane': '', 'progress_kind': 'build'})
        chat._taken({'claude': author})
        eid = author['execution_id']
        shadow = Shadow(self.project)
        self.path.write_text('改动前', encoding='utf8')
        before = shadow.snapshot('改动前')
        self.path.write_text('原来的内容', encoding='utf8')
        after = shadow.snapshot('改动后')
        progress.metadata(chat.net, eid, observed_changes=shadow.changes(before, after),
                          checkpoint={'before': before, 'after': after, 'git': True, 'shared': shared})
        data = {'审核': '单独审', '成员': 'codex', '理由': '核对', '做什么': '检查说明'}
        if files is not None:
            data['可修文件'] = files
        _, action = chat._read_handoff('claude', '', registered=data)
        self.assertNotIn('reason', action)
        chat._wind_down('claude', '改说明', {'text': '完成', 'handoff': action}, 0)
        self.assertFalse(chat.call_queue.empty(), self.events)
        return chat.call_queue.get_nowait()

    def run_one(self, item):
        chat = self.room
        chat._call_round(*item)
        self.assertEqual(len(self.calls), 1, self.events)
        text, folder, cancel, entry = self.calls[0]
        self.assertIsNot(cancel, self.main['cancel'])
        self.assertIsNot(entry, self.main)
        self.assertEqual(chat._live_tasks('codex'), (self.main,))
        self.assertFalse(chat.file_claims)
        self.assertFalse(chat.writers)
        self.assertFalse(self.main['cancel'].is_set())
        row = progress.get(chat.net, entry['execution_id'])
        self.assertEqual(row['status'], '完成', self.events)
        return text, folder, row, json.loads(row['metadata'])

    def test_repairs_while_busy_no_self_approval(self):
        item = self.queue(['readme.txt'])
        self.assertEqual(item[6].get('repair_files'), ['readme.txt'])
        text, folder, row, meta = self.run_one(item)
        self.assertIn('验收与修复', text)
        self.assertIn('+原来的内容', text)
        self.assertNotIn('只读审核下面存档', text)
        self.assertNotEqual(Path(folder), self.project)
        self.assertEqual(self.path.read_text(encoding='utf8'), '已修复')
        self.assertFalse((self.project / 'extra.txt').exists())
        self.assertTrue(meta['repair_changed'])
        self.assertEqual(set(meta['call_authors']), {'claude', 'codex'})
        self.assertEqual(row['kind'], 'build')
        self.assertTrue(self.room.call_queue.empty())
        self.assertTrue(meta['missing_handoff'])
        self.assertTrue(any('不能给自己的改动' in str(d) for k, d in self.events))

    def test_unchanged_can_still_report_verdict(self):
        self.edit = False
        text, folder, row, meta = self.run_one(self.queue(['readme.txt']))
        self.assertTrue(folder)
        self.assertEqual(row['kind'], 'review')
        self.assertFalse(meta.get('repair_changed'))
        self.assertIn('通过', self.room.call_queue.get_nowait()[2])

    def readonly(self, item):
        text, folder, row, meta = self.run_one(item)
        self.assertIsNone(folder)
        self.assertNotIn('验收与修复', text)
        self.assertEqual(row['kind'], 'review')
        self.assertEqual(self.path.read_text(encoding='utf8'), '原来的内容')

    def test_no_scope_no_grant(self):
        self.readonly(self.queue())

    def test_unrelated_scope_no_grant(self):
        self.readonly(self.queue(['extra.txt']))

    def test_shared_checkpoint_no_grant(self):
        self.readonly(self.queue(['readme.txt'], shared=True))

    def test_changed_since_handoff(self):
        item = self.queue(['readme.txt'])
        self.path.write_text('其他人的新版本', encoding='utf8')
        self.room._call_round(*item)
        self.assertFalse(self.calls)
        self.assertFalse(self.room.file_claims)
        self.assertEqual(self.path.read_text(encoding='utf8'), '其他人的新版本')
        self.assertTrue(any('交付文件已变化' in str(d) for k, d in self.events))

    def test_power_off_at_delivery(self):
        item = self.queue(['readme.txt'])
        self.reviewer.max_power = False
        self.readonly(item)

    def test_cannot_escape_or_ask_for_unbounded_write(self):
        self.room._taken({'claude': self.room.busy.setdefault('claude', {'task': '改说明'})})
        self.addCleanup(self.room._free, 'claude')
        for files in ([], None, ['..\\escape.txt'], ['*.py'], ['.memorynet/db']):
            _, action = self.room._read_handoff('claude', '', dry=True, registered={
                '审核': '单独审', '理由': '核对', '做什么': '检查', '可修文件': files})
            self.assertEqual(action.get('reason'), '出错了', files)


class ReviewPower(Base):
    def setUp(self):
        super().setUp()
        self.reviewer = Talking('Claude', reply='已核对。<交给>{"审核结果":"通过"}</交给>')
        self.reviewer.can_read_project = self.reviewer.can_change_files = self.reviewer.can_run_commands = True
        self.reviewer.max_power = False
        self.room = self.make({'claude': self.reviewer, 'codex': Talking('Codex', reply='说明已交付。')})
        self.room._stop_calls()
        self.room.call_stop.clear()
        self.enterContext(patch.object(self.room, '_call_worker_start'))
        self.room.set_power('claude', True)
        self.user = self.room.net.record('user', '请核对说明')
        self.parent = progress.create(self.room.net, 'codex', str(self.project), '交付说明', self.user, kind='build')
        progress.finish(self.room.net, self.parent, '完成')

    def queue(self, **context):
        self.room._take_call('codex', 'claude', '核对说明', context=dict(
            kind='review', handoff=True, parent=self.parent, **context))
        self.room._deliver_calls('codex')
        return self.room.call_queue.get_nowait()

    def check_tools(self, powered):
        options = self.reviewer.offered[-1]
        prompt = str(self.reviewer.prompts[-1])
        self.assertEqual(options.get('project'), str(self.project) if powered else None)
        self.assertEqual(options.get('read'), None if powered else str(self.project))
        self.assertEqual('[本轮权限]' in prompt, powered)
        if powered:
            for restriction in ('只读审核下面存档', '不改文件；', '只读核对', '我不能改用户的文件'):
                self.assertNotIn(restriction, prompt)
            self.assertIn('说明改动', prompt)

    def test_handoff_checks_reviewer_power_at_pickup_and_keeps_review_kind(self):
        self.room.set_power('claude', False)
        item = self.queue()
        self.room.set_power('claude', True)
        self.room._call_round(*item)
        self.check_tools(True)
        row = self.room.net.db.execute('SELECT * FROM executions WHERE parent=?', (self.parent,)).fetchone()
        self.assertEqual(row['kind'], 'review')
        self.assertTrue(json.loads(row['metadata'])['checkpoint']['before'])
        self.assertIn('通过', self.room.call_queue.get_nowait()[2])

    def test_power_off_at_pickup(self):
        item = self.queue()
        self.room.set_power('claude', False)
        self.room._call_round(*item)
        self.check_tools(False)

    def test_chat_review(self):
        self.room.send('@Codex 交付说明。', targets=['codex'])
        self.room.send('@Claude 验收一下')
        self.room._call_round(*self.room.call_queue.get_nowait())
        self.check_tools(True)

    def relay_review(self):
        rid = self.room.relay.create(str(self.project), [{'member': 'codex', 'reviewer': 'claude', 'what': '写说明'}])
        self.room.relay.update(rid, 0, status='完成')
        self.room._call_reviewer({'ticket': ('codex', None), 'relay': (rid, 0), 'execution_id': self.parent})
        self.room._call_round(*self.room.call_queue.get_nowait())
        return rid

    def test_relay_review_can_run_tools_and_advance_without_editing(self):
        rid = self.relay_review()
        self.check_tools(True)
        self.assertEqual(self.room.relay.step(rid, 0)[0]['review'], '通过')

    def test_queued_review_stays_in_original_project(self):
        item = self.queue()
        other = self.root / 'other'
        other.mkdir()
        self.room.set_project(other)
        self.room._call_round(*item)
        self.check_tools(True)
        row = self.room.net.db.execute('SELECT project FROM executions WHERE parent=?', (self.parent,)).fetchone()
        self.assertEqual(row['project'], str(self.project))
        self.assertEqual(self.room.project(), str(other))

    def test_resume_rechecks_power_and_preserves_task_restrictions(self):
        for restricted in (True, False):
            with self.subTest(restricted=restricted):
                self.parent = progress.create(self.room.net, 'codex', str(self.project), '交付说明', self.user)
                progress.metadata(self.room.net, self.parent, checkpoint={'before': 'before'}, reply='作者报告')
                progress.finish(self.room.net, self.parent, '完成')
                self.room.set_power('claude', False)
                with patch.object(self.reviewer, 'send', side_effect=RuntimeError('启动失败')):
                    self.room._call_round(*self.queue(readonly=restricted))
                failed = self.room.net.db.execute('SELECT id FROM executions WHERE parent=?', (self.parent,)).fetchone()
                self.room.set_power('claude', True)
                with patch.object(self.room, '_space_thread') as worker:
                    self.room.resume_execution(failed['id'])
                worker.call_args.args[0]()
                self.check_tools(not restricted)
                self.assertIn('作者报告', self.reviewer.prompts[-1])

    def test_explicit_readonly_survives_maximum_power(self):
        self.room._call_round(*self.queue(readonly=True))
        self.check_tools(False)

    def test_invalid_repair_scope_never_expands_to_whole_project(self):
        self.room._call_round(*self.queue(repair_files=['other.txt']))
        self.check_tools(False)

    def edit_and_approve(self, prompt, cancelled=None, **options):
        (Path(options['project']) / 'readme.txt').write_text('修正', encoding='utf8')
        return '<交给>{"审核结果":"通过"}</交给>'

    def test_relay_edit_cannot_be_approved_by_retrying_with_the_same_reviewer(self):
        with patch.object(self.reviewer, 'send', self.edit_and_approve):
            rid = self.relay_review()
        step, halted = self.room.relay.step(rid, 0)
        self.assertFalse(halted)
        self.assertEqual((step['review'], step['reviewer']), ('待验收', '用户'))
        self.assertFalse(self.room.held_call_cards())
        self.room.answer_user_review(rid, 0, True)
        self.assertEqual(self.room.relay.step(rid, 0)[0]['review'], '通过')

    def test_edit_cannot_pass_own_review(self):
        with patch.object(self.reviewer, 'send', self.edit_and_approve):
            self.room._call_round(*self.queue())
        row = self.room.net.db.execute('SELECT * FROM executions WHERE parent=?', (self.parent,)).fetchone()
        self.assertEqual((row['status'], row['kind']), ('完成', 'build'))
        meta = json.loads(row['metadata'])
        self.assertTrue(meta['repair_changed'])
        self.assertEqual(set(meta['call_authors']), {'claude', 'codex'})
        self.assertEqual(meta['changes']['modified'], ['readme.txt'])
        self.assertTrue(self.room.call_queue.empty())


class ParallelFixture(Base):
    def setUp(self):
        super().setUp()
        self.room = self.make({'codex': self.fake('codex'), 'claude': self.fake('claude')})
        self.stub_checkpoints()
        self.room.set_mode('free')
        self.room.set_all_power(True)
        self.release = threading.Event()
        self.entered = [threading.Event() for _ in range(3)]
        self.calls = {}
        self.results = []
        self.events = []
        self.room.on_event = lambda k, d: self.events.append((k, d))
        self.plan = [{'编号': str(i), '成员': 'codex', '做什么': '制作' + str(i), '文件': [f'{i}.txt']} for i in range(3)]
        self.enterContext(patch.object(self.room, 'converse', side_effect=self.answer))
        self.addCleanup(self.free)

    def free(self):
        self.release.set()
        end = time.monotonic()+15
        while (self.room.assignment_jobs or self.room.space_holds) and time.monotonic()<end:
            time.sleep(.02)
        self.assertFalse(self.room.assignment_jobs)
        self.assertFalse(self.room.space_holds)

    def answer(self, member, prompt, stats, project, **kw):
        entry = self.room._task_entry(member)
        job = entry.get('progress_job')
        if job:
            i = int(job['what'][-1])
            self.calls[i] = (str(prompt), project, entry, job)
            self.entered[i].set()
            while not self.release.wait(.02):
                if entry['cancel'].is_set():
                    raise RuntimeError('已停止')
            if getattr(self, 'fail_one', False) and i == 1:
                raise RuntimeError('单项失败')
            if project:
                path = Path(project) / job['ticket'][1][0]
                path.write_text((path.read_text(encoding='utf8') if path.exists() else '') + str(i), encoding='utf8')
            return f'分路{i}已交付。<交给>{{"成员":"claude","做什么":"不能执行"}}</交给>'
        if '[并行结果]' in prompt:
            self.results.append(str(prompt))
            return '汇总已交付。'
        if '聊一句' in str(prompt):
            return '我还可以聊天。'
        self.source = str(prompt)
        return '分批制作。<分工>' + json.dumps(self.plan, ensure_ascii=False) + '</分工>'

    def begin(self):
        self.main = self.room.send('@Codex 同一标准批量制作。', lane='制作')['codex']
        self.assertTrue(self.entered[0].wait(6), str(self.events)[-1000:])


class ParallelWork(ParallelFixture):
    def test_snapshot_three_writers_chat_stop_and_one_summary(self):
        with patch.object(self.room, '_prepare', wraps=self.room._prepare) as prepare:
            self.begin()
            self.assertTrue(all(e.wait(5) for e in self.entered))
            self.assertEqual(prepare.call_count, 1)
            self.assertEqual({Path(c[1]) for c in self.calls.values()}, {self.project})
            self.assertEqual({tuple(v) for v in self.room.file_claims.values()}, {('0.txt',), ('1.txt',), ('2.txt',)})
            self.assertTrue(all('同一标准批量制作' in c[0] for c in self.calls.values()))
            self.assertTrue(all(c[3].get('fork') for c in self.calls.values()))
            self.assertEqual(len({id(c[3]['fork']['prompt']) for c in self.calls.values()}), 1)
            self.assertEqual(len(self.room._live_tasks('codex')), 3)
            response = self.room.send('@Codex 聊一句', lane='制作')
            self.assertIn('我还可以聊天',response['codex']['text'])
            eid = self.calls[1][2]['execution_id']
            self.room.stop_execution(eid)
            self.room.stop_execution(eid)
            self.assertTrue(self.calls[1][3]['done'].wait(5))
            self.assertEqual(len(self.room.file_claims), 2)
            self.free()
            self.assertEqual(prepare.call_count, 2)
        self.assertEqual(len(self.results),1)
        self.assertIn('制作1（停止）',self.results[0])
        self.assertIn('分路2已交付',self.results[0])
        self.assertNotIn('不能执行',self.results[0])
        self.assertNotIn('聊一句',self.results[0])
        self.assertFalse(self.room.file_claims)
        self.assertFalse((self.project/'1.txt').exists())
        for i in (0,2):
            self.assertEqual((self.project/f'{i}.txt').read_text(encoding='utf8'),str(i))
        self.assertFalse(self.room.busy)

    def test_real_checkpoints_in_place_overlap_and_outside_change(self):
        # Exercise real Git in a temp store. Hold one peer until the other's claim has been released.
        self.plan = self.plan[:2]
        self.enterContext(patch('memorynet.changes.Shadow', side_effect=lambda project: Shadow(project, store=self.root/'history')))
        self.begin()
        self.assertTrue(self.entered[1].wait(10))
        self.assertTrue((self.root/'history'/'HEAD').exists())
        peer = self.calls[1][3]
        self.room.stop_execution(peer['execution_id'])
        self.room.stop_execution(peer['execution_id'])
        self.assertTrue(peer['done'].wait(10))
        (self.project/'extra.txt').write_text('external edit', encoding='utf8')
        self.free()
        rows = self.room.builds_of()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r['mixed'] and not r['undo'] for r in rows))
        for row in rows:
            with self.assertRaisesRegex(RuntimeError, '不能单独退回'):
                self.room.rollback(row['id'])
        self.assertFalse(rows[0]['ok'])
        self.assertIn('extra.txt', self.results[0])
        self.assertIn('制作0（未完成）', self.results[0])
        self.assertTrue(any('认领范围外' in d.get('text', '') for k,d in self.events if k == 'notice'))
        self.assertFalse(self.room.file_claims or self.room.writers)

    def test_no_checkpoint_no_worker_writes(self):
        from types import SimpleNamespace
        self.enterContext(patch('memorynet.changes.Shadow', return_value=SimpleNamespace(available=False)))
        self.plan[2] = {'编号': '2', '成员': 'codex', '做什么': '制作2', '只读': True}
        self.room.send('@Codex 分工。', lane='制作')
        self.assertTrue(self.entered[2].wait(5))
        self.free()
        self.assertEqual(set(self.calls), {2})
        self.assertEqual(self.results[0].count('自动存档不可用'), 2)
        self.assertFalse(self.room.file_claims or self.room.writers)

    def test_read_only_prompt_prefix(self):
        for item in self.plan:
            item.pop('文件')
            item['只读'] = True
        self.begin()
        self.assertTrue(all(e.wait(5) for e in self.entered))
        self.free()
        self.assertTrue(all(not c[1] and c[2].get('project_action') == 'read' for c in self.calls.values()))
        self.assertEqual(len({c[0].partition('[并行任务]')[0] for c in self.calls.values()}),1)
        self.assertEqual(len(self.results),1)

    def test_overlapping_files_remain_serial(self):
        self.plan[1]['文件'] = ['0.txt']
        self.begin()
        self.assertTrue(self.entered[2].wait(5))
        self.assertFalse(self.entered[1].is_set())
        self.free()
        self.assertEqual((self.project/'0.txt').read_text(encoding='utf8'),'01')
        self.assertEqual(len(self.results),1)

    def test_queued_writer_loses_automatic_grant_before_its_file_is_free(self):
        self.plan[1]['文件'] = ['0.txt']
        self.begin()
        self.assertTrue(self.entered[2].wait(5))
        self.assertFalse(self.entered[1].is_set())
        self.room.set_power('codex', False)
        self.free()
        self.assertFalse(self.entered[1].is_set())
        self.assertFalse(self.room.file_claims)
        self.assertEqual((self.project/'0.txt').read_text(encoding='utf8'), '0')
        self.assertEqual(len(self.results), 1)
        self.assertIn('制作1（未完成）', self.results[0])

    def test_only_confirmed_writer_runs_at_limited_power(self):
        self.room.set_power('codex', False)
        self.room.send('@Codex 同一标准批量制作。', lane='制作')
        cards = self.room.build_request_cards()
        self.assertEqual(len(cards), 3)
        self.assertFalse(self.calls)
        for card in cards:
            self.room.answer_build(card['id'], card['files'] == ['1.txt'])
        self.free()
        self.assertEqual(set(self.calls), {1})
        self.assertNotIn('最大权限', self.calls[1][0])
        self.assertEqual((self.project/'1.txt').read_text(encoding='utf8'), '1')
        self.assertEqual(len(self.results), 1)

    def test_one_failure_does_not_lose_the_rest(self):
        self.fail_one = True
        self.begin()
        self.free()
        self.assertEqual(len(self.results), 1)
        self.assertIn('制作1（未完成）', self.results[0])
        self.assertIn('单项失败', self.results[0])
        self.assertIn('分路2已交付', self.results[0])
        self.assertFalse(self.room.file_claims)

    def test_stop_whole_batch_does_not_wake_member_again(self):
        self.begin()
        self.assertTrue(all(e.wait(5) for e in self.entered))
        self.room.stop_round('codex')
        self.free()
        self.assertFalse(self.room.file_claims)
        self.assertFalse(self.results)
        self.assertFalse(self.room.busy)
