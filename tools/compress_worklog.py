"""Offline, one-time compaction of a work.db written before 12-08 (起点/工作记录瘦身.md, step 2).

Reads the source read-only in one snapshot, writes a new file, and checks every chapter before moving on: both files
are read page by page through worklog.open_chapter, as the author and as anyone else. The source is never modified;
replacing it is a separate, manual step with Leswi closed.

- A step whose private copy only differed from the public one by nulls is stored once, as the full event.
- Fragments keep only worklog.piece_event (what 0.1.278 also reads).
- DeepSeek's one-character steps of the same stream become one step with fragments. It takes the run's LAST id, so
  an old "接着翻：工C:X" with X inside the run still reaches the merged step (Codex 13:08).
- An old "接着翻：工C:X:o" counted o in a short line; on the joined line the same o can lie past text not read yet, and
  0.1.278 (which Leswi may fall back to) slices it as it is (Codex 16:31). Every such link 0.1.278 could have handed
  out is worked out by paging the old file as it pages; the step it starts in is not joined (the run is split around
  it), and skipping() refuses any joined step one would still skip text in.
- A step or run the check does not accept is written back exactly as it was.
"""
import argparse
from bisect import bisect_right
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memorynet import worklog
from memorynet.originals import OriginalStore
from memorynet.protect import data_protector

_PRIVATE_KEYS = worklog._PRIVATE_KEYS
_PRIVATE_TYPES = worklog._PRIVATE_TYPES
WORK_TABLES = ('work_chapters', 'work_steps', 'work_fragments')
OTHER = '\0他人'
CHECK_PAGE = 4 << 20
STEP = re.compile(r'步骤 (\d+)（([^，）]*)，([^）]*)）：')
HEADING = re.compile(r'\n步骤 (\d+)（[^，）\n]*，[^）\n]*）：')
LINK = re.compile(r'工(\d+)(?::(\d+)(?::(\d+))?)?')
ROWS_PER_PAGE = 40  # open_chapter's LIMIT, the same in every released version, as PAGE_SIZE is
MARK = ''


def released_public(value):
    """0.1.278's public_payload: drops nulls and every private key. Only used to prove a public copy was derived."""
    if isinstance(value, dict):
        kind = value.get('type')
        if (isinstance(kind, str) and (kind in _PRIVATE_TYPES or kind.startswith('response.reasoning'))
                or value.get('channel') == 'analysis'):
            return None
        return {k: cleaned for k, v in value.items() if k not in _PRIVATE_KEYS
                and (cleaned := released_public(v)) is not None}
    if isinstance(value, list):
        return [cleaned for v in value if (cleaned := released_public(v)) is not None]
    return value


def dumps(value):
    return json.dumps(value, ensure_ascii=False)


def loads(text):
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def derived(own, public_text):
    """own is plain text of an event; public_text was made from it by the released stripping, nothing more."""
    return own is not None and public_text is not None and released_public(own) == loads(public_text)


def single_copy(public, private):
    """A step whose private copy holds nothing private is stored once. Written the way the public copy was, so
    others read the old line with only the nulls added (an old character offset still lands on read text)."""
    if not private:
        return public, private
    own = loads(private)
    if isinstance(own, (dict, list)) and derived(own, public) and worklog.public_payload(own) == own:
        return dumps(own), ''
    return public, private


def piece(kind, public, private):
    """A fragment as the current Journal writes it; unchanged when it is not a recognisable text piece."""
    own = loads(private or public)
    found = worklog.text_delta(kind, own)
    if not found:
        return public, private
    own_piece = worklog.piece_event(own, *found[1:])
    shown_value = loads(public)
    shown = worklog.text_delta(kind, shown_value)
    public_piece = worklog.piece_event(shown_value, *shown[1:]) if shown and shown[0] == found[0] else None
    return dumps(public_piece), '' if own_piece == public_piece else dumps(own_piece)


def deepseek_piece(row):
    """-> (own value, stream key, path, text) when this old DeepSeek step is a mergeable text piece."""
    if row['kind'] != 'deepseek-stream' or row['image'] is not None:
        return None
    own = loads(row['private'] or row['public'])
    found = worklog.text_delta('deepseek-stream', own)
    if not found or worklog.carries_more('deepseek-stream', own) or not derived(own, row['public']):
        return None
    return own, *found


def compact_chapter(steps, fragments, linked=()):
    """-> [(id, created, kind, public, private, image, [(created, public, private)])] in id order.
    linked: steps an old link starts in the middle of; they stay steps of their own, so no such link falls in a run."""
    out, run = [], None
    for row in steps:
        frags = fragments.get(row['id'], ())
        found = None if row['id'] in linked else deepseek_piece(row)
        if found and run and run['key'] == found[1]:
            own, key, path, text = found
            shown = worklog.text_delta('deepseek-stream', loads(row['public']))
            public_piece = worklog.piece_event(loads(row['public']), *shown[1:]) if shown and shown[0] == key else None
            own_piece = worklog.piece_event(own, path, text)
            run['frags'].append((row['created'], dumps(public_piece), '' if own_piece == public_piece else dumps(own_piece)))
            run['frags'].extend((f['created'], *piece('deepseek-stream', f['public'], f['private'])) for f in frags)
            run['id'] = row['id']
            continue
        run = None
        if found:
            own, key, path, _ = found
            delta = own['choices'][0]['delta']
            for field in {'content', 'reasoning_content'} - {path[-1]}:
                delta.pop(field, None)  # As Journal.event: 0.1.278 only joins a delta with one text field.
            shown = worklog.public_payload(own)
            run = {'id': row['id'], 'key': key, 'created': row['created'], 'public': dumps(shown),
                   'private': '' if shown == own else dumps(own), 'frags': [], 'row': row}
            run['frags'].extend((f['created'], *piece('deepseek-stream', f['public'], f['private'])) for f in frags)
            out.append(run)
            continue
        out.append(single(row, frags))
    # A run that stayed one step (a linked step came next) keeps its line as a single step does: dropping the
    # null text field would take characters out from under an old offset.
    out = [single(s['row'], fragments.get(s['id'], ())) if 'row' in s and s['id'] == s['row']['id'] and not s['frags']
           else s for s in out]
    return [(s['id'], s['created'], s.get('kind', 'deepseek-stream'), s['public'], s['private'], s.get('image'),
             s['frags']) for s in out]


def single(row, frags):
    public, private = single_copy(row['public'], row['private'])
    return {'id': row['id'], 'created': row['created'], 'kind': row['kind'], 'public': public, 'private': private,
            'image': row['image'], 'frags': [(f['created'], *piece(row['kind'], f['public'], f['private'])) for f in frags]}


# ---- checking: what open_chapter shows each reader, step by step ----

class Space:
    """What worklog.open_chapter uses of a MemoryNet: a connection with the work.db attached as worklog."""

    def __init__(self, path, read_only=True):
        self.db = sqlite3.connect(':memory:', uri=True)
        self.db.row_factory = sqlite3.Row
        self.db.execute('ATTACH DATABASE ? AS worklog', (Path(path).as_uri() + ('?mode=ro' if read_only else ''),))
        self.lock = threading.RLock()


def shown(space, chapter, member):
    """Every line open_chapter shows this reader, paging from 工C:0 like a member would -> {step id: line}.
    Pages are CHECK_PAGE long: open_chapter renders a whole line for each page of it, and one line can be 50 MB."""
    page, worklog.PAGE_SIZE = worklog.PAGE_SIZE, CHECK_PAGE or worklog.PAGE_SIZE
    try:
        return _shown(space, chapter, member)
    finally:
        worklog.PAGE_SIZE = page


def _shown(space, chapter, member):
    parts, key, cut = [], f'工{chapter}:0', False
    while key:
        lines = worklog.open_chapter(space, member, key, str).split('\n')[1:]
        link = lines.pop() if lines and lines[-1].startswith(('本步还有内容，接着翻：', '后面还有步骤，接着翻：')) else ''
        parts.append(('' if cut or not parts else '\n') + '\n'.join(lines))
        key = link.rsplit('接着翻：', 1)[1].rstrip('。') if link else None
        cut = link.startswith('本步')
    # Cut at each step's own heading, in id order: a line may hold blank lines and anything else (12-08: splitting
    # at every newline lost them, and the old links worked out from those lengths were off).
    text, found = '\n' + ''.join(parts), []
    with space.lock:
        ids = {r[0] for r in space.db.execute('SELECT id FROM work_steps WHERE chapter=? ORDER BY id', (chapter,))}
    for match in HEADING.finditer(text):
        step = int(match[1])
        if step in ids and (not found or step > found[-1][0]):
            found.append((step, match.start() + 1))
    return {step: text[where:found[k + 1][1] - 1 if k + 1 < len(found) else len(text)]
            for k, (step, where) in enumerate(found)}


def kept_in(old, new):
    """old is new with characters taken out: a saved offset into the old line reads nothing new has moved past."""
    i = j = 0
    while i < len(old):
        if len(old) - i > len(new) - j:
            return False
        if old[i:i + 256] == new[j:j + 256]:
            i += 256
            j += 256
        else:
            i += old[i] == new[j]
            j += 1
    return True


def split(line):
    match = STEP.match(line)
    value, _, image = line[match.end():].partition('\n截图：')
    parsed = loads(value)
    return match[2], match[3], value if parsed is None else parsed, image


def plain(value):
    """Allowed to differ: nulls, and private keys left empty, are now kept in public copies."""
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items() if v is not None and not (k in _PRIVATE_KEYS and v == '')}
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


def deepseek_text(value):
    """-> (value without its text, text). The other, empty text field was dropped by the join (Journal.event)."""
    found = worklog.text_delta('deepseek-stream', value)
    if not found:
        return plain(value), ''
    delta = value['choices'][0]['delta']
    delta[found[1][-1]] = ''
    for field in ('content', 'reasoning_content'):
        if delta.get(field) == '':
            delta.pop(field)
    return plain(value), found[2]


def same_step(old, new):
    """Same id, time, kind and screenshot; content differs at most by plain(); old characters all kept in order."""
    (_, _, before, image), (_, _, after, image_now) = split(old), split(new)
    return (old[:STEP.match(old).end()] == new[:STEP.match(new).end()] and image == image_now
            and plain(before) == plain(after) and kept_in(old, new))


def joined_ok(members, step, old_views, new_views):
    """A run of old one-character DeepSeek steps now read as the one step `step`."""
    for n in members:
        own = old_views[0].get(n)
        if own is None or split(own)[1] != 'deepseek-stream':
            return False
        value = split(own)[2]
        found = worklog.text_delta('deepseek-stream', value)
        if not found or worklog.carries_more('deepseek-stream', value) or found[0] != worklog.text_delta(
                'deepseek-stream', split(old_views[0][members[0]])[2])[0]:
            return False  # e.g. two identical tool-argument steps must stay two
    for old, new in zip(old_views, new_views):
        line = new.get(step)
        lines = [old.get(n) for n in members]
        if line is None or None in lines:
            return False
        if split(line)[:2] != (split(lines[0])[0], 'deepseek-stream') or not line.startswith(f'步骤 {step}（'):
            return False
        pieces = [deepseek_text(split(x)[2]) for x in lines]
        joined = deepseek_text(split(line)[2])
        if any(p[0] != joined[0] for p in pieces) or ''.join(p[1] for p in pieces) != joined[1]:
            return False
    return True


def groups(old_ids, new_ids):
    """Every old step belongs to exactly one new step: itself, or the joined run ending at that id.
    -> {new id: old ids}; None holds old steps after the last new one."""
    out, i = {}, 0
    for step in new_ids:
        start = i
        while i < len(old_ids) and old_ids[i] <= step:
            i += 1
        out[step] = old_ids[start:i]
    if i < len(old_ids):
        out[None] = old_ids[i:]
    return out


def check(old_ids, new_ids, old_views, new_views):
    """views: (author, others), each {id: line} from shown(). -> new ids whose old steps do not read the same."""
    bad = []
    for step, members in groups(old_ids, new_ids).items():
        if step is None or not members or members[-1] != step:
            bad.append(step)
        elif len(members) == 1:
            if any((old.get(step) is None) != (new.get(step) is None)
                   or old.get(step) is not None and not same_step(old[step], new[step])
                   for old, new in zip(old_views, new_views)):
                bad.append(step)
        elif not joined_ok(members, step, old_views, new_views):
            bad.append(step)
    return bad


def views(space, chapter, member):
    return shown(space, chapter, member), shown(space, chapter, OTHER)


# ---- old links: what 0.1.278 handed out against the old file ----

def released_links(ids, lines, starts, ending):
    """Page the old file as open_chapter does (no restart anywhere since it was written) from every start
    (after, offset, first) -> {(X, o)}: each "接着翻：工C:X:o" it hands out. lines: {id: line} of one reader."""
    out, seen, todo, size = set(), set(), list(starts), worklog.PAGE_SIZE
    while todo:
        key = todo.pop()
        if key in seen:
            continue
        seen.add(key)
        after, offset, first = key
        remaining = size - (min(len(lines.get(ending, '')), size // 2) if first and ending else 0)
        last, cut = after, None
        start = bisect_right(ids, after)
        for step in ids[start:start + ROWS_PER_PAGE]:
            line = lines.get(step, '')
            if first and step == ending or not line:
                last = step
                continue
            if len(line) - offset > remaining:
                cut = (last, offset + remaining)
                break
            remaining -= len(line) - offset
            offset, last = 0, step
            if remaining <= 0:
                break
        if cut:
            out.add(cut)
            todo.append((*cut, False))
        elif ids and last < ids[-1]:
            todo.append((last, 0, False))
    return out


def saved_links(src, folder):
    """Saved cursors in work records, chat originals, and notes for the space."""
    out = {}

    def scan(rows):
        for row in rows:
            for text in row:
                for chapter, after, offset in LINK.findall(text or ''):
                    out.setdefault(int(chapter), set()).add((int(after or 0), int(offset) if offset else None))

    for table in ('work_steps', 'work_fragments'):
        scan(src.execute(f"SELECT public,private FROM worklog.{table} WHERE public GLOB '*工[0-9]*' "
                         "OR private GLOB '*工[0-9]*'"))
    originals = folder / 'originals'
    if originals.is_dir():
        store = OriginalStore(originals, data_protector())
        for number in store.numbers():
            scan((record['text'],) for record in json.loads(store.raw(number)))

    def notes(path, scope=None):
        if not path.is_file():
            return
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            columns = {row[1] for row in db.execute('PRAGMA table_info(self_notes)')}
            if not columns:
                return
            if scope is not None and 'space' in columns:
                scan(db.execute("SELECT title,body FROM self_notes WHERE space IN ('',?)", (scope,)))
            else:
                scan(db.execute("SELECT title,body FROM self_notes"))

    notes(folder / 'net.db')
    root = folder.parent.parent if folder.parent.name == 'spaces' else folder.parent if folder.name == 'container' else None
    if root is not None:
        notes(root / 'own-work.db', 'memory/' + folder.name)
        notepad = root / 'notepad' / 'notes.json'
        if notepad.is_file():
            scan((note['text'],) for note in json.loads(notepad.read_bytes()))
    return out


def text_at(line):
    """-> (where the stream text starts in this line, its length there) or None; (0, 0) when the line has no text."""
    match = STEP.match(line)
    value = loads(line[match.end():])
    found = worklog.text_delta('deepseek-stream', value)
    if not found:
        return 0, 0
    target = value
    for part in found[1][:-1]:
        target = target[part]
    target[found[1][-1]] = MARK
    marked, shown_text = dumps(value), dumps(found[2])[1:-1]
    at = marked.find(MARK)
    if marked.count(MARK) != 1 or marked[:at] + shown_text + marked[at + 1:] != line[match.end():]:
        return None
    return match.end() + at, len(shown_text)


def chapter_links(ids, old_views, ending, lookups, saved):
    """Per reader {old step id: [o]}: the offsets old links start that step's line at. The starts are every key a
    reader was given: 工C, 工C:0, each 详情 of a 翻记录 step and anything written down in the work file."""
    starts = {(0, 0, False), (0, 0, True), *((i - 1, 0, False) for i in lookups),
              *((x, o or 0, False) for x, o in saved)}
    out = []
    for lines in old_views:
        found = released_links(ids, lines, starts, ending) | {(x, o) for x, o in saved if o}
        shown_ids, targets = sorted(lines), {}
        for x, o in found:
            at = bisect_right(shown_ids, x)  # empty lines are passed over with the offset kept
            if at < len(shown_ids):
                targets.setdefault(shown_ids[at], []).append(o)
        out.append(targets)
    return out


def skipping(old_ids, new_ids, old_views, new_views, targets, bad=()):
    """Joined steps an old link would skip text in: 0.1.278 slices the joined line from o, where o was counted in
    one short line. targets: chapter_links(); bad: steps check() already refused."""
    out = []
    for step, members in groups(old_ids, new_ids).items():
        if step is None or step in bad or len(members) < 2 or not any(n in t for n in members for t in targets):
            continue
        for old, new, offsets in zip(old_views, new_views, targets):
            joined, before, unsafe = text_at(new[step]), 0, False
            for n in members:
                piece = text_at(old[n])
                if joined is None or piece is None:
                    unsafe = True
                    break
                for o in offsets.get(n, ()):
                    read = before + min(max(o - piece[0], 0), piece[1])  # text of the run read before o
                    unsafe |= read < joined[1] and o - joined[0] > read
                before += piece[1]
            if unsafe:
                out.append(step)
                break
    return out


def refused(old_ids, new_ids, old_views, new_space, chapter, member, targets):
    """-> (every new step to write back as it was, the joined ones among them refused only for old links)"""
    new_views = views(new_space, chapter, member)
    bad = check(old_ids, new_ids, old_views, new_views)
    for_links = skipping(old_ids, new_ids, old_views, new_views, targets, bad)
    return bad + for_links, for_links


# ---- writing ----

def write_steps(dst, chapter, rows):
    for step_id, created, kind, public, private, image, frags in rows:
        dst.execute('INSERT INTO work_steps(id,chapter,created,kind,public,private,image) VALUES(?,?,?,?,?,?,?)',
                    (step_id, chapter, created, kind, public, private, image))
        dst.executemany('INSERT INTO work_fragments(step,created,public,private) VALUES(?,?,?,?)',
                        [(step_id, *f) for f in frags])


def compress(source, output, only=None, bookmark_space=None):
    source, output = Path(source).resolve(), Path(output).resolve()
    if output.exists():
        raise ValueError('输出文件已存在，请换一个新路径。')
    if output.parent == source.parent:
        raise ValueError('输出文件不能和原库放在同一个目录。')
    old = Space(source)
    src = old.db
    with closing(src), closing(sqlite3.connect(output)) as dst:
        dst.execute('PRAGMA journal_mode=OFF')
        dst.execute('PRAGMA synchronous=OFF')
        src.execute('BEGIN')  # one snapshot, even while Leswi keeps writing to the source
        schema = src.execute("SELECT type,name,tbl_name,sql FROM worklog.sqlite_master WHERE sql IS NOT NULL").fetchall()
        for kind in ('table', 'index'):
            for row in schema:
                if row['type'] == kind:
                    dst.execute(row['sql'])
        for row in schema:  # executions and progress, copied as they are from the same snapshot
            if row['type'] == 'table' and row['name'] not in WORK_TABLES:
                rows = src.execute(f'SELECT * FROM worklog."{row["name"]}"').fetchall()
                if rows:
                    dst.executemany(f'INSERT INTO "{row["name"]}" VALUES({",".join("?" * len(rows[0]))})', rows)
        dst.commit()
        new = Space(output)  # reads what dst has committed
        chapters = src.execute('SELECT * FROM worklog.work_chapters ORDER BY id').fetchall()
        if only:
            chapters = [c for c in chapters if c['id'] in only]
        stats = {'chapters': 0, 'steps_in': 0, 'steps_out': 0, 'frags_in': 0, 'frags_out': 0, 'kept_as_was': 0,
                 'own_step_for_old_links': 0, 'kept_for_old_links': 0, 'mismatch': []}
        saved = saved_links(src, Path(bookmark_space).resolve() if bookmark_space else source.parent)
        started = time.time()
        for n, chapter in enumerate(chapters, 1):
            cid = chapter['id']
            steps = src.execute('SELECT * FROM worklog.work_steps WHERE chapter=? ORDER BY id', (cid,)).fetchall()
            fragments = {}
            for f in src.execute('SELECT f.* FROM worklog.work_fragments f JOIN worklog.work_steps s ON s.id=f.step '
                                 'WHERE s.chapter=? ORDER BY f.step,f.id', (cid,)):
                fragments.setdefault(f['step'], []).append(f)
            old_ids = [s['id'] for s in steps]
            old_views = views(old, cid, chapter['member'])
            ending = max((s['id'] for s in steps if s['kind'] == '结束'), default=None)
            targets = chapter_links(old_ids, old_views, ending, [s['id'] for s in steps if s['kind'] == '翻记录'],
                                    saved.get(cid, ()))
            linked = set().union(*targets)
            stats['own_step_for_old_links'] += sum(1 for s in steps if s['id'] in linked and deepseek_piece(s))
            compacted = compact_chapter(steps, fragments, linked)
            dst.execute('INSERT INTO work_chapters VALUES(?,?,?,?,?)', tuple(chapter))
            write_steps(dst, cid, compacted)
            dst.commit()
            new_ids = [c[0] for c in compacted]
            bad, for_links = refused(old_ids, new_ids, old_views, new, cid, chapter['member'], targets)
            if bad:
                # Not accepted: write those steps back exactly as they were, then read the chapter again.
                members, by_id, kept = groups(old_ids, new_ids), {s['id']: s for s in steps}, []
                for end in bad:
                    dst.execute('DELETE FROM work_fragments WHERE step=?', (end,))
                    dst.execute('DELETE FROM work_steps WHERE id=?', (end,))
                    kept += members[end]
                write_steps(dst, cid, [(i, by_id[i]['created'], by_id[i]['kind'], by_id[i]['public'], by_id[i]['private'],
                                        by_id[i]['image'], [(f['created'], f['public'], f['private'])
                                                            for f in fragments.get(i, ())]) for i in kept])
                dst.commit()
                stats['kept_as_was'] += len(kept)
                stats['kept_for_old_links'] += sum(len(members[end]) for end in for_links)
                new_ids = [r[0] for r in dst.execute('SELECT id FROM work_steps WHERE chapter=? ORDER BY id', (cid,))]
                bad = refused(old_ids, new_ids, old_views, new, cid, chapter['member'], targets)[0]
                if bad:
                    stats['mismatch'].append((cid, bad))
            out_steps, out_frags = dst.execute(
                'SELECT count(*),(SELECT count(*) FROM work_fragments f JOIN work_steps s ON s.id=f.step '
                'WHERE s.chapter=?) FROM work_steps WHERE chapter=?', (cid, cid)).fetchone()
            stats['chapters'] += 1
            stats['steps_in'] += len(steps)
            stats['steps_out'] += out_steps
            stats['frags_in'] += sum(map(len, fragments.values()))
            stats['frags_out'] += out_frags
            if n % 100 == 0:
                print(f'{n}/{len(chapters)} 章，{time.time() - started:.0f} 秒，原样保留 {stats["kept_as_was"]} 步，'
                      f'不一致 {len(stats["mismatch"])}', flush=True)
        new.db.close()
        for row in schema:
            if row['type'] == 'trigger':
                dst.execute(row['sql'])
        images = src.execute('SELECT count(image),coalesce(sum(length(image)),0) FROM worklog.work_steps').fetchone()
        stats['images'] = (tuple(images), dst.execute('SELECT count(image),coalesce(sum(length(image)),0) FROM work_steps').fetchone())
        stats['other_tables'] = {row['name']: (src.execute(f'SELECT count(*) FROM worklog."{row["name"]}"').fetchone()[0],
                                               dst.execute(f'SELECT count(*) FROM "{row["name"]}"').fetchone()[0])
                                 for row in schema if row['type'] == 'table' and row['name'] not in WORK_TABLES}
        dst.commit()
        src.rollback()
    dst = sqlite3.connect(output)
    with closing(dst):
        dst.execute('VACUUM')
        dst.execute('PRAGMA journal_mode=WAL')
    stats['size'] = (source.stat().st_size, output.stat().st_size)
    return stats


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='把旧 work.db 压成新文件，逐章核对，原库只读不动。')
    parser.add_argument('--source', required=True, help='原 work.db')
    parser.add_argument('--output', required=True, help='尚不存在的新文件，不能和原库同目录')
    parser.add_argument('--only', type=int, nargs='+', help='只压这几章（试跑用）')
    parser.add_argument('--bookmark-space', help='压缩的是单独复制出的工作库时，指定对应的空间目录以读取旧书签')
    result = compress(**vars(parser.parse_args()))
    print(json.dumps(result, ensure_ascii=False, indent=1))
    sys.exit(1 if result['mismatch'] else 0)
