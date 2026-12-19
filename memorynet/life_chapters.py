"""Calendar chapters for companion chats, using each visible original's local time."""
import datetime
import json
import re
from dataclasses import dataclass

from . import lanes

DAY_START = 4
IDLE_SECONDS = 600
TITLE_LIMIT = 24
FIELDS = ('发生了什么', '情绪和关系', '约定', '第一次')
OUTSIDE_CHAT = ('draft', 'at_work')
LIFE_BOOKMARK_PROMPT = '''你在给生活聊天写一张日记式书签。日期由软件指定：{day}；这是当天第 {part} 段，只写这一段的原话。
只输出 JSON：{{"标题":"这天在本段最主要的一两件事，日期和段次留给软件，最终标题二十四字以内","讲了":["逐项列出聊了什么"],"发生了什么":["实际发生的事"],"情绪和关系":["原话可见的感受或相处变化"],"约定":["约好的事和仍未兑现的事"],"第一次":["第一次做的事"],"要记着的":[{{"内容":"值得记住的细节","原话":[原话编号]}}],"一句话":"简述这一段，方便以后接上话题","推翻":[{{"章":前面某章的编号,"改了什么":"一句话"}}],"相关":[{{"章":前面某章的编号,"为什么":"一句话"}}]}}
有人就用名字。跟着这一段的主要语言写一份，混写时以用户说明为准，文件名、编号、版本号和引用保持原样。只有原话能支持的内容才写，没有就留空，不替任何人补感受或经历。早前的书签只用来判断推翻和相关。
陪伴成员说起自己、以后要前后一致的话（自己的经历、喜好、身边的人、答应别人的事），也写进「要记着的」，写清是谁说的。随口说的打算写成「说过打算……」，不写成已经做了。

本段原话：
{text}

早前书签：
{earlier}'''


@dataclass(frozen=True)
class Rules:
    gap: int | None
    rounds: int | None
    chars: int
    topic: float | None
    day: int | None
    bookmark: str


def rules_for(net, gap, rounds, chars, topic, bookmark):
    if getattr(net, 'calendar_chapters', getattr(net, 'own_life', False)):
        return Rules(None, None, chars, None, DAY_START, LIFE_BOOKMARK_PROMPT)
    return Rules(getattr(net, 'gap_seconds', gap), rounds, chars, topic, None, bookmark)


def local_day(created, boundary=DAY_START, tz=None):
    stamp = datetime.datetime.fromisoformat(created) if isinstance(created, str) else created
    local = stamp.astimezone(tz)
    return (local.date() - datetime.timedelta(days=int(local.hour < boundary))).isoformat()


def ensure(db):
    db.execute('CREATE TABLE IF NOT EXISTS life_chapter_days(chapter INTEGER PRIMARY KEY, lane TEXT NOT NULL, '
               'day TEXT NOT NULL, part INTEGER NOT NULL, chars INTEGER NOT NULL, details TEXT NOT NULL DEFAULT \'{}\', '
               'UNIQUE(lane, day, part))')
    db.execute('CREATE TABLE IF NOT EXISTS life_chapter_reviewed(lane TEXT NOT NULL, day TEXT NOT NULL, PRIMARY KEY(lane,day))')


def details(db, chapter):
    return db.execute('SELECT * FROM life_chapter_days WHERE chapter=?', (chapter,)).fetchone()


def legacy_starts(db):
    """A legacy chapter keeps everything through the end of its final user round."""
    return dict(db.execute(
        "WITH legacy AS (SELECT original.lane, max(c.last_round) AS last_round FROM chapters c "
        "JOIN originals original ON original.id=c.last_round WHERE NOT EXISTS "
        "(SELECT 1 FROM life_chapter_days d WHERE d.chapter=c.id) GROUP BY original.lane) "
        "SELECT legacy.lane, COALESCE((SELECT min(n.id) FROM originals n WHERE n.speaker='user' "
        "AND n.lane=legacy.lane AND n.id>legacy.last_round), 9223372036854775807) FROM legacy"))


def pending(net, limit, *, before=None):
    with net.lock:
        starts = legacy_starts(net.db)
        rows = net.db.execute(
            "SELECT o.id, o.lane, o.created FROM originals o WHERE o.session NOT IN (?,?) "
            "AND NOT EXISTS (SELECT 1 FROM life_outbox delivery WHERE delivery.original=o.id "
            "AND (delivery.state='waiting' OR delivery.shown=0)) "
            "AND NOT EXISTS (SELECT 1 FROM chapter_rounds r WHERE r.round=o.id) "
            "AND NOT EXISTS (SELECT 1 FROM hidden_rounds h WHERE h.round=(SELECT max(u.id) FROM originals u "
            "WHERE u.speaker='user' AND u.lane=o.lane AND u.id<=o.id)) ORDER BY o.id", OUTSIDE_CHAT)
        result = []
        for row in rows:
            if (row['id'] >= starts.get(row['lane'], 0) and (before is None or local_day(row['created']) < before)
                    and net.care_original_text(row['id'])):
                result.append(row['id'])
                if len(result) == limit:
                    break
        return result


def place(net, original, rules):
    with net.lock:
        db = net.db
        existing = db.execute('SELECT chapter FROM chapter_rounds WHERE round=?', (original,)).fetchone()
        if existing:
            return existing['chapter']
        row = db.execute('SELECT lane, created, session FROM originals WHERE id=?', (original,)).fetchone()
        if not row or row['session'] in OUTSIDE_CHAT or original < legacy_starts(db).get(row['lane'], 0):
            return None
        if db.execute('SELECT 1 FROM hidden_rounds WHERE round=?', (lanes.round_of(net, original),)).fetchone():
            return None
        word = net.care_original(original)
        if not word or not word['text'] or word.get('life_delivery_state') == 'waiting':
            return None
        lane, day = row['lane'], local_day(row['created'], rules.day)
        length = len(word['text'])
        current = db.execute('SELECT * FROM life_chapter_days WHERE lane=? AND day=? ORDER BY part DESC LIMIT 1',
                             (lane, day)).fetchone()
        now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')
        db.execute('SAVEPOINT calendar_chapter')
        try:
            if current is None or current['chars'] + length > rules.chars:
                chapter = db.execute('INSERT INTO chapters(first_round,last_round,rounds,created,updated) VALUES(?,?,1,?,?)',
                                     (original, original, now, now)).lastrowid
                part = current['part'] + 1 if current else 1
                db.execute('INSERT INTO life_chapter_days(chapter,lane,day,part,chars) VALUES(?,?,?,?,?)',
                           (chapter, lane, day, part, length))
                previous = current['chapter'] if current else db.execute(
                    'SELECT c.id FROM chapters c JOIN originals o ON o.id=c.last_round '
                    'WHERE o.lane=? AND c.id<? ORDER BY c.id DESC LIMIT 1', (lane, chapter)).fetchone()
                if previous is not None:
                    db.execute('INSERT OR IGNORE INTO chapter_links VALUES(?,?,?)',
                               (previous if current else previous[0], chapter, 'part' if current else 'continues'))
            else:
                chapter = current['chapter']
                db.execute('UPDATE chapters SET first_round=min(first_round,?),last_round=max(last_round,?),'
                           'rounds=rounds+1,updated=? WHERE id=?', (original, original, now, chapter))
                db.execute('UPDATE life_chapter_days SET chars=chars+? WHERE chapter=?', (length, chapter))
            db.execute('INSERT INTO chapter_rounds VALUES(?,?)', (chapter, original))
            db.execute('RELEASE calendar_chapter')
        except BaseException:
            db.execute('ROLLBACK TO calendar_chapter')
            db.execute('RELEASE calendar_chapter')
            raise
    return chapter


def waiting_days(db):
    return {(lane, local_day(created)) for lane, created in db.execute(
        "SELECT o.lane,o.created FROM life_outbox d JOIN originals o ON o.id=d.original WHERE d.state='waiting'")}


def review_candidate(net):
    with net.lock:
        cutoffs = getattr(net, 'life_review_cutoffs', {})
        if not cutoffs or pending(net, 1, before=max(cutoffs.values())):
            return None
        groups = net.db.execute(
            'SELECT DISTINCT d.lane, d.day FROM life_chapter_days d WHERE d.day<? AND NOT EXISTS '
            '(SELECT 1 FROM life_chapter_reviewed r WHERE r.lane=d.lane AND r.day=d.day) ORDER BY d.day,d.lane',
            (max(cutoffs.values()),))
        waiting = waiting_days(net.db)
        for lane, day in groups:
            if (day < max(cutoffs.get(lane, ''), cutoffs.get(None, ''))
                    and not any(lane == other and when <= day for other, when in waiting)):
                return lane, day
    return None


def rows(db, chapter):
    return db.execute('SELECT o.id, o.speaker, o.member, o.session, o.created FROM originals o '
                      'JOIN chapter_rounds r ON r.round=o.id WHERE r.chapter=? ORDER BY o.id', (chapter,)).fetchall()


def day_rows(db, lane, day):
    return db.execute('SELECT o.id,o.speaker,o.member,o.session,o.created FROM life_chapter_days d '
                      'JOIN chapter_rounds r ON r.chapter=d.chapter JOIN originals o ON o.id=r.round '
                      'WHERE d.lane=? AND d.day=? ORDER BY o.id', (lane, day)).fetchall()


def is_today(db, chapter, now=None):
    row = db.execute('SELECT day FROM life_chapter_days WHERE chapter=?', (chapter,)).fetchone()
    return bool(row) and row[0] == local_day(now or datetime.datetime.now().astimezone())


def today_notes(db, chapter, now=None):
    """What today's bookmark says to keep in mind (要记着的), one line each: the last few lines of chat that a proactive
    turn sees may have rolled past it, and the one-line summary leaves it out (Codex review 2026-12-04)."""
    if not is_today(db, chapter, now):
        return []
    return [line for line in sections(details(db, chapter)['details']) if line.startswith('要记着的：')]


def add_today_notes(net, chapter, text, room, mine=None):
    """A recent chapter's line with today's notes after it, as many as fit in `room` characters: the line itself is
    never pushed out. mine: her own name in them says "我" (chapters.as_mine)."""
    with net.lock:
        notes = today_notes(net.db, chapter)
    for note in notes:
        note = '　' + (mine(note) if mine else note)
        if len(text) + len(note) + 1 > room:
            break
        text += '\n' + note
    return text


def due_today(net, now=None):
    """Today's words not yet in a written bookmark: not placed yet, or in a chapter written before them."""
    day = local_day(now or datetime.datetime.now().astimezone())
    with net.lock:
        return bool(pending(net, 1)) or net.db.execute(
            'SELECT 1 FROM life_chapter_days d JOIN chapters c ON c.id=d.chapter WHERE d.day=? AND c.written<c.rounds '
            'LIMIT 1', (day,)).fetchone() is not None


def quiet_in(net, now=None):
    """Seconds until the last word said in the chat is IDLE_SECONDS old; 0 once it is (Codex review 2026-12-04: a
    chat left nine minutes after its last word waited ten more)."""
    now = now or datetime.datetime.now().astimezone()
    with net.lock:
        (last,) = net.db.execute('SELECT max(created) FROM originals WHERE session NOT IN (?,?)', OUTSIDE_CHAT).fetchone()
    if not last:
        return 0
    return max(0.0, IDLE_SECONDS - (now - datetime.datetime.fromisoformat(last).astimezone()).total_seconds())


def quiet_lanes(db, now):
    """Lanes nobody has said anything in for IDLE_SECONDS."""
    cutoff = (now - datetime.timedelta(seconds=IDLE_SECONDS)).astimezone(datetime.timezone.utc)
    return {lane for lane, last in db.execute(
        'SELECT lane, max(created) FROM originals WHERE session NOT IN (?,?) GROUP BY lane', OUTSIDE_CHAT)
            if datetime.datetime.fromisoformat(last).astimezone() <= cutoff}


def stale(net, limit, now=None):
    """Bookmarks to write: earlier days, and today's once its lane has been quiet for IDLE_SECONDS (fish
    soul-memory.js:588, "聊完自动记"; user 2026-12-04), so what she said today is remembered the same day."""
    now = now or datetime.datetime.now().astimezone()
    day = local_day(now)
    if pending(net, 1, before=day):
        return []
    waiting = waiting_days(net.db)
    rows = net.db.execute(
        "SELECT c.id,d.lane,d.day FROM chapters c LEFT JOIN life_chapter_days d ON d.chapter=c.id "
        "WHERE c.written<c.rounds AND (d.day<=? OR (d.chapter IS NULL AND c.title='')) ORDER BY c.id DESC", (day,))
    quiet = None
    result = []
    for chapter, lane, date in rows:
        if (lane, date) in waiting:
            continue
        if date == day:  # still being talked: only after a pause, with all of it placed
            if quiet is None:
                quiet = set() if pending(net, 1) else quiet_lanes(net.db, now)
            if lane not in quiet:
                continue
        result.append(chapter)
    return result[:limit]


def metadata_for_bookmark(db, chapter):
    day = details(db, chapter)
    if day is None:
        return {}, False
    multiple = db.execute('SELECT count(*)>1 FROM life_chapter_days WHERE lane=? AND day=?',
                          (day['lane'], day['day'])).fetchone()[0]
    return {'day': day['day'], 'part': day['part']}, bool(multiple)


def display_day(db, chapter, year):
    day = db.execute('SELECT day FROM life_chapter_days WHERE chapter=?', (chapter,)).fetchone()
    if day:
        stamp = datetime.date.fromisoformat(day[0])
        return '（' + stamp.strftime('%m/%d' if stamp.year == year else '%Y/%m/%d') + '）'
    return ''


def title_of(value, day, part, multiple):
    head = day[5:] + ' '
    suffix = f'（第 {part} 段）' if multiple else ''
    clean = re.sub(r'^(?:\d{4}[-/])?\d{1,2}[-/]\d{1,2}\s*', '', value)
    clean = re.sub(r'[（(]第\s*\d+\s*段[）)]$', '', clean).strip()
    return head + (clean or '生活聊天')[:TITLE_LIMIT - len(head) - len(suffix)].rstrip() + suffix


def verified_bookmark(net, value, scope, multiple, visible, title, summary, covers):
    ids = {r['id'] for r in visible if net.care_original_text(r['id'])}
    return title_of(title, **scope, multiple=multiple), bookmark_fields(value, ids), summary or '；'.join(covers)[:100]


def bookmark_fields(value, ids):
    result = {}
    for key in FIELDS:
        items = value.get(key) or []
        if isinstance(items, str):
            items = [items]
        if isinstance(items, list):
            result[key] = [' '.join(s.split())[:160] for s in items if isinstance(s, str) and s.strip()][:12]
    given = value.get('要记着的')
    notes = []
    for item in given if isinstance(given, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get('内容'), str):
            continue
        text = ' '.join(item['内容'].split())[:160]
        refs = item.get('原话') or []
        refs = refs if isinstance(refs, list) else [refs]
        refs = dict.fromkeys(int(ref) for item in refs if (ref := str(item).strip().lstrip('#')).isascii()
                             and ref.isdigit() and len(ref) <= 18 and int(ref) in ids)
        if text:
            notes.append({'内容': text, '原话': list(refs)[:6]})
            if len(notes) >= 12:
                break
    result['要记着的'] = notes
    return result


def save_details(db, chapter, fields):
    raw = json.dumps(fields, ensure_ascii=False)
    db.execute('UPDATE life_chapter_days SET details=? WHERE chapter=?', (raw, chapter))
    return raw


def sections(raw):
    fields = json.loads(raw or '{}')
    lines = [key + '：' + '；'.join(fields[key]) for key in FIELDS if fields.get(key)]
    for note in fields.get('要记着的', ()):
        refs = '、'.join(f'#{ref}' for ref in note['原话'])
        lines.append('要记着的：' + note['内容'] + (f'（原话 {refs}）' if refs else ''))
    return lines
