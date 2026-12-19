"""What the user does to her at home, and coming home (user 2026-11-14, the home route's fifth piece).

Touched (摸头、摸脸、牵手、抱起、从后面搂住), a knock at her door, a stare she sees: each wakes her once. Each is one wake
event in the home's ledger (route 'user'), so the first wakes her and what comes while that waking is on its way or under
way waits for it (homenet.dispatch_wakes: one outstanding at a time), then wakes her once with all of it. What came is
told the one way everything that piled up is told -- take_pending, as for what came while she was focused -- and what
the user did one thing after another is one line there, in order, ending with how it was left ("抱起，又放下").
Letting go only joins that line. Opening the home wakes each one in it once.
"""
import json
import uuid

# how it was left, after the last of them that leaves her some way
STATES = {'hand': '还牵着手', 'carry': '还被抱着，想下来可以做动作“下来”', 'back': '还被搂着', 'free': '已经松开了',
          'down': '已经被放下来了'}
GET_DOWN = '下来'  # her own way out of being held: dyn.html lets go (carried, she is set down) and plays it
HOME_AGAIN = '家打开了，你回到了家。'


SPEECH = '用户在家里对你说话'


def user_did(home, kind, target, did, perceivers=None, perceived=None, place=None, state=None):
    """kind: touched, released, stared or knock; did: what was done, after who did it ("摸了摸Claude的头"); state: how
    it leaves her (STATES). Kept for everyone who perceived it as anything else is (Home.happened); hers is a wake event.
    Not perceived (a stare from where she cannot see, a knock she did not hear): she does not know, nothing is kept.
    A touch wakes her even focused (user 11-14: being touched is not something to sleep through); a knock or a stare,
    like the user's words, wakes her focused only if she named the user, else it waits with the rest of what came
    meanwhile. -> whether she is woken."""
    perceivers = dict(perceivers or {})
    how, seen = perceivers.get(target), perceivers.get(target) == '看见'
    if kind in ('touched', 'released'):
        how = '感觉到'  # felt even from behind; who it was only if she saw
    home.happened(kind, 'user', home.label('user') + did, target=target, place=place, perceivers=perceivers,
                  perceived=perceived, apart=True)
    if how not in ('看见', '听见', '感觉到') or (kind == 'stared' and not seen):
        return False
    who = home.label('user') if seen else '有人'
    with home.lock:
        wakes = kind == 'touched' or (kind != 'released' and home._may_wake(target, 'user'))
        with home.ledger:
            home._wake_event(target, 'addressed', {'who': who, 'did': did, 'state': state, 'how': how}, who + did,
                             'user', 'did:' + uuid.uuid4().hex, auto_ready=wakes)
        if wakes:
            home.dispatch_wakes(target)
        return wakes


def arrive(arriving, page, came, members):
    """The coming home the new page will tell at its first poll (welcome). A reconnect or reload before that poll is no
    coming home of its own, but keeps the one not yet told (Codex's review 11-14: it was dropped, and nobody was woken);
    welcome pops it, and its key (open:<when>) keeps it to one waking each. -> {page: (opened, members)} or {}."""
    kept = (came, list(dict.fromkeys(members))) if came else next(iter(arriving.values()), None)
    return {page: kept} if kept else {}


def welcome(home, page):
    """The opened home's first poll (the yard has said where everyone is): each one in it is woken once, "I am home".
    A reconnect or a reload is not a coming home (Home._come_home) and wakes nobody. -> who was woken."""
    with home.lock:
        came, members = home.arriving.pop(page, (None, ()))
        if page != home.page:
            return []
        with home.ledger:
            for member in members:
                home._wake_event(member, 'home', {'opened': came}, HOME_AGAIN, 'home', f'open:{came}', space=home.enter_space)
        for member in members:
            home.dispatch_wakes(member)
        return list(members)


def reason(eligible):
    """Why she is woken, from (result, gen, epoch, route, source) rows: what the user did is told in full among what
    came (take_pending), so the reason only says who came -- a waking queued behind a round would otherwise name only
    the first of what piled up meanwhile."""
    lines = [(json.loads(r[4]).get('who') or '有人') + '来找你' if r[3] == 'user' else r[0] for r in eligible]
    return '\n'.join(dict.fromkeys(lines))


def merged(rows):
    """rows (at, how, text, did), in time order -> [at, how, text, times, dids]: one alike after another share a line;
    so does what the user did one thing after another (dids: what each was), told as one sentence."""
    out = []
    for at, how, text, did in rows:
        last = out[-1] if out else None
        if did and last and last[4] and last[4][0]['who'] == did['who']:
            last[4].append(did)
        elif not did and last and not last[4] and (last[1], last[2]) == (how, text):
            last[3] += 1
        else:
            out.append([at, how, text, 1, [did] if did else None])
    for line in out:
        if line[4]:
            done = line[4]
            state = next((d['state'] for d in reversed(done) if d.get('state')), None)
            line[2] = done[0]['who'] + '，又'.join(d['did'] for d in done) + (
                f'（最后：{STATES[state]}）' if state in STATES and (len(done) > 1 or state == 'carry') else '')
    return out
