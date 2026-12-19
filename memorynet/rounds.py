"""One round: prepare, run, joint and called rounds, one connection call, fetches, wind down (B1, moved from
groupchat.py unchanged). B2: the calls of a round, at work and at home, go through one loop (_turns); the home's own
ending and checks are its scene (homescene.py)."""
import concurrent.futures
import contextlib
import datetime
import json
import random
import re
import time
import types
import uuid

from . import build, calls, chapters, chat_archive, fetch, layers, life_voice, mcp_list, modes, prompt_locale as en, release, relay, task_clock, worklog
from .accounting import Accounting
from .memory_tools import OPEN_ITEM_HOW, work_tools
from .deliveries import instructions as delivery_instructions, round_delivery, take_resend
from .connectors import CLIConnector
from .claude_memory import SCOPE as CLAUDE_SCOPE
from . import names as names_module
from . import preview
from . import skills as skill_blocks
from . import companion
from .attachments import FILE_HOW, FILE_ROUNDS, RoundFiles, FIND_ROUNDS, MAX_IMAGES, TAKE_MAX, TAKE_ROUNDS, take_request, take_shown
from .notes import INSTRUCTION, hide_internals, separate_question_tags, split_notes, split_used, strip_tool_calls, unclosed_tags
from .tags import outside_code, request_tag
from .prompt import said_at
from .progress import INBOX, ToolSafetyBlocked, WakeTurnInterrupted, metadata as progress_metadata, round_notice_reporter
from .reply_stream import _OpeningObserver, _streamer


MORE = object()  # a scene's answer that calls her again in the same round (_turns)
OLD_BLOCKS = re.compile(r'<(纸条|底稿)>.*?</\1>', re.S)  # retired tags: never another member's material
MAX_SHOTS = 4  # screenshots her tools made in one answer, shown under it; the rest she saw herself
# A slip handed back as out of its scope (user 2026-11-06: no roadmap task around it any more; the doer just says so).
CANNOT = outside_code(r'<做不了>\s*(.*?)\s*</做不了>', re.S)
# A fetch written into the final report of a change round (user 2026-11-06): the round is not run again for it, which
# could redo or double the edits; the block is taken out and the finished work stands.
FETCH_BLOCKS = request_tag(('取记忆', '查资料', '取图', '取附件'), inner='.*?')
# What counts as "she is changing the project" for the one-line status in the window (user 2026-11-06): reading is
# not, writing or running a command is. Same words the members' own activity lines use (members.activity, connectors).
CHANGE_WORDS = ('写', '改', '运行命令', '修改项目文件')
# Failures worth trying again: the connection, not the request. Login, quota, a missing tool or the
# user's stop are not retried (retrying cannot fix them).
_TRANSIENT = re.compile(r'超时|断开|网络|连接|timed? ?out|disconnect|connection|connect error|network|socket|reset by peer|'
                        r'ECONNRESET|ETIMEDOUT|EPIPE|unexpected eof|stream (?:error|closed|ended)|temporarily|overloaded|'
                        r'\b(?:500|502|503|504|529)\b|service unavailable|bad gateway|internal server error', re.I)
_PERMANENT = re.compile(r'已停止|超时（\d+ (?:秒|分钟)）|未登录|not logged|log ?in|未找到|未安装|额度|quota|usage limit|rate limit|\b429\b|'
                        r'取记忆次数用完|取图次数用完|返回了空回复|permission|unauthori[sz]ed|\b40[13]\b', re.I)


def transient(exc):
    text = str(exc)
    return not isinstance(exc, (ToolSafetyBlocked, WakeTurnInterrupted)) and bool(_TRANSIENT.search(text)) and not _PERMANENT.search(text)


def _assignment_how(invited, english=False):
    if english:
        return ('\n\n[Assignments] If the agreed plan needs members to edit files, append '
                '<分工>[{"成员":"member ID","做什么":"task","文件":["relative.py"]}]</分工>. Use participant IDs. '
                'List file paths individually without directories or wildcards. Tasks sharing files run in order. '
                'Tasks on separate files can run together. Add "等谁":["member ID"] only when a task needs an '
                'earlier member’s successfully merged work. Failure or cancellation pauses dependents. Only list '
                'approved work for now. Omit uncertain file scope to reserve the whole project. Do not also use '
                '<要动手>.\nParticipants: ' + ', '.join(invited)
                + '. Plan only in this round. For a complete relay, use the format below. Assign unique step IDs and refer to earlier '
                  'IDs under 等谁. A member may take several steps. Add "图片":["画廊7"] or "验收人":"member ID" '
                  'when needed. A new path must appear under both 文件 and 新建 in every step that uses it. A relay '
                  'does not start if an unmarked path is missing. Failure or cancellation stops a relay, while '
                  'a parallel assignment only pauses steps that depend on it. The app passes images by ID. '
                  'Register the reviewer up front. Editing and acceptance are separate. ' + en.PLAN_HOW)
    return ('\n\n' + build.ASSIGN_HOW + '\n本轮参与者：' + '、'.join(invited)
            + '\n这一轮只写分工，不动手改文件。'
            + '\n完整接力也可用 <接力单>[{"编号":"骨架","成员":"codex","做什么":"任务","文件":["a.py"]},'
            + '{"编号":"汇合","成员":"codex","做什么":"汇合","文件":["b.py"],"等谁":["骨架"]}]</接力单>。'
            + '编号唯一，等谁填前面步骤的编号，同一成员可分多棒；每项可加"图片":["画廊7"]和"验收人":"claude"。'
            + '项目里还没有、要新建的文件，除了写在"文件"里，再写进"新建":["b.py"]；后一棒要用前一棒新建的文件也照样标。'
            + '没标"新建"又在项目里找不到的路径，整张接力单不会建，软件会提示可能的位置。'
            + '接力单写入磁盘，一棒失败或被停则整单停止；普通文件分工仍只暂停依赖它的任务。'
            + '软件按编号交图。验收人先登记，完成动手不等于验收通过。')


def _attachment_opening(files, prompt):
    opening = files.opening(getattr(prompt, 'user', ''), english=getattr(prompt, 'english', False))
    # This round's files bring the how-to if the main layers did not already include it.
    how = en.FILE_HOW if getattr(prompt, 'english', False) else FILE_HOW
    return opening + '\n' + how if opening and how not in prompt else opening


def _service_rules(prompt, text):
    if getattr(prompt, 'work_context', False) or getattr(prompt, 'separate_chat_context', False):
        return layers.add_base(prompt, text)
    return layers.add_opening(prompt, text)


ASSIGNMENT = layers.PromptPatch('assignment', layers.add_opening, _assignment_how, tag=True)
ROUND_ATTACHMENTS = layers.PromptPatch('round_attachments', layers.add_opening, _attachment_opening, tag=True, measure='attachments')
DELIVERY_HOW_TO = layers.PromptPatch('delivery_how', layers.add_base, delivery_instructions, measure='delivery')
DELIVERY_FOLDER = layers.PromptPatch('delivery_folder', layers.add_delivery_folder, measure='delivery')
SCRATCH_FOLDER = layers.PromptPatch('scratch_folder', layers.add_opening, lambda scratch, english:
                                   f'\n[Experiment folder] {scratch} (removed after the round).' if english
                                   else f'\n[实验文件夹] 本轮实验文件夹：{scratch}（这一轮结束后软件整个删掉）')
PREVIEW_ADDRESS = layers.PromptPatch('preview', layers.add_opening, lambda project, english: preview.instruction(project, english=english))
PAID_SERVICES = layers.PromptPatch('paid_services', _service_rules, mcp_list.paid_note, measure='plugins')
SEARCH_OFF = layers.PromptPatch('search_off', layers.add_opening, measure='plugins')
SEARCH_OFF_NOTICE = ('\n\n本轮网页搜索已关闭。用户要求联网查找或核实来源时，请说明这轮无法联网核实。'
                     '不要把未经核实的链接当作本轮查到的来源。')
SEARCH_OFF_EN = ('\n\nWeb search is off for this round. If the user asks to search or verify a source, say that you '
                 'cannot verify it online this round. Do not present unverified links as sources you found.')


class RoundsMixin:
    def last_round(self, lane=''):
        """The answers to the user's previous message (for "总结一下"), in the side thread the new one is said in:
        another lane's answers are not the round being summed up (lanes.py)."""
        rows = chapters.last_answers(self.net, lane)
        out = []
        for r in rows:
            text = self.net.care_original_text(r['id'])
            if text is not None:
                out.append({'id': r['id'], 'member': r['member'], 'text': text})
        return out

    def _prepare(self, text, invited, user_id, quiet=False, isolated=False, draw_layout=None):
        """Pre-lighting (bounded wait), a new turn, and each member's memories for it."""
        lanes = list(invited) or [None]
        requests = []
        for i, member in enumerate(lanes):
            if isolated or i:
                done = self.caretaker.prelight(text, user_id, member=member)
            else:
                done = self.caretaker.observe_user(user_id, text, extract=not quiet and user_id not in self.quiet,
                                                   member=member)
            requests.append(done)
        started = time.perf_counter()
        # All lanes start together; the whole round still waits at most self.wait seconds.
        measurements = []
        for member, done in zip(lanes, requests):
            lane_started = time.perf_counter()
            reached = self.caretaker.wait_prelit(member, max(0, self.wait - (lane_started - started)), done=done)
            lane_waited = (time.perf_counter() - lane_started) * 1000
            result = (getattr(done, 'prelight_result', None)
                      if reached and getattr(done, 'prelight_key', None) == (user_id, text) else None)
            complete = bool(result and result['completed'])
            measurements.append({'member': member, 'request_id': getattr(done, 'prelight_id', None),
                                 'waited_ms': round(lane_waited, 3), 'caught_up': complete,
                                 'status': '完成' if complete else '没跑完',
                                 'cumulative_ms': result['cumulative_ms'] if complete else None,
                                 'total_ms': result['total_ms'] if complete else None})
        # Caught up means the search finished, not merely that waiting ended: the log and the event agree.
        caught_up = all(m['caught_up'] for m in measurements)
        waited = (time.perf_counter() - started) * 1000
        turn = self.net.new_turn()
        record = {'created': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                  'round_id': uuid.uuid4().hex, 'turn': turn, 'user_id': user_id, 'space_id': self.space_id,
                  'wait_budget_ms': self.wait * 1000, 'waited_ms': round(waited, 3),
                  'caught_up': caught_up, 'members': measurements,
                  'timing_basis': 'cumulative_ms 是自检索开始的累计时间点，不能相加；total_ms 包含排队'}
        try:
            with self.net.lock, (self.net.folder / 'prelight_wait.jsonl').open('a', encoding='utf-8') as log:
                log.write(json.dumps(record, ensure_ascii=False) + '\n')
        except OSError:
            self.on_event('notice', {'text': '这轮等待耗时未能保存。'})
        if self.net.turn % 50 == 0:  # now and then: missing vectors, repairs, and long-unused memories sinking
            self.caretaker.maintain()
        before = chapters.previous_user(self.net, user_id)  # in its lane: a vague line leans on it (caretaker._prelight)
        earlier = (self.net.care_original_text(before) or '')[:500] if before else ''
        contexts = {}
        for m in invited:
            # The chapters this and the last message light up, those in use, and the standing agreements.
            contexts[m] = self.memory_for(m, text + ('\n' + earlier if earlier else ''), user_id=user_id, draw_layout=draw_layout)
        overflow = max((c.standing_overflow for c in contexts.values()), default=0)
        if overflow:
            self.on_event('notice', {'text': f'常驻约定超过2000字上限，另有{overflow}条未递送，请整理常驻内容。'})
        old_trace = {} if self.developer_mode() else None
        old = self.old_originals(user_id, trace=old_trace, draw_layout=draw_layout)
        out = {}
        for m in invited:
            mine, opening = chapters.split_memory(contexts[m].text)
            more = [opening, self._personalize_originals(old, m, draw_layout) if old else '']
            memory_text = chapters.join_memory(mine, '\n\n'.join(p for p in more if p))
            refs = tuple({**source, **(old_trace or {})} for source in layers.trace_of(contexts[m].text))
            out[m] = layers.memory_payload(memory_text, refs, contexts[m])
        self.on_event('memory', {'waited_ms': round(waited), 'caught_up': caught_up,
                                 'contexts': {m: chapters.plain_memory(c.text) + ('\n' + old if old else '') for m, c in contexts.items()},
                                 'originals': [i for i, _ in self.caretaker.turn_originals.get(user_id, [])],
                                 'lit': sorted({n for c in contexts.values() for n in c.lit + c.pinned + c.lessons}),
                                 'trace': self._memory_found(out)})
        return out

    def _round_publishing(self):
        with self.busy_lock:
            return self.release_pending or release.publishing(self.release_home)

    def _round(self, text, invited, user_id, recent, recent_size, attached='', style='', change=None):
        memories = self._prepare(text, invited, user_id)
        if self.in_life() and len(invited) > 1:  # the life area: one after another, so they can talk to each other
            return self._life_round(text, invited, user_id, recent, recent_size, attached, memories)
        change = change if change is not None else self.change_plan(text, invited) if style != 'rollcall' else self.change_plan('', [])
        if not change.get('request') and not change.get('job') and self._round_publishing():
            change = dict(change, member=None, able=[], publishing=True)
        builder = None
        results = {}
        after = concurrent.futures.ThreadPoolExecutor(max_workers=len(invited))
        submitted_builder = False
        checkpoints = None
        try:
            assignment = change.get('job')
            blocked = {}
            wait_for_files = bool(change.get('request')) or bool(change['member'] and self._full_round(change['member']))
            builder = self._claim_builder(change['member'], change.get('files'), wait=wait_for_files,
                                          job=assignment, blocked=blocked)
            if blocked:
                change = dict(change, blocked=blocked['text'])
            if not builder and change.get('request'):
                self._report_build(change['member'], {'error': RuntimeError('尚未开始动手。'),
                                                     'work_changes': {}, 'unmerged_files': []})
                return results
            cut_off = self.unfinished_build() if builder and build.wants_resume(change['request'] or text) else None
            # A resumed round keeps the original request; a confirmed one records what was confirmed.
            trigger = cut_off['trigger'] if cut_off else change['request'] or text
            free = not (change.get('project_readonly') or change.get('publishing') or change.get('unasked')
                        or style in ('discuss', 'team', 'team_work'))
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(invited)) as pool:
                futures = {}
                prompts, plain_chat = self._round_prompts(text, invited, memories, recent, builder, attached, style, change)
                direct = {m: p for m, p in prompts.items() if plain_chat and free and self._full_round(m)}
                if len(direct) > 1:
                    checkpoints = after.submit(self._carry(self._begin_changes), direct, text, True, True)
                for m, prompt in prompts.items():
                    if m == builder:
                        job = pool.submit(self._carry(self._build), m, prompt, trigger)
                    elif checkpoints is not None and m in direct:
                        job = pool.submit(self._carry(self._timed), m, prompt, show=True, checkpoints=checkpoints)
                    else:
                        job = pool.submit(self._carry(self._timed), m, prompt, None, True, free=free)
                    submitted_builder = submitted_builder or m == builder
                    futures[job] = m
                for future in concurrent.futures.as_completed(futures):
                    m = futures[future]
                    if change.get('publishing'):
                        future.result()['project_held'] = True
                    results[m] = self._finish(m, future, user_id, **({'planning': True} if style in ('team', 'team_work') else {}))
                    if assignment and (m == builder or assignment.get('readonly')):
                        outcome = future.result()
                        handoff = results[m].get('relay_result', {})
                        if assignment.get('readonly'):
                            handoff['交付'] = results[m].get('text', '')[:8000]
                        assignment['output'] = handoff
                        assignment['evidence'] = {'error': str(outcome.get('error') or ''),
                                                  'unmerged_files': outcome.get('unmerged_files'),
                                                  'build': (outcome.get('build') or {}).get('id')}
                        unmerged, problem = build.assignment_files(change.get('files'), handoff, outcome)
                        if assignment.get('relay') and change.get('files'):
                            assignment['extra_files'] = build.extra_claims(self.project(), change['files'], handoff, unmerged)
                        assignment['ok'] = (not problem
                                            and not (handoff.get('需拍板') or assignment.get('extra_files'))
                                            and not assignment['stopped'].is_set())
                        if handoff.get('需拍板'):
                            assignment['reason'] = '本棒需要用户拍板。'
                        elif assignment.get('extra_files'):
                            assignment['reason'] = '本棒需要确认新增文件范围。'
                            results[m]['handoff'] = {}  # The confirmation card owns the next action.
                        elif not assignment['ok']:
                            assignment['reason'] = '本棒已停止。' if assignment['stopped'].is_set() else str(problem)
                        if assignment.get('relay') and assignment['done'].is_set():
                            self.relay.update(*assignment['relay'], output=handoff, evidence=assignment['evidence'])
                    self._record_stats(m, future.result(), recent_size, len(memories[m]), kind='build' if m == builder else 'chat')
                    after.submit(self._carry(self._wind_down), m, text, results[m], user_id)
        finally:
            after.shutdown(wait=True)
            self._discard_checkpoints(checkpoints)
            if builder and not submitted_builder:
                self._release_claim(builder)
        self._settle_handoff(assignment, results, builder)
        self.on_event('done', {'results': {m: r.get('error') is None for m, r in results.items()}})
        self._offer_round_actions(change, results, invited, text, user_id, builder)
        return results

    def _life_round(self, text, invited, user_id, recent, recent_size, attached, memories):
        """Several companions answer the user in turn; each sees what the ones before her said this round."""
        results, said = {}, []
        after = concurrent.futures.ThreadPoolExecutor(max_workers=len(invited))
        try:
            for m in random.sample(invited, len(invited)):  # not always the same one first
                if self._cancel(m).is_set():
                    continue
                self.on_event('thinking', {'member': m})
                prompt = self.prompt(m, invited, text, memories[m], recent, attached=attached, before=said)
                outcome = self._timed(m, prompt, None, self._stream_life_answer(m))
                results[m] = self._finish(m, outcome, user_id)
                self._record_stats(m, outcome, recent_size, len(memories[m]))
                if results[m].get('error') is None and results[m].get('text'):
                    said = said + [f'{self.label(m)}：{results[m]["text"][:600]}']
                after.submit(self._carry(self._wind_down), m, text, results[m], user_id)
        finally:
            after.shutdown(wait=True)
        self.on_event('done', {'results': {m: r.get('error') is None for m, r in results.items()}})
        return results

    def _summarize(self, text, invited, user_id, recent, recent_size, attached, named, last_round, unasked=False):
        """Summarize the last round's visible answers with one read-only call."""
        memories = self._prepare(text, invited, user_id)
        synth = modes.synthesiser(invited, named)
        drafts = [(r['member'], r['text']) for r in last_round]
        if not drafts:
            self.on_event('done', {'results': {}})
            return {}
        listing = '\n\n'.join(f'【{self.label(m)}】\n{d[:6000]}' for m, d in drafts)
        self.on_event('thinking', {'member': synth, 'summarising': True})
        # The summary may assign action to any invited, writable member.
        change = self.change_plan('', [])
        if unasked:
            change['unasked'] = True
        elif self.project() and not self.in_life():
            change['able'] =[m for m in invited if getattr(self.members[m], 'can_change_files', False)]
        prompt = self.prompt(synth, invited, text, memories[synth], recent, attached=attached,
                             style='summary', drafts=listing, change=change)
        if change['able']:
            prompt = ASSIGNMENT.apply(prompt, invited, getattr(prompt, 'english', False))
        # the agreed answer is seen as it is written (drafts never); read-only, it hands the work out (found 2026-11-06:
        # the summariser had full permissions and "只写分工，不动手改文件" at the same time)
        outcome = self._timed(synth, prompt, show=True, free=False)
        result = self._finish(synth, outcome, user_id, joint=[m for m, _ in drafts])
        self._record_stats(synth, outcome, recent_size, len(memories[synth]))
        self._wind_down(synth, text, result, user_id)
        self.on_event('done', {'results': {synth: result.get('error') is None}})
        if self._cancel(synth).is_set() or unasked:  # pictures alone: she asked, nothing starts from this round
            return {synth: result}
        if result.get('switch'):
            self._offer_switch(synth, result['switch'], text, user_id, result.get('build'))
        elif result.get('assignments'):
            self._offer_assignments(result['assignments'], invited, text, user_id)
        elif synth in change['able'] and result.get('wants_build'):
            self._offer_build(synth, result['wants_build'], text, user_id)
        return {synth: result}

    def _taken(self, entries):
        """Tell the window who just became busy and with what. Found 2026-11-01: the member list only turned busy
        on 'thinking', so a member waiting for claimed files (busy already, not answering yet) showed "已登录"
        while the chat said she was busy, and one marked by 'thinking' showed "忙：" with no task."""
        for member, entry in entries.items():
            self.on_event('working', {'member': member, 'task': entry.get('task', ''),
                                      'execution': entry.get('execution_id'), 'lane': self._task_lane(entry)})
        self._home_to_desk(entries)  # (called to work: her body goes to her desk at home -- homescene)

    def _free(self, member, entry=None):
        entry = self._task_entry(member) if entry is None else entry
        if self._release_task(member, entry):
            self.on_event('free', self._task_free_event(member, entry))
            self._home_recover(member)

    def _timed(self, member, prompt, project=None, show=False, free=True, *, checkpoints=None):
        """Run one member and measure it; failures are measured too and returned, not raised.
        show: the answer the user sees, shown while it is being written (drafts and drawings are not).
        free: a member with maximum permissions works in the project (_free_change); False keeps her read-only."""
        free = free and not self._project_readonly(member)
        if not free and (entry := self._task_entry(member)) is not None:
            entry['call_readonly'] = True
        if project is None and free and self._full_round(member):
            return self._free_change(member, prompt, getattr(prompt, 'user', str(prompt)), show, checkpoints)
        gate = self._project_gate(member, prompt) if free and not project else None
        english = getattr(prompt, 'english', self.prompt_english())
        notices = self._notices_in_prompt(member, prompt, english=english)
        account = Accounting(self.net, member, 'build' if project else
                             'draw' if (self._task_entry(member) or {}).get('drawn') is not None else 'chat')
        stats = {'prompt_chars': len(prompt), 'sent_chars': 0, 'fetches': 0, '_accounting': account,
                 'prompt_english': english, 'forked': getattr(prompt, 'forked', False)}
        if member in self.companions:
            stats['companion_prompt'] = prompt
        if not free:
            stats['readonly_round'] = True
        if project:
            stats['open_workdir'] = project
        if gate is not None:
            stats['project_gate'] = gate
        journal = None
        if getattr(self.members[member], 'records_work', False) and not self.in_life():
            journal = stats['journal'] = worklog.Journal(self.net, member, self.project() or project, self.net.turn, active=bool(project))
            journal.begin(prompt, project or self.project(), blocked=round_notice_reporter(self, member, stats, 'tool_blocked'))
        started, attempt = task_clock.awake_now(), 0
        while True:
            attempt += 1
            stats['attempt'] = attempt  # Accounting marks each actual request made by a retry.
            stats.pop('registered_handoff', None)
            stats.pop('registered_notes', None)
            try:
                reply = self.converse(member, prompt, stats, project, show=show)
                stats['reply'] = gate.visible_reply(reply) if gate else reply
                if notices:
                    with self.net.lock:
                        self.net.db.execute(f"UPDATE notices SET told=1 WHERE id IN ({','.join('?' * len(notices))})", notices)
                break
            except Exception as exc:
                if isinstance(exc, ToolSafetyBlocked) and account.execution:
                    progress_metadata(self.net, account.execution, safety_blocked=True)
                saved_picture = (stats.get('early_gallery') or {}).get('ids')
                retry = not (stats['forked'] or project or (self._task_entry(member) or {}).get('branch_summary') or (gate and gate.state) or stats.get('opened_items') or saved_picture) and attempt <= len(self.retry_waits) and transient(exc) and not self._cancel(member).is_set()
                account.error('build' if project else 'chat', attempt, retry, exc)
                if not retry:
                    stats['error'] = exc
                    break
                wait = self.retry_waits[attempt - 1]
                self.on_event('retry', {'member': member, 'attempt': attempt, 'wait': wait, 'text': str(exc)[:300]})
                if self._cancel(member).wait(wait):
                    stats['error'] = RuntimeError('已停止。')
                    break
        stats.update(attempts=attempt, seconds=task_clock.awake_now() - started)
        try:
            if journal:
                journal.finish(hide_internals(strip_tool_calls(stats.get('reply', ''))), stats.get('error'))
                stats['work_chapter'] = journal.id
                stats.pop('journal', None)
        finally:
            if gate:
                stats.pop('project_gate', None)
                gate.finish(stats)
        return stats

    def _record_stats(self, member, stats, recent_size, memory_chars, kind='chat'):
        account = stats.get('_accounting') or Accounting(self.net, member, kind)
        account.stats(stats, recent_size, memory_chars, kind)

    # Shows a reply while it is written (user request 2026-10-28): the whole visible part so far, a few times a
    # second, never a hidden block. Chat drafts are replaced; work openings stay above the final reply.
    _streamer = _streamer

    def converse(self, member, prompt, stats=None, project=None, show=False):
        with RoundFiles(self, member) as files:
            prompt = ROUND_ATTACHMENTS.apply(prompt, files, prompt)
            if stats and (gate := stats.get('project_gate')):
                gate.attachment_paths = tuple(path.resolve() for path in files.paths.values())
            return self._converse(member, prompt, stats, project, show, files)

    def _converse(self, member, prompt, stats=None, project=None, show=False, files=None):
        stats = stats if stats is not None else {'sent_chars': 0, 'fetches': 0}
        with round_delivery(stats) as delivery, (self.round_scratch(member) if project else contextlib.nullcontext()) as scratch:
            connector = self.members[member]
            # The same for a worker: these rules sit in the base, and any difference there loses the cached prefix.
            native = isinstance(connector, CLIConnector) and connector.can_draw and not getattr(connector, 'text_only', False)
            english = getattr(prompt, 'english', False)
            prompt = DELIVERY_HOW_TO.apply(prompt, native, not self.in_life(), english)
            prompt = DELIVERY_FOLDER.apply(prompt, delivery.instruction(english=english), project)
            if scratch:  # where to put it and why: build.builder_prompt, the same every round
                prompt = SCRATCH_FOLDER.apply(prompt, scratch, english)
            return self._converse_with_delivery(member, prompt, stats, project, show, files)

    def _converse_with_delivery(self, member, prompt, stats=None, project=None, show=False, files=None):
        """Call one member; while it asks for memory (and rounds remain), fetch and ask again. The work scene of the
        one loop (_turns): what each call sends and takes along, and what her answer asks for."""
        stats = stats if stats is not None else {'sent_chars': 0, 'fetches': 0}
        account = stats.get('_accounting') or Accounting(
            self.net, member, 'build' if project else
            'draw' if (self._task_entry(member) or {}).get('drawn') is not None else 'chat')
        stats['_accounting'] = account
        # (user 2026-11-10: "家里就是家里，工作就是工作" -- what piled up at home waits for her next waking at home, and
        # a home call written in a work reply is not run; both used to ride along here)
        english = getattr(prompt, 'english', False)
        if project:
            prompt = PREVIEW_ADDRESS.apply(prompt, project, english)
        # A worker keeps the planner's text whole; open_item is refused when she calls it.
        if stats.get('readonly_round') and not stats.get('forked') and isinstance(prompt, layers.Layered):
            how = en.OPEN_ITEM_HOW if english else OPEN_ITEM_HOW
            prompt = prompt._with(base=prompt.base.replace('\n- ' + how, ''))
        shell, servers = None, {}
        if getattr(self, 'mcp_root', None) is not None:
            # Keep this request's plugins off the shared connector: a companion can be using it at the same time.
            shell, key = self.members[member], member
            if member in self.companions:
                shell, key = getattr(shell, 'base', None), getattr(getattr(shell, 'persona', None), 'model_member', '')
            if shell is not None:
                user_round = not {'peer_chat', 'home'} & set((self._task_entry(member) or {}))
                servers = self.mcp_servers_for(work=bool(project) and member not in self.companions, member=key,
                                               paid=user_round, editor_read=user_round and member not in self.companions)
                if member in self.companions and not self.pulse.allows('online_material'):
                    servers.pop('search', None)
                    if key in ('deepseek', 'gemini'):
                        prompt = SEARCH_OFF.apply(prompt, SEARCH_OFF_EN if english else SEARCH_OFF_NOTICE)
                shell.mcp_cache = mcp_list.path(self.mcp_root).with_name(mcp_list.CACHE)
                prompt = PAID_SERVICES.apply(prompt, servers, english)
        fetched, taken, file_images = [], {}, []  # Keep numbered pictures in delivery order across calls.
        if (entry := self._task_entry(member)) and entry.get('fork_prompt'):
            self._capture_fork(entry, stats, fetched, files, taken, file_images)
        truncated_originals = getattr(prompt, 'truncated_originals', ())
        rounds = self.fetch_limit('rounds')
        count = stats.get('_fetch_budget', dict(memory=0, take=0, find=0))
        call = {}  # what this call took along, read again once it is answered
        # The web is each shell's own tool now (2026-11-06): Claude's and GPT's web search, Codex's live search, a
        # search plugin for DeepSeek (mcp.json). Leswi's <查资料> (Bing snippets, one more model call per lookup) is gone.

        def sending():
            left, extra = rounds - count['memory'], ''
            if fetched:
                if left:
                    hint = f'本轮还可以再取 {left} 次记忆。'
                elif truncated_originals:
                    hint = '本轮常规翻记忆次数已用完；近期对话里标了编号的截断原话仍可取回。'
                else:
                    hint = '本轮不能再取记忆了，请直接回答；缺什么就说明缺什么。'
                extra = '\n\n继续回答用户这次说的话。' + hint
            sent = self._with_fetched(prompt, stats, fetched, extra, private_images=bool(taken or file_images))
            stats['sent_chars'] += len(sent)
            return sent

        def along():
            entry = (self._task_entry(member) or {})
            own = list(entry.get('images') or [])
            switch = getattr(self.members[member], 'model_for', None)
            if project and entry.get('shared_images') and switch and switch(project) != switch(project, own[-1:]):
                # A change round with a model of its own for changes (DeepSeek's v4-pro sees no pictures): pictures that
                # only came along from earlier messages must not keep her on the chat model (found 2026-11-02).
                own = own[:len(own) - entry['shared_images']]
            images, drawn = own + [picture for picture, _ in taken.values()] + file_images, entry.get('drawn')
            # Plain chat reads too (user 2026-11-17): a skill's full text sits in its folder, and without file tools the
            # path the skill read gives led nowhere.
            read = (self.project() or str(CLIConnector.chat_folder())) if not project and drawn is None \
                and getattr(self.members[member], 'can_read_project', False) else None
            options = ({'project': project} if project else {}) | ({'images': images} if images else {}) | \
                ({'drawn': drawn} if drawn is not None else {}) | \
                ({'brief': entry.get('brief')} if drawn is not None and getattr(self.members[member], 'draw_on_web', False) else {}) | \
                ({'read': read} if read else {})
            if (gate := stats.get('project_gate')) is not None:
                options['project_gate'] = gate
            if memory is not None:
                options['tool_session'] = memory
            if stats.get('journal'):
                options['journal'] = stats['journal']
            if not stats.get('forked'):
                self._picture_options(member, entry, stats, options)
            if (project or read) and (isinstance(self.members[member], CLIConnector)
                                      or getattr(self.members[member], 'reports_progress', False)):
                # 正在改项目 (user 2026-11-06): whatever path the round takes — API tools, Codex's or Claude's own tools,
                # a change round or a chat round with the project bound — one line saying she is changing it and what
                # she last did. The line appears the first time she writes or runs a command, not while she only reads.
                call.setdefault('touched', False)  # tracked from here: answer() may then run a fetch (2026-11-23)

                def progress(activity):
                    if str(activity or '').startswith(CHANGE_WORDS):
                        call['touched'] = True
                    if options.get('on_text') and options['on_text'].work:
                        options['on_text'].freeze()  # Reads freeze too, before CHANGE_WORDS filters the panel status.
                    if not stats.get('project_gate') or stats['project_gate'].state:
                        self._change_activity(member, activity, CHANGE_WORDS)
                options['progress'] = progress
            if show and drawn is None and getattr(self.members[member], 'streams', False):
                options['on_text'] = call.get('stream') if project and call.get('stream') else self._streamer(
                    member, opening=bool(project), origin={'execution': entry.get('execution_id'), 'lane': self._task_lane(entry)},
                    visible=gate.visible_reply if gate else None)
                call['stream'] = options['on_text']
                if gate:
                    gate.on_start = options['on_text'].start_work
                if (project or gate) and options.get('journal'):
                    options['journal'] = _OpeningObserver(options['journal'], options['on_text'])
            original = entry.get('since')
            stage = ('合作讨论' if '[内部讨论]' in prompt else '合作汇总' if '[合作汇总]' in prompt else
                     '汇总上一轮' if '[汇总上一轮]' in prompt else '动手' if project else '画图' if drawn is not None else '回答')
            if original:
                self.dispatch_event(original, member, stage, '开始调用，未确认送达')
            if entry.get('relay'):
                self.relay.update(*entry['relay'], attempted=entry.get('relay_pictures', []))
            call.update(entry=entry, images=images, drawn=drawn, original=original, stage=stage, started=time.time())
            return dict(options, retry=stats.get('attempt', 1) > 1)

        def took(reply):
            entry = call['entry']
            self._collect_chat_pictures(member, call, stats)
            shots = getattr(self.members[member], 'take_shots', None)
            if callable(shots):  # screenshots her tools made this call: shown under her answer (_finish)
                stats.setdefault('shots', []).extend(shots())
            notice = getattr(self.members[member], 'model_notice', lambda *_: None)(project, call['images'])
            if isinstance(notice, str) and notice:  # any call of the round that changed model for pictures; told below her reply (_finish)
                stats['model_notice'] = notice
            if entry.get('relay'):
                self.relay.update(*entry['relay'], delivered=entry.get('relay_pictures', []))

        def failed():
            if call['original']:
                self.dispatch_event(call['original'], member, call['stage'],
                                    '已按要求停止' if self._cancel(member).is_set() else '调用失败，未确认送达')

        def answer(reply, _turn):
            original, stage, images = call['original'], call['stage'], call['images']
            gate, (reply, card_tags) = stats.get('project_gate'), separate_question_tags(reply)
            if ((gate and gate.state or project and call.get('touched') is not False) and FETCH_BLOCKS.search(reply or '')
                    and FETCH_BLOCKS.sub('', reply).strip()):
                # A change round is never run again for a fetch in its final report (found 2026-11-06: the whole build
                # ran again, which could redo or double the edits, and at the fetch limit the finished work was
                # reported as an error). The block is taken out; the finished work and its report stand.
                # Found 2026-11-23: a fetch with one line before it, before she had written anything or run a command,
                # was dropped too and the round ended on that line. Where her steps are tracked and none changed
                # anything, calling her again redoes nothing, so the fetch is run.
                if original:
                    self.dispatch_event(original, member, stage, '收到回复')
                return FETCH_BLOCKS.sub('', reply).strip() + card_tags
            document = files.take(reply, room=max(0, MAX_IMAGES - len(images) + len(file_images))) if files else None
            if document is not None:
                material, pictures = document
                file_images[:] = pictures
                if stats.get('journal'):
                    stats['journal'].tool_result('取附件', material)
                fetched.append(material)
                return MORE
            wants = take_request(reply)
            parsed = fetch.parse(reply) if wants is None else None
            restored = ''
            if parsed and not parsed[1] and truncated_originals:
                request, _problems = parsed
                restored = self.restore_context_originals(member, request, truncated_originals, stats)
                if restored:
                    fetched.append(restored)
                    if not any(request.get(key) for key in ('search', 'chapters', 'originals', 'skills', 'work')):
                        return MORE
            if memory is not None and parsed and any(parsed[0].get(k) for k in ('search', 'chapters', 'originals')):
                memory.begin_reply()
                if memory.take_reply():
                    fetched.append('请用记忆工具')
                    return MORE
                if restored:
                    fetched.append('本轮常规翻记忆次数用完，其余记录未读取。')
                    return MORE
                return FETCH_BLOCKS.sub('', reply).strip() or '本轮取记忆次数用完，未能取得记录。'
            if wants is not None:
                if original:
                    self.dispatch_event(original, member, stage, '收到取图请求')
                room = min(TAKE_MAX - len(taken), MAX_IMAGES - len(images))
                result = self.fetch_round_pictures(member, wants, taken, count, room)
                if stats.get('journal'):
                    stats['journal'].tool_result('取图', result)
                if result not in fetched:
                    fetched.append(result)
                return MORE
            if original:
                self.dispatch_event(original, member, stage, '收到取资料请求' if parsed is not None else '收到回复' if reply else '返回空回应')
            if parsed is None:
                return (reply or '') + card_tags
            stats['fetches'] += 1
            if not rounds - count['memory']:
                stats['limit_hits'] = stats.get('limit_hits', 0) + 1
                if restored:
                    fetched.append('本轮常规翻记忆次数用完，其余记录未读取。')
                    return MORE
                raise RuntimeError(f'{self.label(member)} 取记忆次数用完仍没有给出回答，本轮未记录它的发言。')
            count['memory'] += 1
            request, problems = parsed
            self.on_event('fetch', {'member': member, 'problems': problems, **fetch.said_as(fetch.describe_parts(request))})
            result = self.fulfil(member, request, problems, count['memory'], stats)
            if stats.get('journal'):
                stats['journal'].tool_result('取记忆', result, kind='翻记录', arguments=request)
            fetched.append(result)
            return MORE

        def over():
            raise RuntimeError(f'{self.label(member)} 本轮多次取资料后仍未给出回答。')

        with (mcp_list.request(shell, servers, round_notice_reporter(self, member, stats, 'plugin_start_failed')),
              work_tools(self, member, stats, count, truncated_originals=truncated_originals) as memory):
            try:
                return self._turns(member, types.SimpleNamespace(
                    limit=rounds + TAKE_ROUNDS + FIND_ROUNDS + FILE_ROUNDS + len(truncated_originals) + 2
                          + (self.fetch_limit('cli_calls') if memory and memory.per_call else 0), account=account, stopped=lambda _turn: False,
                    prompt=sending, options=along, took=took, failed=failed, answer=answer, over=over, stats=stats))
            finally:
                if call.get('stream'):
                    call['stream'].close()

    def _turns(self, member, scene):
        """B2: the one loop of a round, at work and at home. Each call: the scene's prompt, sent through its ledger
        (Accounting: every request recorded where the scene says) with her stop signal; the scene reads the answer and
        runs what it asked for, returning the round's result or MORE to call her again. The scene keeps its own ending
        and its own checks (stopped: a closed home; over: the limit reached)."""
        for turn in range(scene.limit):
            if scene.stopped(turn):
                return None
            options, inbox = scene.options(), INBOX.get()
            stream = options.get('on_text')
            token = INBOX.set(_OpeningObserver(inbox, stream, getattr(self.members[member], 'provider', '') == 'claude')
                              if inbox and stream and (options.get('project') or options.get('project_gate')) else inbox)
            work_net = getattr(scene, 'ledger', self.net)
            if self.home_backend is not None and not self.in_life() and not getattr(scene, 'home', None):
                self.home_backend.connect_space(member, self.space_id)
            scope = (getattr(work_net, 'own_space', ''), member) if (
                not self.in_life() and member not in self.companions and getattr(work_net, 'own_space', '')) else None
            memory_token = CLAUDE_SCOPE.set(None if (getattr(scene, 'stats', None) or {}).get('forked') else scope)
            try:
                try:
                    reply = self._send_context(scene, member, turn, **options)
                finally:
                    CLAUDE_SCOPE.reset(memory_token)
                    INBOX.reset(token)
                    if stream and not stream.work:
                        stream.close()  # No delayed partial may overwrite a final reply or the next fetch.
                scene.took(reply)
            except Exception:
                scene.failed()
                raise
            result = scene.answer(reply, turn)
            if result is not MORE:
                if stream and stream.work:
                    stream.finish(reply)  # The last step may stream a final answer after a late interjection.
                return result
        return scene.over()

    def fetch_limit(self, which):
        """rounds / expand / search: the user's setting; a test may fix the rounds in the constructor."""
        if which == 'rounds' and self.fetch_rounds is not None:
            return self.fetch_rounds
        return self.net.setting('fetch_' + which)

    def fulfil(self, member, request, problems, number, stats=None):
        """Exactly what was asked, within the limits; refusals are stated, never silently dropped.
        Every limit hit is counted (stats['limit_hits']) so the limits can be tuned from real use."""
        stats = stats if stats is not None else {}
        scope = request.get('scope', 'work')
        if scope not in ('work', 'home'):
            return '错误：范围只能是 work（工作）或 home（自己的家）。'
        if scope == 'home':
            if member not in self.members:
                return '错误：这一轮没有连接到自己的家网。'
            if self.home_backend is None and self.prepare_home is not None:
                self.prepare_home()
            if self.home_backend is None:
                return '错误：这一轮没有连接到自己的家网。'
            if self.in_life():
                return '错误：这里不能读取工作区的家园记忆。'
            net = self.home_backend.net(member, self.space_id)
        else:
            net = self.net
        readonly = scope == 'home' or stats.get('_home_memory', False)
        max_search = self.fetch_limit('search')
        out = [f'[翻到的 · 第 {number} 次]', '范围：' + ('自己的家网' if scope == 'home' else '工作网')] + ['请求有问题：' + p for p in problems]
        for query in request['search'][:max_search]:
            lines = fetch.search_memory(self, net, member, query, readonly)
            out.append(f'搜索“{query}”：' + ('\n' + '\n\n'.join(lines) if lines else '没有找到。'))
        if len(request['search']) > max_search:
            stats['limit_hits'] = stats.get('limit_hits', 0) + 1
            out.append('超出每次搜索上限，未搜索：' + '、'.join(request['search'][max_search:]))
        format_original, numbered_lines = self.memory_file_formatter(net, readonly)
        lane = '' if readonly else chapters.entry_lane(net, self._task_entry(member))  # where she answers (a call: its own)
        opened = request.get('chapters', [])  # a chapter's words as they were said (chapters.py); three per fetch
        for key in opened[:3]:
            if isinstance(key, str) and worklog.KEY.fullmatch(key):
                out.append(worklog.open_chapter(net, member, key, self.label))
            elif isinstance(key, str) and re.fullmatch(r'导入[0-9]{1,15}', key):
                out.append(chat_archive.read_for(self, net, member, readonly, key))
            else:
                out.append(chapters.open_chapters(net, member, [key], self.label, mark=not readonly, format_original=format_original, lane=lane))
        if len(opened) > 3:
            stats['limit_hits'] = stats.get('limit_hits', 0) + 1
            out.append('一次最多打开 3 章，未打开：' + '、'.join(f'第 {c} 章' for c in opened[3:]))
        wanted = request['originals']
        reads = stats.setdefault('_source_reads', {}) if readonly else {}
        left = max(0, net.read_quota - reads.get(scope, 0)) if readonly else net.reads_left(member, (self._task_entry(member) or {}).get('original_reads'))
        allowed = wanted[:left]
        if readonly:
            reads[scope] = reads.get(scope, 0) + len(allowed)
        out.extend(self._originals(member, allowed, net=net, track=not readonly, format_original=format_original))
        if len(allowed) < len(wanted):
            stats['limit_hits'] = stats.get('limit_hits', 0) + 1
            out.append('本轮原话额度已用完，未读取：' + ' '.join(f'#{n}' for n in wanted[len(allowed):]))
        if request.get('skills') or request.get('skill_search'):
            out.extend(self.skills.search(query) for query in request.get('skill_search', [])[:2])
            out.extend(self.skills.read(name) for name in request.get('skills', [])[:2])
        if request.get('work'):
            out.append('这里不能看别的空间。')
        result = '\n'.join(out)
        return result + '\n' + FILE_HOW if any(line in result for line in numbered_lines) else result

    def restore_context_originals(self, member, request, delivered, stats):
        ids = fetch.context_originals(request, delivered)
        if not ids:
            return ''
        request['originals'] = [original for original in request['originals'] if original not in ids]
        format_original, numbered_lines = self.memory_file_formatter(self.net, False)
        lines = self._originals(member, ids, format_original=format_original, from_context=True)
        result = '[补齐近期对话]\n' + '\n'.join(lines)
        if any(line in result for line in numbered_lines):
            result += '\n' + FILE_HOW
        if stats.get('journal'):
            stats['journal'].tool_result('补齐近期对话', result, kind='补齐近期对话')
        return result

    def _originals(self, member, ids, net=None, track=True, *, format_original=None, from_context=False):
        net = self.net if net is None else net
        out = []
        with net.lock:
            rows = net.db.execute(f"SELECT id, speaker, member, session, created FROM originals WHERE id IN ({','.join('?' * len(ids))})",
                                       list(ids)).fetchall() if ids else []
        mine = {r['id']: r for r in chapters.visible_rows(net, rows, member)}
        for i in ids:
            if any(r['id'] == i for r in rows) and i not in mine:  # someone else's private thinking, or a hidden round
                out.append(f'原话 #{i}：不在你能看的记录里。')
                continue
            try:
                record = net.read_original(member, [i], track=track, from_context=from_context,
                                           ledger=(self._task_entry(member) or {}).get('original_reads'))[0]
            except KeyError:
                out.append(f'原话 #{i}：不存在。')
                continue
            except RuntimeError as exc:  # hash mismatch: say so instead of passing on altered words
                out.append(f'原话 #{i}：无法核对（{exc}）。')
                continue
            who = (chapters.speaker(mine[i], self.label, member) if i in mine else
                   '用户' if record['speaker'] == 'user' else self.label(record['member']))
            out.append(f'原话 #{i}（{who}，{said_at(mine[i]["created"])}）：' + (format_original(i, record['text']) if format_original else record['text']))
        return out

    def _show_opened_items(self, outcome, after):
        for target in outcome.get('opened_items', ()):
            text = '已打开：' + target
            self.keep_notice(text, 'opened_item', after=after)
            self.on_event('notice', {'kind': 'opened_item', 'text': text, 'after': after, 'kept': True,
                                     'lane': chapters.lane_of(self.net, after)})

    def _finish(self, member, future, user_id, joint=None, drawn=None, task=None, planning=False, conclusion=None):
        """joint: the members whose answers this summary brings together."""
        outcome = future.result() if hasattr(future, 'result') else future
        def finish(accepted):
            return self._finish_reply(member, accepted, user_id, joint, drawn, task, planning, conclusion)
        if 'companion_prompt' in outcome and 'error' not in outcome:
            return self._checked_life_round(member, outcome, finish)
        return finish(outcome)

    def _finish_reply(self, member, outcome, user_id, joint, drawn, task, planning, conclusion):
        built = outcome.get('build')  # a failed change round may still have changed files: always pass it on
        if 'error' in outcome:
            self._show_opened_items(outcome, user_id)
            # Stopped by the user (or by closing Leswi) is not a failure: no retired-version hint, no red line
            # (found 2026-10-30: pressing stop showed "如果这个版本已经停用…" in red).
            stopped = self._cancel(member).is_set()
            self.dispatch_event(user_id, member, '回答', '已按要求停止' if stopped else '本次未完成回复')
            pinned = self.pins.all().get(member)
            if pinned and not stopped and not isinstance(outcome['error'], ToolSafetyBlocked):
                outcome = dict(outcome, error=f"{outcome['error']}\n（{self.label(member)} 固定在 {pinned} 版本；如果这个版本已经停用，可以在设置里取消固定。）")
            text = str(outcome['error'])
            if stopped and text.startswith('已停止'):
                text = '已按你的要求停止' + text[3:]
            elif stopped:  # what the interrupted tool said on its way out is only detail
                text = '已按你的要求停止。' + (f'\n（停止时的报错：{text}）' if self.developer_mode() else '')
            self.on_event('error', {'member': member, 'text': text, 'attempts': outcome.get('attempts', 1),
                                    'execution': outcome.get('execution_id'), 'lane': chapters.lane_of(self.net, user_id),
                                    'still_busy': len(self._live_tasks(member)) > 1,
                                    # only when files really changed (found 2026-11-02: "没有文件改动" and "改动做到一半停了" together)
                                    'resumable': bool(built and built.get('id') and any((built.get('changes') or {}).values()) and not isinstance(outcome['error'], ToolSafetyBlocked)),
                                    'stopped': stopped})
            return {'error': str(outcome['error']), 'build': built, 'stopped': stopped}
        reply, questions, voice_requested = life_voice.reply_parts(outcome['reply'], self, user_id, member)
        reply, decision, decision_problem = strip_tool_calls(reply), None, ''
        if conclusion is not None:
            try:
                reply, decision = relay.take_decision(reply)
            except ValueError as exc:
                reply, decision_problem = relay.DECISION.sub('', reply).strip(), str(exc)
        reply, switch = self._take_switch(reply)  # resolve the project before applying action blocks
        if conclusion is not None:
            switch = None
        project_held = bool(switch or outcome.get('project_held'))
        choice = None
        try:
            if planning:
                reply, choice = relay.take_choice(reply)
            reply, relay_plan = relay.take_plan(reply)
            reply, relay_result = relay.take_result(reply)
            if relay_result.get('文件'):
                relay_result['文件'] = build.claim_paths(self.project(), relay_result['文件'])
            if relay_result.get('扩展文件'):
                relay_result['扩展文件'] = build.claim_paths(self.project(), relay_result['扩展文件'])
        except (ValueError, TypeError) as exc:
            reply = relay.RESULT.sub('', relay.PLAN.sub('', reply)).strip()
            relay_plan = []
            relay_result = {'需拍板': True, '问题': str(exc)}
            self.on_event('notice', {'text': '接力内容没有执行，需要核实：' + str(exc)})
        if member in self.companions:
            raw = chapters._identity_tag().sub('', reply).strip()
        else:
            with self._own_net(member) as own:
                raw = self._save_identity(own, member, reply)
        # Old <挂账>/<路线图> blocks written out of habit are hidden by split_notes; nothing acts on them (user 2026-11-06).
        cannot_problems = []
        if project_held:
            raw = CANNOT.sub('', raw).strip()
        elif not self.in_life():
            raw, cannot_problems = self._take_cannot(member, raw)  # a slip handed back as out of its scope (roadmap 30)
            raw = self._take_goods(member, raw)  # before skills are read: a slip's skills go home, not to the work library
        shown, items, problems = split_notes(raw)
        items.extend(outcome.get('registered_notes', {}).values())
        problems = problems + cannot_problems
        shown, _cited = split_used(shown)  # citing card numbers is gone with the cards; the tag is only taken out
        sticker, wanted, photo, slip_card, mood, slip_text = None, [], None, None, shown, ''
        if member in self.companions:
            shown = companion.MOOD.sub('', shown).strip()
            if self.in_life():
                shown, sticker, wanted, photo = self._life_media(member, shown, photo_turn=user_id is not None)
                slip_text, shown = shown, companion.VISIT_CARD.sub('', shown).strip()
        shown, uses, new_skills, skill_problems = skill_blocks.split(shown)
        shown, naming = names_module.take(shown)
        shown, wants_build = build.take_request(shown)  # she judged the user wants changes (asked at the action)
        try:
            shown, assignments = build.take_assignments(shown) if relay_plan is None else (build.ASSIGNMENTS.sub('', shown).strip(), relay_plan)
        except ValueError as exc:
            shown, assignments = build.ASSIGNMENTS.sub('', shown).strip(), []
            self.on_event('notice', {'text': str(exc)})
        if assignments is not None or planning:
            wants_build = None  # invalid or empty assignments must not fall back to a different builder
        if project_held or planning and relay_plan is None or conclusion is not None:
            wants_build = assignments = None
        if conclusion is not None:
            shown, handoff = calls.HANDOFF.sub('', shown).strip(), {}
        else:
            shown, handoff = self._read_handoff(member, calls.HANDOFF.sub('', shown) if planning else shown,
                                                relay_result, project_held, registered=None if planning else outcome.get('registered_handoff'), parallel_plan=build.parallel_plan(assignments))
        shown, discuss_end = self._take_discuss_end(shown)  # 讨论: her mark that it can end (calls._discuss_next)
        shown, showing, not_shown = take_shown(shown, '' if self.in_life() else self.project())  # pictures from the project
        for n, (_name, raw, *_rest) in enumerate((outcome.get('shots') or [])[:MAX_SHOTS], 1):  # her tools' screenshots
            showing.append((f'截图{n}.png', raw))
        problems = problems + skill_problems
        basis = None
        if joint is not None:
            shown, basis = modes.split_basis(shown)
        shown, delivered = take_resend(self, shown, user_id, outcome.get('delivery_files') or [])
        if not self.developer_mode():
            shown = hide_internals(shown)
        if outcome.get('delivery_notice'):
            shown += '\n\n' + outcome['delivery_notice']
        if decision is not None:
            decision.update(project=conclusion['project'], since=conclusion['since'])
            steps = '\n'.join(f'· {self.label(s["成员"])}：{s["做什么"]}'
                              + (f'（验收人：{self.label(s["验收人"])}）' if '验收人' in s else '')
                              for s in decision['steps'])
            shown = (f'决定卡\n定了什么\n{decision["agreed"] or "无"}\n\n'
                     f'还没定什么\n{decision["open"] or "无"}\n\n谁去做\n{steps or "无"}')
        pictures = [(name, raw) for name, raw, _kind in (drawn if drawn is not None else outcome.get('drawn', []))]
        early = outcome.get('early_gallery') or {}
        picture_ids = early.get('ids', [])
        picture_count = len(pictures) + len(picture_ids)
        record = shown + (f'\n（画了 {picture_count} 张图，在画廊里）' if picture_count else
                          '\n（图片：' + '、'.join(name for name, _ in showing) + '）' if showing else '')
        session = chapters.DECISION if decision is not None else chapters.JOINT if joint is not None else ''
        reply_id = self._record_round_answer(member, record, outcome.get('companion_record', self.net.record), user_id,
                     outcome.get('life_feedback', ('', '')), mood_prompt=outcome.get('companion_prompt') if shown.strip() else None, session=session, decision=decision, model=self.model_of(member),
                     effort=self.effort_of(member), lane=chapters.lane_of(self.net, user_id), questions=questions, voice_requested=voice_requested,
                     voice_blocked=any((joint, picture_count, showing, sticker, delivered, questions, photo, companion.VISIT_CARD.search(slip_text), decision)),
                     prompt_details=account.prompt_details if (account := outcome.get('_accounting')) else None,
                     sticker_count=sticker or '' if self.in_life() and member in self.companions and (shown.strip() or sticker) else None)
        if member in self.companions:
            slip_card = self._keep_companion_actions(member, reply, mood, slip_text)
        if decision is not None:
            conclusion['decision_saved'] = True
        if self.in_life() and member in self.companions and shown.strip():
            self._slips_told(member)  # a visible answer was recorded; hidden blocks or an empty reply do not tell her
        self.note_model(member, self.model_of(member))
        gallery = self._link_round_pictures(task, user_id, reply_id, pictures, early, shown)
        kept = [sticker] if sticker else list(showing)
        kept += delivered
        if kept:  # One call: separate calls would restart indices and overwrite files.
            self._keep_files(reply_id, kept)
        self.looked.pop(member, None)
        if drawn is not None:
            items = []  # a drawing round hands over no memories; finishing it (定稿) makes one
        # The new architecture (2026-10-31): only what she writes about herself is kept; what happened is in the
        # chat itself, and a joint answer is no longer split into conclusion, reasons and rejected plans.
        items = [i for i in items if i.get('kind') == 'self']
        if member in self.companions and not self.in_life() and user_id is not None:  # kept with her line at home (_guest_keep)
            with self.busy_lock:
                self.guest_notes.setdefault((member, user_id), []).extend(items)
            self.caretaker.observe_reply(member, reply_id, [], user_id)
        else:
            self._observe_round_answer(member, reply_id, items, user_id)
        self._display_round_answer({'member': member, 'id': reply_id, 'text': shown, 'notes': len(items), 'problems': problems,
                                 'execution': outcome.get('execution_id'), 'still_busy': len(self._live_tasks(member)) > 1,
                                'joint': joint, 'drew': bool(gallery), 'asked_to_draw': drawn is not None, 'gallery': gallery,
                                **({'session': session, 'decision': self.decision_view(reply_id, decision)} if decision is not None else {}),
                                'model': self.model_of(member) if self.developer_mode() else ''}, has_questions=bool(questions))
        self._life_media_later(member, wanted, photo, reply_id)
        self._show_opened_items(outcome, reply_id)
        if slip_card:  # right below her answer: the three fields word for word, the cost and where it goes
            self.on_event('slip_request', slip_card)
        if drawn is None and not project_held and not planning and conclusion is None:
            self._skill_blocks(member, uses, new_skills, user_id)
        if naming and conclusion is None:
            self._take_names(member, naming)
        if outcome.get('model_notice'):  # user 2026-11-01: a change round with pictures says it ran on the chat model
            self.on_event('notice', {'text': outcome['model_notice']})
        if not_shown:
            self.on_event('notice', {'text': f'{self.label(member)} 想附上的图片有没附上的：' + ' '.join(not_shown)})
        for problem in cannot_problems:  # the window shows no problems on a reply; this one the user must see
            self.on_event('notice', {'text': f'{self.label(member)}：{problem}'})
            self.keep_notice(problem, 'notice', member)  # and she hears it the next time she is asked
        if unclosed_tags(shown):  # what she meant to hand over sits in a code block that never closed (notes.py)
            self.on_event('notice', {'text': f'{self.label(member)} 的回答里有一段代码没写结尾的 ```，'
                                             '后面原本要交给软件的内容被当成了示例，没有生效。'})
        return {'id': reply_id, 'text': self._round_answer_text(reply_id, shown), 'notes': items, 'problems': problems, 'build': built, 'wants_build': wants_build,
                **({'team_choice': choice} if choice else {}),
                **({'decision_problem': decision_problem} if decision_problem else {}),
                'switch': None if planning else switch, 'assignments': assignments, 'relay_result': relay_result, 'handoff': handoff,
                'discuss_end': discuss_end}

    def _take_names(self, member, naming):
        """She took the name or nickname the user gave her in the chat (names.py): applied at once, said in the chat."""
        for item in naming:
            before = self.label(member)
            try:
                name, nicks = names_module.changed(self.names.get(member), item)
                self.set_name(member, name, nicks)
            except (ValueError, KeyError) as exc:
                self.on_event('notice', {'text': f'{before} 想用这个称呼，但没改成：{exc}'})
                continue
            if '名字' in item:
                text = f'以后 {before} 就叫「{self.label(member)}」了（叫原来的名字也认）。'
            elif '外号' in item:
                text = f'{self.label(member)} 收下了外号「{item["外号"]}」，以后这么叫也认。'
            else:
                text = f'{self.label(member)} 不再用「{item["不用"]}」这个称呼了。'
            self.on_event('notice', {'text': text + '想改回来可以在设置 → 名字里改。'})
            self.on_event('renamed', {'member': member, 'label': self.label(member)})

    def stop_round(self, member=None, clear_requests=True):
        """Stop one member (member=...) or everyone who is working."""
        with self.busy_lock:
            for job in self.draw_queue:
                if member is None or job['member'] == member:
                    job['stopped'] = True
                    if job.get('cancel'):
                        job['cancel'].set()
            self.draw_ready.notify_all()
            pending_relays = [rid for rid, request in self.build_requests.items()
                              if clear_requests and ('relay_items' in request or 'team_choice' in request) and
                              (member is None or request['member'] == member or any(item['成员'] == member for item in request.get('relay_items', [])))]
            for rid in pending_relays:
                request = self.build_requests.pop(rid)
                self.on_event('build_answered', {'id': rid, **({'cancelled': True} if request.get('team_choice') or request.get('team_plan') else {})})
            if pending_relays:
                self._save_relay_requests()
            for job in list(self.assignment_jobs):
                if member is None or job['ticket'][0] == member:
                    if not clear_requests:
                        job['shutdown'] = True
                    job['stopped'].set()
                    self._finish_assignment(job)
            for m, stopped, _, _ in self.build_waiters:
                if member is None or m == member:
                    stopped.set()
            targets = [member] if member else set(self.busy) | {self._claim_member(key) for key in self.file_claims} | set(self.members)
            for m in targets:
                self._stop_member_tasks(m)
                self._clear_abandoned_claims(m)
