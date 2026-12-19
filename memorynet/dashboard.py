"""The statistics page (user request 2026-10-28: "现在做成图表"): numbers and charts only, never a word of the chat.

For the user to see how Leswi holds up over time, and later to show others: the chat keeps growing while what each
round sends to a member stays about the same, and replies do not slow down. Read only; nothing here is written back.
Built from the open space's own records: originals (when, who, how long) and round_stats (size and time per round).
The user picks the stretch to look at: the last 6, 12 or 24 hours (by the half hour or hour), 7 or 30 days, or all.
"""
import datetime
import json

from . import task_clock

# span -> (hours looked back, None = from the first message; bucket size in minutes, 0 = one per day)
SPANS = {'6h': (6, 30), '12h': (12, 60), '24h': (24, 60), '7d': (24 * 7, 0), '30d': (24 * 30, 0), 'all': (None, 0)}


def _when(stamp):
    """A stored time (ISO, with or without a zone) as a local aware datetime; a bare day counts from its noon."""
    try:
        t = datetime.datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return None
    if len(str(stamp)) <= 10:
        t = t.replace(hour=12)
    return (t if t.tzinfo else t.astimezone()).astimezone()


def lengths(net, cache):
    """Characters per original, by id. Originals are append-only, so a cache (dict) is only ever extended."""
    with net.lock:
        rows = net.db.execute('SELECT id, segment, slot FROM originals WHERE id > ? ORDER BY id', (max(cache, default=0),)).fetchall()
        for r in rows:
            try:
                cache[r['id']] = len(net.originals.read(r['segment'], r['slot'])['text'])
            except Exception:
                cache[r['id']] = 0
    return cache


def _buckets(first, now, span):
    """-> (start, [(bucket start, label)], bucket of a time)."""
    hours, minutes = SPANS[span]
    if minutes:
        size = datetime.timedelta(minutes=minutes)
        start = now - datetime.timedelta(hours=hours)
        start = start.replace(minute=(start.minute // minutes) * minutes if minutes < 60 else 0, second=0, microsecond=0)
        if start < now - datetime.timedelta(hours=hours) - size:
            start += size
        count = int((now - start) / size) + 1
        marks = [(start + i * size, (start + i * size).strftime('%H:%M')) for i in range(count)]
        return start, marks, lambda t: int((t - start) / size)
    last = now.date()
    begin = (now - datetime.timedelta(hours=hours)).date() + datetime.timedelta(days=1) if hours else (first.date() if first else last)
    days = (last - begin).days + 1
    marks = [(begin + datetime.timedelta(days=i), (begin + datetime.timedelta(days=i)).strftime('%m-%d')) for i in range(days)]
    start = datetime.datetime.combine(begin, datetime.time()).astimezone()
    return start, marks, lambda t: (t.date() - begin).days


def _part():
    return {'calls': 0, 'retries': 0, 'work': 0, 'hit': 0, 'miss': 0, 'output': 0, 'unknown': 0}


def _tally():
    """The whole, plus one sub-tally per billing with its own tokens, money, unpriced calls and members covered."""
    return dict(_part(), **{b: dict(_part(), money={}, unpriced=0, members=[]) for b in ('api', 'subscription')})


def _count(part, row):
    part['calls'] += 1
    part['retries'] += 1 if row['retry'] else 0
    part['work'] += 1 if row['kind'] == 'build' else 0
    if any(row[k] is None for k in ('hit', 'miss', 'output')):
        part['unknown'] += 1
    for k in ('hit', 'miss', 'output'):
        part[k] += row[k] or 0


def _add(tally, row):
    """One ledger row into a tally: token parts the receipt did not give are counted in `unknown`, never as 0;
    money and unpriced calls are kept per billing (the two billings are never added together, usage_ledger.py)."""
    _count(tally, row)
    side = tally.get(row['billing'])
    if side is None:
        return
    _count(side, row)
    if row['member'] not in side['members']:
        side['members'].append(row['member'])
    if row['amount'] is None or not row['currency']:
        side['unpriced'] += 1
    else:
        side['money'][row['currency']] = round(side['money'].get(row['currency'], 0) + row['amount'], 6)


def usage(chat, start, bucket_of, count, now):
    """The usage ledger (usage_ledger.py) for the page (roadmap 74): today, each member and each bucket of the stretch,
    plus the newest calls. Token counts as the receipts gave them; no receipt detail is shown."""
    from . import usage_ledger
    net = chat.net
    with net.lock:
        if not net.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='usage_ledger'").fetchone():
            rows = []
        else:
            rows = usage_ledger.rows(net.db)
    today, total, members, buckets, recent = _tally(), _tally(), {}, [{} for _ in range(count)], []
    for r in rows:
        t = _when(r['at'])
        if not t:
            continue
        if t.date() == now.date():
            _add(today, r)
        if start and t < start:
            continue
        _add(total, r)
        m = members.setdefault(r['member'], dict(_tally(), member=r['member'], label=chat.label(r['member']),
                                                 billing=r['billing'], models=[]))
        _add(m, r)
        if r['model'] and r['model'] not in m['models']:
            m['models'].append(r['model'])
        b = bucket_of(t)
        if 0 <= b < count:
            parts = buckets[b].setdefault(r['member'], [0, 0, 0])
            for i, k in enumerate(('hit', 'miss', 'output')):
                parts[i] += r[k] or 0
        recent.append({'at': t.strftime('%m-%d %H:%M'), 'member': r['member'], 'label': chat.label(r['member']),
                       'hit': r['hit'], 'miss': r['miss'], 'output': r['output'], 'retry': r['retry'], 'work': r['kind'] == 'build',
                       'amount': r['amount'], 'currency': r['currency'], 'billing': r['billing']})
    order = sorted(members.values(), key=lambda m: -(m['hit'] + m['miss'] + m['output']))
    times = [t for t in (_when(r['at']) for r in rows) if t]
    for t in (today, total):
        for b in ('api', 'subscription'):
            t[b]['labels'] = [chat.label(m) for m in t[b]['members']]
    return {'since': min(times).strftime('%Y-%m-%d') if times else None, 'today': today, 'total': total, 'members': order,
            'buckets': buckets, 'recent': recent[::-1][:20]}


def overview(chat, cache, span='all', now=None):
    """Everything the page draws, for the space this room has open."""
    span = span if span in SPANS else 'all'
    net = chat.net
    now = (now or datetime.datetime.now()).astimezone()
    sizes = lengths(net, cache)
    from .groupchat import ROUND_KIND
    stopped = "EXISTS (SELECT 1 FROM errors e WHERE e.turn = s.turn AND e.member = s.member AND e.text LIKE '已停止%')"
    with net.lock:
        originals = net.db.execute('SELECT id, speaker, created FROM originals ORDER BY id').fetchall()
        rounds = [dict(r) for r in net.db.execute(f'SELECT turn, member, prompt_chars, seconds, ok, corrected, at, {stopped} AS stopped, '
                                                 f'{ROUND_KIND} AS kind,execution FROM round_stats s ORDER BY turn')]
        reviews = {r['id'] for r in net.db.execute("SELECT id FROM executions WHERE kind='review'")}
        remembered = net.db.execute("SELECT count(*) FROM chapters WHERE title!=''").fetchone()[0]  # stages with a bookmark
    for r in rounds:
        if r['execution'] in reviews:
            r['kind'] = 'build'  # Registered reviews share the work chart, never the chat average.
    said = [(_when(r['created']), r['id'], r['speaker']) for r in originals]
    said = [s for s in said if s[0]]
    user_times = [t for t, _, who in said if who == 'user']  # older rounds (no exact time kept) take their message's
    first = said[0][0] if said else None
    start, marks, bucket_of = _buckets(first, now, span)
    buckets = [{'label': label, 'messages': 0, 'chars': 0, 'total_chars': 0, 'prompt': [], 'seconds': [], 'build': []}
               for _, label in marks]
    before, total = 0, 0
    for t, i, _ in said:
        total += sizes.get(i, 0)
        if t < start:
            before += sizes.get(i, 0)
            continue
        b = bucket_of(t)
        if 0 <= b < len(buckets):
            buckets[b]['messages'] += 1
            buckets[b]['chars'] += sizes.get(i, 0)
    running = before
    for b in buckets:  # the total keeps counting from everything said before the stretch
        running += b['chars']
        b['total_chars'] = running
    members = {}
    in_span = []
    for r in rounds:
        t = _when(r['at']) if r['at'] and len(r['at']) > 10 else (
            user_times[r['turn'] - 1] if 0 < r['turn'] <= len(user_times) else _when(r['at']))
        if not t or t < start:
            continue
        in_span.append(r)
        b = bucket_of(t)
        if r['ok'] and 0 <= b < len(buckets):
            buckets[b]['prompt'].append(r['prompt_chars'])
            if r['kind'] == 'chat':  # a reply in the chat; changing the project takes minutes and is drawn apart
                buckets[b]['seconds'].append(r['seconds'])
            elif r['kind'] == 'build':
                buckets[b]['build'].append(r['seconds'] / 60)
        m = members.setdefault(r['member'], {'rounds': 0, 'fail': 0, 'stopped': 0, 'judged': 0, 'corrected': 0,
                                             'chat': [], 'build': [], 'draw': []})
        m['rounds'] += 1
        if r['ok']:
            m[r['kind'] if r['kind'] in ('chat', 'build', 'draw') else 'chat'].append(r['seconds'])
        elif r['stopped']:
            m['stopped'] += 1
        else:
            m['fail'] += 1
        if r['corrected'] is not None:
            m['judged'] += 1
            m['corrected'] += r['corrected']
    avg = lambda xs, n=1: round(sum(xs) / len(xs), n) if xs else None
    for b in buckets:
        b['prompt'] = round(sum(b['prompt']) / len(b['prompt'])) if b['prompt'] else None
        b['seconds'] = avg(b['seconds'])
        b['builds'] = len(b['build'])
        b['build'] = avg(b['build'])  # minutes per change round
    ok = [r for r in in_span if r['ok']]
    builds = [r['seconds'] / 60 for r in ok if r['kind'] == 'build']
    together = (now.date() - first.date()).days + 1 if first else 0
    return {'space': chat.space()['name'], 'span': span, 'buckets': buckets,
            'durations': duration_stats(net, start, now),
            'usage': usage(chat, start if SPANS[span][0] else None, bucket_of, len(buckets), now),
            'members': [{'member': k, 'label': chat.label(k), 'rounds': v['rounds'],
                         'chat': len(v['chat']), 'seconds': avg(v['chat']) or 0,
                         'builds': len(v['build']), 'build_minutes': avg([s / 60 for s in v['build']]),
                         'draws': len(v['draw']), 'draw_seconds': avg(v['draw'], 0),
                         'fail': v['fail'] / v['rounds'], 'stopped': v['stopped'] / v['rounds'],
                         'corrected': v['corrected'] / v['judged'] if v['judged'] else None}
                        for k, v in sorted(members.items(), key=lambda kv: -kv[1]['rounds'])],
            'totals': {'together': together, 'chars': total, 'messages': len(originals), 'remembered': remembered,
                       'span_chars': sum(b['chars'] for b in buckets), 'span_messages': sum(b['messages'] for b in buckets),
                       'seconds': avg([r['seconds'] for r in ok if r['kind'] == 'chat']),
                       'builds': len(builds), 'build_minutes': avg(builds),
                       'draws': sum(1 for r in ok if r['kind'] == 'draw')}}


def duration_stats(net, start, now):
    """Exact executions, with legacy rounds only where no execution link exists. No chat text leaves here."""
    from .groupchat import ROUND_KIND
    with net.lock:
        executions = [dict(r) for r in net.db.execute('SELECT id,member,turn,kind,started,ended,status,metadata,reply_id FROM executions')]
        legacy = net.db.execute(f'SELECT member,turn,seconds,at,ok,execution,{ROUND_KIND} AS kind FROM round_stats s').fetchall()
        stopped = {(r['member'], r['turn']) for r in net.db.execute("SELECT member,turn FROM errors WHERE text LIKE '已停止%'")}
    ids = {r['id'] for r in executions}
    # Before the explicit column existed, a saved accounting entry proves that this legacy slot was replaced.
    accounted, samples = set(), []
    for r in executions:
        meta = json.loads(r['metadata'])
        if meta.get('accounting_kind'):
            accounted.add((r['member'], r['turn']))
        if r['ended'] is not None and (r['status'] != '完成' or r['kind'] != 'chat' or r['reply_id'] is not None):
            seconds = task_clock.elapsed(r['started'], r['ended'], meta.get('sleep_clock', ()), meta.get('queues', ()))
            samples.append((r['member'], r['kind'], r['started'], seconds, r['status']))
    for r in legacy:
        stamp = _when(r['at'])
        if r['execution'] not in ids and (r['execution'] or (r['member'], r['turn']) not in accounted) and stamp:
            samples.append((r['member'], r['kind'], stamp.timestamp(), r['seconds'],
                            '完成' if r['ok'] else '已停止' if (r['member'], r['turn']) in stopped else '失败'))
    members = {}
    for member, kind, stamp, seconds, status in samples:
        if not start.timestamp() <= stamp <= now.timestamp():
            continue
        m = members.setdefault(member, {'chat': [], 'work': [], 'failed': 0, 'stopped': 0, 'unconfirmed': 0})
        if status == '完成' and kind in ('chat', 'build', 'review'):
            m['chat' if kind == 'chat' else 'work'].append(seconds)
        elif status == '已停止':
            m['stopped'] += 1
        elif status == '失败':
            m['failed'] += 1
        elif status != '完成':
            m['unconfirmed'] += 1
    def result(m):
        return {k: {'n': len(m[k]), 'seconds': round(sum(m[k]) / len(m[k]), 3) if m[k] else None}
                for k in ('chat', 'work')} | {k: m[k] for k in ('failed', 'stopped', 'unconfirmed')}
    total = {k: sum((m[k] for m in members.values()), []) for k in ('chat', 'work')}
    total.update({k: sum(m[k] for m in members.values()) for k in ('failed', 'stopped', 'unconfirmed')})
    return {'total': result(total), 'members': [dict(result(m), member=k) for k, m in members.items()]}
