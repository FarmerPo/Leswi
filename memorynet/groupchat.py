"""The group chat engine: several AIs in one room, one shared memory net (DESIGN 8).

One round:
  1. record the user's words; the caretaker starts pre-lighting by meaning
  2. wait for pre-lighting at most `wait` seconds (user decision: 0.3 s; 0.5 s from 2026-10-29, when it also
     searches the user's line before and took 0.2-0.3 s), never longer
  3. every invited member gets: who it is, this turn's memories, the last few messages, the
     message itself, and the "本轮值得记的" instruction; all members are called at the same time
  4. each reply is split: what the user sees becomes an original; the notes go to the caretaker
A member that fails is reported and skipped; its failure is never recorded as something it said.
"""
import concurrent.futures
import contextlib
import contextvars
import copy
import os
import pathlib
import queue
import random  # kept: tests replace groupchat.random / threading / time / shutil / release (B1 boundary, section 3)
import shutil
import tempfile
import threading
import time

from . import build, chapters, life_leftover, mcp_list, own, release, relay, usage_ledger
from .caretaker import Caretaker
from .chat_continuity import Sessions
from .connectors import LABELS
from .paths import data_dir
from .accounting import Accounting
from .members import KeyStore, Registry, all_members, configure_work_member, mention_for
from .names import Names
from . import preview
from .local_model import LocalModels
from .gallery import Gallery, make_thumbnail
from .net import MemoryNet
from .spaces import Spaces
from .skills import LIFE_FOLDER as LIFE_SKILLS, Skills
from . import skills as skill_blocks
from .plugins import Plugins
from . import versions
from . import companion
from . import meet
from .model_choices import HOME_DEFAULT
from .attachments import SENT_SIDE, SHOWN, kept_files, safe_name
from .notes import hide_internals, split_notes, split_used, strip_tool_calls
# B1: the class is assembled from one parent per part. Names the tests import from here are re-exported.
from .prompt import AT_WORK, OLDER_MESSAGE_CHARS, VISIT, PromptMixin, _local, headed, said_at
from .rounds import RoundsMixin
from .jobs import JobsMixin
from .changes import ChangesMixin
from .projects import ProjectsMixin
from .slips import VISIT_LINES, SlipsMixin
from .pictures import PicturesMixin
from .routing import RoutingMixin
from .life import LifeMixin
from .life_delivery import _save_life_original, voice_failure_text
from .calls import CallsMixin
from .nohome import PRESENT as HOME_PRESENT, HomeMixin  # (the user build has no home: its names do nothing)
if HOME_PRESENT: from .homescene import HomeMixin  # noqa: E701,F811
from .progress_control import ProgressMixin
from .member_tasks import MemberTasksMixin
from . import progress

BUSY_CLOSING = '那个空间里还有成员在回答、改项目或画图，等它们结束再删除。'


class SpaceBusy(RuntimeError):
    """The caller may open another room without reusing the live one."""


def life_library(root):
    """The life area's own skill folder. The first time it is opened, the user's skills from the one shared library
    (as it was before roadmap 29) are copied into it with their approvals, so what the life area had stays; from then
    on each library keeps its own. The copy is made beside it and renamed into place: a stop halfway leaves no
    half-filled library, and the next opening simply copies again."""
    root = pathlib.Path(root)
    target = root / LIFE_SKILLS
    if target.is_dir():
        return target
    root.mkdir(parents=True, exist_ok=True)
    # Each opening owns its staging folder; another opening must never remove it mid-copy.
    temp = pathlib.Path(tempfile.mkdtemp(prefix=LIFE_SKILLS + '.', dir=root))
    try:
        old = root / 'skills'
        if old.is_dir():
            shutil.copytree(old, temp, dirs_exist_ok=True, ignore=shutil.ignore_patterns('__pycache__'))
        try:
            os.replace(temp, target)
        except OSError:  # the other room made it at the same moment
            if not target.is_dir():
                raise
    finally:
        shutil.rmtree(temp, ignore_errors=True)
    return target


# What a round was (round_stats.kind), for rounds from before it was kept: a change round left a build record.
ROUND_KIND = ("COALESCE(NULLIF(s.kind, ''), CASE WHEN EXISTS (SELECT 1 FROM builds b WHERE b.turn = s.turn AND b.member = s.member) "
              "THEN 'build' ELSE 'chat' END)")
# The header only offers what the engine really fulfils (fetch.py).
# The new architecture (chapters.py, 2026-10-31): the chat is the memory; bookmarks say where to look.
# Version 0.2 (user 2026-10-31: "醒来就记得"): no header over her memories; they are written as what she knows.
# The mechanism stays in the background from the user; from her it is not hidden any more (the window hides numbers
# and tags itself).
# User decision 2026-10-27: memory is evidence, not orders. The user decides what they want; facts about the
# world are checked with the member's own knowledge; the user's own creative settings are asked about first.
# Hard limits (files, sandbox, quotas, discretion) are enforced by the software, not by this text.


class GroupChat(ProgressMixin, MemberTasksMixin, PromptMixin, RoundsMixin, JobsMixin, ChangesMixin, ProjectsMixin, CallsMixin, LifeMixin, RoutingMixin, PicturesMixin, SlipsMixin, HomeMixin):
    def __init__(self, folder=None, members=None, models=None, wait=0.5, on_event=None, fetch_rounds=None, spaces=None, **caretaker_options):
        # Memory spaces: without an explicit folder, open the space the user was last in.
        self.spaces = spaces if spaces is not None or folder else Spaces(data_dir())
        self.members = members if members is not None else all_members(Registry(self.spaces.root) if self.spaces else None)
        if self.spaces and not folder:
            self.spaces.ensure_index()
        self.net = self._bind(MemoryNet(folder or self.spaces.folder()))
        self.space_id = self.spaces.state['current'] if self.spaces else ''  # the space this room has open
        self.sibling = None  # the live room across areas, if any
        self._room_group = [self]
        self.closed = False  # close_room(): its space was removed; its net is closed
        self.viewed = lambda: True  # is the user looking at this room right now (the window sets it)
        self.claude_chats = Sessions()
        self.codex_chats = Sessions()
        # Plugins and skills belong to the whole app, not to one space (plugins.py, skills.py).
        root = self.spaces.root if self.spaces else self.net.folder.parent
        # the keys plugins ask for sit with the members' own (the real app only; a test never reaches that folder)
        keys = KeyStore(prefix='plugin') if members is None else None
        self.plugins = Plugins(root / 'plugins', context={'members': self.members, 'data': root}, keys=keys)
        self.plugins.load()
        if members is None:  # the real app: AI members brought by plugins join the group
            self.members.update(self.plugins.members())
        self.mcp_root = root  # the old shared MCP list (mcp_list.py) and the cache; servers read again for every call
        self.pins = versions.Pins(root)  # model versions the user pinned (versions.py)
        self.default_models = {}
        self.model_options = {}
        power, pins, choices = build.load_power(root), self.pins.all(), self.pins.choices()
        for m, connector in self.members.items():
            configure_work_member(self, m, connector, power, pins, choices)
        self.names = Names(root)  # names and nicknames the user gave the members (names.py)
        self.mentions = {m: mention_for(m, c, self.names.words(m)) for m, c in self.members.items()}  # each member's own name pattern
        self.models, self.caretaker_options = models or LocalModels(), caretaker_options
        self.caretaker = Caretaker(self.net, self.models, online=self._online_writer,
                                   review=self._life_review_task(self.net), **caretaker_options)
        self.gallery = Gallery(self.net.folder / 'gallery', self.net.protector)
        self.shrinker = lambda raw: make_thumbnail(raw, SENT_SIDE)  # a taken picture is sent this small unless 原图 is asked
        self.wait = wait  # recent-chat and memory sizes are user settings stored in the container
        self.fetch_rounds = fetch_rounds  # None: the user's setting. Each fetch is one more call, so it is capped
        self.release_home = None  # None = the real app home; tests point it elsewhere
        self.on_event = on_event or (lambda kind, data: None)
        self.enabled = set(self.members)
        self.busy_lock = threading.RLock()
        self.draw_ready = threading.Condition(self.busy_lock)
        self.draw_queue = []
        self.busy = {}      # member -> the oldest active entry
        self.parallel_tasks = {}
        self.task_entries = contextvars.ContextVar('task_entries', default={})
        self.pending_calls = {}  # caller -> [(who, what, hop)]: 叫 人 waits until her own round ends
        # id -> (caller, who, what, card, space id): calls the chain limit stopped, until the user's one click. Each
        # keeps the space it was stopped in: it shows and goes out only there (found 2026-11-09: A's card sent in B).
        self.held_calls, self.discussions = {}, {}
        self.call_queue = queue.Queue()
        self.call_stop = threading.Event()
        self.call_worker = None
        self.call_workers = {}  # thread -> (member, hop) for each claimed handoff
        self.home_backend = None
        self.prepare_home = None  # the host can connect home memory without opening its window
        self.home_actions = []
        self.home_queues = {m: queue.Queue() for m in self.members}
        self.home_workers = {}
        self.home_running = set()
        self.home_efforts = {}  # (member, model) -> the efforts that model is known to take (home_effort_of); (member, None) -> Codex's catalog recommendation
        self.default_fits = {}  # member -> (when, the efforts her channel's default model takes) (model_choices.default_takes)
        # Per thread (each member's home worker keeps its own): whether this home round has already
        # left a suspension behind, so it does not send the body out twice in one round.
        self._home_marks = threading.local()
        self.cancels = {}   # member -> its own stop signal
        self.building = None  # the one member allowed to change the project right now
        self.file_claims = {}  # write owner -> canonical files; None means the whole project
        self.claim_queue = []  # assignments reserve their positions before starting workers
        self.project_claim_lock = threading.RLock()
        self.claim_activity = {}
        self.assignment_jobs = []
        self.relay = relay.Relay(self.net.folder / "relay.json")
        self.build_waiters = []
        self.release_pending = 0
        self.merge_lock = threading.RLock()  # checkpoints and merging a scoped working copy
        self.writers = {}  # member changing the project -> the others who changed it in the same time (_change)
        self.wrote = {}  # member -> whether her last finished round really changed files (a reader is not "mixed in")
        # Several projects per space (roadmap 20): each message and job keeps the project it came in with; claims,
        # queue tickets and writers remember theirs, so the same file name in two projects is not one lock.
        self._pin = threading.local()
        self.claim_roots, self.ticket_roots, self.writer_roots = {}, {}, {}
        self.quiet = set()  # user messages that only steer the software (nothing to remember from them)
        self.retry_waits = (3, 10)  # seconds before the 1st and 2nd retry of a chat call after a disconnect
        self.net.labels = {m: self.label(m) for m in self.members}
        self.net.reader_names = {m: self.names.words(m) for m in self.members}  # her names -> 我 (chapters.as_mine)
        # Companions (persona plugins) live in the life net; the work members everywhere else (companion.py).
        self.root = root
        self.pulse = companion.Pulse(root / 'companion.json')  # timings and private decisions when reaching out
        self.life_lock = threading.RLock()  # her message written into the life net vs. the user switching to it
        # life chats left with today's words not yet in a bookmark (life_leftover.py); shared by both rooms
        self.leftover = {'lock': threading.Lock(), 'timers': {}, 'writing': {}}
        self.peer_done = threading.Event()
        self.peer_done.set()
        self.peer_revision = 0
        self.looked = {}  # companion -> work memories she saw this round: (space name, id, title)
        self.guest_notes = {}  # (companion, user line id) -> what she wrote about herself in the work group, kept at home
        self.space_holds = 0  # work still reading or writing this space after its members are freed (life._holding_space)
        self.work_members, self.companions = self.members, {}
        self.companions = self._build_companions()
        if self.spaces:
            for member in self.companions:
                self.spaces.ensure_single(member, self.label(member))
        self.enabled |= set(self.companions)
        self._seat_members()
        # Two skill libraries (roadmap 29, user decision 2026-11-02, for privacy): the work library is shared by every
        # work space; the life area has its own, so nothing the life area asked for shows on the work side. Built-in
        # skills are in both. `skills` is the library of the room's own area.
        self.work_skills = Skills(root / 'skills', extra=self.plugins.skill_files)
        self.life_skills = Skills(life_library(root))
        self.meetings = meet.Book(root / 'meet.json')  # slips handed between the two areas (meet.py, MEETING.md)
        self.slips_telling = {}  # member -> slips whose "it came" was in her prompt this round (roadmap 31)
        self.skill_requests = {}  # id -> a member's request to use a skill that the user has not answered yet
        self.build_requests = copy.deepcopy(self.relay.snapshot().get('requests', {}))
        self.switch_requests = {}  # id -> a member judged the message is about another listed project (roadmap 25)
        self.switch_work = {}  # source card -> work shared by later cards referring to it
        self.drawing_vectors = {}  # (gallery folder, task) -> (its text, its vector), for finding drawings by meaning

    @property
    def skills(self):
        # The work library is one for every work space; each skill is ticked per space (user decision 2026-11-17).
        if self.in_life():
            return self.life_skills
        return self.work_skills.seen_from(self.space_id) if self.spaces else self.work_skills

    def mcp_servers_for(self, work, member, paid=True, *, editor_read=False):
        """The MCP servers for this call as the user ticked them now: mcp plugins, then the old mcp.json for the
        names no plugin took. Worked out again on every call, so a tick or untick needs no restart. A plugin the
        user turned off keeps its name too: an old entry moved into a plugin and then turned off stays off.
        paid=False: none that spends the user's money (a call nobody asked for: home, two members chatting)."""
        taken = self.plugins.mcp_taken()
        servers = {n: e for n, e in mcp_list.load(self.mcp_root).items() if n not in taken}
        # ticked per work space like the skills (2026-11-17); the life area keeps every one that is on
        space = self.space_id if getattr(self, 'spaces', None) and not self.in_life() else None
        servers.update(self.plugins.mcp_servers(space))
        servers = {n: e for n, e in servers.items() if paid or not e.get('paid')}
        return mcp_list.wanted(servers, work, member, editor_read=editor_read and 'godot-ai' in taken)

    def _sender(self, member):
        # a companion not in this room (her chat not open, not asked into this group) still sent through her own
        return self.members.get(member) or getattr(self, 'companions', {}).get(member)

    def model_of(self, member):
        """The model version behind the member's last answer, as far as its tool tells (recorded, never shown to it)."""
        c = self._sender(member)
        return str(getattr(c, 'last_model', None) or getattr(c, 'model', None) or '')[:80]

    def effort_of(self, member):
        c = self._sender(member)
        sent = getattr(c, 'sent_effort', None)  # a companion's: the effort her last request really went with
        return getattr(getattr(c, 'base', c), 'effort', '') if sent is None else sent

    def start(self):
        self.caretaker.start()
        self._relay_recovery_notice()
        threading.Thread(target=self._clear_leftovers, daemon=True).start()  # working copies a stop left behind
        self.resume_slips(at_start=True)  # a slip finished before Leswi closed: its goods go back now, once
        self._call_worker_start()
        return self

    def _relay_recovery_notice(self):
        if self.relay.recovered:
            text = '上次接力尚未完成，已标为待核实并停止。请检查改动与合回情况，再重新确认接力单；不会自动重跑。'
            self.keep_notice(text)
            self.on_event('notice', {'text': text})
            self.relay.recovered = False

    def close(self):
        rooms = self.open_rooms()
        if not rooms:
            return
        for room in rooms:
            room.stop_round(clear_requests=False)
        preview.stop()
        results = [room._close_on_exit() for room in rooms]
        if all(results):
            self.models.stop()
            for member in {id(c): c for c in [*self.work_members.values(), *self.companions.values()]}.values():
                getattr(member, 'close', lambda: None)()

    def stop_for_close(self):
        """The slow part of close_room, done first by a removal while nothing has moved yet (web_spaces)."""
        # Refused before anything is stopped: a refused removal keeps the room, and its relay must keep running
        # (Codex review 2026-11-23: the stop flag outlived the refusal and the companions' relay quit).
        with self.busy_lock:
            if self.busy or self.building or self.space_holds:
                raise RuntimeError(BUSY_CLOSING)
        if not self._stop_calls():
            self._resume_calls()
            raise RuntimeError('那个空间里还有一棒没停下，等一会儿再删除。')

    def close_room(self):
        """Close this room alone (its space is being removed): the members are shared and stay with the other one."""
        self.stop_for_close()  # at once when the removal already did it
        # A companion's own message or photo is written under life_lock and is not in busy: the
        # net closes only between two of them, and one already on its way finds the room closed (review 2026-11-17).
        with self.life_lock:
            # space_holds: a sticker, avatar or comparison still drawing writes this net when done (GPT review 2026-11-23).
            # closed is set under the same lock, so no new hold (_space_thread) starts between the check and the close.
            with self.busy_lock:
                refused = bool(self.busy or self.building or self.space_holds)
                if not refused:
                    self.closed = True
            if refused:  # something started between the first check and the stop
                self._resume_calls()
                raise RuntimeError(BUSY_CLOSING)
            self._detach_room()
            self.claude_chats.close()
            self.codex_chats.close()
            self.caretaker.wait_idle(15)
            self.caretaker.stop(save=True, stop_models=False)  # the models are shared with the other room
            self.net.close()

    def _bind(self, net):
        progress.recover(net)
        if not self.spaces:
            return net
        for space in self.spaces.all():
            if (self.spaces.root / space['folder']).resolve() == net.folder.resolve():
                net.calendar_chapters = space.get('kind') == 'life' and space.get('life') in ('single', 'group')
                if space.get('isolated'):  # connected to nothing (Spaces.set_isolated): it keeps its own, both ways
                    return net  # found in the real-conversation check 2026-10-31: notes crossed into and out of one
                # The first work bind snapshots only spaces that existed at upgrade.
                life = space.get('kind') == 'life'
                area = self.spaces.lives() if life else self.spaces.linked_work()
                return own.bind(net, self.spaces.root, life, space['id'], existing_work=[s['id'] for s in area],
                                sources=[(s['id'], self.spaces.root / s['folder']) for s in area])
        return net

    def room(self, space_id):
        """Open a space beside the active rooms. Each room owns its net and runs; settings and models are shared."""
        with life_leftover.opening(self, space_id):
            other = self._open_room(space_id)
        other.resume_slips()
        return other

    def _open_room(self, space_id):
        rooms = self.open_rooms()
        life = self.life_room()
        target_life = self.spaces.is_life(space_id)
        if any(room.space_id == space_id for room in rooms):
            raise RuntimeError('这个空间已经打开。')
        other = copy.copy(self)
        other.claude_chats = Sessions()
        other.codex_chats = Sessions()
        other.space_id = self.spaces.get(space_id)['id']
        other.net = self._bind(MemoryNet(self.spaces.folder(space_id)))
        other.peer_done = threading.Event()
        other.peer_done.set()
        other.peer_revision = 0
        other.caretaker = Caretaker(other.net, self.models, online=other._online_writer,
                                    review=other._life_review_task(other.net), **self.caretaker_options)
        other.gallery = Gallery(other.net.folder / 'gallery', other.net.protector)
        other.busy_lock, other.busy, other.cancels, other.building = threading.RLock(), {}, {}, None
        other.parallel_tasks = {}
        other.task_entries = contextvars.ContextVar('task_entries', default={})
        other.pending_calls, other.call_queue, other.call_stop = {}, queue.Queue(), threading.Event()
        other.held_calls, other.discussions = {}, {}
        other.home_queues = {m: queue.Queue() for m in self.members}
        other.home_workers, other.home_running = {}, set()
        other._home_marks = threading.local()
        other.call_worker, other.call_workers = None, {}
        other.draw_ready, other.draw_queue = threading.Condition(other.busy_lock), []
        other.file_claims, other.claim_queue, other.merge_lock, other.writers, other.wrote = {}, [], threading.RLock(), {}, {}
        other.claim_activity, other.build_waiters, other.release_pending = {}, [], 0
        other.assignment_jobs = []
        other.space_holds = 0
        other._lane_waiting = {}  # its own: copy.copy would share the dict (progress_control.lane_waiting)
        other._pin, other.claim_roots, other.ticket_roots, other.writer_roots = threading.local(), {}, {}, {}
        other.relay = relay.Relay(other.net.folder / "relay.json")
        other.quiet, other.looked, other.skill_requests = set(), {}, {}
        other.guest_notes, other.slips_telling, other._why_texts = {}, {}, {}
        other.build_requests = copy.deepcopy(other.relay.snapshot().get('requests', {}))
        other.switch_requests, other.switch_work = {}, {}
        other.viewed = lambda: True
        other.sibling = self._work_room() if target_life else life
        other._seat_members()
        self._room_group.append(other)
        if target_life:
            for work in (room for room in rooms if not room.in_life()):
                work.sibling = other
        elif life and life.sibling is None:
            life.sibling = other
        return other

    def space(self):
        space = self.spaces.get(self.space_id) if self.spaces else {'id': '', 'name': '', 'folder': str(self.net.folder)}
        if space.get('life') == 'single' and space['members'][0] in self.companions:
            space['name'] = self.label(space['members'][0])
        return space

    def switch_space(self, space_id):
        """Save and close this space's memory, open another one. Members and their logins stay."""
        if not self.spaces:
            raise RuntimeError('这个群聊没有空间列表。')
        self.spaces.get(space_id)
        with life_leftover.opening(self, space_id), self.busy_lock:
            if self.busy or self.building or self.space_holds:
                raise SpaceBusy('还有成员在回答、改项目或画图，等它们结束再切换空间。')
            if space_id == self.space_id:
                self.spaces.set_current(space_id)
                return self.space()
            if any(room.space_id == space_id for room in self.open_rooms() if room is not self):
                raise RuntimeError('这个空间已经在另一个窗口区域里开着。')  # one container is never opened twice
            if self.sibling and self.sibling.in_life() and self.spaces.is_life(space_id):
                raise RuntimeError('请在生活聊天的房间切换。')
            self.caretaker.wait_idle(15)  # let this space's caretaker finish writing what it was given
            self.caretaker.stop(save=True, stop_models=False)
            if self.in_life():
                life_leftover.left(self, self.space_id, self.net)
            # Under the net's lock (order: busy_lock, then net.lock): a window request still reading this space holds it.
            # Closed under its query, sqlite took the whole process down with an access violation (found 2026-11-12).
            with self.net.lock:
                self.net.db.close()
            self.net = self._bind(MemoryNet(self.spaces.folder(space_id)))
            self.caretaker = Caretaker(self.net, self.models, online=self._online_writer,
                                       review=self._life_review_task(self.net), **self.caretaker_options)
            self.gallery = Gallery(self.net.folder / 'gallery', self.net.protector)
            self.relay = relay.Relay(self.net.folder / "relay.json")
            self.build_requests = copy.deepcopy(self.relay.snapshot().get('requests', {}))
            self.switch_requests, self.switch_work = {}, {}  # its projects are another space's
            self._why_texts = {}
            self._relay_recovery_notice()
            self.caretaker.start()
            self.space_id = space_id
            self.spaces.set_current(space_id)
            self._seat_members()  # the life net has the companions, the work spaces the work members
            if self.in_life() and self.viewed():
                self.pulse.note('life', time.time(), chat=space_id)
        self.stop_talking()  # who she talked to there is not who she talks to here (user decision 2026-11-11)
        self._held_lines()  # handovers held for this space while it was closed: their cards show again
        self.follow_release()
        self.resume_slips()
        self._deliver_all_lane_waiting()
        return self.space()

    def label(self, member):
        if str(member).startswith('plugin:'):
            p = self.plugins.get(member[7:])
            return p['name'] if p else member[7:]
        # a companion has her name in work spaces too, and the work members theirs in the life area (settings there)
        whose = self.members.get(member) or getattr(self, 'companions', {}).get(member) or getattr(self, 'work_members', {}).get(member)
        return getattr(whose, 'label', None) or LABELS.get(member, member)

    def member_key(self, name):
        """The member key a name means (找谁 on a slip), or None when unknown.
        Matches the whole name against each member's own call pattern (original name, label, names, nicknames)."""
        name = ' '.join(str(name or '').split())
        if not name:
            return None
        for key in self.members:
            if self.mentions.get(key) and self.mentions[key].fullmatch(name):
                return key
        return None

    def drawers(self):
        """Who can draw right now, the user's default first; the user picks one on the 画图 card.
        A member that draws by itself counts only while the plugin naming it is on; a drawing plugin of its own is
        'plugin:<id>'."""
        listed = self.plugins.all()  # read once per call
        engines = self.plugins.engines('draw', listed)
        named_by_plugin = {p['member'] for p in listed if p['capability'] == 'draw' and p['member']}
        work = getattr(self, 'work_members', self.members)  # drawing members, also when a companion asks from the life net
        out = []
        for pid, engine in engines.items():
            member = getattr(engine, 'member', None)
            if member:
                if member in work and member in self.enabled:
                    out.append(member)
                continue
            try:
                ok = engine.available()[0]
            except Exception:
                ok = False
            if ok:
                out.append('plugin:' + pid)
        # members that draw without any plugin claiming them (e.g. an API member with an image model)
        out += [m for m in work if m in self.enabled and getattr(work[m], 'can_draw', False) and m not in named_by_plugin]
        out = list(dict.fromkeys(out))
        default = self.net._meta('default_drawer')
        if default in out:
            out.remove(default)
            out.insert(0, default)
        return out

    # ----- model versions (versions.py): the member is never told; the developer view says it -------------
    def note_model(self, member, model):
        changed = versions.note_model(self.net, member, model)
        if changed and self.developer_mode():
            old, new, big = changed
            if big:
                self.on_event('notice', {'text': f'{self.label(member)} 的模型从 {old} 换成了另一家的 {new}。'})
            else:
                self.on_event('notice', {'text': f'{self.label(member)} 的版本已更新为 {new}（原来是 {old}）。'})
        return changed

    def pin_model(self, member, model):
        """Pin (or with '' unpin) a member's model version. Takes effect from her next answer."""
        self.set_model_choice(member, model, '')

    def member_models(self, member):
        from .model_choices import available, default_efforts, option
        conn = self.work_members.get(member)
        if conn is None or member in self.companions or not hasattr(conn, 'model'):
            raise ValueError('这个成员暂不支持单独选择模型。')
        choices = available(conn)
        current = str(getattr(conn, 'model', '') or '')
        if current and not any(c['model'] == current for c in choices):
            choices.append(option(current))
        self.model_options[member] = choices  # (the fresh list, so finding Codex's default does not ask again)
        self.default_fits.pop(member, None)
        # the channel default shows the efforts of the model it answers with (user 2026-12-10: the user build pins none)
        choices.insert(0, dict(option('', label='使用渠道默认模型'),
                               efforts=default_efforts(self, member, conn, choices)))
        home = self.pins.choices().get(member, {}).get('home_effort')
        return {'models': choices, 'model': self.pins.all().get(member, ''),
                'effort': getattr(conn, 'effort', ''), 'label': self.label(member),
                'home_effort': HOME_DEFAULT if home is None else home}

    def home_effort_of(self, member):
        """Her effort at home (user 2026-11-10): the one chosen for home, else low -- sent only if her current model is
        known to take it, '' (the channel's default) otherwise. A model's efforts are looked up once and kept."""
        from .model_choices import home_effort, known_efforts
        efforts = known_efforts(self, member, self.members.get(member))
        return '' if efforts is None else home_effort(self.pins.choices().get(member), efforts)

    def companion_effort_of(self, member):
        """A companion's effort (user 2026-12-07): the lowest that still thinks on the borrowed member's model."""
        from .model_choices import known_efforts, lowest_effort
        efforts = known_efforts(self, member, self.work_members.get(member))
        return '' if efforts is None else lowest_effort(efforts)

    def set_model_choice(self, member, model, effort, validate=False, home_effort=None):
        if member in self.companions:
            raise ValueError(f'{self.label(member)} 用的是借来的模型，请固定她借用的那个成员的版本。')
        if member not in self.work_members or not hasattr(self.work_members[member], 'model'):
            raise ValueError('这个成员不能固定模型版本。')
        if not isinstance(model, str) or not isinstance(effort, str) or len(model) > 80 \
                or not (home_effort is None or isinstance(home_effort, str)):
            raise ValueError('模型或思考强度格式不正确。')
        model = model.strip()
        if validate:
            choice = next((c for c in self.model_options.get(member, []) if c['model'] == model), None)
            allowed = [''] + [e['value'] for e in choice['efforts']] if choice else []
            if choice is None or effort not in allowed or (home_effort is not None and home_effort not in allowed):
                raise ValueError('这个模型或思考强度不受当前渠道支持，请重新打开设置。')
        conn = self.work_members[member]
        rooms = self.open_rooms()
        with self.life_lock, contextlib.ExitStack() as stack:
            for room in sorted(rooms, key=id):
                stack.enter_context(room.busy_lock)
            if any(any(room.members.get(m) is conn or getattr(room.members.get(m), 'base', None) is conn
                       for m in room.busy) for room in rooms):
                raise ValueError('这个成员正在回答，请等它忙完后再切换。')
            self.pins.set(member, model, effort, home_effort=home_effort)
            for room in rooms:
                room.default_fits.pop(member, None)
            conn.model = model or self.default_models.get(member)
            conn.pinned = self.pins.chosen(member) is not None
            conn.effort = effort

    def forget_model_choice(self, member):
        """She changed how she connects (key or sign-in): the model, effort and model lists known for the old way may not
        exist on the new one, so all of it goes, on disk and in both open rooms; her next answer uses the channel default."""
        self.pins.clear(member)
        for room in self.open_rooms():
            room.model_options.pop(member, None)
            room.default_fits.pop(member, None)
            for k in [k for k in room.home_efforts if k[0] == member]:
                room.home_efforts.pop(k, None)
            conn = room.work_members.get(member)
            if conn is not None and hasattr(conn, 'model'):
                conn.model = room.default_models.get(member)
                conn.pinned = False
                if hasattr(conn, 'effort'):
                    conn.effort = ''

    def power_members(self):
        """Work members that can be given maximum permissions in change rounds, and whether it is on. Codex has her own
        switch like everyone (user 2026-11-22; it was fixed on before). Companions are never here: they get no project."""
        return {m: {'on': bool(getattr(c, 'max_power', False))}
                for m, c in self.work_members.items() if hasattr(c, 'max_power') and getattr(c, 'can_change_files', True)}

    def set_power(self, member, on):
        if member not in self.power_members():
            raise ValueError('这个成员没有可以切换的最大权限。')
        build.save_power(self.root, member, on)
        self.work_members[member].max_power = bool(on)

    def set_all_power(self, on):
        """The one button in the window: every work member at once (user decision 2026-10-27; 大肥鱼 is never included)."""
        for m in self.power_members():
            build.save_power(self.root, m, on)
            self.work_members[m].max_power = bool(on)
        return self.power_on()

    def power_on(self):
        """The window's one button: on when every switchable member has it on. Only the button; who works with full
        permissions is decided per member (power_of)."""
        switchable = [v['on'] for v in self.power_members().values()]
        return all(switchable) if switchable else any(getattr(c, 'max_power', False) for c in self.work_members.values())

    def power_of(self, member):
        """Whether this member works with maximum permissions, by her own switch."""
        return self.power_members().get(member, {'on': False})['on']

    def compare_models(self, member, text, models):
        """Before upgrading (ROADMAP 换模型不割裂 5): the same question, with her usual memories and recent chat, answered by
        each model version side by side. Only usage is recorded; the answers never enter her memories or chat."""
        import copy
        if self.in_life():
            raise ValueError('在工作空间里比较：要用她平时的工作记忆和聊天。')
        base = self.work_members.get(member)
        if base is None or not hasattr(base, 'model'):
            raise ValueError('这个成员不能指定模型版本。')
        models = [str(m or '').strip() for m in models if str(m or '').strip()][:3]
        if len(models) < 2:
            raise ValueError('要填两个版本来比较。')
        memories = self.memory_for(member, text, stretch=False).text
        recent, _size = self.history()
        prompt = self.prompt(member, [member], text, memories, recent)

        def one(model):
            started = time.time()
            conn = copy.copy(base)
            conn.model = model
            if model != base.model:
                conn.effort = ''  # another model may not support the selected effort
            try:
                raw = Accounting(self.net, member, 'chat').send(conn, prompt, threading.Event())
                shown, _items, _p = split_notes(raw)
                shown, _used = split_used(shown)
                shown = skill_blocks.split(shown)[0]
                return {'model': model, 'actual': str(getattr(conn, 'last_model', '') or model), 'text': hide_internals(shown),
                        'seconds': round(time.time() - started, 1)}
            except Exception as exc:
                return {'model': model, 'actual': '', 'error': str(exc)[:500], 'seconds': round(time.time() - started, 1)}
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(models)) as pool:
            return list(pool.map(one, models))

    def set_default_drawer(self, drawer):
        if drawer not in self.drawers():
            raise ValueError('现在没有这个画图方式。')
        self.net._set_meta('default_drawer', drawer)

    def transcript(self, limit=30):
        """For the window: the last messages as (member or None for the user, text)."""
        with self.net.lock:  # a member's private thinking is hers: the window shows it only in developer mode
            rows = self.net.db.execute('SELECT id, speaker, member FROM originals WHERE session!=? OR ? ORDER BY id DESC LIMIT ?',
                                       (chapters.PRIVATE, int(self.developer_mode()), limit)).fetchall()
        out = []
        for row in reversed(rows):
            text = self.net.care_original_text(row['id'])
            if text is not None:
                out.append((None if row['speaker'] == 'user' else row['member'],
                            text if row['speaker'] == 'user' else strip_tool_calls(text)))
        return out

    def _history_item(self, row, original, *, brief=False):
        user = row['speaker'] == 'user'
        text = original['text']
        item = {key: row[key] for key in ('id', 'member', 'session', 'created', 'lane', 'model')}
        item.update(member=None if user else row['member'], text=text if user else strip_tool_calls(text),
                    route=self.dispatch_history(row['id'], brief=brief) if user and not self.in_life() else '')
        if 'bubbles' in original: item['bubbles'] = [strip_tool_calls(part) for part in original['bubbles']]
        if failure := voice_failure_text(original.get('voice_reply')):
            item['voice_failure'] = failure
        if original.get('prompt_details') is not None:
            item['prompt_details'] = original['prompt_details']
        if row['session'] == chapters.DECISION and (card := original.get('decision')):
            item['decision'] = self.decision_view(row['id'], card)
        if not user and (card := original.get('question_card')) and self.space().get('life') != 'single':
            item['question_card'] = self.question_card_view(row['id'], row['lane'], card)
        return item

    def history_page(self, view='all', before=None, limit=50, lane=None, *, brief=False):
        """For the side history: one page of messages, newest first.
        view: 'all', a member id (only what that member said), or 'joint' (agreed conclusions).
        lane: only one side thread's ('' the main one; the chat under its tab); None: every lane, each item saying its own."""
        where, args = ([], []) if lane is None else (['lane=?'], [str(lane)])
        if not self.developer_mode():  # a member's private thinking in a joint round is hers (user decision 2026-10-31)
            where.append('session!=?')
            args.append(chapters.PRIVATE)
        if view == 'joint':
            where.append("speaker='ai' AND session IN (?,?)")
            args.extend((chapters.JOINT, chapters.DECISION))
        elif view != 'all':
            where.append("speaker='ai' AND member=?")
            args.append(view)
        if before:
            where.append('id<?')
            args.append(int(before))
        sql = 'SELECT id, speaker, member, session, created, model, lane FROM originals' + (' WHERE ' + ' AND '.join(where) if where else '')
        with self.net.lock:
            rows = self.net.db.execute(sql + ' ORDER BY id DESC LIMIT ?', args + [int(limit)]).fetchall()
        return [self._history_item(row, original, brief=brief) for row in rows if (original := self.net.care_original(row['id']))]

    def spoken_members(self):
        """Who the side history's speaker list offers: the members who said something in this space, removed ones
        included (user 2026-12-09: a fixed list showed GPT to a new user who never connected it and lost her removed
        Gemini). Current members first in their order, then the rest by when they first spoke. Reads only new rows.
        Follows history_page's rule: outside developer mode, private drafts don't count (review 2026-12-10: a member
        who only wrote drafts was offered and showed nothing). Likewise a companion reply whose first bubble is not out
        yet is not counted (care_original hides it); it counts once a bubble goes out, which moves the delivery revision
        and so reads every row again (review 2026-12-10: she was listed and her history was empty)."""
        with self.net.lock:
            cache = self.__dict__.setdefault('_spoken_cache', {})
            revision = getattr(self.net, 'life_delivery_revision', 0)
            if cache.get('net') is not self.net or cache.get('life_revision') != revision:
                cache.clear()
                cache.update(net=self.net, life_revision=revision, upto=0, first={}, shown={})
            for r in self.net.db.execute("SELECT member, session, MIN(id) AS first, MAX(id) AS last FROM originals "
                                         "WHERE speaker='ai' AND id>? AND member IS NOT NULL AND member!='' "
                                         "AND NOT EXISTS (SELECT 1 FROM life_outbox WHERE original=originals.id AND shown=0) "
                                         "GROUP BY member, session", (cache['upto'],)).fetchall():
                for key in ('first',) if r['session'] == chapters.PRIVATE else ('first', 'shown'):
                    cache[key][r['member']] = min(cache[key].get(r['member'], r['first']), r['first'])
                cache['upto'] = max(cache['upto'], r['last'])
            first = dict(cache['first' if self.developer_mode() else 'shown'])
        order = [m for m in self.members if m in first]
        return order + sorted((m for m in first if m not in self.members), key=first.get)

    SEARCH_MAX = 200  # results the side history shows for one search, newest first

    def search_history(self, query, view='all', *, brief=False):
        """For the side history's search box (user 2026-11-17, "like Ctrl+F"): every message holding the words exactly,
        letter case aside, newest first, with what history_page would show for the same view. The page used to find
        only what was already loaded. Words are kept once read: originals are only ever appended, so a later search
        reads only the new ones."""
        needle = (query or '').strip().lower()
        if not needle:
            return []
        # The window server answers on many threads: reading new rows, appending them and moving upto happen under
        # one lock, or two overlapping searches each append the same rows (found by review 2026-11-17).
        with self.net.lock:
            cache = self.__dict__.setdefault('_search_cache', {})
            if cache.get('net') is not self.net or cache.get('life_revision') != getattr(self.net, 'life_delivery_revision', 0):
                cache.clear()
                cache.update(net=self.net, rows=[], upto=0, life_revision=getattr(self.net, 'life_delivery_revision', 0))
            new = self.net.db.execute('SELECT id, speaker, member, session, created, model, lane FROM originals WHERE id>? ORDER BY id',
                                      (cache['upto'],)).fetchall()
            for r in new:
                if original := self.net.care_original(r['id']):
                    text = original['text']
                    cache['rows'].append(dict(r, text=text if r['speaker'] == 'user' else strip_tool_calls(text),
                                              prompt_details=original.get('prompt_details'), decision=original.get('decision')))
                cache['upto'] = r['id']
            rows = list(cache['rows'])
        private = not self.developer_mode()
        out = []
        for r in reversed(rows):
            if private and r['session'] == chapters.PRIVATE:
                continue
            if view == 'joint' and not (r['speaker'] == 'ai' and r['session'] in (chapters.JOINT, chapters.DECISION)):
                continue
            if view not in ('all', 'joint') and not (r['speaker'] == 'ai' and r['member'] == view):
                continue
            if needle in r['text'].lower():
                out.append(self._history_item(r, r, brief=brief))
                if len(out) >= self.SEARCH_MAX:
                    break
        return out

    # The judge of overturns was removed 2026-10-31 (user: "撤掉裁判"): the online bookmark writer judged 6 of 8 right in a
    # blind comparison against the words, the local model 2 of 57.
    ONLINE_WRITERS = ('deepseek', 'gpt', 'claude', 'codex')  # stable tie order; actual subscription channels go first
    WRITE_SECONDS = 240     # one bookmark call at most; past this it is given up (and tried again later)
    READY_SECONDS = 600     # how long "this member is connected" is believed before it is asked again

    def _writer_ready(self, m):
        """Connected (logged in, key filled), asked of the member itself and remembered a while (asking a CLI starts
        a process). Found 2026-10-31: only the kind of member was checked, so with nobody logged in the local model
        never took over and no bookmark was ever written."""
        cache = self.__dict__.setdefault('_ready', {})
        now = time.monotonic()
        if m in cache and now - cache[m][1] < self.READY_SECONDS:
            return cache[m][0]
        try:
            ok = bool(self.work_members[m].status()[0])
        except Exception:
            ok = False
        cache[m] = (ok, now)
        return ok

    def _writers(self, life=None):
        """Who may write this room's bookmarks, in order. The life area: only the models its own companions borrow
        (what is said there is never sent to a model they do not use, user decision 2026-10-31).
        life: a life chat's bookmark written after the room has left it (life_leftover.py)."""
        if self.in_life() if life is None else life:
            borrowed = {getattr(c.persona, 'model_member', '') for c in self.companions.values()}
            order = [m for m in self.ONLINE_WRITERS if m in borrowed]
        else:
            order = [m for m in self.ONLINE_WRITERS if m in self.enabled]
        from .bookmark_writer import subscription
        able = [m for m in order if getattr(self.work_members.get(m), 'writes_bookmarks', False) and self._writer_ready(m)]
        return sorted(able, key=lambda m: not subscription(self.work_members[m]))

    def _answering(self):
        """The members answering the user right now, in this room and the other one; a companion counts as the model
        she borrows."""
        busy = set()
        for room in self.open_rooms():
            for m in room.busy_members():
                busy.add(m)
                persona = getattr(room.companions.get(m), 'persona', None)
                if persona is not None:
                    busy.add(persona.model_member)
        return busy

    def _online_writer(self, prompt, cancel=None, *, net=None, life=None):
        """A fresh bookmark request: current model, lowest confirmed thinking effort, subscription channels first.
        net/life keep a chat we have left on its own ledger and original privacy boundary."""
        from .bookmark_writer import write
        return write(self, prompt, cancel, net=net, life=life)

    # ----- the life net (companion.py): companions there, work members in the work spaces --------------
    def in_life(self):
        return bool(self.spaces) and self.spaces.is_life(self.space_id)

    def _seat_members(self):
        """Who is present here: companions in the life net, work members everywhere else (plus a companion the user
        asked in: chat only there, and she sees only the work net there)."""
        joined = {p: self.companions[p] for p in self.joins_work()}
        if self.in_life():
            roster = self.space()['members']
            self.members = {m: c for m, c in self.companions.items() if m in roster}
        else:
            excluded = self.space().get('excluded_work_members')
            work = {m: c for m, c in self.work_members.items() if m not in excluded} if excluded else self.work_members
            self.members = dict(work, **joined) if joined else work
        for member in self.members:
            self.home_queues.setdefault(member, queue.Queue())
        self._apply_names()
        self.mentions = {m: mention_for(m, c, self.names.words(m)) for m, c in self.members.items()}
        self.net.labels = {m: self.label(m) for m in self.members}
        self.net.reader_names = {m: self.names.words(m) for m in self.members}  # her names -> 我 (chapters.as_mine)

    def _apply_names(self):
        names = self.names.all()
        for m, c in list(self.work_members.items()) + list(getattr(self, 'companions', {}).items()):
            if not hasattr(c, 'default_label'):
                c.default_label = c.label
            c.label = (names.get(m) or {}).get('name') or c.default_label

    def set_name(self, member, name, nicks=()):
        """The user names a member (names.py). Shown everywhere at once; both open rooms answer to it."""
        everyone = dict(self.work_members, **getattr(self, 'companions', {}))
        if member not in everyone:
            raise KeyError('没有这个成员。')
        others = {m: [getattr(c, 'default_label', c.label)] + self.names.words(m) for m, c in everyone.items()}
        saved = self.names.set(member, name, nicks, others)
        for room in self.open_rooms():
            room._seat_members()
        return saved

    def busy_members(self):
        with self.busy_lock:
            return dict(self.busy)

    @contextlib.contextmanager
    def _task_scope(self, entries):
        token = self.task_entries.set(entries)
        try:
            yield
        finally:
            self.task_entries.reset(token)

    def _task_entry(self, member):
        entries = self.task_entries.get()
        if member in entries:
            return entries[member]
        return self.busy.get(member)

    def _task_lane(self, entry):
        return chapters.entry_lane(self.net, entry)

    def _live_tasks(self, member):
        primary = self.busy.get(member)
        return ((primary,) if primary is not None else ()) + tuple(self.parallel_tasks.get(member, {}).values())

    def _execution_entry(self, member, eid):
        return next((entry for entry in self._live_tasks(member) if entry.get('execution_id') == eid), None)

    def _record_finished_interjection(self, text, lane, attachments):
        """Only a complete set of files may acquire an append-only user message."""
        net = self.net
        folder = net.folder / 'attachments'
        folder.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder, ignore_cleanup_errors=True) as temp:
            staged = self._keep_attachments('pending', attachments, staging=pathlib.Path(temp))
            # Hold the same lock as record() from assigning the file names through the append.
            with net.lock:
                uid = net.db.execute('SELECT COALESCE(MAX(id), 0) + 1 FROM originals').fetchone()[0]
                installed = []
                try:
                    for path in staged:
                        target = folder / f"{uid}_{path.name.removeprefix('pending_')}"
                        installed.append(path.rename(target))
                    return _save_life_original(net, 'user', text, lane=lane, _flush_after_hooks=True)
                except BaseException:
                    for path in installed:
                        path.unlink(missing_ok=True)
                    raise

    def _keep_attachments(self, user_id, attachments, *, staging=None):
        return self._keep_files(user_id, kept_files(attachments), staging=staging)

    def _keep_files(self, original_id, files, net=None, *, staging=None):
        """Copies in this space's container folder, kept like the conversation itself (attachments, delivered files and
        drawn pictures): plain, through the space's data protector (user decision 2026-10-29: data sealed to the
        Windows account is lost for good after reinstalling Windows or changing the account). Sealing attachments
        was tried 2026-11-14 from a wrong task brief and taken back the same day at the user's word ("改回明文").
        net: another space's net (a companion's message written into the life net from elsewhere).
        staging: a private directory for files that do not yet have an original."""
        if not files:
            return []
        net = net or self.net
        folder = staging or net.folder / 'attachments'
        folder.mkdir(exist_ok=True)
        paths = []
        for i, (name, raw) in enumerate(files):
            path = folder / f'{original_id}_{i + 1}_{safe_name(name)}.mna'
            data = net.protector.seal(raw)
            written = path.write_bytes(data)
            if staging is not None and written != len(data):
                raise OSError('附件没有完整保存。')
            paths.append(path)
        return paths

    def files_for(self, original_id, *, net=None):
        """The files kept with one message: [{'index', 'name', 'image'}]."""
        folder = (self.net if net is None else net).folder / 'attachments'
        out = []
        for f in (folder.glob(f'{int(original_id)}_*.mna') if folder.is_dir() else []):
            _, index, name = f.stem.split('_', 2)
            out.append({'index': int(index), 'name': name, 'image': name.lower().endswith((*SHOWN, '.gif', '.webp'))})
        return sorted(out, key=lambda x: x['index'])

    def read_file(self, original_id, index, *, net=None):
        """(name, bytes) of one kept file."""
        net = self.net if net is None else net
        folder = net.folder / 'attachments'
        found = next(folder.glob(f'{int(original_id)}_{int(index)}_*.mna'), None) if folder.is_dir() else None
        if not found:
            raise KeyError('没有这个文件。')
        return found.stem.split('_', 2)[2], net.protector.open(found.read_bytes())

    def file_visible(self, original_id, member):
        with self.net.lock:
            row = self.net.db.execute('SELECT id, speaker, member, session FROM originals WHERE id=?', (int(original_id),)).fetchone()
        return bool(row and chapters.visible_rows(self.net, [row], member))

    # ----- what the software said in passing -----------------------------------------------------------------
    # Found 2026-10-29: publish failures and notices only flashed by in the window; after a reload they were gone, and
    # the member whose change failed to publish never heard of it (the user had to send screenshots).
    def keep_notice(self, text, kind='notice', member='', *, after=None, lane=None, english_text=None):
        """kind: notice | error. member: also tell her, once, the next time she is asked (notices_block)."""
        text = str(text or '').strip()
        if not text:
            return
        try:
            with self.net.lock:
                if after is None:
                    after = self.net.db.execute('SELECT COALESCE(MAX(id), 0) FROM originals WHERE ? IS NULL OR lane=?',
                                                (lane, lane)).fetchone()[0]
                self.net.db.execute('INSERT INTO notices(created, kind, text, member, after, told, lane, text_en) VALUES(?,?,?,?,?,?,?,?)',
                                    (time.strftime('%Y-%m-%d %H:%M:%S'), kind, text[:4000], member or '', after,
                                     0 if member else 1, lane, english_text[:4000] if english_text else None))
        except Exception:
            pass  # a note that could not be kept never stops what it is about

    def notices(self, limit=30, lane=None):
        """The latest notices for the window, oldest first: {id, created, kind, text, after}."""
        with self.net.lock:
            rows = self.net.db.execute(
                "SELECT n.id, n.created, n.kind, n.text, n.after, n.member FROM notices n "
                "LEFT JOIN originals o ON o.id=n.after "
                "WHERE ? IS NULL OR COALESCE(n.lane, CASE WHEN n.kind IN ('review_feedback','discussion_held','discussion_done','opened_item') "
                "THEN o.lane END, '')=? ORDER BY n.id DESC LIMIT ?",
                (lane, lane, int(limit))).fetchall()
        return [dict(r) for r in sorted(rows, key=lambda r: (r['after'], r['id']))]

    def _cancel(self, member, entry=None):
        with self.busy_lock:
            entry = self._task_entry(member) if entry is None else entry
            if entry is not None and 'cancel' in entry:
                return entry['cancel']
            return self._member_cancel(member)

    def _stop_member_tasks(self, member):
        self._member_cancel(member).set()
        for entry in self._live_tasks(member):
            self._cancel(member, entry).set()

    def _member_cancel(self, member):
        with self.busy_lock:
            return self.cancels.setdefault(member, threading.Event())

    def developer_mode(self):
        """Off by default: users see a companion that remembers, not the machinery behind it."""
        return bool(self.net.setting('dev_mode'))

    def log_error(self, member, stage, attempt, retried, exc):
        Accounting(self.net, member, stage).error(stage, attempt, retried, exc)

    def recent_errors(self, limit=30):
        with self.net.lock:
            return [dict(r) for r in self.net.db.execute('SELECT * FROM errors ORDER BY id DESC LIMIT ?', (limit,))]

    def recent_usage(self, limit=20):
        """The newest ledger rows as stored; developer mode only (the raw look before the display page, roadmap 74)."""
        if not self.developer_mode():
            raise ValueError('只有开发者模式能看原始用量记录。')
        with self.net.lock:
            if not getattr(self.net, 'usage_ready', False):
                usage_ledger.ensure(self.net.db)
                self.net.usage_ready = True
            return usage_ledger.latest(self.net.db, limit)

    def resume(self):
        """Where the memory stands when the app opens: what is lit, what is unfinished, when we last spoke."""
        with self.net.lock:
            last = self.net.db.execute('SELECT created FROM originals ORDER BY id DESC LIMIT 1').fetchone()
            # What was being talked about: the chapters lit last (chapters.py), not the old card lights.
            lit = self.net.db.execute(
                "SELECT c.id, c.title FROM chapter_light l JOIN chapters c ON c.id=l.chapter WHERE c.title!='' "
                'ORDER BY l.seq DESC LIMIT 6').fetchall()
        # No open tasks list any more: the group board went with the user's decision 2026-11-06.
        return {'last': last[0] if last else None, 'scene': '',
                'lit': [(r[0], r[1]) for r in lit], 'tasks': []}

    def stats_summary(self, last=None):
        """Per member: rounds, average sizes and time, how often it fetched, how often it was corrected."""
        where = f'WHERE turn > {int(self.net.turn) - int(last)}' if last else ''
        # A round the user stopped (or ended by closing Leswi) is not the member failing (user request 2026-10-28):
        # it is counted on its own, from the error log's "已停止".
        stopped = ("EXISTS (SELECT 1 FROM errors e WHERE e.turn = s.turn AND e.member = s.member AND e.text LIKE '已停止%')")
        # Chatting, changing the project and drawing take seconds vs minutes: their times are kept apart (user request 2026-10-28)
        times = ', '.join(f"sum(ok AND {ROUND_KIND} = '{k}') {k}_n, avg(CASE WHEN ok AND {ROUND_KIND} = '{k}' THEN seconds END) {k}_secs"
                          for k in ('chat', 'build', 'draw'))
        with self.net.lock:
            rows = self.net.db.execute(
                f'SELECT member, count(*) n, avg(prompt_chars) prompt, avg(sent_chars) sent, avg(seconds) secs, {times}, '
                f'avg(recent_count) recent_n, avg(recent_chars) recent_c, avg(memory_chars) mem, '
                f'avg(fetches > 0) fetch_rate, avg(fetches) fetches, avg(ok = 0 AND NOT {stopped}) fail_rate, '
                f'avg(ok = 0 AND {stopped}) stop_rate, avg(corrected) corrected_rate, '
                f'count(corrected) judged, avg(limit_hits > 0) limit_rate FROM round_stats s {where} GROUP BY member ORDER BY member').fetchall()
        return [dict(r) for r in rows]
