"""User-only review and attribution of legacy memory."""
import datetime
import re
import sqlite3
from contextlib import closing

from . import companion_user_profile, own


def _diary(chat, body):
    member = body.get('member')
    if not isinstance(member, str) or member not in chat.companions:
        raise ValueError('找不到这位陪伴成员。')
    before = body.get('before', '9999')
    if not isinstance(before, str) or not re.fullmatch(r'9999|\d{4}-\d{2}-\d{2}', before):
        raise ValueError('无效的日记日期。')
    entries = own.diary_entries(own.store(chat.root, True), member, before, details=True)
    names = {space['id']: space['name'] for space in chat.spaces.lives()}
    for row in entries:
        row['space_name'] = '升级前，合写' if row['legacy'] else names.get(row['space'], '已移除的聊天')
    return {'name': chat.label(member), 'entries': entries[:30], 'before': entries[29]['day'] if len(entries) > 30 else ''}


def _unclaimed(db, after=0):
    return [dict(row) for row in db.execute(
        "SELECT id,member,title,body FROM self_notes n WHERE n.space NOT LIKE 'memory/%' "
        "AND n.id>? AND NOT EXISTS(SELECT 1 FROM claimed_notes c WHERE c.legacy=n.id) ORDER BY n.id LIMIT 51",
        (after,))]


def _unassigned_home(app):
    folder = app.home_data_dir() / 'home'
    rows = []
    ledger = folder / 'ledger.db'
    if ledger.is_file():
        with closing(sqlite3.connect(ledger.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='wake_events'").fetchone():
                clause = " AND space=''" if any(row[1] == 'space' for row in db.execute('PRAGMA table_info(wake_events)')) else ''
                rows += [dict(member=m, label='唤醒', text=t) for m, t in db.execute(
                    "SELECT member_id,result FROM wake_events WHERE status='pending'" + clause + ' ORDER BY rowid DESC LIMIT 30')]
    unassigned = folder / 'by-work' / 'unassigned'
    for member in app.chat.work_members:
        for root in (unassigned, folder):
            path = root / member / 'net.db'
            if not path.is_file():
                continue
            with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='home_pending'").fetchone():
                    rows += [dict(member=member, label='待感知', text=row[0]) for row in db.execute(
                        'SELECT text FROM home_pending ORDER BY id DESC LIMIT 10')]
    return rows[:50]


def act(app, action, body):
    chat = app.chat
    if action == 'companion_diary':
        return _diary(chat, body)
    life = body.get('life') is True
    area = chat.spaces.lives() if life else chat.spaces.linked_work()
    targets = {space['id']: space for space in area}
    store = own.store(chat.root, life)
    if action == 'memory_ownership':
        after = body.get('after', 0)
        if type(after) is not int or after < 0:
            raise ValueError('找不到这页旧记忆。')
        with store.lock:
            rows = _unclaimed(store.db, after)
            profiles, pages = [], []
            if life:
                profiles = [dict(member=m, field=f, label=companion_user_profile.FIELDS.get(f, f), value=v)
                            for m, f, v in store.db.execute(
                                "SELECT member,field,value FROM companion_user_profile WHERE value<>'' "
                                "AND member NOT LIKE '[%' ORDER BY member,field") if m in chat.companions]
                pages = [dict(member=m, updated=when, text=text, paragraphs=text.splitlines())
                         for m, text, when in store.db.execute('SELECT member,text,updated FROM identity_pages')
                         if m in chat.companions]
        return {'notes': rows[:50], 'next': rows[49]['id'] if len(rows) > 50 else 0,
                'profiles': profiles, 'pages': pages, 'home': [] if life else _unassigned_home(app),
                'targets': [dict(id=s['id'], name=s['name'], members=s.get('members', [])) for s in area]}
    target, kind = body.get('space'), body.get('kind')
    if target is not None and not isinstance(target, str):
        raise ValueError('请选择有效的空间。')
    if action != 'memory_ownership_claim':
        raise ValueError('找不到这项旧记忆操作。')
    with store.lock, store.db:
        db = store.db
        db.execute('BEGIN IMMEDIATE')
        if kind == 'note':
            key = body.get('id')
            if type(key) is not int or target not in targets:
                raise ValueError('请先选择这条笔记所属的空间。')
            row = db.execute("SELECT member,title,body,source,created FROM self_notes n WHERE id=? "
                             "AND n.space NOT LIKE 'memory/%' AND NOT EXISTS("
                             "SELECT 1 FROM claimed_notes c WHERE c.legacy=n.id)", (key,)).fetchone()
            if row is None or (life and row['member'] not in targets[target].get('members', ())):
                raise ValueError('这条旧笔记已认领，或该聊天里没有这位成员。')
            member, title, text, _, created = row
            if db.execute('SELECT 1 FROM self_notes WHERE space=? AND member=? AND title=?',
                          ('memory/' + target, member, title)).fetchone():
                raise ValueError('该空间已有同名笔记，旧笔记仍留在待认领。')
            own._memory_note(db, target, member, title, text, None, created)
            db.execute('INSERT INTO claimed_notes VALUES(?,?)', (key, target))
        elif life and kind in ('profile', 'paragraph'):
            member = body.get('member')
            if not isinstance(member, str) or member not in chat.companions:
                raise ValueError('找不到这位陪伴成员。')
            if kind == 'profile':
                field = body.get('field')
                if target != '*' and (target not in targets or member not in targets[target].get('members', ())):
                    raise ValueError('请先选择角色通用资料或这位角色所在的聊天。')
                value = companion_user_profile._rows(db, member).get(field, ('', False, None))[0] if isinstance(field, str) else ''
                if not value or field not in companion_user_profile.FIELDS:
                    raise ValueError('找不到这栏旧资料。')
                companion_user_profile.merge(db, member, {field: value}, by_user=True, space=target)
            else:
                row = db.execute('SELECT text FROM identity_pages WHERE member=?', (member,)).fetchone()
                index = body.get('index')
                lines = row['text'].splitlines() if row else []
                if type(index) is not int or not 0 <= index < len(lines) or not lines[index].strip():
                    raise ValueError('找不到这段旧自述。')
                line = lines[index]
                current = db.execute("SELECT text FROM memory_identity WHERE space='' AND member=?", (member,)).fetchone()
                page = current['text'] if current else ''
                if line not in page.splitlines():
                    when = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='microseconds')
                    db.execute("INSERT INTO memory_identity VALUES('',?,?,?) ON CONFLICT(space,member) "
                               "DO UPDATE SET text=excluded.text,updated=excluded.updated",
                               (member, '\n'.join(filter(None, (page, line))), when))
        else:
            raise ValueError('找不到这条旧记忆。')
    return {'ok': True}
