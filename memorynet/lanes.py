"""Where a round begins and ends, lane by lane (side threads, 附栏: user decision 2026-11-19).

A round is one user message and everything said after it in the same lane, until that lane's next user message.
Lanes run side by side: while the user talks in one, members may still be answering in another, and those replies
stay in the round they answer. Every original keeps its lane (net.record); '' is the main lane, and every message
from before there were lanes is in it. A chapter belongs to the lane of its first round.
"""
import bisect
import json


def hidden(net):
    with net.lock:
        return {r[0] for r in net.db.execute('SELECT round FROM hidden_rounds')}


def lane_of(net, original):
    """The lane an original was said in ('' = the main one; also for no original: an answer to nothing is main)."""
    if not original:
        return ''
    with net.lock:
        row = net.db.execute('SELECT lane FROM originals WHERE id=?', (int(original),)).fetchone()
    return row[0] if row else ''


def where(lane, net=None, *, english=False):
    """Where a search hit was said, for the one reading it: nothing for the main lane, the side thread's name otherwise
    (the one the user gave it last, when net is given)."""
    if not lane:
        return ''
    name = titles(net).get(lane, lane) if net else lane
    return f' (in side thread “{name}”)' if english else f'（在附栏「{name}」聊的）'


NAME_CHARS = 20  # a side thread's name, as the window shows it on its tab


def clean(name):
    """A side thread's name as the user typed it: '' (or none) is the main lane; anything else is trimmed and kept."""
    name = ' '.join(str(name or '').split())
    if len(name) > NAME_CHARS:
        raise ValueError(f'附栏的名字最多 {NAME_CHARS} 个字。')
    return name


def all_lanes(net):
    """The side threads talked in so far, oldest first (the main lane is always there and not listed). One the user
    closed is left out until something new is said in it."""
    with net.lock:
        closed = _closed(net)
        rows = net.db.execute("SELECT lane, max(id) FROM originals WHERE lane!='' GROUP BY lane ORDER BY min(id)").fetchall()
        talked = [name for name, _ in rows]
        rows += [(name, 0) for name in _old_conversations(net) if name not in talked]  # opened, nothing said yet
    return [name for name, last in rows if name not in closed or last > closed[name]]


def _old_conversations(net):
    """{lane: name} of the 「新对话 N」 a work space opened from the sidebar's own button (12-09, removed the same day:
    user "大对话都有+号添加了子栏位了"). They are side threads like any other; the list is only read, never written."""
    return json.loads(net._meta('conversations') or '{}').get('items', {})


def _closed(net):
    """{side thread: the newest original when the user closed it}."""
    return json.loads(net._meta('closed_lanes') or '{}')


def close(net, name):
    """The user closes a side thread's tab (user 2026-11-19: "删除不删除任何记忆"): only the tab goes. Every original,
    chapter and light stays, search still finds them, and a new message in it (a reply, or the user opening a tab of
    that name again) brings the tab back with all of it."""
    name = clean(name)
    if not name:
        raise ValueError('主栏不能关。')
    with net.lock:
        last = net.db.execute('SELECT coalesce(max(id), 0) FROM originals WHERE lane=?', (name,)).fetchone()[0]
        closed = _closed(net)
        closed[name] = last
        net._set_meta('closed_lanes', json.dumps(closed, ensure_ascii=False))


def titles(net, occupied=()):
    """{side thread: the name the user renamed it to}. Originals keep the name a side thread was opened with (they are
    only ever added to), so a new name is shown over it, never written into them.
    occupied: names held outside the net by saved drafts or open window tabs (web.occupied_lane_names)."""
    own = _renamed(net)
    return {**_old_titles(net, own, occupied), **own}


def _renamed(net):
    return json.loads(net._meta('lane_titles') or '{}')


def _old_titles(net, own, occupied):
    """The names the old 「新对话 N」 not renamed since show. 0.1.280 let a side thread of the user's carry the same name
    (opened as 「新对话 1」, or renamed to it, or only typed a draft in): then the old one shows 「新对话 1（旧）」, so the
    two tabs look different and each opens by the name it shows, the user's one by its own (Codex review 2026-12-09)."""
    old = {lane: title for lane, title in _old_conversations(net).items() if lane not in own}
    if not old:
        return {}
    with net.lock:
        taken = {lane for (lane,) in net.db.execute("SELECT DISTINCT lane FROM originals WHERE lane!=''")}
    taken |= set(_closed(net)) | set(own.values()) | set(occupied)
    taken -= set(old)
    out = {}
    for lane, title in old.items():
        shown, n = title, 1
        while shown in taken:
            n += 1
            shown = f'{title}（旧）' if n == 2 else f'{title}（旧 {n - 1}）'
        out[lane] = shown
        taken.add(shown)
    return out


def rename(net, name, title, occupied=()):
    """Refuse names held by other tabs, so typing a name still opens one tab; the tab's first name drops the rename."""
    name, title = clean(name), clean(title)
    if not name:
        raise ValueError('主栏不能改名，可以改空间的名字。')
    if not title:
        raise ValueError('名字不能是空的。')
    with net.lock:
        shown = titles(net, occupied)
        taken = {lane for (lane,) in net.db.execute("SELECT DISTINCT lane FROM originals WHERE lane!=''")}
        taken |= set(shown.values()) | set(shown) | set(occupied)
        if title != shown.get(name, name) and title != name and title in taken:
            raise ValueError(f'已经有叫「{title}」的附栏了，换一个名字。')
        own = _renamed(net)  # only the user's own renames are kept: an old 「新对话 N」's name stays read from its list
        if title in (name, _old_conversations(net).get(name)):
            own.pop(name, None)
        else:
            own[name] = title
        net._set_meta('lane_titles', json.dumps(own, ensure_ascii=False))


def tab(net, action, body, occupied=()):
    """The window closes or renames a tab: what it shows afterwards."""
    lane = clean(body.get('lane'))
    with net.lock:
        if action == 'close_lane':
            close(net, lane)
            return {'ok': True, 'lanes': all_lanes(net)}
        rename(net, lane, body.get('title'), occupied)
        return {'ok': True, 'lane_titles': titles(net, occupied)}


def card(net, data):
    """The tab that owns a card, including cards saved before they carried a lane."""
    return data if 'lane' in data else dict(data, lane=lane_of(net, data.get('user_id')))


def tag(chat, kind, data):
    """For the window: the side thread an event belongs in, so it shows under that tab (a reply by its original; words
    still being written by where she answers)."""
    if kind in ('user', 'reply') and data.get('id') and 'lane' not in data:
        data['lane'] = lane_of(chat.net, data['id'])
    elif kind == 'partial' and data.get('member') and 'lane' not in data:
        data['lane'] = entry_lane(chat.net, chat._task_entry(data['member']))
    elif kind in ('skill_request', 'build_request', 'switch_request') and 'lane' not in data:
        data['lane'] = lane_of(chat.net, data.get('user_id'))


def entry_lane(net, entry):
    """The lane a busy member answers in: her entry's own when it names one (a call carries the lane it was written in),
    else that of the user's message she is on. No entry, or a message from before lanes: the main one."""
    entry = entry or {}
    return entry['lane'] if entry.get('lane') is not None else lane_of(net, entry.get('since') or 0)


def run_lane(net, run):
    """The lane a recorded run (progress row) answered in: its own when it kept one (a call), else its message's."""
    if not run:
        return ''
    meta = json.loads(run['metadata'] or '{}')
    return meta['lane'] if meta.get('lane') is not None else lane_of(net, run['user_id'])


def user_spoke(net, after, lane):
    """Whether the user has said anything in this lane since an original: what she said in another is not about it."""
    with net.lock:
        return net.db.execute("SELECT 1 FROM originals WHERE id>? AND speaker='user' AND lane=? LIMIT 1",
                              (int(after), lane or '')).fetchone() is not None


def last_answers(net, lane=''):
    """The members' answers to the user's newest message in a lane (for "总结一下"): (id, member) rows."""
    with net.lock:
        last = net.db.execute("SELECT max(id) FROM originals WHERE speaker='user' AND lane=?", (lane or '',)).fetchone()[0]
        return net.db.execute("SELECT id, member FROM originals WHERE speaker='ai' AND lane=? AND id>? AND session NOT IN "
                              "('catchup', 'joint')", (lane or '', last)).fetchall() if last else []


def round_of(net, original):
    """The round an original belongs to: the latest user message at or before it in its lane (0: before any)."""
    with net.lock:
        row = net.db.execute("SELECT max(id) FROM originals WHERE speaker='user' AND lane=? AND id<=?",
                             (lane_of(net, original), int(original))).fetchone()
    return row[0] or 0


def rounds_of(net, ids):
    """The round of each of these originals ({id: round}), in one pass per lane."""
    ids = list(ids)
    if not ids:
        return {}
    low, high = min(ids), max(ids)
    with net.lock:
        lanes = dict(net.db.execute('SELECT id, lane FROM originals WHERE id>=? AND id<=?', (low, high)))
        users = {lane: [r[0] for r in net.db.execute(  # the lane's user messages from the round `low` is in
            "SELECT id FROM originals WHERE speaker='user' AND lane=? AND id<=? AND id>=coalesce((SELECT max(id) "
            "FROM originals WHERE speaker='user' AND lane=? AND id<=?), 0) ORDER BY id", (lane, high, lane, low))]
            for lane in set(lanes.values())}
    out = {}
    for i in ids:
        mine = users.get(lanes.get(i, ''), [])
        at = bisect.bisect_right(mine, i)
        out[i] = mine[at - 1] if at else 0
    return out


def round_originals(net, rnd):
    """Ids of a round's originals, in order: its user message and everything said in its lane until the next one."""
    return span_originals(net, rnd, rnd)


def _end(net, last_round, lane):
    """The first original after a round (the lane's next user message), or past the newest: a plain range for the index."""
    nxt = net.db.execute("SELECT min(id) FROM originals WHERE speaker='user' AND lane=? AND id>?", (lane, last_round)).fetchone()[0]
    return nxt if nxt is not None else (net.db.execute('SELECT coalesce(max(id), 0) FROM originals').fetchone()[0] + 1)


def span_originals(net, first_round, last_round):
    """The originals from one round to the end of another, in their lane (a chapter's rounds are all in one lane)."""
    with net.lock:
        lane = lane_of(net, first_round)
        return net.db.execute('SELECT id, speaker, member, session FROM originals WHERE lane=? AND id>=? AND id<? ORDER BY id',
                              (lane, first_round, _end(net, last_round, lane))).fetchall()


def recent_rounds(net, count, lane=''):
    """A lane's newest user messages, newest first."""
    with net.lock:
        return [r[0] for r in net.db.execute("SELECT id FROM originals WHERE speaker='user' AND lane=? ORDER BY id DESC LIMIT ?",
                                             (lane or '', count))]


def previous_user(net, user_id):
    """The user's message before this one in its lane (a vague line leans on it), or None."""
    if user_id is None:
        return None
    with net.lock:
        row = net.db.execute("SELECT max(id) FROM originals WHERE speaker='user' AND id<? AND lane=(SELECT lane FROM originals "
                             'WHERE id=?)', (int(user_id), int(user_id))).fetchone()
    return row[0] if row else None


def lane_of_chapter(net, chapter):
    """The lane a chapter was talked in: that of its first round."""
    with net.lock:
        row = net.db.execute('SELECT o.lane FROM chapters c JOIN originals o ON o.id=c.first_round WHERE c.id=?', (chapter,)).fetchone()
    return row[0] if row else ''


# ----- what each lane has lit (chapters.context): the main lane keeps chapter_light, a side thread lane_light --------
def light(net, chapters, used=False, lane='', turn=None):
    """Lit by this turn's message (or opened by a member: used). Kept, never deleted; order by seq.
    lane: the side thread it was lit in; what one lane has in use is not another's. turn: the one her memories are
    made for (chapters.memory): another lane's message starting a turn meanwhile must not make it look old.
    chapters come best first; the best is lit last, so lit_chapters (newest first) keeps that order (found 11-22: the
    reverse dropped the best keyword match past NEW_SLOTS)."""
    turn = net.turn if turn is None else turn
    with net.lock:
        for chapter in reversed(dict.fromkeys(chapters)):
            seq = int(net._meta('chapter_seq') or 0) + 1
            net._set_meta('chapter_seq', str(seq))
            update = ' DO UPDATE SET lit_turn=excluded.lit_turn, seq=excluded.seq' + (', used_turn=excluded.used_turn' if used else '')
            if lane:
                net.db.execute('INSERT INTO lane_light(lane, chapter, lit_turn, used_turn, seq) VALUES(?,?,?,?,?) '
                               'ON CONFLICT(lane, chapter)' + update, (lane, chapter, turn, turn if used else -1, seq))
            else:
                net.db.execute('INSERT INTO chapter_light(chapter, lit_turn, used_turn, seq) VALUES(?,?,?,?) '
                               'ON CONFLICT(chapter)' + update, (chapter, turn, turn if used else -1, seq))


def lit_chapters(net, lane=''):
    """What a lane has lit, newest first (rows: chapter, lit_turn, used_turn). Call with net.lock held."""
    if lane:
        return net.db.execute('SELECT chapter, lit_turn, used_turn FROM lane_light WHERE lane=? ORDER BY seq DESC', (lane,)).fetchall()
    return net.db.execute('SELECT chapter, lit_turn, used_turn FROM chapter_light ORDER BY seq DESC').fetchall()


def finished_rounds(net):
    """User messages that are not the newest one in their lane: their replies are in, so they can be placed."""
    with net.lock:
        return [r[0] for r in net.db.execute(
            "SELECT o.id FROM originals o WHERE o.speaker='user' "
            "AND EXISTS (SELECT 1 FROM originals n WHERE n.speaker='user' AND n.lane=o.lane AND n.id>o.id) "
            'AND NOT EXISTS (SELECT 1 FROM chapter_rounds c WHERE c.round=o.id) '
            'AND NOT EXISTS (SELECT 1 FROM hidden_rounds h WHERE h.round=o.id) ORDER BY o.id')]
