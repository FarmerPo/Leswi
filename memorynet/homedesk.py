"""At her desk (user 2026-11-15, 在桌前干活, first stage).

Called by the work group, she drops what she is doing at home (stopped half-way, hers to take up again) and her body is
at the seat in her own room, at once -- the page seats her (yard_commands deskList: the seat her desk's spec gives, a
chair's only in a room without a desk) and lights her desk's screen, dark again once she is off this list (11-16). While she works nothing at home wakes her: the user's touch gets only what the body does by itself (the page),
and what came -- the user, the members, the yard's answers -- is told at her next waking, when that work is over. Then
her home net keeps one line of it, nothing else (what happened at work is the work net's, hers to look up). A closed home
moves nobody: she only finds the line.

Who is at her desk is kept in memory only (Home.desks): a run of Leswi that ends under a work round ends that round too.
The home's guards (homenet: no submission, no waking dispatched) read the same dict; homescene decides when.
"""
import time


def at(home, member):
    with home.lock:
        return member in home.desks


def listed(home):
    """For the open page: who is at her desk now, and since when (a page opened later still seats her there)."""
    with home.lock:
        return [{'member': m, 'since': round(d['since'], 3)} for m, d in home.desks.items()]


def go(home, member, now=None):
    """-> True when she was not at her desk yet. What was under way at home is asked to stop (the page confirms it, as
    for any change of mind, and that ending tells it); a wait or an alarm is dropped and told at her next waking."""
    now = time.time() if now is None else now
    with home.lock:
        if member in home.desks:
            return False
        opened = bool(home._setting('home_open'))
        home.desks[member] = {'since': now, 'shown': opened and bool(home.page)}
        if not opened:
            return True  # (closed: nothing is going on at home, nothing moves; a wait keeps its time for the opening)
        under = home.ledger.execute("SELECT intent_text,kind FROM suspensions WHERE member_id=? AND status='pending'",
                                    (member,)).fetchone()
        body = home._replace(member, 'cancelled')  # (a body under way: the page stops it and says so, waking nobody now)
        with home.ledger:
            home.ledger.execute('DELETE FROM replacements WHERE member=?', (member,))
        net = home.net(member)
        with net.lock:
            net.db.execute('UPDATE home_plan SET alarm=NULL,focus=NULL WHERE id=1')
            net.db.commit()
        if under and not body:
            home._tell(member, now, '回报', '工作群叫你去桌前干活，家里' + ('等着的' if under[1] == 'wait' else '手上的') +
                       '事停在了半路' + ('：' + under[0] if under[0] else '') + '。')
        return True


def back(home, member, now=None):
    """That work is over: the one line in her home net. -> the line, or None when she was not at her desk."""
    now = time.time() if now is None else now
    with home.lock:
        desk = home.desks.pop(member, None)
    if desk is None:
        return None
    line = f'我在桌前干了一阵工作群的活（{_clock(desk["since"], now)}到{_clock(now, desk["since"])}）'
    home.net(member).record('ai', line, member=member)
    return line


def _clock(at_, other):
    """A time of day as she would say it; with the date when the other end of the stretch is on another day."""
    here, there = time.localtime(at_), time.localtime(other)
    return (time.strftime('%H:%M', here) if here[:3] == there[:3] else
            f'{here.tm_mon}月{here.tm_mday}日 ' + time.strftime('%H:%M', here))
