"""Build requests, assignments and review handoffs."""
import copy
import json
import os
import tempfile
import threading
import time
import uuid
from functools import partial
from . import build
from . import lanes
from . import memory_tools
from . import release
from . import relay, relay_resume
from . import progress
from .calls import MAX_REWORK, review_how
from .attachments import MAX_IMAGES
from .attachments import image_kind
from .checkpoint import MAX_FILE
from .paths import APP_DATA

class JobsMixin:
    def _write_owner(self, member, entry=None):
        entry = self._task_entry(member) if entry is None else entry
        return (entry or {}).get('write_owner') or member

    @staticmethod
    def _claim_member(owner):
        return owner[0] if isinstance(owner, tuple) else owner

    def _claim_builder(self, chosen, files=None, wait=False, job=None, blocked=None):
        """Disjoint files may run together. Unknown scope is exclusive; conflicts wait cancellably.
        blocked: a dict that gets the line telling her she was held back, when she does not wait."""
        if not chosen:
            return None
        project = (job or {}).get('project') or self.project()
        files = build.claim_paths(project, files)
        root = self.project_key(project)
        entry = self._task_entry(chosen)
        owner = self._write_owner(chosen, entry)
        cancelled = self._cancel(chosen, entry)
        announced = False
        ticket = job['ticket'] if job else (chosen, files)
        with self.busy_lock:
            if job is None:
                self.claim_queue.append(ticket)
                self.ticket_roots[id(ticket)] = root
        try:
            while True:
                with self.busy_lock, self.project_claim_lock:
                    if cancelled.is_set() or (job and (job['stopped'].is_set() or job['done'].is_set())):
                        return None
                    earlier = self.claim_queue[:next(i for i, t in enumerate(self.claim_queue) if t is ticket)]
                    held = [(key, paths, self.claim_roots.get(key)) for key, paths in self.file_claims.items()]
                    held += [(m, paths, self._ticket_root(t)) for t in earlier for m, paths in [t]]
                    if self.building and self.building not in self.file_claims:
                        held.append((self.building, None, self.claim_roots.get(self.building)))
                    if files is not None:
                        held += [(key, None, self.writer_roots.get(key)) for key in self.writers
                                 if self.file_claims.get(key) is None]
                    conflict = next(((key, paths) for key, paths, where in held
                                     if key == owner or (self._same_root(where, root) and self._claims_overlap(paths, files))), None)
                    if not conflict:
                        # Separate rooms cannot share a project's checkpoint and change tracking.
                        conflict = next(((key, None) for room in self.open_rooms() if room is not self
                                         for key in room.file_claims if self._same_root(room.claim_roots.get(key), root)), None)
                    holder, held_files = (self._claim_member(conflict[0]), conflict[1]) if conflict else (None, None)
                    publishing = self.release_pending > 0 or release.publishing(self.release_home)
                    if not holder and not publishing:
                        if job and job.get('edited_leg') and not self._relay_edit_allowed(job):
                            return None
                        if entry is not None and job and job.get('waited_for'):
                            entry.setdefault('build_waits', []).extend(job['waited_for'])
                        self.file_claims[owner] = files
                        self.claim_roots[owner] = root
                        self.claim_activity[owner] = {'worker': threading.current_thread(), 'updated': time.monotonic(),
                                                      'entry': entry}
                        if files is None:
                            self.building = self.building or owner
                        return chosen
                    conflicts = [p for p in files if self._claims_overlap([p], held_files)] if files else held_files
                    self._show_write_wait(entry, holder, conflicts, publishing)
                if not announced:
                    with self.busy_lock:
                        if entry is not None:
                            entry.setdefault('build_waits', []).append(
                                '发布' if publishing else self.label(holder) + '（文件排队）')
                    self.on_event('build_blocked', {'member': chosen, 'holder': holder,
                        **({'lane': self._task_lane(entry)} if entry is not None else {}),
                        'text': '正在等待或准备发布，暂停接收新的文件认领。' if publishing else
                                f'{self.label(holder)} 正在改项目或排队，{self.label(chosen)} 等待认领文件释放。' if wait else
                                f'{self.label(holder)} 正在改项目，等它改完再让 {self.label(chosen)} 动手。本轮只讨论。'})
                    announced = True
                if not wait:
                    if blocked is not None:  # so the one held back is told in her own prompt, not only the window
                        blocked['text'] = ('[被挡住] 我这轮本来可以改项目，但软件正在准备发布，我被挡住了，这轮改不了文件。'
                                           if publishing else
                                           '[被挡住] 我这轮本来可以改项目，但我上一件改动还没结束，项目还在我手上，这轮改不了文件。'
                                           if holder == chosen else
                                           f'[被挡住] 我这轮本来可以改项目，但 {self.label(holder)} 正拿着项目，我被挡住了，这轮改不了文件。')
                    return None
                self._warn_stalled_claims()
                cancelled.wait(0.1)
        finally:
            with self.busy_lock:
                self.claim_queue[:] = [t for t in self.claim_queue if t is not ticket]
                self.ticket_roots.pop(id(ticket), None)
                if entry is not None:
                    if entry.get('execution_id') and (entry.get('progress_waits') or entry.get('build_waits')):
                        progress.leave_queue(self.net, entry['execution_id'], waits=entry.get('build_waits'))
                    if wait or not announced:
                        entry.pop('progress_waits', None)

    def _show_write_wait(self, entry, holder, files=None, publishing=False):
        if entry is not None:
            previous = (entry.get('progress_waits') or [{}])[0]
            since = previous.get('since', time.time())
            if not previous and entry.get('execution_id'):
                progress.metadata(self.net, entry['execution_id'], queue_since=since)
            entry['progress_waits'] = [{'holder': holder, 'files': files, 'reason': '发布' if publishing else '文件排队',
                                        'since': since}]

    def _ticket_root(self, ticket):
        """The project a queued ticket is for; None (unknown) counts as the same project, to be safe."""
        job = next((j for j in self.assignment_jobs if j['ticket'] is ticket), None)
        if job and job.get('project'):
            return self.project_key(job['project'])
        return self.ticket_roots.get(id(ticket))

    @staticmethod
    def _same_root(left, right):
        return not left or not right or left == right

    @staticmethod
    def _claims_overlap(left, right):
        if left is None or right is None:
            return True
        return any(a == b or a.startswith(b + '/') or b.startswith(a + '/')
                   for a in (p.casefold() for p in left) for b in (p.casefold() for p in right))

    def _release_claim(self, member, entry=None):
        owner = self._write_owner(member, entry)
        with self.busy_lock, self.project_claim_lock:
            self.file_claims.pop(owner, None)
            self.claim_roots.pop(owner, None)
            self.claim_activity.pop(owner, None)
            if self.building == owner:  # Follow the next whole-project claim, if any.
                self.building = next((key for key, scope in self.file_claims.items() if scope is None), None)

    def _warn_stalled_claims(self):
        """Only report dead threads, not quiet ones. Claims stay held for manual release (user 2026-11-06)."""
        with self.busy_lock:
            for owner, state in self.claim_activity.items():
                if not state.get('warned') and not state['worker'].is_alive():
                    state['warned'] = True
                    self.on_event('notice', {'text': f'{self.label(self._claim_member(owner))} 的动手任务已经停了：调用中断。'
                                   '文件认领仍保留；请手动点停止来释放，避免两人同时写入。'})

    def _clear_abandoned_claims(self, member, entry=None):
        for owner, state in list(self.claim_activity.items()):
            if (self._claim_member(owner) != member or state['worker'].is_alive()
                    or (entry is not None and state['entry'] is not entry)):
                continue
            held = state['entry']
            self._release_claim(member, held if held is not None else {})
            if held is not None:
                self._free(member, held)

    def _offer_build(self, member, what, text, user_id, files=None, job=None, switch_task=None, *, require_confirmation=False):
        """Offer a card, or start at once when maximum permissions or a prior click permits it."""
        scope = '（认领文件：' + '、'.join(files) + '）' if files else ''
        if not require_confirmation and (self.starts_directly(member) or (job or {}).get('unfinished')):
            # unfinished: the user clicked 接着做完 on that half-done change; the click is the go-ahead
            reason = '你点了接着做完，直接开始。' if (job or {}).get('unfinished') else '开着最大权限，直接开工。'
            self.on_event('notice', {'member': member, 'text': f'{self.label(member)} 要动手：{build.shown_what(what)}{scope}（' + reason.rstrip('。') + '）'})
            # held until the build is done: its line ids, attachments and records are this space's (Codex review 2026-11-22)
            run = self.continue_build if switch_task is None else partial(self.continue_build, switch_task=switch_task)
            self._space_thread(self._carry(run), member, text, what, user_id, files, job)
            return None
        rid = uuid.uuid4().hex[:10]
        self.build_requests[rid] = {'id': rid, 'member': member, 'label': self.label(member), 'what': what,
                                    'text': text, 'user_id': user_id, 'files': files,
                                    'project': (job or {}).get('project') or self.project()}
        if switch_task is not None:
            self.build_requests[rid]['switch_task'] = switch_task
        if job:
            job['request'] = rid
            self._drop_assignment_ticket(job)  # A permission card must not hold files while waiting.
        self.on_event('build_request', dict(self._public_build_card(self.build_requests[rid]), what=build.shown_what(what) + scope))
        return rid

    @staticmethod
    def _public_build_card(request):
        return {k: v for k, v in request.items() if k not in ('text', 'team', 'switch_task', 'external_write')}

    def _external_write(self, gate, target, tool, inputs):
        member = gate.member
        user_id = (gate.entry or {}).get('since')
        if not user_id or target.is_relative_to(APP_DATA.resolve()):
            return '无法确认项目外的文件，本轮未写入。'
        direct = self.starts_directly(member)
        if direct and (reason := gate.authorize()):
            return reason
        root = next((parent for parent in target.parents if parent.is_dir()), None)
        if root is None:
            raise ValueError('找不到这个文件所在的本地目录。')
        [file] = build.claim_paths(root, [target.relative_to(root).as_posix()])
        before = None
        if target.exists():
            if not target.is_file() or target.stat().st_size > MAX_FILE:
                raise ValueError('目标不是可完整存档的文件。')
            before = target.read_bytes()
        if tool == 'Edit':
            old, new = inputs.get('old_string'), inputs.get('new_string')
            if before is None or not isinstance(old, str) or not old or not isinstance(new, str):
                raise ValueError('没有可核对的原文和替换内容。')
            original = before.decode('utf-8')
            count = original.count(old)
            replace_all = inputs.get('replace_all') is True
            if not count or count != 1 and not replace_all:
                raise ValueError('待替换的原文不存在或有多处。')
            content = original.replace(old, new, -1 if replace_all else 1)
        else:
            content = inputs.get('content')
        if not isinstance(content, str):
            raise ValueError('缺少要写入的文本。')
        data = content.encode('utf-8')
        if len(data) > MAX_FILE:
            raise ValueError('要写入的文件超过可完整存档的大小。')
        action = '新建' if before is None else '修改'
        request = {'member': member, 'label': self.label(member), 'user_id': user_id,
                   'project': str(root), 'what': f'{action}项目外文件「{target}」。本次只授权并存档这个文件。',
                   'external_write': {'target': target, 'file': file, 'before': before, 'data': data}}
        if direct:
            # Complete the requested write here; the native hook must not execute it a second time.
            return self._run_external_write(request, cancelled=gate.cancelled, parent=gate.entry.get('execution_id'))
        with self.busy_lock:
            if not any(card.get('user_id') == user_id and card.get('external_write', {}).get('target') == target
                       for card in self.build_requests.values()):
                rid = request['id'] = uuid.uuid4().hex[:10]
                self.build_requests[rid] = request
                self.on_event('build_request', self._public_build_card(request))
            gate.entry['external_approval'] = True
        return '已在界面显示实际目标和写入确认卡，请等用户确认。'

    def _run_external_write(self, request, *, cancelled=None, parent=None):
        member, write = request['member'], request['external_write']
        target = write['target']
        lane = lanes.lane_of(self.net, request['user_id'])
        with self.busy_lock:
            if member not in self.enabled or self.call_stop.is_set():
                notice = '成员暂不可用，未写入目标文件。'
                self.on_event('notice', {'text': notice, 'lane': lane})
                return notice
            entry = {'since': request['user_id'], 'task': request['what'], 'started': time.time(), 'lane': lane,
                     'progress_kind': 'build', 'write_owner': (member, object())}
            if not parent:
                self._register_task(member, entry)
            if cancelled is not None:
                entry['cancel'] = cancelled
        with self.pinned(request['project']), self._task_scope({member: entry}):
            if parent:
                # Keep the file checkpoint with this round without starting another member task.
                entry['execution_id'] = progress.create(self.net, member, self.project(), entry['task'], entry['since'],
                                                        kind='build', parent=parent, metadata={'lane': lane}, started=entry['started'])
            else:
                self._taken({member: entry})
            eid = entry['execution_id']
            outcome = {'execution_id': eid}
            try:
                if not self._claim_builder(member, [write['file']], wait=True):
                    raise RuntimeError('已停止，尚未写入。')
                with self.merge_lock:
                    self._check_external_write(write)
                    state, problem = self._begin_change(member, request['what'], request['what'], True, True,
                                                        complete_checkpoint=True, scoped=True, file_scope=write['file'])
                    if state is None:
                        raise RuntimeError(str(problem.get('error') or '当前无法建立存档。'))
                    try:
                        if self._cancel(member, entry).is_set():
                            raise RuntimeError('已停止，尚未写入。')
                        self._write_external_file(write)
                    except (OSError, RuntimeError) as error:
                        outcome['error'] = error
                    finally:
                        self._end_change(state, outcome, quiet=True)
                if 'error' in outcome:
                    raise outcome['error']
                if outcome.get('build', {}).get('problem'):
                    raise RuntimeError(outcome['build']['problem'])
                entry['progress_status'] = '完成'
                notice = f'已写入并核对存档：{target}'
                progress.metadata(self.net, eid, reply=notice, changes=outcome.get('build', {}).get('changes', {}))
            except (OSError, RuntimeError, ValueError) as error:
                entry['progress_status'] = '失败'
                notice = '项目外文件操作未完成：' + str(error)
            finally:
                self._release_claim(member, entry)
                if parent:
                    status = '已停止' if self._cancel(member, entry).is_set() else entry.get('progress_status', '失败')
                    progress.finish(self.net, eid, status)
                else:
                    self._free(member, entry)
            self.on_event('notice', {'member': member, 'text': notice, 'lane': lane})
            return notice

    @staticmethod
    def _check_external_write(write):
        target = write['target']
        if target.resolve() != target:
            raise RuntimeError('实际文件路径已变，请重新确认。')
        if write['before'] is None:
            if target.exists():
                raise RuntimeError('目标文件已存在，请重新确认。')
        elif not target.is_file() or target.stat().st_size > MAX_FILE or target.read_bytes() != write['before']:
            raise RuntimeError('目标文件已有变化，请重新核对后申请。')

    def _write_external_file(self, write):
        target = write['target']
        self._check_external_write(write)
        target.parent.mkdir(parents=True, exist_ok=True)
        if write['before'] is None:
            with target.open('xb') as file:
                file.write(write['data'])
            return
        staged = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
        try:
            with staged:
                staged.write(write['data'])
            self._check_external_write(write)
            os.replace(staged.name, target)
        finally:
            if os.path.exists(staged.name):
                os.unlink(staged.name)

    def build_request_cards(self):
        """The waiting cards for the window after a reload, shown as when they were first offered."""
        return [dict(self._public_build_card(r), **({'what': build.shown_what(r['what'])} if 'what' in r else {}))
                for r in self.build_requests.values()]

    def answer_build(self, rid, accept):
        """Apply the user's choice on the card identified by rid."""
        with self.busy_lock:
            request = self.build_requests.get(rid)
            if not request:
                raise KeyError('这个请求已经处理过了。')
            if request.get('team_choice') and accept:
                raise ValueError('请先选择一个方案。')
            if accept and request.get('team_plan') and request['project'] and not self.registered(request['project']):
                raise ValueError('这张分工单的项目已移出，请重新规划。')
            self.build_requests.pop(rid)
            if request.get('external_write'):
                if accept:
                    try:
                        self._space_thread(self._run_external_write, request)
                    except Exception:
                        self.build_requests[rid] = request
                        raise
                return self._public_build_card(request)
            if request.get('team_choice'):
                self._save_relay_requests()
                return request
            if 'relay_items' in request:
                self._save_relay_requests()
                if accept:
                    # the plan's own project, whatever the default is now; gone from the list: not started
                    if request['project'] and not self.registered(request['project']):
                        self.on_event('notice', {'text': '接力没有执行：它要改的项目已不在项目清单里，请重新确认接力单。'})
                        return request
                    with self.pinned(request['project']):
                        try:
                            self._offer_assignments(request['relay_items'], request['invited'], request['text'],
                                                    request['user_id'], confirmed=True, team=bool(request.get('team_plan')),
                                                    resume=request.get('resume'))
                        except ValueError:
                            self.build_requests[rid] = request
                            self._save_relay_requests()
                            raise
                return request
            job = next((j for j in self.assignment_jobs if j.get('request') == rid), None)
            switch_task = request.get('switch_task')
            if accept and not (job and job['done'].is_set()):
                try:
                    if job:
                        # A prerequisite must rejoin ahead of its waiting dependants, or approval deadlocks.
                        def depends(candidate):
                            return any(need is job or depends(need) for need in candidate['needs'])
                        tickets = {id(j['ticket']) for j in self.assignment_jobs if depends(j)}
                        position = next((i for i, t in enumerate(self.claim_queue) if id(t) in tickets), len(self.claim_queue))
                        self.claim_queue.insert(position, job['ticket'])
                    run = self.continue_build if switch_task is None else partial(self.continue_build, switch_task=switch_task)
                    self._space_thread(self._in(request.get('project', self.project()), run),
                                       request['member'], request['text'], request['what'], request['user_id'], request.get('files'), job)
                except Exception:
                    if job:
                        self._finish_assignment(job)
                    if switch_task is not None:
                        switch_task['status'] = ''
                    raise
            elif job:
                self._finish_assignment(job)
            elif switch_task is not None:
                switch_task['status'] = ''
            return request

    def continue_build(self, member, text, what, user_id, files=None, job=None, switch_task=None):
        """Runs on the job's own project (or, without one, the project this thread was started on)."""
        result = None
        try:
            with self.pinned(job['project'] if job else self.project()):
                if job is None and self.project() and not self.registered(self.project()):
                    self.on_event('notice', {'member': member, 'text': f'{self.label(member)} 没有动手：要改的项目已不在项目清单里。'})
                    return None
                result = self._continue_job(member, text, what, user_id, files, job)
                return result
        finally:
            if switch_task is not None:
                reply = (result or {}).get(member, {})
                built = reply.get('build')
                finished = (reply.get('id') and built and not built.get('problem') and not reply.get('switch')
                            and not (reply.get('relay_result') or {}).get('需拍板'))
                with self.busy_lock:
                    switch_task['status'] = '完成' if finished else ''

    def _continue_job(self, member, text, what, user_id, files=None, job=None):
        if job is None:
            return self._continue_build(member, text, what, user_id, files)
        try:
            for dependency in job['needs']:
                if not dependency['done'].is_set():
                    job.setdefault('waited_for', []).append(self.label(dependency['ticket'][0]) + '（前置任务）')
                    self.on_event('build_blocked', {'member': member, 'holder': dependency['ticket'][0],
                                  'text': f'{self.label(member)} 等待前置任务成功完成并合回，尚未调用。'})
                while not job['stopped'].is_set() and not dependency['done'].wait(0.1):
                    pass
                if job['stopped'].is_set():
                    return None
                if not dependency['ok']:
                    self.on_event('notice', {'member': member, 'text': f'{self.label(member)} 的任务已暂停：'
                                  f'等待的 {self.label(dependency["ticket"][0])} 未成功完成并合回，请确认后重新安排。'})
                    return None
                if dependency.get('relay') and not self._review_passed(job, dependency):
                    return None
            if not job.get('readonly') and not self.registered(job['project']):
                self.on_event('notice', {'member': member, 'text': f'{self.label(member)} 的任务已暂停：它要改的项目已不在项目清单里，请重新安排。'})
                return None
            if job.get('fork') and not self._admit_branch(job):
                return None
            if not job['stopped'].is_set():
                return self._continue_build(member, text, what, user_id, files, job)
        except Exception as exc:
            job['reason'] = str(exc)
            raise
        finally:
            self._finish_assignment(job)
            if job.get('extra_files') and not job['stopped'].is_set():
                with self.busy_lock:
                    try:
                        relay_resume.offer(self, *job['relay'], user_id, added=job['extra_files'])
                    except ValueError as exc:
                        self.on_event('notice', {'text': str(exc), 'lane': lanes.lane_of(self.net, user_id)})

    def _drop_assignment_ticket(self, job):
        with self.busy_lock:
            self.claim_queue[:] = [t for t in self.claim_queue if t is not job['ticket']]

    def _finish_assignment(self, job):
        with self.busy_lock:
            if job['done'].is_set():
                return
            job['done'].set()
            if job.get('execution_id'):
                progress.metadata(self.net, job['execution_id'], assignment_reason=job.get('reason', ''),
                                  assignment_evidence=job.get('evidence', {}))
                progress.finish(self.net, job['execution_id'], '完成' if job['ok'] else '已停止' if job['stopped'].is_set() else '失败')
                progress.update(self.net, job['execution_id'], status='完成' if job['ok'] else '已停止' if job['stopped'].is_set() else '失败')
            if job.get('relay'):
                rid, index = job['relay']
                self.relay.update(rid, index, status='完成' if job['ok'] else '停止' if job['stopped'].is_set() else '失败',
                                  output=job.get('output', {}), evidence=job.get('evidence', {}),
                                  finished_at=time.time())  # the newest unsaved 过程 wins (startnotes.pending)
                if not job['ok']:
                    self._halt_relay(rid, job.get('reason'), job)
            self._drop_assignment_ticket(job)
            self.build_requests.pop(job.get('request'), None)
            self.assignment_jobs[:] = [j for j in self.assignment_jobs if j is not job]
            if job.get('fork'):
                self._collect_branch(job)
            if not job['ok']:
                for following in list(self.assignment_jobs):
                    if any(need is job for need in following['needs']):
                        following['stopped'].set()
                        self._finish_assignment(following)
                        self.on_event('notice', {'member': following['ticket'][0],
                                      'text': f'{self.label(following["ticket"][0])} 的任务已暂停：'
                                              f'等待的 {self.label(job["ticket"][0])} 未成功完成并合回，请确认后重新安排。'})
        if job.get('unfinished') and job['ok']:
            self._unfinished_done(job)
        if job.get('slip') and not job.get('shutdown'):
            self._slip_done(job)
        if job.get('relay') and job['ok']:
            if 'task_entry' in job:
                with self._task_scope({job['ticket'][0]: job['task_entry']}):
                    self._call_reviewer(job)
            else:
                self._call_reviewer(job)

    def _halt_relay(self, rid, reason=None, skip=None):
        """The whole sheet stops once: its waiting legs are stopped and the user is told why; nothing is retried."""
        with self.busy_lock:
            _step, halted = self.relay.step(rid, 0)
            if halted:
                return
            self.relay.halt(rid, reason or '前一棒未成功完成并合回，请重新确认后安排。')
            for other in list(self.assignment_jobs):
                if other is not skip and other.get('relay', (None,))[0] == rid:
                    other['stopped'].set()
                    if entry := other.get('task_entry'):
                        self._cancel(other['ticket'][0], entry).set()
                    self._finish_assignment(other)
            if self.relay.discuss_failure(rid):
                self.on_event('notice', {'text': '接力已停止：' + (reason or '一棒未完成、被停或未合回。')
                              + '请检查结果并重新确认分工；不会自动重试。'})

    def _handed_over(self, need):
        """What a leg before this one handed over: a reworked leg's latest round is in the journal, not on the first job
        (Codex review 2026-11-23: the next leg got the pictures and files of the round that was sent back)."""
        if need.get('relay'):
            step, _halted = self.relay.step(*need['relay'])
            if step is not None:
                return step.get('output') or {}
        return need.get('output', {})

    def _review_passed(self, job, dependency):
        """后面一步等验收通过 (user 2026-11-23): a leg with a 验收人 is through only when she said 通过."""
        rid, index = dependency['relay']
        told = False
        while True:
            step, halted = self.relay.step(rid, index)
            if halted or step is None:
                return False
            if step.get('review') in (None, '通过'):
                return True
            if not told:
                told = True
                member = job['ticket'][0]
                job.setdefault('waited_for', []).append(self.label(step.get('reviewer')) + '（验收）')
                self.on_event('build_blocked', {'member': member, 'holder': step.get('reviewer'),
                              'text': f'{self.label(member)} 等 {self.label(step.get("reviewer"))} 验收通过前一棒，尚未调用。'})
            if job['stopped'].wait(0.2):
                return False

    def _call_reviewer(self, job):
        """The relay sheet's 验收人 is called as soon as that leg is done — outside busy_lock: the call takes it.
        Her round decides the next leg (_relay_verdict); a reviewer who cannot be called stops the sheet, since the
        legs after it wait for her result."""
        member = job['ticket'][0]
        rid, index = job['relay']
        gate = self._call_gate(member)
        if gate.get('target') or gate.get('tier') or gate.get('reason'):
            return  # stopped, or she handed it on herself and that call carries the review (calls._call_at)
        step, halted = self.relay.step(rid, index)
        if halted or step is None or not step.get('reviewer'):
            return
        # after a rework the one who sent it back looks again, not whoever is free (Codex review 2026-11-23)
        reviewer = step.get('reviewed_by') or step['reviewer']
        if reviewer == '用户':
            self.on_event('notice', {'text': f'{self.label(member)} 已交付，这一棒待你验收。'})
            return
        # checked before the user's card too: a card for someone not in the group could never be answered
        if reviewer not in self.members or reviewer == member or reviewer not in self.enabled:
            self._halt_relay(rid, f'这一棒的验收人 {self.label(reviewer)} 现在不在群里，没法验收。')
            return
        if gate.get('user'):  # she gave it to the user: the sheet waits, one button sends it to the reviewer
            self._relay_review_missing(member, {'relay_review': (rid, index), 'called_by': member,
                                                'task': '验收：' + str(step.get('what') or '')[:80]},
                                       f'{self.label(member)} 把这一棒交给了你，{self.label(reviewer)} 还没验收', reviewer)
            return
        work = str(step.get('what') or step.get('做什么') or '')[:300]
        after = (f'通过软件就开下一步；需修改软件退回给 {self.label(member)} 修，'
                 f'修完再叫你验收，最多退回 {MAX_REWORK} 次。')
        output = job.get('output') or {}
        delivery = output.get('交付')
        readonly = bool(job.get('readonly'))
        delivery_only = readonly and isinstance(delivery, str) and bool(delivery.strip()) and not output.get('图片')
        scope = '直接核对下面的本轮交付' if delivery_only else '核对交付和证据'
        what = (f'接力单上 {self.label(member)} 这一棒做完了：{work}。你是这一棒的验收人：{scope}，'
                + review_how(after) + (f'\n[本项交付]\n{delivery}' if delivery else '')
                # the 过程 line a leg could not write into its start note (Codex review 2026-12-08)
                + (f'\n[本棒过程]\n{output["过程"]}' if output.get('过程') else ''))
        if not self._take_call(member, reviewer, what, context={'kind': 'review', 'parent': job.get('execution_id'),
                                                                'relay': (rid, index), 'review_after': after,
                                                                'readonly': readonly, 'delivery_only': delivery_only,
                                                                'project': job.get('project', self.project()),
                                                                'pinned': bool(job.get('team') or step.get('reviewed_by'))}):
            self._halt_relay(rid, f'{self.label(member)} 这一棒做完了，但没能叫 {self.label(reviewer)} 来验收。')
            return
        self._deliver_calls(member)

    def answer_user_review(self, rid, index, accepted):
        if type(index) is not int or type(accepted) is not bool:
            raise ValueError('请选择验收通过或退回。')
        with self.busy_lock:
            step, halted = self.relay.step(str(rid), index)
            if (halted or not step or step.get('reviewer') != '用户'
                    or step.get('status') != '完成' or step.get('review') != '待验收'):
                raise ValueError('这一棒已处理，或无需你验收。')
            self._relay_verdict('用户', (str(rid), index), '通过' if accepted else '需修改', '用户退回了这次交付。')
        return {'ok': True}

    def _relay_verdict(self, reviewer, ref, verdict, note):
        """按验收结果走下一步 (user 2026-11-23): 通过 lets the waiting legs go on; 需修改 sends the leg back to its member,
        at most MAX_REWORK times, then the sheet stops for the user."""
        rid, index = ref
        step, halted = self.relay.step(rid, index)
        if halted or step is None or step.get('review') != '待验收' or reviewer == step['member']:
            return  # stopped meanwhile, settled already, or not an independent reviewer
        work = str(step.get('what') or '')[:80]
        if verdict == '通过':
            self.relay.update(rid, index, review='通过', reviewed_by=reviewer)
            later = any(step.get('id') in s.get('needs', []) for s in self.relay.snapshot()['runs'][rid]['steps'])
            text = f'{self.label(reviewer)} 验收通过：{work}。' + ('接力接着往下走。' if later else '这一棒走完了。')
            self.keep_notice(text, 'notice')
            self.on_event('notice', {'text': text})
            return
        count = int(step.get('rework') or 0)
        if count >= MAX_REWORK:
            self._halt_relay(rid, f'{self.label(reviewer)} 已退回修改 {count} 次，{self.label(step["member"])} 这一棒'
                                  f'（{work}）仍没通过验收，停下等你定。')
            return
        origin = getattr(self, '_relay_origins', {}).get(rid)
        if not origin:
            self._halt_relay(rid, f'{self.label(reviewer)} 要退回修改，但 Leswi 重开过，找不到这张接力单的原话。')
            return
        text, user_id = origin
        # no file list on the sheet means the whole project (None); [] would be refused by claim_paths
        member, files, project = step['member'], step.get('files'), self.relay.snapshot()['runs'][rid]['project']
        what = (f'{step.get("what") or ""}\n验收人 {self.label(reviewer)} 退回修改（第 {count + 1} 次，'
                f'最多 {MAX_REWORK} 次）：{str(note or "").strip()[:1500]}')
        job = {'ticket': (member, files), 'needs': [], 'project': project, 'done': threading.Event(),
               'stopped': threading.Event(), 'ok': False, 'what': what[:300], 'pictures': step.get('pictures', []),
               'relay': (rid, index), 'readonly': bool(step.get('readonly')), 'team': bool(step.get('team')),
               'edited_leg': step.get('edited_leg', False)}
        with self.busy_lock:
            self.relay.update(rid, index, status='等待', rework=count + 1, reviewed_by=reviewer)
            self.assignment_jobs.append(job)
            # ahead of the sheet's other legs: one of them may be the same member or the same files, and it waits for
            # this rework to pass, so queued behind it the two would wait on each other (Codex review 2026-11-23)
            mine = {id(j['ticket']) for j in self.assignment_jobs if j is not job and j.get('relay', (None,))[0] == rid}
            position = next((i for i, t in enumerate(self.claim_queue) if id(t) in mine), len(self.claim_queue))
            if not job['readonly']:
                self.claim_queue.insert(position, job['ticket'])
            job['execution_id'] = progress.create(self.net, member, project, what[:300], user_id, kind='chat' if job['readonly'] else 'build',
                                                  metadata={'claimed_files': files, 'relay': job['relay'], 'needs': [],
                                                            'rework': count + 1})
            progress.update(self.net, job['execution_id'], status='派出去')
        line = f'{self.label(reviewer)} 验收没通过，软件退回给 {self.label(member)} 修（第 {count + 1} 次）：{work}'
        self.keep_notice(line, 'notice')
        self.on_event('notice', {'text': line})
        try:
            self._space_thread(self.continue_build, member, text, what, user_id, files, job)
        except Exception:
            self._finish_assignment(job)
            raise

    def _relay_review_missing(self, member, entry, detail='', reviewer=None):
        """The 验收人's round ended without 通过 or 需修改: the legs after it keep waiting, and a card with one button
        sends her the same review again (stopped by the user instead: the sheet stops). reviewer: the leg's member
        gave it to the user and nobody reviewed yet; the button calls the registered 验收人."""
        rid, index = entry['relay_review']
        step, halted = self.relay.step(rid, index)
        if halted or step is None or step.get('review') != '待验收':
            return
        if detail is None:
            self._halt_relay(rid, f'{self.label(member)} 的验收被停止了。')
            return
        if reviewer:
            note = f'{detail}。接力停在这一棒等验收：点按钮请 {self.label(reviewer)} 验收，不用了就在进行中面板全停。'
        else:
            reviewer = member
            note = (f'{self.label(member)} 验收完了，没给出通过还是需修改' + (f'（{detail}）' if detail else '')
                    + '。接力停在这一棒等结果：点按钮请她再验收一次，不用了就在进行中面板全停。')
        context = {'kind': 'review', 'relay': (rid, index), 'task': entry.get('task'),
                   'review_rework': int(step.get('rework') or 0),
                   'review_diff': entry.get('review_diff'), 'authors': list(entry.get('call_authors') or [])}
        context.update(readonly=bool(step.get('readonly')), project=self.relay.snapshot()['runs'][rid]['project'])
        what = entry.get('return_task') or entry.get('task') or ''
        if entry.get('review_request'):
            what, source = entry['review_request']
            context = {**source, **context}
            context.pop('id', None)
        self._hold_call(entry.get('called_by') or step['member'], reviewer, what, 0, context=context, note=note)

    def _unfinished_done(self, job):
        """接着做完 (user 2026-11-06): the round that finished a half-done change went through, so the change no longer
        holds the publish. The publish itself still runs every test; that is the real gate, not a second member."""
        try:
            done = release.finish_unfinished(self.release_home, job['unfinished'], self.space_id)
        except Exception as exc:  # the change stays held; the user sees why
            self.on_event('notice', {'text': f'改到一半的改动做完了，但没能解除发布阻挡：{exc}'})
            return
        if done:
            self.on_event('notice', {'text': f"{self.label(job['ticket'][0])} 把改到一半的改动做完了，发布不再被它挡着。"})
        self.on_event('unfinished', {'items': self.unfinished_changes()})

    def _continue_build(self, member, text, what, user_id, files=None, job=None):
        """Run the approved task with the access and files granted to this leg."""
        readonly = bool((job or {}).get('readonly'))
        scoped = files is not None and not readonly
        parallel = scoped or readonly
        lane = lanes.lane_of(self.net, user_id)
        stopped = threading.Event()
        ticket = (member, stopped, lane, parallel)
        with self.busy_lock:
            self.build_waiters.append(ticket)
        try:
            while True:  # her read-only answer may still be winding down
                with self.busy_lock:
                    if stopped.is_set() or (job and job['stopped'].is_set()):
                        return None
                    earlier = self.build_waiters[:self.build_waiters.index(ticket)]
                    # A job blocked by its own lane does not hold up other jobs that can run in parallel.
                    ahead = any(m == member and (not (parallel and queued_parallel)
                                or self._task_available(member, queued_lane, parallel=True))
                                for m, _, queued_lane, queued_parallel in earlier)
                    fork = (job or {}).get('fork')
                    if (fork or not ahead) and self._task_available(member, lane, parallel=parallel, independent=bool(fork)):
                        if job and job.get('relay') and (what := self._start_leg(job, what)) is None:
                            return None
                        mine = self._register_task(member, {'since': user_id, 'task': build.shown_what(what), 'started': time.time(), 'images': [],
                                                    'lane': lane, 'write_owner': (member, object()) if scoped else None,
                                                    'project_readonly': readonly, 'execution_id': (job or {}).get('execution_id'),
                                                    'progress_kind': 'chat' if readonly else 'build',
                                                    'progress_parent': (job or {}).get('progress_parent'),
                                                    'resume_of': (job or {}).get('progress_parent'),
                                                    'progress_job': job, 'background_task': bool(fork),
                                                    'unfinished_build': (job or {}).get('unfinished'),
                                                    'slip': (job or {}).get('slip')})
                        if job is not None:
                            job['task_entry'] = mine
                        if mine.get('execution_id'):
                            progress.leave_queue(self.net, mine['execution_id'])
                        break
                self._warn_stalled_claims()
                stopped.wait(0.2)
        finally:
            with self.busy_lock:
                self.build_waiters.remove(ticket)
        with self._task_scope({member: mine}):
            self._taken({member: mine})
            try:
                if fork: return self._run_branch(member, mine, job, files)
                if job is None and user_id:
                    # The pictures of the message she is acting on go along (review 67): without them DeepSeek's change
                    # round left the chat model that sees them. Only that message's own files, not earlier shared ones.
                    mine['images'] = [(name, raw, image_kind(raw)) for _, name, raw in self._kept_pictures(user_id)[:MAX_IMAGES]]
                if job and job.get('relay'):
                    refs = list(job.get('pictures', []))
                    outputs = [self._handed_over(need) for need in job['needs']]
                    for output in outputs:
                        refs.extend(output.get('图片', []))
                    refs = list(dict.fromkeys(refs))
                    if len(refs) > MAX_IMAGES:
                        raise ValueError('接力图片超过单次上限，请拆成多棒。')
                    images = []
                    for ref in refs:
                        a = self._reference_attachment(('gallery', int(ref[2:])))
                        images.append((a.name, a.raw, a.kind))
                    mine.update(images=images, relay=job['relay'], relay_pictures=refs)
                    native = not self.in_life() and memory_tools.work_enabled(self, member)
                    how = memory_tools.handoff_example(relay.HOW) if native else relay.HOW
                    text += '\n[软件接力] ' + how
                    if refs:
                        text += '\n本棒附图顺序：' + '、'.join(refs)
                    for output in outputs:
                        text += '\n前一棒交出：' + json.dumps(output, ensure_ascii=False)
                    step, _halted = self.relay.step(*job['relay'])
                    if (step or {}).get('reviewer') == '用户':
                        text += '\n交付后由用户验收。'
                    elif (step or {}).get('reviewer'):
                        text += (f'\n这一棒的验收人是 {self.label(step["reviewer"])}：你做完后软件会自动叫她验收，'
                                 + ('不用再调用 handoff。' if native else '不用再写 <交给>。'))
                number = (job or {}).get('unfinished')
                if number and not any(e.get('build_id') == number and e.get('space_id') == self.space_id
                                      for e in release.unfinished(self.release_home, self.project())):
                    self.on_event('notice', {'text': '这次改动已经退回或处理完，未继续调用成员。'})
                    return None
                if (job or {}).get('slip'):  # a slip's round: she comes over first, her picture goes along (roadmap 35)
                    text = self._visit_for_build(member, job['slip'], text, mine)
                self.dispatch_event(user_id, member, '回答' if readonly else '动手', '安排再次调用')
                self.quiet.add(int(user_id))  # the user's words were taken in already, in the first round
                recent, recent_size = self.history(lanes.lane_of(self.net, user_id))
                if readonly:
                    return self._round(f'[团队只读任务] {what}\n\n{text}', [member], user_id, recent, recent_size,
                                       style='team_work', change={**self.change_plan('', []), 'job': job})
                request = f'{text}\n（你看过后打算：{what}）'
                if (job or {}).get('team'):
                    request = f'用户已确认这棒开工。现在执行文件任务并交付结果。\n{what}'
                    text = f'[已确认开工]\n{request}\n\n[规划时的原话和接力材料，仅供执行参考]\n{text}'
                return self._round(text, [member], user_id, recent, recent_size,
                                   change={'member': member, 'able': [], 'files': files, 'job': job,
                                           'request': request})
            finally:
                self._free(member, mine)

    def _save_relay_requests(self):
        with self.relay.lock:
            self.relay.state['requests'] = copy.deepcopy({
                rid: request for rid, request in self.build_requests.items() if 'relay_items' in request or 'team_choice' in request})
            self.relay._save()

    def _offer_chat_plan(self, results, invited, text, user_id, team=None):
        available = [m for m in self.members if m in self.enabled]
        if team is not None:
            member = invited[0]
            result = results.get(member, {})
            if result.get('error'):
                return True
            choice, items = result.get('team_choice'), result.get('assignments')
            reply_id = result.get('id')
            try:
                if choice:
                    self._offer_team_choice(member, user_id, team, choice, reply_id)
                elif problem := result.get('relay_result', {}).get('问题'):
                    raise ValueError(problem)
                elif items:
                    if not self.project() and any(item.get('只读') is not True for item in items):
                        self._offer_team_choice(member, user_id, team, {'kind': 'project'}, reply_id)
                    else:
                        brief = team['brief']
                        if team.get('decisions'):
                            brief += '\n\n[用户已决定]\n' + '\n'.join(team['decisions'])
                        self._offer_assignments(items, available, brief, user_id, team=True, reply_id=reply_id)
                else:
                    self.on_event('notice', {'text': '本轮还没有生成可确认的分工单，未派发任务。',
                                             'lane': lanes.lane_of(self.net, user_id)})
            except ValueError as exc:
                self.keep_notice('本次分工未通过校验：' + str(exc), member=member)
                self._offer_team_choice(member, user_id, team, {'kind': 'repair', 'options': [
                    {'label': '请规划成员修正', 'detail': '', 'instruction': f'分工未通过校验：{exc}。请修正后再提交。'}],
                    'question': '分工未通过校验：' + str(exc)}, reply_id)
            return True
        for member in invited:
            result = results.get(member, {})
            items = result.get('assignments') or []
            if any(isinstance(item, dict) and item.get('接力') is True for item in items):
                self._offer_assignments(items, available, text, user_id)
                return True
            if (build.parallel_plan(items) and (self._task_entry(member) or {}).get('parallel_plan')
                    and not result.get('stopped') and not self._cancel(member).is_set()
                    and not any((result.get('handoff') or {}).get(key) for key in ('user', 'reason'))):
                # The planner's visible reply, not its tool channel or raw output, carries the common brief.
                self._task_entry(member)['work_brief'] = result.get('text') or ''
                self._offer_assignments(items, available, text, user_id, delegated=True, planner=member)
                return True
        return False

    def _offer_team_choice(self, member, user_id, team, choice, reply_id):
        if choice.get('kind') == 'project':
            options = [{'label': p['name'], 'detail': p['folder'], 'project': p['id']} for p in self.projects()]
            choice = {'kind': 'project',
                      'question': '要改哪个项目？' if options else '先在输入框旁添加并选中项目，再继续规划。',
                      'options': options or [{'label': '使用当前已选项目', 'detail': '', 'project': ''}]}
        request = {'id': uuid.uuid4().hex[:10], 'member': member, 'label': self.label(member),
                   'user_id': user_id, 'lane': lanes.lane_of(self.net, user_id), 'project': self.project(),
                   'team': team, 'team_choice': choice, 'reply_id': reply_id}
        self._save_team_card(request)

    def _save_team_card(self, request):
        with self.busy_lock:
            replaced = [rid for rid, card in self.build_requests.items()
                        if (card.get('team_choice') or card.get('team_plan')) and card.get('lane') == request['lane']]
            for rid in replaced:
                self.build_requests.pop(rid)
            self.build_requests[request['id']] = request
            self._save_relay_requests()
            for rid in replaced:
                self.on_event('build_answered', {'id': rid, 'replaced': True})
            self.on_event('build_request', self._public_build_card(request))

    def answer_team(self, rid, index=None, custom=''):
        with self.busy_lock:
            request = self.build_requests.get(rid)
            if not request or not (choice := request.get('team_choice')):
                raise KeyError('这个选择已经处理过了。')
            member = request['member']
            if member not in self.enabled or not self._task_available(member, request['lane'], parallel=True):
                raise ValueError('规划成员正在忙或暂不可用，请稍后重试。')
            folder, kind = request['project'], choice.get('kind')
            if type(index) is int and 0 <= index < len(choice['options']):
                item = choice['options'][index]
                answer = item['label'] + (f'（{item["detail"]}）' if item.get('detail') and not kind else '')
                if kind == 'project':
                    project = self.find_project(item['project'] or self.project())
                    if project is None:
                        raise ValueError('这个项目已移出，请重新规划。')
                    folder = project['folder']
            elif index is None and not kind and isinstance(custom, str) and custom.strip():
                item, answer = {}, custom.strip()[:2000]
            else:
                raise ValueError('请选择有效的选项。')
            if folder and not self.registered(folder):
                raise ValueError('原项目已移出，请重新规划。')
            team = dict(request['team'])
            if kind == 'repair':
                team['feedback'] = item['instruction']
            else:
                team['decisions'] = [*team.get('decisions', ()), f'{choice["question"]}\n用户选择：{answer}']
            self.build_requests.pop(rid)
            self._save_relay_requests()

        def plan():
            try:
                self.send(answer, way=('team', [member]), lane=request['lane'], team=team)
            except (ValueError, RuntimeError) as exc:
                with self.busy_lock:
                    if not any(c.get('lane') == request['lane'] and (c.get('team_choice') or c.get('team_plan'))
                               for c in self.build_requests.values()):
                        self._save_team_card({**request, 'id': uuid.uuid4().hex[:10]})
                self.on_event('notice', {'text': str(exc), 'lane': request['lane']})

        try:
            self._space_thread(self._in(folder, plan))
        except Exception:
            self._save_team_card(request)
            raise

    def _offer_assignments(self, items, invited, text, user_id, confirmed=False, team=False, reply_id=None, resume=None,
                           delegated=False, planner=None):
        if (not self.project() and not team) or self.in_life():
            return
        try:
            jobs, by_member, records, lane = [], {}, [], lanes.lane_of(self.net, user_id)
            is_relay = build.is_relay(items)
            if not 0 < len(items) <= relay.MAX_STEPS:
                raise ValueError(f'每次接力最多 {relay.MAX_STEPS} 棒。')
            for item in items:
                member = item['成员']
                readonly = item.get('只读', False) if is_relay or team or delegated else False
                if type(readonly) is not bool or readonly and ('文件' in item or '新建' in item):
                    raise ValueError('只读任务请标记「只读」并去掉文件认领。')
                if member not in invited or member not in self.enabled or not (readonly or getattr(self.members.get(member), 'can_change_files', False)):
                    raise ValueError('分工里的负责人当前不能执行：' + member)
                if not readonly and not self.project():
                    raise ValueError('改文件的任务需要选择项目。')
                needs, key = item.get('等谁', []), item.get('编号', member)
                if not isinstance(key, str) or not key or key in by_member or not isinstance(needs, list) or any(not isinstance(m, str) or m not in by_member for m in needs):
                    raise ValueError('步骤编号必须唯一，等谁必须是前面步骤的编号列表；没编号时用成员标识。')
                files = None if readonly else build.claim_paths(self.project(), item.get('文件'))
                if is_relay and not readonly:
                    problem = build.missing_claims(self.project(), files, item.get('新建'))
                    if problem:
                        raise ValueError(problem)
                instruction = str(item['做什么'])[:4000]
                job = {'ticket': (member, files), 'needs': [by_member[m] for m in needs], 'project': self.project(),
                       'done': threading.Event(), 'stopped': threading.Event(), 'ok': False, 'what': str(item['做什么'])[:300],
                       'readonly': readonly, 'team': team, 'delegated': delegated, 'lane': lane}
                job['pictures'] = relay.pictures(item.get('图片', []))
                reviewers = [m for m in invited if m != member and m in self.enabled
                             and (readonly or getattr(self.members.get(m), 'can_run_commands', False))]
                solo_review = readonly and set(self.members).intersection(self.enabled) == {member}
                reviewer = item.get('验收人', next(iter(reviewers), '用户' if solo_review else None))
                if is_relay and (reviewer not in reviewers and not (solo_review and reviewer == '用户')):
                    raise ValueError('没有合格的验收人：验收人必须是本轮能跑命令、且不是作者的成员。请指定合格成员后重新安排。')
                records.append({'id': key, 'member': member, 'what': str(item['做什么'])[:300], 'files': files,
                                'needs': needs, 'reviewer': reviewer, 'pictures': job['pictures'], 'readonly': readonly,
                                'team': team, 'instruction': instruction,
                                'new': list(item.get('新建') or []) if is_relay and not readonly else []})
                by_member[key] = job
                jobs.append((member, instruction if team else instruction[:300], files, job))
        except ValueError as exc:
            if team:
                raise
            self.on_event('notice', {'text': '动手分工没有执行：' + str(exc)})
            return
        with self.busy_lock:
            if is_relay and not confirmed:
                request_id = uuid.uuid4().hex[:10]
                summary = '；'.join(f'{self.label(m)}：{what}（文件：' + ('只读' if records[i]['readonly'] else '、'.join(files or ['整个项目']))
                                   + f'；验收人：{self.label(records[i]["reviewer"])}）'
                                   for i, (m, what, files, _) in enumerate(jobs))
                request = {'id': request_id, 'member': jobs[0][0], 'label': '接力', 'what': summary,
                           'text': text, 'user_id': user_id, 'files': None, 'project': self.project(),
                           'relay_items': copy.deepcopy(items), 'invited': list(invited)}
                for item, record in zip(request['relay_items'], records):
                    item['验收人'] = record['reviewer']
                if team:
                    request.update(team_plan=True, reply_id=reply_id, lane=lanes.lane_of(self.net, user_id))
                    if resume:
                        request['resume'] = resume
                    self._save_team_card(request)
                    return
                # A changed plan replaces its unanswered card and always needs new approval.
                replaced = [rid for rid, value in self.build_requests.items() if 'relay_items' in value]
                for rid in replaced:
                    self.build_requests.pop(rid)
                self.build_requests[request_id] = request
                self._save_relay_requests()
                for rid in replaced:
                    self.on_event('build_answered', {'id': rid, 'replaced': True})
                self.on_event('build_request', {k: v for k, v in request.items() if k != 'text'})
                return
            if is_relay:
                try:
                    rid = self.relay.create(self.project(), records, scoped_lane=lane if team else None,
                                            lane=lane, user_id=user_id, resume=resume)
                except ValueError as exc:
                    if team:
                        raise
                    self.on_event('notice', {'text': '动手分工没有执行：' + str(exc)})
                    return
                for index, (_, _, _, job) in enumerate(jobs):
                    job['relay'] = (rid, index)
                # a leg sent back for changes runs on the same words (_relay_verdict); gone after a restart
                if not hasattr(self, '_relay_origins'):
                    self._relay_origins = {}
                self._relay_origins[rid] = (text, user_id)
            if planner and delegated and not is_relay and self._fork_jobs(planner, jobs, user_id) is False:
                return
            self.assignment_jobs.extend(job for _, _, _, job in jobs)
            self.claim_queue.extend(job['ticket'] for _, _, _, job in jobs if not job['readonly'])
            for member, what, files, job in jobs:
                job['execution_id'] = progress.create(self.net, member, job['project'], what, user_id,
                    kind='chat' if job['readonly'] else 'build', parent=job.get('fork', {}).get('parent'),
                    metadata={'claimed_files': files, 'relay': job.get('relay'),
                              'needs': [need.get('execution_id') for need in job['needs']]})
                progress.update(self.net, job['execution_id'], status='派出去')
        for index, (member, what, files, job) in enumerate(jobs):
            try:
                with self.busy_lock:
                    if not job['stopped'].is_set():
                        if is_relay or job['readonly']:
                            self._space_thread(self.continue_build, member, text, what, user_id, files, job)
                        else:
                            self._offer_build(member, what, text, user_id, files, job=job)
            except Exception:
                for _, _, _, remaining in jobs[index:]:
                    self._finish_assignment(remaining)
                raise
