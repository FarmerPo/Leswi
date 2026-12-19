"""MemoryNet: the container. The chat itself is the memory (user decisions 2026-10-31): the original messages
(segments on disk, originals.py) with chapters and bookmarks over them (chapters.py), each member's own notes and
page, the standing agreements, and the group board. The old card net (nodes, roads, lighting, sinking) is gone
("以前的那个卡片这个功能完全删除，不留任何卡片在系统里").
The net is a plain database file on disk (net.db), and every change is written to it at once (user decision
2026-10-29). It used to be one encrypted box (net.mnc) held in memory and sealed again whole on every save: at 300k
memories a save took 7 s and the whole net sat in memory. The encryption protected little (any AI working inside
Leswi reads the net through it anyway) and got in the members' way; an encryption choice comes back in the release
version. A net still in the old box is converted the first time it is opened; the box is left untouched (a backup,
and what an older version opens if the user goes back to one).
AIs never get a file path; they go through this object, which has no "list everything" call.
"""
import datetime
import json
import os
import pathlib
import sqlite3
import threading
import weakref
from dataclasses import dataclass, field

from .originals import SEGMENT_SIZE, OriginalStore, digest
from .protect import data_protector, sealed
from .secret_scrub import scrub

FORMAT = 'memorynet-container'
VERSION = 1



SCHEMA = '''
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE originals(id INTEGER PRIMARY KEY, segment INTEGER NOT NULL, slot INTEGER NOT NULL, hash TEXT NOT NULL,
    speaker TEXT NOT NULL, member TEXT NOT NULL, session TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE access_log(id INTEGER PRIMARY KEY, turn INTEGER NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
    target TEXT NOT NULL, at TEXT NOT NULL);
'''


class QuotaExceeded(RuntimeError):
    pass


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')


# A layer above keeps tables of its own in the container (chapters, 2026-10-31): it makes them itself as the container
# opens, and registers that here when it is imported. So the lower layer never names the upper one (C1, 2026-11-10);
# a container opened before that layer was imported is filled in as soon as the layer arrives (OPEN below).
OPEN_HOOKS = []


def on_open(setup):
    """Let a layer above make its own tables in every container as it opens (chapters.ensure, C1). Registered once."""
    if setup not in OPEN_HOOKS:
        OPEN_HOOKS.append(setup)


# A layer above that must see an original the moment it is stored (lane_background, 12-14: a new side thread takes
# the main lane's background then and there, not when it first asks). Staged sends run these before the final flush.
RECORD_HOOKS = []


def on_record(hook):
    """hook(net, original, speaker, lane), once per original recorded. Registered once."""
    if hook not in RECORD_HOOKS:
        RECORD_HOOKS.append(hook)


# The containers already open in this process. A layer above that was not imported yet when one opened arrives later
# and finds it here, so it can fill in the tables it keeps there (chapters at import, C1 2026-11-10: a container opened
# first left standing/identity/search without their tables). Weak: a container that is done drops out by itself, and
# this file still never names the layer above.
OPEN = weakref.WeakSet()


def containers_open():
    """Every container open in this process (a layer above catches up with the ones opened before it arrived, C1)."""
    return list(OPEN)


@dataclass
class Context:
    """What one member receives for one turn."""
    text: str
    lit: list = field(default_factory=list)
    warm: list = field(default_factory=list)
    pinned: list = field(default_factory=list)
    lessons: list = field(default_factory=list)
    entries: list = field(default_factory=list)
    truncated: bool = False
    elapsed_ms: float = 0.0
    standing_overflow: int = 0


class MemoryNet:
    def __init__(self, folder, protector=None, read_quota=None, spread=4, read_only=False):
        """read_only: a copy in memory, never written back (a companion looking into a work net, exporting another
        space): nothing she reads there is lit, logged or connected on disk."""
        self.folder = pathlib.Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.protector = protector or data_protector()  # the user's data is not encrypted for now (protect.py)
        self._read_quota = read_quota  # None: the user's setting fetch_originals
        self.spread = spread          # strongest neighbours warmed per entry node
        self.read_only = read_only
        self.lock = threading.RLock()
        self.save_lock = threading.Lock()
        self.reads = {}
        self.file = self.folder / 'net.db'
        box = self.folder / 'net.mnc'
        if not self.file.exists() and box.exists() and not read_only:
            self._convert(box)
        fresh = not self.file.exists() and not box.exists()
        if read_only:
            self.db = sqlite3.connect(':memory:', check_same_thread=False, uri=True)
            if self.file.exists():
                source = sqlite3.connect(f'file:{self.file.as_posix()}?mode=ro', uri=True)
                source.backup(self.db)
                source.close()
            elif box.exists():  # not converted yet: read the old box, as before
                self.db.deserialize(self.protector.open(box.read_bytes()))
        else:
            # Every change on disk at once: autocommit, a write-ahead log, no wait on the disk per change.
            self.db = sqlite3.connect(self.file.resolve().as_uri(), uri=True, check_same_thread=False,
                                      isolation_level=None, timeout=10)
            self.db.execute('PRAGMA journal_mode=WAL')
            self.db.execute('PRAGMA synchronous=NORMAL')
        self.db.row_factory = sqlite3.Row
        if fresh:
            self.db.executescript(SCHEMA)
            self._set_meta('version', str(VERSION))
            self._set_meta('turn', '0')
            if not read_only:
                (self.folder / 'container.json').write_text(
                    json.dumps({'format': FORMAT, 'version': VERSION}), encoding='utf-8')
        elif int(self._meta('version')) > VERSION:
            raise RuntimeError('容器版本比本程序新，请升级程序后再打开。')
        self.originals = OriginalStore(self.folder / 'originals', self.protector)
        OPEN.add(self)  # a layer above imported after this one finds it (containers_open, C1)
        self._migrate()
        self.recovered = self._recover_originals()
        if not read_only:
            self.unsealed = self._unseal()
        self.labels = {}  # member id -> shown name; set by the group chat, used when one member reads another's history
        self.saved_changes = self.db.total_changes

    COUNTED = ('originals', 'original_vectors', 'chapters')

    def _convert(self, box):
        """The old encrypted box -> a plain database file. Written aside, its counts checked against the box, and only
        then put in place; the box is left as it was. Anything wrong: nothing changes, the error says."""
        data = bytearray(self.protector.open(box.read_bytes()))
        if data[:16] == b'SQLite format 3\x00' and data[18:20] == b'\x02\x02':
            data[18:20] = b'\x01\x01'  # a write-ahead-log header (header bytes 18-19) cannot be read from memory
        source = sqlite3.connect(':memory:')
        source.deserialize(bytes(data))
        temp = self.folder / 'net.db.converting'
        for leftover in (temp, temp.with_name(temp.name + '-wal'), temp.with_name(temp.name + '-shm')):
            if leftover.exists():
                leftover.unlink()
        try:
            # A clean new file, whatever journal the box's database was kept with.
            source.execute('VACUUM INTO ?', (str(temp),))
            target = sqlite3.connect(str(temp))
        except Exception:
            source.close()
            raise
        try:
            tables = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in (t for t in self.COUNTED if t in tables):
                was = source.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                now = target.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                if was != now:
                    raise RuntimeError(f'转换记忆网时 {table} 条数对不上（{was} → {now}），没有转换，旧文件原样留着。')
            if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise RuntimeError('转换出来的记忆网没通过完整性检查，没有转换，旧文件原样留着。')
        finally:
            target.close()
            source.close()
        os.replace(temp, self.file)
        # The box stays where it is, untouched: it is the backup, and a version from before this one, if the user
        # goes back to it, still opens the memory as it was here instead of starting an empty net.

    def _unseal(self):
        """Once, while it can still be opened: what this space kept sealed to the Windows account is written plain
        (user decision 2026-10-29; reinstalling Windows or changing the account would have locked it for good).
        Originals: a plain segment beside each sealed one, the sealed one left for older versions. Gallery pictures:
        and attachments in place, each sealed file copied into before-plain/ first. Every file is read back and compared
        before it counts; anything that fails stays as it was and is tried again next time. -> files written."""
        if self._meta('unsealed') == '1':
            return 0
        done = failed = 0
        for number in self.originals.numbers():
            target = self.originals.path(number)
            if target.exists():
                continue
            try:
                data = self.originals.raw(number)
                json.loads(data)
                temp = target.with_suffix('.tmp')
                temp.write_bytes(data)
                if temp.read_bytes() != data:
                    raise OSError('写出来的和读到的不一样')
                os.replace(temp, target)
                done += 1
            except Exception:
                failed += 1
        for sub in ('gallery', 'attachments'):
            folder = self.folder / sub
            for f in sorted(folder.iterdir()) if folder.is_dir() else []:
                if not f.is_file() or f.suffix == '.tmp':
                    continue
                blob = f.read_bytes()
                if not sealed(blob):
                    continue
                try:
                    plain = self.protector.open(blob)
                    if sealed(plain):
                        raise ValueError('解开以后还是加密的')
                    kept = self.folder / 'before-plain' / sub / f.name
                    kept.parent.mkdir(parents=True, exist_ok=True)
                    if not kept.exists():
                        kept.write_bytes(blob)
                    temp = f.with_name(f.name + '.tmp')
                    temp.write_bytes(plain)
                    if temp.read_bytes() != plain or kept.read_bytes() != blob:
                        raise OSError('写出来的和读到的不一样')
                    os.replace(temp, f)
                    done += 1
                except Exception:
                    failed += 1
        if not failed:
            self._set_meta('unsealed', '1')
        return done

    def _recover_originals(self):
        """Messages written to disk after the last save of the index (e.g. the power went off) are put back
        into the index, so none is lost. Returns how many."""
        last = self.db.execute('SELECT max(id) FROM originals').fetchone()[0] or 0
        numbers = self.originals.numbers()
        found = 0
        first = (last - 1) // SEGMENT_SIZE if last else 0  # only the segment of the last indexed message and later
        for number in (n for n in numbers if n >= first):
            try:
                records = self.originals._load(number)
            except Exception:
                continue
            for slot, r in enumerate(records):
                if r.get('id', 0) > last:
                    self.db.execute('INSERT OR IGNORE INTO originals(id, segment, slot, hash, speaker, member, session, created, model, effort, lane) '
                                    'VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                                    (r['id'], number, slot, digest(r['text']), r['speaker'], r.get('member', ''),
                                     r.get('session', ''), r['created'], r.get('model', ''), r.get('effort', ''), r.get('lane', '')))
                    if r.get('life_delivery'):
                        self._begin_life_delivery(r['id'], r['life_delivery'])
                    found += 1
        return found

    def _migrate(self):
        from . import worklog
        worklog.schema(self)
        self.db.execute('CREATE TABLE IF NOT EXISTS life_outbox(original INTEGER PRIMARY KEY, shown INTEGER NOT NULL, '
                        'due REAL NOT NULL, state TEXT NOT NULL)')
        # Delivery is per reader, separate from content, reinforcement and lighting.
        self.db.execute('CREATE TABLE IF NOT EXISTS deliveries(member TEXT NOT NULL, kind TEXT NOT NULL, '
                        'target INTEGER NOT NULL, turn INTEGER NOT NULL, PRIMARY KEY(member,kind,target))')
        """Additive changes only; older containers keep every row (old card tables go in chapters.retire_cards)."""
        # Every round in which a member changed a project: what changed, and the checkpoints to undo it.
        self.db.execute('CREATE TABLE IF NOT EXISTS builds(id INTEGER PRIMARY KEY, turn INTEGER NOT NULL, member TEXT NOT NULL, '
                        'project TEXT NOT NULL, trigger TEXT NOT NULL, git INTEGER NOT NULL, before TEXT, after TEXT, changes TEXT NOT NULL, '
                        'ok INTEGER NOT NULL, rolled_back INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL)')
        if 'shared' not in {r[1] for r in self.db.execute('PRAGMA table_info(builds)')}:
            # Members who changed the project at the same time (JSON list): such a round cannot be undone on its
            # own, its checkpoints hold their changes too (user decision 2026-11-02). '' = older rows, not mixed.
            self.db.execute("ALTER TABLE builds ADD COLUMN shared TEXT NOT NULL DEFAULT ''")
        if 'file_scope' not in {r[1] for r in self.db.execute('PRAGMA table_info(builds)')}:
            self.db.execute("ALTER TABLE builds ADD COLUMN file_scope TEXT")
        # Per member per round, to find the best context size from real use (not guessed).
        self.db.execute('CREATE TABLE IF NOT EXISTS round_stats(turn INTEGER NOT NULL, member TEXT NOT NULL, '
                        'recent_count INTEGER NOT NULL, recent_chars INTEGER NOT NULL, memory_chars INTEGER NOT NULL, '
                        'prompt_chars INTEGER NOT NULL, sent_chars INTEGER NOT NULL, seconds REAL NOT NULL, fetches INTEGER NOT NULL, '
                        'ok INTEGER NOT NULL, corrected INTEGER, settings TEXT NOT NULL, PRIMARY KEY(turn, member))')
        if 'model' not in {r[1] for r in self.db.execute('PRAGMA table_info(originals)')}:
            self.db.execute("ALTER TABLE originals ADD COLUMN model TEXT NOT NULL DEFAULT ''")
        if 'effort' not in {r[1] for r in self.db.execute('PRAGMA table_info(originals)')}:
            self.db.execute("ALTER TABLE originals ADD COLUMN effort TEXT NOT NULL DEFAULT ''")
        if 'lane' not in {r[1] for r in self.db.execute('PRAGMA table_info(originals)')}:
            # The side thread a message was said in; every older message is the main one ('').
            self.db.execute("ALTER TABLE originals ADD COLUMN lane TEXT NOT NULL DEFAULT ''")
        self.db.execute('CREATE INDEX IF NOT EXISTS originals_lane ON originals(lane, speaker, id)')
        columns = {r[1] for r in self.db.execute('PRAGMA table_info(round_stats)')}
        if 'limit_hits' not in columns:  # how often a member ran into a fetch limit, to tune the limits
            self.db.execute('ALTER TABLE round_stats ADD COLUMN limit_hits INTEGER NOT NULL DEFAULT 0')
        if 'at' not in columns:  # when the round was (the statistics page draws by day); '' for older rounds
            self.db.execute("ALTER TABLE round_stats ADD COLUMN at TEXT NOT NULL DEFAULT ''")
        if 'kind' not in columns:  # chat | build | draw: their times differ by minutes, so they are kept apart; '' = older
            self.db.execute("ALTER TABLE round_stats ADD COLUMN kind TEXT NOT NULL DEFAULT ''")
        if 'execution' not in columns:
            self.db.execute("ALTER TABLE round_stats ADD COLUMN execution TEXT NOT NULL DEFAULT ''")
        self.db.execute('CREATE INDEX IF NOT EXISTS round_stats_execution ON round_stats(execution)')
        # Calls the user said were wrong ("我是让你画图", "这不是纠正"), to see which rules fail most.
        self.db.execute('CREATE TABLE IF NOT EXISTS misjudges(id INTEGER PRIMARY KEY, created TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL)')
        # Every failed call with the tool's own error text, so disconnects can be counted and traced later.
        self.db.execute('CREATE TABLE IF NOT EXISTS errors(id INTEGER PRIMARY KEY, created TEXT NOT NULL, turn INTEGER NOT NULL, '
                        'member TEXT NOT NULL, stage TEXT NOT NULL, attempt INTEGER NOT NULL, retried INTEGER NOT NULL, text TEXT NOT NULL)')

        self.db.execute('CREATE TABLE IF NOT EXISTS dispatch_events(id INTEGER PRIMARY KEY, original INTEGER NOT NULL, '
                        'at TEXT NOT NULL, member TEXT NOT NULL, stage TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL)')
        # What the software told the user in passing (publish and rollback results, notices), so a reload still shows it.
        # member: who the news is for as well (the one whose change was published); told: it was put in her prompt once.
        # after: the newest original when it was said, to show it at its place in the chat.
        self.db.execute('CREATE TABLE IF NOT EXISTS notices(id INTEGER PRIMARY KEY, created TEXT NOT NULL, kind TEXT NOT NULL, '
                        "text TEXT NOT NULL, member TEXT NOT NULL DEFAULT '', after INTEGER NOT NULL DEFAULT 0, "
                        'told INTEGER NOT NULL DEFAULT 0, lane TEXT, text_en TEXT)')
        notice_columns = {r[1] for r in self.db.execute('PRAGMA table_info(notices)')}
        if 'lane' not in notice_columns:
            self.db.execute('ALTER TABLE notices ADD COLUMN lane TEXT')
        if 'text_en' not in notice_columns:
            self.db.execute('ALTER TABLE notices ADD COLUMN text_en TEXT')
        # Private unless explicitly shared on the room's board (pending.py).
        self.db.execute('CREATE TABLE IF NOT EXISTS pending(id INTEGER PRIMARY KEY, member TEXT NOT NULL, text TEXT NOT NULL, '
                        'state TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL)')
        columns = {r[1] for r in self.db.execute('PRAGMA table_info(pending)')}
        for name, declaration in (('on_board', 'INTEGER NOT NULL DEFAULT 0'),
                                  ('board_kind', "TEXT NOT NULL DEFAULT ''"),
                                  ('closed_by', "TEXT NOT NULL DEFAULT ''"),
                                  ('closed_at', "TEXT NOT NULL DEFAULT ''"),
                                  ('reopen_state', "TEXT NOT NULL DEFAULT '待验证'"),
                                  ('accept', "TEXT NOT NULL DEFAULT ''")):  # what counts as done; old rows stay empty
            if name not in columns:
                self.db.execute(f'ALTER TABLE pending ADD COLUMN {name} {declaration}')
        # The roadmap on the group board (roadmap.py): the members split the big task into steps and write it in,
        # each step reviewed by its reviewer (never its executor); mid-way changes wait for the user in proposals.
        self.db.execute('CREATE TABLE IF NOT EXISTS roadmap_tasks(id INTEGER PRIMARY KEY, title TEXT NOT NULL, '
                        'done INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL, updated TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS roadmap_items(id INTEGER PRIMARY KEY, task INTEGER NOT NULL, '
                        "kind TEXT NOT NULL, text TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0, "
                        'created TEXT NOT NULL, updated TEXT NOT NULL)')
        columns = {r[1] for r in self.db.execute('PRAGMA table_info(roadmap_items)')}
        for name, declaration in (('executor', "TEXT NOT NULL DEFAULT ''"),   # who does this step (member key)
                                  ('reviewer', "TEXT NOT NULL DEFAULT ''"),   # who checks it off (member key)
                                  ('evidence', "TEXT NOT NULL DEFAULT ''"),   # what the executor handed over
                                  ('state', "TEXT NOT NULL DEFAULT 'todo'"),  # todo / submitted / done
                                  ('proposed_by', "TEXT NOT NULL DEFAULT ''")):
            if name not in columns:
                self.db.execute(f'ALTER TABLE roadmap_items ADD COLUMN {name} {declaration}')
        self.db.execute("UPDATE roadmap_items SET state='done' WHERE done=1")  # old done steps keep showing done
        self.db.execute('CREATE TABLE IF NOT EXISTS roadmap_proposals(id INTEGER PRIMARY KEY, action TEXT NOT NULL, '
                        'task INTEGER NOT NULL DEFAULT 0, item INTEGER NOT NULL DEFAULT 0, text TEXT NOT NULL DEFAULT \'\', '
                        "executor TEXT NOT NULL DEFAULT '', reviewer TEXT NOT NULL DEFAULT '', "
                        "proposed_by TEXT NOT NULL DEFAULT '', created TEXT NOT NULL)")
        # Tables a layer above keeps in the container are made by that layer itself, as it opens (chapters registers
        # itself at import: on_open, C1). This file never names the memory layer.
        for setup in tuple(OPEN_HOOKS):
            setup(self.db)

    # Settings travel with the container (they belong to this memory, not to one computer).
    DEFAULTS = {'recent_count': 10, 'recent_chars': 0, 'message_chars': 4000, 'memory_chars': 3000, 'dev_mode': 0,
                # recent chat by rounds, not messages (2026-10-31: 10 messages were two rounds in a group of four);
                # recent_count stays for older callers. The best number is to be measured by replay.
                'recent_rounds': 4,
                # the tray may stretch to this for what is new this round (context()); to be set by the stress test
                'memory_chars_max': 6000,
                # how much a member may fetch by itself in one round (each extra fetch is one more call). Widened
                # 2026-10-31: the user wants the whole record open to them; a wide cap only stops runaway loops.
                'fetch_rounds': 4, 'fetch_cli_calls': 12, 'fetch_search': 4, 'fetch_originals': 12,
                'gallery_mb': 2048}  # gallery size cap; the oldest full pictures go first when it is exceeded

    def setting(self, key):
        value = self._meta('setting:' + key)
        return int(value) if value is not None else self.DEFAULTS[key]

    def set_setting(self, key, value):
        if key not in self.DEFAULTS:
            raise KeyError(key)
        value = int(value)
        if value < 0:
            raise ValueError('设置不能是负数。')
        with self.lock:
            self._set_meta('setting:' + key, str(value))

    # ----- container -------------------------------------------------------------------------
    # Every use of the shared connection holds the lock: the caretaker and member threads use it too,
    # and an unlocked read can come back with another thread's row.
    def _meta(self, key):
        with self.lock:
            row = self.db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
            return row[0] if row else None

    def _set_meta(self, key, value):
        with self.lock:
            self.db.execute('INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, value))

    @property
    def read_quota(self):
        """Original messages per member per turn (DESIGN 13.2)."""
        return self._read_quota if self._read_quota is not None else self.setting('fetch_originals')

    @property
    def turn(self):
        return int(self._meta('turn'))

    def snapshot(self):
        """The whole net as one database file in bytes (an export). Originals are flushed first: an index row must
        never point at text that is not on disk."""
        with self.lock:
            self.originals.flush()
            data = bytearray(self.db.serialize())
        if data[18:20] == b'\x02\x02':
            data[18:20] = b'\x01\x01'  # a plain journal header: the bytes open anywhere, in memory too
        return bytes(data)

    def save(self):
        """Every change is already on disk (net.db, written as it happens); this only makes sure the original being
        written is too, and folds the write-ahead log back into the file now and then. A copy (read_only) is never
        written back."""
        if self.read_only or self.closed:
            return
        with self.lock:
            self.originals.flush()
            self.db.execute('PRAGMA wal_checkpoint(PASSIVE)')
            self.saved_changes = self.db.total_changes

    @property
    def dirty(self):
        return not self.closed and self.db.total_changes != self.saved_changes

    @property
    def closed(self):
        try:
            self.db.total_changes
            return False
        except sqlite3.ProgrammingError:  # closed (by close(), or by its owner directly)
            return True

    def close(self):
        """Closing twice is harmless (a room is closed by its sibling and by itself)."""
        if self.closed:
            return
        self.save()
        with self.lock:  # never under a query another thread is running: that crashes the process (2026-11-12)
            self.db.close()
        OPEN.discard(self)  # no longer a container a layer above has to fill in (containers_open, C1)

    def _log(self, actor, action, target):
        self.db.execute('INSERT INTO access_log(turn,actor,action,target,at) VALUES(?,?,?,?,?)',
                        (self.turn, actor, action, json.dumps(target, ensure_ascii=False), _now()))

    # ----- writing ---------------------------------------------------------------------------
    def record(self, speaker, text, member='', session='', model='', effort='', lane='', *, prompt_details=None, decision=None,
               life_delivery=None, question_card=None, voice_media=None, photo_details=None, voice_reply=None,
               _flush_after_hooks=False):
        """Append one original message. Originals are never edited or deleted. lane: the side thread it was said in
        ('' = the main one; user decision 2026-11-19); a round is counted within its own lane (chapters.round_of)."""
        if speaker not in ('user', 'ai'):
            raise ValueError('speaker 只能是 user 或 ai。')
        text = scrub(text)  # a pasted key is kept as a placeholder, never word for word (secret_scrub.py)
        model, lane = model or '', lane or ''
        with self.lock:
            next_id = (self.db.execute('SELECT max(id) FROM originals').fetchone()[0] or 0) + 1
            created = _now()
            record = {'id': next_id, 'speaker': speaker, 'member': member, 'session': session, 'text': text,
                      'created': created, 'model': model, 'effort': effort}
            if lane:  # main-lane records keep their old shape
                record['lane'] = lane
            if prompt_details is not None:
                record['prompt_details'] = prompt_details
            if decision is not None:
                record['decision'] = decision
            if question_card is not None:
                record['question_card'] = question_card
            if voice_media is not None:
                record['voice_media'] = voice_media
            if voice_reply is not None:
                record['voice_reply'] = voice_reply
            if photo_details is not None:
                record['photo_details'] = photo_details
            if life_delivery is not None:
                record['life_delivery'] = dict(life_delivery, parts=[scrub(part) for part in life_delivery['parts']])
                if life_delivery.get('full'):
                    record['life_delivery']['full'] = scrub(life_delivery['full'])
            segment, slot = self.originals.append(next_id, record)
            self.db.execute('INSERT INTO originals(id, segment, slot, hash, speaker, member, session, created, model, effort, lane) '
                            'VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                            (next_id, segment, slot, digest(text), speaker, member, session, created, model, effort, lane))
            # On disk at once (user decision 2026-10-27): a sudden power cut loses no message.
            # The index is saved with the rest every ~30 s; _recover_originals rebuilds what it missed.
            if not _flush_after_hooks:
                self.originals.flush()
            if life_delivery is not None:
                self._begin_life_delivery(next_id, life_delivery)
            for hook in RECORD_HOOKS:
                hook(self, next_id, speaker, lane)
            if _flush_after_hooks:
                # A failed hook can roll back the index, but a flushed segment would be recovered on reopen.
                self.originals.flush()
            return next_id

    def _begin_life_delivery(self, original, data):
        state = 'sent' if data['shown'] == len(data['parts']) else 'waiting'
        self.db.execute('INSERT OR IGNORE INTO life_outbox VALUES(?,?,?,?)', (original, data['shown'], data['due'], state))

    def life_delivery_job(self):
        with self.lock:
            row = self.db.execute("SELECT d.*, o.segment, o.slot FROM life_outbox d JOIN originals o ON o.id=d.original "
                                  "WHERE d.state='waiting' ORDER BY d.original LIMIT 1").fetchone()
            if row:
                raw = self.originals.read(row['segment'], row['slot'])
                return dict(raw['life_delivery'], original=row['original'], member=raw['member'], shown=row['shown'],
                            due=row['due'], created=raw['created'])
        return None

    def move_life_delivery(self, original, shown, due, state):
        with self.lock:
            changed = self.db.execute("UPDATE life_outbox SET shown=?, due=?, state=? WHERE original=? AND state='waiting' "
                                      "AND shown<=?", (shown, due, state, original, shown)).rowcount
            if changed:
                self.life_delivery_revision = getattr(self, 'life_delivery_revision', 0) + 1
            return bool(changed)

    def _visible_original(self, record):
        if data := record.get('life_delivery'):
            row = self.db.execute('SELECT shown,state FROM life_outbox WHERE original=?', (record['id'],)).fetchone()
            shown, state = tuple(row) if row else (data['shown'], 'waiting')
            bubbles = data['parts'][:shown]
            record = {k: v for k, v in record.items() if k != 'life_delivery'}
            record.update(text='\n'.join(bubbles), bubbles=bubbles, life_delivery_state=state)
        return record

    # ----- turns -----------------------------------------------------------------------------
    def new_turn(self):
        """Once per user message: the per-turn read quota starts again."""
        with self.lock:
            turn = self.turn + 1
            self._set_meta('turn', str(turn))
            self.reads.clear()
            return turn

    def _delivery_times(self, member, kind):
        return dict(self.db.execute('SELECT target,turn FROM deliveries WHERE member=? AND kind=?', (member, kind)))

    # ----- what members may call to look further (no "list everything") ----------------------
    def reads_left(self, member, ledger=None):
        with self.lock:
            return max(0, self.read_quota - (self.reads if ledger is None else ledger).get(member, 0))

    def read_original(self, member, ids, *, track=True, from_context=False, ledger=None):
        """Check each original against its hash; a host-authorized context read uses no history quota."""
        ids = [int(i) for i in ids]
        with self.lock:
            reads = self.reads if ledger is None else ledger
            used = reads.get(member, 0) if track else 0
            if not from_context and used + len(ids) > self.read_quota:
                if track:
                    self._log(member, 'read_refused', ids)
                raise QuotaExceeded(f'本轮读取原话额度为 {self.read_quota} 条，已用 {used} 条。可以先打开相关的章，或换个词搜索，再读需要的原话。')
            out = []
            for i in ids:
                row = self.db.execute('SELECT * FROM originals WHERE id=?', (i,)).fetchone()
                if not row:
                    raise KeyError('原话不存在：' + str(i))
                record = self.originals.read(row['segment'], row['slot'])
                if record['id'] != i or digest(record['text']) != row['hash']:
                    raise RuntimeError(f'原话 #{i} 与哈希不符，可能已损坏。')
                out.append(self._visible_original(record))
            if from_context:
                self._log(member, 'context_read', ids)
            elif track:
                reads[member] = used + len(ids)
                self._log(member, 'read', ids)
            return out

    # ----- caretaker-only helpers (slow path; members never get these) -----------------------
    def care_recent_originals(self, count):
        with self.lock:
            return [r[0] for r in self.db.execute('SELECT id FROM originals ORDER BY id DESC LIMIT ?', (int(count),))]

    def care_recent_rounds(self, lane=''):
        """The originals of the recent rounds the members get as chat anyway (setting recent_rounds; GroupChat.history):
        an old remark among them is not offered again. Found 2026-10-31: this was still counted in messages
        (recent_count), so with long rounds the remarks of the last round or two came back as "old".
        lane: the side thread being answered (lanes.py); another lane's talk is not in its recent chat."""
        rounds = max(1, self.setting('recent_rounds'))  # the message being answered is never an old remark
        lane = lane or ''
        with self.lock:
            start = self.db.execute("SELECT min(id) FROM (SELECT id FROM originals WHERE speaker='user' AND lane=? ORDER BY id DESC "
                                    'LIMIT ?)', (lane, int(rounds))).fetchone()[0]
            return [r[0] for r in self.db.execute('SELECT id FROM originals WHERE lane=? AND id>=? ORDER BY id DESC',
                                                  (lane, start))] if start else []

    def care_original_text(self, original):
        record = self.care_original(original)
        return record['text'] if record else None

    def care_original(self, original):
        """Caretaker reads originals without a member quota; it is not a member."""
        with self.lock:
            row = self.db.execute('SELECT * FROM originals WHERE id=?', (int(original),)).fetchone()
            if not row:
                return None
            record = self.originals.read(row['segment'], row['slot'])
            if digest(record['text']) != row['hash']:
                return None
            visible = self._visible_original(record)
            return None if visible.get('bubbles') == [] else visible

    def access_log(self, limit=50):
        """For the user (not members): who looked at what."""
        with self.lock:
            return [dict(r) for r in self.db.execute('SELECT * FROM access_log ORDER BY id DESC LIMIT ?', (limit,))]
