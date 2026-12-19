# Adapted from dsh-fish-soul (Britneycode, MIT). See THIRD_PARTY.md.
"""Query terms and ranking for companion memory, using the existing two-character index."""
import datetime
import re
from itertools import islice

from .textindex import _PIECES, tokens
from .vectors import document_hits, document_join, has_documents

_WINDOW_DAYS = dict.fromkeys(('刚才', '刚刚', '刚刚才', '方才', '刚'), 1) | dict.fromkeys(('上次', '上回', '最近', '近期'), 3)
_EMPTY = '什么 怎么 怎样 咋 啥 哪个 哪些 为什么 为啥 怎么样 怎么办 什么样'.split()
_GENERIC = '那个 这个 这些 那些 这样 那样 这么 那么 干 弄 事 东西 会儿 谁 谁的 哪儿 哪 哪里 多少 几个 咋样 如何 说的 讲的'.split()
_DROP = re.compile('|'.join(sorted((set(_WINDOW_DAYS) | set(_EMPTY) | set(_GENERIC)) - {'刚'}, key=lambda w: (-len(w), w))))
_STOP_CHARS = '的了在是我有和就不人都一上也很到说要去你会着看好这他她它们吗吧呢啊呀嘛哦'
CONTEXT_LINES = 4
HALF_LIFE = 30
MIN_WEIGHT = 0.10
MEMORY_STATES = {'active': '可回忆', 'outdated': '过时', 'wrong': '记错', 'replaced': '已替换'}


def _parts(text):
    parts = []
    days = 0
    for piece in _PIECES.findall(text.lower()):
        # The source treats 刚 as a whole word. Keep it inside unsegmented words such as 金刚.
        if piece == '刚':
            days = max(days, _WINDOW_DAYS[piece])
            continue
        start = 0
        for match in _DROP.finditer(piece):
            parts.append(piece[start:match.start()].strip(_STOP_CHARS))
            days = max(days, _WINDOW_DAYS.get(match[0], 0))
            start = match.end()
        parts.append(piece[start:].strip(_STOP_CHARS))
    return tuple(dict.fromkeys(filter(None, parts))), days


def query(text, prior):
    """Return this turn's fragments, merged fragments, its time window, and the bounded FTS expression."""
    text = text.strip()
    current, days = _parts(text)
    merged = dict.fromkeys(current)
    if text:
        for line in islice(prior, reach(text)):
            merged.update(dict.fromkeys(_parts(line)[0]))
    return current, tuple(merged), days, expression(merged)


def reach(text):
    """An isolated long search token needs less context than a conversational turn."""
    return 2 if len(text.strip()) >= 12 and len(tokens(text)) == 1 else CONTEXT_LINES


def expression(parts):
    terms = dict.fromkeys(f'"{token}"' + ('*' if len(part) == 1 else '') for part in parts for token in tokens(part))
    return ' OR '.join(islice(terms, 32))


def too_common(count, total):
    return total >= 3 and count * 2 > total


def timestamp(value):
    try:
        at = datetime.datetime.fromisoformat(value)
        return at.replace(tzinfo=datetime.timezone.utc) if at.tzinfo is None else at.astimezone(datetime.timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def evidence_lines(evidence):
    return [int(line) for line in evidence.split('、') if line.isascii() and line.isdigit()]


def latest_time(rows):
    at = max((at for (value,) in rows if (at := timestamp(value)) is not None), default=None)
    return at.isoformat() if at is not None else None


def evidence_time(db, chat, evidence):
    lines = evidence_lines(evidence)
    if not lines:
        return None
    marks = ','.join('?' for _ in lines)
    return latest_time(db.execute(f'SELECT sent_at FROM external_line_times WHERE chat=? AND line IN ({marks})',
                                  (chat, *lines)))


def ensure_import_memory(db):
    db.execute('SAVEPOINT companion_import_memory')
    try:
        db.execute('CREATE TABLE IF NOT EXISTS external_memory(id INTEGER PRIMARY KEY, chat INTEGER NOT NULL, '
                   'part INTEGER NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL, evidence TEXT NOT NULL, '
                   'occurred_at TEXT, importance INTEGER, UNIQUE(chat, part))')
        columns = {row[1] for row in db.execute('PRAGMA table_info(external_memory)')}
        if 'importance' not in columns:
            db.execute('ALTER TABLE external_memory ADD COLUMN importance INTEGER')
        if 'occurred_at' not in columns:
            db.execute('ALTER TABLE external_memory ADD COLUMN occurred_at TEXT')
            for key, chat, evidence in db.execute('SELECT id,chat,evidence FROM external_memory'):
                if (at := evidence_time(db, chat, evidence)) is not None:
                    db.execute('UPDATE external_memory SET occurred_at=? WHERE id=?', (at, key))
        if 'private' not in columns:
            db.execute('ALTER TABLE external_memory ADD COLUMN private INTEGER NOT NULL DEFAULT 0')
        if 'summary' not in columns:
            db.execute("ALTER TABLE external_memory ADD COLUMN summary TEXT NOT NULL DEFAULT ''")
        if 'memory_state' not in columns:
            db.execute("ALTER TABLE external_memory ADD COLUMN memory_state TEXT NOT NULL DEFAULT 'active'")
            db.execute("ALTER TABLE external_memory ADD COLUMN review_note TEXT NOT NULL DEFAULT ''")
            db.execute('ALTER TABLE external_memory ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0')
        chats = {row[1] for row in db.execute('PRAGMA table_info(external_chats)')}
        if 'memory_intro' not in chats:
            db.execute('ALTER TABLE external_chats ADD COLUMN memory_intro INTEGER NOT NULL DEFAULT 0')
            # Existing imports have no timestamp for when they entered the app.
            db.execute('UPDATE external_chats SET memory_intro=1')
        if 'memory_latest_at' not in chats:
            db.execute('ALTER TABLE external_chats ADD COLUMN memory_latest_at TEXT')
            for (chat,) in db.execute('SELECT id FROM external_chats WHERE memory_intro=0'):
                at = latest_time(db.execute('SELECT sent_at FROM external_line_times WHERE chat=?', (chat,)))
                db.execute('UPDATE external_chats SET memory_latest_at=? WHERE id=?', (at, chat))
    except BaseException:
        db.execute('ROLLBACK TO companion_import_memory')
        raise
    finally:
        db.execute('RELEASE companion_import_memory')


def relative_time(value, now, *, zone=None):
    """Adapt soul-memory.js:31–61 to the user's local calendar."""
    at = timestamp(value)
    if at is None:
        return '时间不明'
    local = at.astimezone(zone)
    days = (now.astimezone(zone).date() - local.date()).days
    if days <= 0 and now - at < datetime.timedelta(hours=1):
        return '刚才'
    if days <= 2:
        slot = next(name for end, name in ((5, '凌晨'), (8, '早上'), (12, '上午'), (13, '中午'), (17, '下午'),
                                           (19, '傍晚'), (23, '晚上'), (24, '深夜')) if local.hour < end)
        return ('今天', '昨天', '前天')[max(0, days)] + slot
    if days < 7:
        return f'{days} 天前'
    if days < 30:
        return f'{days // 7} 周前'
    if days < 60:
        return '1 个多月前'
    if days < 365:
        return f'{days // 30} 个月前'
    return f'{local.year}年{local.month}月'


def time_weight(value, importance, now, *, half_life=HALF_LIFE, minimum=MIN_WEIGHT):
    # soul-memory.js:424–431, using the evidence time and a floor for imported history.
    if (importance or 2) >= 3:
        return 1.0
    at = timestamp(value)
    if at is None:
        return minimum
    days = max(0, (now - at).total_seconds() / 86400)
    return max(minimum, 0.5 ** (days / half_life))


_IMPORTED = ' FROM external_memory n JOIN external_chats c ON c.id=n.chat'
_SCOPE = ' WHERE c.member=? AND (n.private=0 OR ?)'
_ACTIVE_SCOPE = _SCOPE + " AND n.memory_state='active'"
_WITH_MATCH = 'external_memory_index MATCH ?'


def imported_matches(db, member, parts, now, *, half_life=HALF_LIFE, minimum=MIN_WEIGHT, debug=None, include_private=False,
                     sources=None, vector=None):
    if sources == ():
        if debug is not None:
            debug.update(import_terms='', import_discarded=[], imported=[])
        return []
    limit_scope = ' AND n.chat IN (' + ','.join('?' for _ in sources) + ')' if sources is not None else ''
    scope = (member, include_private, *(sources or ()))
    initials = [part for part in parts if len(part) == 1]
    discarded = []
    if initials:
        total = db.execute('SELECT count(*)' + _IMPORTED + _ACTIVE_SCOPE + limit_scope, scope).fetchone()[0]
        if total >= 3:
            for part in initials:
                count = db.execute('SELECT count(*)' + _IMPORTED + _ACTIVE_SCOPE + limit_scope + ' AND n.id IN ('
                                   'SELECT rowid FROM external_memory_index WHERE ' + _WITH_MATCH + ')',
                                   (*scope, expression((part,)))).fetchone()[0]
                if too_common(count, total):
                    discarded.append(part)
    expr = expression(part for part in parts if part not in discarded)
    rows = db.execute('SELECT n.*,c.title AS source,i.rank' + _IMPORTED +
                      ' JOIN external_memory_index i ON i.rowid=n.id' + _ACTIVE_SCOPE + limit_scope + ' AND ' + _WITH_MATCH +
                      ' ORDER BY i.rank, n.id DESC LIMIT 20',
                      (*scope, expr)).fetchall() if expr else []
    scored = []
    for row in rows:
        weight = time_weight(row['occurred_at'], row['importance'], now, half_life=half_life, minimum=minimum)
        scored.append((-row['rank'] * weight, weight, row))
    scored.sort(key=lambda item: item[0], reverse=True)
    if vector is not None and has_documents(db):
        candidates = db.execute('SELECT n.id,v.vec,n.occurred_at,n.importance' + _IMPORTED +
                                document_join('external_memory', 'n') + _ACTIVE_SCOPE + limit_scope, scope)
        vectors, weights = [], {}
        for key, blob, at, importance in candidates:
            vectors.append((key, blob))
            weights[key] = time_weight(at, importance, now, half_life=half_life, minimum=minimum)
        ids = document_hits(vectors, vector, 2, weights=weights)
        lexical = {row['id'] for _, _, row in scored[:2]}
        # Reserve one place for meaning when unrelated shared words fill the lexical places.
        keep = 1 if len(scored) >= 2 and ids and ids[0] not in lexical else min(len(scored), 2)
        ids = [key for key in ids if key not in lexical][:2 - keep]
        for key in ids:
            row = db.execute('SELECT n.*,c.title AS source' + _IMPORTED + _ACTIVE_SCOPE + limit_scope + ' AND n.id=?',
                             (*scope, key)).fetchone()
            if row is not None:
                scored = scored[:keep] + [(0, weights[key], row)] + [item for item in scored[keep:] if item[2]['id'] != key]
                keep += 1
    if debug is not None:
        debug.update(import_terms=expr, import_discarded=discarded)
        debug['imported'] = [dict(row, weight=weight, score=score, selected=i < 2,
                                  reason=('语义召回' if score == 0 else '已召回') if i < 2 else f'重排第 {i + 1}，只取前 2 条')
                             for i, (score, weight, row) in enumerate(scored)]
        extra = db.execute('SELECT n.id,n.title,n.occurred_at,n.importance,n.memory_state,c.title AS source' + _IMPORTED + _SCOPE + limit_scope +
                           ' AND n.id NOT IN (' + ','.join('?' for _ in rows) + ') ORDER BY n.id DESC LIMIT 20',
                           (*scope, *(row['id'] for row in rows))).fetchall()
        used = {row['id'] for _, _, row in scored}
        extra = [row for row in extra if row['id'] not in used]
        if expr and extra:
            marks = ','.join('?' for _ in extra)
            hits = {row[0] for row in db.execute('SELECT rowid FROM external_memory_index WHERE ' + _WITH_MATCH +
                                                f' AND rowid IN ({marks})', (expr, *(row['id'] for row in extra)))}
        else:
            hits = set()
        for row in extra:
            if row['memory_state'] != 'active':
                reason = MEMORY_STATES[row['memory_state']]
            else:
                reason = '关键词初筛未进前 20 条' if row['id'] in hits else '关键词对不上' if expr else '没有可用检索词'
            debug['imported'].append(dict(row, selected=False, reason=reason))
    return [row for _, _, row in scored[:2]]
