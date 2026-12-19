"""A new side thread starts from where the main one was (user 2026-12-14, #11002/#11007/#11009).

The moment a side thread's first original is stored, it takes the main lane's last chapters (their bookmarks as they
read then) and the words a bookmark had not taken yet, once: the main lane moving on, or rewriting a bookmark in the
same chapter, does not move a side thread already at work, and its prompt stays the same. A side thread from before
this has no such record and borrows nothing (nothing taken after the fact). Its own chapters, and what it lit itself,
come first for the four slots and the length; what is left goes to the borrowed ones, and with all four slots its own
it borrows nothing. Nothing is summed up: chapters are shown as their bookmark lines, words as short verbatim
excerpts, both checked again each time (a chapter merged away, a round hidden, private thinking: left out).
"""
import bisect
import json

from . import prompt_locale as en
from .lanes import hidden

INTRO = '主栏当时在聊的（开这个附栏时记下的，只作背景，以附栏自己的为准）：'
INTRO_EN = "What the main thread was on when this side thread began (background only; this thread's own come first):"
SAID_INTRO = '开这个附栏前，主栏刚说、还没写成章节的（原话节选，只作参考）：'
SAID_INTRO_EN = 'Said in the main thread just before this side thread began, not yet in a chapter (excerpts, for reference only):'
SAID_ROWS = 6
SAID_CHARS = 160  # each one, cut with "……"
SAID_TOTAL = 700


def _key(lane):
    return 'lane_background:' + lane


def begin(net, original, lane, slots, private, days, later):
    """For every original recorded (net.on_record, registered by chapters, whose days(net, chapter) and
    later(net, chapter) read a bookmark's days and the chapters that changed it): a side thread's first one takes
    the main lane's background."""
    if not lane:
        return
    with net.lock:
        if net._meta(_key(lane)) is not None or net.db.execute(
                'SELECT 1 FROM originals WHERE lane=? AND id<? LIMIT 1', (lane, original)).fetchone():
            return  # not new: taken already, or a side thread from before (nothing reliable to take now)
        net._set_meta(_key(lane), json.dumps(take(net, original, slots, private, days, later), ensure_ascii=False))


def take(net, at, slots, private, days, later):
    """{'at', 'chapters', 'said'}: the main lane before original `at`. A chapter is kept as its bookmark read then
    (days, title, line, later chapters that changed it) with its rounds, so a round hidden since can take it out."""
    with net.lock:
        rows = net.db.execute("SELECT c.id, c.title, c.outcome, c.line FROM chapters c JOIN originals o ON o.id=c.first_round "
                              "WHERE c.title!='' AND o.lane='' AND c.first_round<? ORDER BY c.id DESC LIMIT ?",
                              (at, slots)).fetchall()[::-1]
        books = [{'id': r['id'], 'title': r['title'], 'said': r['line'] or r['outcome'], 'days': days(net, r['id']),
                  'later': later(net, r['id']), 'rounds': [x[0] for x in net.db.execute(
                      'SELECT round FROM chapter_rounds WHERE chapter=? ORDER BY round', (r['id'],))]} for r in rows]
        start = min((b['rounds'][0] for b in books if b['rounds']), default=0)
        return {'at': at, 'chapters': books, 'said': unwritten(net, start, at, private)}


def unwritten(net, start, at, private):
    """The main lane's last originals in [start, at) no bookmark took yet: a chapter's bookmark took its first `written`
    rounds, and of those only what was there when the first round it did not take began (a reply that came late, after
    the chapter was opened again, is not in it). A chapter without a bookmark took nothing."""
    took = {}  # round -> the originals before this one are in a bookmark
    for chapter, written in net.db.execute("SELECT c.id, c.written FROM chapters c JOIN originals o ON o.id=c.first_round "
                                           "WHERE c.title!='' AND o.lane='' AND c.last_round>=?", (start,)).fetchall():
        rounds = [r[0] for r in net.db.execute('SELECT round FROM chapter_rounds WHERE chapter=? ORDER BY round', (chapter,))]
        until = rounds[written] if written < len(rounds) else at
        took.update((r, until) for r in rounds[:written])
    starts = [r[0] for r in net.db.execute("SELECT id FROM originals WHERE lane='' AND speaker='user' AND id>=? AND id<? "
                                           'ORDER BY id', (start, at))]
    said = []
    for original, in net.db.execute("SELECT id FROM originals WHERE lane='' AND id>=? AND id<? "
                                    "AND session NOT IN (?, 'catchup') ORDER BY id", (start, at, private)):
        at_round = bisect.bisect_right(starts, original) - 1
        if at_round < 0 or original >= took.get(starts[at_round], 0):
            said.append(original)
    return said[-SAID_ROWS:]


def snapshot(net, lane):
    return json.loads(net._meta(_key(lane)) or 'null') if lane else None


def live_filter(net, lane, turn, keep):
    """Decide before allocating search slots, including retained hits and one-hop neighbours. The snapshot owns
    its numbers even when a chapter was dropped for space or all four slots have since gone to the side thread.
    Only an actual open (used_turn, never lit_turn) puts the live version in use, for the usual bounded window.
    Search and open tools themselves are independent of the automatic opening."""
    if not lane:
        return lambda chapter, used=-1: True
    saved = snapshot(net, lane)
    frozen = {book['id']: book['rounds'] for book in saved['chapters']} if saved else {}
    gone = hidden(net)

    def allowed(chapter, used=-1):
        if gone.intersection(frozen.get(chapter, ())):
            return False
        opened = used >= 0 and turn - used <= keep
        if chapter in frozen and not opened:
            return False
        with net.lock:
            if gone and net.db.execute('SELECT 1 FROM chapter_rounds r JOIN hidden_rounds h ON h.round=r.round '
                                       'WHERE r.chapter=? LIMIT 1', (chapter,)).fetchone():
                return False
            if saved and not opened and net.db.execute(
                    "SELECT 1 FROM chapters c JOIN originals o ON o.id=c.first_round WHERE c.id=? AND o.lane='' "
                    'AND c.last_round>=?', (chapter, saved['at'])).fetchone():
                return False
        return True

    return allowed


def original_filter(net, lane):
    """A semantic match and each of its neighbours must independently predate the fork if from the main lane."""
    saved = snapshot(net, lane)

    def allowed(original):
        if not saved or original < saved['at']:
            return True
        with net.lock:
            return bool(net.db.execute("SELECT 1 FROM originals WHERE id=? AND lane!=''", (original,)).fetchone())

    return allowed


def shown(net, lane, latest, taken, used, ceiling, slots, mine, visible, who, *, english=False, layout=None):
    """What a side thread shows of its beginning, after its own chapters (latest) and what it lit (taken) had their
    share of the length (used): ({chapter: line}, words, used, chapters that did not fit). mine(text) puts "我" for
    the reader; visible(rows), who(row) as the chapters module does for this reader."""
    if layout is not None:
        layout['borrowed_ids'] = []
    background = snapshot(net, lane) if len(latest) < slots else None
    if not background:
        return {}, '', used, 0
    books = [b for b in background['chapters'] if b['id'] not in latest][len(latest) - slots:]
    with net.lock:  # still a written chapter of the main lane, none of its rounds hidden since
        gone, alive = hidden(net), {r[0] for r in net.db.execute(
            "SELECT id FROM chapters WHERE title!='' AND id IN (" + ','.join('?' * len(books)) + ')', [b['id'] for b in books])}
    books = [b for b in books if b['id'] in alive and not gone.intersection(b['rounds']) and b['id'] not in taken]
    out, missed = {}, 0
    for book in reversed(books):  # when the length runs short the newest are kept
        text = en.chapter_line(book['id'], book['days'], book['title'], book['said'], book['later'], english=english)
        text = mine(text)
        if used + len(text) <= ceiling:
            out[book['id']] = text
            used += len(text) + 1
        else:
            missed += 1
    words = said(net, background['said'], ceiling - used, visible, who, english=english, layout=layout)
    return {b['id']: out[b['id']] for b in books if b['id'] in out}, words, used + (len(words) + 1 if words else 0), missed


def said(net, ids, room, visible, who, *, english=False, layout=None):
    """The main lane's last words before a side thread began, verbatim and cut short, as far as `room` allows."""
    if not ids or room <= 0:
        return ''
    with net.lock:
        rows = net.db.execute("SELECT id, speaker, member, session FROM originals WHERE lane='' AND id IN "
                              f"({','.join('?' * len(ids))}) ORDER BY id", list(ids)).fetchall()
    lines, included = [], []
    for row in visible(rows):
        text = ' '.join((net.care_original_text(row['id']) or '').split())
        if text:
            included.append(row['id'])
            lines.append(f'{who(row)}：' + text[:SAID_CHARS] + ('……' if len(text) > SAID_CHARS else ''))
    head = SAID_INTRO_EN if english else SAID_INTRO
    while lines and len(head) + sum(len(s) + 1 for s in lines) > min(room, SAID_TOTAL):
        lines.pop(0)  # the newest words matter most: the oldest go first
    if layout is not None and lines:
        layout['borrowed_ids'] = included[-len(lines):]
    return head + '\n' + '\n'.join(lines) if lines else ''
