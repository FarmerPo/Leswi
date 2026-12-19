"""Source-backed life events, their continuations, and the identity changes they support."""
import datetime
import json
import re
from collections import Counter
from unicodedata import numeric

from . import companion_digest, companion_recall, lanes, life_chapters
from .life_chapters import DAY_START
from .secret_scrub import scrub


PERSONAL_LANE = '@personal-review'
ROUTINE_SPACE = '@routine'
_DAYS_AGO = re.compile(r'大前天|前天|(?<![\d零〇一二两三四五六七八九十百千万亿点.])'
                       r'(?P<count>\d{1,2}|[一二两三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])\s*天前')
STATES = {'计划中': 'plan', '进行中': 'active', '结束': 'done', '取消': 'cancelled'}
LABELS = {state: label for label, state in STATES.items()}
REVIEW_DAY = f"CASE WHEN substr(at,12,5)<'{DAY_START:02}:00' THEN date(day,'-1 day') ELSE day END"
GROWTH_RULES = ('长期性格只因近七天内在至少三个不同日子真正发生的同类事件慢慢改变。'
                '「依据」选今天的一条用户原话；「同类经历」列出两个不同日期、出自用户原话、支持同一变化的经历编号。'
                '用用户原话作依据时，同时在「经历更新」里登记这次实际发生的事。'
                '同一件事的重复提及只算一次；只写用户确实经历过或你确实做过的事。证据不够就省略「性格变化」，仍可写其他记录。'
                '用户直接要求你改性格或长期说话风格的话（如「你应该温柔一点」「你之前不是这样的」），'
                '只用来对照角色卡，不能作「性格变化」的「依据」或「同类经历」。'
                '称呼、边界等具体约定（如「以后叫我小名吧」）照常登记；实际相处中发生的变化仍按上面的规则判断。')


def ensure(db):
    db.execute("CREATE TABLE IF NOT EXISTS daily_diary(member TEXT NOT NULL, day TEXT NOT NULL, "
               "body TEXT NOT NULL DEFAULT '', PRIMARY KEY(member, day))")
    db.execute("CREATE TABLE IF NOT EXISTS chat_diary(member TEXT NOT NULL, space TEXT NOT NULL, day TEXT NOT NULL, "
               "body TEXT NOT NULL DEFAULT '', topic TEXT NOT NULL DEFAULT '', topic_shown INTEGER NOT NULL DEFAULT 0, "
               "PRIMARY KEY(member,space,day))")
    diary_columns = {r[1] for r in db.execute('PRAGMA table_info(daily_diary)')}
    for column, definition in (('topic', "TEXT NOT NULL DEFAULT ''"), ('topic_space', "TEXT NOT NULL DEFAULT ''"),
                               ('topic_shown', 'INTEGER NOT NULL DEFAULT 0')):
        if column not in diary_columns:
            db.execute(f'ALTER TABLE daily_diary ADD COLUMN {column} {definition}')
    db.execute('CREATE TABLE IF NOT EXISTS life_experiences('
               'id INTEGER PRIMARY KEY, member TEXT NOT NULL, source TEXT NOT NULL, space TEXT NOT NULL, '
               'ref INTEGER NOT NULL, day TEXT NOT NULL, at TEXT NOT NULL, title TEXT NOT NULL, status TEXT NOT NULL, '
               'thread INTEGER, related INTEGER, progress TEXT NOT NULL DEFAULT \'\', result TEXT NOT NULL DEFAULT \'\', '
               'feeling TEXT NOT NULL DEFAULT \'\', correction TEXT NOT NULL DEFAULT \'\', '
               'correction_space TEXT, correction_original INTEGER, '
               'UNIQUE(member, source, space, ref))')
    db.execute('CREATE INDEX IF NOT EXISTS life_experience_day ON life_experiences(member, day)')
    db.execute('CREATE INDEX IF NOT EXISTS life_experience_thread ON life_experiences(member, thread, id)')
    if 'private' not in {row[1] for row in db.execute('PRAGMA table_info(life_experiences)')}:
        db.execute('ALTER TABLE life_experiences ADD COLUMN private INTEGER NOT NULL DEFAULT 0')
    db.execute('CREATE TABLE IF NOT EXISTS life_memory_rejections(event INTEGER PRIMARY KEY, rejected_at TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS life_memory_summaries(member TEXT NOT NULL, space TEXT NOT NULL, '
               'lane TEXT NOT NULL, day TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(member,space,lane,day))')
    db.execute('CREATE TABLE IF NOT EXISTS life_experience_originals('
               'member TEXT NOT NULL, space TEXT NOT NULL, original INTEGER NOT NULL, event INTEGER NOT NULL, '
               'PRIMARY KEY(member, space, original, event))')
    db.execute('CREATE TABLE IF NOT EXISTS life_original_corrections('
               'member TEXT NOT NULL, space TEXT NOT NULL, original INTEGER NOT NULL, reason TEXT NOT NULL, '
               'PRIMARY KEY(member, space, original))')
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='life_identity_changes'").fetchone():
        db.execute('SAVEPOINT life_change_log')
        try:
            db.execute('CREATE TABLE life_identity_changes('
                       'member TEXT NOT NULL, saved_at TEXT NOT NULL, space TEXT NOT NULL, day TEXT NOT NULL, '
                       'page TEXT, reason TEXT NOT NULL, original INTEGER, event INTEGER, '
                       'status TEXT NOT NULL DEFAULT \'valid\', correction TEXT NOT NULL DEFAULT \'\', '
                       'PRIMARY KEY(member, saved_at))')
            for table, day in (('life_identity_day_review', 'day'), ('life_identity_review', 'chapter')):
                db.execute('INSERT OR IGNORE INTO life_identity_changes(member,saved_at,space,day,page,reason,original) '
                           f'SELECT r.member,r.saved_at,r.space,r.{day},p.text,r.reason,r.evidence FROM {table} r '
                           'LEFT JOIN identity_pages p ON p.member=r.member AND p.updated=r.saved_at WHERE r.saved_at IS NOT NULL')
            db.execute('RELEASE life_change_log')
        except BaseException:
            db.execute('ROLLBACK TO life_change_log')
            db.execute('RELEASE life_change_log')
            raise
    columns = {r[1] for r in db.execute('PRAGMA table_info(life_identity_changes)')}
    for name, default in (('support', '[]'), ('growth_topic', ''), ('growth_text', '')):
        if name not in columns:
            db.execute(f"ALTER TABLE life_identity_changes ADD COLUMN {name} TEXT NOT NULL DEFAULT '{default}'")
    db.execute('CREATE TABLE IF NOT EXISTS life_persona_baseline(member TEXT PRIMARY KEY, card TEXT NOT NULL)')


def keep_summary(db, member, space, lane, day, summary):
    if lane is not None and (body := companion_digest.summary(summary)):
        db.execute('INSERT OR IGNORE INTO life_memory_summaries(member,space,lane,day,body) VALUES(?,?,?,?,?)',
                   (member, space, lane, day, body))


def recent_summaries(net, member, lane, *, hidden=(), omit=()):
    if not getattr(net, 'own_life', False):
        return []
    scope = (member, net.own_space)
    store = net.own
    with store.lock:
        db = store.db
        corrected = {row[0] for row in db.execute(
            'SELECT original FROM life_original_corrections WHERE member=? AND space=? '
            'UNION SELECT r.original FROM life_experience_originals r JOIN life_experiences e ON e.id=r.event '
            "WHERE r.member=? AND r.space=? AND e.correction<>''", (*scope, *scope))}
        query = 'SELECT day,body FROM life_memory_summaries WHERE member=? AND space=? AND lane=? ORDER BY day DESC'
        if not corrected and not hidden and not omit:
            return db.execute(query + ' LIMIT 2', (*scope, lane)).fetchall()
        rows = db.execute(query, (*scope, lane)).fetchall()
    # Old summaries have no per-sentence evidence. Skip a whole day if any of its source lines was withdrawn.
    kept = []
    with net.lock:
        for row in rows:
            if len(row['body']) >= 12 and any(row['body'] in line for line in omit):
                continue
            ids = [source['id'] for source in life_chapters.day_rows(net.db, lane, row['day'])]
            if corrected.intersection(ids) or (hidden and hidden.intersection(lanes.rounds_of(net, ids).values())):
                continue
            kept.append(row)
            if len(kept) == 2:
                break
    return kept


def _text(value, limit):
    return scrub(value.strip()[:limit]) if isinstance(value, str) else ''


def active(db, member, space, *, as_of, include_private=False):
    """A later, unstarted slot does not hide the progress of the preceding session."""
    return db.execute(
        "WITH ranked AS (SELECT *,row_number() OVER(PARTITION BY thread ORDER BY day DESC,id DESC) AS recent "
        "FROM life_experiences WHERE member=? AND day<=? AND thread IS NOT NULL AND (status<>'plan' OR id=thread) "
        "AND (source='own' OR (source='user' AND space=?))) "
        "SELECT * FROM ranked WHERE recent=1 AND status IN ('plan','active') AND correction='' AND (private=0 OR ?) "
        'ORDER BY day DESC,id DESC', (member, as_of, space, include_private)).fetchall()


def describe(row):
    source = ('和用户相处' if row['source'] == 'user' else
              '自己的模拟生活' if row['space'] == ROUTINE_SPACE else '自己的生活')
    return {'经历': row['id'], '长线': row['thread'], '时间': row['at'], '事项': row['title'],
            '来源': source, '状态': LABELS[row['status']],
            '进度': row['progress'], '结果': row['result'], '感受': row['feeling'],
            **({'私密': True} if row['private'] else {})}


def recent_matches(db, member, space, current, merged, *, now, days, hidden, debug=None, include_private=False):
    """Find recent user experiences that match whole query fragments."""
    if not days or not merged or len(current) > 12:
        if debug is not None:
            debug.update(recent=[], recent_discarded=[], recent_reason='本句没有时间窗口词' if not days else
                         '没有可用检索词' if not merged else '本句的检索片段超过 12 个')
        return []
    cutoff = now - datetime.timedelta(days=days)
    rows = [row for row in db.execute("SELECT id,ref,at,title,status,progress,result,feeling,private FROM life_experiences "
                                      "WHERE member=? AND space=? AND source='user' AND correction='' AND (private=0 OR ?) "
                                      'ORDER BY id DESC', (member, space, include_private)) if row['ref'] not in hidden]
    parts = {part: part.casefold() for part in merged}
    singles = [part for part in parts if len(part) == 1]
    fields = [tuple(row[key].casefold() for key in ('title', 'progress', 'result', 'feeling')) for row in rows]
    counts = Counter(part for values in fields for part in singles if any(parts[part] in field for field in values))
    discarded = [part for part in singles if companion_recall.too_common(counts[part], len(rows))]
    for part in discarded:
        del parts[part]
    matches = []
    excluded = []
    for row, values in zip(rows, fields):
        at = companion_recall.timestamp(row['at'])
        hits = {part for part, folded in parts.items() if any(folded in field for field in values)} if at and cutoff <= at <= now else set()
        if hits:
            matches.append((at, row['id'], len(hits.intersection(current)), len(hits), row))
        elif debug is not None and len(excluded) < 20:
            reason = ('时间不明' if at is None else '不在时间窗口内' if not cutoff <= at <= now
                      else '没有完整命中一个检索片段')
            excluded.append(dict(row, selected=False, reason=reason))
    matches.sort(key=lambda item: (item[2], item[3], item[0], item[1]), reverse=True)
    pool = matches[:20]
    if debug is not None:
        debug['recent_discarded'] = discarded
        debug['recent'] = [dict(row, current_hits=direct, hits=total, selected=i < 2,
                                reason='已召回' if i < 2 else f'重排第 {i + 1}，只取前 2 条')
                           for i, (_, _, direct, total, row) in enumerate(matches[:40])]
        debug['recent_matches'] = len(matches)
        debug['recent'].extend(excluded)
    return [row for _, _, _, _, row in pool]


def recent_semantic(db, member, space, now, days, hidden, include_private, vector, seen):
    from .vectors import document_hits, document_join, has_documents
    if vector is None or len(seen) >= 2 or not has_documents(db):
        return []
    scope = {row['id'] for row in seen}
    cutoff = now - datetime.timedelta(days=days or 3)
    rows = {row['id']: row for row in db.execute(
        'SELECT e.id,ref,at,title,status,progress,result,feeling,private,v.vec FROM life_experiences e' +
        document_join('life_experiences', 'e') + " WHERE member=? AND space=? AND source='user' AND correction='' AND (private=0 OR ?)",
        (member, space, include_private)) if row['ref'] not in hidden and row['id'] not in scope
        and (at := companion_recall.timestamp(row['at'])) and cutoff <= at <= now}
    ids = document_hits(((i, row['vec']) for i, row in rows.items()), vector, 2 - len(seen))
    return [{key: rows[i][key] for key in rows[i].keys() if key != 'vec'} for i in ids]


def imported(row):
    return {'来源': '导入的旧事', '记录': row['chat'], '原话': companion_recall.evidence_lines(row['evidence']),
            '时间': row['occurred_at'], '事项': row['title'],
            '状态': '按旧记录所述', '旧记录所述': row['body'][:120]}


def _insert(db, member, source, space, ref, day, at, title, status, thread, new_thread=False,
            progress='', result='', feeling='', related=None, private=False):
    created = db.execute(
        'INSERT OR IGNORE INTO life_experiences(member,source,space,ref,day,at,title,status,thread,progress,result,feeling,related,private) '
        'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id',
        (member, source, space, ref, day, at, title, status, thread, progress, result, feeling, related, private)).fetchone()
    if created:
        if new_thread:
            db.execute('UPDATE life_experiences SET thread=id WHERE id=?', (created[0],))
        return created[0]
    return db.execute('SELECT id FROM life_experiences WHERE member=? AND source=? AND space=? AND ref=?',
                      (member, source, space, ref)).fetchone()[0]


def _link(db, member, source, event):
    if source:
        db.execute('INSERT OR IGNORE INTO life_experience_originals VALUES(?,?,?,?)', (member, *source, event))


def claim_routine(db, member, day, now_hm):
    # Spend at most four slot attempts per day, including failures and restarts.
    return sorted(db.execute(
        "UPDATE day_plans SET detailed=1 WHERE id IN (SELECT id FROM day_plans WHERE member=? AND day=? "
        "AND end<=? AND status='done' AND with_user=0 AND detailed=0 ORDER BY end DESC LIMIT "
        "(SELECT max(0,4-count(*)) FROM day_plans WHERE member=? AND day=? AND detailed<>0)) "
        "RETURNING id,start,end,what", (member, day, now_hm, member, day)).fetchall(), key=lambda row: row['start'])


def save_routine(db, member, local, plans, entries):
    if not isinstance(entries, list):
        return
    by_id = {row['id']: row for row in plans}
    for entry in entries[:len(plans)]:
        if not isinstance(entry, dict) or type(slot := entry.get('时段编号')) is not int or slot not in by_id:
            continue
        title = _text(entry.get('事情'), 60)
        outcome = _text(entry.get('经过'), 240)
        if not title or not outcome or title == outcome or outcome == by_id[slot]['what']:
            continue
        end = datetime.time.fromisoformat(by_id[slot]['end'])
        at = datetime.datetime.combine(local.date(), end).astimezone().isoformat(timespec='seconds')
        _insert(db, member, 'own', ROUTINE_SPACE, slot, local.date().isoformat(), at, title, 'done', None,
                result=outcome, feeling=_text(entry.get('感受'), 120))


def _relative_routine_dates(today, query):
    dates = set()
    for match in _DAYS_AGO.finditer(query):
        count = match['count']
        if count is None:
            days = 3 if match[0] == '大前天' else 2
        elif count.isdecimal():
            days = int(count)
        else:
            head, ten, tail = count.partition('十')
            days = int(numeric(head or '一'))
            if ten:
                days = days * 10 + int(numeric(tail or '零'))
        if 2 <= days <= 30:
            dates.add((today - datetime.timedelta(days=days)).isoformat())
    return dates


def routine_context(db, member, day, query=''):
    rows = db.execute(
        "SELECT * FROM life_experiences WHERE member=? AND space=? AND source='own' AND status='done' "
        "AND correction='' AND private=0 AND day BETWEEN date(?,'-30 day') AND ? ORDER BY day DESC,at DESC",
        (member, ROUTINE_SPACE, day, day)).fetchall()
    today = datetime.date.fromisoformat(day)
    recent = (today - datetime.timedelta(days=1)).isoformat()
    dates = _relative_routine_dates(today, query)
    words = set(companion_recall.tokens(query))
    picked, older = [], []
    for row in rows:
        if row['day'] >= recent or row['day'] in dates or row['day'] in query:
            picked.append(row)
        elif len(older) < 3 and len(words.intersection(companion_recall.tokens(row['title'] + ' ' + row['result']))) >= 2:
            older.append(row)
    return [describe(row) for row in picked + older]


def diary_topic(net, member, day):
    with net.own.lock:
        row = net.own.db.execute('SELECT topic FROM chat_diary WHERE member=? AND day=? AND space=? AND topic_shown=0',
                                 (member, day, net.own_space)).fetchone()
    return row['topic'] if row else ''


def mark_diary_topic_shown(net, member, day):
    with net.own.lock:
        net.own.db.execute('UPDATE chat_diary SET topic_shown=1 WHERE member=? AND day=? AND space=?',
                           (member, day, net.own_space))


def personal_material(db, member, day, *, calendar=False, space=None):
    scope = f"day BETWEEN ? AND date(?,'+1 day') AND ({REVIEW_DAY})=?" if calendar else 'day=?'
    dates = (day, day, day) if calendar else (day,)
    rows = db.execute(
        f"SELECT * FROM life_experiences WHERE member=? AND {scope} AND source IN ('own','friend') "
        "AND status IN ('active','done') AND correction='' ORDER BY at,id", (member, *dates)).fetchall()
    diary = db.execute('SELECT body FROM chat_diary WHERE member=? AND space=? AND day=?',
                       (member, space, day)).fetchone() if space else None
    result = {row['id']: describe(row) for row in rows if row['related'] is None}
    for row in rows:
        if row['related'] in result:
            result[row['related']].setdefault('新朋友', []).append(describe(row) | {'经历': row['related']})
    return result, diary[0] if diary else ''


def personal_day(db, before):
    return db.execute(
        f"WITH dates AS (SELECT member,({REVIEW_DAY}) AS day FROM life_experiences WHERE source IN ('own','friend') "
        "AND status IN ('active','done') AND correction='' AND related IS NULL) "
        "SELECT member,day FROM dates WHERE day<? AND NOT EXISTS (SELECT 1 FROM life_identity_day_review r "
        "WHERE r.space='' AND r.lane=? AND r.member=dates.member AND r.day=dates.day) ORDER BY day,member",
        (before, PERSONAL_LANE)).fetchall()


def aliases(db, member, space, *, day=None, original=None):
    found = {}
    scope = ' AND a.original=?' if original is not None else ' AND e.day BETWEEN date(?,\'-1 day\') AND date(?,\'+1 day\')'
    values = (original,) if original is not None else (day, day)
    for original, event in db.execute(
        'SELECT a.original,a.event FROM life_experience_originals a JOIN life_experiences e ON e.id=a.event '
        'WHERE a.member=? AND a.space=?' + scope + ' ORDER BY a.original,a.event', (member, space, *values)):
        found.setdefault(original, []).append(event)
    return found


def corrected_originals(db, member, space):
    return dict(db.execute('SELECT original,reason FROM life_original_corrections WHERE member=? AND space=?',
                           (member, space)))


def recent_changes(db, member, space):
    return [dict(row) for row in db.execute(
        "SELECT day,reason,CASE WHEN space=? THEN original END AS original,event,status,correction,saved_at,growth_topic<>'' AS is_growth "
        "FROM life_identity_changes WHERE member=? AND "
        "(space=? OR (space='' AND event IN (SELECT id FROM life_experiences WHERE member=? AND source IN ('own','friend')))) "
        "ORDER BY status='pending' DESC,saved_at DESC LIMIT 40", (space, member, space, member))]


def recent_user_events(db, member, space, day, *, include_private=False):
    return [describe(row) for row in db.execute(
        "SELECT * FROM life_experiences WHERE member=? AND source='user' AND space=? AND day<=? AND correction='' "
        'AND (private=0 OR ?) ORDER BY day DESC,id DESC LIMIT 40', (member, space, day, include_private))]


def recent_personal_events(db, member, day, limit=40):
    return [describe(row) for row in db.execute(
        f"SELECT * FROM life_experiences WHERE member=? AND source IN ('own','friend') AND ({REVIEW_DAY})<? "
        "AND status IN ('active','done') AND correction='' AND related IS NULL ORDER BY day DESC,id DESC LIMIT ?",
        (member, day, limit))]


def growth_evidence(db, member, space, day, hidden):
    """Growth rests on the user's own words only; her planned day is never evidence (12-03)."""
    rows = db.execute(
        "SELECT *, day AS review_day FROM life_experiences WHERE member=? AND day BETWEEN date(?,'-6 day') AND date(?,'-1 day') "
        "AND correction='' AND related IS NULL AND private=0 AND status IN ('active','done') "
        "AND source='user' AND space=? ORDER BY day DESC,id DESC LIMIT 30",
        (member, day, day, space))
    return {row['id']: {'日期': row['review_day'], **describe(row)} for row in rows if row['ref'] not in hidden}


def growth_support(evidence, ids):
    if evidence is None or not isinstance(ids, list) or len(ids) != 2 or any(type(i) is not int or i not in evidence for i in ids):
        return ()
    first, second = (evidence[i] for i in ids)
    return tuple(ids) if first['日期'] != second['日期'] else ()


def valid_growth(db, member, event, support):
    return event is not None and db.execute(
        "SELECT count(*) FROM (SELECT DISTINCT title,progress,result FROM life_experiences "
        "WHERE member=? AND id IN (?,?,?) AND correction='' AND private=0 AND status IN ('active','done'))",
        (member, event, *support)).fetchone()[0] == 3


def _growth_key(topic):
    return ''.join(character.casefold() for character in topic if character.isalnum())


def growth_rows(db, member, space=None):
    scope = '' if space is None else " AND space IN (?, '')"
    args = (member,) if space is None else (member, space)
    return db.execute("SELECT * FROM life_identity_changes WHERE member=? AND growth_topic<>''" + scope
                      + " ORDER BY saved_at DESC", args).fetchall()


def active_growth(db, member, space=None):
    current = {}
    for row in growth_rows(db, member, space):
        key = _growth_key(row['growth_topic'])
        if row['status'] == 'valid' and key not in current:
            current[key] = row
    return list(current.values())


def review_change_sections(db, member, changes, space=None):
    active = {row['saved_at'] for row in active_growth(db, member, space)}
    growth = {row['saved_at']: {'主题': row['growth_topic'], '内容': row['growth_text'], 'status': row['status']}
              for row in growth_rows(db, member, space)[:24]}
    rest = []
    for row in changes:
        details = {key: value for key, value in row.items() if key not in ('saved_at', 'is_growth')}
        if row['is_growth']:
            growth.setdefault(row['saved_at'], {}).update(details)
        else:
            rest.append(details)
    labels = {'valid': '已被新版取代', 'pending': '待核对', 'revoked': '已撤回'}
    for stamp, row in growth.items():
        status = row.pop('status')
        row['状态'] = '生效中' if stamp in active else labels[status]
    return list(growth.values()), rest


def identity_change_stamp(db, member):
    now = datetime.datetime.now(datetime.timezone.utc)
    while True:
        stamp = now.isoformat(timespec='microseconds')
        if not db.execute('SELECT 1 FROM life_identity_changes WHERE member=? AND saved_at=?', (member, stamp)).fetchone():
            return stamp
        now += datetime.timedelta(microseconds=1)


def save_growth(db, member, space, day, change):
    topic, text, reason, original, event, support = change
    if original is not None:
        candidates = aliases(db, member, space, original=original).get(original, [])
        event = candidates[0] if len(candidates) == 1 else None
    if not valid_growth(db, member, event, support):
        return False
    ids = {event, *support}
    rows = db.execute("SELECT id,day AS growth_day FROM life_experiences WHERE member=? AND id IN (?,?,?) "
                      "AND day BETWEEN date(?,'-6 day') AND ? AND related IS NULL AND source='user' AND space=?",
                      (member, event, *support, day, day, space)).fetchall()
    days = {row['id']: row['growth_day'] for row in rows}
    if len(set(days.values())) != 3 or days.get(event) != day:
        return False
    for row in growth_rows(db, member):
        if row['status'] == 'revoked' and {row['event'], *json.loads(row['support'])} == ids:
            return False
    key = _growth_key(topic)
    if not key or any(_growth_key(row['growth_topic']) == key and row['growth_text'] == text
                      for row in active_growth(db, member, space)):
        return False
    stamp = identity_change_stamp(db, member)
    db.execute('INSERT INTO life_identity_changes(member,saved_at,space,day,reason,original,event,support,growth_topic,growth_text) '
               'VALUES(?,?,?,?,?,?,?,?,?,?)',
               (member, stamp, space, day, reason, original, event, json.dumps(support), topic, text))
    return True


def likeness_events(db, member, space, day):
    return {row['id']: describe(row) for row in db.execute(
        "SELECT * FROM life_experiences WHERE member=? AND day<=? AND correction='' AND related IS NULL AND private=0 "
        "AND status IN ('active','done') AND (source IN ('own','friend') OR (source='user' AND space=?)) "
        'ORDER BY day DESC,id DESC LIMIT 40', (member, day, space))}


def recent_rejections(db, member, space, now, *, include_private=False, hidden=()):
    cutoff = (now - datetime.timedelta(days=30)).isoformat()
    return [' '.join(filter(None, row[1:])) for row in db.execute(
        'SELECT e.ref,e.title,e.progress,e.result,e.feeling FROM life_memory_rejections r '
        'JOIN life_experiences e ON e.id=r.event WHERE e.member=? AND e.space=? AND r.rejected_at>? AND (e.private=0 OR ?) '
        'ORDER BY r.rejected_at DESC,e.id DESC', (member, space, cutoff, include_private)) if row[0] not in hidden]


def remember_user(db, member, space, day, proposals, words, *, now=None):
    """The model interprets the user; the store checks source, exact quote, and ownership of the thread."""
    if not isinstance(proposals, list):
        return
    corrected = corrected_originals(db, member, space)
    rejections = recent_rejections(db, member, space, now or datetime.datetime.now(datetime.timezone.utc), include_private=True)
    for item in proposals:
        if not isinstance(item, dict):
            continue
        original, thread = item.get('原话'), item.get('长线编号')
        title, quote = _text(item.get('事项'), 80), _text(item.get('用户原话'), 200)
        status = STATES.get(_text(item.get('状态'), 12))
        progress, result = (_text(item.get(key), 200) for key in ('进度', '结果'))
        if (type(original) is not int or original not in words or not title or not status or not quote
                or quote not in words[original][0] or status == 'done' and not result
                or original in corrected):
            continue
        private = item.get('私密') is True
        if thread is not None:
            valid = {row['thread']: row for row in active(db, member, space, as_of=day, include_private=True) if row['source'] == 'user'}
            if type(thread) is not int or thread not in valid:
                continue
            title = valid[thread]['title']
            private = private or bool(valid[thread]['private'])
        feeling = _text(item.get('感受'), 60)
        candidate = ' '.join(filter(None, (title, progress, result, feeling)))
        if any(companion_digest.rejected(candidate, previous) for previous in rejections):
            continue
        event = _insert(db, member, 'user', space, original, day, words[original][1], title, status, thread,
                        new_thread=thread is None and item.get('长线') is True, progress=progress, result=result,
                        feeling=feeling, private=private)
        _link(db, member, (space, original), event)


def correct_event(db, member, event, reason, source):
    """Later versions of the same line depended on the progress that was corrected."""
    original = db.execute('SELECT id,thread,day FROM life_experiences WHERE member=? AND id=?', (member, event)).fetchone()
    if not original:
        return
    db.execute("UPDATE life_experiences SET correction=?,correction_space=?,correction_original=? "
               "WHERE member=? AND correction='' AND "
               '(id=? OR (thread=? AND (day,id)>(?,?)))',
               (reason, *source, member, event, original['thread'], original['day'], event))
    db.execute("UPDATE life_experiences SET correction=?,correction_space=?,correction_original=? "
               "WHERE member=? AND correction='' AND related IN "
               "(SELECT id FROM life_experiences WHERE member=? AND correction<>'')", (reason, *source, member, member))
    db.execute("UPDATE life_identity_changes SET status='pending',correction=? WHERE member=? AND status='valid' "
               "AND (event IN (SELECT id FROM life_experiences WHERE member=? AND correction<>'') "
               "OR EXISTS(SELECT 1 FROM json_each(support) s JOIN life_experiences e ON e.id=s.value "
               "WHERE e.member=life_identity_changes.member AND e.correction<>''))", (reason, member, member))


def correct_original(db, member, space, original, reason, source=None):
    db.execute('INSERT OR IGNORE INTO life_original_corrections VALUES(?,?,?,?)', (member, space, original, reason))
    for (event,) in db.execute('SELECT event FROM life_experience_originals WHERE member=? AND space=? AND original=?',
                              (member, space, original)).fetchall():
        correct_event(db, member, event, reason, source or (space, original))
    db.execute("UPDATE life_identity_changes SET status='pending',correction=? "
               "WHERE member=? AND space=? AND original=? AND status='valid'", (reason, member, space, original))


def apply_corrections(db, member, space, corrections, words, targets, *, now=None):
    if not isinstance(corrections, list):
        return
    for item in corrections:
        if not isinstance(item, dict):
            continue
        original = item.get('用户编号')
        quote, reason = (_text(item.get(key), 200) for key in ('用户原话', '原因'))
        if type(original) is not int or original not in words or not quote or quote not in words[original][0] or not reason:
            continue
        event, quote_id = item.get('经历'), item.get('原话')
        if type(event) is int and ('经历', event) in targets:
            correct_event(db, member, event, reason, (space, original))
        elif type(quote_id) is int and quote_id != original and ('原话', quote_id) in targets:
            correct_original(db, member, space, quote_id, reason, (space, original))
        else:
            continue
        db.execute('INSERT OR IGNORE INTO life_memory_rejections(event,rejected_at) '
                   "SELECT id,? FROM life_experiences WHERE member=? AND source='user' AND space=? AND correction_space=? "
                   'AND correction_original=?', ((now or datetime.datetime.now(datetime.timezone.utc)).isoformat(),
                                                 member, space, space, original))


def event_valid(db, member, event):
    return db.execute("SELECT 1 FROM life_experiences WHERE member=? AND id=? AND correction='' AND private=0 "
                      "AND status IN ('active','done')", (member, event)).fetchone() is not None
