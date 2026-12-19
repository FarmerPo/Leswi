"""The home (3D yard): its things and who is where, kept by the software, not drawn by the page (HOME_SPEC.md, sections 3-4).

Only actions change the yard: pick, place, pour, toggle, sit, stand (and say, which changes nothing). Every action, done
or refused, appends one event with who was present, who saw it and who heard it, computed when it happened and never
recomputed later. Each action carries the versions it read; a stale version refuses it (two members reaching for the
same cup: one gets it). A refused action changes nothing but is still recorded.

Kept in its own file (home.sqlite in the Leswi data folder), outside the work net and the life net. The first version
only stores: nothing here goes into any member's memory or prompt, and this module does not touch either net.
Coordinates are fine voxels (1/16 m), y up; rot is quarter turns about +Y.
"""
import json
from contextlib import contextmanager
import math
import sqlite3
import threading
import time

MEMBERS = ('claude', 'codex', 'gpt', 'deepseek')  # first version: the four work members (HOME_SPEC 7)
SEE = 192   # 12 m
HEAR = 128  # 8 m
VERBS = ('pick', 'place', 'pour', 'toggle', 'sit', 'stand', 'say')
SOUNDS = ('pour', 'toggle', 'say')  # actions others can hear; the actor always hears herself
CARRY = ('cup', 'teapot', 'book')
HANDS = ('left', 'right')
CUP_FULL, POT_FULL = 3, 8

# The tea set the first version runs on; later steps add the rest of the yard (fixed terrain is not here).
SEED = [
    ('table_1', 'table', (0, 0, 0), 0, None, {'surface_y': 6}),
    ('cup_1', 'cup', (-2, 6, 0), 0, 'table_1', {'tea': 0}),
    ('teapot_1', 'teapot', (2, 6, 0), 0, 'table_1', {'tea': POT_FULL}),
    ('sofa_1', 'seat', (0, 0, -12), 0, None, {'seats': {},
        'seat_points': {'1': [-8, 7, 0, 0], '2': [0, 7, 0, 0], '3': [8, 7, 0, 0]}}),
    ('lamp_1', 'lamp', (16, 0, 0), 0, None, {'on': True}),
]
SPOTS = {'claude': (-10, 0, 10), 'codex': (-4, 0, 12), 'gpt': (4, 0, 12), 'deepseek': (10, 0, 10)}


class Refused(Exception):
    """An action that cannot happen; the message is for developers (Chinese, like the rest of the yard's reasons)."""


def turn(x, z, rot):
    """Rotate a local (x, z) by rot positive quarter turns about +Y."""
    for _ in range(rot % 4):
        x, z = z, -x
    return x, z


class Home:
    def __init__(self, path, members=MEMBERS):
        self.path = path
        self.lock = threading.Lock()
        self.db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS objects (id TEXT PRIMARY KEY, kind TEXT NOT NULL, x INTEGER, y INTEGER, z INTEGER,
                rot INTEGER NOT NULL DEFAULT 0, holder TEXT, hand TEXT, on_object TEXT, state TEXT NOT NULL DEFAULT '{}',
                version INTEGER NOT NULL DEFAULT 1);
            CREATE UNIQUE INDEX IF NOT EXISTS one_per_hand ON objects(holder, hand) WHERE holder IS NOT NULL;
            CREATE TABLE IF NOT EXISTS members (member TEXT PRIMARY KEY, x INTEGER NOT NULL, y INTEGER NOT NULL,
                z INTEGER NOT NULL, rot INTEGER NOT NULL DEFAULT 0, posture TEXT NOT NULL DEFAULT 'stand',
                seat_object TEXT, seat_slot TEXT);
            CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, time REAL NOT NULL, actor TEXT NOT NULL,
                verb TEXT NOT NULL, object TEXT, target TEXT, ok INTEGER NOT NULL, reason TEXT, before TEXT NOT NULL,
                after TEXT NOT NULL, "where" TEXT, present TEXT NOT NULL, saw TEXT NOT NULL, heard TEXT NOT NULL,
                message INTEGER);
        ''')
        with self._write():
            if not self.db.execute('SELECT 1 FROM objects LIMIT 1').fetchone():
                for oid, kind, (x, y, z), rot, on, state in SEED:
                    self.db.execute('INSERT INTO objects (id, kind, x, y, z, rot, on_object, state) VALUES (?,?,?,?,?,?,?,?)',
                                    (oid, kind, x, y, z, rot, on, json.dumps(state, ensure_ascii=False)))
            for m in members:
                x, y, z = SPOTS.get(m, (0, 0, 16))
                self.db.execute('INSERT OR IGNORE INTO members (member, x, y, z) VALUES (?,?,?,?)', (m, x, y, z))

    def close(self):
        self.db.close()

    @contextmanager
    def _write(self, immediate=True):
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE' if immediate else 'BEGIN')
            try:
                yield
                self.db.execute('COMMIT')
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute('ROLLBACK')
                raise

    # ----- reading ----------------------------------------------------------------------------------------------------
    def _object(self, oid):
        row = self.db.execute('SELECT * FROM objects WHERE id = ?', (oid,)).fetchone()
        if not row:
            raise Refused(f'没有这个物件：{oid}')
        return {'id': row['id'], 'kind': row['kind'], 'pos': None if row['x'] is None else [row['x'], row['y'], row['z']],
                'rot': row['rot'], 'holder': row['holder'], 'hand': row['hand'], 'on': row['on_object'],
                'state': json.loads(row['state']), 'version': row['version']}

    def _member(self, name):
        row = self.db.execute('SELECT * FROM members WHERE member = ?', (name,)).fetchone()
        if not row:
            raise Refused(f'{name} 不在院子里')
        return {'member': name, 'pos': [row['x'], row['y'], row['z']], 'rot': row['rot'], 'posture': row['posture'],
                'seat_object': row['seat_object'], 'seat_slot': row['seat_slot']}

    def state(self):
        """Everything the page needs to draw the yard as it is (no events: those are not shown)."""
        with self._write(immediate=False):
            ids = [r[0] for r in self.db.execute('SELECT id FROM objects ORDER BY id')]
            names = [r[0] for r in self.db.execute('SELECT member FROM members ORDER BY member')]
            return {'objects': [self._object(i) for i in ids], 'members': [self._member(m) for m in names]}

    def events(self, limit=50):
        with self.lock:
            rows = self.db.execute('SELECT * FROM events ORDER BY id DESC LIMIT ?', (limit,)).fetchall()
        out = []
        for r in reversed(rows):
            e = dict(r)
            for k in ('before', 'after', 'where', 'present', 'saw', 'heard'):
                e[k] = json.loads(e[k]) if e[k] is not None else None
            e['ok'] = bool(e['ok'])
            out.append(e)
        return out

    # ----- writing ----------------------------------------------------------------------------------------------------
    def _save_object(self, o):
        x, y, z = o['pos'] if o['pos'] else (None, None, None)
        self.db.execute('UPDATE objects SET x=?, y=?, z=?, rot=?, holder=?, hand=?, on_object=?, state=?, version=version+1 '
                        'WHERE id=?', (x, y, z, o['rot'], o['holder'], o['hand'], o['on'],
                                       json.dumps(o['state'], ensure_ascii=False), o['id']))
        o['version'] += 1

    def _save_member(self, m):
        self.db.execute('UPDATE members SET x=?, y=?, z=?, rot=?, posture=?, seat_object=?, seat_slot=? WHERE member=?',
                        (*m['pos'], m['rot'], m['posture'], m['seat_object'], m['seat_slot'], m['member']))

    def _where(self, o):
        if o['pos']:
            return list(o['pos'])
        return self._member(o['holder'])['pos'] if o['holder'] else None

    def act(self, actor, verb, versions=None, **args):
        """Do one action as one transaction. Returns {'ok', 'reason', 'event'}; a refused action changes nothing."""
        versions = versions or {}
        with self._write():
            touched, snapshot = {}, {}

            def obj(oid):
                if oid not in touched:
                    touched[oid] = self._object(oid)
                    snapshot[oid] = json.loads(json.dumps(touched[oid]))
                return touched[oid]

            me, where, ok, reason = None, None, True, None
            try:
                me = self._member(actor)
                snapshot[actor] = json.loads(json.dumps(me))
                if verb not in VERBS:
                    raise Refused(f'没有这个动作：{verb}')
                where = getattr(self, '_' + verb)(me, obj, **args)
                for oid in touched:
                    if versions.get(oid) != snapshot[oid]['version']:
                        raise Refused(f'{oid} 已经变了（现在是第 {snapshot[oid]["version"]} 版，'
                                      f'读到的是 {versions.get(oid, "没带")}）')
            except (Refused, TypeError, ValueError) as exc:
                ok, reason = False, str(exc) if isinstance(exc, Refused) else f'动作参数不对：{exc}'
            before = snapshot
            if ok:
                for o in touched.values():
                    if o != snapshot[o['id']]:
                        self._save_object(o)
                self._save_member(me)
                after = {k: json.loads(json.dumps(touched[k] if k in touched else me)) for k in snapshot}
            else:
                after = before
                where = snapshot[actor]['pos'] if actor in snapshot else None  # where the attempt was made
            present, saw, heard = self._witnesses(actor, verb, where)
            obj_id = args.get('object') or args.get('teapot') or args.get('seat') or snapshot.get(actor, {}).get('seat_object')
            target = args.get('cup') or args.get('on')
            cur = self.db.execute('INSERT INTO events (time, actor, verb, object, target, ok, reason, before, after, "where", '
                                  'present, saw, heard, message) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                                  (time.time(), actor, verb, obj_id, target, int(ok), reason,
                                   json.dumps(before, ensure_ascii=False), json.dumps(after, ensure_ascii=False),
                                   json.dumps(where), json.dumps(present, ensure_ascii=False), json.dumps(saw),
                                   json.dumps(heard), args.get('message') if verb == 'say' else None))
            return {'ok': ok, 'reason': reason, 'event': cur.lastrowid}

    def _witnesses(self, actor, verb, where):
        rows = self.db.execute('SELECT member, x, y, z, posture FROM members ORDER BY member').fetchall()
        present = {r['member']: {'pos': [r['x'], r['y'], r['z']], 'posture': r['posture']} for r in rows}
        saw, heard = [], []
        for name, p in present.items():
            d = math.dist(p['pos'], where) if where else math.inf
            if name == actor or d <= SEE:
                saw.append(name)
            if name == actor or (verb in SOUNDS and d <= HEAR):
                heard.append(name)
        if actor not in present:  # someone not in the yard: still the only one who knows
            saw, heard = [actor], [actor]
        return present, saw, heard

    # ----- the actions (each validates, mutates the dicts it was given, returns where it happened) ---------------------
    def _pick(self, me, obj, object, hand):
        o = obj(object)
        if o['kind'] not in CARRY:
            raise Refused(f'{object} 拿不起来')
        if hand not in HANDS:
            raise Refused('手只有 left 和 right')
        if o['holder']:
            raise Refused(f'{object} 已经在 {o["holder"]} 手里')
        if self.db.execute('SELECT id FROM objects WHERE holder = ? AND hand = ?', (me['member'], hand)).fetchone():
            raise Refused(f'{me["member"]} 的{"左" if hand == "left" else "右"}手已经拿着东西')
        where = list(o['pos'])
        o.update(holder=me['member'], hand=hand, pos=None, on=None)
        return where

    def _place(self, me, obj, object, pos, on=None, rot=None):
        o = obj(object)
        if o['holder'] != me['member']:
            raise Refused(f'{object} 不在 {me["member"]} 手里')
        if not isinstance(pos, (list, tuple)) or len(pos) != 3 or any(type(v) is not int for v in pos) or pos[1] < 0:
            raise Refused('放的位置不对')
        if rot is not None and (type(rot) is not int or rot not in range(4)):
            raise Refused('朝向只能是 0 到 3 的整数')
        if on is not None:
            t = obj(on)
            if t['kind'] != 'table' or not t['pos']:
                raise Refused(f'{on} 上面放不了东西')
            if pos[1] != t['pos'][1] + t['state'].get('surface_y', 0):
                raise Refused(f'放的高度和 {on} 的桌面对不上')
        o.update(holder=None, hand=None, pos=list(pos), on=on, rot=o['rot'] if rot is None else rot)
        return pos

    def _pour(self, me, obj, teapot, cup):
        pot, c = obj(teapot), obj(cup)
        if pot['kind'] != 'teapot' or c['kind'] != 'cup':
            raise Refused('只能用茶壶往杯子里倒茶')
        if pot['holder'] != me['member']:
            raise Refused(f'{teapot} 不在 {me["member"]} 手里')
        if pot['state'].get('tea', 0) <= 0:
            raise Refused('茶壶空了')
        room = CUP_FULL - c['state'].get('tea', 0)
        if room <= 0:
            raise Refused('杯子满了')
        amount = min(room, pot['state']['tea'])
        pot['state']['tea'] -= amount
        c['state']['tea'] = c['state'].get('tea', 0) + amount
        return self._where(c)

    def _toggle(self, me, obj, object):
        o = obj(object)
        if o['kind'] != 'lamp':
            raise Refused(f'{object} 不是灯')
        o['state']['on'] = not o['state'].get('on', False)
        return self._where(o)

    def _sit(self, me, obj, seat, slot):
        s = obj(seat)
        slot = str(slot)
        if s['kind'] != 'seat' or slot not in s['state'].get('seat_points', {}):
            raise Refused(f'{seat} 没有 {slot} 号座位')
        if me['posture'] == 'sit':
            raise Refused(f'{me["member"]} 已经坐着了')
        if s['state']['seats'].get(slot):
            raise Refused(f'{seat} 的 {slot} 号座位已经有 {s["state"]["seats"][slot]} 坐着')
        lx, ly, lz, face = s['state']['seat_points'][slot]
        dx, dz = turn(lx, lz, s['rot'])
        s['state']['seats'][slot] = me['member']
        me.update(pos=[s['pos'][0] + dx, s['pos'][1] + ly, s['pos'][2] + dz], rot=(s['rot'] + face) % 4,
                  posture='sit', seat_object=seat, seat_slot=slot)
        return list(me['pos'])

    def _stand(self, me, obj, seat=None):
        if me['posture'] != 'sit':
            raise Refused(f'{me["member"]} 没坐着')
        s = obj(me['seat_object'])
        s['state']['seats'].pop(me['seat_slot'], None)
        me.update(pos=[me['pos'][0], 0, me['pos'][2]], posture='stand', seat_object=None, seat_slot=None)
        return list(me['pos'])

    def _say(self, me, obj, message):
        return list(me['pos'])
