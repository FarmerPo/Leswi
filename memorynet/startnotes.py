"""Start notes for long jobs: the rule every work round reads, and the list of notes not yet closed.

Long jobs drifted because each round restarted with attachment numbers but not what they showed (user 2026-12-08:
能知道每轮干的是什么、起点在哪、过程怎么样，不越跑越偏; 不变的放前面，会变的放后面). HOW stays the same every round;
the list changes only when a job opens or closes, so it sits before the round's memory."""
import os
import pathlib

FOLDER = '起点'
SHOWN = 12
CLOSED = ('状态：已收尾', '状态:已收尾')
HEADING = '[没收尾的长活]'
EMPTY = HEADING + ' 无。'
HOW = (
    '[长活起点] 要跨几轮的活（改图、多版返修、分步做的功能），第一位动手的人在项目里建 起点/活名.md，活名用用户的叫法：'
    '写用户最早的原话编号、认可过和否掉的（附基准原件入口），末尾「过程」每动一次加一行：日期、谁、改了什么、成品入口和版本'
    '（附件编号、存档号，或文件大小和修改时间，能让后来的人认出是不是同一份）。'
    '只读轮或本轮文件范围不含纸条时，这一行以「过程：」开头写进交接（接力单填进 <接力结果> 的 "过程"，写上纸条路径 起点/活名.md，'
    '软件会把它挂在清单里那张纸条后面，直到补进纸条），下一位能改纸条的人补上。'
    '交接和交审开头写「起点：起点/活名.md；成品：入口」。'
    '接手、话题绕回来、隔一阵再提到以前的活时，先读纸条（清单没列也看一眼 起点/ 文件夹），'
    '再找同一件活还没补进纸条的「过程：」行（清单里纸条后面挂的、交代、前一棒交出、本棒过程、工作记录），最新的一行为准；'
    '现在的成品和这一行的版本对得上，能改纸条就补进去再接着做；都对不上才先问用户，不在上面接着改。'
    '审核长活除了本轮改动，还要按纸条把最终成品和基准比一遍。缺证据时：交付方能补的写需修改，算一次返修；'
    '要用户补证或裁定的，写明缺哪份、不下结论，交回用户，补齐后请原验收人再审，不算返修。'
    '返修两次仍不过：接力单写需修改由软件停单，普通交审写明哪条没过交回用户。'
    '做完在标题下一行单独写「状态：已收尾」。')


def _closed(note):
    with note.open(encoding='utf-8', errors='replace') as f:
        return any(f.readline().strip() in CLOSED for _ in range(3))


def open_notes(project):
    """-> ('起点/…' notes in the project not closed by a status line in their first three lines, by name; how many more),
    or None when the project has no such folder."""
    folder = pathlib.Path(project or '') / FOLDER
    if not folder.is_dir():
        return None
    shown = []
    for note in sorted(folder.glob('*.md')):
        try:
            if _closed(note):
                continue
        except OSError:
            pass
        shown.append(f'{FOLDER}/{note.name}')
    return shown[:SHOWN], len(shown) - SHOWN


def _same(a, b):
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def _process_text(line):
    words = ' '.join(line.replace('\\', '/').split())
    if words[:2] in ('- ', '* ', '+ '):
        words = words[2:]
    return words.removeprefix('过程：').removeprefix('过程:').strip()


def pending(project, runs, notes, *, english=False):
    """-> {note: newest 过程 line a relay leg handed over for it, not yet in the note}. A leg whose files leave out the
    note can only hand the line over; once that delivery leaves the recent talk, this is where it is found again
    (Codex review 2026-12-08: the note still says A after the last leg delivered B)."""
    found = {}
    for run in runs or ():
        if not run.get('project') or not _same(run['project'], project):
            continue
        for step in run.get('steps', ()):
            line = (step.get('output') or {}).get('过程')
            if not isinstance(line, str) or step.get('status') != '完成':
                continue
            at = step.get('finished_at') or 0
            for note in notes:
                if note in line.replace('\\', '/') and at >= found.get(note, (-1, '', None))[0]:
                    found[note] = (at, line, step)
    out = {}
    for note, (_, line, step) in found.items():
        try:
            written = (pathlib.Path(project) / note).read_text(encoding='utf-8', errors='replace')
        except OSError:
            written = ''
        process = _process_text(line)
        if not any(_process_text(row) == process for row in written.splitlines()):
            pending_review = ' (review pending for this version)' if english else '（这一版还没验收通过）'
            out[note] = line + (pending_review if step.get('reviewer') and step.get('review') != '通过' else '')
    return out


def listing(project, runs=(), *, english=False):
    """Named order, so adding a 过程 line changes nothing here. Once the folder exists the list is sent even when
    empty: a continuous session dropping an unchanged section must still hear that the last job closed."""
    found = open_notes(project) if project else None
    if found is None:
        return ''
    notes, more = found
    if not notes:
        return '[Unfinished multi-round work] None.' if english else EMPTY
    later = pending(project, runs, notes, english=english)
    if english:
        shown = [n + (f' (latest unfiled progress: {later[n]})' if n in later else '') for n in notes]
        extra = f' See {FOLDER}/ for {more} more.' if more > 0 else ''
        return ('[Unfinished multi-round work] ' + ', '.join(shown) + '.' + extra
                + ' If the user brings up one of these tasks, read its note first.')
    shown = [n + (f'（还没补进纸条的最新过程：{later[n]}）' if n in later else '') for n in notes]
    return (HEADING + ' ' + '、'.join(shown) + (f'，另有 {more} 件见 {FOLDER}/ 文件夹' if more > 0 else '')
            + '。用户提到其中哪件，先读那张纸条再动。')
