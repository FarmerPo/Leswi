"""Manage real pending jobs from the foreground tool; no live provider or user workspace."""
import json
from unittest.mock import patch

from memorynet import memory_tools, progress
from tests.test_build import Base


class Pending(Base):
    def setUp(self):
        super().setUp()
        self.room = room = self.make({m: self.fake(m) for m in ('codex', 'claude')})
        self.stub_checkpoints()
        room.set_mode('free')
        room.set_all_power(True)
        room._stop_calls()
        room.call_stop.clear()
        self.enterContext(patch.object(room, '_call_worker_start'))
        self.origin = room.net.record('user', '按样品制作', lane='制作')
        self.commands = None
        self.prompts = []
        self.enterContext(patch.object(room, 'converse', side_effect=self.answer))
        self.addCleanup(room.stop_round)

    def answer(self, member, prompt, stats, project, **kw):
        if self.commands is not None:
            self.foreground = prompt
            tools = memory_tools.MemoryTools(self.room, member, stats)
            self.result = [tools.run('manage_work', args) for args in self.commands]
            return '调整已记录。'
        self.prompts.append((prompt, self.room._task_entry(member)))
        return '核对结束。<交给>{"审核结果":"通过"}</交给>'

    def control(self, *commands, lane='制作', who='codex'):
        self.commands = commands
        self.result = None
        try:
            reply = self.room.send('@' + self.room.label(who) + ' 已确认调整。', lane=lane)
            self.assertIsNotNone(self.result, str(reply)[:500])
            return self.result
        finally:
            self.commands = None

    def offer(self, readonly=True, scoped=True):
        item = {'成员': 'codex', '编号': '甲', '接力': True, '验收人': 'claude', '做什么': '旧要求'}
        if readonly:
            item['只读'] = True
        elif scoped:
            item['文件'] = ['readme.txt']
        with patch.object(self.room, '_space_thread') as thread:
            self.room._offer_assignments([item], ['codex', 'claude'], '原话', self.origin, confirmed=True)
        self.assertEqual(thread.call_count, 1)
        self.target, *self.args = thread.call_args.args
        job = self.room.assignment_jobs[0]
        return job, 'leg:' + self.room._work_id(job)

    @staticmethod
    def edit(key, what='新要求'):
        return dict(ids=[key], action='edit', what=what)

    def test_relay_versions_journal_and_actual_start(self):
        job, key = self.offer()
        room = self.room
        self.assertNotIn(key, self.control({}, lane='别处')[0])
        self.assertNotIn(key, self.control({}, who='claude')[0])
        listing, ok, stale = self.control({}, self.edit(key), self.edit(key))
        self.assertIn(key, listing)
        self.assertIn('接力、交接或待审1项', self.foreground.tail)
        self.assertNotIn(key, self.foreground.base)
        self.assertIn('已替换', ok)
        self.assertIn('错误', stale)
        current = 'leg:' + room._work_id(job)
        self.assertIn('已替换', self.control(self.edit(current, '最终要求'))[0])
        step, halted = room.relay.step(*job['relay'])
        self.assertFalse(halted)
        self.assertEqual((step['what'], step['instruction'], step['reviewer']), ('最终要求', '最终要求', 'claude'))
        self.assertEqual(progress.get(room.net, job['execution_id'])['task'], '最终要求')
        def run(text, *a, **kw):
            self.assertIn('最终要求', text)
            self.assertNotIn('旧要求', text)
            self.assertNotIn('新要求', text)
            self.assertEqual(room.relay.step(*job['relay'])[0]['status'], '进行中')
            self.assertFalse(room._pending_work('codex', {'lane': '制作'}))
            job['ok'] = True
        with patch.object(room, '_round', side_effect=run) as called, patch.object(room, '_call_reviewer'):
            self.target(*self.args)
            called.assert_called_once()

    def test_changed_relay_cannot_reuse_old_grant(self):
        job, key = self.offer(False)
        self.assertIn('已替换', self.control(self.edit(key))[0])
        self.room.set_all_power(False)
        with patch.object(self.room, '_round') as called:
            self.target(*self.args)
            called.assert_not_called()
        self.assertTrue(self.room.relay.step(*job['relay'])[1])
        self.assertFalse(self.room.claim_queue)

    def test_whole_project_write_cannot_be_repurposed(self):
        job, key = self.offer(False, False)
        self.assertIn('错误', self.control(self.edit(key))[0])
        self.assertEqual(job['what'], '旧要求')
        self.room._finish_assignment(job)

    def queue(self, review=False):
        room = self.room
        parent = progress.create(room.net, 'claude', room.project(), '交付', self.origin, kind='chat')
        ctx = dict(parent=parent, lane='制作', authors=['claude'], task='旧交代', handoff=True)
        if review:
            ctx.update(kind='review', pinned=True)
        with patch.object(room, '_review_diff', return_value='原始差异证据'):
            self.assertTrue(room._take_call('claude', 'codex', '原交付\n\n旧交代', context=ctx))
        room._deliver_calls('claude')
        card = room.handoff_state()['queued_handoffs'][0]
        return 'call:' + card['id'] + ':0'

    def test_handoff_preserves_delivery_and_rejects_stale_or_dequeued(self):
        key = self.queue()
        self.assertIn(key, self.control({}, who='claude')[0])
        self.assertNotIn(key, self.control({}, lane='别处')[0])
        show, ok, stale = self.control({}, self.edit(key), self.edit(key))
        self.assertIn(key, show)
        self.assertIn('已替换', ok)
        self.assertIn('错误', stale)
        self.assertEqual(self.room.handoff_state()['queued_handoffs'][0]['task'], '新要求')
        item = self.room.call_queue.get_nowait()
        self.assertEqual(item[2], '原交付\n\n新要求')
        self.assertIn('错误', self.control(self.edit(key[:-1] + '1'))[0])
        self.room._call_round(*item)
        self.assertIn('原交付\n\n新要求', self.prompts[0][0])
        self.assertNotIn('旧交代', self.prompts[0][0])

    def test_review_replaces_focus_not_evidence_or_reviewer(self):
        key = self.queue(True)
        ctx = self.room.call_queue.queue[0][6]
        ctx.update(repair_files=['readme.txt'], repair_checkpoint={'before': 'a'})
        listing, bad, ok = self.control({}, dict(self.edit(key), files=['more']), self.edit(key, '第一版重点'))
        self.assertIn('待验收', listing)
        self.assertIn('错误', bad)
        self.assertIn('只读', ok)
        self.assertIn('只读', self.control(self.edit(key[:-1] + '1', '核对账本'))[0])
        item = self.room.call_queue.get_nowait()
        self.assertEqual(item[1], 'codex')
        self.assertNotIn('repair_files', item[6])
        self.assertEqual(item[6]['authors'], ['claude'])
        self.room._call_round(*item)
        prompt, entry = self.prompts[0]
        for term in ['原交付', '核对账本', '原始差异证据', '审核结果']:
            self.assertIn(term, prompt)
        self.assertNotIn('第一版重点', prompt)
        self.assertNotIn('旧交代', prompt)
        self.assertTrue(entry['call_readonly'])

    def test_relay_review_keeps_automatic_instructions_and_rejects_old_round(self):
        job, _ = self.offer()
        room = self.room
        rid, index = job['relay']
        job.update(ok=True, output={'交付': '真实交付证据'})
        room._finish_assignment(job)
        if room.call_queue.empty():
            room._call_reviewer(job)
        item = room.call_queue.queue[0]
        key = 'call:' + item[6]['id'] + ':0'
        self.assertIn('只读', self.control(self.edit(key, '检查结构'))[0])
        edited = room.call_queue.queue[0]
        self.assertEqual(edited[2], item[2])
        self.assertIn('真实交付证据', edited[2])
        self.assertEqual(edited[6]['relay'], (rid, index))
        self.assertEqual(edited[6]['review_focus'], '检查结构')
        room.relay.update(rid, index, rework=1)
        self.assertIn('错误', self.control(self.edit(key[:-1] + '1'))[0])
        room.call_queue.get_nowait()

    def test_relay_card_does_not_turn_readonly_into_whole_project(self):
        item = {'成员': 'codex', '接力': True, '验收人': 'claude', '只读': True, '做什么': '看说明'}
        self.room._offer_assignments([item], ['codex', 'claude'], '核对说明', self.origin)
        card = next(iter(self.room.build_requests.values()))
        self.assertIn('只读', card['what'])
        self.assertNotIn('整个项目', card['what'])
        with patch.object(self.room, '_space_thread'):
            self.room.answer_build(card['id'], True)
        job = self.room.assignment_jobs[0]
        self.assertTrue(job['readonly'])
        self.assertFalse(self.room.claim_queue)
        self.room._finish_assignment(job)

    def test_wrong_project_and_non_assignment_are_not_exposed(self):
        key = self.queue()
        ctx = self.room.call_queue.queue[0][6]
        ctx['project'] = str(self.root / 'elsewhere')
        self.assertNotIn(key, self.control({})[0])
        ctx.pop('project')
        ctx['returned'] = True
        self.assertNotIn(key, self.control({})[0])
        self.room.call_queue.get_nowait()
