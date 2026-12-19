"""Read-only usage summaries for an authorized settings panel."""
import contextlib
import datetime
import hashlib
import json
import sqlite3
import threading
import time
from concurrent.futures import Future

from . import dashboard, quota, usage_ledger

_ALLOWED = ('usage', 'usage_all', 'quota')
# What a usage_all panel may pick besides one space (user 2026-12-07): every space not isolated, or the companion
# area's chats together. An isolated (test) space is picked on its own only, never counted into either sum.
ALL, LIFE = 'all', 'life'
_KINDS = ('build', 'chat', 'draw')
_pending = {}
_pending_lock = threading.Lock()


class UsageError(ValueError):
    def __init__(self, code, message, **data):
        super().__init__(message)
        self.error = {'code': code, 'message': message, 'data': data}


def scope_for(digest, requested, grant):
    """The same scope for the handshake and for each data request."""
    if not digest or not isinstance(grant, dict) or grant.get('digest') != digest:
        return []
    granted = grant.get('data')
    if not isinstance(requested, (list, tuple)) or not isinstance(granted, (list, tuple)):
        return []
    return [name for name in _ALLOWED if name in requested and name in granted]


def read(chat, *, instance, space, authorize, span='all', target=None, now=None):
    """The host keeps the room open and supplies a fresh authorization check for this instance.

    `authorize()` returns (current plugin digest, manifest data, grant record), or None for an
    invalid instance, room or plugin. The host still drops late replies after teardown.
    target: None for the space the panel was opened in; with usage_all also ALL, LIFE or another space's id.
    """
    def denied():
        return UsageError(-32000, '未授权', state='need_grant')

    if not isinstance(span, str) or span not in dashboard.SPANS:
        raise UsageError(-32602, '不认识的时间范围', span=span)
    target = None if target == '' else target
    if target is not None and (not isinstance(target, str) or not target):
        raise UsageError(-32602, '没有这个空间', target=target)
    if not isinstance(instance, str) or not instance or not isinstance(space, str):
        raise denied()

    net = chat.net

    def authorization():
        if chat.closed or chat.net is not net or chat.space_id != space:
            raise denied()
        checked = authorize()
        if checked is None:
            raise denied()
        digest, requested, grant = checked
        scope = scope_for(digest, requested, grant)
        if not scope:
            raise denied()
        revision = json.dumps((digest, grant.get('at'), scope, grant.get('recent_usage')), ensure_ascii=False)
        return scope, hashlib.sha256(revision.encode('utf-8')).hexdigest()

    scope, grant_hash = authorization()
    key = (instance, space, span, target, grant_hash)
    with _pending_lock:
        flight = _pending.get(key)
        first = flight is None
        if first:
            flight = _pending[key] = Future()
    if first:
        try:
            flight.set_result(_response(chat, net, span, scope, now, target, instance))
        except BaseException as exc:
            flight.set_exception(exc)
        finally:
            with _pending_lock:
                del _pending[key]

    try:
        return flight.result()
    finally:
        if authorization()[1] != grant_hash:
            raise denied()


def _counts():
    return {'calls': 0, 'tokens': dict.fromkeys(usage_ledger.PARTS, 0),
            'unknown': dict.fromkeys(usage_ledger.PARTS, 0), 'unknown_calls': 0}


def _tally():
    return dict(_counts(), retries=0, work=0, by_kind={}, by_billing=dict.fromkeys(usage_ledger.BILLINGS))


def _count(part, row):
    part['calls'] += 1
    missing = False
    for field in usage_ledger.PARTS:
        value = row[field]
        if value is None:
            part['unknown'][field] += 1
            missing = True
        else:
            part['tokens'][field] += value
    part['unknown_calls'] += missing


def _add(tally, row):
    _count(tally, row)
    tally['retries'] += bool(row['retry'])
    kind = row['kind']
    tally['work'] += kind == 'build'
    if kind in _KINDS:
        kinds = tally['by_kind']
        if kind not in kinds:
            kinds[kind] = _counts()
        _count(kinds[kind], row)
    billing = row['billing']
    sides = tally['by_billing']
    if billing not in sides:
        return
    side = sides[billing]
    if side is None:
        side = sides[billing] = dict(_counts(), money={}, unpriced_calls=0)
    _count(side, row)
    currency, amount = row['currency'], row['amount']
    if amount is None or not currency:
        side['unpriced_calls'] += 1
    else:
        side['money'][currency] = round(side['money'].get(currency, 0) + amount, 6)


def _finish(part):
    for field, count in part['unknown'].items():
        if count and count == part['calls']:
            part['tokens'][field] = None


def _recent(chat, rows):
    # summary_rows already reads the ledger in insertion order and omits raw receipts and prices.
    # From several spaces each row also says which one (only its name).
    fields = ('at', 'kind', 'model', *usage_ledger.PARTS)
    return [
        dict({key: row[key] for key in fields + (('space',) if 'space' in row else ())},
             member=chat.label(row['member']), retry=bool(row['retry']),
             cost={'currency': row['currency'], 'amount': row['amount'], 'estimated': row['billing'] == 'subscription'}
             if row['amount'] is not None and row['currency'] else None)
        for row in reversed(rows[-20:])
    ]


def _usage(chat, rows, span, now):
    timed =[(stamp, row) for row in rows if (stamp := dashboard._when(row['at'])) is not None and stamp <= now]
    today, total, members, buckets = _tally(), _tally(), {}, []
    first = min((stamp for stamp, _ in timed), default=None)
    if first is not None:
        start, marks, bucket_of = dashboard._buckets(first, now, span)
        buckets = [{'label': label, 'members': {}} for _, label in marks]
        for stamp, row in timed:
            if stamp.date() == now.date():
                _add(today, row)
            if stamp < start:
                continue
            _add(total, row)
            member = row['member']
            if member not in members:
                members[member] = dict(_tally(), member=member, label=chat.label(member), models=[])
            tally = members[member]
            _add(tally, row)
            if row['model'] and row['model'] not in tally['models']:
                tally['models'].append(row['model'])
            bucket = buckets[bucket_of(stamp)]['members']
            if member not in bucket:
                bucket[member] = _counts()
            _count(bucket[member], row)

    ordered = sorted(members.values(), key=lambda tally: -sum(tally['tokens'].values()))
    for tally in (today, total, *ordered):
        _finish(tally)
        for part in tally['by_kind'].values():
            _finish(part)
        for side in tally['by_billing'].values():
            if side is not None:
                _finish(side)
    for bucket in buckets:
        for part in bucket['members'].values():
            _finish(part)
            del part['unknown_calls']
    return {'since': first.date().isoformat() if first else None, 'today': today, 'total': total,
            'members': ordered, 'buckets': buckets, 'recent': _recent(chat, rows)}


def _label(chat, space):
    """A space's name as the window shows it: a companion's own chat goes by her name (groupchat.space)."""
    if space.get('life') == 'single' and space.get('members') and space['members'][0] in getattr(chat, 'companions', {}):
        return chat.label(space['members'][0])
    return space['name']


def _key(instance, space_id):
    """What a panel calls a space: never its id, and another for each panel opened (the id names its folder)."""
    return hashlib.sha256(f'{instance}\0{space_id}'.encode('utf-8')).hexdigest()[:16]


def choices(chat, instance):
    """The spaces a usage_all panel may pick, in the window's order: work spaces, then the companion area's chats.
    Each with 'id' (kept here) and 'key' (what the panel sees)."""
    spaces = getattr(chat, 'spaces', None)
    if not spaces:
        listed = [{'id': chat.space_id, 'name': chat.space()['name']}]
    else:
        hidden = 'default' if spaces.hidden_default() else None  # the first-use guide put the empty default away
        listed = [s for s in spaces.all() if s['id'] != hidden or s['id'] == chat.space_id]
    out = [{'id': s['id'], 'key': _key(instance, s['id']), 'label': _label(chat, s),
            'group': 'life' if s.get('kind') == 'life' else 'work', 'isolated': bool(s.get('isolated')),
            'current': s['id'] == chat.space_id} for s in listed]
    return sorted(out, key=lambda s: s['group'] == 'life')


_SHUT = object()  # no room of this window has the space open


def _in_room(chat, folder):
    """Rows from the connection a room of this window holds on that folder, or _SHUT. A room closes its net under
    net.lock (groupchat.switch_space), so under that lock it is either still open or closed, never half."""
    for room in getattr(chat, 'open_rooms', tuple)():
        net = room.net
        if net.folder.resolve() != folder:
            continue
        with net.lock:
            if not net.closed:
                return usage_ledger.summary_rows(net.db)
    return _SHUT


def _stamp(file):
    try:
        found = file.stat()
    except OSError:
        return None
    return found.st_size, found.st_mtime_ns


def _ledger(chat, net, space_id):
    """One space's ledger rows, read only; None when it cannot be read (a net not converted yet, a broken file,
    a -wal no room here holds). Never makes a file in another space's folder (Codex review 2026-12-07)."""
    if space_id == chat.space_id:
        with net.lock:
            return usage_ledger.summary_rows(net.db)
    folder = chat.spaces.folder(space_id).resolve()
    file, wal = folder / 'net.db', folder / 'net.db-wal'
    for attempt in range(3):  # a room opening or closing it meanwhile: look again
        if attempt:
            time.sleep(0.05)
        rows = _in_room(chat, folder)
        if rows is not _SHUT:
            return rows
        if not file.is_file():
            return None if (folder / 'net.mnc').is_file() else []  # never used: nothing spent there
        if wal.exists():
            continue  # being opened or closed right now, or left by a crash: mode=ro there could make a -shm
        # Closed: everything is in net.db. immutable=1 makes no -wal/-shm; it also takes no lock, so if a room
        # opened it and wrote into net.db while it was read, the stamp changes and it is read again.
        before = _stamp(file)
        try:
            with contextlib.closing(sqlite3.connect(f'file:{file.as_posix()}?immutable=1', uri=True)) as db:
                rows = usage_ledger.summary_rows(db)
        except sqlite3.Error:
            rows = None
        if _stamp(file) == before and not wal.exists():
            return rows
    return None


def _picked(chat, instance, target, scope, listed):
    """(label, [space ids]) of what the panel asked for; another space needs usage_all."""
    if target is None or target == _key(instance, chat.space_id):
        return chat.space()['name'], [chat.space_id]
    if 'usage_all' not in scope:
        raise UsageError(-32602, '没授权看其他空间', target=target)
    if target == ALL:
        return '全部空间', [s['id'] for s in listed if not s['isolated']]
    if target == LIFE:
        return '陪伴区', [s['id'] for s in listed if s['group'] == 'life' and not s['isolated']]
    found = next((s for s in listed if s['key'] == target), None)
    if found is None:
        raise UsageError(-32602, '没有这个空间', target=target)
    return found['label'], [found['id']]


def _response(chat, net, span, scope, now, target=None, instance=''):
    now = (now or datetime.datetime.now()).astimezone()
    listed = choices(chat, instance) if 'usage_all' in scope else []
    label, picked = _picked(chat, instance, target, scope, listed)
    result = {'schema': 'leswi.usage/2', 'scope': scope, 'space': {'label': label},
              'span': span, 'generated_at': now.isoformat(timespec='seconds')}
    if listed:
        result['target'] = target or _key(instance, chat.space_id)
        result['spaces'] = [{k: s[k] for k in ('key', 'label', 'group', 'isolated', 'current')} for s in listed]
    if 'usage' in scope or 'usage_all' in scope:
        if picked == [chat.space_id] and target in (None, _key(instance, chat.space_id)):
            rows = _ledger(chat, net, chat.space_id) or []
        else:
            names = {s['id']: s['label'] for s in listed}
            rows, unread = [], []
            for space_id in picked:
                found = _ledger(chat, net, space_id)
                if found is None:
                    unread.append(names[space_id])
                    continue
                rows += [dict(row, space=names[space_id]) for row in found]
            # several ledgers in one time order, so the newest 20 calls are the newest across them
            rows.sort(key=lambda row: (stamp := dashboard._when(row['at'])) is not None and stamp.timestamp())
            result['unread'] = unread
        result.update(_usage(chat, rows, span, now))
    if 'quota' in scope:
        result['quota'] = quota.peek(chat, now=now.timestamp())
    return result
