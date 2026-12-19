"""The home (user decisions 2026-11-03/06/07, memory leswi-home-net).

Each one's home net is a real memory net (net.MemoryNet), one per member ("我要真实的她们", 11-03; "家网其实就是记忆网，
只是分类不同", 11-07), so search, bookmarks, the caretaker, the memory plugin, the key scrub and "我" all work as in the
work net. What this module adds is only what the memory net does not have:

  The yard's ledger (ledger.db): what really happened, kept by the software, read by no one directly.
  How a home round is made: a waking is a round. It opens with what reached her (an original whose member is
    chapters.HOME_INPUT, shown as "眼前": what she perceived meanwhile, what is in front of her, why she was woken),
    and what she says and does is hers in it. Chapters are cut by the memory net's own builder, with a 10-minute
    pause (RULER) instead of the work net's hours: one ruler, as the user set it (11-07); no waking, no round, no
    chapter.
  What she perceived but has not been given yet (kept until her next waking, in order, never dropped).
  Her plan, which is her one alarm, and her choice to focus (named people and the user's yard broadcasts may wake her).
  Overturns across nets, kept in the net where they happened; the looks she chose to take.

Each home memory net belongs to one member and work network. Its own page and notes are those of its work network.
The yard ledger stays shared; command reports belong to their origin, and observers receive the visible action.

Who perceives what is the yard's to say (it knows walls and trees): perceivers {member: 看见|听见}; this module only
words it for each one: all of it when seen, felt or said to her; a voice she knows but not the words, or "附近有动静",
when only heard; "有人" when she felt it without seeing who. Objective words, never what it meant.
"""
import bisect
import json
import math
import pathlib
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager

from . import homegather, homeuser, own
from .chapters import HOME_INPUT, as_mine
from .elsewhere import _ago
from .net import MemoryNet
from .secret_scrub import scrub
from .home_wakes import HomeWakes, WAKE_REASONS, call_wake

FINISHED = ('arrived', 'done')  # something that took time is over (she walked there, a motion ended): she wakes
RULER = 600  # seconds: chapters at home (11-07)
COMMAND_TIMEOUT = 120  # provisional seconds, adjustable until real-round measurements are available
BEAT_GAP = 10  # seconds between two polls of the open home past which the computer slept: not lived at home
AWAY_TOLD = 60  # closed for less than this (a reload), "you were last at home ... ago" is not told
PROMPT = '你在家。看看眼前，自己定接下来做什么：被打断了可以接着做，也可以先干别的，什么都不做也行。'
EXPRESSIONS = ('calm', 'smile', 'laugh', 'surprised', 'sleepy', 'sad', 'pout', 'shy')  # dyn.html faceBlocks
GESTURE_LIMITS = {'头点': 35, '头歪': 30, '头转': 60, '弯腰': 35, '腰转': 30, '腰歪': 20, '挺胸': 18,
                  **{side + name: angle for side in '左右' for name, angle in
                     [('肩前', 120), ('肩外', 120), ('肩扭', 60), ('肘弯', 130), ('肘侧', 110), ('手腕弯', 60), ('手腕转', 75)]}}
PENDING_SHOWN = 12  # what she saw and heard while away, newest first kept; the yard's answers to her are always given
PERCEIVED = ('看见', '听见', '感觉到')  # the only kinds of pending line the cap may leave out
LATELY_CHARS, LATELY_LINE = 1500, 200  # her home words not yet in a bookmark (work has its recent chat; home had none)
FOCUS_WAKERS = ('user', 'world')  # who may wake her focused when she names no one (user 11-14: the world is daylight, dark)
_TABLES = '''
CREATE TABLE IF NOT EXISTS home_pending(id INTEGER PRIMARY KEY, at REAL, how TEXT, text TEXT, gen INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS home_plan(id INTEGER PRIMARY KEY CHECK(id=1), step TEXT, next TEXT, alarm REAL, at REAL, focus TEXT);
CREATE TABLE IF NOT EXISTS home_marks(id INTEGER PRIMARY KEY, at REAL, by_chapter INTEGER, net TEXT, chapter INTEGER, note TEXT);
CREATE TABLE IF NOT EXISTS home_looks(id INTEGER PRIMARY KEY, at REAL, original INTEGER, image BLOB);
'''


class Home(HomeWakes):
    def __init__(self, folder, label=None, protector=None, wake=None, own_root=None, models=None, writer=None):
        """own_root: the data root whose work store holds her page and notes (None: kept in her home net, as in tests).
        models, writer: the work nets' local models and bookmark writer, for her home net's caretaker (None: none)."""
        self.label = label or (lambda who: {'gpt': 'GPT', 'deepseek': 'DeepSeek', 'user': '用户'}.get(who, str(who).title()))
        self.folder = pathlib.Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.protector = protector
        self.own_root, self.models, self.writer = own_root, models, writer
        self.work_spaces = lambda: ()
        self.enter_space = ''
        self.keepers = {}  # member -> her home net's caretaker
        self.lock = threading.RLock()
        self.output_ready = threading.Event()
        self.ledger = sqlite3.connect(self.folder / 'ledger.db', check_same_thread=False)
        self.ledger.execute('CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, at REAL, kind TEXT, who TEXT, '
                            'what TEXT, target TEXT, place TEXT)')
        if 'perceived' not in {r[1] for r in self.ledger.execute('PRAGMA table_info(events)')}:
            self.ledger.execute('ALTER TABLE events ADD COLUMN perceived TEXT')  # what the yard said each one got
        self.nets = {}
        self.wake = wake or (lambda member, reason, gen=0: None)
        self.on_brake = lambda data: None
        self.brake_noticed = set()
        self._round = threading.local()
        self.page, self.page_seen, self.arriving = None, 0, {}  # (arriving: page -> (opened, members), homeuser.welcome)
        self.stay = 0  # one count per time the home was open; a round begun in an earlier one moves nobody
        self.opened_here = False  # a page has opened a session in this run of Leswi
        self.ledger.executescript('''
            CREATE TABLE IF NOT EXISTS commands(id TEXT PRIMARY KEY, member TEXT, payload TEXT, page TEXT,
                at REAL, deadline REAL, status TEXT, result TEXT);
            CREATE TABLE IF NOT EXISTS home_settings(key TEXT PRIMARY KEY, value REAL);
            CREATE TABLE IF NOT EXISTS suspensions(
                plan_id TEXT PRIMARY KEY, member_id TEXT, intent_text TEXT, kind TEXT, steps TEXT,
                wake_condition TEXT, on_wake_intent TEXT, status TEXT, at REAL,
                completed INTEGER DEFAULT 0, cancel_requested INTEGER DEFAULT 0, request_key TEXT);
            CREATE UNIQUE INDEX IF NOT EXISTS one_suspension ON suspensions(member_id) WHERE status='pending';
            CREATE UNIQUE INDEX IF NOT EXISTS one_submission ON suspensions(member_id,request_key) WHERE request_key IS NOT NULL;
            CREATE TABLE IF NOT EXISTS wake_events(
                wake_event_id TEXT PRIMARY KEY, member_id TEXT, reason TEXT, source TEXT, result TEXT,
                route_id TEXT, dedupe_key TEXT, status TEXT, at REAL, gen INTEGER, epoch INTEGER,
                wake_batch_id TEXT, auto_ready INTEGER NOT NULL DEFAULT 1, UNIQUE(member_id,route_id,dedupe_key));
            CREATE TABLE IF NOT EXISTS wake_deliveries(
                batch_id TEXT PRIMARY KEY, member_id TEXT, original_floor INTEGER, text TEXT, input_original INTEGER);
            CREATE TABLE IF NOT EXISTS home_bodies(member TEXT PRIMARY KEY, body TEXT, at REAL);
            CREATE TABLE IF NOT EXISTS replacements(member TEXT PRIMARY KEY, steps TEXT, intent_text TEXT,
                on_wake_intent TEXT, hold REAL, gen INTEGER, at REAL);
        ''')
        self.scene, self.scene_at, self.desks = None, 0, {}  # (keep_scene: memory only; desks: homedesk, memory only)
        self.taken = {}  # command id -> when the page first took it up (timing only)
        if 'gen' not in {r[1] for r in self.ledger.execute('PRAGMA table_info(commands)')}:
            self.ledger.execute('ALTER TABLE commands ADD COLUMN gen INTEGER NOT NULL DEFAULT 0')
        if 'wake_epoch' not in {r[1] for r in self.ledger.execute('PRAGMA table_info(commands)')}:
            self.ledger.execute('ALTER TABLE commands ADD COLUMN wake_epoch INTEGER NOT NULL DEFAULT 0')
        for name, declaration in (('plan_id', 'TEXT'), ('step_index', 'INTEGER'),
                                  ('cancel_requested', 'INTEGER NOT NULL DEFAULT 0'),
                                  ('execution_stopped', 'INTEGER NOT NULL DEFAULT 0')):
            if name not in {r[1] for r in self.ledger.execute('PRAGMA table_info(commands)')}:
                self.ledger.execute(f'ALTER TABLE commands ADD COLUMN {name} {declaration}')
        self.ledger.executescript("CREATE TABLE IF NOT EXISTS home_presence(member TEXT PRIMARY KEY,space TEXT);"
                                  "CREATE TABLE IF NOT EXISTS home_work(member TEXT PRIMARY KEY,space TEXT);")
        for table in ('suspensions', 'commands', 'replacements', 'wake_events', 'wake_deliveries'):
            if 'space' not in {row[1] for row in self.ledger.execute(f'PRAGMA table_info({table})')}:
                self.ledger.execute(f"ALTER TABLE {table} ADD COLUMN space TEXT NOT NULL DEFAULT ''")
        self.ledger.execute('DROP INDEX IF EXISTS one_submission')
        self.ledger.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_scoped_submission "
                            "ON suspensions(member_id,space,request_key) WHERE request_key IS NOT NULL")
        self.ledger.execute('DROP INDEX IF EXISTS one_suspension')
        self.ledger.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_scoped_suspension "
                            "ON suspensions(member_id,space) WHERE status='pending'")
        self.ledger.commit()

    def space_of(self, member, table='home_presence'):
        state = getattr(self._round, 'state', None)
        if table == 'home_presence':
            if state is not None and state.get('member') == member and state.get('space') is not None:
                return state['space']
            active = getattr(self._round, 'route', None)
            if active is not None and active[0] == member:
                return active[1]
        with self.lock:
            row = self.ledger.execute(f'SELECT space FROM {table} WHERE member=?', (member,)).fetchone()
        return row[0] if row else ''

    @contextmanager
    def round_space(self, member, space):
        old = getattr(self._round, 'route', None)
        self._round.route = member, space
        try:
            yield
        finally:
            self._round.route = old

    def connect_space(self, member, space, *, at_home=False):
        if not space:
            return
        table = 'home_presence' if at_home else 'home_work'
        with self.lock, self.ledger:
            self.ledger.execute(f'INSERT OR REPLACE INTO {table} VALUES(?,?)', (member, space))

    def automation(self):
        with self.lock:
            settings = dict(self.ledger.execute('SELECT key,value FROM home_settings'))
            return {'paused': bool(settings.get('paused', 0)), 'epoch': int(settings.get('wake_epoch', 0)),
                    'max_gen': None, 'commands_per_wake': None}

    def pause(self, paused):
        if not isinstance(paused, bool):
            raise ValueError('暂停状态必须是布尔值。')
        with self.lock:
            if paused and not self.automation()['paused']:
                epoch = self.automation()['epoch'] + 1
                self.ledger.execute("INSERT OR REPLACE INTO home_settings VALUES('wake_epoch',?)", (epoch,))
            self.ledger.execute("INSERT OR REPLACE INTO home_settings VALUES('paused',?)", (int(paused),))
            self.ledger.commit()
            return self.automation()

    def is_open(self):
        """The home window is open (minimized or covered counts). Closed, nobody is woken (user 2026-11-10)."""
        with self.lock:
            return bool(self._setting('home_open'))

    def note_timing(self, record):
        """One line per home round, how long each part took (user 2026-11-10: find where the seconds go)."""
        try:
            with self.lock, (self.folder / 'timing.jsonl').open('a', encoding='utf-8') as file:
                file.write(json.dumps(record, ensure_ascii=False) + '\n')
        except (OSError, TypeError, ValueError):  # a timing line is never worth a round
            pass

    def user_said(self):
        with self.lock:
            self.brake_noticed.clear()

    def brake(self, member, reason, gen=0):
        with self.lock:
            if member not in self.brake_noticed:
                self.brake_noticed.add(member)
                self.on_brake({'member': member, 'reason': reason, 'gen': gen, 'text': reason})

    def allow_wake(self, member, gen, epoch=None):
        with self.lock:
            state = self.automation()
            reason = ('家里的自动接力已暂停，回报留到下次你找她时再看。' if state['paused'] else
                      '这次叫醒在暂停前已排队，恢复后不补跑。' if epoch is not None and epoch != state['epoch'] else '')
            if reason:
                self.brake(member, reason, gen)
            return not reason

    def defer(self, member, reason, gen, space=None):
        net = self.net(member, space)
        with net.lock:
            net.db.execute('INSERT INTO home_pending(at,how,text,gen) VALUES(?,?,?,?)',
                           (time.time(), '回报', scrub(reason), gen))
            net.db.commit()

    @contextmanager
    def command_round(self, gen=0, epoch=None, state=None, *, member=None, space=None):
        """Keep the waking's origin and pause epoch across tool blocks; there is no per-round quota."""
        previous = getattr(self._round, 'state', None)
        self._round.state = previous if previous is not None else state if state is not None else {
            'gen': gen, 'submitted': False, 'epoch': self.automation()['epoch'] if epoch is None else epoch,
            'stay': self.stay, 'member': member, 'space': space}
        try:
            yield
        finally:
            self._round.state = previous

    def _check_round(self, member, control=False):
        # Call under self.lock, before any suspension change or replay lookup.
        state = getattr(self._round, 'state', None)
        if (state is not None or not control) and not self.allow_wake(member, 0, state['epoch'] if state is not None else None):
            raise ValueError('自动接力已暂停或本轮已失效，这条没提交。')
        # A round begun before the home was last closed changes nothing now: no walk, no wait, no cancel (every round
        # notes its stay: command_round, GroupChat.converse).
        if self.own_root is not None and self.space_of(member) not in self.work_spaces():
            raise ValueError('还没有这位成员在家园里的工作区归属。')
        if state is not None and state.get('stay', self.stay) != self.stay:
            raise ValueError('这一轮开始后家关过一次，这个动作作废了，没有提交。')
        if member in self.desks: raise ValueError('工作群叫你去桌前干活了，这条没有提交。')  # noqa: E701 (homedesk)
        return state

    @property
    def command_timeout(self):
        with self.lock:
            row = self.ledger.execute("SELECT value FROM home_settings WHERE key='command_timeout'").fetchone()
            return row[0] if row else COMMAND_TIMEOUT

    @command_timeout.setter
    def command_timeout(self, value):
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise ValueError('院子指令等待秒数必须是大于零的数字。') from None
        if not math.isfinite(value) or value <= 0:
            raise ValueError('院子指令等待秒数必须大于零。')
        with self.lock:
            self.ledger.execute("INSERT OR REPLACE INTO home_settings VALUES('command_timeout',?)", (value,))
            self.ledger.commit()

    def open_page(self, previous_page=None, destroyed=False, stopped=(), arriving=()):
        """A new page replaces the previous execution session; old commands can never execute on a reload.

        stopped: pages whose session this tab lost and whose work it then stopped itself. Their results stay unknown
        (what was finished is not claimed), but their execution counts as stopped, so a member is not held up by them.
        Only the tab that ran a page knows its id; another page cannot name it. arriving: who is in the yard."""
        with self.lock:
            if not self.opened_here:
                self.recover_startup_wakes()
            came = self._come_home(destroyed and previous_page is not None and previous_page == self.page)
            confirmed = destroyed and previous_page is not None
            self._interrupt_commands('原院子页面执行已销毁，停步位置未知。' if confirmed else
                                     '院子页面重新连接，旧指令结果不明，停步位置未知。',
                                     'interrupted' if confirmed else 'result_unknown',
                                     previous_page if confirmed else None)
            with self.ledger:
                for page in dict.fromkeys(stopped):
                    self.ledger.execute("UPDATE commands SET cancel_requested=0,execution_stopped=1 "
                                        "WHERE page=? AND status!='submitted'", (page,))
            self.page, self.page_seen = uuid.uuid4().hex, time.time()
            self.arriving = homeuser.arrive(self.arriving, self.page, came, arriving)
            return self.page

    def close_page(self, page, destroyed=False):
        with self.lock:
            if page == self.page and destroyed:  # the home window closed (or reloaded): a pause, see leave_home
                self.leave_home()
            elif page == self.page:
                self.page = None
                self._interrupt_commands('院子页面已断开，执行是否停止未知。', 'result_unknown', page)

    # ----- the home has time only while it is open (user 2026-11-10) -------------------------------------------------
    # Closing the home is a pause, not an interruption: nobody is woken, nothing goes on by itself, and the time it stays
    # closed is not lived at home. Minimized or covered it is open. Opened again, each one is told (at her next waking,
    # never by waking her) what she had not finished and how long ago she was last at home; what next is hers to choose.
    def _setting(self, key):
        row = self.ledger.execute('SELECT value FROM home_settings WHERE key=?', (key,)).fetchone()
        return row[0] if row else None

    def _set(self, key, value):
        self.ledger.execute('INSERT OR REPLACE INTO home_settings VALUES(?,?)', (key, value))

    def _tell(self, member, at, how, text, gen=0, space=None):
        net = self.net(member, space)
        with net.lock:
            net.db.execute('INSERT INTO home_pending(at,how,text,gen) VALUES(?,?,?,?)', (at, how, scrub(text), gen))
            net.db.commit()

    def leave_home(self, how='closed', at=None):
        """The home was closed ('closed'), or went without a word ('lost': Leswi or the window ended, the page stopped
        answering). What was under way stops where it is, settled without waking anyone, and told to her as it is: a
        lost home does not claim how far she got. -> the members who had something unfinished."""
        with self.lock:
            if not self._setting('home_open'):
                self.page = None
                return []
            at = time.time() if at is None else at
            self.page, self.stay = None, self.stay + 1
            lost = how != 'closed'
            unfinished = []
            for command, member, gen in self.ledger.execute(
                    "SELECT id,member,gen FROM commands WHERE status='submitted'").fetchall():
                done = self._finish_command(command, 'result_unknown' if lost else 'interrupted',
                                            '家意外关掉了，做到哪一步不知道。' if lost else '没做完的不会自己接着做。', quiet=True)
                self._tell(member, at, '家关上时', done['result'], gen + 1)  # (kept as her receipt, not as a waking)
                unfinished.append(member)
            with self.ledger:
                # the page that ran them is gone: nothing is left running that could hold her next choice up
                self.ledger.execute("UPDATE commands SET cancel_requested=0,execution_stopped=1 WHERE status!='submitted'")
                self.ledger.execute('DELETE FROM replacements')  # a change of mind waiting for a stop: nothing goes on by itself
                # What was waiting to wake her (some already handed to a queue) is told at her next waking, never run
                # once the home is open again (Codex's review 11-10): delivered by hand only, as what came while paused.
                self.ledger.execute("UPDATE wake_events SET epoch=-1 WHERE status='pending'")
                self._set('home_open', 0)
                self._set('home_closed_at', at)
                self._set('home_lost', int(lost))
            return sorted(set(unfinished))

    def _come_home(self, reloaded=False, now=None):
        """A page opens a session. reloaded: it names the page it replaced (its goodbye did not arrive): that one was
        closed. Still open from an earlier run of Leswi: that home went without a word. Still open in this run and
        nothing named: the same window reconnecting, not a coming home."""
        now = time.time() if now is None else now
        if self._setting('home_open') and (reloaded or not self.opened_here):
            self.leave_home('closed', at=now) if reloaded else self.leave_home('lost', at=self._setting('home_beat') or now)
        self.opened_here = True
        if self._setting('home_open'):
            return None
        closed = self._setting('home_closed_at')
        if closed and now > closed:
            # The time it was closed is not lived at home: a wait she set (lie here five minutes) has as long left as
            # when the home closed, not less (user 2026-11-10).
            with self.ledger:
                for plan_id, condition, made in self.ledger.execute(
                        "SELECT plan_id,wake_condition,at FROM suspensions WHERE kind='wait' AND status='pending'").fetchall():
                    condition = json.loads(condition)
                    if isinstance(condition.get('at'), (int, float)) and (made or 0) < now:
                        condition['at'] += now - max(closed, made or 0)
                        self.ledger.execute('UPDATE suspensions SET wake_condition=? WHERE plan_id=?',
                                            (json.dumps(condition, ensure_ascii=False), plan_id))
        if closed and now - closed >= AWAY_TOLD:
            text = (f'家重新打开了。上次在家是{_ago(now - closed)}，家关着的这段时间不算在家里过。' +
                    ('上次家是意外关掉的。' if self._setting('home_lost') else ''))
            for (member,) in self.ledger.execute('SELECT member FROM home_bodies').fetchall():
                self._tell(member, now, '回家', text)
        with self.ledger:
            self._set('home_open', 1)
            self._set('home_beat', now)
        return now if not closed or now - closed >= AWAY_TOLD else None  # (a coming home: first, or after a while away)

    def beat(self, now=None):
        """The open home's clock: each poll adds the time since the last one; a gap past BEAT_GAP is the computer
        asleep (or the page frozen), not lived at home."""
        now = time.time() if now is None else now
        with self.lock:
            last = self._setting('home_beat')
            with self.ledger:
                if self._setting('home_open') and last and 0 < now - last <= BEAT_GAP:
                    self._set('home_time', (self._setting('home_time') or 0) + now - last)
                self._set('home_beat', now)

    def slept(self, now=None):
        """The computer just woke: the open page could not poll meanwhile, so it is given a fresh chance to."""
        with self.lock:
            if self.page:
                self.page_seen = max(self.page_seen, time.time() if now is None else now)

    def home_clock(self):
        """Seconds lived at home so far (only while it was open)."""
        with self.lock:
            return self._setting('home_time') or 0

    def keep_bodies(self, page, bodies):
        """Where each one stands, as the open page last drew her, so a closed home opens with her where she stopped
        (kept across a restart of Leswi). Malformed entries are skipped, not guessed."""
        if not isinstance(bodies, list):
            return
        with self.lock:
            if page != self.page:
                return
            with self.ledger:
                for b in bodies[:20]:
                    try:
                        member, (x, z), yaw = str(b['member'])[:40], (float(v) for v in b['pos']), float(b['yaw'])
                        if not member or not all(map(math.isfinite, (x, z, yaw))):
                            continue
                    except (KeyError, TypeError, ValueError):
                        continue
                    kept = {'pos': [round(x, 2), round(z, 2)], 'yaw': round(yaw, 3), 'stay': b.get('stay') is True}
                    for key in ('pose', 'hands', 'bed'):  # (held motions by name, the bed she lies on: yard_commands bodies)
                        if isinstance(b.get(key), str) and b[key]:
                            kept[key] = b[key][:40]
                    body = json.dumps(kept, ensure_ascii=False)
                    old = self.ledger.execute('SELECT body FROM home_bodies WHERE member=?', (member,)).fetchone()
                    if not old or old[0] != body:
                        self.ledger.execute('INSERT OR REPLACE INTO home_bodies VALUES(?,?,?)', (member, body, time.time()))

    def bodies(self):
        with self.lock:
            return [dict(json.loads(body), member=member) for member, body in self.ledger.execute('SELECT member,body FROM home_bodies')]

    def _interrupt_commands(self, reason, status='interrupted', page=None):
        for command, old_page in self.ledger.execute("SELECT id,page FROM commands WHERE status='submitted'").fetchall():
            self._finish_command(command, status if page is None or old_page == page else 'result_unknown',
                                 reason, dispatch=False)
        if status == 'interrupted' and page:
            self.ledger.execute('UPDATE commands SET cancel_requested=0,execution_stopped=1 WHERE page=?', (page,))
            self.ledger.commit()

    def submit(self, member, payload, gen=None, request_key=None):
        """Only this backend assigns ids; the model supplies the action, never its identity or status."""
        plan = self.submit_sequence(member, [payload], gen=gen, request_key=request_key)
        if plan.get('cancellation_pending'):
            raise ValueError(plan['message'])
        return plan['command']

    @staticmethod
    def _steps(steps):
        if not isinstance(steps, list) or not steps:
            raise ValueError('身体步骤不能为空。')
        clean = []
        for step in steps:
            if not isinstance(step, dict) or len(set(step) & {'go', 'act', 'move'}) != 1:
                raise ValueError('每一步必须指定一个身体动作。')
            action = next(k for k in ('go', 'act', 'move') if k in step)
            item = {k: v for k, v in step.items() if k in {'go': {'go'}, 'act': {'act', 'target', 'expression'}, 'move': {'move', 'to', 'turn'}}[action]}
            if not isinstance(item[action], str) or not item[action].strip():
                raise ValueError('身体动作或目标不能为空。')
            if action == 'move' and (not isinstance(item.get('to'), str) or not item['to'].strip()
                                     or item.get('turn', 0) not in (0, 90, 180, 270)):
                raise ValueError('搬动目标或角度无效。')
            if 'target' in item and not isinstance(item['target'], str) or 'expression' in item and item['expression'] not in EXPRESSIONS:
                raise ValueError('动作目标须为文字，表情须为现有的表情名。')
            if item.get('act') == '自创':
                keys = step.get('keys')
                if not isinstance(keys, list) or not 1 <= len(keys) <= 16:
                    raise ValueError('自创动作的 keys 需要 1 到 16 个姿势。')
                previous = -1
                for frame in keys:
                    t = frame.get('t') if isinstance(frame, dict) else None
                    if type(t) not in (int, float) or not 0 <= t <= 8 or t <= previous or len(frame) < 2:
                        raise ValueError('每个姿势要写关节角度和递增的时间 t（0 到 8 秒）。')
                    for joint, value in frame.items():
                        if joint == 't':
                            continue
                        limit = GESTURE_LIMITS.get(joint)
                        if limit is None:
                            raise ValueError('可用关节：' + '、'.join(GESTURE_LIMITS))
                        if type(value) not in (int, float) or not -limit <= value <= limit:
                            raise ValueError(f'{joint}角度要在 {-limit} 到 {limit} 度之间。')
                    previous = t
                item['keys'] = keys
            elif 'keys' in step:
                raise ValueError('只有 act 写“自创”时才用 keys。')
            clean.append(item)
        return clean

    def suspension(self, member, plan_id=None):
        with self.lock:
            row = self.ledger.execute('SELECT plan_id,intent_text,kind,steps,wake_condition,on_wake_intent,status,'
                                      'completed,cancel_requested,at FROM suspensions WHERE member_id=? '
                                      'AND (plan_id=? OR (? IS NULL AND space=?)) ORDER BY rowid DESC LIMIT 1',
                                      (member, plan_id, plan_id, self.space_of(member))).fetchone()
            if not row:
                return None
            keys = ('plan_id', 'intent_text', 'kind', 'steps', 'wake_condition', 'on_wake_intent', 'status',
                    'completed', 'cancel_requested', 'at')
            plan = dict(zip(keys, row), member_id=member)
            plan['steps'], plan['wake_condition'] = json.loads(plan['steps']), json.loads(plan['wake_condition'])
            return plan

    def _replace(self, member, status='replaced'):
        # A command from a different work network can still occupy the same physical body.
        space = self.space_of(member)
        if self.ledger.execute("SELECT 1 FROM commands WHERE member=? AND space<>? AND "
                               "(status='submitted' OR (status='result_unknown' AND execution_stopped=0) OR cancel_requested=1)",
                               (member, space)).fetchone():
            raise ValueError('这位成员在另一个工作区还有动作在执行。')
        active = self.ledger.execute("SELECT id FROM commands WHERE member=? AND space=? AND "
                                     "(status='submitted' OR (status='result_unknown' AND execution_stopped=0) "
                                     'OR cancel_requested=1)', (member, space)).fetchall()
        if active:
            self.ledger.execute("UPDATE suspensions SET cancel_requested=1 WHERE member_id=? AND space=? AND status='pending'", (member, space))
            self.ledger.executemany('UPDATE commands SET cancel_requested=1 WHERE id=?', active)
            self.ledger.commit()
            self.output_ready.set()
            return {'cancellation_pending': True, 'command_ids': [r[0] for r in active],
                    'message': '已请求停止旧执行，取消尚未确认；新挂起尚未建立，这条没提交。确认停止后请重新提交。'}
        self.ledger.execute("UPDATE suspensions SET status=? WHERE member_id=? AND space=? AND status='pending'", (status, member, space))
        return None

    def submit_sequence(self, member, steps, intent_text='', on_wake_intent='', gen=None, request_key=None,
                        hold_minutes=None, replace=False):
        """hold_minutes: after the last step she stays as she is this long, and only then is woken (one wait, as
        home_wait's). replace: she changed her mind (woken by someone speaking, user 2026-11-10) -- a body still under
        way is asked to stop as always, and this one is kept and starts by itself once the page says it stopped,
        instead of being refused; the stopping wakes nobody."""
        steps = self._steps(steps)  # Validate before touching the previous choice.
        if not isinstance(intent_text, str) or not isinstance(on_wake_intent, str):
            raise ValueError('打算和醒来安排必须是文字。')
        if request_key is not None and (not isinstance(request_key, str) or not request_key):
            raise ValueError('提交去重依据不能为空。')
        if hold_minutes is not None and (isinstance(hold_minutes, bool) or not isinstance(hold_minutes, (int, float))
                                         or not math.isfinite(hold_minutes) or hold_minutes <= 0):
            raise ValueError('做完以后保持多久必须是大于零的分钟数。')
        with self.lock:
            state = self._check_round(member)
            if request_key is not None:
                old = self.ledger.execute('SELECT plan_id,steps,intent_text,on_wake_intent FROM suspensions WHERE member_id=? AND request_key=? AND space=?',
                                           (member, request_key, self.space_of(member))).fetchone()
                if old:
                    if json.loads(old[1]) != steps or old[2:] != (intent_text, on_wake_intent):
                        raise ValueError('同一次提交的身体步骤不能改变。')
                    command = self.ledger.execute('SELECT id,payload,status FROM commands WHERE plan_id=? AND step_index=0', (old[0],)).fetchone()
                    return dict(self.suspension(member, old[0]), command=dict(json.loads(command[1]), id=command[0], member=member, status=command[2]))
            gen = state['gen'] if state is not None else (0 if gen is None else gen)
            self.expire_commands()
            if not self.page:
                raise ValueError('院子页面未连接，指令没有提交。')
            blocked = self._replace(member)
            if blocked:
                live = self.ledger.execute("SELECT 1 FROM commands WHERE member=? AND status='result_unknown' "
                                           'AND execution_stopped=0', (member,)).fetchone()
                if replace and not live:  # (a body whose result is unknown still has to be confirmed stopped first)
                    with self.ledger:
                        self.ledger.execute('INSERT OR REPLACE INTO replacements VALUES(?,?,?,?,?,?,?,?)',
                                            (member, json.dumps(steps, ensure_ascii=False), intent_text, on_wake_intent,
                                             hold_minutes, gen, time.time(), self.space_of(member)))
                    return dict(blocked, queued=True,
                                message='先停下手上那件，院子确认停好就接着做这一件，不用再说一遍。')
                return blocked
            return self._start_sequence(member, steps, intent_text, on_wake_intent, gen, request_key, hold_minutes)

    def _start_sequence(self, member, steps, intent_text, on_wake_intent, gen, request_key=None, hold_minutes=None):
        condition = {'end': True, **({'hold': hold_minutes} if hold_minutes else {})}
        with self.ledger:
            self.ledger.execute('DELETE FROM replacements WHERE member=?', (member,))
            plan_id = uuid.uuid4().hex
            self.ledger.execute('INSERT INTO suspensions(plan_id,member_id,intent_text,kind,steps,wake_condition,'
                                'on_wake_intent,status,at,request_key,space) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                                (plan_id, member, intent_text, 'body_sequence', json.dumps(steps, ensure_ascii=False),
                                 json.dumps(condition), on_wake_intent, 'pending', time.time(), request_key, self.space_of(member)))
            command = self._submit_step(member, steps[0], plan_id, 0, gen, self.automation()['epoch'])
        self.net(member).db.execute('UPDATE home_plan SET alarm=NULL,focus=NULL WHERE id=1')
        return dict(self.suspension(member), command=command)

    def _replacement_due(self, member):
        """Her change of mind waited for the old body to stop: once nothing of hers is under way, it starts. -> started"""
        row = self.ledger.execute('SELECT steps,intent_text,on_wake_intent,hold,gen,space FROM replacements WHERE member=?',
                                  (member,)).fetchone()
        if not row:
            return False
        if self.ledger.execute("SELECT 1 FROM commands WHERE member=? AND (status='submitted' OR cancel_requested=1 "
                               "OR (status='result_unknown' AND execution_stopped=0))", (member,)).fetchone():
            return False
        if not self.page or not self.allow_wake(member, row[4] or 0):
            with self.ledger:
                self.ledger.execute('DELETE FROM replacements WHERE member=?', (member,))
            return False
        if self.own_root is not None and row[5] not in self.work_spaces():
            return False
        with self.command_round(member=member, space=row[5]):
            return self._start_replacement(member, row)

    def _start_replacement(self, member, row):
        self.ledger.execute("UPDATE suspensions SET status='replaced' WHERE member_id=? AND space=? AND status='pending'",
                            (member, row[5]))
        steps = json.loads(row[0])
        if isinstance(steps, dict) and isinstance(steps.get('wait'), dict):  # (she chose to wait instead: wait())
            now, later = time.time(), steps['wait']
            condition = {'event': later['event']} if 'event' in later else {'at': now + float(later['after'])}
            self._start_wait(member, row[1], row[2], condition, now)
            return True
        self._start_sequence(member, steps, row[1], row[2], row[4] or 0, hold_minutes=row[3])
        return True

    def _waiting_replacement(self, member):
        return bool(self.ledger.execute('SELECT 1 FROM replacements WHERE member=?', (member,)).fetchone())

    def _submit_step(self, member, payload, plan_id, index, gen, epoch):
        now, command = time.time(), uuid.uuid4().hex
        self.ledger.execute('INSERT INTO commands(id,member,payload,page,at,deadline,status,result,gen,wake_epoch,plan_id,step_index,space) '
                            'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                            (command, member, json.dumps(payload, ensure_ascii=False), self.page, now,
                             now + self.command_timeout, 'submitted', '', gen, epoch, plan_id, index, self.ledger.execute('SELECT space FROM suspensions WHERE plan_id=?', (plan_id,)).fetchone()[0]))
        self.output_ready.set()
        return dict(payload, id=command, member=member, status='submitted')

    def wait(self, member, intent_text, on_wake_intent, *, at=None, event=None, now=None, request_key=None,
             replace=False):
        """replace: as submit_sequence's -- woken while her body is under way she chose to wait instead: the body is
        asked to stop, and the wait starts by itself once it has (its minutes counted from then)."""
        now = time.time() if now is None else now
        if (not isinstance(intent_text, str) or not intent_text.strip() or
                not isinstance(on_wake_intent, str) or not on_wake_intent.strip() or (at is None) == (event is None)):
            raise ValueError('等待须写明打算、醒来做什么，以及一个明确时刻或事件。')
        if at is not None and (isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at)):
            raise ValueError('叫醒时刻必须是将来的明确时间，不能等零秒。')
        if event is not None and (not isinstance(event, str) or not event.strip()):
            raise ValueError('等待事件不能为空。')
        if request_key is not None and (not isinstance(request_key, str) or not request_key):
            raise ValueError('提交去重依据不能为空。')
        condition = {'at': at} if at is not None else {'event': event}
        with self.lock:
            self._check_round(member)
            if request_key is not None:
                old = self.ledger.execute('SELECT plan_id,kind,wake_condition,intent_text,on_wake_intent FROM suspensions '
                                           'WHERE member_id=? AND request_key=? AND space=?', (member, request_key, self.space_of(member))).fetchone()
                if old:
                    if old[1] != 'wait' or json.loads(old[2]) != condition or old[3:] != (intent_text, on_wake_intent):
                        raise ValueError('同一次提交的等待条件和打算不能改变。')
                    return self.suspension(member, old[0])
            if at is not None and at <= now:
                raise ValueError('叫醒时刻必须是将来的明确时间，不能等零秒。')
            blocked = self._replace(member)
            if blocked:
                live = self.ledger.execute("SELECT 1 FROM commands WHERE member=? AND status='result_unknown' "
                                           'AND execution_stopped=0', (member,)).fetchone()
                if replace and not live:
                    later = {'event': event} if event is not None else {'after': at - now}
                    with self.ledger:
                        self.ledger.execute('INSERT OR REPLACE INTO replacements VALUES(?,?,?,?,?,?,?,?)',
                                            (member, json.dumps({'wait': later}, ensure_ascii=False), intent_text,
                                             on_wake_intent, None, 0, now, self.space_of(member)))
                    return dict(blocked, queued=True,
                                message='先停下手上那件，院子确认停好就开始等，不用再说一遍。')
                return blocked
            return self._start_wait(member, intent_text, on_wake_intent, condition, now, request_key)

    def _start_wait(self, member, intent_text, on_wake_intent, condition, now, request_key=None):
        with self.ledger:
            self.ledger.execute('DELETE FROM replacements WHERE member=?', (member,))
            self.ledger.execute('INSERT INTO suspensions(plan_id,member_id,intent_text,kind,steps,wake_condition,'
                                'on_wake_intent,status,at,request_key,space) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                                (uuid.uuid4().hex, member, intent_text, 'wait', '[]',
                                 json.dumps(condition, ensure_ascii=False), on_wake_intent, 'pending', now, request_key, self.space_of(member)))
        self.net(member).db.execute('UPDATE home_plan SET alarm=NULL,focus=NULL WHERE id=1')
        return self.suspension(member)

    def cancel(self, member):
        with self.lock:
            self._check_round(member, control=True)
            blocked = self._replace(member, 'cancelled')
            self.ledger.commit()
            self.net(member).db.execute('UPDATE home_plan SET alarm=NULL,focus=NULL WHERE id=1')
            return blocked or {'cancelled': True}

    def poll_cancellations(self, page):
        with self.lock:
            return [r[0] for r in self.ledger.execute('SELECT id FROM commands WHERE page=? AND cancel_requested=1', (page,))]

    def confirm_cancel(self, page, command):
        """C calls this only after the page confirms execution has stopped, including unknown results."""
        with self.lock:
            row = self.ledger.execute('SELECT page,cancel_requested,status,plan_id,member FROM commands WHERE id=?', (command,)).fetchone()
            if not row or not page or row[0] != page or not row[1]:
                raise ValueError('取消回报与待取消指令不匹配。')
            if row[2] == 'submitted':
                self._finish_command(command, 'interrupted', '页面确认执行已停止，停步位置未知。')
            with self.ledger:
                self.ledger.execute('UPDATE commands SET cancel_requested=0,execution_stopped=1 WHERE id=?', (command,))
                self.ledger.execute("UPDATE suspensions SET status='cancelled' WHERE plan_id=? AND status='pending'", (row[3],))
            self._replacement_due(row[4])  # her change of mind, waiting for this stop
            return {'id': command, 'cancelled': True}

    def poll_commands(self, page):
        with self.lock:
            if page and page == self.page:  # (the page answering is alive: a gap of sleep before it is not its loss)
                self.page_seen = time.time()
                self.beat(self.page_seen)
            self.expire_commands()
            if not page or page != self.page:
                raise ValueError('院子页面连接已失效，请重新连接。')
            commands = [dict(json.loads(payload), id=i, member=m, status=s, deadline=d) for i, m, payload, s, d in
                        self.ledger.execute("SELECT id,member,payload,status,deadline FROM commands "
                                            "WHERE page=? AND status='submitted' AND cancel_requested=0 ORDER BY at,rowid", (page,))]
            now = time.time()
            for c in commands:
                if c['id'] not in self.taken:
                    self.taken[c['id']] = now
                    self.note_timing({'command': c['id'], 'member': c['member'], 'taken': round(now, 3)})
            while len(self.taken) > 200:
                self.taken.pop(next(iter(self.taken)))
            return commands

    # ----- what is where, as the open page says (user 2026-11-10: "眼前" was empty) ---------------------------------
    def keep_scene(self, page, scene):
        """The page's view of the home now: places, rooms, who is where in what pose, the things and where they are.
        Only the open page's, only in memory; malformed parts are dropped, never guessed."""
        if not isinstance(scene, dict):
            return
        text = lambda v, n=40: str(v)[:n] if isinstance(v, (str, int, float)) and str(v) else ''  # noqa: E731
        def spot(v):
            try:
                x, z = (float(a) for a in v)
                return [round(x, 1), round(z, 1)] if math.isfinite(x) and math.isfinite(z) else None
            except (TypeError, ValueError):
                return None
        people = []
        for p in scene.get('people') or []:
            if isinstance(p, dict) and text(p.get('member')):
                people.append({'member': text(p['member']), 'where': text(p.get('where')), 'pose': text(p.get('pose')),
                               'walking': p.get('walking') is True, 'pos': spot(p.get('pos'))})
                if 'audible' in p:
                    audible = p['audible'] if isinstance(p['audible'], list) else []
                    people[-1]['audible'] = [text(m) for m in audible[:20]]
        user = scene.get('user') if isinstance(scene.get('user'), dict) else None
        clean = {'places': [text(n) for n in (scene.get('places') or [])[:30] if text(n)],
                 'rooms': [text(r.get('name')) for r in (scene.get('rooms') or [])[:8] if isinstance(r, dict) and text(r.get('name'))],
                 'people': people[:20],
                 'user': {'where': text(user.get('where')), 'pos': spot(user.get('pos'))} if user else None,
                 'things': [{'label': text(t.get('label')), 'where': text(t.get('where'))}
                            for t in (scene.get('things') or [])[:120] if isinstance(t, dict) and text(t.get('label'))]}
        with self.lock:
            if page and page == self.page:
                self.scene, self.scene_at = clean, time.time()

    def scene_for(self, member):
        """-> (where she is and who is near, kept in her net as what she saw; what is where, for this waking only)."""
        with self.lock:
            scene = self.scene if self.page else None
        if not scene:
            return '（院子里现在的样子还没传过来）', ''
        name = self.label
        me = next((p for p in scene['people'] if p['member'] == member), None)
        lines = []
        if me:
            lines.append('我在' + (me['where'] or '院子里') + ('，正在走路' if me['walking'] else '') +
                         ('，姿势：' + me['pose'] if me['pose'] else '，站着') + '。')
        others = [dict(p, label=name(p['member'])) for p in scene['people'] if p['member'] != member]
        if scene.get('user'):
            others.append(dict(scene['user'], member='user', label='用户', pose='', walking=False))
        near, far = [], []
        for p in others:
            gap = (math.dist(me['pos'], p['pos']) if me and me.get('pos') and p.get('pos') else None)
            if gap is not None and gap <= 3:
                near.append(f'{p["label"]}（{gap:.1f} 米）')
            else:
                far.append(f'{p["label"]}在{p.get("where") or "院子里"}' + (f'，{p["pose"]}' if p.get('pose') else ''))
        lines.append('我身边：' + ('、'.join(near) if near else '没有人') + '。')
        if far:
            lines.append('别处：' + '；'.join(far) + '。')
        # Only what is where she is (user 2026-11-10: not the whole house's furniture every waking); elsewhere she
        # goes and sees. The places' names are the map (places_for), given before what changes.
        here = (me or {}).get('where') or '院子里'
        things = dict.fromkeys(t['label'] for t in scene['things'] if (t['where'] or '院子里') == here)
        around = ('这里有：' + '、'.join(things) + '。') if things else ''
        return '\n'.join(lines), around

    def places_for(self):
        """The map: the rooms' and places' names to walk to, and how to name a person. It changes only when the yard
        does, so it goes with the unchanging part of her prompt (prompt caching)."""
        with self.lock:
            scene = self.scene if self.page else None
        if not scene or not (scene['rooms'] or scene['places']):
            return ''
        return ('地方：' + '、'.join(scene['rooms'] + scene['places']) + '。去别处才看得到那里有什么。'
                '走到某人身边，写对方的编号（' + '、'.join(p['member'] for p in scene['people']) + '）或 user。')

    def command_result(self, page, command, status, text='', perceivers=None, closing=False):
        """closing: the result came with the page's goodbye (the home is being closed): kept and told to her at her next
        waking, like the rest of the pause (leave_home), never a waking of its own nor a next step started."""
        with self.lock:
            self.expire_commands()
            row = self.ledger.execute('SELECT member,payload,page,status,result FROM commands WHERE id=?', (command,)).fetchone()
            if not row or not page or row[2] != page:
                raise ValueError('指令编号或院子页面连接不匹配。')
            if row[3] == 'submitted' and page != self.page:
                raise ValueError('院子页面连接已失效，请重新连接。')
            if status not in ('arrived', 'done', 'failed', 'interrupted', 'result_unknown', 'step'):
                raise ValueError('指令回报状态看不懂。')
            payload = json.loads(row[1])
            if (status == 'arrived' and 'go' not in payload) or (status == 'done' and 'go' in payload):
                raise ValueError('指令回报状态与指令不匹配。')
            if row[3] != 'submitted' or status == 'step':
                if status != 'step':
                    evidence = json.dumps({'status': status, 'text': str(text or '').strip()[:500]}, ensure_ascii=False)
                    if not self.ledger.execute("SELECT 1 FROM events WHERE kind='late_receipt' AND target=? AND what=?", (command, evidence)).fetchone():
                        self.logged('late_receipt', row[0], evidence, target=command)
                return {'id': command, 'status': row[3], 'result': row[4], 'accepted': False}
            done = self._finish_command(command, status, str(text or '').strip()[:500], perceivers, quiet=closing)
            if closing:
                gen = self.ledger.execute('SELECT gen FROM commands WHERE id=?', (command,)).fetchone()[0]
                self._tell(row[0], time.time(), '家关上时', done['result'], gen + 1)
            return done

    @staticmethod
    def _task(payload):
        return ('走到' + payload['go'] if 'go' in payload else '搬动' + payload['move'] if 'move' in payload
                else '做动作' + payload['act'])

    def _finish_command(self, command, status, detail, perceivers=None, dispatch=True, quiet=False):
        """quiet: the home closed under it -- settled and kept, no wake event, no brake notice, no next step (leave_home,
        command_result closing). Stopped by the closing itself it is a pause, not an interruption."""
        member, payload, gen, epoch, plan_id, index, cancelling, space = self.ledger.execute(
            'SELECT member,payload,gen,wake_epoch,plan_id,step_index,cancel_requested,space FROM commands WHERE id=?', (command,)).fetchone()
        payload = json.loads(payload)
        task = self._task(payload)
        ending = {'arrived': '已到达', 'done': '已完成', 'failed': '未完成',
                  'interrupted': '家关上了，暂停在这里' if quiet else '被打断',
                  'result_unknown': '结果不明，是否停止及停步位置未知'}[status]
        result = f'{self.label(member)}{task}：{ending}。' + detail
        terminal, told = True, ''
        # She changed her mind meanwhile (submit_sequence replace): the old body's ending wakes nobody, the new one starts.
        held = not quiet and self._waiting_replacement(member)
        with self.ledger:
            self.ledger.execute('UPDATE commands SET status=?,result=?,cancel_requested=? WHERE id=?',
                                (status, result, int(cancelling and status == 'result_unknown'), command))
            self.ledger.execute('UPDATE commands SET execution_stopped=? WHERE id=?', (int(status != 'result_unknown'), command))
            plan = self.suspension(member, plan_id) if plan_id else None
            if plan and plan['plan_id'] == plan_id:
                success = status in FINISHED
                completed = index + 1 if success else plan['completed']
                self.ledger.execute('UPDATE suspensions SET completed=? WHERE plan_id=?', (completed, plan_id))
                continuing = (success and plan['status'] == 'pending' and not plan['cancel_requested'] and
                              not cancelling and completed < len(plan['steps']))
                if continuing and not quiet and self.page and self.allow_wake(member, gen, epoch):
                    self._submit_step(member, plan['steps'][completed], plan_id, completed, gen, epoch)
                    terminal = False
                else:
                    reason = ('interrupted' if success and completed < len(plan['steps']) else
                              'completed' if success else status)
                    self.ledger.execute('UPDATE suspensions SET status=? WHERE plan_id=?',
                                        ('cancelled' if plan['cancel_requested'] else 'triggered', plan_id))
                    remaining = plan['steps'][completed if success else index + 1:]
                    result += f' 已确认完成 {completed}/{len(plan["steps"])} 步；'
                    if not success:
                        result += f'第 {index + 1} 步{ending}；'
                    result += '剩余未执行：' + ('、'.join(self._task(step) for step in remaining) or '无') + '。'
                    hold = plan['wake_condition'].get('hold') if isinstance(plan['wake_condition'], dict) else None
                    if reason == 'completed' and hold and not held and not plan['cancel_requested']:
                        # all done: she stays as she is for the time she said, and is woken once when it is up. Done
                        # as the home closed (quiet): the wait is kept all the same, and its time runs only once the
                        # home is open again (_come_home) -- Codex's review 11-10.
                        now = time.time()
                        self.ledger.execute('INSERT INTO suspensions(plan_id,member_id,intent_text,kind,steps,'
                                            'wake_condition,on_wake_intent,status,at,space) VALUES(?,?,?,?,?,?,?,?,?,?)',
                                            (uuid.uuid4().hex, member, plan['intent_text'], 'wait', '[]',
                                             json.dumps({'at': now + hold * 60}), plan['on_wake_intent'] or
                                             plan['intent_text'] or '保持' + f'{hold:g} 分钟', 'pending', now, space))
                        told = f' 照你说的保持 {hold:g} 分钟，到时候叫醒你。'  # (to her only, not to who saw it)
                        if not quiet:  # (closing: command_result tells it with the rest of the pause)
                            self._tell(member, now, '回报', result + told, gen + 1, space)
                        terminal = False
                    elif not quiet and not held:
                        self._wake_event(member, reason, {'plan_id': plan_id, 'command_id': command}, result,
                                         'body', 'plan:' + plan_id, gen + 1, epoch, dispatch, space=space)
            elif not quiet and not held:
                self._wake_event(member, 'completed' if status in FINISHED else status,
                                 {'command_id': command}, result, 'body', 'command:' + command, gen + 1, epoch, dispatch, space=space)
        self.happened('arrived' if status == 'arrived' else 'done', member, result,
                      target=payload.get('target', ''), perceivers=perceivers, gen=gen + 1,
                      space=space, observed=f'{self.label(member)}{task}' if status in FINISHED else '')
        homegather.finished(self, member, plan_id, index, status, detail, quiet)  # (told to who does it with her)
        if held:  # (never when quiet: nothing goes on, nobody is woken)
            self._replacement_due(member)
        elif terminal and dispatch and not quiet:
            self.dispatch_wakes(member)
        elif terminal and not quiet:
            self.brake(member, '院子页面回报有异常，结果已留存；待页面稳定并核对后再自动交代。', gen + 1)
        return {'id': command, 'status': status, 'result': result + told, 'accepted': True}

    def expire_commands(self, now=None):
        with self.lock:
            now = time.time() if now is None else now
            if self.page and now - self.page_seen >= self.command_timeout:  # the window went without a word
                self.leave_home('lost', at=self.page_seen)
            for (command,) in self.ledger.execute("SELECT id FROM commands WHERE status='submitted' AND deadline<=?", (now,)).fetchall():
                self._finish_command(command, 'result_unknown', '等待页面回报超时，是否执行完成未知。', dispatch=False)

    def logged(self, kind, who, what, target='', place=None, perceivers=None, at=None):
        """Only the yard's ledger: what happened and what the yard worked out each one perceived, nothing in anyone's
        own net and nobody woken (user 2026-11-07: the members are not connected yet; what they never lived through
        must not become their memory, and nothing may pile up waiting for a waking that does not come). -> its id."""
        at = time.time() if at is None else at
        with self.lock:
            row = self.ledger.execute('INSERT INTO events(at,kind,who,what,target,place,perceived) VALUES(?,?,?,?,?,?,?)',
                                      (at, kind, who, scrub(what), target, json.dumps(place),
                                       json.dumps(perceivers or {}, ensure_ascii=False))).lastrowid
            self.ledger.commit()
            return row

    def recent(self, count=50):
        """The newest ledger lines (developer view): [(id, at, kind, who, what, target, perceived)]."""
        with self.lock:
            return [(i, at, k, w, t, tg, json.loads(p or '{}')) for i, at, k, w, t, tg, p in self.ledger.execute(
                'SELECT id, at, kind, who, what, target, perceived FROM events ORDER BY id DESC LIMIT ?', (int(count),))]

    def net(self, member, space=None):
        """Her home net: a memory net of her own, cut at 10-minute pauses; her page and notes are the work one's."""
        with self.lock:
            space = self.space_of(member) if space is None else space
            key = (member, space) if self.own_root is not None else member
            folder = self.folder / 'by-work' / (space or 'unassigned') / member if self.own_root is not None else self.folder / member
            if key not in self.nets:
                net = MemoryNet(folder, self.protector)
                net.gap_seconds = RULER
                with net.lock:
                    net.db.executescript(_TABLES)
                    if 'gen' not in {r[1] for r in net.db.execute('PRAGMA table_info(home_pending)')}:
                        net.db.execute('ALTER TABLE home_pending ADD COLUMN gen INTEGER NOT NULL DEFAULT 0')
                    net.db.commit()
                if self.own_root is not None and space:
                    own.bind(net, self.own_root, False, space, existing_work=self.work_spaces())
                if self.models is not None:
                    from .caretaker import Caretaker
                    keeper = Caretaker(net, self.models)
                    keeper.chapters.online = self.writer
                    keeper.start()
                    self.keepers[key] = keeper
                self.nets[key] = net
            return self.nets[key]

    def _db(self, member):
        return self.net(member).db

    # ----- what happened -------------------------------------------------------------------------------------------
    def happened(self, kind, who, what, target='', place=None, perceivers=None, at=None, gen=0, perceived=None, audience=(),
                 apart=False, space=None, observed=None):
        """Keep perceptions; user broadcasts wake their audience, camera countdowns respect focus (apart: homeuser's)."""
        at = time.time() if at is None else at
        perceived = json.dumps(perceived if perceived is not None else perceivers or {}, ensure_ascii=False)
        audience = set(audience) if (kind, who) in (('say', 'user'), ('camera', 'world')) else set()
        perceivers = {**(perceivers or {}), **dict.fromkeys(audience, '听清' if kind == 'say' else '听见')}
        unseen = perceivers.get(target) != '看见'
        if kind == 'touched' and target:
            perceivers[target] = '感觉到'  # felt even from behind; who it was only if she saw
        elif kind == 'addressed' and target and target not in perceivers:
            perceivers[target] = '听见'  # spoken to: heard whatever way she faces
        with self.lock:
            self.ledger.execute('INSERT INTO events(at,kind,who,what,target,place,perceived) VALUES(?,?,?,?,?,?,?)',
                                (at, kind, who, scrub(what), target, json.dumps(place), perceived))
            self.ledger.commit()
            if who not in ('user', 'world') and (kind in ('say', 'act', 'addressed') or kind in FINISHED):
                self.net(who, space).record('ai', what, member=who)  # what she said or did: hers, in her own net
            woken = [who] if kind in FINISHED else []
            for member, how in perceivers.items():
                # 听清: close by (the yard says within 3 m, no wall) she hears the words themselves (user 11-07)
                clear = how == '听清'
                how = '听见' if clear else how
                if member == who or how not in ('看见', '听见', '感觉到') or (apart and member == target):
                    continue
                if kind == 'stared' and how != '看见':
                    continue  # looked at from where she cannot see: she does not know
                name = self.label(who)
                voice = kind in ('say', 'addressed')
                if self.own_root is not None and voice and who not in ('user', 'world') \
                        and self.space_of(who) != self.space_of(member):
                    if how != '看见':
                        continue
                    text = f'{name}在说话'
                elif observed is not None:
                    if how != '看见' or not observed:
                        continue
                    text = observed
                elif how == '感觉到' and unseen:
                    text = what.replace(name, '有人', 1)
                elif target == member or (clear and voice) or kind == 'camera':
                    text = what
                elif voice and how == '看见':
                    text = f'{name}在说话，听不见'  # seen talking, the words not heard: only that she talks (11-10)
                elif how != '听见':
                    text = what
                else:
                    text = f'{name}在说话，听不清' if kind in ('say', 'addressed') else '附近有动静'
                self._tell(member, at, how, text, gen, self.space_of(member))
                if member in audience and (who == 'user' or self._may_wake(member, who)) or (
                        ((kind in ('addressed', 'touched', 'stared') and target == member) or kind == 'weather') and self._may_wake(member, who)):
                    woken.append(member)
            return sorted(set(woken))

    def _may_wake(self, member, who):
        """Not while she is focused, unless it is one she named (her alarm and her own endings always wake her)."""
        row = self._db(member).execute('SELECT focus FROM home_plan WHERE id=1').fetchone()
        return not (row and row[0]) or who in json.loads(row[0])

    # ----- her plan and alarm ----------------------------------------------------------------------------------------
    def plan(self, member, step=None, next_step=None, after_minutes=None, now=None, focus=None):
        """With step: her new plan (this step, the next, how long until it): the alarm replaces the old one. focus: she
        asked not to be woken meanwhile except by these (e.g. ['user']). -> the plan as she wrote it."""
        net = self.net(member)
        with self.lock, net.lock:
            if step is not None:
                now = time.time() if now is None else now
                if after_minutes not in (None, ''):
                    try:
                        seconds = float(after_minutes) * 60
                    except (ValueError, TypeError):
                        raise ValueError('等待分钟数必须是大于零的数字。') from None
                    alarm = now + seconds
                    updated = self.wait(member, str(step), str(next_step or step), at=alarm, now=now)
                else:
                    alarm, updated = None, self.cancel(member)
                if updated.get('cancellation_pending'):
                    raise ValueError(updated['message'])
                net.db.execute('INSERT OR REPLACE INTO home_plan(id,step,next,alarm,at,focus) VALUES(1,?,?,?,?,?)',
                               (str(step)[:1000], str(next_step or '')[:1000], alarm, now,
                                json.dumps(list(focus)) if focus is not None else None))
                written = f'（打算）这一步：{step}' + (f'；下一步：{next_step}' if next_step else '')
                net.record('ai', written, member=member)  # her plan is her own words too
            row = net.db.execute('SELECT step, next, alarm, at FROM home_plan WHERE id=1').fetchone()
        plan = self.suspension(member)
        if plan and (not row or plan['at'] > row[3]):
            return ((plan['intent_text'] or '（未提供打算原话）') + ('\n醒来打算：' + plan['on_wake_intent'] if plan['on_wake_intent'] else '') +
                    '\n挂起状态：' + {'pending': '等待中', 'triggered': '条件已到', 'replaced': '已替换', 'cancelled': '已取消'}[plan['status']])
        if not row:
            return ''
        step, nxt, alarm, at = row
        when = f'（{round((alarm - at) / 60)} 分钟后）' if alarm else ''
        return f'这一步：{step}' + (f'\n下一步：{nxt}{when}' if nxt else '')

    def due(self, now=None):
        """The members whose alarm has rung; each rings once."""
        now = time.time() if now is None else now
        rung = set()
        with self.lock:
            with self.ledger:
                for plan_id, member, condition, intent, space in self.ledger.execute(
                        "SELECT plan_id,member_id,wake_condition,on_wake_intent,space FROM suspensions "
                        "WHERE kind='wait' AND status='pending' AND cancel_requested=0").fetchall():
                    at = json.loads(condition).get('at')
                    if at is not None and at <= now and (self.own_root is None or space in self.work_spaces()):
                        self.ledger.execute("UPDATE suspensions SET status='triggered' WHERE plan_id=?", (plan_id,))
                        self._wake_event(member, 'time_due', {'plan_id': plan_id, 'at': at},
                                         '你自己定的时间到了；原先打算：' + intent, 'timer', 'plan:' + plan_id, space=space)
                        rung.add(member)
            for member, net in (list(self.nets.items()) if self.own_root is None else ()):
                with net.lock:
                    row = net.db.execute('SELECT alarm,at,next FROM home_plan WHERE id=1').fetchone()
                    if row and row[0] and row[0] <= now:
                        # New ledger entries are authoritative; an old display mirror must not ring again after a crash.
                        if not self.ledger.execute('SELECT 1 FROM suspensions WHERE member_id=? LIMIT 1', (member,)).fetchone():
                            with self.ledger:
                                self._wake_event(member, 'time_due', {'legacy_at': row[1], 'at': row[0]},
                                                 '你自己定的时间到了；原先打算：' + (row[2] or ''),
                                                 'timer', f'legacy:{member}:{row[1]}:{row[0]}')
                            rung.add(member)
                        net.db.execute('UPDATE home_plan SET alarm=NULL WHERE id=1')
        return sorted(rung)

    # ----- looks (user 2026-11-10: "等某件事" and the overturn marks went -- nothing ever called them) ---------------
    def looked(self, member, text, image=None):
        """She chose to take a good look: her own words of it, and the picture only then (11-07)."""
        net = self.net(member)
        original = net.record('ai', '（看了一眼）' + str(text)[:1000], member=member)
        with net.lock:
            net.db.execute('INSERT INTO home_looks(at,original,image) VALUES(?,?,?)', (time.time(), original, image))
        return original

    # ----- waking ----------------------------------------------------------------------------------------------------
    def take_pending(self, member, now=None, *, with_batch=False):
        """Take receipts without waking anyone; with_batch returns (text, id) for record_input."""
        now = time.time() if now is None else now
        space = self.space_of(member)
        if self.own_root is not None and not space:
            return ('', None) if with_batch else ''
        net = self.net(member, space)
        with self.lock, net.lock:
            self.reconcile_delivery(member, space)
            rows = [(at, how, text, None) for at, how, text in
                    net.db.execute('SELECT at, how, text FROM home_pending ORDER BY id').fetchall()]
            net.db.execute('DELETE FROM home_pending')  # given now: kept from here on as the round's opening original
            events = self.ledger.execute("SELECT e.wake_event_id,e.at,e.result,e.route_id,e.source FROM wake_events e "
                                         'LEFT JOIN wake_deliveries d ON e.wake_batch_id=d.batch_id '
                                         "WHERE e.member_id=? AND e.space=? AND e.status='pending' AND d.batch_id IS NULL ORDER BY e.rowid", (member, space)).fetchall()
            for _, at, result, route, source in events:
                source = json.loads(source) if route == 'user' else None
                rows.append((at, source['how'] if source else '回家' if route == 'home' else '回报', result, source))
            merged = homeuser.merged(sorted(rows, key=lambda r: r[0]))
            # A cap on what piled up (user 2026-11-10): the newest PENDING_SHOWN of what she saw and heard; the yard's
            # answers to what she asked for (回报) are always given.
            # (Codex's review 11-10: only what she perceived can be left out; the yard's answers, what the closing
            # left her (家关上时), the reopening's note (回家) are always given; so is what the user did to her)
            small = [m for m in merged if m[1] in PERCEIVED and not m[4]]
            left = len(small) - PENDING_SHOWN
            if left > 0:
                dropped = {id(m) for m in small[:left]}
                merged = [m for m in merged if id(m) not in dropped]
            lines = ([f'- （更早还有 {left} 件小事，没列出）'] if left > 0 else []) + [
                f'- {_ago(now - at)}，{how}：{text}' + ('（持续了一阵）' if n > 2 else '（又一次）' if n == 2 else '')
                for at, how, text, n, _ in merged]
            text = scrub('\n'.join(lines))
            batch = None
            if events:
                with self.ledger:
                    batch = uuid.uuid4().hex
                    floor = net.db.execute('SELECT coalesce(max(id),0) FROM originals').fetchone()[0]
                    self.ledger.execute('INSERT INTO wake_deliveries VALUES(?,?,?,?,NULL,?)', (batch, member, floor, text, space))
                    self.ledger.executemany('UPDATE wake_events SET wake_batch_id=? WHERE wake_event_id=?',
                                            [(batch, event[0]) for event in events])
            return (text, batch) if with_batch else text

    def lately(self, member):
        """Her home words since the last bookmark reached (user 2026-11-10, Claude's report: the chapter going on was
        in no bookmark yet, and home has no recent chat to carry it): newest kept, LATELY_CHARS in all."""
        net = self.net(member)
        with net.lock:
            # the rounds a written bookmark covers (each chapter's first `written` ones) -- exactly those, never "all
            # before the newest covered one" (Codex's review 11-10: a later chapter written first hid an earlier one)
            covered = set()
            for chapter, written in net.db.execute("SELECT id, written FROM chapters WHERE title!='' AND written>0").fetchall():
                covered.update(r[0] for r in net.db.execute('SELECT round FROM chapter_rounds WHERE chapter=? ORDER BY round '
                                                            'LIMIT ?', (chapter, written)))
            rounds = [r[0] for r in net.db.execute("SELECT id FROM originals WHERE speaker='user' ORDER BY id")]
            # her own words only (thought, said, done, planned): what reached her was given once at its waking and she
            # answered it; giving it again would say it twice
            mine = [r[0] for r in net.db.execute("SELECT id FROM originals WHERE speaker='ai' ORDER BY id")]
        def round_of(i):  # the round a word of hers is in: the last waking input before it (None: before any)
            k = bisect.bisect_right(rounds, i)
            return rounds[k - 1] if k else None
        ids = [i for i in mine if round_of(i) not in covered]
        lines, used = [], 0
        for i in reversed(ids):
            text = ' '.join(str(net.care_original_text(i) or '').split())
            if not text:
                continue
            line = '- ' + (text[:LATELY_LINE] + '……' if len(text) > LATELY_LINE else text)
            if used + len(line) > LATELY_CHARS:
                break
            lines.insert(0, line)
            used += len(line) + 1
        return '\n'.join(lines)

    def waking(self, member, memory, now_view, reason, now=None, around=''):
        """What changes from one waking to the next (11-07, reordered 11-10): her memory, what she lived at home since
        the last bookmark, what she meant to do, what is in front of her and why she was woken, what is here. The
        unchanging part (homecall.instruction, places_for) goes before it. What reached her opens a round in her home
        net, as it was (names, not 我); around is in front of her this waking, not kept in her net."""
        plan = self.plan(member)
        lately = self.lately(member)
        pending, batch = self.take_pending(member, now, with_batch=True)
        seen = '\n'.join(p for p in [pending, now_view or '（看不清）',
                                     '叫醒你的是：' + (reason or '闹钟')] if p)
        self.record_input(member, seen, batch)
        self.dispatch_wakes(member)
        mine = lambda t: as_mine(t, [self.label(member)])  # noqa: E731  (what is about her reads 我)
        return ('【记忆】\n' + (memory or '（没有带来记忆）') +
                ('\n\n【刚才在家】\n' + mine(lately) if lately else '') +
                '\n\n【当前要做的事】\n' + (plan or '（还没有写下打算）') + '\n\n【眼前】\n' + mine(seen) +
                ('\n\n【这里】\n' + around if around else ''))

    def stop_keepers(self):
        """Her home nets' caretakers stop (before the models they share with the work nets are stopped)."""
        keepers, self.keepers = list(self.keepers.values()), {}
        for keeper in keepers:
            keeper.stop(save=False, timeout=5, stop_models=False)

    def close(self):
        self.stop_keepers()
        with self.lock:
            self.ledger.close()
            for net in self.nets.values():
                net.close()
