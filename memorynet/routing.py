"""Message routing, mode selection and dispatch records."""
import json
import re
import threading
import time
import uuid
from . import build, chapters, lanes, life_voice, modes, progress, relay, relay_resume
from .accounting import undo_correction
from .attachments import ALONE, MAX_IMAGES, names_line, prompt_block
from .notes import COMPLAINT
from .secret_scrub import scrub
from .tags import outside_code

AS_NOW = object()  # send(talking_to=...): not given, take the room's as it is now
DISCUSS_END = outside_code(r'<讨论结束\s*/?>(?:\s*</讨论结束>)?')
_OTHER_CHOICE = '其他，我自己说'
# A standalone shortcut reviews the latest delivery; anything with instructions is sent to the member as written.
REVIEW_LATEST = re.compile(r'(?:请(?:你)?|帮我|麻烦(?:你)?|(?:please|can you|could you|pls)[\s,]+)?'
                           r'\s*(?:验收|审核|复核|(?:re-?)?review|verify|audit)(?:\s*一下)?', re.I)


def _question_answers(questions, answers):
    if not isinstance(answers, list) or len(answers) != len(questions):
        raise ValueError('请答完这张卡上的每道题。')
    picked, results = [], []
    for question, answer in zip(questions, answers):
        if not isinstance(answer, dict):
            raise ValueError('请重新选择答案。')
        options = question['options']
        choices, other = answer.get('choices'), answer.get('other', '')
        if (not isinstance(choices, list) or not choices or (not question['multiple'] and len(choices) != 1)
                or any(type(i) is not int or not 0 <= i <= len(options) for i in choices)
                or len(set(choices)) != len(choices)):
            raise ValueError('请重新选择答案。')
        has_other = len(options) in choices
        if not isinstance(other, str) or (not other.strip() if has_other else bool(other)):
            raise ValueError('选择「其他，我自己说」后，请填上你的答案。')
        try:
            other.encode('utf-8')
        except UnicodeError:
            raise ValueError('答案中包含无法保存的字符。') from None
        other = scrub(other)
        choices = sorted(choices)
        picked.append({'choices': choices, 'other': other})
        results.append({'问': question['question'], '选项': options, '多选': question['multiple'],
                        '选了': [(options + [_OTHER_CHOICE])[i] for i in choices],
                        **({'其他': other} if other else {})})
    return picked, results


class RoutingMixin:
    # ----- one round -----------------------------------------------------------------------------
    def addressed(self, text):
        """Members the message is spoken TO: named at the very start ("GPT，…", "GPT 和 Codex：…") or with @.
        "GPT，刚才 Claude 说了什么" is for GPT; Claude is only the topic (found in real use)."""
        if explicit := self.at_members(text):
            return explicit
        lead, found = text.lstrip(), []
        while True:
            hits = modes.name_hits(lead.lstrip('@'), self.mentions)
            if not hits or hits[0][0] != 0:
                break
            _, end, member = hits[0]
            found.append(member)
            lead = lead.lstrip('@')[end:]
            joiner = re.match(r'\s*(?:还有|以及|加上|和|与|跟|同|及|加|(?i:and)(?=\s)|、|,|，|&|/|\s)\s*(?=@?\w)', lead)
            if not joiner:
                break
            lead = lead[joiner.end():]
        return list(dict.fromkeys(found))

    def at_members(self, text):
        """One @ token resolves to one member ID even when another member has an overlapping alias."""
        return list(dict.fromkeys(m for start, _, m in modes.name_hits(text, self.mentions)
                                  if start and text[start - 1] == '@'))

    def invited(self, text, targets=None):
        named = [m for m in self.addressed(text) if m in self.enabled]
        if not named:  # no one addressed at the start: everyone mentioned is invited, as before
            named = [m for _, _, m in modes.name_hits(text, self.mentions) if m in self.enabled]
        chosen = named or [m for m in (targets or self.members) if m in self.enabled]
        return [m for m in self.members if m in chosen]

    def send(self, text, targets=None, attachments=(), way=None, fresh=False, project=None, _approved_draw=None,
             talking_to=AS_NOW, lane='', team=None, _voice=None, _after_user=None, _interjection=None, _from_phone=False):
        """project: the listed project (id or folder) this message is about; it becomes the default for the next
        ones. Whatever it is, it is fixed now: the whole round, and the work it starts, stay on it (roadmap 20).
        talking_to: who the user was talking to when this message was sent (the window says); taken now otherwise.
        Each message decides for itself (user decision 2026-11-11): one sent right after another does not follow
        whoever the first one has just named. lane: the side thread it is sent in (lanes.py; '' the main one)."""
        talking_to = self.talking_in(lane) if talking_to is AS_NOW else talking_to
        folder = self.choose_project(project)['folder'] if project and not self.in_life() else self.project()
        guests = self.joins_work() if not self.in_life() else []  # present for this round, whether called or busy
        # Held from the user's line to the round's last write (the copy home, the build card), whichever way the round
        # goes and with or without guests: members freed meanwhile must not let the space switch under it (Codex
        # review 2026-11-22). The window holds it already from the send (_space_thread); this covers other callers.
        with self.pinned(folder), self._holding_space():
            return self._send(text, targets, attachments, way, fresh, _approved_draw, talking_to, lanes.clean(lane),
                              guests, team, _voice, _after_user, _interjection, _from_phone)

    def _send(self, text, targets=None, attachments=(), way=None, fresh=False, approved_draw=None, talking_to=None, lane='',
              guests=(), team=None, voice=None, after_user=None, interjection=None, from_phone=False):
        """Blocking; the window calls it from a worker thread, and several can run at once:
        a member is busy on its own, the others keep chatting (user decision). A busy member that
        is named is reported busy, not queued; when it finishes it reviews what it missed.
        way: (way, members) decided by the software (the user approved a skill request); fresh: a new drawing.
        Everything of this round is said in its lane: the message, the answers, the recent chat they read."""
        if not text.strip():
            raise ValueError('消息是空的。')
        at = [m for m in self.at_members(text) if m in self.enabled]
        if way is None and targets is None and self._discuss_insert(text, attachments, lane, at):
            return {}
        if self.home_backend is not None:
            self.home_backend.user_said()
        with self.busy_lock:
            if self.in_life():
                self.peer_revision += 1
            for m, entry in self.busy.items():
                if entry.get('peer_chat'):
                    self._cancel(m).set()
        life_waiting = None
        if self.companions:  # timings and signals only, for the companion to notice (companion.Pulse)
            now = time.time()
            if self.in_life():
                self.pulse.note('said', now, len(text.strip()), chat=self.space_id)
                self.life_day_activity(lane, now)
                life_waiting = self.life_user_said(now)
            else:
                self.pulse.note('work', now)
                if COMPLAINT.search(text):
                    self.pulse.note('upset', now)
                else:  # upset without the words for it ("算了，先这样吧"): the caretaker hears it, only "大 / 正常" is kept
                    self.caretaker.judge_mood(text, lambda: self.pulse.note('upset', now))
        enabled = [m for m in (targets or self.members) if m in self.enabled and m in self.members]
        if not enabled:
            raise RuntimeError('没有可用的成员。' if self.in_life() else '请先添加成员，或勾选并连接已有成员。')
        addressed = [m for m in self.addressed(text) if m in self.enabled]
        called = modes.called(text, {m: p for m, p in self.mentions.items() if m in self.enabled})
        if modes.NOT_CORRECTION.search(text):
            self._not_a_correction(text)
        why = []
        mode = self.mode(lane)
        ordinary = not way and mode in ('auto', 'free') and not self.in_life()
        if ordinary and not after_user and not at and (targets is None or len(targets) == 1) and not attachments and not team and not modes.LITERAL_REPLY.fullmatch(text):
            if relay_resume.continue_message(self, text, lane, targets or addressed):
                return {}
        if ordinary and len(at) == 1 and not attachments:
            if self._chat_review(text, at[0], lane, from_phone):
                return {}
        last_round = self.last_round(lane)
        if way:  # a drawing round comes only this way, from the 画图 card (answer_skill)
            way, wanted = way
        elif targets is not None and (len(at) != 1 or mode == 'team'):
            way, wanted = ('single' if len(enabled) == 1 else 'separate'), enabled
        else:
            def context():
                return [f'{self.label(m) if m else "用户"}（{m or "user"}）：{modes.brief(line)}'
                        for m, line in self.transcript(10)]

            way, wanted = modes.plan(text, mode, enabled, addressed, called, len(last_round) >= 2,
                                     self.caretaker.models if mode == 'auto' else None,
                                     joint_pool=self._discussion_pool(mode, lane),
                                     talking_to=talking_to, why=why, context=context,
                                     labels={m: self.label(m) for m in enabled}, at=at, allow_team=not self.in_life(),
                                     on_auto=lambda: self.on_event('send_routing', {}), english=self.prompt_english())
            if way == 'discuss' and not wanted:
                raise ValueError('请先选择参加合作讨论的成员。')
            self._steer(why[0] if why else '', way, wanted, text, lane)
        if way == 'team' and self.in_life():
            raise ValueError('团队任务只在工作空间使用。')
        request = ''
        if way == 'summary' and not wanted:
            wanted = [modes.synthesiser(enabled, [])]
        if way == 'draw' and wanted and str(wanted[0]).startswith('plugin:'):
            return self._plugin_draw(text, wanted[0], attachments, fresh, lane)
        project_action = None
        if (not self.in_life() and self.project() and way in ('single', 'separate') and len(wanted) == 1
                and wanted[0] not in self.companions and self._supports_project_routing(wanted[0])):
            project_action = 'at_tool'
        parallel = way == 'team' or (ordinary and way == 'single' and len(wanted) == 1 and wanted[0] not in self.companions)
        message_project = self.project()
        parallel_plan = bool(ordinary and mode == 'free' and way == 'single' and parallel and message_project
                             and not (attachments and self.says_nothing(text)))
        # The ones asked, as the plan read them: a name only talked about, or named in talk to everyone, is the topic
        # (Codex review 2026-11-22: "大家觉得 GPT 刚才说得对吗" queued a lone answer from a busy GPT).
        named = set() if why[:1] == ['everyone'] else set(addressed or called)
        used_images = sum(1 if a.is_image else len(a.frames) if a.kind == 'video' else 0 for a in attachments)
        room = max(0, MAX_IMAGES - used_images)
        shared = []
        if room and way != 'draw' and not (modes.LITERAL_REPLY.fullmatch(text) or (attachments and self.says_nothing(text))):
            repeated = {a.raw for a in attachments}
            candidates = [p for p in self.recent_pictures(lane) if p[1] not in repeated]
            if candidates:
                shared = self.choose_picture_references(text, candidates, bool(used_images))[:room]
        attached = '\n\n'.join(p for p in [prompt_block(attachments)] + [note for _, _, _, note in shared] if p)
        shared = [(name, raw, kind) for name, raw, kind, _ in shared]
        self._home_yield(wanted)  # (held by something at home: it stops for the work -- homescene)
        with self.busy_lock:
            if interjection and interjection.get('sent'):
                return {}  # A concurrent retry already admitted this request.
            if why and self._discuss_insert(text, attachments, lane, at):
                return {}
            if approved_draw is not None:
                self.draw_ready.wait_for(lambda: approved_draw['stopped'] or not any(m in self.busy for m in wanted))
                if approved_draw['stopped']:
                    return {}
            if mode == 'discuss' and way == 'discuss' and why and why[0] in ('discuss', 'everyone'):
                wanted = self._discussion_pool(mode, lane)
                if not wanted:
                    raise ValueError('请先选择参加合作讨论的成员。')
            busy = {m for m in wanted if not self._task_available(m, lane, parallel=parallel)}
            if way == 'team' and busy:
                raise ValueError(f'{self.label(wanted[0])} 正在忙。等这轮结束，或 @ 另一位成员规划。')
            invited = [m for m in self.members if m in wanted and m not in busy]
            if way == 'discuss':  # one speaks first, in the order planned; the others follow (calls._discuss_next)
                invited = [m for m in wanted if m not in busy][:1]
                if not invited:
                    raise ValueError('选中的成员都在忙，空下来后再发送。')
            if why or targets is not None:
                current = self.discussions.get((self.space_id, lane), {})
                if card_id := self._paused_discussion_card(current):
                    self.resume_call(card_id, 'end', reset_mode=False)
            tasks = {m: self.busy[m]['task'] for m in busy}
            recent, recent_size = self.history(lane)
            if voice:
                with voice.lock:
                    if voice.cancelled() or lane or wanted != [voice.member]:
                        raise life_voice.VoiceError('空间已切换或语音已取消。')
                    user_id = self._record_voice('user', text, raw=voice.raw, owner=voice.member)
                    voice.state = 'replying'
            elif interjection is not None:
                user_id = self._record_finished_interjection(text + '\n' + names_line(attachments), lane, attachments)
                interjection['sent'] = True
            else:
                user_id = self.net.record('user', text + ('\n' + names_line(attachments) if attachments else ''), lane=lane)
            # A member works on one message at a time, so this message's images travel with its busy entry.
            images = [(a.name, a.raw, a.kind) for a in attachments if a.is_image]
            images += [frame for a in attachments if a.kind == 'video' for frame in a.frames]
            images += shared
            # Said to her while she is busy: it waits for her (user 2026-11-19, 先排队). Since 2026-11-22 there is no
            # look back after work, so in her own side thread a message for her alone or naming her waits too; talk
            # to everyone stays in the shared record, in any side thread (Codex review 2026-11-22: "大家各自说说" said in
            # another one queued her).
            # A private companion chat always addresses her, even when free mode returned 'separate' and the UI
            # supplied neither targets nor @. Otherwise a follow-up in this same lane was recorded but never called.
            private_life = self.in_life() and self.space().get('life') == 'single'
            queued = [m for m in sorted(busy) if private_life or (way != 'discuss' and (m in named or way == 'single' or (
                way == 'separate' and why[:1] != ['everyone'] and lanes.entry_lane(self.net, self.busy[m]) != lane)))]
            for m in queued:
                self.lane_waiting(m).append({'user_id': user_id, 'text': text, 'lane': lane, 'images': images,
                                             'shared': len(shared), 'attached': attached, 'project': message_project,
                                             'guests': guests, 'project_action': project_action, 'parallel': parallel,
                                             'parallel_plan': parallel_plan, 'interjection': interjection is not None,
                                             'has_files': bool(attachments), 'received': time.monotonic(), 'life_waiting': life_waiting})
            mine = {}
            for m in invited:
                mine[m] = self._register_task(m, {'since': user_id, 'task': text[:200], 'started': time.time(),
                                                 'images': images, 'lane': lane, 'shared_images': len(shared),
                                                 'project_action': project_action, 'parallel_plan': parallel_plan,
                                                 'exclusive': way == 'draw'})
                mine[m]['project_text'] = text
                mine[m]['life_waiting'] = life_waiting
                if voice:
                    mine[m]['voice_recording'] = voice
                if way == 'discuss':
                    key = (self.space_id, lane)
                    discussion = {'key': key, 'topic': text[:1000], 'members': list(wanted), 'spoken': [], 'project': message_project,
                                  'since': user_id, 'speaker': m}
                    mine[m]['discuss'] = self.discussions[key] = discussion
                    self._discussion_event(lane)
        with self._task_scope(mine):
            if fresh or modes.NOT_CORRECTION.search(text):
                self.quiet.add(user_id)  # "这不是纠正" is about the software's call
            if interjection is None:
                self._keep_attachments(user_id, attachments)  # before the event, so the window can show them at once
            change = (self.change_plan(text, invited, request, discussion=way == 'discuss')
                      if way in ('single', 'separate', 'discuss') else self.change_plan('', []))
            if way in ('discuss', 'team'):  # Planning and discussion are read-only (prompt.READ_ONLY).
                change['discuss'] = True
            if way == 'team':
                change['team'] = team if team is not None else {'brief': text}
            if attachments and self.says_nothing(text):  # pictures alone are not an order: she asks what they are for
                change = dict(change, member=None, able=[], request='', unasked=True)
                if way == 'discuss' and invited:
                    discussion['unasked'] = True
            reason = why[0] if why else '指定方式'
            route = self.route_line(reason, wanted, change, text, project_action=project_action, mode=mode)
            self.dispatch_event(user_id, '', '分派', '计划', route)
            for m in invited:
                self.dispatch_event(user_id, m, '分派', '等待调用，未确认送达')
            for m in busy:
                self.dispatch_event(user_id, m, '分派', '忙碌，已排队' if m in queued else '忙碌，未调用')
            self.on_event('user', {'id': user_id, 'text': text, 'invited': invited, 'files': [a.name for a in attachments], 'way': way,
                                   'route': route, 'lane': lane})
            self._taken(mine)
            if way == 'clarify':
                self.on_event('notice', {'text': '不确定你说的是哪两位，请点名告诉我。'})
            if busy & named or queued or (busy and (not invited or (why and why[0] == 'plural'))):
                self.on_event('busy', {'members': sorted(busy), 'tasks': tasks, 'queued': queued})
            results = {}
            try:
                if after_user:
                    after_user(user_id)
                if not invited:
                    self.on_event('done', {'results': {}})
                    return {}
                if way == 'draw':
                    results = self._draw(text, invited, user_id, recent, recent_size, prompt_block(attachments), fresh)
                elif way == 'summary':
                    results = self._summarize(text, invited, user_id, recent, recent_size, attached, addressed, last_round,
                                              unasked=change.get('unasked', False))
                else:
                    with self.pinned(message_project):
                        if len(invited) == 1 and not attachments:
                            text = self._merge_life_messages(invited[0], lane, text)
                        results = self._round(text, invited, user_id, recent, recent_size, attached,
                                              way if way in ('rollcall', 'discuss', 'team') else '', change)
                return results
            except Exception:
                if way == 'discuss':
                    self._end_discussion(discussion)
                raise
            finally:
                for m in invited:
                    self._free(m, mine[m])
                self._guest_keep(user_id, guests, results)

    JUDGE_PROMPT = '只回答一个问题，只输出 JSON：{{"是":true}} 或 {{"是":false}}。\n问题：{question}\n用户的话：{text}'

    def _chat_review(self, text, reviewer, lane, from_phone=False):
        text = text.lstrip()
        mention = self.mentions[reviewer].match(text, 1) if text.startswith('@') else None
        request = text[mention.end():].lstrip(' ，,：:') if mention else ''
        if not REVIEW_LATEST.fullmatch(request.strip().rstrip('。！!.')):
            return False
        # Long tasks may answer after several newer requests. Handoffs change ended, not the order of replies.
        fields = ("e.id, e.project, origin.session AS session, json_extract(e.metadata,'$.lane') AS run_lane"
                  if from_phone else 'e.*')
        with self.net.lock:
            rows = self.net.db.execute(
                "WITH recent AS (SELECT id FROM originals WHERE speaker='user' AND lane=? "
                "AND id NOT IN (SELECT round FROM hidden_rounds) ORDER BY id DESC LIMIT 4) "
                f"SELECT {fields} FROM executions e LEFT JOIN originals reply ON reply.id=e.reply_id "
                "LEFT JOIN originals origin ON origin.id=e.user_id "
                "WHERE (e.user_id IN (SELECT id FROM recent) "
                "OR (origin.speaker IN ('user','ai') AND origin.lane=reply.lane "
                "AND origin.id NOT IN (SELECT round FROM hidden_rounds) "
                "AND reply.id>COALESCE((SELECT MIN(id) FROM recent), 0))) "
                "AND e.ended IS NOT NULL AND e.status='完成' AND e.member<>? AND e.kind IN ('chat','build') "
                "AND ((reply.lane=? AND reply.session NOT IN ('catchup','joint','draft') "
                "AND (SELECT max(id) FROM originals WHERE speaker='user' AND lane=reply.lane AND id<reply.id) "
                "NOT IN (SELECT round FROM hidden_rounds)) "
                "OR (e.reply_id IS NULL AND json_extract(e.metadata,'$.checkpoint.file_scope') IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM executions f JOIN originals actual ON actual.id=f.reply_id "
                "WHERE f.user_id=e.user_id AND f.member=e.member AND f.ended IS NOT NULL AND f.status='完成' "
                "AND f.kind IN ('chat','build') AND actual.lane=? AND actual.session NOT IN ('catchup','joint')))) "
                "ORDER BY COALESCE(e.reply_id,e.user_id) DESC, e.ended DESC LIMIT 6",
                (lane, reviewer, lane, lane)).fetchall()
            if from_phone:
                allowed = []
                for item in rows:
                    if item['project'] != self.project() or item['run_lane'] not in (None, lane) or item['session'] == chapters.PRIVATE:
                        if not allowed:
                            raise ValueError('交付不在当前手机授权范围内，请在电脑上验收。')
                        break
                    allowed.append(progress.get(self.net, item['id']))
                rows = allowed
        user_id = self.net.record('user', text, lane=lane)
        self.on_event('user', {'id': user_id, 'text': text, 'invited': [], 'files': [], 'way': 'single', 'route': '', 'lane': lane})
        candidates = {}
        for row in rows:
            original = row['reply_id']
            meta = json.loads(row['metadata'])
            delivery = self.net.care_original_text(original) if original else meta.get('reply')
            files = self.files_for(original) if original else []
            if files:
                names = '\n'.join(f'附件{original}-{f["index"]} · {f["name"]}' for f in files)
                delivery = f'[交付附件]\n{names}\n\n{delivery or ""}'
            if delivery and delivery.strip():
                confirmed = bool(files or meta.get('review_handoff')
                                 or any((meta.get('observed_changes') or meta.get('changes') or {}).values()))
                candidates[len(candidates) + 1] = row, delivery, confirmed
        recent = {key: item for key, item in candidates.items() if item[0]['user_id'] == rows[0]['user_id']}
        first = next(iter(recent), None) if len(recent) == 1 else None
        marked = [key for key, item in recent.items() if item[2]]
        number = marked[0] if len(marked) == 1 else None
        if first and recent[first][0]['reply_id'] and not any(item[2] for item in candidates.values()):
            # With one visible answer and no other documented delivery, an explicit short review refers to that answer.
            number = first
        if number is None and first:
            row, delivery, _ = recent[first]
            request = (self.net.care_original_text(row['user_id']) or '')[:250]
            excerpt = delivery if len(delivery) <= 650 else delivery[:400] + '\n…\n' + delivery[-250:]
            prompt = ('判断这条答复有没有已经交付当时请求的实际成果。报告已给出的结果属于交付；'
                      '只谈进度、做法或将来会做则不算。只输出 {"是":true} 或 {"是":false}。'
                      f"\n本附栏已回复候选：\n{first}. 当时的请求：{request}\n{self.label(row['member'])} 的答复：{excerpt}")
            try:
                answer = self.caretaker.models.chat_json(prompt, max_tokens=80)
                if isinstance(answer, dict) and answer.get('是') is True:
                    number = first
            except Exception:
                pass
        if number is None and first:
            # A follow-up can refer to that author's delivery. Never silently switch to another author.
            documented = [key for key, item in candidates.items() if item[2]]
            if documented and candidates[documented[0]][0]['member'] == recent[first][0]['member']:
                user = candidates[documented[0]][0]['user_id']
                same = [key for key in documented if candidates[key][0]['user_id'] == user]
                if len(same) == 1:
                    number = same[0]
        with self.busy_lock:
            feedback = ''
            row, delivery, _ = candidates.get(number, (None, '', False)) if type(number) is int else (None, '', False)
            if not row or not (fresh := progress.get(self.net, row['id'])):
                feedback = '你想验收哪一份交付？请指出本栏里交付的内容。'
            else:
                if from_phone and (fresh['project'] != self.project() or lanes.run_lane(self.net, fresh) != lane
                                   or fresh['user_id'] != row['user_id'] or fresh['reply_id'] != row['reply_id']):
                    raise ValueError('交付已变更，请在电脑上验收。')
                feedback = self._dispatch_chat_review(fresh, reviewer, lane, user_id, delivery)
                if not feedback:
                    self.dispatch_event(user_id, reviewer, '分派', '已安排验收')
            if feedback:
                self.on_event('notice', {'kind': 'review_feedback', 'text': feedback, 'lane': lane, 'after': user_id})
            self.on_event('done', {'results': {}})
        return True

    def judge(self, question, text):
        """A yes/no question about the user's words, asked of the local model (free). None when it cannot say."""
        try:
            value = self.caretaker.models.chat_json(self.JUDGE_PROMPT.format(question=question, text=text[:600]), max_tokens=20)
        except Exception:
            return None
        return value.get('是') if isinstance(value, dict) and isinstance(value.get('是'), bool) else None

    def log_misjudge(self, kind, text):
        """The user said a call was wrong. Counted, so the rules can be fixed where they fail most."""
        with self.net.lock:
            self.net.db.execute('INSERT INTO misjudges(created, kind, text) VALUES(?,?,?)',
                                (time.strftime('%Y-%m-%d %H:%M:%S'), kind, text[:300]))

    def misjudges(self, limit=50):
        with self.net.lock:
            return [dict(r) for r in self.net.db.execute('SELECT * FROM misjudges ORDER BY id DESC LIMIT ?', (limit,))]

    def last_user_text(self):
        with self.net.lock:
            row = self.net.db.execute("SELECT id FROM originals WHERE speaker='user' ORDER BY id DESC LIMIT 1").fetchone()
        return (self.net.care_original_text(row[0]) or '') if row else ''

    def _not_a_correction(self, text):
        """'这不是纠正': the previous message was wrongly counted as correcting the members (and as a repeat)."""
        with self.net.lock:
            last = self.net.db.execute("SELECT max(id) FROM originals WHERE speaker='user'").fetchone()[0]
            undo_correction(self.net, self.net.turn - 1)
        self.log_misjudge('correction_wrong', self.last_user_text())

    def joint_members(self):
        """The last confirmed discussion selection, stored under the original setting name."""
        return [m for m in json.loads(self.net._meta('joint_members') or '[]') if m in self.members]

    def _discussion_order(self, discussion):
        order = [m for m in discussion['members'] if m in self.members and m in self.enabled]
        speaker = discussion['speaker']
        at = order.index(speaker) + 1 if speaker in order else 0
        return order[at:] + order[:at]

    def _take_discuss_end(self, text):
        return DISCUSS_END.sub('', text).strip(), bool(DISCUSS_END.search(text))

    def _discussion_remaining(self, discussion):
        return [m for m in self._discussion_order(discussion) if m not in discussion['spoken']]

    def _end_discussion(self, discussion, *, reset_mode=False):
        with self.busy_lock:
            key = discussion['key']
            if self.discussions.get(key) is discussion:
                self.discussions.pop(key)
                if key[0] == self.space_id:
                    if reset_mode and self.mode() == 'discuss':
                        self.net._set_meta('mode', 'auto')
                    self._discussion_event(key[1])

    def leave_discussion(self, lane, since=None):
        lane = lanes.clean(lane)
        with self.busy_lock:
            key = (self.space_id, lane)
            current = self.discussions.get(key, {})
            if current.get('since') != since:
                raise ValueError('这场讨论已更新。')
            if card := self._paused_discussion_card(current):
                self.resume_call(card, 'end')
            elif since is not None:
                self._finish_discussion_card(current)
            else:
                self.discussions.pop(key, None)
                if self.mode() == 'discuss':
                    self.net._set_meta('mode', 'auto')
                self._discussion_event(lane)
            return self.mode()

    def _discuss_next(self, member, discussion, ended=False, completed=True):
        """Reuse the handover queue and pause card. A member who spoke is done for this round."""
        with self.busy_lock:
            if self.discussions.get(discussion['key']) is not discussion:
                return False
            discussion['speaker'] = member
            if completed:
                discussion['spoken'].append(member)
            discussion['ended'] = ended
            after = self._discussion_remaining(discussion)
            what = '接着讨论：' + discussion['topic'][:200]
            context = {'discuss': discussion, 'after': discussion['since'], 'lane': discussion['key'][1],
                       'task': '合作讨论：' + discussion['topic'][:80], 'authors': [], 'project': discussion['project']}
            if ended or not after:
                self._hold_call(member, self._discussion_order(discussion), what, 0, context=context)
                return True
            return self._take_call(member, after, what, context=context)

    def _latest_in_discussion(self, discussion):
        with self.net.lock:
            return self.net.db.execute('SELECT max(id) FROM originals WHERE lane=?', (discussion['key'][1],)).fetchone()[0]

    def _discussion_card(self, discussion):
        return {'lane': discussion['key'][1], 'discussion_since': discussion['since'],
                'discuss': [{'id': m, 'label': self.label(m)} for m in discussion['members'] if m in self.enabled]}

    DISCUSS_CONCLUDE = ('[讨论结论] 用户请你把这场讨论整理成决定卡。题目是用户这句话：{topic}\n'
                        '照大家的原话写：哪些已经一致、结论是什么；没谈拢的分歧照原样列出，写明是谁的看法，不替任何人改立场。这一棒不改文件。\n'
                        '只交这一张卡：<决定卡>{{"定了什么":"- 第一件已定的事\\n- 第二件已定的事","还没定什么":"- 第一件待定的事\\n- 第二件待定的事",'
                        '"谁去做":[{{"编号":"步骤名","成员":"成员标识","做什么":"任务和验收标准","验收人":"成员标识",'
                        '"文件":["相对路径"]}}]}}</决定卡>。\n'
                        '「定了什么」和「还没定什么」每件事单独一行，每行以「- 」开头，JSON 字符串内用 \\n 换行。'
                        '没有内容的文字填空字符串，没定负责人时「谁去做」填 []。只写已定的任务，没定的做法或验收标准留在「还没定什么」。'
                        '步骤沿用接力单格式，可按需填「等谁」「新建」或「只读」；只读任务填 true 且省略文件字段。'
                        '只填讨论里定过的可选字段，不另外写接力单或交给动作。')

    def _discussion_prompt(self, talk, missing, conclude):
        topic = talk['topic'][:600]
        text = (self.DISCUSS_CONCLUDE.format(topic=topic) if conclude else
                f'[讨论第 {len(talk["spoken"]) + 1} 棒] 题目是用户这句话：{topic}\n'
                '前面几位和用户插话的原话都在下文或最近聊天里，看完再说。')
        if missing:
            text += '\n[最近聊天里未放进的原话]\n' + '\n'.join(f'{who}：{words}' for who, words in missing)
        return text

    def resume_call(self, call_id, choice='continue', member=None, *, reset_mode=True, chat_review=None):
        """The user clicked 让她接着做: the held handover goes out as it was, as a fresh chain (her click is her word).
        Only in the space it was stopped in; a card refused here is left as it was, still clickable.
        A stopped 讨论 has three choices (user 2026-11-16): 'continue' (another round), 'end', or
        'conclude' with the member who writes the conclusion."""
        call_id = str(call_id or '')
        with self.busy_lock:
            held = self.held_calls.get(call_id)
            if held is None:
                raise ValueError('这一棒已经发出去了，或者 Leswi 重开过，找不到了。可以直接 @ 她。')
            if held[4] != self.space_id:
                raise ValueError('这一棒是在别的空间停下的，回到那个空间再点。')
            context = dict(held[7] or {}) if len(held) > 7 else {}
            if not self._relay_review_current(context):
                self.held_calls.pop(call_id)
                raise ValueError('这一棒的验收状态已更新，请看接力单里的当前进度。')
            retry = context.get('conclude')
            discussion = context.get('discuss') or retry
            self._check_call_choice(choice, discussion)
            if retry and choice == 'continue':
                raise ValueError('这张卡片只能重写决定卡或关闭。')
            if choice == 'end':
                self.held_calls.pop(call_id)
                if not retry:
                    self._finish_discussion_card(discussion, reset_mode=reset_mode)
            else:
                if discussion:
                    held, context = self._resume_discussion(discussion, held, context, choice, member)
                context['by_user'] = True  # her click: the result comes back to her, not to the one held
                context.setdefault('id', uuid.uuid4().hex)
                sender, target, what, space, when = held[0], held[1], held[2], held[4], held[5]
                if chat_review:
                    target = member
                    what, review_context = chat_review
                    if target in context.get('authors', ()):
                        raise ValueError('这位成员参与了交付，请点名其他成员验收。')
                    context.update(review_context)
                targets = target if isinstance(target, list) else [target]
                if not any(t in self.members and t in self.enabled for t in targets):
                    raise ValueError(f'{self._call_label(target)} 现在不在群里，这一棒发不出去。')
                self.held_calls.pop(call_id)
                if held[3]['reason'] == '次数到了' and context.get('parent'):
                    progress.metadata(self.net, context['parent'], halt_reason='', halt_detail='', handoff_target=target)
                for t in targets:
                    if t not in self.busy:
                        self._member_cancel(t).clear()
        if choice == 'end':
            self.on_event('call_resumed', {'id': call_id, 'to': None, 'ended': True})
            return
        self.call_queue.put((sender, target, what, 1, space, when, context or None))
        self._call_worker_start()
        self.on_event('call_resumed', {'id': call_id, 'to': target})

    def _check_call_choice(self, choice, discussion):
        if choice not in ('continue', 'end', 'conclude'):
            raise ValueError('没有这个选项。')
        if choice != 'continue' and not discussion:
            raise ValueError('这张卡片只能接着做。')

    def _finish_discussion_card(self, discussion, *, reset_mode=True):
        self._end_discussion(discussion, reset_mode=reset_mode)
        self.keep_notice('讨论到这里结束了。', 'discussion_done', after=self._latest_in_discussion(discussion))

    def _resume_discussion(self, discussion, held, context, choice, member):
        if choice == 'conclude':
            if member not in self._discussion_order(discussion):
                raise ValueError('请选一位在群里的成员来写决定卡。')
            held = (held[0], member, '写决定卡：' + discussion['topic'][:200]) + held[3:]
            context = {'conclude': discussion, 'after': discussion['since'], 'task': '决定卡',
                       'lane': discussion['key'][1], 'project': discussion['project'],
                       'retry_decision': 'conclude' in context,
                       'through': context['through'] if 'through' in context else self._latest_in_discussion(discussion)}
            if not context['retry_decision']:
                discussion['concluding'] = True
                self._discussion_event(discussion['key'][1])
        else:
            targets = self._discussion_order(discussion)
            if not targets:
                raise ValueError('请先选好参加讨论的成员。')
            held = (held[0], targets) + held[2:]
            discussion.update(spoken=[], ended=False)
        return held, context

    def question_card_view(self, original, lane, card):
        after = card['after'] or original
        with self.net.lock:
            next_user = self.net.db.execute("SELECT id FROM originals WHERE speaker='user' AND lane=? AND id>? "
                                            'ORDER BY id LIMIT 1', (lane, after)).fetchone()
            reply = (self.net.care_original(next_user[0]) or {}).get('question_card') if next_user else None
        if reply and reply['id'] == original:
            return {**card, 'after': after, 'state': 'answered', 'answers': reply['answers']}
        return {**card, 'after': after, 'state': 'expired' if next_user else 'open'}

    def answer_question_card(self, original, answers):
        if self.space().get('life') == 'single' or type(original) is not int:
            raise ValueError('找不到这张答题卡。')
        with self.busy_lock:
            with self.net.lock:
                question = self.net.care_original(original)
                if not question or question['speaker'] != 'ai' or not (card := question.get('question_card')):
                    raise ValueError('找不到这张答题卡。')
                member, lane = question['member'], question.get('lane', '')
                state = self.question_card_view(original, lane, card)
                if state['state'] != 'open':
                    return state
                if member not in self.enabled or member not in self.members:
                    raise ValueError('出题的成员目前不可用，请先启用这位成员。')
                picked, results = _question_answers(card['questions'], answers)
                text = '\n'.join('答：' + item['问'] + ' → 选了' + '、'.join(item['选了'])
                                 + ('（' + item['其他'] + '）' if '其他' in item else '') for item in results)
                answer = {'id': original, 'answers': picked}
                user_id = self.net.record('user', text, lane=lane, question_card=answer)
            attached = '[答题卡回传] 以下是你出的原题、原选项和用户提交的答案。\n' + json.dumps(results, ensure_ascii=False)
            self.lane_waiting(member).append({'user_id': user_id, 'text': text, 'lane': lane, 'images': [], 'shared': 0,
                                              'attached': attached, 'project': self.project(), 'keep_user': True,
                                              'project_action': 'at_tool' if self._supports_project_routing(member) else None,
                                              'guests': self.joins_work() if not self.in_life() else []})
            route = '答题卡交给 ' + self.label(member)
            self.dispatch_event(user_id, '', '分派', '计划', route)
            queued = not self._task_available(member, lane)
            self.on_event('user', {'id': user_id, 'text': text, 'invited': [] if queued else [member], 'files': [],
                                   'way': 'single', 'route': route, 'lane': lane, 'card_reply': answer})
            if queued:
                self.dispatch_event(user_id, member, '分派', '忙碌，已排队')
                self.on_event('busy', {'members': [member], 'tasks': {member: self.busy[member]['task']}, 'queued': [member]})
            self._deliver_lane_waiting(member)
        return {**state, 'state': 'answered', 'answers': picked}

    def decision_view(self, original, card):
        return {**{key: card[key] for key in ('agreed', 'open', 'steps')},
                'agreed_items': relay.decision_items(card['agreed']), 'open_items': relay.decision_items(card['open']),
                'confirmed': self.net._meta(f'decision_confirmed:{original}') == '1',
                'converted': self.net._meta(f'decision_converted:{original}') == '1'}

    def answer_decision(self, original_id, choice):
        if type(original_id) is not int or choice not in ('confirm', 'convert'):
            raise ValueError('决定卡操作不正确。')
        with self.busy_lock:
            original = self.net.care_original(original_id)
            if (not original or original['speaker'] != 'ai' or original['session'] != chapters.DECISION
                    or not (card := original.get('decision'))):
                raise ValueError('这张决定卡已找不到。')
            if choice == 'confirm':
                self.net._set_meta(f'decision_confirmed:{original_id}', '1')
            elif self.net._meta(f'decision_converted:{original_id}') != '1':
                if self.in_life() or not card['steps']:
                    raise ValueError('这张决定卡不能转成接力单。')
                project = card['project']
                if not project and any(step.get('只读') is not True for step in card['steps']):
                    project = self.project()
                if project and not self.registered(project):
                    raise ValueError('讨论时绑定的项目已移出，请重新安排接力单。')
                lane = original.get('lane', '')
                waiting = [r for r in self.build_requests.values() if r.get('lane') == lane
                           and (r.get('team_choice') or r.get('team_plan'))]
                if any(r.get('reply_id') != original_id for r in waiting):
                    raise ValueError('这里已有一张待处理的团队卡片，请先处理。')
                if not waiting:
                    with self.pinned(project):
                        self._offer_assignments(card['steps'], list(self.members), original['text'], card['since'],
                                                team=True, reply_id=original_id)
                self.net._set_meta(f'decision_converted:{original_id}', '1')
            state = self.decision_view(original_id, card)
            self.on_event('decision_state', {'id': original_id, 'confirmed': state['confirmed'], 'converted': state['converted']})
            return state

    def _discussion_pool(self, mode, lane):
        if mode != 'discuss':
            return self.joint_members()
        with self.busy_lock:
            discussion = self.discussions.get((self.space_id, lane), {})
            return [m for m in discussion.get('members', ()) if m in self.enabled]

    def discussion_state(self):
        with self.busy_lock:
            return {lane: self._discussion_state(d) for (space, lane), d in self.discussions.items()
                    if space == self.space_id}

    @staticmethod
    def _discussion_state(discussion):
        return {k: discussion[k] for k in ('members', 'since', 'concluding') if k in discussion}

    def _discussion_event(self, lane):
        discussion = self.discussions.get((self.space_id, lane))
        self.on_event('discussion', {'lane': lane, 'state': self._discussion_state(discussion) if discussion else None,
                                     'joint_members': self.joint_members(), 'mode': self.mode()})

    def select_discussion(self, lane, members, since=None):
        lane = lanes.clean(lane)
        with self.busy_lock:
            key = (self.space_id, lane)
            current = self.discussions.get(key, {})
            if current.get('since') != since or current.get('concluding'):
                raise ValueError('这场讨论已更新，请重新打开选人卡片。')
            if since is None and self.mode(lane) != 'discuss':
                raise ValueError('请先选择合作讨论。')
            if not isinstance(members, list) or not members or any(
                    not isinstance(m, str) or m not in self.members or m not in self.enabled for m in members):
                raise ValueError('请至少选择一位可用的成员。')
            current['members'] = members = list(dict.fromkeys(members))
            self.discussions[key] = current
            self.net._set_meta('joint_members', json.dumps(members))
            self._discussion_event(lane)
            return self._discussion_state(current)

    def _paused_discussion_card(self, discussion):
        return next((card_id for card_id, held in self.held_calls.items()
                     if (held[7] or {}).get('discuss') is discussion), None)

    def _discussion_accepts_interjection(self, discussion, at):
        return (len(at) != 1 and 'since' in discussion and not discussion.get('concluding')
                and not self._paused_discussion_card(discussion))

    def _discuss_insert(self, text, attachments, lane, at):
        with self.busy_lock:
            current = self.discussions.get((self.space_id, lane), {})
            if not self._discussion_accepts_interjection(current, at):
                return False
            user_id = self.net.record('user', text + ('\n' + names_line(attachments) if attachments else ''), lane=lane)
            self._keep_attachments(user_id, attachments)
            self.on_event('user', {'id': user_id, 'text': text, 'invited': [], 'files': [a.name for a in attachments],
                                   'way': 'discussion_interjection', 'route': '已记下插话，下一位接棒时会看到。', 'lane': lane})
            self.on_event('done', {'results': {}, 'lane': lane})
            return True

    def mode(self, lane=None):
        """The window's default: one of modes.MODES. A window once set to one member (a choice gone since user decision
        2026-11-19; @ is how to talk to one) opens as 自由, still talking to her, so it never turns into everyone answering."""
        mode = self.net._meta('mode') or 'free'
        if mode == 'joint':
            self.net._set_meta('mode', 'discuss')
            return 'discuss'
        if mode == 'auto' and lane is not None:
            with self.busy_lock:
                if (self.space_id, lanes.clean(lane)) in self.discussions:
                    return 'discuss'
        if mode in modes.MODES:
            return mode
        self.net._set_meta('mode', 'free')
        if not self.net._meta('talking_to'):
            self.talking_to = mode
        return 'free'

    def set_mode(self, mode):
        mode = 'discuss' if mode == 'joint' else mode
        if mode not in modes.MODES or mode == 'team' and self.in_life():
            raise ValueError('没有这个模式。')
        with self.busy_lock:
            self.net._set_meta('mode', mode)
            if mode != 'discuss':
                for key, discussion in list(self.discussions.items()):
                    if key[0] == self.space_id and not discussion.get('since'):
                        self.discussions.pop(key)
                        self._discussion_event(key[1])
        self.stop_talking()  # choosing a mode is going back to the window's way

    @property
    def talking_to(self):
        """The member the user is talking to alone in the main lane; messages naming no one go on to her. Kept with the
        window, so a restart does not turn the next message into everyone answering (user decision 2026-11-19)."""
        return self.talking_in('')

    @talking_to.setter
    def talking_to(self, member):
        self.set_talking(member, '')

    def lane_talking(self):
        """{side thread: the member the user is talking to there}. Each tab keeps its own (user 2026-11-19: talking to
        Codex in one tab and to Claude in the main one, back in that tab an unnamed message still goes to Codex)."""
        side = json.loads(self.net._meta('lane_talking_to') or '{}')
        return {lane: m for lane, m in side.items() if m in self.members}

    def talking_in(self, lane=''):
        lane = lanes.clean(lane)
        member = self.lane_talking().get(lane) if lane else self.net._meta('talking_to')
        return member if member in self.members else None

    def set_talking(self, member, lane=''):
        lane = lanes.clean(lane)
        if not lane:
            self.net._set_meta('talking_to', member or '')
            return
        side = json.loads(self.net._meta('lane_talking_to') or '{}')
        side.pop(lane, None)
        self.net._set_meta('lane_talking_to', json.dumps(dict(side, **({lane: member} if member else {})), ensure_ascii=False))

    def preview(self, text, talking_to=AS_NOW, lane=''):
        """Who a message would go to, shown above the input box before it is sent (user decision 2026-11-19: seen, not
        guessed). Never asks the local model: where 自动 would, the line says so. lane: the side thread it would go in."""
        talking_to = self.talking_in(lane) if talking_to is AS_NOW else talking_to
        enabled = [m for m in self.members if m in self.enabled]
        if not enabled:
            return {'line': '没有可用的成员'}
        text = text.strip() or '…'  # nothing typed yet: where a message naming no one would go
        at = [m for m in self.at_members(text) if m in self.enabled]
        asked = []

        class Unasked:  # stands in for the local model and only notes that it would have been asked
            def chat_json(self, *_a, **_k):
                asked.append(True)
                raise LookupError

        with self.busy_lock:
            discussion = self.discussions.get((self.space_id, lanes.clean(lane)), {})
            if self._discussion_accepts_interjection(discussion, at):
                return {'line': '发到当前合作讨论，下一位接着看'}
        mode = self.mode(lane)
        why, auto, life = [], mode == 'auto', self.in_life()
        check_last_round = (mode == 'free' and bool(modes.FREE_SUMMARY.match(text))) or (auto and life and len(enabled) == 1)
        try:
            way, wanted = modes.plan(text, mode, enabled, [m for m in self.addressed(text) if m in self.enabled],
                                     modes.called(text, {m: p for m, p in self.mentions.items() if m in self.enabled}),
                                     check_last_round and len(self.last_round(lanes.clean(lane))) >= 2,
                                     Unasked() if auto else None,
                                     joint_pool=self._discussion_pool(mode, lanes.clean(lane)) if mode == 'discuss' else None,
                                     talking_to=talking_to, why=why, at=at, allow_team=not life)
        except ValueError as exc:  # a name that fits several members
            return {'line': str(exc)}
        if asked:
            return {'line': '发出后由本机小模型判断怎么回答（自动）'}
        if mode == 'discuss' and way == 'discuss' and not wanted:
            return {'line': '发送前请选择参加合作讨论的成员', 'pick_discussion': True}
        how = {'separate': '，各答一遍', 'discuss': '，轮流说', 'summary': '，总结上一轮',
               'team': '，先规划团队任务'}.get(way, '')
        names = '、'.join(self.label(m) for m in wanted) or '还没定'
        reason = modes.REASONS.get(why[0], '') if why else ''
        # the same line in pieces: member names stay as written when the window shows English (Claude 11-20)
        return {'line': f'将发给：{names}{how}（{reason}）',
                'parts': {'names': [self.label(m) for m in wanted], 'how': how, 'why': reason}}

    def stop_talking(self, lane=None, member=None):
        """The ✕ on "正在和 Codex 说": back to the window's mode in that tab; with no tab given (a mode chosen) in every
        one. member: only where she is the one (she was unticked, so messages no longer go to her)."""
        talking = dict(self.lane_talking(), **({'': self.talking_to} if self.talking_to else {}))
        for name, now in talking.items():
            if (lane is None or name == lanes.clean(lane)) and member in (None, now):
                self.set_talking(None, name)
                self.on_event('talking_to', {'member': None, 'label': '', 'lane': name})

    def _steer(self, reason, way, wanted, text='', lane=''):
        """Who the user is talking to after this message (user decision 2026-10-28): set by naming one member,
        ended by naming several, "大家", "你们俩", or asking for everyone's views; anything else leaves it as it is.
        The same in every window mode (user decision 2026-11-19, replacing "never kept in a 合作 window" of 10-30)."""
        if reason in ('named', 'called'):
            now = wanted[0] if way in ('single', 'team') and len(wanted) == 1 else None
        elif reason in ('everyone', 'rollcall', 'joint', 'separate', 'plural', 'discuss'):
            now = None
        else:
            return
        if now != self.talking_in(lane):
            self.set_talking(now, lane)
            self.on_event('talking_to', {'member': now, 'label': self.label(now) if now else '', 'lane': lane})

    def starts_directly(self, member):
        """User decision 2026-10-28: changes start without asking only with maximum permissions on; otherwise the user
        gets a card. Each member by her own switch, Codex too (2026-11-22)."""
        power = self.power_members()
        if member in power:
            return power[member]['on']
        return self.power_on() if power else True

    def _full_round(self, member):
        entry = self._task_entry(member) or {}
        return (bool(self.project()) and not self.in_life() and member not in self.companions
                and not self._project_readonly(member) and entry.get('project_action') != 'at_tool'
                and self._can_use_write_gate(member))

    def _supports_project_routing(self, member):
        connector = self.members[member]
        return bool(getattr(connector, 'supports_project_routing', False) and getattr(connector, 'can_read_project', False))

    def _round_prompts(self, text, invited, memories, recent, builder, attached, style, change):
        plain_chat = not (style or builder or change.get('job') or self.in_life())
        prompts = {}
        for member in invited:
            # A member explicitly building is shown as working, not answering.
            self.on_event('thinking', {'member': member, 'building': member == builder})
            chat_reply = plain_chat and (self._task_entry(member) or {}).get('progress_kind') != 'review'
            claude_chat = chat_reply and getattr(self.members[member], 'provider', None) == 'claude'
            entry = self._task_entry(member) or {}
            fork = chat_reply and entry.get('parallel_plan') and len(invited) == 1
            if fork:
                entry['fork_plan'] = True
            prompts[member] = self.prompt(member, invited, text, memories[member], recent, builder, attached, style,
                                          change=change, claude_chat=claude_chat, ordinary_chat=chat_reply and len(invited) == 1)
            if fork:
                plan = self._planning_prompt(entry, prompts[member])
                prompts[member] = self._work_status(member, entry, plan)
        return prompts, plain_chat

    def change_plan(self, text, invited, request='', *, discussion=False):
        """Who may change files this round, decided apart from who gets the message.
        -> {'member': the one changing now, 'able': those who may ask to (<要动手>), 'request': what she is to do}.
        The user's words never pick a builder (user decision 2026-11-11); text stays for the callers' signature.
        A change round is started by a member's <要动手> or the user's 同意 on its card (rounds, jobs)."""
        out = {'member': None, 'able': [], 'request': request}
        entry = (self._task_entry(invited[0]) or {}) if len(invited) == 1 else {}
        if entry.get('parallel_readonly'):
            return dict(out, project_readonly=True, parallel_readonly=True)
        action = entry.get('project_action')
        if len(invited) == 1 and self._project_readonly(invited[0]):
            return dict(out, project_readonly=True, clarify_project=action == 'unclear')
        if not self.project() or self.in_life():
            return out
        out['able'] = [m for m in invited if getattr(self.members[m], 'can_change_files', False)
                       and (not discussion or not self.starts_directly(m))]
        if action == 'at_tool':
            out['at_tool'] = True
        return out

    def _discussion_change_plan(self, member, discussion):
        if discussion.get('unasked'):
            return {'unasked': True}
        if self._round_publishing():
            return {'publishing': True}
        return self.change_plan(discussion['topic'], [member], discussion=True)

    def _offer_round_actions(self, change, results, invited, text, user_id, builder):
        if any((self._task_entry(member) or {}).get('external_approval') for member in invited):
            return
        discussion = bool(change.get('discuss')) and change.get('team') is None
        # A discussion is read-only while speaking and may still produce cards for the user to confirm.
        eligible = [m for m in invited if not self._project_readonly(m, include_call=not discussion)]
        moved = next((m for m in invited if (switch := results.get(m, {}).get('switch'))
                      and (not switch.get('what') or m in eligible)), None)
        readonly = change.get('project_readonly') or change.get('unasked') or change.get('publishing')
        if change.get('parallel_readonly'):
            # The foreground call stays read-only. New self-assignments use their own cards and claims.
            if len(invited) == 1 and not (moved or builder or change.get('job') or change.get('unasked')
                                         or change.get('publishing') or self._round_publishing()):
                self._offer_followup_batch(invited[0], results, text, user_id)
            return
        if moved and (not readonly or not results[moved]['switch'].get('what')):
            self._offer_switch(moved, results[moved]['switch'], text, user_id, results[moved].get('build'))
        elif readonly:
            return
        elif not change.get('job') and self._offer_chat_plan(
                results, invited if change.get('team') is not None else eligible,
                text, user_id, team=change.get('team')):
            pass
        elif not builder:
            asked = next((m for m in eligible if m in change.get('able', ()) and not self._full_round(m)
                          and not (change.get('at_tool') and self.starts_directly(m))
                          and results.get(m, {}).get('wants_build')), None)
            if asked:
                self._offer_build(asked, results[asked]['wants_build'], text, user_id, require_confirmation=discussion)

    def route_line(self, reason, invited, change, text='', project_action=None, mode=None):
        """The line under the user's message: who got it, why, and whether files may change."""
        hits = []
        if reason in ('named', 'called'):
            hits = [hit.group() for m, p in self.mentions.items() if m in invited and (hit := p.search(text))]
        else:
            patterns = {'everyone': modes.EVERYONE, 'plural': modes.PLURAL}
            if mode == 'free':
                patterns.update(rollcall=modes.FREE_ROLLCALL, summary=modes.FREE_SUMMARY)
            if reason in patterns and (hit := patterns[reason].search(text)):
                hits = [hit.group().strip()]
        basis = modes.REASONS.get(reason, reason) + (('：' + '、'.join(hits)) if hits else '')
        line = '计划发给：' + ('、'.join(self.label(m) for m in invited) or '无') + f'（规则：{basis}）'
        if project_action in ('chat', 'read', 'unclear'):
            line += {'chat': '｜只聊天', 'read': '｜只读项目', 'unclear': '｜只读项目，动手前确认'}[project_action]
        elif self.project() and not self.in_life():
            writable = [] if change.get('unasked') or change.get('discuss') else [m for m in invited if m == change['member'] or self._full_round(m)]
            line += ('｜' + '、'.join(self.label(m) for m in writable) + ' 可改文件（冲突时排队）' if writable else '｜只读')
        return line

    def dispatch_event(self, original, member, stage, status, detail=''):
        with self.net.lock:
            self.net.db.execute('INSERT INTO dispatch_events(original, at, member, stage, status, detail) VALUES(?,?,?,?,?,?)',
                                (original, time.strftime('%Y-%m-%d %H:%M:%S'), member, stage, status, detail))

    def dispatch_history(self, original, *, brief=False):
        with self.net.lock:
            rows = self.net.db.execute('SELECT at, member, stage, status, detail FROM dispatch_events WHERE original=? ORDER BY id',
                                       (original,)).fetchall()
        latest = {r['member']: r['status'] for r in rows if r['member']}
        if brief:
            replies = [self.label(m) for m, status in latest.items() if status in ('收到回复', '收到图片')]
            return '已回复：' + '、'.join(replies) if replies else '已分派：' + '、'.join(map(self.label, latest)) if latest else ''
        lines = [(f"{r['at']} {r['detail']}" if r['status'] == '计划' else
                  f"{r['at']} {self.label(r['member'])}（{r['stage']}）：{r['status']}") for r in rows]
        pending = [self.label(m) for m, status in latest.items() if status not in ('收到回复', '收到图片', '已按要求停止')]
        if pending:
            lines.append('计划与结果尚未对上或仍在进行：' + '、'.join(pending))
        return '；'.join(lines)

    def says_nothing(self, text):
        """Only names, @ and punctuation: nothing asked (user decision 2026-11-10: a picture pasted alone is not an order).
        The window's own filler for a message with no words counts as nothing too (found 2026-11-10 by review)."""
        text = text.replace(ALONE, '')
        for pattern in self.mentions.values():
            text = pattern.sub('', text)
        return not re.sub(r'[\W_]+', '', text)
