"""F stage 1: explicit sequential handoffs and stop cards; fake members, temporary data only."""
import json
import threading
import time
from unittest.mock import patch

import unittest
from tests import test_calls as fixtures
from tests.test_calls import Talking, handoff
from memorynet import progress, worklog


class ReviewQueueTests(unittest.TestCase):
    make = fixtures.AtTests.make

    def test_repeated_completion_queues_and_runs_one_handoff(self):
        chat, _ = self.chat()
        entry = chat.busy['codex'] = {'task': '修协作'}
        chat._taken({'codex': entry})
        with patch.object(chat, '_call_worker_start'):
            chat._take_call('codex', 'claude', '复核')
            chat._take_call('codex', 'gpt', '同一轮重复的回调')
            chat._deliver_calls('codex')
        self.assertEqual(chat.call_queue.qsize(), 1)
        item = chat.call_queue.get_nowait()
        chat._call_round(*item)
        chat._call_round(*item)
        self.assertEqual(len(chat.members['claude'].prompts), 1)
        self.assertFalse(chat.members['gpt'].prompts)

    def test_handoff_includes_the_delivered_files_number(self):
        chat, _ = self.chat()
        result = chat._finish('codex', {'reply': '文档已附上。' + handoff('读文档', 'claude'),
                                      'delivery_files': [('结论.md', b'# synthetic')]}, None)
        with patch.object(chat, '_call_worker_start'):
            chat._wind_down('codex', '写文档', result, 0)
        item = chat.call_queue.get_nowait()
        self.assertIn(f'附件{result["id"]}-1 结论.md', item[2])
        chat._call_round(*item)
        self.assertIn(f'附件{result["id"]}-1 · 结论.md ·', chat.members['claude'].prompts[0])

    def chat(self):
        chat, events = self.make({m: Talking(m, reply='@用户 已看完，结论见报告。')
                                 for m in ('codex', 'claude', 'gpt', 'deepseek')})
        chat._stop_calls()
        chat.call_stop.clear()
        while not chat.call_queue.empty():
            chat.call_queue.get_nowait()
        return chat, events

    def test_3562_available_candidate_receives_review_instead_of_busy_claude(self):
        chat, events = self.chat()
        chat.busy['claude'] = {'task': '正在忙'}
        text = '<交给>' + json.dumps({'成员': ['codex', 'claude', 'deepseek'], '做什么': '复审测试提速',
                                      '审核': '单独审', '理由': '修改了测试的进程收尾'}, ensure_ascii=False) + '</交给>'
        shown, action = chat._read_handoff('codex', text)
        self.assertNotIn('reason', action)
        with patch.object(chat, '_call_worker_start'):
            chat._call_at('codex', shown, action)
            chat._deliver_calls('codex')
        item = chat.call_queue.get_nowait()
        chat._call_round(*item)
        self.assertEqual(len(chat.members['deepseek'].prompts), 1)
        self.assertFalse(chat.members['claude'].prompts)
        self.assertFalse(chat.members['codex'].prompts)

    def test_3569_prose_handoff_after_observed_edit_leaves_missing_card(self):
        chat, _ = self.chat()
        entry = chat.busy['gpt'] = {'task': '测试提速'}
        chat._taken({'gpt': entry})
        progress.record(chat.net, entry['execution_id'], '动手改', '正在改：test_release.py')  # her own edit
        chat._wind_down('gpt', '测试提速', {'text': '交 Codex 复审。',
                        'build': {'changes': {'modified': ['tests/test_release.py']}}}, 0)
        cards = chat.progress_state().get('missing_handoffs', [])
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]['member'], 'gpt')
        self.assertFalse(any(chat.pending_calls.values()))

    def test_user_closes_a_missing_handoff_card_without_dispatching(self):
        # User 2026-11-14: the card had only 交给她 and could not be put away.
        chat, _ = self.chat()
        entry = chat.busy['gpt'] = {'task': '测试提速'}
        chat._taken({'gpt': entry})
        progress.record(chat.net, entry['execution_id'], '动手改', '正在改：test_release.py')
        chat._wind_down('gpt', '测试提速', {'text': '改好了。',
                        'build': {'changes': {'modified': ['tests/test_release.py']}}}, 0)
        card = chat.progress_state()['missing_handoffs'][0]
        self.assertEqual(chat.dismiss_missing_handoff(card['id']), {'ok': True})
        self.assertEqual(chat.progress_state()['missing_handoffs'], [])
        self.assertTrue(json.loads(progress.get(chat.net, card['id'])['metadata'])['handoff_dismissed'])
        self.assertTrue(chat.call_queue.empty())
        with self.assertRaises(ValueError):
            chat.dismiss_missing_handoff(card['id'])

    def test_another_members_edits_in_a_chat_round_leave_no_card(self):
        # Found 2026-11-14: Claude only chatted while GPT edited release_background.py; the checkpoint diff gave
        # Claude GPT's change and a "没有交给任何人" card. She never edited, someone else wrote meanwhile.
        chat, _ = self.chat()
        entry = chat.busy['claude'] = {'task': '聊提示词'}
        chat._taken({'claude': entry})
        others = {'changes': {'modified': ['memorynet/release_background.py']}, 'shared': ['gpt']}
        chat._wind_down('claude', '聊提示词', {'text': '我赞成这个方向。', 'build': others}, 0)
        self.assertEqual(chat.progress_state()['missing_handoffs'], [])
        # The same changes are hers once her own record shows an edit, even with someone else writing too.
        entry = chat.busy['gpt'] = {'task': '修后台'}
        chat._taken({'gpt': entry})
        progress.record(chat.net, entry['execution_id'], '动手改', '正在改：release_background.py')
        chat._wind_down('gpt', '修后台', {'text': '改好了。', 'build': dict(others, shared=['claude'])}, 0)
        self.assertEqual([c['member'] for c in chat.progress_state()['missing_handoffs']], ['gpt'])

    def test_3564_3580_3587_review_without_handoff_even_at_tool_limit_leaves_card(self):
        chat, _ = self.chat()
        entry = chat.busy['deepseek'] = {'task': '复审进程票', 'progress_kind': 'review'}
        chat._taken({'deepseek': entry})
        chat._wind_down('deepseek', '复审进程票', {'text': '工具已用满，交 Codex 复审。'}, 0)
        cards = chat.progress_state().get('missing_handoffs', [])
        self.assertEqual(len(cards), 1)
        self.assertIn('没有交给任何人', cards[0]['text'])

    def enqueue(self, chat, target, task='复审', **context):
        with patch.object(chat, '_call_worker_start'):
            chat._take_call('codex', target, task, context=context)
            chat._deliver_calls('codex')

    def test_review_without_named_member_uses_any_idle_non_author(self):
        chat, _ = self.chat()
        chat.busy['claude'] = {'task': '正在忙'}
        text = '<交给>{"做什么":"单独审本次改动","审核":"单独审","理由":"改交接调度"}</交给>'
        shown, action = chat._read_handoff('codex', text)
        self.assertNotIn('reason', action)
        with patch.object(chat, '_call_worker_start'):
            self.assertTrue(chat._call_at('codex', shown, action))
            chat._deliver_calls('codex')
        chat._call_round(*chat.call_queue.get_nowait())
        self.assertTrue(chat.members['gpt'].prompts)
        self.assertFalse(chat.members['claude'].prompts)
        self.assertFalse(chat.members['codex'].prompts)

    def test_named_busy_reviewer_falls_back_but_idle_preference_wins(self):
        for busy, expected in ((False, 'deepseek'), (True, 'claude')):
            with self.subTest(busy=busy):
                chat, _ = self.chat()
                if busy:
                    chat.busy['deepseek'] = {'task': '正在忙'}
                self.enqueue(chat, 'deepseek', kind='review')
                item = chat.call_queue.get_nowait()
                chat._call_round(*item[:6], dict(item[6], queued=True))
                self.assertEqual([m for m in chat.members if chat.members[m].prompts], [expected])

    def test_review_search_uses_task_summary_and_delivers_diff_separately(self):
        chat, _ = self.chat()
        summary = '复审交接调度'
        report = '作者的完整报告\n' * 100
        diff = '[本轮改动对比]\n' + '+changed_line\n' * 1000
        text = report + '<交给>{"成员":"claude","做什么":"' + summary + '","审核":"单独审","理由":"改交接调度"}</交给>'
        with patch.object(chat, '_review_diff', return_value=diff), patch.object(chat, '_call_worker_start'):
            chat._call_at('codex', text)
            chat._deliver_calls('codex')
        item = chat.call_queue.get_nowait()
        self.assertNotIn(diff, item[2])
        self.assertEqual(item[6]['review_diff'], diff)
        with patch.object(chat, '_prepare', wraps=chat._prepare) as prepare:
            chat._call_round(*item)
        prepare.assert_called_once_with(summary, ['claude'], 0, quiet=True, isolated=True)
        prompt = chat.members['claude'].prompts[0]
        self.assertIn(report.strip(), prompt)
        self.assertEqual(prompt.count(diff), 1)

    def test_large_shared_diff_keeps_small_changes_and_offers_the_complete_frozen_patch(self):
        from pathlib import Path
        chat, events = self.chat()
        diff = ('[本轮改动对比]\n只读审核下面存档；不改文件；\n改动前：甲\n改动后：乙\n'
                'diff --git a/app.py b/app.py\n+first_change\n'
                'diff --git a/pack.log b/pack.log\n' + '+large_record\n' * 180000
                + 'diff --git a/test.py b/test.py\n+last_change\n')
        seen = []

        def review(prompt, cancelled=None, **options):
            path = next((Path(line.split(' · ')[-1]) for line in prompt.splitlines() if line.endswith('review.diff')), None)
            seen.append((str(prompt), path, path and path.read_bytes() == diff.encode('utf-8')))
            return '@用户 已核对。'

        with patch.object(chat, '_review_diff', return_value=diff), patch.object(chat.members['claude'], 'send', review):
            self.enqueue(chat, 'claude', kind='review')
            chat._call_round(*chat.call_queue.get_nowait())
        self.assertEqual(len(seen), 1, str(events)[-600:])
        prompt, path, complete = seen[0]
        self.assertLess(len(prompt), 150000)
        for snippet in ('改动前：甲', '改动后：乙', 'first_change', 'last_change', 'pack.log'):
            self.assertIn(snippet, prompt)
        self.assertNotIn('large_record', prompt)
        self.assertTrue(complete)
        self.assertFalse(path.exists())

    def test_readonly_codex_gate_allows_only_the_current_review_diff(self):
        from pathlib import Path
        from memorynet.attachments import REVIEW_INLINE
        from memorynet.changes import ProjectGate
        from memorynet.codex_guard import project_read

        chat, _ = self.chat()
        project = chat.net.folder / 'project'
        project.mkdir()
        chat.set_project(project)
        diff = '改动' * REVIEW_INLINE

        def review(member, prompt, stats, project, show, files):
            gate = stats['project_gate']
            self.assertIn('本轮只读', gate.authorize())
            path = next(Path(line.split(' · ')[-1]) for line in prompt.splitlines() if line.endswith('review.diff'))
            read = f"Get-Content -LiteralPath '{path}' -Encoding UTF8"
            self.assertTrue(project_read(read, gate.project, attachments=gate.attachment_paths))
            self.assertFalse(project_read(read.replace('review.diff', 'other.diff'), gate.project, attachments=gate.attachment_paths))
            self.assertEqual(path.read_bytes(), diff.encode('utf-8'))
            return path

        with chat._task_scope({'codex': {'progress_kind': 'review', 'review_diff': diff}}):
            gate = ProjectGate(chat, 'codex', '验收')
            with patch.object(chat, '_converse', side_effect=review):
                path = chat.converse('codex', '验收', {'project_gate': gate, 'readonly_round': True})
        self.assertFalse(path.exists())

    def test_large_batch_of_new_files_does_not_displace_edits_or_starting_note(self):
        from memorynet.attachments import REVIEW_INLINE, review_text
        additions = ''.join(f'diff --git a/{i} b/{i}\nnew file mode 100644\n+{"x" * 2000}\n' for i in range(200))
        code = 'diff --git a/src.py b/src.py\n-previous\n+' + '修改' * 5000 + '\n'
        note = 'diff --git a/起点/任务.md b/起点/任务.md\nnew file mode 100644\n+' + '记录' * 2000 + '\n'
        excerpt = review_text('[本轮改动对比]\n' + additions + code + note)
        self.assertLessEqual(len(excerpt), REVIEW_INLINE)
        self.assertIn(code, excerpt)
        self.assertIn(note, excerpt)
        self.assertIn('review.diff', excerpt)

    def test_review_preparation_failure_still_has_a_retryable_record(self):
        chat, _ = self.chat()
        self.enqueue(chat, 'claude', kind='review')
        with patch.object(chat, '_prepare', side_effect=RuntimeError('验收准备失败')):
            chat._call_round(*chat.call_queue.get_nowait())
        row = chat.net.db.execute("SELECT * FROM executions WHERE member='claude' ORDER BY started DESC LIMIT 1").fetchone()
        self.assertEqual(row['status'], '失败')
        self.assertIn('验收准备失败', json.loads(row['metadata'])['error'])
        self.assertEqual(chat.handoff_state()['missing_handoffs'], [])

    def test_failed_review_has_only_failure_and_retries_with_authors_evidence(self):
        chat, events = self.chat()
        project = chat.net.folder / 'project'
        project.mkdir()
        chat.set_project(project)
        user = chat.net.record('user', '请交给 Claude 验收')
        parent = progress.create(chat.net, 'codex', str(project), '改项目', user, kind='build')
        progress.metadata(chat.net, parent, checkpoint={'before': 'first', 'after': 'last', 'git': True},
                          reply='原交付报告', call_authors=['codex'])
        progress.finish(chat.net, parent, '完成')
        diff = '[本轮改动对比]\n+frozen_change'
        with patch.object(chat, '_review_diff', return_value=diff) as compare:
            self.enqueue(chat, 'claude', kind='review', parent=parent, handoff=True)
            with patch.object(chat.members['claude'], 'send', side_effect=RuntimeError('启动失败')):
                chat._call_round(*chat.call_queue.get_nowait())
            row = chat.net.db.execute('SELECT * FROM executions WHERE parent=?', (parent,)).fetchone()
            self.assertEqual(row['status'], '失败', events)
            self.assertIn('启动失败', json.loads(row['metadata'])['error'])
            self.assertEqual(chat.handoff_state()['missing_handoffs'], [])
            with patch.object(chat, '_space_thread') as worker:
                chat.resume_execution(row['id'])
            with patch.object(chat, '_prepare', wraps=chat._prepare) as prepare:
                worker.call_args.args[0]()
            self.assertNotIn(diff, prepare.call_args.args[0])
            self.assertEqual(compare.call_count, 2)
            self.assertEqual(compare.call_args.args[0]['id'], parent)
        prompt = chat.members['claude'].prompts[-1]
        self.assertIn('原交付报告', prompt)
        self.assertIn(diff, prompt)
        self.assertEqual(chat.handoff_state()['missing_handoffs'], [])

    def test_review_diff_is_frozen_from_execution_checkpoints(self):
        import pathlib
        import tempfile
        from memorynet.checkpoint import Shadow
        chat, _ = self.chat()
        project = chat.net.folder / 'project'
        project.mkdir()
        with tempfile.TemporaryDirectory(prefix='leswi-review-diff-') as folder:
            shadow = Shadow(project, store=pathlib.Path(folder) / 'git')
            if not shadow.available:
                self.skipTest('没有 git，无法验证存档对比')
            file = project / 'example.py'
            file.write_text('old_line\n', encoding='utf-8')
            removed = project / 'removed.txt'
            removed.write_text('removed_line\n', encoding='utf-8')
            before = shadow.snapshot('before')
            file.write_text('new_line\n', encoding='utf-8')
            removed.unlink()
            (project / 'added.txt').write_text('新增内容\n', encoding='utf-8')
            after = shadow.snapshot('after')
            eid = progress.create(chat.net, 'codex', str(project), '改文件')
            progress.metadata(chat.net, eid, checkpoint={'before': before, 'after': after, 'git': True, 'shared': ['gpt']})
            file.write_text('later_unrelated_line\n', encoding='utf-8')
            with patch('memorynet.changes.Shadow', return_value=shadow):
                self.enqueue(chat, 'claude', kind='review', parent=eid)
            item = chat.call_queue.get_nowait()
            diff = item[6]['review_diff']
            self.assertIn('@@ -1 +1 @@', diff)
            self.assertIn('-old_line', diff)
            self.assertIn('+new_line', diff)
            self.assertIn('+新增内容', diff)
            self.assertIn('-removed_line', diff)
            self.assertIn('同一时段', diff)
            self.assertNotIn('later_unrelated_line', diff)
            chat._call_round(*item)
            self.assertIn('+new_line', chat.members['claude'].prompts[0])

    def test_review_receives_source_record_and_screenshot_references_up_front(self):
        chat, _ = self.chat()
        journal = worklog.Journal(chat.net, 'codex', str(chat.net.folder), 1)
        step = journal.append('截图', {'来源': '浏览器验证'}, image=b'fake screenshot')
        journal.finish('验收证据在这里。')
        eid = progress.create(chat.net, 'codex', str(chat.net.folder), '验证面板')
        progress.update(chat.net, eid, chapter=journal.id)
        self.enqueue(chat, 'claude', '只读验收面板', kind='review', parent=eid)
        chat._call_round(*chat.call_queue.get_nowait())
        prompt = chat.members['claude'].prompts[0]
        self.assertIn(f'工{journal.id}:结束（结论和宿主核对）', prompt)
        self.assertIn(f'工图{journal.id}-{step}', prompt)

    def test_readonly_relay_review_uses_text_delivery_without_looking_up_work_records(self):
        for readonly, delivery, pictures, direct in ((True, '2 + 3 = 5', [], True),
                                                     (True, ' ', [], False),
                                                     (True, '见截图', ['画廊1'], False),
                                                     (False, '已修改 a.py', [], False)):
            with self.subTest(readonly=readonly, delivery=delivery, pictures=pictures):
                chat, _ = self.chat()
                project = str(chat.net.folder)
                rid = chat.relay.create(project, [{'member': 'codex', 'reviewer': 'claude', 'what': '核对算式'}])
                chat.relay.update(rid, 0, status='完成')
                journal = worklog.Journal(chat.net, 'codex', project, 1)
                journal.finish(delivery)
                eid = progress.create(chat.net, 'codex', project, '核对算式')
                progress.update(chat.net, eid, chapter=journal.id)
                with patch.object(chat, '_call_worker_start'):
                    chat._call_reviewer({'ticket': ('codex', None), 'relay': (rid, 0), 'execution_id': eid,
                                         'team': True, 'readonly': readonly, 'project': project,
                                         'output': {'交付': delivery, '图片': pictures}})
                chat._call_round(*chat.call_queue.get_nowait())
                prompt = chat.members['claude'].prompts[0]
                self.assertIn('审核结果', prompt)
                if direct:
                    self.assertIn('直接核对下面的本轮交付', prompt)
                    self.assertIn('[本项交付]\n2 + 3 = 5', prompt)
                    for hint in ('本轮改动对比', '缺少完整存档', f'工{journal.id}:结束'):
                        self.assertNotIn(hint, prompt)
                else:
                    self.assertIn('缺少完整存档', prompt)
                    self.assertIn(f'工{journal.id}:结束', prompt)

    def test_relay_review_gets_the_process_line_the_leg_could_not_write_into_its_note(self):
        """A leg whose files left out 起点/… hands its 过程 line in the relay result; the reviewer reads it (Codex 2026-12-08)."""
        chat, _ = self.chat()
        project = str(chat.net.folder)
        rid = chat.relay.create(project, [{'member': 'codex', 'reviewer': 'claude', 'what': '改像素车'}])
        chat.relay.update(rid, 0, status='完成')
        line = '12-08 Codex 车轮改圆；成品 画廊9'
        with patch.object(chat, '_call_worker_start'):
            chat._call_reviewer({'ticket': ('codex', None), 'relay': (rid, 0), 'team': True, 'project': project,
                                 'output': {'图片': [], '文件': ['car.png'], '过程': line}})
        chat._call_round(*chat.call_queue.get_nowait())
        self.assertIn('[本棒过程]\n' + line, chat.members['claude'].prompts[0])

    def test_review_without_checkpoints_reports_missing_evidence(self):
        chat, _ = self.chat()
        chat.busy.update({m: {'task': '正在忙'} for m in ('claude', 'gpt', 'deepseek')})
        self.enqueue(chat, 'claude', kind='review')
        card = chat.handoff_state()['queued_handoffs'][0]
        self.assertEqual(card['task'], '复审')
        self.assertEqual(card['candidates'], ['claude', 'gpt', 'deepseek'])
        self.assertNotIn('codex', card['candidates'])
        self.assertIn('无法生成本轮逐行对比', chat.call_queue.queue[0][6]['review_diff'])
        chat.cancel_handoff(card['id'])
        self.assertTrue(chat.call_queue.empty())

    def test_924_923_reviews_keep_author_execution(self):
        # Both real reviews were attached to a later catch-up's identical checkpoints (catch-up removed 2026-11-22).
        for member, other, files in (
                ('claude', 'gpt', ['memorynet/progress_control.py', 'memorynet/connectors.py']),
                ('gpt', 'claude', ['memorynet/release.py', 'memorynet/testproof.py'])):
            with self.subTest(member=member):
                chat, _ = self.chat()
                project = str(chat.net.folder / 'project')
                author = progress.create(chat.net, member, project, '改动')
                progress.metadata(chat.net, author, checkpoint={'before': 'before', 'after': 'after',
                                  'git': True, 'shared': [other]})
                chat.busy[member] = {'execution_id': author}
                text = '<交给>{"做什么":"审核本轮修改","审核":"单独审","理由":"修改成员运行"}</交给>'
                with patch.object(chat, '_free'), patch.object(chat, '_call_worker_start'), \
                        patch('memorynet.changes.Shadow') as shadow:
                    shadow.return_value.patch.return_value = '\n'.join('+++ b/' + name for name in files)
                    chat._wind_down(member, '改动', {'text': text, 'execution_id': author}, 0)
                context = chat.call_queue.get_nowait()[6]
                self.assertEqual(context['parent'], author)
                self.assertIn('改动前：before', context['review_diff'])
                self.assertIn('同一时段', context['review_diff'])
                for name in files:
                    self.assertIn(name, context['review_diff'])
                shadow.return_value.patch.assert_called_once_with('before', 'after')

    def test_legacy_stage_metadata_no_longer_creates_batch_or_blocks_publish(self):
        chat, _ = self.chat()
        project = str(chat.net.folder / 'project')
        eid = progress.create(chat.net, 'codex', project, '旧记录')
        progress.metadata(chat.net, eid, review_tier='阶段末一起看', review_status='待集中审核', publish_pending=True)
        self.assertNotIn('batch_reviews', chat.handoff_state())
        with patch('memorynet.changes.release.unfinished', return_value=[]), \
                patch('memorynet.changes.release.unreleased', return_value=[{'source': project, 'member': 'codex'}]), \
                patch.object(chat, 'start_release') as publish:
            chat.publish_held()
            publish.assert_called_once()

    def test_all_busy_keep_order_and_cancellation_prevents_delivery(self):
        chat, _ = self.chat()
        chat.busy.update({m: {'task': '正忙'} for m in ('claude', 'gpt')})
        self.enqueue(chat, ['claude', 'gpt'], '第一项')
        self.enqueue(chat, ['claude', 'gpt'], '第二项')
        cards = chat.handoff_state()['queued_handoffs']
        self.assertEqual([c['position'] for c in cards], [1, 2])
        self.assertEqual(cards[0]['candidates'], ['claude', 'gpt'])
        chat.cancel_handoff(cards[0]['id'])
        self.assertEqual([c['task'] for c in chat.handoff_state()['queued_handoffs']], ['第二项'])
        with self.assertRaises(ValueError):
            chat.cancel_handoff(cards[0]['id'])
        chat.busy.pop('gpt')
        chat._call_round(*chat.call_queue.get_nowait())
        self.assertIn('第二项', chat.members['gpt'].prompts[0])
        self.assertNotIn('第一项', chat.members['gpt'].prompts[0])

    def test_waiting_notice_says_what_the_busy_member_is_on(self):
        # User 2026-11-19: the sender and the user see what she is doing now, to tell a duplicate; it never blocks.
        chat, events = self.chat()
        chat.busy['claude'] = {'task': '看图层加\n右上角关闭按钮' + '很长' * 40}
        self.enqueue(chat, 'claude', '看图关闭')
        item = chat.call_queue.get_nowait()
        with chat.busy_lock:
            chat._call_waiting(item[0], item[1], item[6])
        notes = [d['text'] for k, d in events if k == 'notice']
        self.assertTrue(any('正在做：看图层加 右上角关闭按钮' in n and n.endswith('…') for n in notes), notes)
        chat.busy.clear()
        chat.call_queue.put(item)
        self.assertEqual(chat.handoff_state()['queued_handoffs'][0]['task'], '看图关闭')

    def test_worker_skips_busy_front_without_reordering_waiters(self):
        chat, _ = self.chat()
        chat.busy['claude'] = {'task': '正忙'}
        self.enqueue(chat, 'claude', '第一项')
        self.enqueue(chat, 'claude', '第二项')
        self.enqueue(chat, 'gpt', '第三项')
        done = threading.Event()
        def called(sender, target, what, *rest):
            self.assertEqual((target, what), ('gpt', '第三项'))
            done.set()
            chat.call_stop.set()
        with patch.object(chat, '_call_round', side_effect=called):
            chat._call_worker_start()
            self.assertTrue(done.wait(4))
            chat.call_worker.join(4)
        self.assertEqual([c['task'] for c in chat.handoff_state()['queued_handoffs']], ['第一项', '第二项'])

    def test_idle_reviewer_starts_while_another_called_member_is_working(self):
        chat, _ = self.chat()
        long_started, reviewed, finish = threading.Event(), threading.Event(), threading.Event()

        def long_answer(*args, **kwargs):
            long_started.set()
            finish.wait(5)
            return '@用户 长任务结束。'

        def review_answer(*args, **kwargs):
            reviewed.set()
            return '@用户 已验收。'

        with patch.object(chat.members['claude'], 'send', side_effect=long_answer), \
                patch.object(chat.members['gpt'], 'send', side_effect=review_answer):
            self.enqueue(chat, 'claude', '长任务')
            chat._call_worker_start()
            try:
                self.assertTrue(long_started.wait(3))
                chat._take_call('codex', 'gpt', '独立验收')
                chat._deliver_calls('codex')
                self.assertTrue(reviewed.wait(2), 'GPT must start before Claude finishes')
            finally:
                finish.set()
                chat._stop_calls()

    def test_marking_the_same_queued_handoff_handled_prevents_a_model_call(self):
        chat, _ = self.chat()
        from memorynet.web_progress import act

        entry = chat.busy['codex'] = {'task': '发出交接'}
        chat._taken({'codex': entry})
        self.enqueue(chat, 'claude', '补核旧账')
        card, = chat.handoff_state()['queued_handoffs']
        item = chat.call_queue.get_nowait()
        chat.call_queue.put(item)

        self.assertEqual(act(chat, 'progress_call_cancel', {'id': card['id'], 'handled': True}), {'ok': True})
        self.assertEqual(chat._call_receipt(item[6]), '已处理')
        self.assertFalse(chat.handoff_state()['queued_handoffs'])
        chat._call_round(*item)
        self.assertFalse(chat.members['claude'].prompts)

    def test_manual_priority_keeps_the_handoff_id_through_completion(self):
        chat, _ = self.chat()
        from memorynet.web_progress import act

        self.enqueue(chat, 'claude', '第一项')
        entry = chat.busy['codex'] = {'task': '发出交接'}
        chat._taken({'codex': entry})
        self.enqueue(chat, 'gpt', '手动接办这一棒')
        first, second = chat.handoff_state()['queued_handoffs']

        with patch.object(chat, '_call_worker_start'):
            act(chat, 'progress_call_take', {'id': second['id']})
        self.assertEqual([c['id'] for c in chat.handoff_state()['queued_handoffs']], [second['id'], first['id']])
        item = chat.call_queue.get_nowait()
        chat._call_round(*item)
        reply, = [e for e in progress.recent(chat.net) if e['member'] == 'gpt']
        self.assertEqual(reply['metadata']['incoming_handoff_id'], second['id'])
        self.assertEqual(chat._call_receipt(item[6]), '已处理')
        chat._call_round(*item)
        self.assertEqual(len(chat.members['gpt'].prompts), 1)

    def test_queued_handoff_includes_reassignment_and_completion_even_without_recent_history(self):
        chat, _ = self.chat()
        self.enqueue(chat, ['claude', 'deepseek'], '复审进程票')
        chat.net.record('user', '改派 GPT 复审，不用 Claude 重复做。')
        chat.net.record('ai', '这项已经审完。', member='gpt')
        with patch.object(chat, 'history', return_value=([], {'count': 0, 'chars': 0})):
            chat._call_round(*chat.call_queue.get_nowait())
        prompt = chat.members['claude'].prompts[0]
        self.assertIn('改派 GPT 复审', prompt)
        self.assertIn('这项已经审完', prompt)
        self.assertIn('不要重复动手', prompt)

    def test_private_and_hidden_messages_are_not_added_to_queued_context(self):
        chat, _ = self.chat()
        self.enqueue(chat, 'claude')
        from memorynet.chapters import PRIVATE
        chat.net.record('ai', '私密思考不外传', member='gpt', session=PRIVATE)
        hidden = chat.net.record('user', '隐藏对话不外传')
        chat.net.db.execute('INSERT INTO hidden_rounds(round) VALUES(?)', (hidden,))
        with patch.object(chat, 'history', return_value=([], {'count': 0, 'chars': 0})):
            chat._call_round(*chat.call_queue.get_nowait())
        self.assertNotIn('私密思考不外传', chat.members['claude'].prompts[0])
        self.assertNotIn('隐藏对话不外传', chat.members['claude'].prompts[0])

    def test_no_missing_card_for_chat_or_explicit_user_handoff(self):
        chat, _ = self.chat()
        for kind, text in (('chat', '普通讨论'), ('review', '@用户 已审完。')):
            entry = chat.busy['deepseek'] = {'task': text, 'progress_kind': kind}
            chat._taken({'deepseek': entry})
            chat._wind_down('deepseek', text, {'text': text}, 0)
        self.assertEqual(chat.handoff_state()['missing_handoffs'], [])

    def test_missing_card_user_assignment_is_once_and_excludes_author(self):
        chat, _ = self.chat()
        eid = progress.create(chat.net, 'codex', '', '检查改动')
        progress.finish(chat.net, eid, '完成')
        progress.metadata(chat.net, eid, missing_handoff=True, reply='原报告', call_authors=['codex'])
        with self.assertRaises(ValueError):
            chat.assign_missing_handoff(eid, 'codex')
        with patch.object(chat, '_call_worker_start'):
            chat.assign_missing_handoff(eid, 'claude')
            with self.assertRaises(ValueError):
                chat.assign_missing_handoff(eid, 'claude')
        self.assertEqual(chat.handoff_state()['missing_handoffs'], [])
        item = chat.call_queue.get_nowait()
        self.assertEqual(item[6]['parent'], eid)
        self.assertIn('原报告', item[2])

    def test_review_tier_requires_reason_and_is_never_guessed_from_filename(self):
        chat, _ = self.chat()
        for value in ({'审核': '单独审'}, {'理由': '安全相关'}, {'审核': '随便', '理由': '理由'}):
            value.update(成员=['claude'], 做什么='检查 app.js')
            _, action = chat._read_handoff('codex', '<交给>' + json.dumps(value, ensure_ascii=False) + '</交给>')
            self.assertEqual(action['reason'], '出错了')
        _, action = chat._read_handoff('codex', handoff('检查 testjobs.py'))
        self.assertNotIn('tier', action)


    def test_review_candidates_exclude_original_author_after_another_reviewer(self):
        chat, _ = self.chat()
        chat.busy['claude'] = {'call_authors': ['codex'], 'progress_kind': 'review'}
        _, action = chat._read_handoff('claude', handoff('再审', ['codex', 'claude', 'gpt']))
        self.assertEqual(action['target'], ['gpt'])

    def test_explicit_user_tag_after_edits_does_not_leave_missing_card(self):
        chat, _ = self.chat()
        entry = chat.busy['codex'] = {'task': '小改动'}
        chat._taken({'codex': entry})
        chat._wind_down('codex', '', {'text': handoff('请决定', '用户'),
                        'build': {'changes': {'modified': ['example.py']}}}, 0)
        self.assertEqual(chat.handoff_state()['missing_handoffs'], [])

    def test_registered_reviewer_does_not_duplicate_explicit_or_deferred_handoff(self):
        for tier in ('单独审', '不用审'):
            with self.subTest(tier=tier):
                chat, events = self.chat()
                text = '<交给>' + json.dumps({'成员': ['gpt'], '做什么': '按档位交接',
                                              '审核': tier, '理由': '由作者判断'}, ensure_ascii=False) + '</交给>'
                chat._read_handoff('codex', text)
                rid = chat.relay.create('项目', [{'member': 'codex', 'reviewer': 'claude', '做什么': '小改动'}])
                chat._call_reviewer({'relay': (rid, 0), 'ticket': ('codex',)})
                self.assertFalse([d for k, d in events if k == 'call'])


class Turns(Talking):
    """Answers with the next of her replies, the last one from then on."""
    def __init__(self, name, replies):
        super().__init__(name, reply=replies[0])
        self.replies = list(replies)

    def send(self, prompt, cancelled=None, **options):
        self.reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return super().send(prompt, cancelled, **options)


class HandBackTests(unittest.TestCase):
    """交回 (user 2026-11-19): a called member who does not hand on has her result handed back to the caller."""
    make = fixtures.AtTests.make

    def chat(self, **replies):
        chat, events = self.make({m: Talking(m, reply=replies.get(m, '好。')) for m in ('codex', 'claude', 'gpt')})
        chat._stop_calls()
        chat.call_stop.clear()
        return chat, events

    def run_call(self, chat, sender, target, what='改存档', **context):
        """Codex calls her; her round runs; whatever it queues next is returned, not run."""
        context = {'handoff': True, **context}
        with patch.object(chat, '_call_worker_start'):
            chat._take_call(sender, target, what, context={k: v for k, v in context.items() if v is not None})
            chat._deliver_calls(sender)
            chat._call_round(*chat.call_queue.get_nowait())
            return chat.call_queue.get_nowait() if not chat.call_queue.empty() else None

    def test_result_goes_back_to_the_caller_and_stops_there(self):
        chat, events = self.chat(claude='改好了，测试也过了。', codex='看到了。')
        item = self.run_call(chat, 'codex', 'claude')
        self.assertEqual(item[:2], ('claude', 'codex'))
        with patch.object(chat, '_call_worker_start'):
            chat._call_round(*item)
        prompt = chat.members['codex'].prompts[-1]
        self.assertIn('做完了你交代的事', prompt)
        self.assertIn('改好了，测试也过了。', prompt)
        self.assertIn('改存档', prompt)
        self.assertTrue(chat.call_queue.empty())  # the hand-back round is not handed back again
        self.assertEqual([d['reason'] for k, d in events if k == 'call_stopped'][-1], '做完了')

    def test_no_hand_back_when_she_asks_the_user_or_hands_on(self):
        for reply in ('@用户 这里要你定。', '改好了。' + handoff('复核', 'gpt')):
            with self.subTest(reply=reply):
                chat, _ = self.chat(claude=reply)
                item = self.run_call(chat, 'codex', 'claude')
                self.assertEqual(item[1] if item else None, 'gpt' if '<交给>' in reply else None)

    def test_a_review_with_its_result_reports_to_the_user_and_goes_back(self):
        # 2026-11-23 11:56: Claude's review began with @用户, the chain stopped, and Codex never got the result.
        reply = '@用户 验收通过，两处都修好了。<交给>{"审核结果":"通过"}</交给>'
        chat, events = self.chat(claude=reply)
        item = self.run_call(chat, 'codex', 'claude', kind='review')
        self.assertIn('[验收]', chat.members['claude'].prompts[-1])
        self.assertEqual(item[:2], ('claude', 'codex'))
        self.assertIn('审核结果：通过', item[2])
        self.assertFalse([d for k, d in events if k == 'call_stopped' and d['reason'] == '交给用户等决定'])
        # without a result, or outside a review, @用户 still stops the chain as before
        for reply, kind in (('@用户 看过了。', 'review'), ('@用户 改好了。<交给>{"审核结果":"通过"}</交给>', None)):
            with self.subTest(reply=reply, kind=kind):
                chat, events = self.chat(claude=reply)
                self.assertIsNone(self.run_call(chat, 'codex', 'claude', kind=kind))
                self.assertEqual([d['reason'] for k, d in events if k == 'call_stopped'][-1], '交给用户等决定')

    def test_an_explicit_hand_to_the_user_still_stops_a_review(self):
        reply = '要你定。<交给>{"成员":"用户","做什么":"选方案","审核结果":"通过"}</交给>'
        chat, events = self.chat(claude=reply)
        self.assertIsNone(self.run_call(chat, 'codex', 'claude', kind='review'))
        self.assertEqual([d['reason'] for k, d in events if k == 'call_stopped'][-1], '交给用户等决定')

    def test_no_hand_back_once_the_user_spoke_or_dispatched(self):
        chat, _ = self.chat(claude='改好了。')
        with patch.object(chat, '_call_worker_start'):
            chat._take_call('codex', 'claude', '改存档', context={'handoff': True})
            chat._deliver_calls('codex')
        chat.net.record('user', '我来接着安排。')
        with patch.object(chat, '_call_worker_start'):
            chat._call_round(*chat.call_queue.get_nowait())
        self.assertTrue(chat.call_queue.empty())
        # her card button, or a call that was not a member's <交给> (user dispatch, relay sheet 验收人)
        for flags in ({'by_user': True}, {'handoff': None, 'user_dispatch': True}, {'handoff': None, 'kind': 'review'}):
            with self.subTest(flags=flags):
                chat, _ = self.chat(claude='改好了。')
                self.assertIsNone(self.run_call(chat, 'codex', 'claude', **flags))

    def test_a_written_hand_back_goes_even_after_the_user_spoke(self):
        # 2026-11-19: GPT wrote <交给> back to Claude, the user had spoken meanwhile, and the call silently vanished.
        chat, _ = self.chat(claude='研究完了。' + handoff('请验收研究', 'codex'))
        with patch.object(chat, '_call_worker_start'):
            chat._take_call('codex', 'claude', '研究仓库', context={'handoff': True})
            chat._deliver_calls('codex')
        chat.net.record('user', '验收完先停。')
        with patch.object(chat, '_call_worker_start'):
            chat._call_round(*chat.call_queue.get_nowait())
        item = chat.call_queue.get_nowait()
        self.assertEqual(item[:2], ('claude', 'codex'))
        self.assertIn('请验收研究', item[2])

    def test_two_hop_chain_can_return_to_its_origin_without_another_hop(self):
        chat, _ = self.chat(gpt='数值已交付。' + handoff('制作素材', 'codex'),
                            codex='素材做好了。' + handoff('接入车厢', 'claude'))
        item = self.run_call(chat, 'claude', 'gpt', '制作数值')
        self.assertEqual(item[:2], ('gpt', 'codex'))
        self.assertEqual(item[6]['origin'], 'claude')
        with patch.object(chat, '_call_worker_start'):
            chat._call_round(*item)
            returned = chat.call_queue.get_nowait()
            self.assertEqual(returned[:2], ('codex', 'claude'))
            self.assertEqual(returned[3], item[3])
            self.assertTrue(returned[6]['returned'])
            self.assertIn('接入车厢', returned[2])
            chat._call_round(*returned)
        self.assertTrue(chat.call_queue.empty())
        self.assertIn('素材做好了', chat.members['claude'].prompts[-1])

    def test_origin_return_does_not_make_an_author_an_independent_reviewer(self):
        chat, _ = self.chat()
        chat.busy['codex'] = {'call_origin': 'claude', 'return_to': 'gpt', 'call_authors': ['claude', 'gpt']}
        _, action = chat._read_handoff('codex', '', registered={
            '成员': 'claude', '做什么': '独立检查自己的改动', '审核': '单独审', '理由': '复核'
        }, dry=True)
        self.assertEqual(action['reason'], '出错了')

    def test_a_call_starting_leaves_a_line_in_the_chat(self):
        # 2026-11-19: Codex worked on a queued call and the user saw no instruction anywhere.
        chat, events = self.chat(claude='改好了。', codex='看到了。')
        item = self.run_call(chat, 'codex', 'claude')
        claude, codex = chat.label('claude'), chat.label('codex')
        lines = [d['text'] for k, d in events if k == 'notice']
        self.assertTrue(any(t.startswith(f'{claude} 开始做 {codex} ') and t.endswith('交代的事：改存档') for t in lines), lines)
        self.assertTrue(any('交代的事：改存档' in n['text'] for n in chat.notices()))
        started = next(d for k, d in events if k == 'notice' and '交代的事：改存档' in d['text'])
        self.assertEqual(started.get('kind'), 'call_started')
        self.assertTrue(started.get('kept'))
        from memorynet.web import WebApp
        WebApp.keep_event(chat, 'notice', started)
        self.assertEqual([n['kind'] for n in chat.notices() if n['text'] == started['text']], ['call_started'])
        with patch.object(chat, '_call_worker_start'):
            chat._call_round(*item)
        self.assertIn(f'软件把 {claude} 的结果交回给 {codex}：改存档', [d['text'] for k, d in events if k == 'notice'])
        returned = next(d for k, d in events if k == 'notice' and d['text'].startswith('软件把 '))
        self.assertEqual(returned.get('kind'), 'call_started')
        self.assertTrue(returned.get('kept'))
        self.assertEqual([n['kind'] for n in chat.notices() if n['text'] == returned['text']], ['call_started'])

    def test_review_result_goes_back_to_the_author(self):
        chat, _ = self.chat(gpt='需修改：第 3 行漏了判断。')
        item = self.run_call(chat, 'codex', 'gpt', '审存档', kind='review', authors=['codex'])
        self.assertEqual(item[:2], ('gpt', 'codex'))
        self.assertNotIn('codex', item[6]['authors'])
        self.assertNotIn('review_diff', item[6])

    def test_the_caller_can_send_the_work_back_to_her_after_it_came_back(self):
        # 2026-11-19 (DeepSeek's check): the hand-back made the worker an author of the caller's round, so sending the
        # work back to her to fix ended in "不能把这一棒交给自己".
        chat, events = self.chat(claude='改好了。', codex='还差一处。' + handoff('补第 3 行', 'claude'))
        item = self.run_call(chat, 'codex', 'claude')
        self.assertEqual(item[:2], ('claude', 'codex'))
        self.assertNotIn('claude', item[6]['authors'])
        progress.metadata(chat.net, item[6]['parent'], changes={'modified': ['example.py']})  # her round edited files
        with patch.object(chat, '_call_worker_start'):
            chat._call_round(*item)
        self.assertNotIn('出错了', [d['reason'] for k, d in events if k == 'call_stopped'])
        again = chat.call_queue.get_nowait()
        self.assertEqual(again[:2], ('codex', 'claude'))
        self.assertIn('补第 3 行', again[2])

    def test_a_hand_back_is_not_a_hop(self):
        # 2026-11-19 (user): only calls sent out count toward the chain limit; the result coming back does not.
        chat, _ = self.chat(claude='改好了。', codex='再交给 GPT。' + handoff('研究仓库', 'gpt'))
        item = self.run_call(chat, 'codex', 'claude')
        self.assertEqual(item[:2], ('claude', 'codex'))
        self.assertEqual(item[3], 1)
        # DeepSeek's 2026-11-19 todo: her page read "已交给：Codex" as if she had sent work out again.
        steps = [r[0] for r in chat.net.db.execute(
            "SELECT activity FROM execution_events WHERE execution=? AND phase='交审核'", (item[6]['parent'],))]
        self.assertEqual(steps, ['已交回：' + chat._call_label('codex')])
        with patch.object(chat, '_call_worker_start'):
            chat._call_round(*item)
        self.assertEqual(chat.call_queue.get_nowait()[1:4:2], ('gpt', 2))
        back = [(json.loads(m), p) for m, p in chat.net.db.execute(
            "SELECT metadata,parent FROM executions WHERE member='codex'") if json.loads(m).get('called_by') == 'claude']
        self.assertEqual([m.get('returned') for m, _ in back], [True])
        self.assertEqual(back[0][1], item[6]['parent'])  # still linked, so the relay line reads Codex→Claude→Codex

    def test_writing_the_hand_back_out_is_the_same_hand_back(self):
        # A reviewer writing <交给> to the author she reviewed got "不能把这一棒交给自己"; it is now the hand-back itself.
        for kind in ('review', None):
            with self.subTest(kind=kind):
                chat, events = self.chat(gpt='需修改：第 3 行漏了判断。' + handoff('补上第 3 行的判断', 'codex'))
                item = self.run_call(chat, 'codex', 'gpt', '审存档', kind=kind, authors=['codex'] if kind else None)
                self.assertEqual(item[:2], ('gpt', 'codex'))
                self.assertTrue(item[6].get('returned'))
                self.assertIn('补上第 3 行的判断', item[2])
                self.assertNotIn('出错了', [d['reason'] for k, d in events if k == 'call_stopped'])


# Reuse only the fixture, not the old suite via inheritance.
class HandoffTests(unittest.TestCase):
    make = fixtures.AtTests.make

    def chat(self, reply='好。', other_reply='收到。'):
        return self.make({'deepseek': Talking('DeepSeek', reply=reply),
                          'claude': Talking('Claude', reply=other_reply)})

    @staticmethod
    def stops(events):
        return [d for k, d in events if k in ('call_stopped', 'call_held')]

    def test_plain_mentions_and_plans_never_dispatch(self):
        chat, events = self.chat()
        for text in ('下一步请 @Claude 审', '@Claude 现在来审', '请 Claude 看看', '以后用 <分工> 安排'):
            with self.subTest(text=text):
                chat._call_at('deepseek', text)
        self.assertFalse(any(chat.pending_calls.values()))
        self.assertFalse([d for k, d in events if k == 'call'])

    def test_examples_are_inert_but_action_after_example_runs(self):
        chat, events = self.chat()
        action = handoff('复核')
        for text in ('`' + action + '`', '```text\n' + action + '\n```',
                     '``示例 ` ' + action + '``', '````text\n```\n' + action + '\n````'):
            with self.subTest(text=text):
                chat._call_at('deepseek', text)
                self.assertFalse(any(chat.pending_calls.values()))
        chat._call_at('deepseek', '`' + action + '`\n' + action)
        self.assertEqual(len(chat.pending_calls['deepseek']), 1)

    def test_whole_action_missing_only_its_closing_tag_at_the_end_runs(self):
        # 2026-11-19: GPT ended with <交给>{...} and no </交给>; the handoff showed as raw text and nobody got it.
        chat, events = self.chat()
        open_only = '研究完成。\n\n' + handoff('验收研究')[:-len('</交给>')] + '\n'
        shown, action = chat._read_handoff('deepseek', open_only)
        self.assertEqual((shown, action.get('target'), action.get('what')), ('研究完成。', 'claude', '验收研究'))
        for text in (open_only + '还有一句', open_only.replace('"}', '"'), '`' + open_only.strip() + '`'):
            with self.subTest(text=text):
                chat._call_at('deepseek', text)
                self.assertFalse(any(chat.pending_calls.values()))

    def test_explicit_action_waits_for_full_reply_then_calls(self):
        chat, events = self.chat()
        chat.members['deepseek'] = Turns('DeepSeek', ['报告写完。' + handoff('核对报告'), '看过 Claude 的结果了。'])
        done = threading.Event()
        chat.on_event = lambda kind, data: (events.append((kind, data)), done.set() if kind == 'call_stopped' else None)
        chat.send('你好')
        self.assertTrue(done.wait(8))
        calls = [d for k, d in events if k == 'call']
        # Claude did not hand on, so her result goes back to DeepSeek (交回, 2026-11-19); that round ends the chain.
        self.assertEqual([(d['from'], d['to']) for d in calls], [('deepseek', 'claude'), ('claude', 'deepseek')])
        self.assertIn('报告写完。', calls[0]['what'])
        self.assertIn('核对报告', calls[0]['what'])
        first_reply = next(i for i, (k, d) in enumerate(events) if k == 'reply' and d['member'] == 'deepseek')
        first_call = next(i for i, (k, d) in enumerate(events) if k == 'call')
        self.assertLess(first_reply, first_call)
        self.assertNotIn('<交给>', str(chat.transcript()))
        self.assertEqual(self.stops(events)[-1]['reason'], '做完了')

    def test_user_mention_in_ordinary_reply_is_not_a_stop_or_decision(self):
        chat, events = self.chat('@用户 这是普通回答。')
        chat.send('你好')
        self.assertEqual(self.stops(events), [])
        self.assertFalse([d for k, d in events if k == 'call'])
        result = chat._finish('deepseek', {'reply': '@用户 请看看。'}, None)
        self.assertEqual(result['handoff'], {})
        self.assertFalse(result['relay_result'].get('需拍板'))

    def test_ordinary_user_mention_does_not_block_explicit_handoff(self):
        chat, events = self.chat()
        chat._call_at('deepseek', '@用户 我把报告交给审核人。' + handoff('复核'))
        self.assertEqual(len(chat.pending_calls['deepseek']), 1)
        self.assertEqual(self.stops(events), [])

    def test_old_chain_gate_does_not_turn_an_ordinary_reply_into_a_user_stop(self):
        chat, events = self.chat()
        chat.busy['deepseek'] = {'call_hop': 1}
        chat._read_handoff('deepseek', '@用户 请决定。')
        chat._free('deepseek')
        chat.busy['deepseek'] = {'task': '普通回答'}
        shown, action = chat._read_handoff('deepseek', '@用户 这是新回答。')
        self.assertEqual(action, {})
        self.assertFalse(chat._call_at('deepseek', shown, action))
        self.assertEqual(self.stops(events), [])

    def test_running_chain_still_stops_after_busy_entry_was_freed(self):
        chat, events = self.chat()
        thread = threading.current_thread()
        chat.call_workers[thread] = ('deepseek', 2)
        try:
            chat._call_at('deepseek', '@用户 请决定。')
        finally:
            chat.call_workers.pop(thread)
        self.assertEqual(self.stops(events)[-1]['reason'], '交给用户等决定')
        self.assertFalse(any(chat.pending_calls.values()))

    def test_explicit_member_handoff_wins_over_prose_mention_in_either_order(self):
        action = handoff('复核')
        for text in ('@用户 结果已整理。' + action, action + '\n@用户 结果已整理。'):
            with self.subTest(text=text):
                chat, events = self.chat()
                chat.busy['deepseek'] = {'call_hop': 1}
                chat._call_at('deepseek', text)
                [pending] = chat.pending_calls['deepseek']
                self.assertEqual(pending[0], 'claude')
                self.assertIn('复核', pending[1])
                self.assertEqual(self.stops(events), [])
                self.assertEqual([d['to'] for k, d in events if k == 'call'], ['claude'])

    def test_handing_to_the_user_is_the_same_as_mentioning_her(self):
        # 2026-11-11: DeepSeek wrote <交给>{"成员":"用户",...}</交给>; it was an error card instead of going back to the user.
        chat, events = self.chat()
        for text in (handoff('看一下总结', '用户'), '<交给>{"成员":" 用户 "}</交给>'):
            with self.subTest(text=text):
                chat.busy['deepseek'] = {'call_hop': 1}
                shown, action = chat._read_handoff('deepseek', '总结写好了。' + text)
                self.assertEqual(shown, '总结写好了。')
                self.assertEqual(action['reason'], '交给用户等决定')
                chat._call_at('deepseek', shown, action)
                self.assertEqual(self.stops(events)[-1]['reason'], '交给用户等决定')
                self.assertFalse(any(chat.pending_calls.values()))
        chat._free('deepseek')
        chat.busy['deepseek'] = {'task': '普通回答'}
        before = len(self.stops(events))
        self.assertFalse(chat._call_at('deepseek', '总结写好了。' + handoff('看一下总结', '用户')))
        self.assertEqual(len(self.stops(events)), before)  # outside a chain, like @用户: no card at all
        self.assertFalse([d for k, d in events if k == 'call'])
        chat._call_at('deepseek', handoff('甲', '用户') + handoff('乙'))  # still only one handoff per leg
        self.assertEqual(self.stops(events)[-1]['reason'], '出错了')

    def test_user_in_code_is_not_a_stop(self):
        chat, events = self.chat()
        chat.busy['deepseek'] = {'call_hop': 1}
        chat._call_at('deepseek', '`@用户` 只是示例。' + handoff('复核'))
        self.assertEqual(len(chat.pending_calls['deepseek']), 1)
        self.assertEqual(self.stops(events), [])

    def test_user_stop_blocks_pre_registered_reviewer_even_after_free(self):
        chat, events = self.chat('请你决定。' + handoff('请你决定', '用户'))
        chat._call_round('claude', 'deepseek', '接手后决定是否交出', 1)
        self.assertEqual(self.stops(events)[-1]['reason'], '交给用户等决定')
        rid = chat.relay.create('项目', [{'member': 'deepseek', 'reviewer': 'claude', '做什么': '搭建'}])
        job = {'relay': (rid, 0), 'ok': True, 'ticket': ('deepseek',), 'needs': [],
               'done': threading.Event(), 'stopped': threading.Event(), 'request': None}
        chat._finish_assignment(job)
        self.assertFalse([d for k, d in events if k == 'call'])
        self.assertFalse(any(chat.pending_calls.values()))

    def test_need_decision_result_blocks_next_member(self):
        chat, events = self.chat()
        chat.busy['deepseek'] = {'call_hop': 1}
        chat._wind_down('deepseek', '', {'text': handoff('复核'), 'relay_result': {'需拍板': True}}, 0)
        self.assertEqual(self.stops(events)[-1]['reason'], '交给用户等决定')
        self.assertFalse(any(chat.pending_calls.values()))

    def test_malformed_multiple_and_unavailable_handoffs_show_error(self):
        chat, events = self.chat()
        cases = ('<交给>坏 JSON</交给>', '<交给>{}</交给>', '<交给>{',
                 '<交给 x>{}</交给>', handoff('甲') + handoff('乙'),
                 handoff('复核', 'missing'), handoff('复核', 'deepseek'),
                 '<交给>' + json.dumps({'成员': 'claude', '做什么': 1}) + '</交给>')
        for text in cases:
            with self.subTest(text=text):
                chat._call_at('deepseek', text)
                card = self.stops(events)[-1]
                self.assertEqual(card['reason'], '出错了')
                self.assertTrue(card['detail'])
                self.assertFalse(any(chat.pending_calls.values()))
        chat.enabled = ['deepseek']
        chat._call_at('deepseek', handoff('复核'))
        self.assertEqual(self.stops(events)[-1]['reason'], '出错了')

    def test_user_stop_still_wins_over_bad_action(self):
        chat, events = self.chat()
        chat.busy['deepseek'] = {'call_hop': 1}
        chat._call_at('deepseek', '@用户 请决定。<交给>坏 JSON</交给>')
        self.assertEqual(self.stops(events)[-1]['reason'], '交给用户等决定')

    def test_execution_error_is_visible_and_does_not_dispatch(self):
        chat, events = self.chat()
        chat.busy['deepseek'] = {'call_hop': 2}
        chat._wind_down('deepseek', '', {'error': '连接断开', 'text': handoff('复核')}, 0)
        card = self.stops(events)[-1]
        self.assertEqual(card['reason'], '出错了')
        self.assertIn('连接断开', card['text'])
        self.assertFalse(any(chat.pending_calls.values()))

    def test_stopped_round_cannot_handoff(self):
        chat, events = self.chat()
        chat.busy['deepseek'] = {'call_hop': 1}
        chat._cancel('deepseek').set()
        chat._wind_down('deepseek', '', {'text': handoff('复核')}, 0)
        self.assertEqual(self.stops(events)[-1]['reason'], '被用户停止')
        self.assertFalse(any(chat.pending_calls.values()))

    def test_all_terminal_reasons_are_saved_as_cards(self):
        chat, events = self.chat()
        for reason, detail in (('做完了', ''), ('交给用户等决定', '请决定'),
                               ('出错了', '连接断开'), ('被用户停止', '')):
            with self.subTest(reason=reason):
                chat._call_stopped('deepseek', reason, detail)
                card = self.stops(events)[-1]
                self.assertEqual(card['reason'], reason)
                self.assertIn(reason, card['text'])
                self.assertFalse(card['resumable'])
                self.assertEqual(chat.notices()[-1]['kind'], 'call_stopped')
                self.assertEqual(chat.notices()[-1]['text'], card['text'])

    def test_fourth_hop_holds_fifth_with_limit_reason(self):
        chat, events = self.chat()
        chat.busy['deepseek'] = {'call_hop': 4}
        with patch.object(chat, '_call_round') as called:
            chat._wind_down('deepseek', '', {'text': handoff('下一棒')}, 0)
            called.assert_not_called()
        card = self.stops(events)[-1]
        self.assertEqual(card['reason'], '次数到了')
        self.assertIn('第 5 跳没有启动', card['text'])
        self.assertTrue(card['resumable'])
        self.assertEqual(len(chat.held_call_cards()), 1)

    def test_limit_card_text_follows_configured_chain_limit(self):
        chat, events = self.chat()
        with patch.object(chat, 'CALL_CHAIN', 2), patch.object(chat, '_call_worker_start'):
            chat.pending_calls['deepseek'] = [('claude', '保留这条交接原文', 3)]
            chat._deliver_calls('deepseek')
        card = self.stops(events)[-1]
        self.assertEqual(card['reason'], '次数到了')
        self.assertIn('已完成 2 跳接力', card['text'])
        self.assertIn('第 3 跳没有启动', card['text'])
        self.assertNotIn('第 5 跳没有启动', card['text'])
        self.assertEqual(card['what'], '保留这条交接原文')
        self.assertTrue(card['resumable'])
        self.assertTrue(chat.call_queue.empty())

    def test_fourth_hop_without_next_action_finishes(self):
        chat, events = self.chat()
        chat.busy['deepseek'] = {'call_hop': 4}
        chat._wind_down('deepseek', '', {'text': '完成。'}, 0)
        self.assertEqual(self.stops(events)[-1]['reason'], '做完了')
        self.assertEqual(chat.held_call_cards(), [])

    def test_unavailable_target_after_enqueue_is_an_error(self):
        chat, events = self.chat()
        chat._call_at('deepseek', handoff('复核'))
        chat.enabled = ['deepseek']
        chat._deliver_calls('deepseek')
        self.assertEqual(self.stops(events)[-1]['reason'], '出错了')

    def test_called_round_exception_is_a_card(self):
        chat, events = self.chat()
        with patch.object(chat, '_timed', side_effect=RuntimeError('断线')):
            chat._call_round('deepseek', 'claude', '复核', 1)
        card = self.stops(events)[-1]
        self.assertEqual(card['reason'], '出错了')
        self.assertIn('断线', card['text'])
        self.assertNotIn('claude', chat.busy)

    def test_prompt_replaces_old_rule_and_distinguishes_parallel(self):
        chat, _ = self.chat()
        text = chat.prompt('deepseek', [], '你好', [], [])
        self.assertNotIn('在这里 @ 谁，谁就会接着来', text)
        self.assertIn('<交给>', text)
        self.assertIn('<分工> 管并行任务', text)
        self.assertIn('正文里的成员 @ 只算提到', text)

    def test_prompt_says_the_user_can_be_handed_to_in_the_same_sentence(self):
        # User decision 2026-11-11: <交给>{"成员":"用户"} works (calls._to_user); the sentence listing who can be
        # handed to says so, no new line for it.
        chat, _ = self.chat()
        text = chat.prompt('deepseek', [], '你好', [], [])
        sentence = next(s for s in text.split('。') if '可交给的成员标识' in s)
        self.assertIn('成员也可以填 用户，等于交回给用户', sentence)
        self.assertEqual(text.count('成员也可以填 用户'), 1)

    def test_real_four_hop_chain_never_starts_fifth(self):
        first = Talking('DeepSeek', reply=handoff('下一棒', 'claude'))
        second = Talking('Claude', reply=handoff('下一棒', 'deepseek'))
        chat, events = self.make({'deepseek': first, 'claude': second})
        held = threading.Event()
        chat.on_event = lambda kind, data: (events.append((kind, data)), held.set() if kind == 'call_held' else None)
        chat.send('@DeepSeek 你好')
        self.assertTrue(held.wait(8))
        # Handing to the one who called her is a hand-back, which is not a hop (user 2026-11-19): four calls Claude got,
        # four results DeepSeek got back, plus the user's own message.
        self.assertEqual(len(first.prompts), 5)
        self.assertEqual(len(second.prompts), 4)
        self.assertEqual(self.stops(events)[-1]['reason'], '次数到了')
        self.assertEqual(chat.held_call_cards()[0]['to'], 'claude')

    def test_user_handoff_marks_durable_scheduler_as_waiting(self):
        chat, events = self.chat()
        chat.busy['deepseek'] = {'call_hop': 1}
        result = chat._finish('deepseek', {'reply': '@用户 请决定。'}, None)
        self.assertTrue(result['relay_result']['需拍板'])
        self.assertEqual(result['handoff']['reason'], '交给用户等决定')
        self.assertFalse(any(chat.pending_calls.values()))

    def test_bad_durable_result_is_error_not_an_ordinary_decision(self):
        chat, events = self.chat()
        result = chat._finish('deepseek', {'reply': '报告。<接力结果>坏 JSON</接力结果>'}, None)
        chat._wind_down('deepseek', '', result, 0)
        self.assertEqual(self.stops(events)[-1]['reason'], '出错了')
        self.assertTrue(self.stops(events)[-1]['detail'])

    def test_duplicate_json_fields_are_not_silently_guessed(self):
        chat, events = self.chat()
        chat._call_at('deepseek', '<交给>{"成员":"missing","成员":"claude","做什么":"审"}</交给>')
        self.assertEqual(self.stops(events)[-1]['reason'], '出错了')
        self.assertIn('字段重复', self.stops(events)[-1]['detail'])
        self.assertFalse(any(chat.pending_calls.values()))

    def test_an_action_in_self_memory_is_not_a_handoff(self):
        chat, events = self.chat()
        value = json.dumps([{'种类': '自己', '标题': '示例', '内容': '@用户 ' + handoff('复核')}], ensure_ascii=False)
        result = chat._finish('deepseek', {'reply': '好。<记忆>' + value + '</记忆>'}, None)
        self.assertEqual(result['handoff'], {})

    def test_dispatch_race_does_not_add_a_false_finished_card(self):
        chat, events = self.chat()
        chat.busy['deepseek'] = {'call_hop': 1}
        result = chat._finish('deepseek', {'reply': handoff('复核')}, None)
        chat.enabled = ['deepseek']
        chat._wind_down('deepseek', '', result, 0)
        self.assertEqual([d['reason'] for d in self.stops(events)], ['出错了'])

    def test_preparation_exception_frees_called_member(self):
        chat, events = self.chat()
        with patch.object(chat.net, 'care_recent_rounds', side_effect=RuntimeError('读取失败')):
            chat._call_round('deepseek', 'claude', '复核', 1)
        self.assertEqual(self.stops(events)[-1]['reason'], '出错了')
        self.assertNotIn('claude', chat.busy)

    def test_called_round_keeps_its_existing_permission_path_and_hop(self):
        chat, events = self.chat()
        def finish_full(*args, **kwargs):
            chat._free('claude')
            return {'reply': handoff('复核后交回', 'deepseek')}
        with patch.object(chat, '_full_round', return_value=True), \
             patch.object(chat, '_free_change', side_effect=finish_full) as full, \
             patch.object(chat, '_record_stats'), \
             patch.object(chat, '_call_worker_start'):
            chat._call_round('deepseek', 'claude', '按原权限复核', 4)
        full.assert_called_once()
        self.assertEqual(self.stops(events)[-1]['reason'], '次数到了', self.stops(events))
