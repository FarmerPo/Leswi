"""Save-before-show companion replies and delivery recovery."""
import datetime
import threading
import time
from contextlib import contextmanager
from functools import partial

from . import attachments, chapters, companion, companion_appointments, companion_rhythm as rhythm, companion_user_profile, life_voice, original_profile, own
from .life_photos import LifeGone
from .textindex import index_text

TYPING_LABEL = '正在输入…'
# Held first replies were removed 12-04; a job an older version saved with one of these goes out on the next tick.
HELD_REASONS = ('busy', 'cold', 'sleep')


def voice_failure_text(voice):
    if voice and voice.get('state') == 'failed' and voice.get('reason'):
        return f"这条语音没发出，已保留文字。{voice['reason']}"
    return ''


def _delivery_due(job, now):
    return job['due'] <= now or (not job['shown'] and job.get('reason') in HELD_REASONS)


def _unreachable(db, member, local):
    """Her day's plan marks this moment busy or asleep: she does not reach out first (replies are never held)."""
    hm = f'{local:%H:%M}'
    # A later refresh may already have settled the plan. Use the interval at the requested time.
    return db.execute("SELECT 1 FROM day_plans WHERE member=? AND day=? AND start<=? AND end>? "
                      "AND status<>'cancelled' AND reachable=0 LIMIT 1",
                      (member, local.date().isoformat(), hm, hm)).fetchone() is not None


def _save_life_original(net, *args, writer=None, **options):
    """A failed flush must leave neither a visible index row nor an append for a later flush."""
    with net.lock:
        originals = net.originals
        previous, dirty = originals.open_segment, originals.dirty
        next_id = net.db.execute('SELECT COALESCE(MAX(id), 0) + 1 FROM originals').fetchone()[0]
        net.db.execute('SAVEPOINT life_original')
        try:
            oid = (writer or net.record)(*args, **options)
            net.db.execute('RELEASE life_original')
            return oid
        except BaseException:
            segment = originals.open_segment
            if originals.dirty and segment and segment[1] and segment[1][-1]['id'] == next_id:
                segment[1].pop()
                originals.dirty = dirty and segment is previous
            net.db.execute('ROLLBACK TO life_original')
            net.db.execute('RELEASE life_original')
            raise


class DeliveryMixin:
    def _record_voice(self, speaker, text, *, writer=None, **options):
        return life_voice.save(self.net, partial(_save_life_original, writer=writer), speaker, text, **options)

    def _relationship_member(self, member):
        return (self.in_life() and self.pulse.allows('enabled') and member in self.companions
                and self.space().get('life') in ('single', 'group'))

    def _paced_member(self, member):
        return self._relationship_member(member) and self.space().get('life') == 'single'

    def _stream_life_answer(self, member):
        # Life groups also wait for output hygiene; work and guest rounds keep streaming.
        return not (self.in_life() and member in self.companions)

    def life_user_said(self, now):
        if self.space().get('life') != 'single':
            return
        pending = self.interrupt_life_delivery()
        for member in self.space().get('members', ()):
            if self._paced_member(member):
                rhythm.update(self.pulse, self.space_id, member, now, user=True)
        return pending

    def _merge_life_messages(self, member, lane, text):
        if not self._paced_member(member) or self.pulse.allows('instant_reply'):
            return text
        started = time.monotonic()
        deadline = started + rhythm.BURST_LIMIT
        cutoff = started + rhythm.QUIET_SECONDS
        rows = [text]
        while not self._cancel(member).is_set():
            with self.busy_lock:
                waiting = self.lane_waiting(member)
                while waiting and waiting[0]['lane'] == lane and not waiting[0].get('has_files') and not waiting[0]['images']:
                    at = waiting[0].get('received', started)
                    if at > min(cutoff, deadline):
                        break
                    rows.append(waiting.pop(0)['text'])
                    cutoff = max(cutoff, at + rhythm.QUIET_SECONDS)
                if waiting or self.pulse.allows('instant_reply'):
                    break
            remaining = min(cutoff, deadline) - time.monotonic()
            if remaining <= 0 or self._cancel(member).wait(min(remaining, .15)):
                break
        earlier = (self._task_entry(member) or {}).get('life_waiting')
        if earlier and (unanswered := self.net.care_original_text(earlier['user'])):
            rows.insert(0, unanswered)
        return '\n'.join(rows)

    def life_relationship(self, member):
        space = self.spaces.single_of(member) if self.spaces else None
        return rhythm.profile(self.pulse, space['id'], member) if space else ''

    def _relationship_review(self, net, member):
        with self.pulse.lock:
            return rhythm.state(self.pulse, net.own_space, member).get('review', '')

    def _finish_relationship_review(self, net, member, stage):
        if stage:
            with self.pulse.lock:
                data = rhythm.state(self.pulse, net.own_space, member)
                if data.get('review') == stage:
                    del data['review']
                    self.pulse._save()

    def _relationship_context(self, net, space, member, relation, private, peer, ping):
        resuming, resume = False, ''
        if (space.get('life') == 'single' and space.get('members') == [member]
                and peer is None and not (ping or '').startswith('[你在串门]')):
            resuming, resume = original_profile.resume_context(own.of(net), member)
        opening = f'[关系设置] 用户选择了「{relation}」，把它当作相处的起点。' if relation and not resuming else ''
        if not private or peer is not None:
            return '\n'.join(filter(None, (resume, opening)))
        with self.pulse.lock:
            data = rhythm.state(self.pulse, space['id'], member)
            cold = data.get('sulk', {})
            context = '' if resuming else f'[相处阶段] {rhythm.stage(data["score"])}。'
            if space.get('life') == 'single' and cold and cold['replies'] < 3 and self.pulse.allows('self_life'):
                context += '你有点不高兴，请冷淡简短地回一条。' + ('你上次不舒服的原因：' + cold['reason'] if cold['reason'] else '')
            if not ping and data.get('unseen_tail'):
                context += '\n你上一条后面几句用户没看到。'
            return '\n'.join(filter(None, (resume, opening, context, rhythm.FEEDBACK_HOW if not ping else '')))

    def _publish_life_round(self, member, raw, writer, outcome, publish):
        raw, feedback = rhythm.parse_feedback(raw) if self._relationship_member(member) else (raw, ('', ''))
        record = writer
        if self.in_life() and member in self.companions:
            raw, appointments = companion_appointments.take(raw)
            context = getattr(outcome.get('companion_prompt'), 'appointment_context', None)
            if appointments and context:
                user, due, awaiting = context
                net = self.net

                def record(speaker, text, **options):
                    plan = options.get('life_delivery')
                    full = '\n'.join(plan['parts']) if plan else text
                    mentions = companion_appointments.references(appointments, '提及', due, full)
                    if mentions and plan and plan['shown'] < len(plan['parts']):
                        plan['appointment_mentions'] = mentions
                    oid = writer(speaker, text, **options)
                    companion_appointments.keep_user_turn(net, member, options.get('lane', ''), user, appointments, awaiting)
                    if mentions:
                        companion_appointments.mention(net, mentions, oid, time.time(), text)
                    return oid

            raw = rhythm.clean_reply(raw)
        return publish(dict(outcome, reply=raw, companion_record=record, life_feedback=feedback))

    def _record_round_answer(self, member, record, writer, user_id, feedback, *, questions=None, mood_offer=None,
                             mood_prompt=None, voice_requested=False, voice_blocked=False, sticker_count=None, **options):
        # sticker_count: '' or her sticker when this reply moves the sticker gap; counted once, when first seen
        if mood_prompt is not None:
            mood_offer = getattr(mood_prompt, 'mood_offer', None)
        if questions and self.space().get('life') != 'single':
            options['question_card'] = {'questions': questions, 'after': user_id}
        audio, engine, problem = None, None, ''
        voice = None
        if voice_requested and life_voice.role(self) == member:
            voice = {'source': voice_requested if isinstance(voice_requested, str) else 'marker'}
            stop = self._cancel(member)
            recording = (self._task_entry(member) or {}).get('voice_recording')

            def cancelled():
                return stop.is_set() or self.closed or bool(recording and recording.cancelled())

            if voice_blocked:
                problem = '这条回复里有需要显示的卡片或附件。'
            elif cancelled():
                problem = '语音回复已取消。'
            elif not life_voice.settings(self)['enabled']:
                problem = '当前聊天的语音回复已关闭。'
            elif not (engine := life_voice.speaker(self, member)):
                problem = '本地语音引擎或所选音色不可用。'
            else:
                try:
                    audio = engine.speak(record, cancelled, language=life_voice.language())
                    if not audio:
                        problem = ('回复太长，超过语音合成的长度限制。'
                                   if len(life_voice.speech_text(record)) > life_voice.MAX_TTS_CHARS
                                   else '本地引擎没有生成可用的音频。')
                except life_voice.VoiceError as exc:
                    problem = str(exc)
                except OSError:
                    problem = '本地语音组件没能读取音色或启动。'
                values = life_voice.tuning(self.net)
                if audio and values != life_voice.DEFAULT_TUNING and (ffmpeg := attachments.find_ffmpeg()):
                    try:
                        audio = life_voice.tune_audio(audio, values, cancelled, ffmpeg)
                    except (OSError, life_voice.VoiceError):
                        pass  # A tuning problem must not discard valid untuned audio.

        def save_answer(text, **record_options):
            if voice is None:
                return writer('ai', text, member=member, **record_options)
            reason = problem
            if audio and not cancelled():
                selection = life_voice.settings(self)
                if selection['enabled'] and selection['selection'] == engine.selection and life_voice.role(self) == member:
                    try:
                        return self._record_voice('ai', text, raw=audio, writer=writer, member=member,
                                                  voice_reply=dict(voice, state='sent'), **record_options)
                    except (OSError, life_voice.VoiceError):
                        reason = '语音已合成，但没能保存音频。'
                else:
                    reason = '合成期间语音设置发生了变化。'
            reason = reason or '语音回复已取消。'
            failed = dict(voice, state='failed', reason=reason)
            original = writer('ai', text, member=member, voice_reply=failed, **record_options)
            self.keep_notice(voice_failure_text(failed), 'voice_reply_failed', after=original, lane=record_options.get('lane', ''))
            return original

        if not self._paced_member(member) or not record.strip():
            original = save_answer(record, **options)
            if mood_offer is not None:
                companion.mark_mood_said(self.net, member, mood_offer)
            if sticker_count is not None:
                self.sticker_counted(member, sticker_count or None)
            if user_id and self._relationship_member(member) and self.space().get('life') == 'group':
                rhythm.update(self.pulse, self.space_id, member, time.time(), *feedback, user=True)
            return original
        now = time.time()
        with self.life_lock:
            self._end_life_delivery(self.net, self.space_id, now, interrupt=True)
            with self.pulse.lock:
                rhythm.update(self.pulse, self.space_id, member, now, *feedback)
                data = rhythm.state(self.pulse, self.space_id, member)
                instant = self.pulse.allows('instant_reply')
                if (cold := data.get('sulk')) and cold['replies'] < 3 and self.pulse.allows('self_life'):
                    cold['replies'] += 1  # The cold tone lasts three replies; the reply itself is never held back.
                pace, _ = rhythm.mood_style(companion.mood(self.net, member))
                first_delay = 0 if instant else rhythm.first_wait(pace)
                rows = [record] if audio else rhythm.parts(record, typo=self.pulse.allows('typing_typos'))
                shown = len(rows) if instant else int(first_delay == 0)
                due = now + (first_delay if not shown else rhythm.gap(rows[shown], data['score'], False, pace=pace)
                             if shown < len(rows) else 0)
                plan = {'parts': rows, 'shown': shown, 'due': due, 'user': user_id, 'score': data['score'], 'pace': pace}
                if not shown and mood_offer is not None:
                    plan['mood_offer'] = mood_offer
                if not shown and sticker_count is not None:
                    plan['sticker_count'] = sticker_count and sticker_count[0]  # its filename stays with the job: reopening still counts it
                if feedback[0] in ('闹别扭', '被哄好') and feedback[1]:
                    chapters.add_note(self.net, member, feedback[0] + '的原因', feedback[1], user_id)
            original = save_answer('\n'.join(rows[:shown]), life_delivery=plan, **options)
            if shown and mood_offer is not None:
                companion.mark_mood_said(self.net, member, mood_offer)
            if shown and sticker_count is not None:
                self.sticker_counted(member, sticker_count or None)
            self._mirror_delivery(self.net, self.space_id)
            with self.pulse.lock:
                data.pop('unseen_tail', None)
                self.pulse._save()
            return original

    def _mirror_delivery(self, net, space):
        job = net.life_delivery_job()
        with self.pulse.lock:
            data = self.pulse.chat(space)
            if job:
                if data.get('waiting_reply') != job:
                    data['waiting_reply'] = job
                    self.pulse._save()
            elif 'waiting_reply' in data:
                del data['waiting_reply']
                self.pulse._save()
        return job

    def _observe_round_answer(self, member, original, items, user_id):
        visible = self.net.care_original(original) if self._paced_member(member) else {}
        if visible is None or visible.get('life_delivery_state') == 'waiting':
            return
        self.caretaker.observe_reply(member, original, items, user_id)

    def _display_round_answer(self, data, *, has_questions=False):
        if has_questions and (original := self.net.care_original(data['id'])) and (card := original.get('question_card')):
            data['question_card'] = self.question_card_view(data['id'], original.get('lane', ''), card)
        if self._single_answer(self.space_id, data['member']):
            data['answer'] = True
        if not self._paced_member(data['member']):
            self.on_event('reply', data)
            return self._answer_unseen(self.space_id, data)
        visible = self.net.care_original(data['id'])
        if visible is None and self._paced_member(data['member']):
            job = self.net.life_delivery_job()
            if job and job['original'] == data['id']:
                self.on_event('life_delivery_status', self.life_delivery_status())
                return
        if visible and 'bubbles' in visible:
            data = dict(data, text=visible['text'], bubbles=visible['bubbles'])
        self.on_event('reply', data)
        self._answer_unseen(self.space_id, data)
        if visible and visible.get('life_delivery_state') == 'waiting':
            self.on_event('life_delivery_status', self.life_delivery_status())

    def _single_answer(self, space, member):
        """Her answer to the user in her single chat: the only reply that counts as unread when the user is elsewhere.
        A finished picture and a line synced from work keep their own notes; a group is not part of it (2026-12-08)."""
        try:
            return member in self.companions and self.spaces.get(space).get('life') == 'single'
        except (KeyError, AttributeError):
            return False

    def _answer_unseen(self, space, data):
        """The answer reached a single chat the user is not looking at (switched away mid-reply, 2026-12-08): one unread
        and the corner bubble per answer, like her own message. The window's 'X 回复了' note is not shown for it."""
        if not data.get('answer') or data.get('id') is None or not self.pulse.missed(data['id'], chat=space):
            return
        member = data['member']
        self.on_event('companion_ping', {'member': member, 'label': self.label(member), 'text': data.get('text') or '（发了个表情）',
                                         'sticker': False, 'life': space, 'unread': self.pulse.unread(space),
                                         'unread_all': self.pulse.unread()})

    def _round_answer_text(self, original, shown):
        if not self.in_life():
            return shown
        visible = self.net.care_original(original)
        if visible and 'bubbles' in visible:
            return visible['text']
        job = self.net.life_delivery_job()
        return '' if job and job['original'] == original else shown

    def life_delivery_status(self):
        if not self.in_life():
            return {}
        job = self.net.life_delivery_job()
        if not job:
            return {}
        return {'member': job['member'], 'text': TYPING_LABEL}

    def _end_life_delivery(self, net, space, now, *, interrupt=False, instant=False):
        """Advance one durable message, then project the latest visible prefix to the window."""
        job = net.life_delivery_job()
        if not job or (not interrupt and not instant and not _delivery_due(job, now)):
            return False
        oid, member, shown = job['original'], job['member'], job['shown']
        rows = job['parts']
        next_shown = shown if interrupt else len(rows) if instant else shown + 1
        state = 'interrupted' if interrupt else 'sent' if next_shown == len(rows) else 'waiting'
        due = now + rhythm.gap(rows[next_shown], job['score'], False, pace=job.get('pace', 1)) if state == 'waiting' else 0
        with net.lock:
            if not net.move_life_delivery(oid, next_shown, due, state):
                return False
            if next_shown != shown:
                net.db.execute('DELETE FROM original_index WHERE rowid=?', (oid,))
                net.db.execute('INSERT INTO original_index(rowid, words) VALUES(?,?)', (oid, index_text('\n'.join(rows[:next_shown]))))
                if not shown and (mood_offer := job.get('mood_offer')) is not None:
                    companion.mark_mood_said(net, member, mood_offer)
        if not shown and next_shown and (sticker := job.get('sticker_count')) is not None:
            self.sticker_counted(member, (sticker,) if sticker else None)  # her first line just showed; interrupted before it never counts
        if next_shown != shown and (mentions := job.get('appointment_mentions')):
            companion_appointments.mention(net, mentions, oid, now, '\n'.join(rows[:next_shown]))
        self._mirror_delivery(net, space)
        if interrupt and 0 < next_shown < len(rows):
            with self.pulse.lock:
                rhythm.state(self.pulse, space, member)['unseen_tail'] = oid
                self.pulse._save()
        answer = {'member': member, 'id': oid, 'text': '\n'.join(rows[:next_shown]), 'bubbles': rows[:next_shown],
                  'joint': None, 'gallery': [], 'answer': self._single_answer(space, member)}
        if net is self.net and self.space_id == space:
            if next_shown > shown:
                self.on_event('reply', answer)
            self.on_event('life_delivery_status', self.life_delivery_status())
            if next_shown and state != 'waiting':
                self.caretaker.observe_reply(member, oid, [], job['user'])
        if next_shown > shown:  # also when the room has moved on and her chat's net is only borrowed (Codex review)
            self._answer_unseen(space, answer)
        if next_shown or interrupt:
            waiting_photo = self.pulse.take_deferred_photo(space, oid)
            if waiting_photo and next_shown:
                photographer, photo, lane = waiting_photo
                self._photo_after_reply(photographer, photo, space, oid, lane)
        return True

    def interrupt_life_delivery(self):
        if self.in_life() and self.space().get('life') == 'single':
            with self.life_lock:
                instant = self.pulse.allows('instant_reply')
                job = self.net.life_delivery_job()
                self._end_life_delivery(self.net, self.space_id, time.time(), interrupt=not instant, instant=instant)
                if not instant and job and not job['shown']:
                    return job
        return None

    @contextmanager
    def _try_life_lock(self):
        held = self.life_lock.acquire(blocking=False)
        try:
            yield held
        finally:
            if held:
                self.life_lock.release()

    def restore_life_deliveries(self):
        """Recover a reply committed before the companion settings mirror reached disk."""
        if not self.spaces:
            return
        for chat in self.spaces.lives():
            if self.closed or chat.get('life') != 'single' or not (self.spaces.root / chat['folder'] / 'net.db').is_file():
                continue
            with self.life_lock:
                try:
                    self.spaces.get(chat['id'])
                except KeyError:
                    continue
                with self._life_net(chat['id']) as (net, _):
                    self._mirror_delivery(net, chat['id'])
        self.life_delivery_tick()

    def companion_tick(self, now=None, local_hour=None):
        """Called every few minutes by the window. Returns the reason she reached out, or None."""
        if self.closed or not self.companions or not self.spaces or not self.pulse.allows('enabled'):
            return None
        clock = time.time if now is None else lambda: now
        now = clock()
        local = datetime.datetime.fromtimestamp(now)
        if local_hour is not None:
            local = local.replace(hour=local_hour)
        hour, today = local.hour, local.date()
        if not self.pulse.ticking.acquire(blocking=False):
            return None
        try:
            room = self.life_room()
            if room and not room.busy and 7 <= hour < 23:
                if self.pulse.allows('diary'):
                    room.life_day_activity(now=local.timestamp())
                if self.pulse.allows('self_life'):
                    roster = room.space().get('members', ())
                    with own.store(self.root, True) as store:
                        free = [m for m in roster if not _unreachable(store.db, m, local)]
                    for member in free:
                        partner = room.companions.get(member)
                        if (partner and partner.base is not None and member in room.enabled
                                and not room._life_provider_busy(partner.persona.model_member)):
                            room._day_timeline(room.net, member, local)
            choices = []
            with self.life_lock, self.pulse.lock:
                proactive = self.pulse.allows('proactive')
                birthday_hour = 9 <= hour < (23 if self.pulse.reach()['quiet'] else 24)
                appointments = {}
                if proactive and (not self.pulse.reach()['quiet'] or birthday_hour):
                    with own.store(self.root, True) as store:
                        for row in companion_appointments.outgoing(store.db, now):
                            appointments.setdefault((row['space'], row['member']), []).append(row)
                for space in self.spaces.lives():
                    space_id, group = space['id'], space.get('life') == 'group'
                    members = [m for m in space.get('members', ()) if m in self.companions and m in self.enabled]
                    if not members:
                        continue
                    for birthday_member in members:
                        with own.store(self.root, True) as store:
                            birthday = companion_user_profile.register_birthday(
                                store.db, birthday_member, today, space=space_id, common=not group)
                        if (birthday == today and proactive and birthday_hour and self.companions[birthday_member].base is not None
                                and not self._life_provider_busy(self.companions[birthday_member].persona.model_member)):
                            choices.append((0, now, space_id, group, members, birthday_member, ('birthday', {})))
                    if not proactive:
                        continue
                    state = self.pulse.chat(space_id)
                    since = state.setdefault('since', now)
                    if not state.get('waiting_reply'):
                        available = [m for m in members if self.companions[m].base is not None
                                     and not self._life_provider_busy(self.companions[m].persona.model_member)]
                        if space.get('life') == 'single' and len(available) == 1 and space['members'] == available:
                            member = available[0]
                            for row in appointments.get((space_id, member), ()):
                                choices.append((1, row['send_at'], space_id, group, members, member, ('appointment', row)))
                        if self.pulse.allows('self_life'):
                            with own.store(self.root, True) as store:
                                available = [m for m in available if not _unreachable(store.db, m, local)]
                        member = self.pulse.whose_turn(available, chat=space_id)
                        if member is None or not (due := self.pulse.due(
                                now, hour, chat=space_id, group=group, member=member,
                                baseline=lambda: original_profile.member_habits(own.store(self.root, True), member).get('baseline'))):
                            continue
                        wait_since = state.get('turns', {}).get(member, since)
                        choices.append((2, wait_since, space_id, group, members, member, due))
            for _, _, space_id, group, members, member, (reason, detail) in sorted(choices, key=lambda c: c[:3]):
                with self.life_lock:
                    if not self.pulse.allows('proactive'):
                        return None
                    try:
                        self._life_folder(space_id)
                    except LifeGone:
                        continue
                    room = self.life_room(space_id)
                    if room and room.busy:
                        continue
                    if reason == 'appointment':
                        said = self.companion_say(member, '', reason, now, space_id=space_id, lane=detail['lane'],
                                                  appointment=detail, day_local=local)
                        if said is None:
                            continue
                        if not said:
                            with own.store(self.root, True) as store:
                                companion_appointments.failed(store.db, detail, clock())
                        return reason
                    segment = group and len(members) > 1 and room
                    revision = room.peer_revision if segment else None
                    self.pulse.turn(member, now, chat=space_id)
                    why = ('今天是用户的生日，按你和用户的相处方式，给用户一句生日祝福。'
                           if reason == 'birthday' else companion.REASONS[reason].format(**detail) + '。')
                    if group or reason in ('long', 'upset', 'late'):
                        why += self.pulse.facts(now, hour, chat=space_id)
                    said = self.companion_say(member, why, reason, now, space_id=space_id, day_local=local)
                    if said and segment:
                        with room.net.lock:
                            opener_id = room.net.db.execute(
                                "SELECT max(id) FROM originals WHERE session='proactive' AND member=?", (member,)).fetchone()[0]
                        def talk():
                            try:
                                room.companions_chat(members, (member, said, opener_id), space_id=space_id,
                                                     now=now, revision=revision, day_local=local)
                            except Exception as exc:
                                room.on_event('notice', {'text': f'群聊没有接着开口：{exc}'})
                        threading.Thread(target=talk, name='leswi-peer-chat', daemon=True).start()
                return reason
            return None
        finally:
            self.pulse.ticking.release()

    def life_delivery_tick(self, now=None, *, flush=False):
        if self.closed or not self.spaces:
            return []
        now = time.time() if now is None else now
        advanced = []
        instant = flush or self.pulse.allows('instant_reply') or not self.pulse.allows('enabled')
        with self._try_life_lock() as held:
            if not held:
                return []
            room = self.life_room()
            if room and room.in_life():
                if room._end_life_delivery(room.net, room.space_id, now, instant=instant):
                    advanced.append(room.space_id)
            with self.pulse.lock:
                due = [key for key, value in self.pulse.state['chats'].items() if 'waiting_reply' in value
                       and (instant or _delivery_due(value['waiting_reply'], now))]
            for space in due:
                if room and room.space_id == space:
                    continue
                try:
                    if self.spaces.get(space).get('life') != 'single':
                        continue
                    with self._life_net(space) as (net, owner):
                        if (owner or self)._end_life_delivery(net, space, now, instant=instant):
                            advanced.append(space)
                except (KeyError, FileNotFoundError):
                    self.pulse.forget(space)
        return advanced
