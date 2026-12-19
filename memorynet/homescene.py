"""The home's scene of the one round loop (B2, moved out of groupchat.py; rounds._turns runs the calls).

What is the home's own and stays here (architecture plan, section 2):
  - her body handed to the yard ends the round; its ending (done, failed, stuck) wakes her again;
  - only home_say is said aloud; her other words are her thoughts, kept as hers;
  - a closed home runs nothing: a waking asked for meanwhile is kept and told at her next one;
  - what she keeps goes into her home net, handed in by name (never the room's work net).
A work round never gets the home tools or what the yard reported. Memory tools can read the other net without copying it.
"""
import json
import queue
import threading
import time

from . import chapters, elsewhere, homecall, homedesk, homefocus, homegather, homeuser, layers, memory_tools
from .accounting import Accounting
from .homenet import call_wake
from .model_choices import asked_effort
from .notes import split_notes
from .rounds import MORE

# A home round is one call (user 2026-11-10): it ends when the yard takes her instruction, or when nothing was answered
# on the spot. Asked again only after a refusal or home_find -- at most twice more, so three calls; reaching it stops that
# round with a reason shown, leaving every suspension as it was. At most two memory lookups add two calls (11-14).
HOME_TURNS = 3
# At her desk (user 2026-11-15): a work round over, she is home again only if no other one starts within this many
# seconds (a queued interjection or a catch-up starts right after the round frees her: no waking in between).
DESK_GRACE = 5
# Called to work while a home round of hers is still answering: how long the call waits for it to end (the round's
# answer is not run -- HomeScene.halted); past it, she is busy as before.
HOME_YIELD = 60
DESK_BACK = '工作群的活干完了，你回到了家里。'
# Sitting her down and bringing her home again take turns (GPT's review 11-15: a round starting while the last one's
# ending cleared her desk lost it). Outermost: taken before busy_lock or the home's lock, never under either of them
# (stop_round frees under busy_lock and reads the desk, so the two cannot simply be nested).
DESK_TURN = threading.RLock()


class HomeScene:
    """One waking, as the loop asks it: the prompt, the ledger, the checks before and after each call.
    net: her home net, where her thoughts and notes go. ledger: the net her calls are counted in."""
    def __init__(self, chat, member, reason, gen, epoch, live, net, ledger, prompt, clock, mark):
        self.chat, self.member, self.reason, self.gen, self.epoch = chat, member, reason, gen, epoch
        self.home, self.live, self.net, self.ledger = chat.home_backend, live, net, ledger
        self.text, self.clock, self.mark = prompt, clock, mark
        self.memory = chat._home_marks.memory
        self.limit, self.sent = max(HOME_TURNS, 1) + memory_tools.HOME_LOOKUPS, 0
        self.retries = 0

    @property
    def account(self):
        return Accounting(self.ledger, self.member, '在家')

    def halted(self):
        return (self.chat._cancel(self.member).is_set() or self.chat.call_stop.is_set()
                or homedesk.at(self.home, self.member))  # (called to her desk meanwhile: what she answered here is not run)

    def stopped(self, turn):
        if self.halted():
            return True
        if not self.home.allow_wake(self.member, self.gen, self.epoch) or not self.live():
            if not turn:
                self.home.defer(self.member, self.reason, self.gen)
            return True
        return False

    def prompt(self):
        return self.text

    def options(self):
        self.sent = self.mark()
        return {'tool_session': self.memory} if memory_tools.enabled(self.chat.members[self.member], self.chat) else {}

    def took(self, _reply):
        self.clock['calls'].append([self.sent, self.mark()])

    def failed(self):
        pass  # (her round's own except says it in the window)

    def answer(self, reply, turn):
        chat, member, marks = self.chat, self.member, self.chat._home_marks
        if self.halted():
            return None
        raw = chapters.take_identity(self.net, member, homecall.CALL.sub('', reply or '').strip())
        text, items, _problems = split_notes(raw)
        unread = homecall.unread(text) and not homecall.CALL.findall(reply or '')
        if text and not unread:
            # Not said aloud: her thought, kept as hers -- only home_say is heard and shown (user 2026-11-10)
            original = self.net.record('ai', homecall.THOUGHT + text, member=member)
            for item in items:
                if item.get('kind') == 'self':
                    chapters.add_note(self.net, member, item.get('title', ''), item.get('body', ''), original)
        if not self.home.allow_wake(member, self.gen, self.epoch) or not self.live():
            return None  # (closed while she answered: her words are kept, her calls are not run)
        marks.ask = False
        self.memory.begin_reply()
        before = self.memory.number
        started = time.time()
        results = chat._home_tools(member, reply)
        self.clock['tools'] = round(self.clock['tools'] + time.time() - started, 3)
        if not self.live():
            return None  # (closed while her calls ran: what the closing refused is not asked about again)
        if unread and not results:
            results, marks.ask = [homecall.UNREAD], True
            self.clock['rejected'].append({'raw': reply, 'result': homecall.UNREAD})
            self.clock['refusals'].append(homecall.UNREAD[:400])
        if marks.submitted:
            # The yard took it: her round ends here. Its ending (done, failed, stuck) wakes her again.
            self.clock['submitted'] = self.mark()
            return None
        if not marks.ask:
            return None  # nothing answered on the spot (she spoke, thought, or chose nothing)
        queried = self.memory.number > before and not any(str(r).startswith('错误') for r in results)
        if not queried:
            self.retries += 1
            if self.retries >= max(HOME_TURNS, 1):
                self.over()
                return None
        if turn + 1 < self.limit:
            self.clock['asked_again'] = turn + 1
        self.text += '\n\n' + reply + '\n\n工具结果：\n' + '\n'.join(results)
        return MORE

    def over(self):
        # A guard on asking again: one call and at most two more. It stops this round and says so in the user's
        # window; her suspensions are untouched.
        self.home.brake(self.member, '在家这一轮用工具停不下来（' + str(max(HOME_TURNS, 1)) + ' 次），已经停下这一轮；'
                                     '提交过的挂起和等待都没有动。', self.gen)


class HomeMixin:
    def home_tool(self, member, name, arguments):
        """Run only as the member selected by the engine, never as a member named in tool arguments."""
        result = self._home_tool(member, name, arguments)
        # Answered on the spot (a refusal, what a query found): she is asked again in the same round. What she said
        # aloud has nothing to wait for; what the yard took ends the round anyway (_home_round).
        if name not in homecall.SPOKEN or str(result).startswith('错误'):
            self._home_marks.ask = True
        return result

    def _home_tool(self, member, name, arguments):
        if name not in homecall.ADMITTED:
            return ('错误：没有这个命令：' + str(name) + '。在家能用的是 ' + '、'.join(homecall.ADMITTED) +
                    '；走路和做动作都写进 home_do 的 steps。')
        if self.home_backend is None or member not in self.members or member not in self.enabled:
            return '错误：这一轮没有连接到家。'
        if self._cancel(member).is_set() or self.call_stop.is_set():
            return '错误：这一轮已停止，没有提交院子指令。'
        if name in memory_tools.LOOKUPS:
            memory = getattr(self._home_marks, 'memory', None)
            if memory is None or memory.member != member:
                return '错误：这一轮没有翻记忆的权限。'
            return memory.run(name, arguments)
        if name in homecall.SUSPEND_TOOLS and getattr(self._home_marks, 'round', False) \
                and getattr(self._home_marks, 'submitted', False):
            # This home round has already sent her body out; a second one would ask the page to stop what she has
            # just asked for. She is woken when it ends and decides then (WAKE_TERMS 3.3: one suspension at a time).
            return '错误：这一轮已经交出去一件要等院子回报的事，这条没有再提交（也没有停下刚才那件）；等回报到了再定下一步。'
        home = self.home_backend  # (what she says is heard by who is near, as the open page last drew them -- 11-14)
        call = homecall.HomeRound(home, member, self.home_actions, perceivers=lambda: homegather.hearers(home, member),
                                  replace=bool(getattr(self._home_marks, 'round', False)))
        result = call.run(name, arguments)
        if getattr(call, 'suspended', False):
            self._home_marks.submitted = True
        if getattr(call, 'focused', False):
            self._home_marks.focused = True
        if call.out:
            self.on_event('yard_output', {'member': member, 'items': call.out})
        return result

    def _home_tools(self, member, reply):
        results = []
        for block in homecall.CALL.findall(reply or ''):
            if getattr(self._home_marks, 'round', False) and getattr(self._home_marks, 'submitted', False):
                break  # the yard took her instruction: what comes after it in the same answer is not run (11-10)
            clock = getattr(self._home_marks, 'clock', None)
            rejected = len(clock['rejected']) if clock is not None else 0
            try:
                call = json.loads(block)
                if not isinstance(call, dict):
                    raise ValueError()
                result = self.home_tool(member, call.get('name'), call.get('arguments'))
            except (ValueError, TypeError):
                result = '错误：家中工具参数不是 JSON 对象。'
                self._home_marks.ask = True  # written so it was not understood: an answer on the spot
            if str(result).startswith('错误'):
                if clock is not None:
                    if len(clock['rejected']) > rejected:
                        clock['rejected'][-1]['raw'] = block
                    else:
                        clock['rejected'].append({'raw': block, 'result': result})
                        clock['refusals'].append(str(result)[:400])
            results.append(result)
        return results

    def home_wake(self, member, reason, gen=0, epoch=None, stay=None, queued=None, *, space=None):
        """A terminal receipt wakes its issuer in her home net, without making it a work handover.
        stay: the time the home was open when this waking was asked for (Home.stay); a waking from before a closing
        does not run after the home is opened again (Codex's review 11-10)."""
        home = self.home_backend
        if home is None:
            return
        space = space if space is not None else self.space_id
        if homedesk.at(home, member):
            home.defer(member, reason, gen, space)  # (at her desk: kept, told when that work is over -- _desk_over)
            return
        epoch = home.automation()['epoch'] if epoch is None else epoch
        stay = getattr(home, 'stay', 0) if stay is None else stay
        if not home.allow_wake(member, gen, epoch) or not home.is_open() or stay != getattr(home, 'stay', 0):
            home.defer(member, reason, gen, space)  # (closed: nobody is woken; told at her next waking, user 2026-11-10)
            return
        with self.busy_lock:
            if member not in self.enabled or self.call_stop.is_set() or self._cancel(member).is_set():
                return
            queued = time.time() if queued is None else queued
            # Both lines are already pending. Only share a wake that has not yet been
            # taken by the worker, in the same space and opening. Never delay the first.
            if reason == homeuser.SPEECH:
                pending = self.home_queues[member]
                with pending.mutex:
                    if any((w['reason'], w['stay'], w['epoch'], w['gen'], w.get('space')) ==
                           (reason, stay, epoch, gen, space) for w in pending.queue):
                        return
            self.home_queues[member].put({'home': member, 'reason': reason, 'gen': gen, 'epoch': epoch, 'stay': stay,
                                          'queued': queued, 'space': space})
            self._home_worker_start(member)
        stopping = getattr(self, 'focus_stops', {}).get(member)
        if stopping is not None:
            # Focused: whatever reaches her here interrupts her at once (who may, is her own list: Home._may_wake);
            # her stretch keeps how far she got, then this waking runs (homefocus.run, user 2026-11-14). Signalled
            # after the queueing: a stretch registering its signal later still finds this waking queued (GPT 11-14).
            stopping.set()

    def _home_worker_start(self, member):
        with self.busy_lock:
            worker = self.home_workers.get(member)
            if self.call_stop.is_set() or worker is not None and worker.is_alive():
                return
            worker = threading.Thread(target=self._home_worker, args=(member,), daemon=True,
                                      name='leswi-home-' + member)
            self.home_workers[member] = worker
            worker.start()

    def _home_worker(self, member):
        while not self.call_stop.is_set():
            try:
                item = self.home_queues[member].get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self._home_round(member, item['reason'], item['gen'], item['epoch'], item['stay'],
                                 queued=item['queued'], wait=True, space=item.get('space'))
            except Exception as exc:
                self._call_stopped(member, '出错了', str(exc))
            finally:
                self.home_queues[member].task_done()
                self._home_recover(member, item.get('space'))

    # ----- called to the work group (user 2026-11-15): her desk, and home again ---------------------------------------
    def _home_to_desk(self, entries):
        """rounds._taken: a work round took these members. Each one's body goes to her desk, what she was doing at home
        stops (a stretch of focus half-way). Done off the caller's thread: _taken may hold busy_lock, and the home's lock
        is taken before busy_lock elsewhere (a waking dispatched under it)."""
        home = self.home_backend
        mine = {m: e for m, e in entries.items() if m in self.members}
        if home is None or not mine or self.in_life():
            return
        threading.Thread(target=self._desk_now, args=(home, mine), daemon=True, name='leswi-desk').start()

    def _desk_now(self, home, entries):
        """entries: {member: the busy registration sending her}. She sits down only while it still holds (GPT's review
        11-15: run after that round was freed, this left her at her desk for good). -> the members at their desk for it."""
        seated = []
        for member, entry in entries.items():
            try:
                with DESK_TURN:
                    with self.busy_lock:
                        if self.busy.get(member) is not entry:
                            continue
                    went = homedesk.go(home, member)
                    seated.append(member)
                    with self.busy_lock:
                        gone = self.busy.get(member) is not entry
                if gone:
                    self._desk_later(member)  # (freed meanwhile: its _home_recover may have looked before she sat)
                if not went:
                    continue
                homefocus.stop(home.net(member), member, '工作群叫去桌前干活')
            except Exception:  # (the work round goes on whatever the home does)
                continue
            stopping = getattr(self, 'focus_stops', {}).get(member)
            if stopping is not None:
                stopping.set()
        return seated

    def _home_yield(self, members, one=False, space=None):
        """A work call for members a home round or a stretch of focus holds (busy here): it stops, and the call waits for
        it to end, at most HOME_YIELD seconds; past that she is busy as before. one: the call needs only one of them.
        space: the call's own; written in another one, nothing at home is touched (GPT's review 11-15). Called outside
        busy_lock."""
        if self.home_backend is None or self.in_life():
            return
        with self.busy_lock:
            if space is not None and space != self.space_id:
                return
            held = {m: self.busy[m] for m in members if isinstance(self.busy.get(m), dict) and self.busy[m].get('home')}
        held = dict(list(held.items())[:1]) if one else held
        if not held:
            return
        self._desk_now(self.home_backend, held)
        deadline = time.monotonic() + HOME_YIELD
        with self.busy_lock:
            while not self.call_stop.is_set() and any((self.busy.get(m) or {}).get('home') for m in held):
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.draw_ready.wait(min(left, 0.5))

    def _desk_later(self, member):
        timer = threading.Timer(DESK_GRACE, self._desk_over, (member,))
        timer.daemon = True
        timer.start()

    def _desk_over(self, member):
        """No work round has her any more: she is home again -- the one line in her home net, then one waking with all
        that came meanwhile; closed, only the line (nobody is woken while the home is closed)."""
        home = self.home_backend
        if home is None or self.call_stop.is_set() or not homedesk.at(home, member):
            return
        with DESK_TURN:  # (a round taken meanwhile sits her down only after this, not before the clearing)
            with self.busy_lock:
                if member in self.busy:
                    return  # (another round has her: its own ending comes back here)
            if homedesk.back(home, member) is None:
                return
            with self.busy_lock:
                again = self.busy.get(member)
            work = again is not None and not (isinstance(again, dict) and again.get('home')) and not self.in_life()
            if work and self._desk_now(home, {member: again}):
                return  # (one took her between the check and the clearing: she stays for it; its ending brings her home)
        if home.is_open():
            call_wake(home.wake, member, DESK_BACK, 0)

    def _home_recover(self, member, space=None):
        if self.home_backend is None:
            return
        if homedesk.at(self.home_backend, member):
            self._desk_later(member)
        with self.busy_lock, self.home_queues[member].mutex:
            # unfinished_tasks also counts a waking taken by the worker but waiting for her work round to finish.
            quiet = member not in self.busy and self.home_queues[member].unfinished_tasks == 0
        if quiet:
            try:
                self.home_backend.recover_wakes(member, space)
            except Exception:  # a recovery must never take the finishing round down
                pass

    def _home_round(self, member, reason, gen=0, epoch=None, stay=None, queued=None, wait=False, *, space=None):
        home = self.home_backend
        if home is None:
            return
        space = self.space_id if space is None else space
        if home.own_root is not None and (space != self.space_id or space not in home.work_spaces()):
            return
        with home.round_space(member, space if home.own_root is not None else ''):
            return self._home_round_scoped(member, reason, gen, epoch, stay, queued, wait)

    def _home_round_scoped(self, member, reason, gen, epoch, stay, queued, wait):
        home = self.home_backend
        if home is None:
            return
        epoch = home.automation()['epoch'] if epoch is None else epoch
        stay = getattr(home, 'stay', 0) if stay is None else stay
        # The home is open, and is still the same opening this round began in (closed meanwhile: a pause, so nothing of
        # hers goes on -- no call, no asking again after a refusal the closing caused; user 2026-11-10, Codex 11-10).
        live = lambda: home.is_open() and getattr(home, 'stay', 0) == stay  # noqa: E731
        if homedesk.at(home, member) or not home.allow_wake(member, gen, epoch) or not live():
            home.defer(member, reason, gen)  # (queued before the home closed: not run now, told at her next waking)
            return
        with self.busy_lock:
            while wait and member in self.busy and not self.call_stop.is_set() and not self._cancel(member).is_set():
                self.draw_ready.wait(0.1)
            if self.home_backend is None or member not in self.enabled or self._cancel(member).is_set() or self.call_stop.is_set():
                return
            if member in self.busy:
                self.home_queues[member].put({'home': member, 'reason': reason, 'gen': gen, 'epoch': epoch,
                                              'stay': stay, 'queued': time.time() if queued is None else queued,
                                              'space': home.space_of(member)})
                self._home_worker_start(member)
                return
            entry = {'task': '在家收到指令回报', 'started': time.time(), 'home': True}
            self.busy[member] = entry
            self.home_running.add(member)
        # (timing, user 2026-11-10: where the seconds between her being spoken to and her moving go; seconds from start)
        clock = {'member': member, 'reason': str(reason)[:60], 'at': round(entry['started'], 3),
                 'queued': round(entry['started'] - queued, 2) if queued else None, 'calls': [], 'tools': 0.0,
                 'asked_again': 0, 'submitted': None, 'refusals': [], 'rejected': []}
        entry['clock'] = clock  # (read by the home window's monitor, web_yard.watch: how far this round has got)
        mark =lambda: round(time.time() - entry['started'], 2)  # noqa: E731
        try:
            # (queued before she was called to her desk, it waited for that work: kept for her waking once home)
            if homedesk.at(home, member) or not home.allow_wake(member, gen, epoch) or not live():
                home.defer(member, reason, gen)
                return
            home.connect_space(member, home.space_of(member), at_home=True)
            net = home.net(member)
            home_trace = {'scope': 'home'} if self.developer_mode() else None
            work_trace = {'scope': 'work', 'cross': True} if home_trace is not None else None
            context = chapters.memory(net, member, reason, self.label, trace=home_trace)
            memory = chapters.plain_memory(context.text)
            work_line = ''
            try:  # what she did last at work, one line (elsewhere.py, user 2026-11-19)
                work_line = elsewhere.line(self.net, net, member, self.label, '工作上', trace=work_trace)
            except Exception:  # noqa: BLE001  (a work net that cannot be read leaves the line out, never the waking)
                pass
            memory = '\n\n'.join(p for p in (memory, work_line) if p)
            view, around = home.scene_for(member)
            # What stays the same first, then what changed (user 2026-11-10: an unchanged beginning is what a prompt cache
            # reuses; the how-to used to come last, after her memory, so nothing of it was ever reused).
            places = home.places_for()
            # A stretch still marked going on is from a run of Leswi that ended under it (none runs before this
            # waking's own call): stopped half-way, like any other, hers to go on with or not.
            homefocus.stop(net, member, '软件关掉过一次')
            focus = homefocus.where(net, member)
            instruction = homecall.instruction()
            prompt = (instruction + ('\n\n【家里的地方】\n' + places if places else '') + '\n\n' +
                      home.waking(member, memory, view, reason, around=around) +
                      ('\n\n【停在半路的专心】\n' + focus if focus else ''))
            effort = self.home_effort_of(member)
            clock.update(prompt=mark(), chars=len(prompt), instruction_chars=len(instruction), effort=effort)
            self._home_marks.round, self._home_marks.submitted, self._home_marks.focused = True, False, False
            self._home_marks.clock = clock
            # One call a waking (user 2026-11-10): the yard taking her instruction ends the round; only an answer on the
            # spot (a refusal, a query result, a call written so it was not understood) is given back to her.
            with home.command_round(gen, epoch), asked_effort(effort), \
                    memory_tools.work_tools(self, member, clock, {'memory': 0}, home=True) as memory:
                self._home_marks.memory = memory
                memory.live = lambda: live() and home.allow_wake(member, gen, epoch)
                prompt += '\n翻记忆每次调用算 1 次，每轮最多 ' + str(memory_tools.HOME_LOOKUPS) + ' 次。'
                clock['chars'] = len(prompt)
                if home_trace is not None:
                    prompt = layers.Traced(prompt, (home_trace, work_trace) if work_line else (home_trace,))
                self._turns(member, HomeScene(self, member, reason, gen, epoch, live, net, self.net, prompt, clock, mark))
            if getattr(self._home_marks, 'focused', False):
                # She began (or took up again) a stretch of focus: it goes on here, step after step, until she says it
                # is done; wakings queue behind it, and one that reaches her interrupts it (home_wake).
                entry['task'] = '在家专心'
                clock['focus'] = mark()
                homefocus.run(self, member, gen, epoch, live)
        except Exception as exc:
            self.on_event('error', {'member': member, 'text': '在家这次没有回复：' + str(exc)[:200], 'home': True})
            clock['error'] = str(exc)[:200]
        finally:
            self._home_marks.round, self._home_marks.submitted, self._home_marks.focused = False, False, False
            self._home_marks.memory, self._home_marks.clock = None, None
            with self.busy_lock:
                self.home_running.discard(member)
            clock['end'] = mark()
            home.note_timing(clock)
            self._free(member, entry)
