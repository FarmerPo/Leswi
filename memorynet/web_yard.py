"""Yard HTTP endpoints and the home window, moved intact out of web.py."""
import json
import mimetypes
import pathlib
import time
import urllib.parse
from . import home, homedesk, homeuser, yard_bodies, yard_layout, yard_cache
STATIC = pathlib.Path(__file__).parent / 'webui'
_SENSES = {'看见': {'saw': True}, '听见': {'heard': True}, '感觉到': {'felt': True},
           '听清': {'heard': True, 'clear': True}}


STATIC = pathlib.Path(__file__).with_name('webui')
# What the page says the user did to her (user 2026-11-14): kind -> what -> (what was done, after who did it; how it left
# her, homeuser.STATES). touched and stared wake her; released joins the line; approached (she turned to him) is only kept.
USER_DID = {
    'touched': {'head': ('摸了摸{}的头', None), 'face': ('摸了摸{}的脸', None), 'hand': ('牵起了{}的手', 'hand'),
                'carry': ('把{}抱了起来', 'carry'), 'back': ('从后面搂住了{}', 'back')},
    'released': {'hand': ('松开了{}的手', 'free'), 'carry': ('把{}放了下来', 'down'), 'back': ('松开了{}', 'free')},
    'stared': {'': ('在近处看了{}一会儿', None)},
    'approached': {'': ('走到{}跟前，{}转了过来', None)},
}
DAY_CHANGES = {'daybreak': '天亮了，院子亮了起来。', 'nightfall': '天黑了，院子暗了下来。'}


def yard_root():
    """The folder the home's yard/ is read from. User decision 2026-11-07: on the developer's computer the home opens
    the yard in Leswi's source, so a change the members make there is seen on the next click, without a publish."""
    from .watch import dev_source
    source = dev_source()
    webui = source / 'memorynet' / 'webui' if source else None
    return webui if webui and (webui / 'yard' / 'dyn.html').is_file() else STATIC


def _yard_perceivers(given, members, actor, kind):
    """Who perceived a yard event, checked: {member: yard_sense view}, or the short {member: 看见|听见|听清|感觉到}.
    Kept per member: saw/heard/felt, who she knows it was (the actor, or None: she does not know), byVoice (a voice she
    knows named him, 11-07), toMe, fromBehind, unseen, and clear (heard the words themselves, within 3 m: user 11-07)
    only when she heard it and the event is a voice -- a footstep is never heard clearly. Anything else is not kept;
    an unknown member or name refuses."""
    if given is None:
        return {}
    if not isinstance(given, dict):
        raise ValueError('院子里谁看见谁听见看不懂。')
    kept = {}
    for member, view in given.items():
        if member not in members or member == actor:
            raise KeyError('没有这个成员。')
        if isinstance(view, str) and view in _SENSES:
            view = dict(_SENSES[view])
        if not isinstance(view, dict):
            raise ValueError('院子里谁看见谁听见看不懂。')
        one = {k: view.get(k) is True for k in ('saw', 'heard', 'felt')}
        if not any(one.values()):
            continue  # perceived nothing: not one of those who perceived it
        if view.get('who') not in (None, actor):
            raise ValueError('院子里谁看见谁听见看不懂。')
        one['who'] = view.get('who')
        one.update({k: True for k in ('byVoice', 'toMe', 'fromBehind', 'unseen') if view.get(k) is True})
        if view.get('clear') is True and one['heard'] and kind in ('say', 'addressed'):
            one['clear'] = True
        kept[member] = one
    return kept


def _sensed(view, voice=False):
    """A kept view (_yard_perceivers) in the one word homenet.Home.happened words it by. For a voice, hearing comes
    before seeing: seeing someone talk does not give the words, only 听清 does (user 11-10)."""
    if view.get('clear'):
        return '听清'
    if voice and view.get('heard'):
        return '听见'
    return '看见' if view.get('saw') else '听见' if view.get('heard') else '感觉到'


def home_request(path):
    """What the home window asks. Leswi lives as long as the chat window: the home's polls must neither keep it open
    after the chat closed nor stand in for the chat's pings (2026-10-28: a window's heartbeat closed Leswi by itself)."""
    return path.startswith('/api/yard/') or path == '/api/home'



class YardApp:
    def home(self):
        """The yard's things and who sits where, for drawing. Read only: the page shows the yard, it does not act in it
        (actions belong to the members; the events with who saw and heard stay out of the page and out of memory)."""
        with self.home_lock:
            if self._home is None:
                self._home = home.Home(self.home_data_dir() / 'home.sqlite')
            return self._home.state()

    def yard_roster(self):
        """Who is in the yard and in which body, from the member -> body table (yard_bodies), for the page the home
        opens. Each user's members differ, so the page has no list of its own (user 2026-11-07)."""
        members = dict(self.chat.work_members, **self.chat.companions)
        return {'members': yard_bodies.roster(self.home_data_dir(), self.yard_root / 'yard', list(members), self.chat.label)}

    def yard_engine(self):
        """One home backend across rooms, connected to each member's own decision rounds."""
        from . import homenet, homecall

        def wake(member, reason, gen=0, *, space=None):
            engine = self._homenet
            if engine.own_root is None:
                for room in (self.view, self.view.sibling):
                    if room and member in room.members:
                        homenet.call_wake(room.home_wake, member, reason, gen)
                        return
                return
            space = engine.space_of(member) if space is None else space
            if space not in engine.work_spaces():
                return
            if room := self.open_room(space):
                homenet.call_wake(room.home_wake, member, reason, gen, space)
                return
            # Opening a background room takes the space lock; do it after the caller releases the home lock.
            def open_and_wake():
                with self.space_lock:
                    if space not in engine.work_spaces() or engine is not self._homenet:
                        return
                    source = self.chat
                    room = self.open_room(space) or self._open_new_room(source, space)
                    room.home_backend, room.home_actions = engine, source.home_actions
                    homenet.call_wake(room.home_wake, member, reason, gen, space)
            import threading
            threading.Thread(target=open_and_wake, name='leswi-home-room', daemon=True).start()

        with self.home_lock:
            if self._homenet is None:
                spaces = self.chat.spaces  # her page and notes, chapters and bookmarks: the work ones' (user 2026-11-10)
                self._homenet = homenet.Home(self.home_data_dir() / 'home', own_root=spaces.root if spaces else None,
                                             models=self.chat.models, writer=self.chat._online_writer)
            self._homenet.work_spaces = lambda: tuple(s['id'] for s in self.chat.spaces.work()) if self.chat.spaces else ()
            self._homenet.label = lambda who: '用户' if who == 'user' else self.chat.label(who)
            self._homenet.wake = wake
            self._homenet.on_brake = lambda data: self.hub.put('home_brake', data)
            self._homenet.on_told = self._yard_told  # (who answered the user's invitation, who came: shown in the yard)
            # (held, she can get down herself: dyn.html plays it and sets her down -- user 2026-11-14)
            library = self.yard_root / 'yard' / 'motions_lib.js'
            version = (library, library.stat().st_mtime_ns)
            if getattr(self, '_yard_library', None) != version:
                self._yard_actions = list(dict.fromkeys(homecall.actions(library) + [homeuser.GET_DOWN]))
                self._yard_library = version
            for room in (self.view, self.view.sibling):
                if room:
                    room.home_backend, room.home_actions = self._homenet, self._yard_actions
            return self._homenet

    def yard_command(self, action, body):
        """POST session {previous?, destroyed?, stopped?} -> {page, timeout}; poll {page} -> {commands, cancel, desk};
        desk: [{member, since}] who is at her desk for the work group (homedesk.go), seated there by the page.
        result {page,id,status,text?,perceivers?}; cancelled {page,id}; disconnect {page, destroyed?, results?}.
        Commands carry id/member/status/deadline plus go, move/to/turn or act/target. Poll about once a second.
        Result status is arrived (go), done (move/act), failed or interrupted; step never wakes anyone.
        The three ways a page goes away are kept apart (WAKE_TERMS 4.3): a page that is unloading says destroyed (its
        last results first), and a reloaded page names the page it replaced as destroyed -- its work is interrupted;
        a plain disconnect, or a new session naming nothing, leaves the old work's result unknown; a command past its
        deadline is settled unknown by the backend itself. stopped names pages whose session this tab lost and whose
        work it then stopped: their results stay unknown, but they no longer hold a member up. cancel lists commands to stop; the page stops them, then
        answers cancelled for each. Results held while the page was unsteady are released at its next good poll.
        The page must deduplicate execution by id and abandon its old work when its session is invalidated.
        """
        if not isinstance(body, dict):
            raise ValueError('院子指令参数必须是 JSON 对象。')
        engine = self.yard_engine()
        if action == 'automation':
            return engine.automation()
        if action in ('pause', 'resume'):
            state = engine.pause(action == 'pause')
            self.hub.put('home_automation', state)
            return state
        if action == 'session':
            previous = body.get('previous')
            if previous is not None and (not isinstance(previous, str) or not previous):
                raise ValueError('上一个院子页面连接编号无效。')
            stopped = body.get('stopped', [])  # left out: none; given, it must be a list (false, 0, '', {} or null are refused)
            if (not isinstance(stopped, list) or len(stopped) > 20
                    or not all(isinstance(p, str) and p for p in stopped)):
                raise ValueError('已停下的院子页面连接编号无效。')
            with self.home_lock:
                self.yard_said = []  # (said while no home was open: kept in her net, not popped over her head later)
            members = dict(self.chat.work_members, **self.chat.companions)
            arriving = [p['member'] for p in self.yard_roster()['members'] if p.get('member') in members]
            if not previous:
                engine.enter_space = self.view.space_id if self.view.space_id in engine.work_spaces() else ''
            return {'page': engine.open_page(previous, body.get('destroyed') is True, stopped, arriving=arriving),
                    'timeout': engine.command_timeout, 'bodies': engine.bodies()}
        page = body.get('page')
        if not isinstance(page, str) or not page:
            raise ValueError('缺少院子页面连接编号。')
        if action == 'poll':
            # One outstanding request per page. Keep the heartbeat, but let speech and the next
            # step return immediately. Never wait under a lock needed by the answering member.
            waited = body.get('wait') is True and page == engine.page
            if waited:
                engine.keep_bodies(page, body.get('bodies'))
                engine.keep_scene(page, body.get('scene'))
                engine.output_ready.wait(1)
            with engine.lock:
                if page == engine.page:
                    engine.output_ready.clear()
                commands, cancel = engine.poll_commands(page), engine.poll_cancellations(page)
                if not waited:
                    engine.keep_bodies(page, body.get('bodies'))
                    engine.keep_scene(page, body.get('scene'))
                homeuser.welcome(engine, page)  # (a coming home: each one wakes once, now that the yard has said where she is)
                # The time she set is up (a wait, or the minutes she said she would stay): only while the home is open
                # and polling, so a closed home rings for nobody (user 2026-11-10).
                due = set(engine.due())
                if engine.own_root is not None and page == engine.page:
                    due.update(row[0] for row in engine.ledger.execute(
                        "SELECT DISTINCT member_id FROM wake_events WHERE status='pending' AND auto_ready=1 AND space<>''"))
                for member in sorted(due):
                    engine.dispatch_wakes(member)
                # Results held while a page was unsteady, whichever page they were on: a page answering again is the
                # steadiness looked for (no guessed window), and each result is told once (homenet dedupes by command).
                held = engine.ledger.execute("SELECT DISTINCT c.page FROM wake_events w JOIN commands c "
                                             "ON c.id=json_extract(w.source,'$.command_id') WHERE w.route_id='body' "
                                             "AND w.status='pending' AND w.auto_ready=0 AND c.page IS NOT NULL").fetchall()
                for (old,) in held:
                    engine.release_page_wakes(old)
                current = page == engine.page
                desk = homedesk.listed(engine) if current else []  # (at her desk for the work group: the page seats her)
            with self.home_lock:
                said, self.yard_said = (self.yard_said, []) if current else ([], self.yard_said)
                told = self.__dict__.pop('yard_told_list', []) if current else []
            return {'commands': commands, 'cancel': cancel, 'said': said, 'told': told, 'desk': desk, 'waited': waited}
        if action == 'cancelled':
            command = body.get('id')
            if not isinstance(command, str) or not command:
                raise ValueError('缺少指令编号。')
            return engine.confirm_cancel(page, command)
        if action == 'disconnect':
            destroyed = body.get('destroyed') is True
            if destroyed:  # the page's last words before it goes: what it finished counts, not "interrupted"
                with engine.lock:
                    # where each one stood as the window closed, not the last poll's (homenet keep_bodies)
                    engine.keep_bodies(page, body.get('bodies'))
                    for sent in body.get('results') or []:
                        try:  # (closing: kept for her next waking, never a waking now, homenet command_result)
                            self._yard_result(engine, page, sent, closing=True)
                        except (ValueError, TypeError, AttributeError):
                            pass
                    engine.close_page(page, destroyed)
                return {'ok': True}
            engine.close_page(page, destroyed)
            return {'ok': True}
        if action == 'result':
            return self._yard_result(engine, page, body)
        raise ValueError('没有这个院子指令接口。')

    def _yard_told(self, text):
        """What doing something together tells the user (homegather.tell): given to the open home's next poll, the
        newest 20 kept."""
        with self.home_lock:
            self.yard_told_list = (self.__dict__.get('yard_told_list', []) + [str(text)[:300]])[-20:]
            self._homenet.output_ready.set()

    def _yard_result(self, engine, page, body, closing=False):
        command, status = body.get('id'), body.get('status')
        if not isinstance(command, str) or not isinstance(status, str):
            raise ValueError('缺少指令编号或回报状态。')
        with engine.lock:
            row = engine.ledger.execute('SELECT member FROM commands WHERE id=?', (command,)).fetchone()
            if not row:
                raise ValueError('没有这个指令编号。')
            members = dict(self.chat.work_members, **self.chat.companions)
            views = _yard_perceivers(body.get('perceivers'), members, row[0], 'act')
            perceivers = {m: '看见' if v['saw'] else '听见' if v['heard'] else '感觉到' for m, v in views.items()}
            return engine.command_result(page, command, status, body.get('text'), perceivers, closing=closing)

    def yard_happened(self, body):
        """User speech without a named recipient reaches every present member's own decision round.
        POST {kind: 'camera', what: 'countdown', seconds: 3} is a fixed world event, never user speech.
        Addressed speech keeps individual perceptions. Camera events respect focus; pausing still stops rounds.
        {kind: touched|released, what, target}, {kind: stared|knock|approached, target}: USER_DID, homeuser.user_did.
        {kind: invite, text, members}: the user's invitation (homegather.invite); answers come back with polls (told)."""
        from . import homegather, homenet
        members = dict(self.chat.work_members, **self.chat.companions)
        kind, text = body.get('kind'), str(body.get('text') or '').strip()[:300]
        target, what = str(body.get('target') or ''), body.get('what')
        if kind == 'invite':
            # The user's own invitation (the talk box ticked as one, 11-14): her words as she wrote them are what and
            # where; whom, she ticked. Each one decides herself (homegather).
            invited = body.get('members')
            if not text or not isinstance(invited, list) or not invited or not all(m in members for m in invited):
                raise ValueError('邀请须写明说的话和邀请谁。')
            engine = self.yard_engine()
            with engine.lock:
                engine.user_said()
                done, missing = homegather.invite(engine, 'user', invited, text)
            return {'ok': True, 'invited': done, 'missing': missing}
        if kind not in ('say', 'addressed', 'knock', 'camera', 'weather') + tuple(USER_DID) or (kind in ('say', 'addressed') and not text):
            raise ValueError('院子里的这件事看不懂。')
        if kind in USER_DID and (not isinstance(what or '', str) or (what or '') not in USER_DID[kind]):
            raise ValueError('院子里的这件事看不懂。')
        if kind == 'camera' and (what, body.get('seconds')) != ('countdown', 3):
            raise ValueError('相机事件须为三秒倒数。')
        if kind == 'weather' and (not isinstance(what, str) or what not in DAY_CHANGES):
            raise ValueError('时辰事件须为天亮或天黑。')
        if kind not in ('say', 'camera', 'weather') and target not in members:
            raise KeyError('没有这个成员。')
        place = body.get('place')
        place = [float(v) for v in place][:2] if isinstance(place, list) else None
        who = 'world' if kind in ('camera', 'weather') else 'user'
        perceivers = {} if kind == 'camera' else _yard_perceivers(body.get('perceivers'), members, who, kind)
        engine = self.yard_engine()  # (the one with the wakings wired: a Home made here alone woke nobody)
        if kind == 'weather':
            with engine.lock:
                # One world change per minute even across page reloads or duplicate requests.
                recent = getattr(engine, '_yard_day_changes', {})
                now = time.monotonic()
                if now - recent.get(what, float('-inf')) < 60:
                    return {'ok': True, 'duplicate': True}
                recent[what] = now
                engine._yard_day_changes = recent
                woken = engine.happened('weather', 'world', DAY_CHANGES[what], place=place,
                                        perceivers={m: _sensed(v) for m, v in perceivers.items()}, perceived=perceivers)
                for member in woken:
                    homenet.call_wake(engine.wake, member, DAY_CHANGES[what], 0)
            return {'ok': True}
        if kind in USER_DID or kind == 'knock':
            # What the user did to her: each wakes her once, and what follows while she is woken joins it (user 11-14).
            # Coming up to her (she turns round) is only kept for her next waking.
            name = engine.label(target)
            did, state = USER_DID[kind][what or ''] if kind in USER_DID else ('敲了敲{}的房门', None)
            did = did.format(name, name)
            sensed = {m: _sensed(v) for m, v in perceivers.items()}
            if kind == 'approached':
                engine.happened(kind, 'user', engine.label('user') + did, target=target, place=place, perceivers=sensed,
                                perceived=perceivers)
                return {'ok': True}
            return {'ok': True, 'woken': homeuser.user_did(engine, kind, target, did, sensed, perceivers, place, state)}
        audience = set()
        if kind in ('say', 'camera'):
            with engine.lock:
                present = []
                if engine.page:
                    present = engine.scene.get('people', []) if engine.scene is not None else self.yard_roster()['members']
                audience = {p['member'] for p in present if p.get('member') in members}
        if kind == 'camera':
            perceivers = {member: {'heard': True, 'who': 'world'} for member in audience}
        label = engine.label
        what = f'用户对{label(target)}说：{text}' if kind == 'addressed' else f'用户说：{text}'
        if kind == 'camera':
            what = '相机开始倒数：3、2、1，即将拍照'
        if kind in ('say', 'addressed'):
            engine.user_said()
        woken = engine.happened(kind, who, what, target=target if kind == 'addressed' else '', place=place,
                                perceivers={m: _sensed(v, True) for m, v in perceivers.items()},
                                perceived=perceivers, audience=audience)
        for member in woken:
            homenet.call_wake(engine.wake, member, '相机开始倒数' if kind == 'camera' else homeuser.SPEECH, 0)
        return {'ok': True}


def get(handler, app, url, query):
    if url.path == '/api/home':
        handler._send(200, app.home())
        return True
    if url.path == '/api/yard/cache-key':
        handler._send(200, yard_cache.identity(app.yard_root / 'yard', yard_layout.read(app.home_data_dir())))
        return True
    if url.path == '/api/yard/cache':
        current = yard_cache.identity(app.yard_root / 'yard', yard_layout.read(app.home_data_dir()))
        source = (query.get('source') or [''])[0]
        cached = yard_cache.read(app.home_data_dir(), source) if source == current['source'] else None
        handler._send(200 if cached is not None else 404, cached or b'', 'application/octet-stream')
        return True
    if url.path == '/api/yard/layout':
        handler._send(200, yard_layout.read(app.home_data_dir()))
        return True
    if url.path == '/api/yard/photos':
        handler._send(200, yard_layout.photos(app.home_data_dir()))
        return True
    if url.path.startswith('/api/yard/photos/'):
        parts = url.path.removeprefix('/api/yard/photos/').split('/')
        if len(parts) != 2:
            raise ValueError('照片地址不正确。')
        data, kind = yard_layout.photo_media(app.home_data_dir(), *parts)
        handler._send(200, data, kind)
        return True
    if url.path == '/api/yard/roster':
        handler._send(200, app.yard_roster())
        return True
    if url.path == '/api/yard/automation':
        handler._send(200, app.yard_engine().automation())
        return True
    if url.path == '/api/yard/watch':
        # The separate home window watches both open rooms, even when the chat is looking at only one.
        with app.space_lock:
            reports = [watch(room) for room in sorted(app.rooms(), key=lambda room: room.in_life())]
        members = {}
        rank = {'空闲': 0, '排队': 1}
        for report in reports:
            for row in report['members']:
                old = members.get(row['member'])
                if old is None or rank.get(row['state'], 2) > rank.get(old['state'], 2):
                    members[row['member']] = row
        handler._send(200, {**reports[0], 'members': list(members.values())})
        return True
    return False


def _last_home_rounds(home):
    """{member: her latest finished home round} from the home's timing log (homenet.note_timing), read from its tail."""
    path = home.folder / 'timing.jsonl'
    try:
        with path.open('rb') as file:
            file.seek(max(0, path.stat().st_size - 65536))
            lines = file.read().decode('utf-8', 'replace').splitlines()
    except OSError:
        return {}
    last = {}
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        # (the log also holds one-line {command, member, taken} receipts: only a whole round has its start, 'at')
        if isinstance(row, dict) and row.get('member') and 'at' in row and row['member'] not in last:
            last[row['member']] = row
    return last


def watch(chat):
    """The home window's text monitor (user 2026-11-16: "让我实时看到成员在做什么 思考了多久，不然我不知道是否连接上了").
    Only what the software itself records -- the busy entry, the home queue, the execution record, the home's timing
    log -- never anything read from her words."""
    now = time.time()
    home = chat.home_backend
    cards = {c['member']: c for c in chat.progress_state().get('members', [])}
    last = _last_home_rounds(home) if home is not None else {}
    rows = []
    for member in chat.members:
        with chat.busy_lock:
            held = chat.busy.get(member)
            entry = dict(held) if isinstance(held, dict) else {'task': str(held)} if held else {}
            waiting = chat.home_queues[member].unfinished_tasks if member in chat.home_queues else 0
        row = {'member': member, 'label': chat.label(member), 'state': '空闲', 'seconds': None, 'doing': '',
               'thinking': None, 'queued': max(0, waiting - (1 if entry.get('home') else 0)),
               'at_desk': bool(home is not None and homedesk.at(home, member))}
        if entry.get('home'):
            clock = entry.get('clock') or {}
            row.update(state='在家专心' if entry.get('task') == '在家专心' else '在家想事',
                       seconds=round(now - entry.get('started', now)), doing=str(clock.get('reason') or ''),
                       calls=len(clock.get('calls') or []))
        elif entry:
            e = (cards.get(member) or {}).get('execution') or {}
            pulse = e.get('pulse') or {}
            row.update(state='在桌前干活' if row['at_desk'] else '在干活', seconds=e.get('seconds'),
                       doing=e.get('activity') or entry.get('task') or '', title=e.get('title') or '',
                       thinking=pulse.get('seconds') if pulse.get('kind') in ('think', 'model') else None,
                       quiet=e.get('inactive_seconds'))
        elif row['queued']:
            row['state'] = '排队'
        done = last.get(member)
        if done:
            row['last_home'] = {'ago': round(now - done.get('at', now) - (done.get('end') or 0)),
                                'seconds': done.get('end'), 'calls': len(done.get('calls') or []),
                                'reason': str(done.get('reason') or ''), 'error': done.get('error')}
        rows.append(row)
    return {'now': now, 'home_open': bool(home is not None and home.is_open()),
            'paused': bool(home is not None and home.automation()['paused']), 'members': rows}


def post(handler, app, url, query, raw):
    # Records include png/created and image/taken aliases; hang adds photos. Media URLs require the yard token.
    if url.path in ('/api/yard/photos', '/api/yard/photos/hang'):
        save = yard_layout.save_photo if url.path == '/api/yard/photos' else yard_layout.hang_photo
        handler._send(200, save(app.home_data_dir(), raw))
        return True
    if url.path == '/api/yard/cache':
        current = yard_cache.identity(app.yard_root / 'yard', yard_layout.read(app.home_data_dir()))
        saved = yard_cache.save(app.home_data_dir(), current, (query.get('source') or [''])[0], (query.get('key') or [''])[0], raw)
        handler._send(200 if saved else 409, {'saved': saved})
        return True
    if url.path == '/api/yard/layout':
        handler._send(200, yard_layout.save(app.home_data_dir(), raw))
        return True
    if url.path == '/api/yard/layout/reset':
        handler._send(200, yard_layout.reset(app.home_data_dir(), raw))
        return True
    if url.path == '/api/yard/happened':
        handler._send(200, app.yard_happened(json.loads(raw.decode('utf-8') or '{}')))
        return True
    if url.path in ('/api/yard/session', '/api/yard/poll', '/api/yard/result', '/api/yard/disconnect',
                    '/api/yard/cancelled', '/api/yard/automation', '/api/yard/pause', '/api/yard/resume'):
        handler._send(200, app.yard_command(url.path.rsplit('/', 1)[1], json.loads(raw.decode('utf-8') or '{}')))
        return True
    return False


def request_limit(path):
    if path == '/api/yard/photos':
        return yard_layout.PHOTO_MAX_BYTES
    layout_request = path.startswith('/api/yard/')
    return yard_cache.MAX_BYTES if path == '/api/yard/cache' else yard_layout.MAX_BYTES if layout_request else 40 * 1024 * 1024


def page(handler, app, name):
    base = app.yard_root
    file = (base / name).resolve()
    if (base / 'yard' if base is not STATIC else STATIC).resolve() not in file.parents or not file.is_file():
        return handler._send(404, {'error': '没有这个文件'})
    kind = mimetypes.guess_type(name)[0] or 'application/octet-stream'
    return handler._send(200, file.read_bytes(), kind + ('; charset=utf-8' if kind.startswith('text') or kind.endswith('javascript') else ''))
