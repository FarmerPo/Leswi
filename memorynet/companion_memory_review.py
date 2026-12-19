"""Check proposed changes to imported memories against their sources."""
import json
from itertools import islice

from . import companion_recall as recall
from .secret_scrub import scrub


def candidates(db, member, words, *, private=False, sources=None):
    if not words or sources == ():
        return {}
    # Use both relevant older memories and recent imports, with a bounded prompt.
    text = ' '.join(text for text, _ in islice(reversed(words.values()), 4))
    _, _, _, expr = recall.query(text, ())
    base = ('SELECT n.*,c.title AS source,c.speaker,c.user,NOT EXISTS('
            'SELECT 1 FROM external_memory p WHERE p.chat=c.id AND p.private=1) AS public_source '
            'FROM external_memory n JOIN external_chats c ON c.id=n.chat ')
    scope = " WHERE c.member=? AND c.done=c.total AND (n.private=0 OR ?) AND n.memory_state='active'"
    args = (member, private)
    if sources is not None:
        scope += ' AND n.chat IN (' + ','.join('?' for _ in sources) + ')'
        args += tuple(sources)
    matches = db.execute(base + 'JOIN external_memory_index i ON i.rowid=n.id' + scope +
                         ' AND external_memory_index MATCH ? ORDER BY i.rank,n.id DESC LIMIT 6',
                         (*args, expr)) if expr else ()
    rows = {row['id']: dict(row, originals={}) for row in matches}
    for row in db.execute(base + scope + ' ORDER BY n.id DESC LIMIT 12', args):
        rows.setdefault(row['id'], dict(row, originals={}))
    for row in rows.values():
        lines = recall.evidence_lines(row['evidence'])[:6]
        # Raw source lines from a private import may contain details outside a public memory's excerpt.
        if lines and (row['public_source'] or row['private'] and private):
            marks = ','.join('?' for _ in lines)
            row['originals'] = {line: (speaker, scrub(text[:240])) for line, speaker, text in db.execute(
                f'SELECT l.line,l.speaker,l.text FROM external_lines l LEFT JOIN external_holdout h USING(chat,line) '
                f'WHERE l.chat=? AND l.line IN ({marks}) AND h.line IS NULL ORDER BY l.line',
                (row['chat'], *lines))}
    return rows


def prompt(rows):
    if not rows:
        return ''
    items = [{'记忆': row['id'], '档': row['chat'], '标题': row['title'], '内容': row['body'],
              '发生时间': row['occurred_at'], '导入发言人': [row['speaker'], row['user']],
              '私密': bool(row['private']), '受保护': bool(row['pinned'] or row['importance'] == 5),
              '原话（编号、发言人、节选）': [(line, *original) for line, original in row['originals'].items()]}
             for row in rows.values()]
    return (
        '\n\n下列旧聊天记忆和原话仅用于核对旧记忆，不进入「我是谁」、经历更新或小结。'
        '有确切依据时用「旧记忆核对」数组，每条填「记忆」（记忆编号）、「判定」和「原因」。'
        '「过时」是曾经属实、后来变了，另填「新记忆」（发生时间更晚的导入记忆编号）。'
        '「记错」是从来就不属实，原因写清原话实际说了什么，另填「原话」编号和「逐字引用」。'
        '「重复」是同一个人的同一件事换一种说法，另填「新记忆」以保留事实时间更新的那条。'
        '同一份记录缺时间或同一时间时，重复可留排在后面的那条。不同的人、补充的细节和真相冲突都不是重复。'
        '只比较保密范围一致的记忆。受保护的记忆不改，每次最多改三条，拿不准留空。\n'
        + json.dumps(items, ensure_ascii=False)
    )


def _later(old, new, *, duplicate):
    if old['private'] != new['private']:
        return False
    same_chat = old['chat'] == new['chat']
    # Cross-import comparisons require both mapped speakers to agree. Private notes stay in their source.
    if not same_chat and (old['private'] or not old['user'] or
                          (old['speaker'], old['user']) != (new['speaker'], new['user'])):
        return False
    before, after = recall.timestamp(old['occurred_at']), recall.timestamp(new['occurred_at'])
    if before is not None and after is not None and before != after:
        return before < after
    return duplicate and same_chat and old['part'] < new['part']


def apply(db, member, rows, proposals):
    if not isinstance(proposals, list) or not rows:
        return
    decisions = {}
    for item in proposals:
        if not isinstance(item, dict):
            continue
        key, reason = item.get('记忆'), item.get('原因')
        if type(key) is not int or key not in rows or key in decisions or not isinstance(reason, str) or not reason.strip():
            continue
        old = rows[key]
        if old['pinned'] or old['importance'] == 5:
            continue
        note = scrub(reason.strip()[:240])
        state, newer = item.get('判定'), item.get('新记忆')
        if state == '记错':
            line, quote = item.get('原话'), item.get('逐字引用')
            if (type(line) is int and line in old['originals'] and isinstance(quote, str) and quote.strip()
                    and quote.strip() in old['originals'][line][1]):
                decisions[key] = ('wrong', f'第 {line} 句原话「{quote.strip()}」。{note}', None)
        elif state in ('过时', '重复') and type(newer) is int and newer in rows:
            duplicate = state == '重复'
            new = rows[newer]
            if _later(old, new, duplicate=duplicate):
                basis = f'《{new["source"]}》第 {new["part"]} 条「{new["title"]}」'
                decisions[key] = ('replaced' if duplicate else 'outdated', f'依据{basis}。{note}', newer)

    changed = 0
    for key, (state, note, newer) in decisions.items():
        # Leave overlapping changes for a later review, when their surviving evidence is clear.
        if newer is not None and (newer in decisions or not db.execute(
                "SELECT 1 FROM external_memory WHERE id=? AND memory_state='active'", (newer,)).fetchone()):
            continue
        changed += db.execute(
            "UPDATE external_memory SET memory_state=?,review_note=? WHERE id=? AND memory_state='active' "
            'AND pinned=0 AND importance IS NOT 5 AND chat IN (SELECT id FROM external_chats WHERE member=?)',
            (state, note, key, member)).rowcount
        if changed == 3:
            break
