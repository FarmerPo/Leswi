"""Doing something together at home (user 2026-11-14, the home route's twelfth piece).

One way for everything done together; a photo is only one of them and has nothing of its own here.
  Inviting: a member (home_invite) or the user (the yard's talk box, ticked as an invitation) invites a few or everyone,
    saying what and where. Each one invited is told it, and woken by it as her own list of who may wake her says
    (Home._may_wake): the user and the inviting member are let in as anyone else would be.
  Each one decides (home_answer): coming, later, not coming, or leaving half-way. The software never answers for her;
    one who says nothing stays "not answered". Coming, her body goes where she chose (the invitation's place, or the
    inviter's side by default) as any walk does, finding its own spot without walking into anyone (yard_commands standFor).
  Two together (11-05's rule): she who starts goes first (home_do act 牵手 / 拥抱 ... with target the other one); once she
    stands there asking, the other is told and decides herself whether to take it (home_answer 接 / 不接); she may say no.
  Told as it is: each answer, each arrival, each "she did not get there" goes to the one who asked -- a member by a wake
    event on her own list, the user in the yard. Done is not "everyone came" but everyone having chosen.
Talk while together uses the yard's hearing, including walls across named places.
"""
import json
import math
import time
import uuid

ANSWERS = {'来': 'come', '晚点来': 'later', '不来': 'no', '走开': 'left'}
SAID = {'come': '来', 'later': '晚点来', 'no': '不来', 'left': '走开了', '': '还没回'}
PAIR_ANSWERS = {'接': 'yes', '不接': 'no'}
# The 11-05 motions for two that a member may start with another member: the library's name -> the yard's pair kind
# (dyn.html startInter), and how it reads to the one asked.
PAIRS = {'牵手': ('hand', '牵你的手'), '拥抱': ('hug', '抱抱你'), '亲吻': ('kiss', '亲你'),
         '后背抱': ('back', '从后面搂住你'), '公主抱': ('carry', '把你抱起来'), '抱腰转': ('spin', '抱着你转一圈')}
EVERYONE = ('大家', '所有人', 'all', 'everyone')
CLEAR_M, HEARD_M = 3, 8  # metres: the words themselves (user 11-07), a voice only
_TABLES = '''
CREATE TABLE IF NOT EXISTS together_invites(id TEXT PRIMARY KEY, by TEXT, what TEXT, place TEXT, at REAL);
CREATE TABLE IF NOT EXISTS together_answers(invite TEXT, member TEXT, answer TEXT NOT NULL DEFAULT '',
    arrived INTEGER NOT NULL DEFAULT 0, at REAL, PRIMARY KEY(invite, member));
CREATE TABLE IF NOT EXISTS together_pairs(id TEXT PRIMARY KEY, by TEXT, member TEXT, act TEXT, status TEXT);
'''


def _ensure(home):
    home.ledger.executescript(_TABLES)


def present(home, besides=''):
    """Who is in the home now (the open page's scene; else whoever has a body kept), apart from besides."""
    with home.lock:
        scene = home.scene if home.page else None
        members = ([p['member'] for p in scene['people']] if scene else
                   [r[0] for r in home.ledger.execute('SELECT member FROM home_bodies')])
    return [m for m in dict.fromkeys(members) if m and m != besides]


def hearers(home, member):
    """Use the yard's unobstructed listeners. Older pages only supplied place names."""
    with home.lock:
        scene = getattr(home, 'scene', None) if getattr(home, 'page', None) else None
    if not scene:
        return {}
    me = next((p for p in scene['people'] if p['member'] == member), None)
    if not me or not me.get('pos'):
        return {}
    heard = {}
    for p in scene['people']:
        if p['member'] == member or not p.get('pos'):
            continue
        if 'audible' in me and p['member'] not in me['audible']:
            continue
        if 'audible' not in me and p.get('where') != me.get('where'):
            continue
        gap = math.dist(me['pos'], p['pos'])
        if gap <= CLEAR_M:
            heard[p['member']] = '听清'
        elif gap <= HEARD_M:
            heard[p['member']] = '听见'
    return heard


def tell(home, member, by, text, key):
    """To the one who asked or was asked: a member gets a wake event, woken only if her own list lets `by` in (else it
    waits for her next waking); the user sees it in the yard (Home.on_told)."""
    if member == 'user':
        getattr(home, 'on_told', lambda text: None)(text)  # (set by the yard: web_yard)
        return False
    with home.lock:
        wakes = home._may_wake(member, by)
        with home.ledger:
            home._wake_event(member, 'addressed', {'who': by}, text, 'together', key, auto_ready=wakes)
        if wakes:
            home.dispatch_wakes(member)
        return wakes


def invite(home, by, members, what, place=''):
    """by (a member or 'user') invites members (ids, or one of EVERYONE: all who are home) to do what, where (''
    : by her side). -> (invited, not found). Each is told and woken as her own list says."""
    what, place = str(what or '').strip()[:200], str(place or '').strip()[:60]
    if not what:
        raise ValueError('邀请要写做什么（what）。')
    here = present(home, by)
    if isinstance(members, str):
        members = here if members.strip() in EVERYONE else [members]
    if not isinstance(members, list):
        raise ValueError('who 写成员编号的列表，或者写“大家”。')
    asked = [str(m).strip() for m in members if str(m).strip()]
    if any(m in EVERYONE for m in asked):
        asked = here
    invited = [m for m in dict.fromkeys(asked) if m in here]
    missing = [m for m in dict.fromkeys(asked) if m not in here and m != by]
    if not invited:
        raise ValueError('没有能邀请的人：' + ('、'.join(missing) + ' 不在家里。' if missing else '家里现在没有别人。'))
    name = home.label(by)
    where = place or name + '身边'
    with home.lock:
        _ensure(home)
        number, now = uuid.uuid4().hex, time.time()
        with home.ledger:
            home.ledger.execute('INSERT INTO together_invites VALUES(?,?,?,?,?)', (number, by, what, place, now))
            home.ledger.executemany('INSERT INTO together_answers(invite,member,at) VALUES(?,?,?)',
                                    [(number, m, now) for m in invited])
        others = '、'.join(home.label(m) for m in invited)
        for m in invited:
            tell(home, m, by, f'{name}邀请{others}一起：{what}；在{where}。来不来、什么时候来由你自己定，可以不来，'
                              f'也可以晚点来；回话用 home_answer，to 写 {by}。', 'invite:' + number + ':' + m)
    return invited, missing


def _latest(home, by, member):
    row = home.ledger.execute('SELECT i.id,i.what,i.place,a.answer FROM together_invites i JOIN together_answers a '
                              'ON a.invite=i.id WHERE i.by=? AND a.member=? ORDER BY i.at DESC LIMIT 1',
                              (by, member)).fetchone()
    return dict(zip(('id', 'what', 'place', 'answer'), row)) if row else None


def where_all(home, number):
    """Where everyone invited stands with it, in a few words."""
    rows = home.ledger.execute('SELECT member,answer,arrived FROM together_answers WHERE invite=? ORDER BY rowid',
                               (number,)).fetchall()
    parts = [home.label(m) + ('到了' if arrived and answer == 'come' else SAID[answer]) for m, answer, arrived in rows]
    open_ = [m for m, answer, _ in rows if not answer]
    return '；'.join(parts) + ('。都回过话了。' if not open_ else '。')


def answer(home, member, to, said, go=''):
    """Her answer to an invitation or to someone asking to do something with her. -> (what she is told, body steps or
    None, what it answers): the steps are what her body is to do -- the caller submits them as any home_do (expect
    first), so she is woken when it ends."""
    to, said, go = str(to or '').strip(), str(said or '').strip(), str(go or '').strip()[:60]
    with home.lock:
        _ensure(home)
        if said in PAIR_ANSWERS:
            row = home.ledger.execute("SELECT id,act FROM together_pairs WHERE by=? AND member=? AND status='asked' "
                                      'ORDER BY rowid DESC LIMIT 1', (to, member)).fetchone()
            if not row:
                raise ValueError(f'{home.label(to)}现在没有在你跟前等你回答。')
            return ('', [{'act': said, 'target': to}], row[0])
        if said not in ANSWERS:
            raise ValueError('answer 写 来、晚点来、不来、走开（回邀请），或 接、不接（回别人想和你一起做的动作）。')
        invitation = _latest(home, to, member)
        if not invitation:
            raise ValueError(f'{home.label(to)}没有邀请过你。')
        kind = ANSWERS[said]
        if kind == 'left' and invitation['answer'] != 'come':
            raise ValueError('你还没答应来，不用走开；不去就回 不来。')
        with home.ledger:
            home.ledger.execute('UPDATE together_answers SET answer=?,at=?,arrived=CASE WHEN ?=? THEN arrived ELSE 0 END '
                                'WHERE invite=? AND member=?', (kind, time.time(), kind, 'come', invitation['id'], member))
        # (Codex's review: said "no" on the way, her walk there still went on and was told as arrived) -- no longer coming,
        # the walk answering it stops; walking off somewhere else, that new walk takes its place as any home_do does
        stopped = kind != 'come' and _withdraw(home, member, invitation['id'], stop=not (kind == 'left' and go))
        name = home.label(member)
        tell(home, to, member, f'{name}回了你的邀请（{invitation["what"]}）：{said}。' + where_all(home, invitation['id']),
             f'answer:{invitation["id"]}:{member}:{uuid.uuid4().hex}')
        steps = None
        if kind == 'come':
            steps = [{'go': go or invitation['place'] or to}]
        elif kind == 'left' and go:
            steps = [{'go': go}]  # (leaving is not coming: its walk answers nothing, so no arrival is told for it)
        return (f'回了{home.label(to)}：{said}。' + ('走过去的路停下了。' if stopped else ''), steps,
                invitation['id'] if kind == 'come' else None)


def _withdraw(home, member, about, stop=True):
    """She no longer goes to `about`: her body string still answering it (queued or under way) is dropped, and -- stop --
    the page is asked to stop it. Anything else her body does is left alone. -> whether there was such a walk."""
    waiting = home.__dict__.get('_together_next', {})
    if waiting.get(member, (None,))[0] != about:
        return False
    _, expected = waiting.pop(member)
    queued = home.ledger.execute('SELECT steps FROM replacements WHERE member=?', (member,)).fetchone()
    if queued and queued[0] == expected:
        with home.ledger:
            home.ledger.execute('DELETE FROM replacements WHERE member=?', (member,))
        return True
    going = home.ledger.execute("SELECT steps FROM suspensions WHERE member_id=? AND status='pending' "
                                "AND kind='body_sequence' ORDER BY at DESC LIMIT 1", (member,)).fetchone()
    if not going or going[0] != expected:
        return False
    if stop:
        home._replace(member, 'cancelled')
        home.ledger.commit()
    return True


def expect(home, member, about, steps):
    """The body string she is about to hand over answers `about` (an invitation, or someone asking): it is known by its
    steps when one of them ends -- at once, or after her old body has stopped first (Home.submit_sequence replace).
    about None: forget it (the string was not taken)."""
    with home.lock:
        waiting = home.__dict__.setdefault('_together_next', {})
        waiting.pop(member, None)
        try:
            if about:  # (as Home keeps them, so the two can be compared)
                waiting[member] = (about, json.dumps(home._steps(steps), ensure_ascii=False))
        except ValueError:
            pass


def finished(home, member, plan_id, index, status, detail, quiet=False):
    """A step of hers ended (Home._finish_command; quiet: the home closed under it, nothing is told): what it means for
    those doing it with her -- she stands asking someone, she came, she answered."""
    if quiet or not plan_id:
        return
    with home.lock:
        _ensure(home)
        row = home.ledger.execute('SELECT steps FROM suspensions WHERE plan_id=?', (plan_id,)).fetchone()
        steps = json.loads(row[0]) if row else []
        step = steps[index] if 0 <= index < len(steps) else {}
        about, expected = home.__dict__.get('_together_next', {}).get(member, (None, None))
        if expected != json.dumps(steps, ensure_ascii=False) or index != len(steps) - 1:
            about = None
        else:
            home._together_next.pop(member, None)
        name = home.label(member)
        if step.get('act') in PAIRS and step.get('target') and status == 'done':
            # she stands there asking: the other one is told, and decides herself
            number = uuid.uuid4().hex
            with home.ledger:
                home.ledger.execute('INSERT INTO together_pairs VALUES(?,?,?,?,?)',
                                    (number, member, step['target'], step['act'], 'asked'))
            tell(home, step['target'], member, f'{name}走到你跟前，想{PAIRS[step["act"]][1]}。接不接由你自己定：'
                                               f'home_answer，to 写 {member}，answer 写 接 或 不接。', 'pair:' + number)
        if not about:
            return
        if step.get('act') in PAIR_ANSWERS:
            pair = home.ledger.execute('SELECT by,act FROM together_pairs WHERE id=?', (about,)).fetchone()
            done, yes = status == 'done', step['act'] == '接'
            with home.ledger:
                home.ledger.execute('UPDATE together_pairs SET status=? WHERE id=?',
                                    ('together' if done and yes else 'refused' if done else 'missed', about))
            verb = PAIRS[pair[1]][1].replace('你', '她')
            tell(home, pair[0], member, (f'{name}接了：你们在一起了（{pair[1]}）。' if done and yes else
                                         f'{name}没接（你想{verb}），摇了摇头。' if done else
                                         f'{name}回了“{step["act"]}”，但没成：{detail}'), 'paired:' + about)
        elif 'go' in step:
            invitation = home.ledger.execute('SELECT by,what FROM together_invites WHERE id=?', (about,)).fetchone()
            said = home.ledger.execute('SELECT answer FROM together_answers WHERE invite=? AND member=?',
                                       (about, member)).fetchone()
            if not invitation or not said or said[0] != 'come':  # (she has since said otherwise: that is what was told)
                return
            there = status == 'arrived'
            with home.ledger:
                home.ledger.execute("UPDATE together_answers SET arrived=? WHERE invite=? AND member=? AND answer='come'",
                                    (int(there), about, member))
            tell(home, invitation[0], member, (f'{name}到了（{invitation[1]}）。' if there else
                                               f'{name}答应了来（{invitation[1]}），但没走到：{detail}') +
                 where_all(home, about), f'arrive:{about}:{member}:{plan_id}')
