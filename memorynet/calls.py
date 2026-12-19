"""Member handovers, held calls and dispatch of ready rounds."""
import json
import re
import threading
import time
import uuid
from .tags import outside_code
from .notes import strip_tool_calls
from . import chapters, lanes, layers, memory_tools, progress

HANDOFF = outside_code(r'<交给>\s*(.*?)\s*</交给>', re.S)
MARKER = outside_code(r'</?交给')
OPEN_LAST = outside_code(r'<交给>\s*(?!.*</?交给)', re.S)
USER = outside_code(r'(?<![\w@])@[ \t]*用户(?![A-Za-z0-9_])')
TIERS = ('单独审', '不用审')
MAX_REWORK = 2  # 需修改 sends a relay leg back to its member at most this often, then the user is asked (user 2026-11-23)
# 接力单 in the chat (user 2026-11-23): the order the user set is written down once, then the software follows it.
PLAN_HOW = ('用户定下几步的先后（谁做、谁验收、通过后谁接）时，写成 <接力单>[{"编号":"步骤名","成员":"成员标识","做什么":"交代",'
            '"文件":["相对路径"],"验收人":"成员标识"},{"编号":"下一步","成员":"成员标识","做什么":"交代","等谁":["步骤名"]}]</接力单>，'
            f'用户点确认后软件照单走：验收通过才开下一步，需修改就退回原成员修，最多退回 {MAX_REWORK} 次。')
REVIEW_HOW = ('结尾写 <交给>{{"审核结果":"通过"}}</交给>，或 <交给>{{"审核结果":"需修改","做什么":"哪里不对、要怎么改"}}</交给>。'
              '{after}写了结果，正文 @用户 只算汇报，不会停下；真要用户定，写 <交给>{{"成员":"用户","做什么":"要定什么"}}</交给>。')


def review_how(after, native=False):
    text = REVIEW_HOW.format(after=after)
    return memory_tools.handoff_example(text) if native else text


def _unique_fields(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('字段重复：' + key)
        value[key] = item
    return value


def _close_last(text):
    """She ended her reply with <交给>{...} and left out </交给> (GPT, 2026-11-19 14:32: the handoff showed as raw text and
    nobody got it). Only a whole JSON object with nothing after it is closed; a cut-off one stays an error."""
    m = OPEN_LAST.search(text)
    if not m:
        return text
    try:
        value, end = json.JSONDecoder().raw_decode(text, m.end())
    except ValueError:
        return text
    return text.rstrip() + '</交给>' if isinstance(value, dict) and not text[end:].strip() else text


def _to_user(value):
    """<交给>{"成员":"用户",...}</交给> is the same as @用户 in the text (DeepSeek wrote it so on 2026-11-11)."""
    return isinstance(value, dict) and str(value.get('成员', '')).strip() == '用户' and set(value) <= {'成员', '做什么', '审核', '理由', '审核结果'}


def _result_only(value):
    """<交给>{"审核结果":"通过"}</交给>: a review's result with nobody named; the software knows where it goes."""
    return isinstance(value, dict) and '审核结果' in value and not {'成员', '审核', '理由'} & set(value)


def _same_recipient(left, right):
    if '成员' not in left or '成员' not in right:
        return ('成员' not in left and '成员' not in right and left.get('审核结果') == right.get('审核结果'))

    def names(value):
        if isinstance(value, str):
            return value.strip().lower()
        if isinstance(value, list) and all(isinstance(t, str) for t in value):
            return {t.strip().lower() for t in value}

    target = names(left['成员'])
    return target is not None and target == names(right['成员'])


class CallsMixin:
    # Member mentions are prose. Only an explicit handoff dispatches the next leg.
    CALL_CHAIN = 4

    def _call_label(self, target):
        return ' 或 '.join(self.label(t) for t in target) if isinstance(target, list) else self.label(target)

    def _call_key(self, member):
        entry = self._task_entry(member)
        return (member, entry['cancel']) if entry and 'cancel' in entry else member

    def _call_gate(self, member):
        entry = self._task_entry(member)
        if entry and 'cancel' in entry:
            return entry.setdefault('call_gate', {})
        return getattr(self, '_call_gates', {}).get((self.space_id, member), {})

    def _call_authors(self, member):
        entry = (self._task_entry(member) or {})
        return list(dict.fromkeys([member, *entry.get('call_authors', [])]))

    def _handoff_ended(self, member, entry, result, text, action, sent):
        """Only observed edits and explicit review registrations create a missing-action card."""
        eid = (entry or {}).get('execution_id') or result.get('execution_id')
        row = progress.get(self.net, eid) if eid else None
        if not row:
            return
        meta = json.loads(row['metadata'])
        changes = (result.get('build') or {}).get('changes') or meta.get('changes') or {}
        if progress.changes_not_hers(self.net, eid, result.get('build')):
            changes = {}  # another member's edits seen during a round in which she changed nothing herself
        reviewed = (row['kind'] == 'review' or (entry or {}).get('progress_kind') == 'review') and not result.get('error')
        handed = sent and not action.get('reason')
        if ((any(changes.values()) or reviewed) and not handed and not action.get('user') and not action.get('review_result')
                and action.get('reason') != '交给用户等决定' and not USER.search(text)):
            progress.metadata(self.net, eid, missing_handoff=True, call_authors=self._call_authors(member))

    def handoff_state(self):
        """Durable unresolved cards are not limited to the most recent execution page."""
        with self.net.lock:
            rows = self.net.db.execute("SELECT * FROM executions WHERE metadata LIKE '%missing_handoff%' ORDER BY started").fetchall()
        missing = []
        for row in rows:
            meta = json.loads(row['metadata'])
            item = {'id': row['id'], 'member': row['member'], 'task': row['task'], 'project': row['project'],
                    'reason': meta.get('review_reason', ''), 'files': meta.get('changes') or {},
                    'authors': meta.get('call_authors', [row['member']])}
            if meta.get('missing_handoff'):
                missing.append(dict(item, text=f'{self.label(row["member"])} 这轮结束了，没有交给任何人'))
        with self.busy_lock, self.call_queue.mutex:
            queued = []
            for c in self.call_queue.queue:
                if not isinstance(c, tuple) or len(c) < 7 or c[4] != self.space_id:
                    continue
                context = c[6] or {}
                queued.append({'id': context.get('id', ''), 'from': c[0],
                               'candidates': c[1] if isinstance(c[1], list) else [c[1]],
                               'tier': context.get('tier'), 'reason': context.get('rationale'),
                               'task': context.get('task') or c[2], 'position': len(queued) + 1})
        return {'missing_handoffs': missing, 'queued_handoffs': queued}

    def _queued_handoff(self, call_id):
        # Caller holds the space lock and the queue mutex.
        if not call_id:
            raise ValueError('缺少交接编号。')
        item = next((c for c in self.call_queue.queue
                     if isinstance(c, tuple) and len(c) > 6 and c[4] == self.space_id
                     and (c[6] or {}).get('id') == call_id), None)
        if item is None:
            raise ValueError('这一棒已离开队列，请刷新查看。')
        return item

    def prioritize_handoff(self, call_id):
        with self.busy_lock, self.call_queue.mutex:
            item = self._queued_handoff(call_id)
            self.call_queue.queue.remove(item)
            self.call_queue.queue.appendleft(item)
        self._call_worker_start()
        return {'ok': True}

    def cancel_handoff(self, call_id, *, handled=False):
        with self.busy_lock:
            with self.call_queue.mutex:
                item = self._queued_handoff(call_id)
                self.call_queue.queue.remove(item)
            context = item[6] or {}
            if talk := context.get('discuss') or context.get('conclude'):
                self._end_discussion(talk)
            self._call_receipt(context, '已处理' if handled else '已取消')
            if context.get('parent'):
                progress.metadata(self.net, context['parent'], review_handoff=False, handoff_cancelled=not handled)
            if handled:
                short = str(context.get('task') or item[2]).partition('\n')[0][:80]
                text = f'已处理：{short}'
                card = {'from': item[0], 'to': item[1], 'reason': '已处理', 'text': text, 'resumable': False, 'lane': context.get('lane', '')}
                self.keep_notice(text, 'call_stopped', lane=card['lane'])
                self.on_event('call_stopped', card)
            self._relay_call_dropped(context, '排队中的验收已收起，接力单仍需明确验收结果。' if handled else '排队中的验收被撤掉了。')
        return {'ok': True}

    def _relay_call_dropped(self, context, reason):
        """A relay review that will never run (撤掉, or nobody left to take it) stops its sheet: the legs after it wait
        for that result and would wait forever (Codex review 2026-11-23)."""
        ref = (context or {}).get('relay')
        if not ref:
            return
        if self._relay_review_current(context):
            self._halt_relay(ref[0], reason)

    def assign_missing_handoff(self, eid, target=None):
        with self.busy_lock:
            card = next((c for c in self.handoff_state()['missing_handoffs'] if c['id'] == eid), None)
            if not card or (target is not None and (target not in self.enabled or target not in self.members or target in card['authors'])):
                raise ValueError('交接卡片或接收成员不可用，作者不能审核自己的改动。')
            row = progress.get(self.net, eid)
            meta = json.loads(row['metadata'])
            what = card['task'] + '\n\n上一轮的报告：\n' + meta.get('reply', '')
            self._take_call(card['member'], target, what, context={'user_dispatch': True, 'parent': eid,
                            'authors': card['authors'], 'kind': 'review', 'task': card['task']})
            self._deliver_calls(card['member'])
        return {'ok': True}

    def dismiss_missing_handoff(self, eid):
        """不用交 (user 2026-11-14): the user closes the card; the record keeps that she did, nothing is dispatched."""
        with self.busy_lock:
            if not any(c['id'] == eid for c in self.handoff_state()['missing_handoffs']):
                raise ValueError('这张交接卡片已经处理过了。')
            progress.metadata(self.net, eid, missing_handoff=False, handoff_dismissed=True)
        return {'ok': True}

    def _read_handoff(self, member, text, result=None, project_held=False, registered=None, dry=False, parallel_plan=False):
        """Parse actions, never intentions. Stop gates also cover a pre-registered reviewer."""
        if dry:
            text, result, project_held = '', None, False
        text = _close_last(str(text or ''))
        matches = HANDOFF.findall(text)
        shown = HANDOFF.sub('', text).strip()
        problem = ''
        value = registered if len(matches) <= 1 else None
        if len(matches) == 1:
            try:
                tagged = json.loads(matches[0], object_pairs_hook=_unique_fields)
            except ValueError as exc:
                value, problem = None, '交给动作格式错误：' + str(exc)
            else:
                if not isinstance(tagged, dict):
                    value, problem = None, '交给动作必须填写成员和要做什么。'
                elif registered is None:
                    value = tagged
                elif not _same_recipient(registered, tagged):
                    value, problem = None, '交给工具和标签指向不同的人。'
        to_user = _to_user(value)
        action = {'user': True} if to_user else {}
        if not dry:
            with self.busy_lock:
                entry = self._task_entry(member) or {}
                hop = entry.get('call_hop', 0)
                running = self.call_workers.get(threading.current_thread())
                if not hop and running and running[0] == member:
                    hop = running[1]
                reviewing = entry.get('progress_kind') == 'review'
            verdict = (value or {}).get('审核结果')
            returning_changes = entry.get('return_to') and _result_only(value) and verdict == '需修改'
            maybe_reported = not to_user and (returning_changes or reviewing and verdict in ('通过', '需修改'))
            user_gate = {'reason': '交给用户等决定', 'detail': '等待用户回话，本棒不再派发。'}
            has_recipient = isinstance(value, dict) and bool(value.get('成员'))
            if hop and (to_user or (not (has_recipient or maybe_reported) and USER.search(shown))):
                action = dict(user_gate)
            elif (result or {}).get('问题'):
                action = {'reason': '出错了', 'detail': str(result['问题'])}
            elif (result or {}).get('需拍板'):
                action = {'reason': '交给用户等决定', 'detail': '本棒需要用户决定，不再派发。'}
            elif project_held:
                action = {'reason': '交给用户等决定', 'detail': '项目待确认，尚未发出交接。'}
        try:
            if len(matches) > 1:
                raise ValueError('每棒只能交给一位成员。')
            if MARKER.search(shown):
                raise ValueError('交给动作没有完整闭合，或标签格式不正确。')
            if problem:
                raise ValueError(problem)
            if value is not None:
                only = _result_only(value)
                if (not isinstance(value, dict) or ('成员' not in value and value.get('审核') != '单独审' and not only)
                        or set(value) - {'成员', '做什么', '审核', '理由', '审核结果', '可修文件'}
                        or (only and not isinstance(value.get('做什么', ''), str))
                        or (not to_user and not only
                            and (not isinstance(value.get('做什么'), str) or not value['做什么'].strip()))):
                    raise ValueError('交给动作必须填写成员和要做什么。')
                if '审核' in value or '理由' in value:
                    if value.get('审核') not in TIERS or not isinstance(value.get('理由'), str) or not value['理由'].strip():
                        raise ValueError('审核须填写单独审或不用审，并写一句理由。')
                    action.update(tier=value['审核'], rationale=value['理由'].strip())
                self._review_scope(member, value, action)
                if '审核结果' in value:
                    if value['审核结果'] not in ('通过', '需修改'):
                        raise ValueError('审核结果须填写通过或需修改；尚未审完就不填。')
                    # A decision gate is not a completed review, even with an explicit result.
                    if not (result or {}).get('需拍板') and not (result or {}).get('问题') and not project_held:
                        action['review_result'] = value['审核结果']
                        if only:  # what to change, for a relay leg sent back; else it goes back to whoever asked
                            action['review_note'] = value.get('做什么', '').strip()
                            action['back'] = '审核结果：' + value['审核结果'] + ('。' + action['review_note'] if action['review_note'] else '')
                if not to_user and not only:
                    named = value.get('成员')
                    targets = [m for m in self.members if m in self.enabled] if named is None else named if isinstance(named, list) else [named]
                    if not targets or any(not isinstance(t, str) or not t.strip() for t in targets):
                        raise ValueError('成员须填写一个标识或非空候选人列表。')
                    targets = list(dict.fromkeys(t.strip().lower() for t in targets))
                    authors = self._call_authors(member)
                    entry = self._task_entry(member) or {}
                    if (len(targets) == 1 and targets[0] != member and value.get('审核') != '单独审'
                            and targets[0] in (entry.get('return_to'), entry.get('call_origin'))):
                        # A direct caller or the origin of an actual chain can receive its result.
                        action['back_to'] = targets[0]
                        targets = []
                        action.pop('tier', None)
                        action.pop('rationale', None)
                        action['back'] = value['做什么'].strip()
                    elif not (targets := [t for t in targets if t not in authors]):
                        raise ValueError('审核候选人排除作者后为空，不能把这一棒交给自己。')
                    if any(t not in self.members or t not in self.enabled for t in targets):
                        raise ValueError('接收成员不存在或当前不可用：' + '、'.join(targets))
                    if not action.get('reason') and targets:
                        action.update(target=targets if named is None or isinstance(named, list) else targets[0],
                                      what=value['做什么'].strip())
            if (result or {}).get('问题'):
                raise ValueError(str(result['问题']))
        except (ValueError, TypeError) as exc:
            action.pop('review_result', None)
            if not action.get('reason'):
                action = {'reason': '出错了', 'detail': str(exc)}
        if dry:
            return shown, action
        if parallel_plan and (self._task_entry(member) or {}).get('parallel_plan') and action.get('target'):
            action = {}
        if hop and maybe_reported and USER.search(shown) and not action.get('review_result'):
            action = dict(user_gate)
        if result is not None and action.get('reason'):
            # The existing durable scheduler must also stop dependent legs, without new jobs-layer rules.
            result['需拍板'] = True
            if action['reason'] == '出错了':
                result['问题'] = action.get('detail', '')
        with self.busy_lock:
            if not hasattr(self, '_call_gates'):
                self._call_gates = {}
            entry = self._task_entry(member)
            if entry and 'cancel' in entry:
                entry['call_gate'] = dict(action, hop=hop)
            else:
                self._call_gates[(self.space_id, member)] = dict(action, hop=hop)
        return shown, action

    def _call_at(self, sender, text, action=None, parent=None, original=None):
        """Called only after the full reply is recorded; @member is never a dispatch."""
        if action is None:
            text, action = self._read_handoff(sender, text)
        eid = (self._task_entry(sender) or {}).get('execution_id')
        if eid and action.get('tier') and action.get('reason') != '出错了':
            progress.metadata(self.net, eid, review_tier=action['tier'], review_reason=action['rationale'],
                              call_authors=self._call_authors(sender))
        if action.get('reason'):
            with self.busy_lock:
                self.pending_calls.pop(self._call_key(sender), None)
                gate = self._call_gate(sender)
                if self._call_key(sender) == sender:
                    gate = getattr(self, '_call_gates', {}).setdefault((self.space_id, sender), {})
                gate.update(action)
            self._call_stopped(sender, action['reason'], action.get('detail', ''))
            return True
        if action.get('target'):
            if original:
                words, files = self.numbered(original, str(text or ''))
                text = words + files
            what = (str(text).strip() + '\n\n' if str(text or '').strip() else '') + action['what']
            context = {'task': action['what'], 'tier': action.get('tier'), 'rationale': action.get('rationale'),
                       'authors': self._call_authors(sender), 'handoff': True}
            if parent:
                context['parent'] = parent
            if action.get('tier') == '单独审':
                context.update(kind='review', repair_files=action.get('repair_files'))
            entry = (self._task_entry(sender) or {})
            ref = entry.get('relay') or entry.get('relay_followup')
            step, halted = self.relay.step(*ref) if ref else (None, False)
            if step and not halted and step.get('member') == sender and step.get('review') == '待验收':
                target = action['target']
                recipients = target if isinstance(target, list) else [target]
                if action.get('tier') == '单独审' or (step.get('reviewed_by') or step.get('reviewer')) in recipients:
                    context.update(relay=tuple(ref), kind='review', readonly=bool(step.get('readonly')))
                else:
                    context['relay_followup'] = tuple(ref)
            return self._take_call(sender, action['target'], what, context=context)
        return False

    def _call_stopped(self, member, reason, detail='', target=None, *, context=None):
        """One persisted reason card; terminal cards have no resume button."""
        text = f'{reason}：{self.label(member)}' + (f'；{detail}' if detail else '')
        entry = self._task_entry(member)
        lane = (context or {}).get('lane')
        if lane is None:
            lane = chapters.entry_lane(self.net, entry)
        card = {'from': member, 'to': target, 'from_label': self.label(member),
                'reason': reason, 'detail': detail, 'text': text, 'resumable': False, 'lane': lane}
        eid = (entry or {}).get('execution_id')
        if eid:
            progress.metadata(self.net, eid, halt_reason=reason, halt_detail=detail)
        self.keep_notice(text, 'call_stopped', lane=lane)
        self.on_event('call_stopped', card)

    def _wind_down(self, member, task, result, since):
        with self.busy_lock:
            entry = self._task_entry(member)
        result = result or {}
        parent = result.get('execution_id') or (entry or {}).get('execution_id')
        original = result.get('id')
        sent, action, text = False, {}, result.get('text') or ''
        review = (entry or {}).get('relay_review')  # she was called as a relay sheet's 验收人
        discussion = (entry or {}).get('discuss')
        advanced = False
        try:
            if self._cancel(member).is_set() or result.get('stopped'):
                self.pending_calls.pop(self._call_key(member), None)
                self._call_stopped(member, '被用户停止')
                if review:
                    self._relay_review_missing(member, entry, '你停止了这一轮验收' if entry.get('parallel_readonly') else None)
            elif result.get('error'):
                self.pending_calls.pop(self._call_key(member), None)
                self._call_stopped(member, '出错了', str(result['error']))
                if review:
                    self._relay_review_missing(member, entry, '这一轮出错了')
            else:
                action = result.get('handoff')
                if action is None:
                    text, action = self._read_handoff(member, result.get('text'), result.get('relay_result'), bool(result.get('switch')))
                else:
                    text = result.get('text')
                if action.get('reason'):
                    output = result.setdefault('relay_result', {})
                    output['需拍板'] = True
                    if action['reason'] == '出错了':
                        output['问题'] = action.get('detail', '')
                if review and action.get('review_result') and not action.get('reason'):
                    # the sheet says where it goes next, not her <交给>: what she wrote to change goes to the member
                    note = action.get('review_note') or action.get('what') or text
                    for key in ('target', 'what', 'tier', 'rationale', 'back'):
                        action.pop(key, None)
                    self._relay_verdict(member, review, action['review_result'], note)
                    sent = True
                elif review:
                    self._relay_review_missing(member, entry, '交回给你等决定' if action.get('reason') == '交给用户等决定'
                                               else action.get('detail', '') if action.get('reason') else '')
                if not sent:
                    sent = self._call_at(member, text, action, parent=parent, original=original)
                if discussion and not sent and not action.get('reason') and not action.get('user'):
                    advanced = sent = self._discuss_next(member, discussion, bool(result.get('discuss_end')))
                if not discussion and not sent and not action.get('reason') and not action.get('user'):
                    sent = self._hand_back(member, entry, text, original, action.get('back'), to=action.get('back_to'))
                hop =(entry or {}).get('call_hop') or self._call_gate(member).get('hop', 0)
                if not sent and hop and not self.pending_calls.get(self._call_key(member)):
                    self._call_stopped(member, '做完了', '这一棒正常结束，没有下一次交接。')
        except Exception as exc:
            self.pending_calls.pop(self._call_key(member), None)
            self._call_stopped(member, '出错了', str(exc))
        finally:
            if discussion and not advanced:
                self._end_discussion(discussion)
            try:
                self._handoff_ended(member, entry, result, text, action, sent)
            finally:
                # Taken as she is freed, with her record closed under the same lock: freeing starts a message queued for
                # her, which clears her stop flag, and a stop pressed between the two would be shown but not kept
                # (Codex reviews 2026-11-22).
                taken = []
                self._free(member, entry, taken)
                self._deliver_calls(member, taken[0] if taken else None)

    def _hand_back(self, member, entry, text, original=None, note=None, *, to=None):
        """Return a member call's result once; user-started and return rounds have no automatic recipient.
        A newer user message in the same thread stops an automatic return.
        An explicit return still delivers the result to the caller or chain origin."""
        asker = to or (entry or {}).get('return_to')
        if (not asker or asker == member or asker not in self.members or asker not in self.enabled
                or self.pending_calls.get(self._call_key(member))):
            return False
        lane = chapters.entry_lane(self.net, entry)  # what the user said in another side thread is not taking this over
        if note is None and entry.get('return_after') is not None and chapters.user_spoke(self.net, entry['return_after'], lane):
            return False
        text = str(text or '')
        if original:
            words, files = self.numbered(original, text)
            text = words + files
        if note:
            text = text.rstrip() + '\n\n' + note
        lead = '你当时交代的事' if asker == entry.get('return_to') else '这条接力里的工作'
        what = (f'{self.label(member)} 这一轮的回复：\n{text.strip() or "（没有文字）"}\n\n'
                f'{lead}：\n{entry.get("return_task") or ""}')
        # The return can reach its author, who may send it back to the worker for fixes.
        context = {'returned': True, 'task': f'{self.label(member)} 交回的结果：' + str(entry.get('return_task') or '')[:80],
                   'authors': [a for a in self._call_authors(member) if a not in (asker, member)], 'lane': lane}
        if entry.get('relay_followup'):
            context['relay_followup'] = entry['relay_followup']
        return self._take_call(member, asker, what, context=context)

    @staticmethod
    def _settle_handoff(assignment, results, builder):
        # Catch-up runs after the first result; it may have handed the chain back to the user.
        output = results.get(builder, {}).get('relay_result', {})
        if assignment is not None and output.get('需拍板'):
            assignment.update(ok=False, output=output, reason=output.get('问题') or '本棒需要用户决定。')

    def _call_waiting(self, sender, target, context):
        if context.get('waiting_notified'):
            return
        context['waiting_notified'] = True
        what = '交回的结果' if context.get('returned') else '交代'
        detail = f'{self._call_label(target)} 正忙，{self.label(sender)} 的{what}排着队，尚未调用；有候选人空下来后再接。'
        detail += self._busy_with(target)
        if context.get('parent'):
            progress.metadata(self.net, context['parent'], halt_reason='排队等待', halt_detail=detail)
        self.keep_notice(detail, lane=context.get('lane', ''))
        self.on_event('notice', {'text': detail, 'lane': context.get('lane', ''), 'kept': True})

    def _busy_with(self, target):
        """Lines saying what each busy target is on now, so the sender and the user can tell a duplicate call
        (user 2026-11-19: a hint on the card, never a block). Callers hold busy_lock or accept a stale read."""
        doing = []
        for t in (target if isinstance(target, list) else [target]):
            task = ' '.join(str((self.busy.get(t) or {}).get('task') or '').split())
            if task:
                doing.append(f'{self.label(t)} 正在做：{task[:60]}{"…" if len(task) > 60 else ""}')
        return ''.join('\n' + line for line in doing)

    def _take_call(self, sender, target, what, context=None):
        """An explicit handoff, or the registered reviewer after completion, uses the same safety gate."""
        with self.busy_lock:
            context = dict(context or {})
            gate = self._call_gate(sender) if not context.get('user_dispatch') else {}
            if not context.get('user_dispatch') and (gate.get('reason') or self._cancel(sender).is_set()):
                return False
            targets = target if isinstance(target, list) else [target] if target else []
            authors = context.setdefault('authors', self._call_authors(sender))
            targets = [t for t in targets if t not in authors]
            if context.get('kind') == 'review' and not context.get('pinned'):  # pinned: a relay re-review, same one
                targets = list(dict.fromkeys([*targets, *(m for m in self.members if m in self.enabled and m not in authors)]))
            if not targets or any(t not in self.members or t not in self.enabled for t in targets):
                self._call_stopped(sender, '出错了', '接收成员不存在或当前不可用：' + str(target))
                self._relay_call_dropped(context, '接力的验收人不存在或当前不可用，没法验收。')
                return True
            target = targets if isinstance(target, list) or len(targets) > 1 else targets[0]
            # A hand-back is not a hop: only calls sent out count toward CALL_CHAIN (user 2026-11-19, "只算派出去的").
            hop = (self._task_entry(sender) or {}).get('call_hop', gate.get('hop', 0)) + (0 if context.get('returned') else 1)
            if context.get('user_dispatch'):
                hop = 1
            # The space and the time go with the handover to the end (found 2026-11-09: a queued call ran in the space
            # switched to meanwhile, and calls written at 18:44 arrived at 19:29 looking fresh).
            parent = (self._task_entry(sender) or {}).get('execution_id')
            context.setdefault('parent', parent)
            context.setdefault('id', uuid.uuid4().hex)
            context.setdefault('task', what)
            if context.get('handoff') and not context.get('by_user'):
                context['origin'] = (self._task_entry(sender) or {}).get('call_origin') or sender
            if context.get('relay'):
                step = self.relay.step(*context['relay'])[0]
                if step:
                    context.setdefault('review_rework', int(step.get('rework') or 0))
            row = progress.get(self.net, context['parent']) if context.get('parent') else None
            meta = json.loads(row['metadata']) if row else {}
            if context.get('kind') == 'review':
                context.setdefault('project', row['project'] if row else self.project())
            # One completed execution can hand off once, regardless of repeated callbacks or target aliases.
            if meta.get('handoff_id') or self._call_receipt(context):
                return True
            self._bind_repair_scope(sender, context, row, meta)
            if context.get('kind') == 'review' and not context.get('delivery_only'):
                row = progress.get(self.net, context['parent']) if context.get('parent') else None
                meta = json.loads(row['metadata']) if row else {}
                inherited = (self._task_entry(sender) or {}).get('review_diff')
                checkpoint = meta.get('checkpoint') or meta.get('build') or {}
                if inherited and checkpoint.get('before') == checkpoint.get('after'):
                    context['review_diff'] = inherited
                else:
                    context['review_diff'] = self._review_diff(row, checkpoint)
            with self.net.lock:
                context.setdefault('after', self.net.db.execute('SELECT coalesce(max(id),0) FROM originals').fetchone()[0])
            # the side thread it is written in (lanes.py): 'after' may be another lane's line, so the lane goes along itself.
            # The round it comes from decides, not where the sender is now (Codex review 2026-11-19: a card's 补派 after
            # she was free, or busy elsewhere, put the answer in the main lane).
            parent_run = progress.get(self.net, context['parent']) if context.get('parent') else None
            detail = progress.handoff_detail(strip_tool_calls(context['task'])) if context.get('handoff') and parent_run else ''
            context.setdefault('lane', lanes.run_lane(self.net, parent_run) if parent_run
                               else chapters.entry_lane(self.net, self._task_entry(sender)))
            self._call_receipt(context, '等待')
            self.pending_calls.setdefault(self._call_key(sender), []).append((target, what, hop, self.space_id, time.time(), context))
            if context.get('parent'):
                # A hand-back stays linked to her round so the relay line reads A→B→A, but it is not her new call
                # (DeepSeek 2026-11-19: "已交给" on her page looked as if she had sent work out again).
                done = '已交回：' if context.get('returned') else '已交给：'
                progress.record(self.net, context['parent'], '交审核', done + self._call_label(target),
                                {'target': target, 'review': context.get('kind') == 'review', 'hop': hop})
                progress.metadata(self.net, context['parent'], handoff_target=target,
                                  review_handoff=context.get('kind') == 'review', missing_handoff=False,
                                  **({'handoff_detail': detail} if detail else {}))
        self.on_event('call', {'from': sender, 'to': target, 'what': what[:400], 'lane': context['lane'],
                               **({'after': parent_run['reply_id'], 'handoff_detail': detail} if detail else {})})
        return True

    def _take_pending_calls(self, member):
        """Her written calls and whether she was stopped, read together."""
        with self.busy_lock:
            return self.pending_calls.pop(self._call_key(member), []), self._cancel(member).is_set()

    def _deliver_calls(self, member, taken=None):
        """After her round is written down: put her handovers in the ready queue.
        taken: (calls, stopped) from _take_pending_calls, when they had to be read before she was freed."""
        calls, stopped = taken if taken is not None else self._take_pending_calls(member)
        if calls and stopped:
            self._call_stopped(member, '被用户停止', '待发的交接没有发出。')
            for c in calls:
                if not (len(c) > 5 and (c[5] or {}).get('user_dispatch')):
                    self._relay_call_dropped(c[5] if len(c) > 5 else None, '待发的验收被停止了。')
            calls = [c for c in calls if len(c) > 5 and (c[5] or {}).get('user_dispatch')]
        for call in calls:
            target, what, hop = call[:3]
            space, when = (call[3], call[4]) if len(call) > 4 else (self.space_id, time.time())
            context = call[5] if len(call) > 5 else None
            targets = target if isinstance(target, list) else [target]
            if not (context or {}).get('discuss') and not any(t in self.members and t in self.enabled for t in targets):
                self._call_stopped(member, '出错了', '接收成员不存在或当前不可用：' + str(target))
                self._relay_call_dropped(context, '接力的验收人不存在或当前不可用，没法验收。')
                continue
            if hop > self.CALL_CHAIN and not (context or {}).get('discuss'):
                # 停下来问用户 (user 2026-11-06): no new user message since this chain began, so ask instead of going on.
                # A card with who should go on and a button (user 2026-11-09: "我不知下一个人是谁负责 我得自己找").
                self._hold_call(member, target, what, hop, space, when, context=context)
                continue
            if space != self.space_id:  # first check: written in a space no longer open here
                self._hold_call(member, target, what, hop, space, when, moved=True, context=context)
                continue
            with self.busy_lock:
                # A stop pressed on her earlier, for a round long over, is not a stop of this new call (2026-11-07:
                # "已停止：Claude 叫 Codex 这一棒没有发出" although nobody had stopped anything since). A stop pressed
                # from here on still keeps the call from going out; one on a round she is in now stays as it is.
                for t in targets:
                    if t not in self.busy:
                        self._member_cancel(t).clear()
            self.call_queue.put((member, target, what, hop, space, when, context))
        if calls:
            self._call_worker_start()

    def _hold_call(self, sender, target, what, hop, space=None, when=None, moved=False, context=None, note=None):
        """The chain limit stopped this call, or the space it was written in was left before it ran (moved): keep it
        whole as a card of that space, with one button. A moved call's line is written when that space opens again.
        note: a relay review that ended without a result, its card's own words (jobs._relay_review_missing)."""
        call_id = uuid.uuid4().hex[:12]
        space = self.space_id if space is None else space
        when = time.time() if when is None else when
        retry = (context or {}).get('conclude')
        discussion = (context or {}).get('discuss') or retry
        reason = ('这次没生成决定卡' if retry else '没给验收结果' if note and not moved else '讨论停下' if discussion
                  else '交给用户等决定' if moved else '次数到了')
        if retry:
            text = context.get('decision_problem') or '可以换一位参加过这场讨论的成员来写。'
        elif note and not moved:
            text = note
        elif discussion:  # the three choices are the card's (web: call_resume with a choice)
            text = ((f'{self.label(sender)} 说可以结束了' if discussion.get('ended') else
                     f'已经讨论了 {len(discussion["spoken"])} 棒') + '，先停在这里。接着讨论、到此结束，还是请一位成员写个结论，由你定。')
        elif moved:
            text = (f'{self.label(sender)} 交给 {self._call_label(target)} 的这一棒还没开始，空间就切走了，我没有发出。'
                    f'点下面的按钮就把她 {self._call_time(when)} 写的那条交代发给 {self._call_label(target)}，也可以自己 @ 别人。')
        else:
            text = (f'{self.label(sender)} 想交给 {self._call_label(target)} 接着做，已完成 {self.CALL_CHAIN} 跳接力。'
                    f'第 {self.CALL_CHAIN + 1} 跳没有启动；是否继续由你决定。点下面的按钮发送原交代，也可以自己 @ 别人。')
        text = reason + '：' + text
        held = {'id': call_id, 'from': sender, 'to': target, 'from_label': self.label(sender), 'lane': (context or {}).get('lane', ''),
                'to_label': self._call_label(target), 'what': what[:400], 'text': text, 'reason': reason, 'resumable': True}
        if discussion:
            held.update(self._discussion_card(discussion))
        if retry:
            held.update(retry_decision=True, after=context.get('decision_after', context['through']))
        here = space == self.space_id
        if here and (context or {}).get('parent'):
            progress.metadata(self.net, context['parent'], halt_reason=reason, halt_detail=text,
                              held_target=target, held_hop=hop)
        with self.busy_lock:
            # (sender, target, what, card, space, written at, its line already kept in that space)
            ref = (context or {}).get('relay')
            if ref and any(h[4] == space and tuple((h[7] or {}).get('relay') or ()) == tuple(ref)
                           and (h[7] or {}).get('review_rework') == context.get('review_rework')
                           for h in self.held_calls.values()):
                return
            self.held_calls[call_id] = (sender, target, what, held, space, when, here, context)
            while len(self.held_calls) > 20:  # only the latest few stay clickable
                expired = self.held_calls.pop(next(iter(self.held_calls)))
                if old_discussion := (expired[7] or {}).get('discuss'):
                    self._end_discussion(old_discussion)
        if not here:
            # That space's record is closed here: tell this window in a line, the card waits there.
            name = self.spaces.get(space)['name'] if self.spaces else ''
            self.on_event('notice', {'text': f'{self.label(sender)} 交给 {self._call_label(target)} 的一棒是在「{name}」排的，'
                                             f'切到这里以后没有发出。回到「{name}」能看到它，点了再发。'})
            return
        # Kept as its own kind: a reload puts the card back at this line while the call is held (web.state
        # held_calls); after Leswi reopens only the line is left, and it still says who should go on.
        after = held['after'] if retry else self._latest_in_discussion(discussion) if discussion else None
        self.keep_notice(text, 'discussion_held' if discussion else 'call_held', after=after, lane=held['lane'])
        self.on_event('call_held', held)

    def _held_lines(self):
        """The space just opened: the lines of its cards held while it was closed, so the window can show them."""
        with self.busy_lock:
            due = [(k, h) for k, h in self.held_calls.items() if h[4] == self.space_id and not h[6]]
            for k, h in due:
                self.held_calls[k] = h[:6] + (True,) + h[7:]
        for _k, h in due:
            discussion = (h[7] or {}).get('discuss')
            after = self._latest_in_discussion(discussion) if discussion else h[3].get('after')
            self.keep_notice(h[3]['text'], 'discussion_held' if h[3].get('discussion_since') else 'call_held',
                             after=after, lane=h[3].get('lane', ''))

    @staticmethod
    def _call_time(when):
        today = time.strftime('%Y-%m-%d') == time.strftime('%Y-%m-%d', time.localtime(when))
        return time.strftime('%H:%M' if today else '%m-%d %H:%M', time.localtime(when))

    def held_call_cards(self):
        """The held calls of the space open here that the window can still show with a button, oldest first."""
        with self.busy_lock:
            return [dict(h[3]) for h in self.held_calls.values()
                    if h[4] == self.space_id and self._relay_review_current(h[7] or {})]

    def _relay_review_current(self, context):
        ref = context.get('relay')
        if not ref:
            return True
        step, halted = self.relay.step(*ref)
        if not step or halted or step.get('review') != '待验收':
            return False
        revision = int(step.get('rework') or 0)
        return revision == context.get('review_rework', revision)

    def _call_round(self, sender, target, what, hop=1, space=None, when=None, context=None):
        """The called member's round, on the handover, under her usual permissions (user 2026-11-06: a call asking for a
        review must be able to run the tests), shown in the group like any other answer. Busy: it waits its turn
        (2026-11-06: the handover used to be dropped). Only in the space it was written in: checked while it waits and
        again when she is taken, under the same lock a switch of space needs, so no switch slips in between."""
        space = self.space_id if space is None else space
        when = time.time() if when is None else when
        context = context or {}
        discussion = context.get('discuss')
        talk = discussion or context.get('conclude')
        if discussion and space == self.space_id:
            with self.busy_lock:
                if self.discussions.get(discussion['key']) is not discussion:
                    return
                target = self._discussion_remaining(discussion)
                if not target:
                    self._discuss_next(sender, discussion, completed=False)
                    return
        targets = target if isinstance(target, list) else [target]
        targets = [t for t in targets if t not in context.get('authors', [])
                   and not (context.get('kind') == 'review' and t == sender)]
        if not any(t in self.members and t in self.enabled for t in targets):
            if context.get('conclude'):
                self._finish_decision_call(sender, target, what, context, '失败')
                return
            self._call_stopped(sender, '出错了', '接收成员不存在或当前不可用：' + str(target), context=context)
            self._relay_call_dropped(context, '接力的验收人不存在或当前不可用，没法验收。')
            return
        if all(self._member_cancel(t).is_set() for t in targets) or self.call_stop.is_set():
            if talk:
                self._end_discussion(talk)
            self._call_stopped(sender, '被用户停止', '这一棒没有发出。', target, context=context)
            self._relay_call_dropped(context, '接力的验收被停止了。')
            return
        label = self._call_label(target)
        told = False
        entry = None  # set only when she is taken, under the lock; the only way on to her round
        while True:
            if all(self._member_cancel(t).is_set() for t in targets) or self.call_stop.is_set():
                self._call_stopped(sender, '被用户停止', '排队中的这一棒没有发出。', target, context=context)
                self._relay_call_dropped(context, '排队中的验收被停止了。')
                return
            available = [t for t in targets if t in self.members and t in self.enabled and not self._member_cancel(t).is_set()]
            if not available:
                if context.get('conclude'):
                    self._finish_decision_call(sender, target, what, context, '失败')
                    return
                self._call_stopped(sender, '出错了', '排队时接收成员变为不可用。', target, context=context)
                self._relay_call_dropped(context, '排队等验收时，验收候选人都不可用了。')
                return
            if all(t in self.busy for t in available):  # (one held by something at home: it stops for the work)
                self._home_yield(available, one=True, space=space)  # (another space's: nothing at home is touched)
            with self.busy_lock:
                if space != self.space_id:
                    break
                if talk and not context.get('retry_decision') and self.discussions.get(talk['key']) is not talk:
                    return
                if discussion and target != self._discussion_remaining(discussion):
                    return False
                if self.call_stop.is_set():
                    return
                if self._call_receipt(context) not in ('', '等待'):
                    return
                if not self._relay_review_current(context):
                    self._call_receipt(context, '已处理')
                    return
                chosen = next((t for t in available if t not in self.busy), None)
                if chosen is None and context.get('kind') == 'review':
                    chosen = next((t for t in available if self._task_available(t, context.get('lane'), independent=True)), None)
                if chosen is not None:
                    self._call_receipt(context, '进行中')
                    target = chosen
                    parent = progress.get(self.net, context.get('parent')) if context.get('parent') else None
                    parent_changes = (json.loads(parent['metadata']).get('changes') or {}) if parent else {}
                    entry = {'task': (context or {}).get('task') or what, 'started': time.time(), 'called_by': sender, 'call_hop': hop,
                             'returned': True if context.get('returned') else None,
                             'progress_kind': (context or {}).get('kind', 'chat'),
                             'progress_parent': (context or {}).get('parent'),
                             'incoming_handoff_id': context.get('id'),
                             'resume_of': context.get('resume_of'),
                             'call_authors': context.get('authors', []) if context.get('kind') == 'review' or any(parent_changes.values()) else [],
                             'review_diff': context.get('review_diff'), 'discuss': context.get('discuss'),
                             'attachment_request': what, 'relay_followup': context.get('relay_followup'),
                             'relay_review': context.get('relay'),
                             # only a member's own <交给> comes back; a relay sheet's 验收人 call does not
                             'return_to': sender if context.get('handoff') and not context.get('by_user') else None,
                             'call_origin': context.get('origin') if not context.get('returned') else None,
                             'return_after': context.get('after'), 'return_task': context.get('task') or what,
                             # she answers in the side thread the call was written in: her opened chapters light there
                             'lane': context['lane'] if context.get('lane') is not None else
                             chapters.lane_of(self.net, context.get('after'))}
                    if context.get('relay') and context.get('kind') == 'review':
                        entry['review_request'] = (what, context)
                    if context.get('repair_files'):
                        entry['write_owner'] = (target, object())
                    if context.get('readonly') or context.get('review_focus'):
                        entry['project_readonly'] = True
                    self._register_task(target, entry)
                    with self.pinned(context.get('project', self.project())):
                        self._taken({target: entry})
                    if threading.current_thread() is self.call_worker:
                        thread = threading.Thread(target=self._run_call, args=(sender, target, what, hop, when, context, entry),
                                                  daemon=True, name='leswi-call-' + target)
                        self.call_workers[thread] = (target, hop)
                        thread.start()
                        return
                    break
                if context.get('queued'):
                    self._call_waiting(sender, target, context)
                    return False
            if not told:
                told = True
                with self.busy_lock:
                    doing = self._busy_with(targets)
                self.on_event('notice', {'text': f'{label} 正忙，{self.label(sender)} 的交代排着队，她忙完就接着做。{doing}'})
            self.call_stop.wait(0.1)
        # Decided under the lock: not taken means the space was switched while it queued. The space is not read
        # again here, so switching back in between cannot let it through (GPT review 2026-11-09).
        if entry is None:  # not sent here, a card of its own space
            self._hold_call(sender, target, what, hop, space, when, moved=True, context=context)
            return
        self._run_call(sender, target, what, hop, when, context, entry)

    def _run_call(self, sender, target, what, hop, when, context, entry):
        thread = threading.current_thread()
        with self._holding_space(), self._task_scope({target: entry}):
            with self.busy_lock:
                self.call_workers[thread] = (target, hop)
            status = None
            try:
                with self.pinned(context.get('project', self.project())):
                    status = self._answer_call(sender, target, what, when, context, entry)
                self._call_receipt(context, status)
            except Exception as exc:  # a called round must never take the app down
                self.pending_calls.pop(self._call_key(target), None)
                self._handoff_ended(target, entry, {'error': str(exc)}, '', {}, False)
                stopped = self._cancel(target).is_set()
                status = entry['progress_status'] = '已停止' if stopped else '失败'
                if entry.get('execution_id') and not stopped:
                    progress.metadata(self.net, entry['execution_id'], error=str(exc))
                self._call_receipt(context, status)
                self._call_stopped(target, '被用户停止' if stopped else '出错了', str(exc))
                if entry.get('relay_review'):
                    self._relay_review_missing(target, entry, None if stopped else '这一轮出错了')
                if not stopped:
                    self.on_event('error', {'member': target, 'text': str(exc)[:300]})
            finally:
                try:
                    if context.get('conclude'):
                        self._finish_decision_call(sender, target, what, context, status)
                    self._free(target, entry)
                finally:
                    with self.busy_lock:
                        self.call_workers.pop(thread, None)

    def _finish_decision_call(self, sender, target, what, context, status):
        conclusion = context['conclude']
        with self.busy_lock:
            self._end_discussion(conclusion, reset_mode=status in ('已处理', '失败'))
            if status == '失败' and not conclusion.get('decision_saved'):
                self._hold_call(sender, target, what, 0, space=conclusion['key'][0], context=context)

    def _answer_call(self, sender, target, what, when, context, entry):
        if not (context.get('discuss') or context.get('conclude')):
            # A line in the chat when the call starts (user 2026-11-19: Codex worked on a queued call and the user
            # saw no instruction anywhere, so it looked as if she had started on her own).
            short = str(context.get('task') or what).strip()
            if context.get('returned'):  # its task reads "X 交回的结果：<the asker's call>"
                short = short.split('：', 1)[-1].strip()
            short = short.splitlines()[0][:80] if short else ''
            if context.get('chat_review'):
                line = f'{self.label(target)} 开始按你的要求验收 {self.label(sender)} 的交付。'
            else:
                line = (f'软件把 {self.label(sender)} 的结果交回给 {self.label(target)}' if context.get('returned') else
                        f'{self.label(target)} 开始做 {self.label(sender)} {self._call_time(when)} 交代的事') + (f'：{short}' if short else '')
            lane = context.get('lane', '')
            self.keep_notice(line, 'call_started', lane=lane)
            self.on_event('notice', {'text': line, 'kind': 'call_started', 'kept': True, 'lane': lane})
        # When it was written, and how long it queued (no expiry: some handovers rightly wait). The time only says it
        # is old, not that it still holds, so she checks before acting.
        waited = int((time.time() - when) // 60)
        note = (f'这是 {self._call_time(when)} 写下的交代' if waited < 1 else
                f'这是 {self._call_time(when)} 写下的交代，过了 {waited} 分钟才送到你这里，中间情况可能变了：'
                f'先核对这件事还要不要做、有没有人做过，再动手')
        text = f'[用户请你验收 {self.label(sender)} 的交付。]' if context.get('chat_review') else f'[{self.label(sender)} 叫你来接手：她把这一棒交给你。{note}]'
        if context.get('returned'):
            text = f'[{self.label(sender)} 做完了你交代的事，软件把结果交回给你。' + (note + '。]' if waited >= 1 else ']')
        conclusion = context.get('conclude')
        talk = context.get('discuss') or conclusion
        # the lane the call was written in (lanes.py): its recent chat, and what was said there since, not another's
        lane = entry['lane']
        turn = conclusion['since'] if conclusion else (self.net.care_recent_rounds(lane) or [0])[0]
        if talk:
            memories = self._prepare(entry['task'], [target], turn, quiet=True, isolated=True)
        recent, recent_size = self.history(lane)
        through = context.get('through')
        if through is not None:
            recent = [line for line in recent if line.original <= through]
            recent_size = {'count': len(recent), 'chars': sum(map(len, recent))}
        if context.get('after') is not None:
            with self.net.lock:
                rows = self.net.db.execute('SELECT id,speaker,member,session FROM originals '
                                           'WHERE id>? AND lane=? AND id<=COALESCE(?,id) ORDER BY id',
                                           (context['after'], lane, through)).fetchall()
            rows = chapters.visible_rows(self.net, rows)
            said = [(r['id'], ('用户' if r['speaker'] == 'user' else self.label(r['member'])),
                     str(self.net.care_original_text(r['id']) or '')) for r in rows]
            # What the recent chat carries already is not copied again (2026-11-14); only what fell out of it.
            seen = {getattr(line, 'original', None) for line in recent if not isinstance(line, layers.Truncated)}
            missing = [(who, words) for original, who, words in said if original not in seen] if talk else [
                (who, words) for _, who, words in said if not any(words.strip()[:60] in line for line in recent)]
            if talk:
                text = self._discussion_prompt(talk, missing, conclusion)
            elif said:
                text += ('\n\n[排队后群里又说了话：先核对是否已经做完或被用户改派；已不需要就说明并结束，不要重复动手]'
                         + ('（都在最近聊天里）' if not missing else
                            '\n' + '\n'.join(f'{who}：{words}' for who, words in missing)))
        if not talk:
            focus = context.get('review_focus')
            shown_what = what + ('\n[当前验收重点，不改变验收范围或结论规则] ' + focus if focus else '')
            review_after = context.get('review_after')
            if review_after and not self.in_life() and memory_tools.work_enabled(self, target):
                how = review_how(review_after)
                shown_what = shown_what.replace(how, review_how(review_after, native=True), 1)
            text += ('\n\n[交回的内容]\n' if context.get('returned') else '\n\n[原交代]\n') + shown_what
        if context.get('kind') == 'review' and (entry.get('return_to') or context.get('relay')) and '审核结果' not in what:
            text += '\n\n[验收] ' + review_how(
                after=f'通过软件就开接力单的下一步；需修改软件退回给 {self.label(sender)} 修。' if context.get('relay')
                else f'软件把结论交回给 {self.label(sender)}。',
                native=not self.in_life() and memory_tools.work_enabled(self, target))
        self.on_event('thinking', {'member': target})
        if not talk:
            memories = self._prepare(entry['task'], [target], turn, quiet=True, isolated=True)
        style = 'team_work' if context.get('readonly') else '' if not talk else 'discuss' if context.get('discuss') else 'conclude'
        outcome, change = self._run_invited_task(target, entry, context, text, memories[target], recent, style, talk, conclusion)
        result = self._finish(target, outcome, turn, conclusion=conclusion)
        if problem := result.get('decision_problem'):
            context.update(decision_problem=problem, decision_after=result['id'])
        self._record_stats(target, outcome, recent_size, len(memories[target]))
        stopped = self._cancel(target).is_set() or result.get('stopped')
        if (request := result.get('wants_build')) and not stopped and target in (change or {}).get('able', ()):
            self._offer_build(target, request, talk['topic'], talk['since'], require_confirmation=True)
        self._wind_down(target, text, result, turn)
        return '已停止' if stopped else '失败' if result.get('error') or result.get('decision_problem') else '已处理'

    def _stop_calls(self, timeout=30):
        """Stops the 叫 人 worker and waits for the round it is running: anything still touching the database
        after it closes takes the whole program down (found 2026-11-06: a called round reading a setting while
        the room closed). A stop also lets the running round give up at its next check."""
        with self.busy_lock:
            self.call_stop.set()
            with self.call_queue.not_empty:
                self.call_queue.not_empty.notify_all()
            running = self.home_running | {member for member, _ in self.call_workers.values()}
            workers = [*self.home_workers.values(), *self.call_workers]
            if self.call_worker:
                workers.append(self.call_worker)
            for member in running:
                if member in self.members:
                    self._stop_member_tasks(member)
            self.draw_ready.notify_all()
        deadline = time.monotonic() + timeout
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join(max(0, deadline - time.monotonic()))
        return all(not worker.is_alive() for worker in workers)

    def _resume_calls(self):
        """Restart dispatch when removal was refused; pending calls stay in their queue."""
        self.call_stop.clear()
        self._call_worker_start()

    def _call_worker_start(self):
        with self.busy_lock:
            if self.call_worker is not None and self.call_worker.is_alive():
                return
            self.call_worker = threading.Thread(target=self._call_worker, daemon=True, name='leswi-calls')
            self.call_worker.start()

    def _call_worker(self):
        """Claim ready members in queue order; their replies run independently."""
        def blocked(item):
            if item[4] != self.space_id:
                return False
            context = item[6] or {}
            choices = self._discussion_remaining(context['discuss']) if context.get('discuss') else (
                item[1] if isinstance(item[1], list) else [item[1]])
            available = [t for t in choices if t in self.members and t in self.enabled]
            review = context.get('kind') == 'review'
            return bool(available) and all(not self._task_available(t, context.get('lane'), independent=review)
                                           and not self._member_cancel(t).is_set() for t in available)

        while not self.call_stop.is_set():
            with self.call_queue.not_empty:
                self.call_queue.not_empty.wait_for(lambda: self.call_queue.queue or self.call_stop.is_set(), 0.5)
            if self.call_stop.is_set():
                break
            item = None
            try:
                with self.busy_lock:
                    with self.call_queue.mutex:
                        pending = self.call_queue.queue
                        head = pending[0] if pending else None
                        item = next((c for c in pending if not blocked(c)), None)
                        if item is not None:
                            pending.remove(item)
                    if head is not None and head is not item:
                        self._call_waiting(head[0], head[1], head[6] or {})
                if item is None:
                    self.call_stop.wait(0.1)
                    continue
                context = dict(item[6] or {}) if len(item) > 6 else {}
                context['queued'] = True
                if self._call_round(*item[:6], context) is False:
                    with self.call_queue.mutex:
                        self.call_queue.queue.appendleft(item)
            except Exception as exc:
                if item is None:
                    self.on_event('error', {'text': str(exc)[:300]})
                    self.call_stop.wait(0.1)
                    continue
                member = item[0]
                self._call_stopped(member, '出错了', str(exc))
                context = (item[6] or {}) if len(item) > 6 else {}
                if self._call_receipt(context) != '进行中':  # a round that began settles its own review
                    self._relay_call_dropped(context, '叫验收人时出错了：' + str(exc)[:200])
