"""Events and relationship stages supported by one imported transcript."""
import datetime
import json
import re

from .secret_scrub import scrub
from .textindex import purpose_score


GUIDE = (
    '如果有足够依据，可在同一对象顺带加“大事”和“关系变化”两个数组。两个数组都可省略。'
    '大事只留两人之间值得记的大事，如认识、第一次见面、在一起、争执和好、搬家或换工作；最多两条。'
    '格式 {"日期":"YYYY-MM-DD 或 YYYY-MM","内容":"一句话，最多100字","依据":[原话编号],"不确定":false,"私密":false}。'
    '关系变化最多两条，格式 {"开始":"YYYY-MM-DD 或 YYYY-MM","阶段":"记录说的是哪种关系","依据":[原话编号],"不确定":false,"私密":false}。'
    '只记新阶段或有明确依据的关系状态。同一阶段不重复。不能从亲近语气猜恋爱。'
    '日期不详就留空，有月份但不知道哪天只写月份。拿不准标“不确定”，没有任何依据就省略。'
    '依据必须在本组，记忆或条目涉及私密时标“私密”，不把私密内容写进公开的大事或关系变化。'
    '有附加条目时缩短记忆正文，整个对象约650字以内（对用户的了解另计）。'
)


def ensure(db):
    db.execute('CREATE TABLE IF NOT EXISTS external_history_items(chat INTEGER NOT NULL, kind TEXT NOT NULL, '
               'key TEXT NOT NULL, payload TEXT NOT NULL, locked INTEGER NOT NULL DEFAULT 0, '
               'deleted INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(chat,kind,key))')


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}(?:-[0-9]{2})?', value):
        return ''
    try:
        datetime.date.fromisoformat(value + '-01' if len(value) == 7 else value)
    except ValueError:
        return ''
    return value


def _text(value, maximum):
    return scrub(' '.join(value.split())[:maximum]) if isinstance(value, str) else ''


def _put(db, chat, kind, key, item):
    db.execute('INSERT INTO external_history_items(chat,kind,key,payload) VALUES(?,?,?,?) '
               'ON CONFLICT(chat,kind,key) DO UPDATE SET payload=excluded.payload '
               'WHERE locked=0 AND deleted=0', (chat, kind, key, json.dumps(item, ensure_ascii=False)))


def collect(db, chat, part, value, lines, rows):
    if value.get('私密') is True:
        return
    known = {line[0] for line in lines}
    for kind, field, text_key, date_key, maximum in (
            ('event', '大事', '内容', '日期', 100), ('signal', '关系变化', '阶段', '开始', 40)):
        items = value.get(field)
        if not isinstance(items, list):
            continue
        for position, item in enumerate(items[:2]):
            if not isinstance(item, dict):
                continue
            refs = item.get('依据')
            if (not isinstance(refs, list) or not 1 <= len(refs) <= 6
                    or any(type(line) is not int or line not in known for line in refs)):
                continue
            if item.get('私密') is True:
                _put(db, chat, 'private', f'{part}.{kind}.{position}', refs)
                continue
            text = _text(item.get(text_key), maximum)
            if not text:
                continue
            start = _date(item.get(date_key))
            if not start:
                dates = [_date(stamp[:10]) for line in refs if (stamp := rows[line - 1][3])]
                start = min(filter(None, dates), default='')[:7]
            _put(db, chat, kind, f'{part}.{position}', {
                'text': text, 'start': start, 'end': '', 'evidence': list(dict.fromkeys(refs)),
                'uncertain': len(start) < 10 or item.get('不确定') is True,
            })


def _private_evidence(db, chat):
    lines = {int(line) for (evidence,) in db.execute('SELECT evidence FROM external_memory WHERE chat=? AND private=1', (chat,))
             for line in evidence.split('、') if line.isascii() and line.isdecimal()}
    for (payload,) in db.execute("SELECT payload FROM external_history_items WHERE chat=? AND kind='private'", (chat,)):
        lines.update(json.loads(payload))
    return lines


def _visible(db, chat, kind, private):
    items = []
    for key, payload, locked in db.execute('SELECT key,payload,locked FROM external_history_items '
                                          'WHERE chat=? AND kind=? AND deleted=0', (chat, kind)):
        item = json.loads(payload)
        if not private.intersection(item['evidence']):
            items.append(dict(item, id=key, locked=bool(locked)))
    return sorted(items, key=lambda item: (item['start'] or '9999', min(item['evidence'])))


def finish(db, chat):
    signals = _visible(db, chat, 'signal', _private_evidence(db, chat))
    stages = []
    for signal in signals:
        if stages and stages[-1]['text'] == signal['text']:
            continue
        stages.append(signal)
    db.execute("DELETE FROM external_history_items WHERE chat=? AND kind='stage' AND locked=0 AND deleted=0", (chat,))
    for index, stage in enumerate(stages):
        key = stage.pop('id')
        stage.pop('locked')
        stage['end'] = stages[index + 1]['start'] if index + 1 < len(stages) else ''
        _put(db, chat, 'stage', key, stage)


def public(db, chat):
    private = _private_evidence(db, chat)
    events, seen = [], set()
    for item in _visible(db, chat, 'event', private):
        identity = item['start'], item['text']
        if identity not in seen:
            events.append(item)
            seen.add(identity)
    stages = _visible(db, chat, 'stage', private)
    for index, stage in enumerate(stages):
        stage['current'] = index == len(stages) - 1
        if not stage['locked']:
            stage['end'] = '' if stage['current'] else stages[index + 1]['start']
    return {'events': events, 'timeline': stages}


def matching_events(db, member, query, kept=None):
    """`kept` (imported_transcript.profile_lines): an event is left out unless every line it rests on is kept."""
    matches = []
    for chat, title in db.execute("SELECT id,title FROM external_chats WHERE member=? AND state='done'", (member,)):
        private = _private_evidence(db, chat)
        for event in _visible(db, chat, 'event', private):
            if kept is not None and any((chat, line) not in kept for line in event['evidence']):
                continue
            score = purpose_score(query, event['text'])
            if score:
                matches.append((-score, event['start'] or '9999', chat, title, event['text'], event['evidence']))
    selected = sorted(matches)[:4]
    result = []
    for _, day, chat, title, text, refs in sorted(selected, key=lambda item: item[1]):
        marks = ','.join('?' for _ in refs)
        originals = db.execute(
            f'SELECT line,speaker,text FROM external_lines l WHERE chat=? AND line IN ({marks}) AND NOT EXISTS '
            f'(SELECT 1 FROM external_holdout h WHERE h.chat=l.chat AND h.line=l.line) ORDER BY line',
            (chat, *refs)).fetchall()
        result.append((day if day != '9999' else '', title, text,
                       [[line, speaker, original[:240]] for line, speaker, original in originals]))
    return result


def edit(db, chat, body):
    kind, key = body.get('category'), body.get('entry')
    if kind not in ('event', 'stage') or not isinstance(key, str) or len(key) > 40:
        raise ValueError('找不到这条档案。')
    items = _visible(db, chat, kind, _private_evidence(db, chat))
    prior = next((item for item in items if item['id'] == key), None)
    if prior is None:
        raise ValueError('找不到这条档案。')
    deleting = body.get('delete') is True
    if deleting and kind == 'event':
        db.executemany("UPDATE external_history_items SET locked=1,deleted=1 WHERE chat=? AND kind='event' AND key=?",
                       ((chat, item['id']) for item in items if (item['start'], item['text']) == (prior['start'], prior['text'])))
        return
    if not deleting:
        text = _text(body.get('value'), 100 if kind == 'event' else 40)
        start, end = body.get('start', ''), body.get('end', '') if kind == 'stage' else ''
        if not text or (start and not _date(start)) or (end and not _date(end)) or start and end and end < start:
            raise ValueError('请核对内容和日期。日期可填 YYYY-MM-DD 或 YYYY-MM。')
        prior.update(text=text, start=start or '', end=end or '', uncertain=body.get('uncertain') is True or len(start or '') < 10)
    prior.pop('id')
    prior.pop('locked')
    db.execute('UPDATE external_history_items SET payload=?,locked=1,deleted=? WHERE chat=? AND kind=? AND key=?',
               (json.dumps(prior, ensure_ascii=False), deleting, chat, kind, key))
