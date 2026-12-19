"""Monthly companion reviews for the user's window."""
import datetime
import json
from difflib import SequenceMatcher

from . import chapters, life_browse, life_chapters, life_experiences, original_profile, own
from .net import MemoryNet
from .notes import strip_tool_calls


def _month(stamp):
    try:
        return life_chapters.local_day(stamp)[:7]
    except (TypeError, ValueError, OverflowError, OSError):
        return ''


def _text_record(net, row):
    record = net.care_original(row['id'])
    if not record:
        return ''
    return (record['text'] if row['speaker'] == 'user' else strip_tool_calls(record['text'])).strip()


def _originals(net, member):
    return chapters.visible_rows(net, net.db.execute(
        "SELECT id,speaker,member,session,created FROM originals WHERE lane='' AND session NOT IN (?,?) "
        "AND (speaker='user' OR (speaker='ai' AND member=?)) "
        "AND NOT EXISTS (SELECT 1 FROM life_outbox WHERE original=originals.id AND shown=0) ORDER BY id",
        (*life_chapters.OUTSIDE_CHAT, member)))


def _changes(db, member, space):
    return db.execute(
        "SELECT c.*,e.title,e.at,e.progress,e.result,e.status AS event_status,e.correction AS event_correction "
        "FROM life_identity_changes c LEFT JOIN life_experiences e ON e.id=c.event AND e.member=c.member "
        "AND (e.source IN ('own','friend') OR e.space=?) "
        "WHERE c.member=? AND c.growth_topic='' AND c.space IN (?,'') ORDER BY c.saved_at", (space, member, space)).fetchall()


def _corrections(db, member, space):
    corrected = life_experiences.corrected_originals(db, member, space)
    corrected.update((oid, reason) for oid, reason in db.execute(
        "SELECT original,correction FROM day_reply_reviews WHERE member=? AND space=? AND correction<>''",
        (member, space)))
    return corrected


def _status(change, originals, corrected):
    original = change['original']
    personal = change['space'] == ''
    pending = change['correction'] or change['event_correction'] or (corrected.get(original) if not personal else '')
    if pending or change['status'] == 'pending':
        return 'pending', pending or ''
    if change['event_status'] in ('active', 'done') or (not personal and original in originals):
        return 'verified', ''
    return 'insufficient', ''


def _revisions(db, member):
    return db.execute(
        'SELECT previous,previous_at,saved_at FROM life_identity_review WHERE member=? AND saved_at IS NOT NULL '
        'UNION ALL SELECT previous,previous_at,saved_at FROM life_identity_day_review '
        'WHERE member=? AND saved_at IS NOT NULL', (member, member)).fetchall()


def _difference(previous, page):
    if previous is None or page is None:
        return None
    return [{'before': previous[a:b], 'after': page[c:d]}
            for tag, a, b, c, d in SequenceMatcher(None, previous, page, autojunk=False).get_opcodes()
            if tag != 'equal']


def _reference(db, member):
    source = db.execute('SELECT c.id FROM external_chats c JOIN external_profiles p ON p.chat=c.id '
                        'WHERE c.member=? ORDER BY c.id DESC LIMIT 1', (member,)).fetchone()
    likeness = db.execute('SELECT day FROM life_original_likeness WHERE member=?', (member,)).fetchone()
    return {'source': source[0] if source else None, 'checked': likeness[0] if likeness else '',
            'traits': [row['value'] for row in original_profile.confirmed_traits(db, member)]}


def _comparison(db, net, member, space, month):
    first = datetime.date.fromisoformat(month + '-01')
    previous = (first - datetime.timedelta(days=1)).isoformat()[:7] if first > datetime.date.min else ''
    corrected = _corrections(db, member, space)
    changes = [row for row in _changes(db, member, space) if _month(row['saved_at']) == month]
    totals = {month: [], previous: []}
    valid_refs = set()
    if net is not None:
        references = {row['original'] for row in changes if row['space'] == space} - corrected.keys()
        with net.lock:
            for row in _originals(net, member):
                key, oid = _month(row['created']), row['id']
                sample = key and key in totals and oid not in corrected and row['speaker'] == 'ai'
                if (sample or oid in references) and (text := _text_record(net, row)):
                    if sample:
                        totals[key].append(len(''.join(text.split())))
                    if oid in references:
                        valid_refs.add(oid)
    current, last = totals[month], totals[previous]
    average = sum(current) / len(current) if len(current) >= original_profile.MIN_SAMPLES else None
    difference = average - sum(last) / len(last) if average is not None and len(last) >= original_profile.MIN_SAMPLES else None
    return {'samples': len(current), 'average': round(average, 1) if average is not None else None,
            'difference': round(difference, 1) if difference is not None else None, 'previous_samples': len(last),
            'verified': sum(_status(row, valid_refs, corrected)[0] == 'verified' for row in changes)}


def _latest_month(originals, changes, before):
    dates = (_month(row['created']) for row in originals)
    saved = (_month(row['saved_at']) for row in changes)
    return max(max((value for value in dates if value < before), default=''),
               max((value for value in saved if value < before), default=''))


def _report(db, net, member, space, month, before):
    changes = _changes(db, member, space)
    last = (datetime.date.fromisoformat(before + '-01') - datetime.timedelta(days=1)).isoformat()[:7]
    with net.lock:
        rows = _originals(net, member)
    month = month or _latest_month(rows, changes, before) or last
    corrected = _corrections(db, member, space)
    recent = [row for row in changes if month and _month(row['saved_at']) == month]
    previous, later = {}, {}
    for row in _revisions(db, member):
        previous[row['saved_at']] = row['previous']
        if row['previous_at']:
            later[row['previous_at']] = row['previous']
    entries = []
    with net.lock:
        evidence = {row['original'] for row in recent if row['space'] == space and row['original'] is not None}
        originals = {row['id']: row for row in rows
                     if row['id'] in evidence and _text_record(net, row)}
    for row in recent:
        stamp = row['saved_at']
        status, correction = _status(row, originals, corrected)
        event = {'title': row['title'], 'when': row['at'], 'result': row['result'] or row['progress']} if row['title'] else None
        original = row['original'] if row['space'] == space and row['original'] in originals else None
        page = row['page'] if row['page'] is not None else later.get(stamp)
        entries.append({'saved_at': stamp, 'personal': row['space'] == '', 'reason': row['reason'], 'event': event,
                        'original': original, 'status': status, 'correction': correction,
                        'difference': _difference(previous.get(stamp), page)})
    has_data = bool(entries) or any(_month(row['created']) == month for row in rows)
    return {'month': month, 'last': last, 'has_data': has_data, 'entries': entries, 'reference': _reference(db, member),
            'undated': sum(not _month(row['saved_at']) for row in changes)}


def _growth_entries(db, member, space):
    active = {row['saved_at'] for row in life_experiences.active_growth(db, member)}
    entries = []
    for row in life_experiences.growth_rows(db, member):
        events = db.execute("SELECT day,title,COALESCE(NULLIF(result,''),progress) AS detail FROM life_experiences "
                            "WHERE member=? AND id IN (?,?,?) "
                            "AND private=0 AND (source IN ('own','friend') OR space=?) ORDER BY day,id",
                            (member, row['event'], *json.loads(row['support']), space)).fetchall()
        status = 'active' if row['saved_at'] in active else 'superseded' if row['status'] == 'valid' else row['status']
        entries.append({'id': row['saved_at'], 'topic': row['growth_topic'], 'text': row['growth_text'],
                        'reason': row['reason'], 'status': status, 'evidence': [dict(event) for event in events]})
    return entries


def window_action(app, room, action, body):
    chat = room.space()
    members = chat.get('members', [])
    if (chat.get('life') != 'single' or len(members) != 1 or members[0] not in room.companions
            or app.view is not room):
        raise ValueError('请在这位陪伴成员的单聊里查看每月变化。')
    member, space, net = members[0], chat['id'], room.net
    store = own.of(net)
    if action == 'monthly_growth_revoke':
        item = body.get('id')
        if not isinstance(item, str) or not item or len(item) > 50:
            raise ValueError('找不到这条性格变化。')
        with store.lock:
            changed = store.db.execute("UPDATE life_identity_changes SET status='revoked' "
                                       "WHERE member=? AND saved_at=? AND growth_topic<>'' AND status<>'revoked'",
                                       (member, item)).rowcount
            if not changed and not store.db.execute("SELECT 1 FROM life_identity_changes WHERE member=? AND saved_at=? "
                                                    "AND growth_topic<>'' AND status='revoked'", (member, item)).fetchone():
                raise ValueError('找不到这条性格变化。')
        return {'revoked': True}

    before = _month(datetime.datetime.now())
    month = body.get('month', '')
    if month:
        try:
            day = datetime.date.fromisoformat(month + '-01')
            if day.isoformat()[:7] != month or month >= before:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError('请选择一个已结束的月份。') from None
    elif month != '' or action == 'monthly_compare':
        raise ValueError('请选择一个已结束的月份。')

    candidates = {row['members'][0]: row for row in room.spaces.lives()
                  if row.get('life') == 'single' and not row.get('isolated') and not chat.get('isolated')
                  and row['members'][0] != member and row['members'][0] in room.companions}
    if action == 'monthly_review':
        with store.lock:
            report = _report(store.db, net, member, space, month, before)
            report['growth'] = _growth_entries(store.db, member, space)
            report['browsed'] = life_browse.month(store.db, member, report['month'])  # user 2026-12-03: shown here
            monthly_growth = [row for row in report['growth'] if _month(row['id']) == report['month']]
            report['has_data'] = report['has_data'] or bool(monthly_growth) or bool(report['browsed'])
            report['has_verified_growth'] = any(row['status'] in ('active', 'superseded') for row in monthly_growth)
        return dict(report, choices=[{'id': mid, 'name': room.label(mid)} for mid in candidates])

    other = body.get('other')
    if not isinstance(other, str) or other not in candidates:
        raise ValueError('请选择另一位有陪伴单聊的成员。')
    target = candidates[other]['id']
    with store.lock:
        left = _comparison(store.db, net, member, space, month)
        opened = app.open_room(target)
        if opened is not None:
            right = _comparison(store.db, opened.net, other, target, month)
        else:
            with room.spaces.lock:
                folder = room.spaces.folder(target)
                snapshot = MemoryNet(folder, read_only=True) if any(
                    (folder / name).is_file() for name in ('net.db', 'net.mnc')) else None
            try:
                right = _comparison(store.db, snapshot, other, target, month)
            finally:
                if snapshot is not None:
                    snapshot.close()
    return {'left': left, 'right': right}
