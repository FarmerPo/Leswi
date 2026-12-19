"""Execution lifecycle and panel controls, kept outside rounds.py."""
import json
import pathlib
import tempfile
import threading
import time
import uuid

from . import attachments, build, lanes, progress, relay_resume
from .attachments import image_kind


def _queued_files(net, rid):
    items, used = [], 0
    for name, kind, data in net.db.execute(
            'SELECT name,kind,data FROM progress_inbox_files WHERE request=? ORDER BY position', (rid,)):
        raw = net.protector.open(data)
        item = attachments.from_bytes(name, raw, used) if kind == 'file' else attachments.Attachment(name, raw, kind)
        items.append(item)
        used += len(item.text)
    return items


def _record_interjection(chat, row, lane, items):
    # Bind the append-only original before any file write. Retries use the same numbered files.
    user_id = row['user_id']
    if not user_id:
        text = row['text'] + ('\n' + attachments.names_line(items) if items else '')
        user_id = chat.net.record('user', text, lane=lane)
        chat.net.db.execute('UPDATE progress_inbox SET user_id=? WHERE id=?', (user_id, row['id']))
    chat._keep_attachments(user_id, items)
    return user_id


def _finish_interjection(net, rid, status):
    net.db.execute('UPDATE progress_inbox SET status=? WHERE id=?', (status, rid))
    if status in ('已送达', '已删除'):
        # Keep the upload IDs for idempotent requests, not a second copy of each delivered file.
        net.db.execute('UPDATE progress_inbox_files SET data=NULL WHERE request=?', (rid,))


def _show_interjection(chat, row, user_id, lane, items):
    member = row['member']
    chat.on_event('user', {'id': user_id, 'text': row['text'], 'invited': [member], 'lane': lane,
                           'files': [a.name for a in items], 'restored_files': bool(row['user_id'] and items),
                           'way': 'single', 'route': '插话给 ' + chat.label(member), 'request_id': row['id']})


class Inbox:
    """The user's interjections for one running execution, handed over before her next step (user 2026-11-13).
    A shell that can take words mid-work takes them; whatever was not delivered still goes after the round."""

    def __init__(self, chat, net, member, eid, entry):
        self.chat, self.net, self.member, self.eid, self.entry = chat, net, member, eid, entry
        self.temp = self.gate = None

    def take(self, skip=()):
        with self.net.lock:
            rows = self.net.db.execute("SELECT id, text FROM progress_inbox WHERE member=? AND execution=? "
                                       "AND status='排队中' ORDER BY created", (self.member, self.eid)).fetchall()
            waiting = [(rid, text, _queued_files(self.net, rid)) for rid, text in rows if rid not in skip]
        out = []
        for rid, text, items in waiting:
            if not items:
                out.append((rid, text))
                continue
            text += '\n\n' + attachments.prompt_block(items)
            pictures = []
            for item in items:
                if item.is_image:
                    pictures.append((item.name, item.raw, item.kind))
                    continue
                # No original number until acknowledgement. Expose only the files for this execution.
                if self.temp is None:
                    self.temp = tempfile.TemporaryDirectory(prefix='leswi-input-', ignore_cleanup_errors=True)
                path = pathlib.Path(self.temp.name) / (uuid.uuid4().hex + '_' + attachments.safe_name(item.name))
                path.write_bytes(item.raw)
                if self.gate is not None:
                    self.gate.attachment_paths += (path.resolve(),)
                text += f'\n[本轮附件原件] {item.name} · {path}'
            out.append((rid, text, pictures))
        return out

    def offered(self, rid):
        if self.entry is not None:
            with self.net.lock:
                self.entry.setdefault('interjections_offered', set()).add(rid)

    def delivered(self, ids):
        """She has them now: kept as the user's words, shown in the chat, and not offered again after the round."""
        # Acknowledge the whole batch before starting fallible archival work on any one item.
        with self.net.lock:
            received = [rid for rid in ids if self.net.db.execute(
                "UPDATE progress_inbox SET status='已送达待保存' WHERE id=? AND execution=? AND member=? AND status='排队中'",
                (rid, self.eid, self.member)).rowcount]
        for rid in received:
            self.chat.save_received_interjection(rid, self.entry)


class ProgressMixin:
    def save_received_interjection(self, rid, entry=None):
        with self.net.lock:
            row = self.net.db.execute("SELECT * FROM progress_inbox WHERE id=? AND status='已送达待保存'", (rid,)).fetchone()
            if not row:
                return True
            lane = lanes.entry_lane(self.net, entry) if entry is not None else lanes.run_lane(
                self.net, progress.get(self.net, row['execution']))
            try:
                items = _queued_files(self.net, rid)
                user_id = _record_interjection(self, row, lane, items)
            except Exception:
                return False  # The receipt and staged bytes survive. Never send them to the member again.
            _finish_interjection(self.net, rid, '已送达')
            if entry is not None:
                entry.setdefault('heard', []).append(user_id)
        _show_interjection(self, row, user_id, lane, items)
        self.on_event('interjection_done', {'id': rid, 'member': row['member']})
        return True

    def _taken(self, entries):
        with self.busy_lock:
            for member, entry in entries.items():
                if self.in_life() or entry.get('execution_id'):
                    continue
                entry['execution_id'] = progress.create(
                    self.net, member, self.project(), entry.get('task') or '正在回复你的消息', entry.get('since'),
                    kind=entry.get('progress_kind', 'chat'), parent=entry.get('progress_parent'),
                    metadata=dict(call_started=None, **{k: entry[k] for k in ('called_by', 'call_hop', 'incoming_handoff_id',
                                  'returned', 'relay', 'relay_review', 'unfinished_build', 'resume_of', 'review_source', 'lane') if entry.get(k) is not None}),
                    started=entry.get('started'))
                if entry.get('resume_of'):
                    progress.metadata(self.net, entry['resume_of'], resumed_execution=entry['execution_id'])
                if entry.get('progress_kind') == 'review':
                    if entry.get('project_readonly') or entry.get('write_owner'):
                        # A retry cannot recreate a scoped repair claim. Never expand it to the entire project.
                        progress.metadata(self.net, entry['execution_id'], project_readonly=True)
                    elif self._scoped_holder(self.project_key(self.project())) is not None:
                        # Keep verification available during scoped work without waiting for a whole-project writer.
                        entry['call_readonly'] = True
                if entry.get('progress_job') is not None:
                    entry['progress_job']['execution_id'] = entry['execution_id']
        return super()._taken(entries)

    def _timed(self, member, prompt, project=None, show=False, free=True, *, checkpoints=None):
        if self.in_life():
            return super()._timed(member, prompt, project, show, free, checkpoints=checkpoints)
        current = progress.CURRENT.get()
        if current and current[:2] == (self.net, member):
            return super()._timed(member, prompt, project, show, free, checkpoints=checkpoints)
        with self.busy_lock:
            entry = self._task_entry(member)
            if entry is not None and not entry.get('execution_id'):
                self._taken({member: entry})
            eid = (entry or {}).get('execution_id')
            # Draft and summary calls are distinct executions, even under one busy registration.
            if not eid or (entry or {}).get('progress_called'):
                previous = eid
                if previous:
                    self._superseded_stop(previous, entry)
                    progress.finish(self.net, previous, (entry or {}).get('progress_status', '完成'))
                eid = progress.create(self.net, member, self.project(), (entry or {}).get('task') or '正在回复你的消息',
                                      (entry or {}).get('since'), parent=previous, metadata={'call_started': None})
                if entry is not None:
                    entry['execution_id'] = eid
            if entry is not None:
                entry['progress_called'] = True
            if project and progress.get(self.net, eid)['kind'] != 'review':
                progress.update(self.net, eid, kind='build')
            progress.update(self.net, eid, turn=self.net.turn)
        token = progress.CURRENT.set((self.net, member, eid))
        inbox = Inbox(self, self.net, member, eid, entry)
        inbox_token = progress.INBOX.set(inbox)
        try:
            outcome = super()._timed(member, prompt, project, show, free, checkpoints=checkpoints)
            outcome['execution_id'] = eid
            if outcome.get('error'):
                progress.metadata(self.net, eid, error=str(outcome['error']))
            if entry is not None:
                entry['progress_status'] = '已停止' if self._cancel(member).is_set() else '失败' if outcome.get('error') else '完成'
                if entry.get('progress_job') is not None:
                    entry['progress_job'].setdefault('execution_id', eid)
            if entry is None:
                progress.finish(self.net, eid, '失败' if outcome.get('error') else '完成')
            return outcome
        except Exception as exc:
            progress.metadata(self.net, eid, error=str(exc))
            if entry is not None:
                entry['progress_status'] = '失败'
            else:
                progress.finish(self.net, eid, '失败')
            raise
        finally:
            progress.INBOX.reset(inbox_token)
            progress.CURRENT.reset(token)
            if inbox.temp is not None:
                inbox.temp.cleanup()

    def _finish(self, member, future, user_id, **options):
        outcome = future.result() if hasattr(future, 'result') else future
        entry = self._task_entry(member) or {}
        if entry.get('progress_kind') == 'review' and entry.get('execution_id'):
            self._record_review_edits(member, entry, outcome)
        result = super()._finish(member, outcome, user_id, **options)
        if result.get('id') and (seen := outcome.get('continuity_reply')):
            seen(result['id'])
        eid = outcome.get('execution_id')
        if eid:
            progress.update(self.net, eid, user_id=user_id)
            if result.get('id'):
                progress.update(self.net, eid, reply_id=result['id'])
                progress.record(self.net, eid, '写汇报', '已写好回复')
            if result.get('wants_build'):
                progress.update(self.net, eid, task=build.shown_what(result['wants_build']))
            record = outcome.get('build') or {}
            observed = json.loads(progress.get(self.net, eid)['metadata'])
            changes = outcome.get('work_changes', record.get('changes', observed.get('observed_changes')))
            others = progress.changes_not_hers(self.net, eid, record)
            if others:
                changes = {'added': [], 'deleted': [], 'modified': []}
            if any((changes or {}).values()) and progress.get(self.net, eid)['kind'] == 'chat':
                progress.update(self.net, eid, kind='build')
            progress.metadata(self.net, eid, build=record or observed.get('checkpoint', {}), changes_by_others=others or None,
                              changes=changes,
                              unmerged_files=outcome.get('unmerged_files'), reply=result.get('text', ''),
                              error=str(outcome.get('error') or ''))
        result['execution_id'] = eid
        return result

    def _free(self, member, entry=None, taken=None):
        """taken: a list her written calls and stop flag are put into, read in the same step that closes her record, so
        a stop pressed in between cannot mark the round stopped while its handoffs still go out (Codex review 2026-11-22).
        The space is held to the end: what follows her release still writes this space's inbox."""
        with self._holding_space():
            return self._free_held(member, entry, taken)

    def _free_held(self, member, entry, taken):
        with self.busy_lock:
            if taken is not None:
                taken.append(self._take_pending_calls(member))
            mine = self._task_entry(member) if entry is None else entry
            live = any(mine is active for active in self._live_tasks(member))
            if live:
                timer = mine.pop('stop_timer', None)
                if timer:
                    timer.cancel()
                eid = mine.get('execution_id')
                if eid:
                    stopped = taken[0][1] if taken else self._cancel(member, mine).is_set()
                    progress.finish(self.net, eid, '已停止' if stopped else mine.get('progress_status', '未执行'))
        result = super()._free(member, entry)
        if live and eid:
            with self.net.lock:
                pending = self.net.db.execute("SELECT id FROM progress_inbox WHERE execution=? AND status='已送达待保存'",
                                              (eid,)).fetchall()
            for rid, in pending:
                self.save_received_interjection(rid, mine)
        if live and not self._cancel(member, mine).is_set():
            self._deliver_interjection(member)
        if live:
            self._deliver_lane_waiting(member)  # what was said to her elsewhere is new speech: a stop does not drop it
        if live and (self._cancel(member, mine).is_set() or member not in self.enabled or self.call_stop.is_set()):
            with self.net.lock:
                self.net.db.execute("UPDATE progress_inbox SET status='待确认' WHERE member=? AND status='排队中' "
                                    "AND execution=?", (member, mine.get('execution_id')))
        return result

    WHY_CHARS = 300

    def _attach_why(self, executions):
        """Why each task exists, in the user's own words (user 2026-11-14: "不清楚在做什么东西 目的是什么"): the
        message that started it, or, for a handed-over leg, the message that started the first leg. Read from the
        record, never summarized; a leg with no user message behind it shows nothing."""
        # Originals never change, and the panel asks every 2 s: each message is read once per window.
        by_id = {e['id']: e for e in executions}
        texts = self.__dict__.setdefault('_why_texts', {})
        for e in executions:
            cur, seen = e, set()
            while cur and not cur.get('user_id') and cur.get('parent') and cur['id'] not in seen:
                seen.add(cur['id'])
                cur = by_id.get(cur['parent'])
            uid = cur.get('user_id') if cur else None
            if uid and uid not in texts:
                try:
                    texts[uid] = (self.net.care_original_text(uid) or '').strip()
                except Exception:
                    texts[uid] = ''
            text = texts.get(uid, '') if uid else ''
            e['why'] = text[:self.WHY_CHARS] + ('…' if len(text) > self.WHY_CHARS else '')

    def progress_state(self):
        if self.in_life():
            return {'executions': [], 'members': [], 'inbox': []}
        with self.busy_lock:
            executions = progress.recent(self.net, names=[n for m in self.members for n in (m, self.label(m))])
            self._attach_why(executions)
            cards = []
            for member in self.members:
                entry = self.busy.get(member, {})
                execution = next((e for e in executions if e['id'] == entry.get('execution_id')), None)
                last = next((e for e in executions if e['member'] == member), None)
                queued = [j for j in self.assignment_jobs if j['ticket'][0] == member and not j['done'].is_set()]
                next_up = []
                for job in queued:
                    item = {'task': job.get('what', ''), 'after': [need['ticket'][0] for need in job['needs'] if not need['done'].is_set()]}
                    if job.get('delegated') and not job.get('task_entry') and job.get('request') not in self.build_requests:
                        item.update(assignment=job['execution_id'], lane=job['lane'],
                                    prerequisites=[need['what'] for need in job['needs'] if not need['done'].is_set()])
                    next_up.append(item)
                next_up += [{'task': item['text'][:200], 'after': [], 'lane': item['lane'], 'user_id': item['user_id'],
                             'reason': '等这个成员的任务空出'}
                            for item in self.lane_waiting(member)]
                with self.call_queue.mutex:
                    next_up += [{'task': c[2], 'after': [c[0]]} for c in self.call_queue.queue
                                if isinstance(c, tuple) and (c[1] == member or isinstance(c[1], list) and member in c[1])
                                and (len(c) < 5 or c[4] == self.space_id)]
                owner = self._write_owner(member, entry)
                cards.append({'member': member, 'label': self.label(member), 'busy': member in self.busy,
                              'execution': execution, 'last': last, 'next': next_up,
                              'lane': self._task_lane(entry) if entry else None,
                              'claimed_files': self.file_claims.get(owner), 'has_claim': owner in self.file_claims,
                              'waits': entry.get('progress_waits', []),
                              'status': execution['status'] if execution else last['status'] if last and last['status'] != '完成' else '空闲'})
            with self.net.lock:
                # Delivered ones stay shown as delivered while her execution is still running (user 2026-11-13).
                inbox = [dict(r) for r in self.net.db.execute(
                    "SELECT * FROM progress_inbox WHERE status NOT IN ('已送达','已删除') OR status='已送达' AND execution IN "
                    "(SELECT id FROM executions WHERE ended IS NULL) ORDER BY created")]
                for item in inbox:
                    item['files'] = [{'name': name, 'image': kind != 'file'} for name, kind in self.net.db.execute(
                        'SELECT name,kind FROM progress_inbox_files WHERE request=? ORDER BY position', (item['id'],))]
            parallel = []
            for member, entries in self.parallel_tasks.items():
                for entry in entries.values():
                    owner = entry.get('write_owner')
                    parallel.append({'member': member, 'label': self.label(member), 'busy': True,
                                     'execution': next((e for e in executions if e['id'] == entry.get('execution_id')), None),
                                     'status': '进行中', 'next': [], 'waits': entry.get('progress_waits', []),
                                     'lane': self._task_lane(entry), 'claimed_files': self.file_claims.get(owner),
                                     'has_claim': owner in self.file_claims})
            by_id = {execution['id']: execution for execution in executions}
            for item in inbox:
                execution = by_id.get(item['execution'], {})
                entry = self._execution_entry(item['member'], item['execution']) or {}
                item['offered'] = item['id'] in entry.get('interjections_offered', ())
                item['execution_status'] = execution.get('status')
                item['tool_wait'] = execution.get('tool_wait') if item['status'] == '排队中' else None
            return {'executions': executions, 'members': cards, 'parallel': parallel, 'inbox': inbox, 'relay': self.relay.snapshot(),
                    **self.handoff_state()}

    def stop_execution(self, eid, undo=False):
        with self.busy_lock:
            row = progress.get(self.net, eid)
            if not row:
                raise ValueError('没有这次执行的记录。')
            entry = self._execution_entry(row['member'], eid)
            if row['ended'] is not None or not entry or entry.get('execution_id') != eid:
                raise ValueError('停止没有生效：她已经开始了新的一步' if entry and entry.get('execution_id') != eid else '这一轮已经结束，不能停止另一轮。')
            if undo:
                if row['stop_deadline'] is None or time.time() >= row['stop_deadline']:
                    raise ValueError('停止倒数已经结束。')
                entry.pop('stop_timer').cancel()
                progress.update(self.net, eid, stop_deadline=None)
            elif row['stop_deadline'] is not None:
                self._stop_execution_due(self.net, row['member'], eid, immediately=True)
            elif row['status'] != '正在停止':
                deadline = time.time() + 5
                progress.update(self.net, eid, stop_deadline=deadline)
                self._arm_stop(self.net, row['member'], eid, entry, 5)
            return {'ok': True, 'execution': eid, 'deadline': progress.get(self.net, eid)['stop_deadline']}

    def _arm_stop(self, net, member, eid, entry, seconds):
        timer = entry['stop_timer'] = threading.Timer(seconds, self._stop_execution_due, (net, member, eid))
        timer.daemon = True
        timer.start()

    def stop_round(self, member=None, clear_requests=True):
        # One hold of the lock from '正在停止' to her stop flag: a round ending in between would read no stop and hand
        # on (Codex review 2026-11-22). The lock is reentrant.
        with self.busy_lock:
            for who in self.busy:
                if member is None or who == member:
                    with self.net.lock:
                        self.net.db.execute("UPDATE progress_inbox SET status='待确认' WHERE status='排队中' AND member=?", (who,))
                    for entry in self._live_tasks(who):
                        timer = entry.pop('stop_timer', None)
                        if timer:
                            timer.cancel()
                        if entry.get('execution_id'):
                            row = progress.get(self.net, entry['execution_id'])
                            if row and row['ended'] is None:
                                progress.update(self.net, entry['execution_id'], stop_deadline=None, status='正在停止')
            return super().stop_round(member, clear_requests)

    def _superseded_stop(self, eid, entry):
        row = progress.get(self.net, eid)
        if row and row['stop_deadline'] is not None:
            timer = (entry or {}).pop('stop_timer', None) if (entry or {}).get('execution_id') == eid else None
            if timer:
                timer.cancel()
            text = '停止没有生效：她已经开始了新的一步'
            progress.update(self.net, eid, stop_deadline=None)
            progress.metadata(self.net, eid, stop_notice=text)
            self.keep_notice(text, member=row['member'])
            self.on_event('notice', {'member': row['member'], 'text': text, 'kept': True, 'stop_invalidated': True})

    def _stop_execution_due(self, net, member, eid, *, immediately=False):
        with self.busy_lock:
            if self.net is not net:
                return
            entry, row = self._execution_entry(member, eid), progress.get(net, eid)
            if entry is None and self.busy.get(member):
                self._superseded_stop(eid, self.busy[member])
                return
            if not entry or not row or row['ended'] is not None or row['stop_deadline'] is None:
                return
            remaining = row['stop_deadline'] - time.time()
            if remaining > 0 and not immediately:
                self._arm_stop(net, member, eid, entry, remaining)
                return
            if timer := entry.pop('stop_timer', None):
                timer.cancel()
            progress.update(net, eid, status='正在停止', stop_deadline=None)
            if 'cancel' not in entry:
                self.stop_round(member)
                return
            self._cancel(member, entry).set()
            if entry.get('progress_job'):
                entry['progress_job']['stopped'].set()
            self._clear_abandoned_claims(member, entry)
            with self.net.lock:
                self.net.db.execute("UPDATE progress_inbox SET status='待确认' WHERE status='排队中' AND execution=?", (eid,))

    def interjection_target(self, member, eid):
        row = progress.get(self.net, eid)
        if not row or row['member'] != member:
            raise ValueError('没有这位成员的执行记录。')
        if row['project'] and not self.registered(row['project']):
            raise ValueError('原项目已不在清单里，请重新安排。')
        return row

    def interject(self, member, eid, text, request_id=None, *, uploads=None):
        uploads = uploads or {}
        text = str(text or '').strip() or (attachments.ALONE if uploads else '')
        if not text:
            raise ValueError('插话内容是空的。')
        request_id = str(request_id or uuid.uuid4().hex)
        with self.busy_lock, self.net.lock:
            old = self.net.db.execute('SELECT * FROM progress_inbox WHERE id=?', (request_id,)).fetchone()
            if old:
                ids = dict.fromkeys(r[0] for r in self.net.db.execute(
                    'SELECT upload FROM progress_inbox_files WHERE request=? ORDER BY position', (request_id,)))
                if (old['member'] != member or old['execution'] != eid or old['text'] != progress.scrub(text)
                        or list(ids) != list(uploads)):
                    raise ValueError('这次发送编号已经用于另一条插话。')
                return {'ok': True, 'id': request_id, 'status': old['status']}
            if None in uploads.values():
                raise ValueError('附件已失效，请重新添加。')
            attachments.check_limits(list(uploads.values()))
            entry = self._execution_entry(member, eid)
            row = self.interjection_target(member, eid)
            if not entry or entry.get('execution_id') != eid or row['ended'] is not None:
                return {'ok': True, 'status': '普通消息', 'member': member, 'lane': lanes.run_lane(self.net, row),
                        'notice': '她已经做完了，作为普通消息发给她'}
            db = self.net.db
            db.execute('SAVEPOINT queue_interjection')
            try:
                db.execute('INSERT INTO progress_inbox(id,member,execution,project,text,created) VALUES(?,?,?,?,?,?)',
                           (request_id, member, eid, row['project'], progress.scrub(text), time.time()))
                position = 0
                for key, item in uploads.items():
                    files = item.frames if item.kind == 'video' else [(item.name, item.raw, item.kind)]
                    for name, raw, kind in files:
                        position += 1
                        db.execute('INSERT INTO progress_inbox_files VALUES(?,?,?,?,?,?)',
                                   (request_id, position, key, name, kind, self.net.protector.seal(raw)))
            except Exception:
                db.execute('ROLLBACK TO queue_interjection')
                raise
            finally:
                db.execute('RELEASE queue_interjection')
        return {'ok': True, 'id': request_id, 'status': '排队中'}

    def resolve_interjection(self, request_id, delete=False):
        with self.busy_lock, self.net.lock:
            row = self.net.db.execute('SELECT * FROM progress_inbox WHERE id=?', (request_id,)).fetchone()
            if not row or row['status'] != '待确认':
                raise ValueError('这条插话已经处理，请刷新面板。')
            if delete:
                _finish_interjection(self.net, request_id, '已删除')
                return {'ok': True}
            member = row['member']
            if member not in self.enabled or member not in self.members or self.call_stop.is_set():
                raise ValueError('请先启用这位成员并恢复运行，再重新送出。')
            if row['project'] and not self.registered(row['project']):
                raise ValueError('原项目已不在清单里，请重新安排。')
            original = progress.get(self.net, row['execution'])
            lane = lanes.run_lane(self.net, original)
            entry = self._execution_entry(member, row['execution'])
            if entry is None:
                candidates = [task for task in self._live_tasks(member)
                              if self._task_lane(task) == lane and task.get('progress_kind', 'chat') != 'review']
                entry = candidates[0] if len(candidates) == 1 else None
            eid = (entry or {}).get('execution_id')
            if entry and (not eid or progress.get(self.net, eid)['project'] != row['project']):
                raise ValueError('她正在另一个项目里工作，请等这一轮结束后再送出。')
            self.net.db.execute('UPDATE progress_inbox SET status=?,execution=? WHERE id=?',
                                ('排队中' if entry else '重新送出', eid or row['execution'], request_id))
            self._deliver_interjection(member)
        return {'ok': True}

    def _deliver_interjection(self, member):
        # Queue text outside originals until delivery: nothing else can answer it a second time.
        with self.busy_lock, self.net.lock:
            if member in self.busy:
                return
            if member not in self.enabled or self.call_stop.is_set():
                self.net.db.execute("UPDATE progress_inbox SET status='待确认' WHERE member=? AND status IN ('排队中','重新送出')", (member,))
                return
            self.net.db.execute("UPDATE progress_inbox SET status='待确认' WHERE member=? AND status='排队中' "
                                "AND execution IN (SELECT id FROM executions WHERE status IN ('正在停止','已停止'))",
                                (member,))
            row = self.net.db.execute("SELECT * FROM progress_inbox WHERE member=? AND status IN ('排队中','重新送出') ORDER BY created LIMIT 1",
                                      (member,)).fetchone()
            if not row:
                return
            if row['project'] and not self.registered(row['project']):
                self.net.db.execute("UPDATE progress_inbox SET status='待确认' WHERE id=?", (row['id'],))
                return
            # after her round: still in the side thread of the work it was said to (lanes.py)
            run = progress.get(self.net, row['execution']) if row['execution'] else None
            lane = lanes.run_lane(self.net, run)
            try:
                items = _queued_files(self.net, row['id'])
                user_id = _record_interjection(self, row, lane, items)
            except Exception:
                # No dispatch yet. Only an explicit retry may finish saving and start the round.
                self.net.db.execute("UPDATE progress_inbox SET status='待确认' WHERE id=?", (row['id'],))
                return
            self.net.db.execute("UPDATE progress_inbox SET status='已安排' WHERE id=?", (row['id'],))
            entry = self._register_task(member, {'since': user_id, 'task': row['text'], 'started': time.time(),
                                                'images': [(a.name, a.raw, a.kind) for a in items if a.is_image],
                                                'progress_parent': row['execution'], 'lane': lane})
        def work():
            with self._task_scope({member: entry}):
                # Held (_space_thread) until its inbox row says how it went: _round frees her first (Codex review 2026-11-22).
                try:
                    self._taken({member: entry})
                    _show_interjection(self, row, user_id, lane, items)
                    recent, sizes = self.history(lane)
                    guests = self.joins_work()
                    results = self._round(row['text'], [member], user_id, recent, sizes, attached=attachments.prompt_block(items))
                    self._guest_keep(user_id, guests, results)  # a new line of the user's: kept with the answer
                    with self.net.lock:
                        _finish_interjection(self.net, row['id'], '已送达' if results.get(member, {}).get('id') else '待确认')
                    self.on_event('interjection_done', {'id': row['id'], 'member': member})
                except Exception:
                    with self.net.lock:
                        self.net.db.execute("UPDATE progress_inbox SET status='待确认' WHERE id=?", (row['id'],))
                    self.on_event('notice', {'member': member, 'text': '这条插话未能确认送达，请查看进行中面板。'})
                finally:
                    self._free(member, entry)
        self._space_thread(self._in(row['project'], work), name='leswi-interjection')

    def lane_waiting(self, member):
        """Messages for her said in another side thread while she was busy (routing._send), oldest first. Kept per
        space: their ids are that space's originals, so another space never takes them (GPT review 2026-11-19)."""
        spaces = self.__dict__.setdefault('_lane_waiting', {})
        return spaces.setdefault(getattr(self, 'space_id', None), {}).setdefault(member, [])

    def cancel_lane_waiting(self, member, user_id):
        if not isinstance(member, str) or member not in self.members or type(user_id) is not int:
            raise ValueError('没有这条排队消息。')
        with self.busy_lock:
            waiting = self.lane_waiting(member)
            item = next((item for item in waiting if item['user_id'] == user_id), None)
            if item is None:
                raise ValueError('这条消息已不在队列里。')
            self.dispatch_event(user_id, member, '分派', '已按要求停止')
            waiting.remove(item)
        return {'ok': True}

    def _deliver_all_lane_waiting(self):
        """Back in a space: whoever is free there answers what waited for her."""
        for member in list(self.__dict__.get('_lane_waiting', {}).get(getattr(self, 'space_id', None), {})):
            self._deliver_lane_waiting(member)

    def _deliver_lane_waiting(self, member):
        """Start each message that now has room, keeping messages in one lane in order."""
        with self.busy_lock:
            waiting = self.lane_waiting(member)
            if self.call_stop.is_set():
                return
            for item in waiting[:]:
                if not self._task_available(member, item['lane'], parallel=item.get('parallel', False)):
                    continue
                waiting.remove(item)
                if member not in self.enabled:
                    self.on_event('notice', {'lane': item['lane'], 'text': f'{self.label(member)} 已停用，排着的那条没有送出。'})
                    return
                entry = self._register_task(member, {'since': item['user_id'], 'task': item['text'][:200], 'started': time.time(),
                                                    'images': item['images'], 'shared_images': item['shared'], 'lane': item['lane'],
                                                    'progress_parent': item.get('progress_parent'),
                                                    'parallel_plan': item.get('parallel_plan'),
                                                    'project_action': item.get('project_action')})
                entry['project_text'] = item['text']
                entry['life_waiting'] = item.get('life_waiting')
                self._space_thread(self._in(item['project'], self._run_lane_waiting), member, item, entry, name='leswi-lane-waiting')

    def _send_history(self, lane, original):
        recent, sizes = self.history(lane)
        if original:
            # A retried or queued interjection already has its own line. It goes in the current prompt only.
            recent = [line for line in recent if line.original != original]
            sizes = {'count': len(recent), 'chars': sum(map(len, recent))}
        return recent, sizes

    def _run_lane_waiting(self, member, item, entry):
        with self._task_scope({member: entry}):
            try:
                self._taken({member: entry})
                self.dispatch_event(item['user_id'], member, '分派', '排队后调用')
                recent, sizes = self._send_history(item['lane'], item['user_id'] if item.get('interjection') else None)
                text = item['text'] if item.get('has_files') else self._merge_life_messages(member, item['lane'], item['text'])
                results = self._round(text, [member], item['user_id'], recent, sizes, item['attached'])
                # A regular queued message already went home in routing._send. A card response goes with the reply.
                self._guest_keep(item['user_id'], item.get('guests', []), results, with_user=item.get('keep_user', False))
            finally:
                self._free(member, entry)

    def _call_receipt(self, context, status=None):
        """Use the existing execution metadata as the receipt; untracked calls are session-local only."""
        parent, call_id = context.get('parent'), context.get('id')
        if not call_id:
            return ''
        row = progress.get(self.net, parent) if parent else None
        meta = json.loads(row['metadata']) if row else {}
        if row:
            if status is not None:
                fields = {'handoff_id': call_id, 'handoff_status': status}
                if meta.get('halt_reason') == '排队等待' and status != '等待':
                    fields.update(halt_reason='', halt_detail='')
                progress.metadata(self.net, parent, **fields)
                return status
            if meta.get('handoff_id') == call_id:
                return meta.get('handoff_status', '')
            # A new review replaced this receipt; never replay its old queue item.
            return '已取消' if context.get('chat_review') and not context.get('relay') and meta.get('handoff_id') else ''
        if not hasattr(self, '_call_receipts'):
            self._call_receipts = {}
        key = (self.space_id, call_id)
        if status is not None:
            self._call_receipts[key] = status
        return self._call_receipts.get(key, '')

    def _dispatch_chat_review(self, row, reviewer, lane, user_id, delivery):
        meta = json.loads(row['metadata'])
        author = row['member']
        authors = list(dict.fromkeys([author, *(meta.get('call_authors') or [])]))
        if reviewer in authors:
            return '这位成员参与了交付，请点名其他成员验收。'
        what = (f"用户请你验收 {self.label(author)} 的交付。请核对并把结论告诉用户。"
                f"如果上文只有进度或讨论，请说明没有可验收的成果。\n\n[本项交付]\n{delivery[:8000]}")
        context = {'user_dispatch': True, 'chat_review': True, 'pinned': True, 'kind': 'review',
                   'readonly': not getattr(self.members[reviewer], 'can_change_files', False),
                   'delivery_only': not any((meta.get('observed_changes') or meta.get('changes') or {}).values()),
                   'authors': authors, 'lane': lane, 'parent': row['id'], 'after': user_id, 'project': row['project'],
                   'task': f"验收 {self.label(author)} 的交付"}
        if receipt := meta.get('handoff_id'):
            status = meta.get('handoff_status')
            if meta.get('review_handoff') and status == '已停止':
                # Only an explicit new request can replace the stopped review. Keep relay sheets and
                # reviews already continued from the progress panel on their own paths.
                with self.net.lock:
                    stopped = self.net.db.execute(
                        "SELECT id, member FROM executions WHERE parent=? AND kind='review' AND status='已停止' "
                        "AND ended IS NOT NULL AND json_extract(metadata,'$.incoming_handoff_id')=? "
                        "AND json_extract(metadata,'$.relay_review') IS NULL "
                        "AND json_extract(metadata,'$.resumed_execution') IS NULL "
                        "AND NOT coalesce(json_extract(metadata,'$.safety_blocked'),0)",
                        (row['id'], receipt)).fetchone()
                if not stopped or any(e.get('resume_of') == stopped['id'] for e in self._live_tasks(stopped['member'])):
                    return f'{self.label(author)} 的上次验收已停止，请查看后续进度。'
                context['resume_of'] = stopped['id']
            elif meta.get('review_handoff') and status == '等待' and meta.get('halt_reason') == '次数到了':
                for call_id, held in self.held_calls.items():
                    if held[4] == self.space_id and (held[7] or {}).get('id') == receipt:
                        try:
                            self.resume_call(call_id, member=reviewer, chat_review=(what, context))
                        except ValueError as exc:
                            return str(exc)
                        return ''
                # After restart the held card can be gone even though its unstarted receipt is still recorded.
            else:
                return f'{self.label(author)} 的交付已有安排，请查看接力状态。'
            progress.metadata(self.net, row['id'], handoff_id=None, handoff_status='', halt_reason='', halt_detail='')
        with self._task_scope({author: {'cancel': threading.Event()}}):
            self._take_call(author, reviewer, what, context=context)
            self._deliver_calls(author)
        return ''

    def _resume_review_material(self, member, entry):
        if entry.get('progress_kind') != 'review':
            return ''
        source = progress.get(self.net, entry['review_source']) if entry.get('review_source') else None
        report = ''
        if source and source['project'] == self.project():
            author = json.loads(source['metadata'])
            checkpoint = author.get('checkpoint') or author.get('build') or {}
            if author.get('review_handoff'):
                entry['call_authors'] = author.get('call_authors') or [source['member']]
                report = '[原交付报告]\n' + (author.get('reply') or '') + '\n\n'
                if checkpoint.get('before'):
                    entry['review_diff'] = self._review_diff(source, checkpoint)
        return report + self._review_note(member, entry)

    def resume_execution(self, eid):
        with self.busy_lock:
            row = progress.get(self.net, eid)
            if not row or row['status'] not in ('已停止', '失败', '中断待核实') or row['ended'] is None:
                raise ValueError('这一轮没有停止，或者已经在继续。')
            member = row['member']
            meta = json.loads(row['metadata'])
            if meta.get('safety_blocked'):
                raise ValueError('这轮因工具安全检查结束，无法重复执行。')
            if meta.get('relay') and row['user_id']:
                relay_resume.offer(self, *meta['relay'], row['user_id'])
                return {'ok': True, 'member': member, 'parent': eid}
            if member not in self.enabled or member not in self.members or member in self.busy:
                raise ValueError('这位成员现在不可用或正在忙。')
            project = row['project'] or ''
            conversational = row['kind'] in ('chat', 'review')
            if (project and not self.registered(project)) or (not project and not conversational):
                raise ValueError('原来的项目已不在清单里，请重新选择项目。')
            if any(j.get('progress_parent') == eid for j in self.assignment_jobs):
                raise ValueError('已经安排接着做，不用重复点击。')
            if meta.get('resumed_execution'):
                raise ValueError('已经为这次执行开过新一轮，请查看后续那一轮。')
            if (row['kind'] == 'review' and row['status'] == '已停止' and row['parent']
                    and meta.get('incoming_handoff_id') and not meta.get('relay_review')):
                # A chat retry can be queued before its execution exists.
                receipt = {'parent': row['parent'], 'id': meta['incoming_handoff_id'], 'chat_review': True}
                if self._call_receipt(receipt) == '已取消':
                    raise ValueError('已经安排了新的验收，请查看后续进度。')
            record = meta.get('build') or {}
            user_id = row['user_id']
            if not user_id and project:
                with self.net.lock:
                    user_id = self.net.db.execute("SELECT max(id) FROM originals WHERE speaker='user'").fetchone()[0]
            if not user_id:
                raise ValueError('没有找到原来的用户任务，请重新发给这位成员。')
            english = self.prompt_english()
            text = ((f'[Resume] Original task: {row["task"]}\nRecorded changes: ' if english else
                     f'[接着做] 原来的任务：{row["task"]}\n软件记录的改动：')
                    + progress.dumps(meta.get('changes')) + ('\nCheckpoints: ' if english else '\n存档点：')
                    + progress.dumps({k: record.get(k) for k in ('id', 'before', 'after', 'shared')})
                    + ('\nStart a fresh round using the existing changes. Check the current files before continuing.'
                       if english else '\n重新开一轮，带上已做的改动。先核对实际文件，再接着做。'))
            if conversational:
                lane = lanes.lane_of(self.net, user_id)
                images = []
                if not project:
                    original = self.net.care_original_text(user_id)
                    if not original:
                        raise ValueError('没有找到原来的用户任务，请重新发给这位成员。')
                    text = ('[Resume] Please continue this request:\n' if english else '[接着做] 请继续完成这条请求：\n') + original
                    images = [(name, raw, image_kind(raw)) for _, name, raw in self._kept_pictures(user_id)]
                readonly = row['kind'] != 'review' or not project or bool(meta.get('project_readonly'))
                entry = self._register_task(member, {'since': user_id, 'task': row['task'], 'started': time.time(),
                                                    'images': images, 'lane': lane, 'progress_parent': eid, 'progress_kind': row['kind'],
                                                    'resume_of': eid, 'project_readonly': readonly})
                # Keep the author's reference across retries, even when the reviewer has her own checkpoint.
                if project and row['kind'] == 'review' and not meta.get('relay_review'):
                    entry['review_source'] = meta.get('review_source') or row['parent']
                def work():
                    with self._task_scope({member: entry}):
                        try:
                            self._taken({member: entry})
                            recent, sizes = self.history(lane)
                            self._round(text, [member], user_id, recent, sizes, attached=self._resume_review_material(member, entry),
                                        change=self.change_plan('', []))
                        finally:
                            self._free(member, entry)
                self._space_thread(self._in(project, work))  # an empty project stays empty even if the space now has one
                return {'ok': True, 'member': member, 'parent': eid}
            if not getattr(self.members[member], 'can_change_files', False):
                raise ValueError('这位成员现在不能动手改文件，请重新安排。')
            job = {'ticket': (member, None), 'needs': [], 'project': row['project'], 'progress_parent': eid,
                   'done': threading.Event(), 'stopped': threading.Event(), 'ok': False, 'what': row['task']}
            if record.get('id') and any(e.get('build_id') == record['id'] and e.get('space_id') == self.space_id
                                        for e in self.unfinished_changes()):
                job['unfinished'] = record['id']
            self.assignment_jobs.append(job)
            self.claim_queue.append(job['ticket'])
            self._space_thread(self._in(row['project'], self.continue_build), member, text, row['task'], user_id, None, job)
        return {'ok': True, 'member': member, 'parent': eid}
