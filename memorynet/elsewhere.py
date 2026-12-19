"""What she did last on the other side, home or work, in one line (user 2026-11-19: "家里的你跟工作上的你是同一个个体").
Only a pointer and one sentence, nothing carried over (11-10: home stays home, work stays work); she opens the rest
herself with the memory tools. It fades: gone once this side has FADE_CHAPTERS chapters begun since, or after FADE_SECONDS.
"""
import datetime
import re

from .chapters import UNWRITTEN, _when, as_mine, chapter_of_round, own_words, title, visible_rows
from .lanes import rounds_of

FADE_SECONDS = 86400
FADE_CHAPTERS = 2
CHARS = 80


def _ago(seconds):
    seconds = max(0, int(seconds))
    return ('刚才' if seconds < 60 else f'{seconds // 60} 分钟前' if seconds < 3600 else
            f'{seconds // 3600} 小时前' if seconds < 86400 else f'{seconds // 86400} 天前')


def _cut(text):
    return text[:CHARS] + ('……' if len(text) > CHARS else '')


def line(other, here, member, label, side, now=None, trace=None, *, english=False):
    """'家里最近（40 分钟前）：……' -- her newest own words in `other` (her home net, or the work net), as the chapter
    holding them says it, or the words themselves before it has a bookmark. '' when there are none, or it faded."""
    if other is None or here is None or not member:
        return ''
    with other.lock:
        rows = other.db.execute("SELECT id, speaker, member, session, created FROM originals WHERE speaker='ai' AND member=? "
                                'ORDER BY id DESC LIMIT 20', (member,)).fetchall()
    rows = visible_rows(other, rows, member)
    at = _when(rows[0]['created']) if rows else None
    if at is None:
        return ''
    last, at = rows[0]['id'], at.astimezone()
    seconds = ((now or datetime.datetime.now().astimezone()) - at).total_seconds()
    if seconds > FADE_SECONDS:
        return ''
    with here.lock:  # what this side has lived since: the newest chapters here, all begun after it
        begun = [_when(r[0]) for r in here.db.execute('SELECT o.created FROM chapters c JOIN originals o ON '
                                                      'o.id=c.first_round ORDER BY c.id DESC LIMIT ?', (FADE_CHAPTERS,))]
    if len(begun) >= FADE_CHAPTERS and all(b and b.astimezone() > at for b in begun):
        return ''
    chapter = chapter_of_round(other, rounds_of(other, [last])[last])
    if chapter and title(other, chapter) != UNWRITTEN:
        with other.lock:
            row = other.db.execute('SELECT title, outcome, line FROM chapters WHERE id=?', (chapter,)).fetchone()
        said = row['line'] or row['outcome'] or ''
        text = (f'Chapter {chapter} “{row["title"]}”' + (f': {_cut(said)}' if said else '') if english else
                f'第 {chapter} 章《{row["title"]}》' + (f'：{_cut(said)}' if said else ''))
        refs = {'chapters': [chapter]} if trace is not None else None
    else:  # the chapter going on has no bookmark yet: her last words there, verbatim
        plain = ' '.join(re.sub(r'[*#`]+', '', other.care_original_text(last) or '').split())
        if not plain:
            return ''
        text = f'I last said: “{_cut(plain)}”' if english else f'我最后说的：“{_cut(plain)}”'
        refs = {'originals': [last]} if trace is not None else None
    if english:
        ago = ('just now' if seconds < 60 else f'{int(seconds) // 60} min ago' if seconds < 3600
               else f'{int(seconds) // 3600} hr ago')
        result = f'{side} ({ago}): {text}'
    else:
        result = as_mine(f'{side}最近（{_ago(seconds)}）：{text}', own_words(other, member, label))
    if trace is not None:
        trace.update(refs)
    return result
