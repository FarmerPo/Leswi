"""Observed execution history for the progress panel; never reads private reasoning."""
import base64
import contextvars
from copy import deepcopy
from functools import lru_cache
import json
import pathlib
import re
import time
import uuid

from . import task_clock
from .secret_scrub import scrub

CURRENT = contextvars.ContextVar('progress_execution', default=None)
# The user's words for the member running now, handed over before her next step (user 2026-11-13: as the official
# apps do; the running step is never cut). take() offers id, text and optional pictures. delivered(ids) confirms them.
INBOX = contextvars.ContextVar('progress_inbox', default=None)
# How the words reach her, the same for every shell that can take them mid-work.
INTERJECTION = '[用户插话，在你干活时发来] '
PHASES = ('了解情况', '动手改', '测试', '写汇报', '交审核')
# What a person reads, for any kind of task (code, a PDF, a drawing; user 2026-11-12). Records keep the five phases
# above, so older records read the same way.
STAGES = (('分析', ('了解情况',)), ('生成', ('动手改',)), ('检查', ('测试',)), ('交付', ('写汇报', '交审核')))
# Prose while working ("我先看看……") is a heartbeat, not a stage: only the recorded final reply is 写汇报.
TALK = '说明'
# A sign that she is thinking, taken only from the public record: what she thinks is never read or kept here.
THINK = '思考'
STOPPED = ('已停止', '失败', '中断待核实', '未执行', '正在停止')
CLAUDE_SAFETY_BLOCK = 'Claude 的安全检查拦截了工具调用。工具回执未给出具体规则。'


class ToolSafetyBlocked(RuntimeError):
    """An explicit connector safety decision; never replay the same execution."""

    def __init__(self):
        super().__init__(CLAUDE_SAFETY_BLOCK + ' 本轮已结束，软件不会重试。')


class WakeTurnInterrupted(RuntimeError):
    """An in-flight turn could not continue after sleep."""

    def __init__(self, reason):
        super().__init__('电脑唤醒后，' + reason)


def claude_safety_blocked(event):
    if not isinstance(event, dict) or event.get('type') != 'user':
        return False
    for _, _, data in actions('claude', event):
        if not (data.get('done') and data.get('is_error')):
            continue
        output = data.get('output')
        if isinstance(output, list):
            output = ' '.join(part['text'] for part in output if isinstance(part, dict) and isinstance(part.get('text'), str))
        if isinstance(output, str) and re.search(r'\bthis tool\b[\s\S]*\bsafety classifier\b', output[:256], re.I):
            return True
    return False


def round_notice_reporter(chat, member, stats, kind):
    entry = chat._task_entry(member) or {}
    lane, after = chat._task_lane(entry), entry.get('since')

    def report(problem):
        reported = stats.setdefault(kind, [])
        if problem in reported:
            return
        reported.append(problem)
        text = f'{chat.label(member)}：{problem}'
        try:
            chat.keep_notice(text, kind, member if kind == 'tool_blocked' else '', after=after, lane=lane)
            chat.on_event('notice', {'kind': kind, 'text': text, 'after': after, 'lane': lane, 'kept': True})
        except Exception:
            pass  # A display failure must not change the tool's decision.

    return report


def interjections(inbox, skip=(), gate=None):
    if gate is not None:
        getattr(inbox, 'base', inbox).gate = gate
    return [(item[0], item[1], item[2] if len(item) > 2 else ()) for item in inbox.take(skip=skip)]


def image_url(raw, kind):
    mime = 'image/png' if kind == 'png' else 'image/jpeg'
    return f'data:{mime};base64,' + base64.b64encode(raw).decode('ascii')


def schema(net):
    net.db.executescript('''
        CREATE TABLE IF NOT EXISTS worklog.executions(
            id TEXT PRIMARY KEY, member TEXT NOT NULL, project TEXT NOT NULL,
            user_id INTEGER, turn INTEGER, task TEXT NOT NULL, kind TEXT NOT NULL,
            started REAL NOT NULL, updated REAL NOT NULL, ended REAL,
            status TEXT NOT NULL DEFAULT '进行中', chapter INTEGER, reply_id INTEGER,
            parent TEXT, metadata TEXT NOT NULL DEFAULT '{}', stop_deadline REAL);
        CREATE INDEX IF NOT EXISTS worklog.execution_member ON executions(member, started);
        CREATE INDEX IF NOT EXISTS worklog.execution_reply ON executions(reply_id, started DESC);
        CREATE TABLE IF NOT EXISTS worklog.execution_events(
            id INTEGER PRIMARY KEY, execution TEXT NOT NULL, at REAL NOT NULL,
            phase TEXT NOT NULL, activity TEXT NOT NULL, data TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS worklog.execution_activity ON execution_events(execution, id);
        CREATE TABLE IF NOT EXISTS worklog.progress_inbox(
            id TEXT PRIMARY KEY, member TEXT NOT NULL, execution TEXT NOT NULL,
            project TEXT NOT NULL, text TEXT NOT NULL, created REAL NOT NULL,
            status TEXT NOT NULL DEFAULT '排队中', user_id INTEGER);
        CREATE TABLE IF NOT EXISTS worklog.progress_inbox_files(
            request TEXT NOT NULL, position INTEGER NOT NULL, upload TEXT NOT NULL,
            name TEXT NOT NULL, kind TEXT NOT NULL, data BLOB, PRIMARY KEY(request, position));
    ''')


def recover(net):
    # Opening a space never restarts a tool, a countdown, or a queued user message.
    with net.lock:
        net.db.execute("UPDATE executions SET status='中断待核实', ended=updated, stop_deadline=NULL "
                       "WHERE ended IS NULL")
        net.db.execute("UPDATE progress_inbox SET status='待确认' WHERE status IN ('排队中','已安排','重新送出')")


def dumps(value):
    return scrub(json.dumps(value, ensure_ascii=False, default=str))


def create(net, member, project, task, user_id=None, *, kind='chat', parent=None, metadata=None, started=None):
    eid, at = uuid.uuid4().hex, time.time() if started is None else started
    metadata = dict(metadata or {}, sleep_clock=task_clock.mark((), at))
    with net.lock:
        net.db.execute('INSERT INTO executions(id,member,project,user_id,turn,task,kind,started,updated,parent,metadata) '
                       'VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                       (eid, member, str(project or ''), user_id, net.turn, scrub(task), kind, at, at, parent,
                        dumps(metadata)))
    return eid


def get(net, eid):
    with net.lock:
        row = net.db.execute('SELECT * FROM executions WHERE id=?', (eid,)).fetchone()
    return dict(row) if row else None


def update(net, eid, **fields):
    allowed = {'chapter', 'reply_id', 'user_id', 'turn', 'kind', 'task', 'stop_deadline', 'status', 'ended', 'updated'}
    if not fields or not set(fields) <= allowed:
        raise ValueError('执行记录字段不正确。')
    with net.lock:
        net.db.execute('UPDATE executions SET ' + ','.join(k + '=?' for k in fields) + ' WHERE id=?',
                       (*fields.values(), eid))


def metadata(net, eid, **fields):
    with net.lock:
        row = get(net, eid)
        if row:
            data = json.loads(row['metadata'])
            data.update(fields)
            for key in ('call_started', 'queue_since'):
                if fields.get(key) is not None:
                    _mark_sleep(data, fields[key])
            net.db.execute('UPDATE executions SET metadata=? WHERE id=?', (dumps(data), eid))


def _close_wait(row, meta, at):
    since = row['started'] if row['status'] == '派出去' else meta.pop('queue_since', None)
    if since is not None:
        meta.setdefault('queues', []).append((since, at))
        meta['queue_seconds'] = meta.get('queue_seconds', 0) + task_clock.elapsed(since, at, meta.get('sleep_clock', ()))


def leave_queue(net, eid, *, waits=None):
    """One execution can wait for its turn and later for files. Keep its original dispatch time."""
    with net.lock:
        row = get(net, eid)
        if not row or row['ended'] is not None:
            return
        meta = json.loads(row['metadata'])
        at = time.time()
        _mark_sleep(meta, at)
        _close_wait(row, meta, at)
        if row['status'] == '派出去':
            meta['call_started'] = None
            update(net, eid, status='进行中', updated=at)
        if waits:
            meta['waits'] = waits
        net.db.execute('UPDATE executions SET metadata=? WHERE id=?', (dumps(meta), eid))


def _mark_sleep(meta, at):
    marks = meta.get('sleep_clock')
    if marks and (updated := task_clock.mark(marks, at)) is not marks:
        meta['sleep_clock'] = updated
        return True
    return False


def record(net, eid, phase, activity, data=None, at=None):
    at = time.time() if at is None else at
    activity, encoded = scrub(str(activity)), dumps(data or {})
    with net.lock:
        row = get(net, eid)
        if not row or row['ended'] is not None and phase != '交审核':
            return
        meta = json.loads(row['metadata'])
        clock_changed = _mark_sleep(meta, at)
        pulse = meta.get('pulse') or {}
        if phase in (TALK, THINK):
            kind = 'think' if phase == THINK else 'talk'
            line = _said((data or {}).get('text'))
            changed = dict(pulse, kind=kind, since=at) if pulse.get('kind') != kind else dict(pulse)
            if line:
                changed['said'] = line
            if clock_changed or changed != pulse:  # written once per change, not for every streamed fragment
                meta['pulse'] = changed
                net.db.execute('UPDATE executions SET metadata=? WHERE id=?', (dumps(meta), eid))
            update(net, eid, updated=at)
            return
        if pulse.get('kind'):  # a real action ends the thinking or talking that came before it
            meta['pulse'] = dict(pulse, kind=None)
            clock_changed = True
        if clock_changed:
            net.db.execute('UPDATE executions SET metadata=? WHERE id=?', (dumps(meta), eid))
        last =net.db.execute('SELECT phase,activity,data FROM execution_events WHERE execution=? ORDER BY id DESC LIMIT 1',
                              (eid,)).fetchone()
        # Streaming fragments are heartbeats, not thousands of new stage transitions.
        if not last or tuple(last) != (phase, activity, encoded):
            net.db.execute('INSERT INTO execution_events(execution,at,phase,activity,data) VALUES(?,?,?,?,?)',
                           (eid, at, phase, activity, encoded))
        update(net, eid, updated=at)
        if row['ended'] is not None:
            update(net, eid, ended=at)
        if phase == '动手改' and row['kind'] == 'chat':
            update(net, eid, kind='build')


def _said(text):
    """The last line she said out loud while working, short: what a person glances at, not the whole message."""
    lines = [re.sub(r'^[#>*\-\s]+|[*`_]+', '', l).strip() for l in str(text or '').splitlines()]
    lines = [l for l in lines if l]
    return _clip(lines[-1], 60) if lines else ''


def finish(net, eid, status):
    with net.lock:
        row = get(net, eid)
        if row and row['ended'] is None:
            at = time.time()
            meta = json.loads(row['metadata'])
            _mark_sleep(meta, at)
            _close_wait(row, meta, at)
            net.db.execute('UPDATE executions SET status=?, ended=?, stop_deadline=NULL, metadata=? WHERE id=?',
                           (status, at, dumps(meta), eid))


def unwrap_command(command):
    command = str(command).strip()
    wrapper = re.fullmatch(
        r'''(?:["'][^"'\r\n]*[\\/]powershell\.exe["']|(?:[^\s"']*[\\/])?powershell(?:\.exe)?)\s+-Command\s+(["'])(.*)\1''',
        command, re.I)
    if wrapper:
        inner = wrapper[2].strip()
        # Codex records the argv escaped: "C:\\WINDOWS\\...powershell.exe" -Command "rg \"a\" C:\\x".
        if '\\\\' in command[:wrapper.start(2)]:
            inner = inner.replace('\\\\', '\\')
        if wrapper[1] == '"':
            inner = inner.replace('\\"', '"')
        command = inner
    return re.sub(r'^&\s+', '', command)


READS = {'get-content', 'gc', 'cat', 'type', 'head', 'tail'}
FINDS = {'get-childitem', 'gci', 'ls', 'dir', 'test-path', 'get-item', 'resolve-path', 'get-location', 'pwd'}
SEARCHES = {'select-string', 'sls', 'rg', 'grep', 'findstr'}
WRITES = {'set-content', 'add-content', 'out-file', 'remove-item', 'move-item', 'copy-item', 'new-item'}
# Pipeline tails that only shape what a read printed.
SHAPES = {'select-object', 'sort-object', 'measure-object', 'select-string', 'format-table', 'format-list', 'out-string',
          'group-object', 'sls', 'head', 'tail'}
NEUTRAL = {'cd', 'set-location', 'sl', 'push-location', 'pushd', 'pop-location', 'popd', 'join-path', 'split-path',
           'write-host', 'write-output', 'echo', 'get-date', 'start-sleep'}
VALUE_FLAGS = {'-encoding', '-totalcount', '-tail', '-head', '-first', '-skip', '-last', '-context', '-readcount',
               '-g', '--glob', '-t', '--type', '-c', '-a', '-b', '-m', '--max-count', '-e', '-depth', '-exclude'}


def _split(text, marks):
    """Split outside quotes; marks is a set of single characters and/or '&&' / '||'."""
    parts, start, quote, i = [], 0, None, 0
    while i < len(text):
        c = text[i]
        if quote:
            quote = None if c == quote else quote
        elif c in '"\'':
            quote = c
        else:
            two = text[i:i + 2]
            if two in ('&&', '||') and two in marks:
                parts.append(text[start:i]); i += 2; start = i; continue
            if c in marks and two not in ('&&', '||'):
                parts.append(text[start:i]); start = i + 1
        i += 1
    parts.append(text[start:])
    return [p.strip() for p in parts if p.strip()]


def _tokens(segment, names):
    out = []
    for raw in re.findall(r'"[^"]*"|\'[^\']*\'|\S+', segment):
        token = raw[1:-1] if len(raw) > 1 and raw[0] == raw[-1] and raw[0] in '"\'' else raw
        out.append(re.sub(r'\$(\w+)', lambda m: names.get(m[1], m[0]), token))
    return out


def _name(path):
    return re.split(r'[\\/]', path.rstrip('\\/'))[-1] or path


def _pathlike(token):
    return not token.startswith('-') and not re.fullmatch(r'\d+|utf-?8\w*', token, re.I) and bool(re.search(r'[./\\*]', token))


def _parts(command):
    """(kind, items) per statement of a shell command; kind is test/read/find/search/write/run/set/other.
    set: a variable given a plain value, or a variable printed ("$out | Select-Object -Last 5"); it does nothing."""
    names, parts = {}, []
    for statement in _split(unwrap_command(command), {';', '\n', '\r', '&&', '||'}):
        assign = re.fullmatch(r'\$([\w:]+)\s*=\s*(.*)', statement, re.S)
        if assign:
            value = assign[2].strip()
            quoted = re.fullmatch(r'(["\'])(.*)\1', value, re.S)
            if quoted and ':' not in assign[1]:
                names[assign[1]] = quoted[2]
            if not value or quoted or re.fullmatch(r'\$[\w:]+|-?\d+(?:\.\d+)?|\$(?:true|false|null)', value, re.I):
                parts.append(('set', [], True))
                continue
            # "$out = & python -m unittest ..." runs the command on the right; it is judged as that command.
            statement = value
        pipeline = _split(re.sub(r'^&\s+', '', statement), {'|'})
        words = _tokens(pipeline[0], names) if pipeline else []
        if not words:
            continue
        if re.fullmatch(r'\$[\w:]+', words[0]) and len(words) == 1:
            parts.append(('set', [], all((_tokens(p, names) or [''])[0].lower() in SHAPES for p in pipeline[1:])))
            continue
        if re.sub(r'\.exe$', '', _name(words[0]).lower()) in NEUTRAL and len(pipeline) == 1:
            parts.append(('set', [], True))  # moving to a folder, building a path, printing: nothing is run or written
            continue
        head = re.sub(r'\.exe$', '', _name(words[0]).lower())
        rest = words[1:]
        tails = [(_tokens(p, names) or [''])[0].lower() for p in pipeline[1:]]
        shaped = all(t in SHAPES for t in tails)
        # A test run may also keep its output in a log ("> out.txt" already counts; Out-File / Tee-Object the same).
        kept = all(t in SHAPES or t in ('out-file', 'tee-object') for t in tails)
        # "-m" names a module only before the script: "python tools/x.py -m unittest" passes it to the script.
        module, skip = None, False
        for i, w in enumerate(rest[:-1]):
            if skip:  # the value of -X / -W, e.g. "python -X utf8 -m unittest"
                skip = False
                continue
            if w == '-m':
                module = rest[i + 1]
                break
            if w in ('-X', '-W'):
                skip = True
                continue
            if not w.startswith('-') or w == '-c':
                break
        python = bool(re.fullmatch(r'python[\d.]*|py', head))
        # The one reading of a command: describe() names it and test_command()/read_only() take their stage from it.
        if (python and module in ('unittest', 'pytest', 'memorynet.testrun') or head == 'pytest'
                or head in ('npm', 'cargo', 'go', 'dotnet') and rest[:1] == ['test']):
            if module == 'memorynet.testrun':
                parts.append(('test', [_StandIn('全套测试')], kept))
            else:
                after = rest[rest.index('unittest') + 1:] if 'unittest' in rest else rest[rest.index('pytest') + 1:] if 'pytest' in rest else []
                after = [w for w in after if not w.startswith('-') and re.fullmatch(r'[\w.\-/:]+', w)]
                parts.append(('test', after or [_StandIn('全部') if python or head == 'pytest' else head + ' test'], kept))
        elif head in READS:
            parts.append(('read', [_name(w) for w in rest if _pathlike(w)] or [_StandIn('文件')], shaped))
        elif head in FINDS or head == 'rg' and '--files' in rest:
            parts.append(('find', [_name(w) for w in rest if _pathlike(w)] or [_StandIn('项目文件')], shaped))
        elif head in SEARCHES:
            pattern, skip = None, False
            for i, w in enumerate(rest):
                if skip:
                    skip = False
                    continue
                low = w.lower()
                if low == '-pattern' and i + 1 < len(rest):
                    pattern = rest[i + 1]
                    break
                if low in VALUE_FLAGS or low in ('-path', '-literalpath'):
                    skip = True
                elif not w.startswith('-') and pattern is None:
                    pattern = w
                    break
            parts.append(('search', [pattern or _StandIn('关键词')], shaped))
        elif head in WRITES:
            parts.append(('write', [_name(w) for w in rest if _pathlike(w)] or [_StandIn('文件')], False))
        elif python:
            script = next((w for w in rest if not w.startswith('-')), None)
            parts.append(('run', ['python -m ' + module if module else _StandIn('Python 脚本') if '-c' in rest or not script else _name(script)], False))
        elif head in ('powershell', 'pwsh', 'cmd'):
            parts.append(('run', [_StandIn('PowerShell 脚本')], False))
        elif re.fullmatch(r'[A-Za-z][\w\-]*', re.sub(r'\.exe$', '', _name(words[0]), flags=re.I)) and not re.search(r'["\'$;{}()]', words[0]):
            # Only a plain command name and its plain words; script fragments and quote tricks are left out.
            core = ' '.join([re.sub(r'\.exe$', '', _name(words[0]), flags=re.I)] + [w for w in rest[:2] if re.fullmatch(r'[\w\-:=.]{1,29}', w) and not _pathlike(w)])
            parts.append(('run', [core], False))
        else:
            parts.append(('other', [], False))
    return parts


SAY = {'test': '正在跑测试：', 'read': '正在读：', 'find': '正在找文件：', 'search': '正在搜索：', 'write': '正在写：', 'run': '正在运行：'}


def _clip(text, size=80):
    text = ' '.join(str(text).split())
    return text if len(text) <= size else text[:size - 1] + '…'


class _StandIn(str):
    """The window's own word where a command names nothing ("文件", "关键词"): not a name she touched."""


# An activity line kept in pieces, so no reader has to cut the joined text apart again (a file name or a search word
# may hold "；正在读：" itself): [{'say': the window's verb, 'names': the names as written, 'none': the window's word
# when there is no name, 'more': how many in all when not every name is shown}].
def clause(say, names=(), none='', quote=False, many=3):
    names = [scrub(str(n)) for n in dict.fromkeys(names) if str(n)]
    shown = []
    for name in names[:many]:
        name = '「' + _clip(name, 24) + '」' if quote else _clip(name, 40)
        if shown and len('、'.join(shown + [name])) > 40:
            break
        shown.append(name)
    part = {'say': say}
    if shown:
        part['names'] = shown
    elif none:
        part['none'] = '「' + none + '」' if quote else none
    if len(names) > len(shown):
        part['more'] = len(names)
    return part


def line(parts):
    """The joined text of an activity line, as the Chinese window and older code read it."""
    return _clip('；'.join(p['say'] + ('、'.join(p.get('names', [])) or p.get('none', ''))
                          + (f' 等 {p["more"]} 个' if p.get('more') else '') for p in parts))


def describe_parts(command):
    """What a person reads for a shell command: never the wrapper, the paths or doubled backslashes."""
    grouped = {}
    for kind, items, _ in _parts(command):
        if kind in ('other', 'set'):
            continue
        # A stand-in equals a real name with the same text ("rg --version; rg 关键词"): keep both apart by kind.
        seen = {(isinstance(i, _StandIn), str(i)) for i in grouped.setdefault(kind, [])}
        for i in items:
            if (isinstance(i, _StandIn), str(i)) not in seen:
                seen.add((isinstance(i, _StandIn), str(i)))
                grouped[kind].append(i)
    parts = []
    for kind in sorted(grouped, key=list(SAY).index):
        items = grouped[kind]
        names = [i for i in items if not isinstance(i, _StandIn)]
        parts.append(clause(SAY[kind], names, '' if names else items[0], kind == 'search', 2 if kind == 'search' else 3))
    return parts or [{'say': '正在运行脚本'}]


def describe(command):
    return line(describe_parts(command))


def tidy(activity):
    """Older records kept the raw path or command in the activity; show only names."""
    text = str(activity).replace('\\\\', '\\')
    text = re.sub(r'[A-Za-z]:\\[^\s"\'、；，]+', lambda m: _name(m[0]), text)
    return _clip(text)


# Redirection, line continuation, any parenthesised expression or script block can run or write something;
# such a command is not proof of only looking.
UNSURE = r'[`<>(){}]'


LOOKS = ('read', 'find', 'search')


def read_only(command):
    if re.search(UNSURE, unwrap_command(command)):
        return False
    parts = _parts(command)
    return any(kind in LOOKS for kind, _, _ in parts) and all(
        kind == 'set' or kind in LOOKS and shaped for kind, _, shaped in parts)


def test_command(command):
    """Display-only. A test run, alone or with reads, variables and output shaping around it
    ("& python -m unittest a b 2>&1 | Select-Object -Last 5"). A quoted mention is not a run (_parts sees the echo),
    and a compound that also writes or runs something else is not called a test."""
    if re.search(r'[`{}]|\$\(|@\(', unwrap_command(command)):
        return False
    parts = _parts(command)
    # Every part only runs the test, looks, or shapes output: "... | Remove-Item" anywhere makes it more than a test.
    return any(kind == 'test' for kind, _, _ in parts) and all(
        kind in ('test', 'set') + LOOKS and shaped for kind, _, shaped in parts)


def _arguments(value):
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or '{}')
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def tool_action(name, args, call_id='', output=None, done=False):
    args = _arguments(args)
    tool = str(name or '')
    name = tool.rsplit('__', 1)[-1].lower()
    data = {'call_id': call_id, 'done': done, 'tool': tool}
    if isinstance(args.get('description'), str):
        data['label'] = _clip(scrub(args['description']), 110)
    if done:
        data['output'] = output
    command = args.get('command') or args.get('cmd')
    if name in ('bash', 'powershell', 'run_command', 'exec_command', 'shell_command', 'command_execution') and command:
        test = test_command(command)
        data.update(command=scrub(str(command)), test=test)
        if done:
            code = args.get('exit_code')
            match = re.search(r'^(?:退出码\s+|Process exited with code\s+)(-?\d+)\b', str(output or ''), re.M)
            data['exit_code'] = code if isinstance(code, int) else int(match[1]) if match else None
        simple = unwrap_command(command)
        read = not re.search(r'[;|&\r\n]', simple) and not re.search(UNSURE, simple) and re.match(
            r'^(?:rg|cat|head|tail|ls|pwd|type|Get-Content|Get-ChildItem|Get-Location|Select-String|Test-Path)\b', simple, re.I)
        write = not re.search(r'[;|&\r\n`]', simple) and re.match(
            r'^(?:Set-Content|Add-Content|Out-File|Remove-Item|Move-Item|Copy-Item|New-Item)\b', simple, re.I)
        # A compound made only of reads, searches and listings is still reading; anything else stays unclassified.
        phase = '测试' if test else '了解情况' if read or read_only(command) else '动手改' if write else ''
        return phase, describe(command), data
    path = args.get('file_path') or args.get('path') or args.get('file')
    if name in ('edit', 'write', 'multiedit', 'write_file', 'replace_in_file', 'edit_file', 'apply_patch', 'file_change'):
        files = [str(path)] if path else [str(c['path']) for c in args.get('changes', []) if isinstance(c, dict) and c.get('path')]
        patch = args.get('patch') or args.get('input') or ''
        if isinstance(patch, str):
            files += re.findall(r'^\*\*\* (?:Update|Add|Delete) File: (.+)$', patch, re.M)
        data['files'] = list(dict.fromkeys(files))
        return said_as('动手改', [clause('正在改：', [_name(f) for f in data['files']], '项目文件', many=len(data['files']))], data)
    if name in ('memory_search', 'memory_open', 'memory_originals'):
        return '了解情况', '正在翻记录', data
    if name in ('grep', 'search_project', 'web_search', 'web_search_call', 'websearch'):
        return said_as('了解情况', [clause('正在搜索：', [args.get('pattern') or args.get('query') or ''], '资料', True)], data)
    if name in ('glob', 'list_files'):
        return said_as('了解情况', [clause('正在找文件：', [args.get('pattern') or (path and _name(str(path))) or ''], '项目文件')], data)
    if name in ('read', 'read_file', 'webfetch'):
        return said_as('了解情况', [clause('正在读：', [_name(str(path)) if path else args.get('url') or ''], '资料')], data)
    if name == 'mcp_tool_call':  # Codex's record of an MCP call names the tool inside
        return tool_action(args.get('tool') or '', args.get('arguments') or {}, call_id, output, done)
    # Looking at a page or a picture she made is checking the work (检查), whatever the task is.
    if name.startswith('browser_') or name == 'view_image':
        return '测试', TOOL_SAY.get(name, '正在用浏览器检查页面'), data
    if name in TOOL_SAY:
        return '', TOOL_SAY[name], data
    return '', '正在调用：' + name, data


def said_as(phase, parts, data):
    data['said'] = parts
    return phase, line(parts), data


TOOL_SAY = {
    'browser_navigate': '正在用浏览器打开页面', 'browser_evaluate': '正在用浏览器检查页面',
    'browser_take_screenshot': '正在给页面截图', 'browser_snapshot': '正在读页面内容', 'browser_click': '正在点页面',
    'browser_type': '正在页面里输入', 'browser_fill_form': '正在页面里填表', 'browser_resize': '正在调整浏览器大小',
    'browser_close': '正在关闭浏览器', 'browser_wait_for': '正在等页面', 'browser_console_messages': '正在看页面报错',
    'browser_network_requests': '正在看页面请求', 'browser_press_key': '正在页面里按键', 'browser_hover': '正在页面上移动鼠标',
    'toolsearch': '正在找可用的工具', 'todowrite': '正在整理待办', 'task': '正在派子任务', 'agent': '正在派子任务',
    'schedulewakeup': '正在定提醒', 'notebookedit': '正在改笔记本', 'view_image': '正在看图片', 'update_plan': '正在整理计划',
}


def claude_background(event):
    if event.get('type') == 'user':
        result = event.get('tool_use_result')
        if isinstance(result, dict) and isinstance(result.get('backgroundTaskId'), str):
            return result['backgroundTaskId'], 'running'
    if event.get('type') == 'system' and isinstance(event.get('task_id'), str):
        subtype, status = event.get('subtype'), event.get('status')
        if subtype in ('task_started', 'task_progress') or (subtype == 'task_updated' and status == 'running'):
            return event['task_id'], 'running'
        if subtype in ('task_notification', 'task_updated') and status in ('completed', 'failed', 'stopped', 'killed'):
            return event['task_id'], status
    return '', ''


def actions(source, value):
    """Only inspect adapter envelopes, never arbitrary tool outputs or quoted JSON inside text."""
    # Thinking is shown only where the public record really keeps a trace of it (Claude, GPT). Codex's nulls are turn
    # events, not reasoning, and DeepSeek's reasoning_content is removed before the record (Claude's review 11-12).
    if not isinstance(value, dict):
        return []
    kind = value.get('type')
    background, background_state = claude_background(value) if source == 'claude' else ('', '')
    if kind == 'system' and background:
        label = value.get('description')
        activity = {'completed': '后台任务已完成', 'failed': '后台任务失败', 'stopped': '后台任务已停止',
                    'killed': '后台任务已停止'}.get(background_state, '后台任务')
        return [('', activity, {'background': background, 'background_state': background_state,
                                'label': _clip(label, 110) if isinstance(label, str) else '',
                                'output': value.get('summary') or '',
                                'is_error': background_state in ('failed', 'stopped', 'killed')})]
    if kind == 'agent_message' and value.get('text') and value.get('phase') in (None, 'commentary', 'final_answer'):
        return [(TALK, '正在写回复', {'text': value['text']})]
    if kind in ('response.output_item.added', 'response.output_item.done') and not (value.get('item') or {}).get('type'):
        return [(THINK, '正在思考', {})]  # a reasoning item, kept out of the public record
    if source == '翻记录':
        return [('了解情况', '正在翻记忆', {})]
    if source in ('工具调用', '工具结果'):
        phase, activity, data = tool_action(value.get('name', value.get('工具')), value.get('arguments'), value.get('id', ''),
                                           value.get('output'), source == '工具结果')
        return [(phase, activity, {**data, 'status': value.get('status') or value.get('状态')})]
    if kind in ('item.started', 'item.completed', 'response.output_item.added', 'response.output_item.done'):
        item = value.get('item') or {}
        if item.get('type') in ('command_execution', 'file_change', 'mcp_tool_call'):
            phase, activity, data = tool_action(item['type'], item, item.get('id', ''), item.get('aggregated_output'), kind == 'item.completed')
            if kind == 'item.completed' and (item.get('error') or item.get('status') in ('failed', 'cancelled', 'declined')):
                data['is_error'] = True
            return [(phase, activity, data)]
        return actions(source, item)
    if kind in ('function_call', 'tool_use'):
        return [tool_action(value.get('name'), value.get('arguments', value.get('input')), value.get('call_id', value.get('id', '')))]
    if kind in ('web_search', 'web_search_call'):
        return [('了解情况', '正在搜索资料', {'tool': kind, 'call_id': value.get('id', ''),
                                           'is_error': value.get('status') == 'failed'})]
    if kind == 'stream_event':
        event = value.get('event') or {}
        # A thinking block reaches the public record with its content taken out: the block or delta is missing.
        if event.get('type') == 'content_block_start' and not event.get('content_block') \
                or event.get('type') == 'content_block_delta' and not event.get('delta'):
            return [(THINK, '正在思考', {})]
        if event.get('type') == 'content_block_start':
            return actions(source, event.get('content_block'))
        delta = event.get('delta') or {}
        return [(TALK, '正在写回复', {})] if delta.get('type') == 'text_delta' and delta.get('text') else []
    if kind == 'response.output_text.delta' and value.get('delta'):
        return [(TALK, '正在写回复', {})]
    if kind in ('message', 'assistant', 'user'):
        message = value.get('message', value)
        content = message.get('content', [])
        if background and not content:
            return [('', '后台任务', {'background': background, 'background_state': background_state})]
        if isinstance(content, str):
            return [(TALK, '正在写回复', {'text': content})] if kind != 'user' and content else []
        out = []
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get('type') in ('text', 'output_text') and block.get('text') and kind != 'user':
                out.append((TALK, '正在写回复', {'text': block['text']}))
            elif block.get('type') == 'tool_result':
                out.append(('', '工具已返回', {'call_id': block.get('tool_use_id', ''), 'done': True,
                                            'output': block.get('content', ''), 'is_error': bool(block.get('is_error')),
                                            **({'background': background, 'background_state': background_state} if background else {})}))
            else:
                out.extend(actions(source, block))
        return out
    if source == '回复':
        out = []
        for item in value.get('output', []):
            out.extend(actions(source, item))
        for choice in value.get('choices', []):
            message = choice.get('message', {})
            # API adapters record each dispatch separately as 工具调用; planned calls are not actions yet.
            if message.get('content'):
                out.append((TALK, '正在写回复', {'text': message['content']}))
        return out
    if source == 'deepseek-stream':
        return [(TALK, '正在写回复', {})] if any(c.get('delta', {}).get('content') for c in value.get('choices', [])) else []
    return []


def observe(net, eid, source, value):
    if source == '开始' and isinstance(value, dict):
        metadata(net, eid, workdir=value.get('目录'))
    if source == '宿主核对' and isinstance(value, dict):
        metadata(net, eid, host_result=value)
    if source == '卡住' and isinstance(value, dict):  # gpt_tools.tool_loop / connectors: a certain hang, cut
        # Counted per round here: a command-line member's every stall reports itself as the first.
        with net.lock:
            row = get(net, eid)
            before = (json.loads(row['metadata']).get('stalled') or {}).get('第几次', 0) if row else 0
        metadata(net, eid, stalled={**value, '第几次': max(before + 1, value.get('第几次') or 0)})
    for phase, activity, data in actions(source, value):
        with net.lock:
            if data.get('done') and data.get('call_id'):
                rows = net.db.execute('SELECT phase,activity,data FROM execution_events WHERE execution=? ORDER BY id DESC', (eid,))
                previous = next((r for r in rows if json.loads(r['data']).get('call_id') == data['call_id']
                                 and not json.loads(r['data']).get('done')), None)
                if previous:
                    prior = json.loads(previous['data'])
                    if prior.get('command'):
                        output = None if data.get('background') else data.get('output')
                        result = tool_action('run_command', {'command': prior['command']}, data['call_id'], output, True)
                        phase, activity = result[:2]
                        data = dict(result[2], **data)
                    else:
                        phase, activity = previous['phase'], previous['activity']
                        data.pop('said', None)  # a result names nothing itself: the call it finishes said what it did
                        data = dict(prior, **data)
            output = data.pop('output', None)
            if (data.get('is_error') or data.get('exit_code') not in (None, 0)
                    or data.get('status') in ('未成功', '失败', 'failed')):
                data['failure'] = tool_failure(output, data)
            if data.get('files'):
                root = json.loads(get(net, eid)['metadata']).get('workdir')
                if root:
                    # Only the project's own files count as her changes; a scratch script in a temp folder does not.
                    inside, outside = [], []
                    for p in data['files']:
                        path = pathlib.PureWindowsPath(p)
                        if not path.is_absolute():
                            inside.append(str(path).replace('\\', '/'))
                        elif path.is_relative_to(root):
                            inside.append(str(path.relative_to(root)).replace('\\', '/'))
                        else:
                            outside.append(p)
                    data['files'] = inside
                    if outside and not inside:
                        phase, activity, data = said_as(phase, [clause('正在写项目外的临时文件：', [_name(f) for f in outside], many=len(outside))], data)
            record(net, eid, phase, activity, data)


def tool_failure(output, data):
    if isinstance(output, list):
        output = '\n'.join(str(p.get('text') or '') for p in output if isinstance(p, dict))
    lines = [line.strip() for line in (output or '').splitlines()[:80] if line.strip()] if isinstance(output, str) else []
    diagnostic = next((line for line in lines if re.search(
        r'error|failed|timeout|timed out|denied|exception|超时|报错|失败|被拒绝', line, re.I)), '')
    code = data.get('exit_code')
    return _clip(scrub(diagnostic or (lines[0] if lines else '') or (
        f'退出码 {code}' if code not in (None, 0) else '工具未给出具体原因')), 180)


@lru_cache(maxsize=2048)
def _recorded_command_display(command):
    return describe_parts(command)


def said_parts(event):
    command, kept = event['data'].get('command'), event['data'].get('said')
    if command:
        command = str(command)
        if len(command) <= 16384:
            return deepcopy(_recorded_command_display(command))
        return describe_parts(command)
    if isinstance(kept, list) and all(isinstance(p, dict) and isinstance(p.get('say'), str) for p in kept):
        return kept
    # Older records kept only the text: one clause, the verb up to the first ：, the rest as written.
    say, colon, rest = tidy(event['activity']).partition('：')
    # An edit kept the files it named: none means the text after the verb was the window's own word. Reads, searches
    # and file lists kept no argument, so "资料" there may be a real name and stays as written. Commands are read
    # again from the command above.
    if say + colon == '正在改：' and rest == '项目文件' and event['data'].get('files') == []:
        return [{'say': say + colon, 'none': rest}]
    return [{'say': say + colon, 'names': [rest]} if colon and rest else {'say': say + colon}]


def title(task, names=()):
    """The member's own 做什么 when she gave one (stored as the task); else the message without leading @names, cut short."""
    text = ' '.join(str(task or '').split())
    names = sorted({str(n) for n in names if n}, key=len, reverse=True)
    pattern = '|'.join(re.escape(n) for n in names + ['大家']) + ('|' if names else '') + r'[A-Za-z0-9_.\-]+'
    text = re.sub(rf'^(?:@\s*(?:{pattern})[\s,，:：、]*)+', '', text, flags=re.I).strip()
    return _clip(text or '回复消息', 40)


def tool_status(events, end, elapsed, live, tests):
    running, background, finished, error = {}, {}, {}, None
    for event in events:
        data, at = event['data'], event['at']
        call_id, job = data.get('call_id'), data.get('background')
        if not (call_id or job or data.get('failure')):
            continue
        label = data.get('label') or event['activity']
        started = at
        if call_id and not data.get('done'):
            running[call_id] = (running.get(call_id, (at, ''))[0], label)
        elif call_id:
            started, label = running.pop(call_id, (started, label))
        if job:
            if data.get('background_state') == 'running':
                if job in finished:
                    continue
                prior = background.get(job)
                background[job] = (prior[0] if prior else at, label if call_id or data.get('label') else
                                   prior[1] if prior else label)
            else:
                finished[job] = data.get('background_state')
                started, label = background.pop(job, (started, label))
        if data.get('failure'):
            error = {'label': label, 'detail': data['failure'], 'seconds': elapsed(started, at)}
        elif call_id and data.get('done') and not job and error:
            error = None  # A later tool returned successfully.
    # The shell's initial tool_result acknowledges launch. Only a terminal event ends a background test.
    for test in tests:
        if job := test.get('background'):
            test.update(done=job in finished, background_state=finished.get(job, 'running'), exit_code=None)
    tasks = [{'label': label, 'seconds': elapsed(started, end)} for started, label in background.values()] if live else []
    pending = running or background
    wait = None
    if live and pending:
        started, label = next(reversed(pending.values()))
        wait = {'kind': '工具' if running else '后台任务', 'label': label, 'seconds': elapsed(started, end)}
    return wait, error, tasks


def view(net, row, at=None, names=(), *, include_activity=True):
    row = dict(row)
    at = time.time() if at is None else at
    end = row['ended'] if row['ended'] is not None else at
    meta = json.loads(row.pop('metadata'))
    marks = meta.get('sleep_clock', [])
    if marks and row['ended'] is None:
        marks = task_clock.mark(marks, at)

    queues = meta.get('queues', [])
    waiting_since = meta.get('queue_since')
    if waiting_since is not None:
        queues = [*queues, (waiting_since, end)]

    def elapsed(start, stop=end):
        return task_clock.elapsed(start, stop, marks, queues)

    with net.lock:
        events = [dict(e, data=json.loads(e['data'])) for e in net.db.execute(
            'SELECT * FROM execution_events WHERE execution=? ORDER BY id', (row['id'],))]
    # Records from before TALK stored mid-work prose as 写汇报; it was never the final reply.
    events = [e for e in events if (e['phase'], e['activity']) != ('写汇报', '正在写回复')]
    durations = dict.fromkeys(PHASES, 0.0)
    visited, phase, since, tests, files, open_tests = set(), '', row['started'], {}, set(), {}
    background_tests = set()
    # Going back to editing after a check or a report is a new round (she reworks it): what came after stays visible
    # as 上一轮, so the bar reads "she went round again", not "her progress was lost". Reading after a check is no
    # rework: the bar stays where it was and the line below says what she reads (user + Claude's review, 11-12).
    ever, rounds, reached = set(), 1, -1
    for event in events:
        stage = phase if event['phase'] == PHASES[0] and reached >= 2 else event['phase']
        if stage != phase:
            if phase:
                durations[phase] += elapsed(since, event['at'])
            if stage == PHASES[1] and reached >= 2:
                # What comes before the place she went back to still holds (an edit needs no new reading).
                rounds, reached = rounds + 1, -1
                visited = {p for p in visited if PHASES.index(p) < PHASES.index(stage)}
            phase, since = stage, event['at']
        if phase:
            visited.add(phase)
            ever.add(phase)
            reached = max(reached, PHASES.index(phase))
            # Later segments are no longer current evidence after another edit.
            if phase == '动手改':
                visited.difference_update(PHASES[2:])
                for test in tests.values():
                    test['before_latest_edit'] = True
        if include_activity:
            data = event['data']
            files.update(data.get('files', []))
            if data.get('test'):
                if job := data.get('background'):
                    if job in background_tests:
                        continue
                    background_tests.add(job)
                call_id = data.get('call_id')
                key = open_tests.get(call_id, event['id'])
                if data.get('done'):
                    open_tests.pop(call_id, None)
                elif call_id:
                    open_tests[call_id] = key
                tests[key] = dict(tests.get(key, {}), **data, at=event['at'])
    if phase:
        durations[phase] += elapsed(since)
    updates = meta.pop('update_steps', [])
    # The queue card shows this wait alone. On resuming, the same clock shows accumulated work.
    seconds = task_clock.elapsed(waiting_since, end, marks) if waiting_since is not None and row['ended'] is None else elapsed(row['started'])
    result = dict(row, metadata=meta, update_id=updates[-1] if updates else None, seconds=seconds,
                  segments=[{'name': name, 'state': '进行中' if phase in group and row['ended'] is None else '完成' if visited & set(group)
                             else '上一轮' if ever & set(group) else '未发生',
                             'seconds': round(sum(durations[p] for p in group), 3)} for name, group in STAGES])
    if not include_activity:
        return result
    for key in ('error', 'assignment_reason'):
        if meta.get(key):
            meta[key] = scrub(meta[key])
    # The list follows what happened: an ended row is never 进行中, a stopped one is its own stage.
    if row['status'] == '派出去':
        task_status = '派出去'
    elif row['ended'] is None:
        task_status = '审核中' if row['kind'] == 'review' else '进行中'
    elif meta.get('review_handoff'):
        task_status = '审核中'
    else:
        task_status = '已停止' if row['status'] in STOPPED else '做完了'
    pulse = meta.get('pulse') or {}
    live = row['ended'] is None and pulse.get('kind') in ('think', 'talk')
    # No tool of hers is running, so the software is waiting for the model's next step: she is thinking. Known from
    # our own record for every member (Codex and DeepSeek leave no thinking trace; user 2026-11-12).
    last = events[-1] if events else None
    working = last and (last['data'].get('host_check') or last['data'].get('call_id') and not last['data'].get('done'))
    call_started = meta.get('call_started', row['started'])
    last_response = max(row['updated'], call_started) if call_started is not None else end
    waking = (row['ended'] is None and row['status'] == '进行中'
              and end - last_response - task_clock.elapsed(last_response, end, marks) > task_clock.MIN_SLEEP)
    # Not while sent out and not started, or while stopping: no model is working then (Claude's review 11-12).
    if row['ended'] is None and call_started is not None and not live and not working and row['status'] not in ('派出去', '正在停止'):
        pulse, live = {'kind': 'model', 'since': max(last['at'] if last else call_started, call_started)}, True
    waiting = '正在准备' if row['ended'] is None and call_started is None else '等待实际活动'
    activities = []
    for event in events[-50:]:
        parts = said_parts(event)
        activities.append({'phase': event['phase'], 'activity': line(parts), 'parts': parts, 'at': event['at']})
    tool_wait, tool_error, background_tasks = tool_status(events, end, elapsed, row['ended'] is None, tests.values())
    return dict(result, task_status=task_status, title=title(row['task'], names), phase=phase, phase_started=since,
                tool_wait=tool_wait, tool_error=tool_error, background_tasks=background_tasks,
                phase_seconds=elapsed(since), inactive_seconds=elapsed(row['updated']), waking=waking,
                activity=activities[-1]['activity'] if activities else waiting,
                activity_parts=activities[-1]['parts'] if activities else [{'say': waiting}],
                # thinking: only that she is and for how long; said: the last line she said out loud while working
                pulse={'kind': pulse['kind'], 'seconds': elapsed(pulse.get('since', end))} if live and not waking else None,
                said=pulse.get('said') if row['ended'] is None else None, round=rounds,
                tests=list(tests.values()), observed_files=sorted(files), activities=activities,
                unverified=['未记录的检查无法确认；命令退出码不代表真实窗口或发布验收。'])


def recent(net, limit=100, names=()):
    with net.lock:
        rows = net.db.execute('SELECT * FROM executions WHERE ended IS NULL OR id IN '
                              '(SELECT id FROM executions ORDER BY started DESC LIMIT ?) ORDER BY started DESC', (limit,)).fetchall()
        views = [view(net, row, names=names) for row in rows]
    # A handed-over review is over once every review round started from it has ended.
    for row in views:
        children = [c for c in views if c['parent'] == row['id']]
        if row['task_status'] == '审核中' and row['ended'] is not None and children and all(c['ended'] is not None for c in children):
            row['task_status'] = '做完了'
    return views


def changes_not_hers(net, eid, record):
    """The project's file changes seen in her round, when they are someone else's: another member wrote files in the
    same project during the round (record['shared'], kept by the checkpoint) and she herself never edited anything
    (no 动手改 step in her own record). Found 2026-11-14: Claude only chatting while GPT edited release_background.py
    got GPT's change and a "这轮结束了，没有交给任何人" card. Returns those changes, or None when they may be hers.
    Not covered: edits made from outside Leswi (no member is listed as writing). Tried 2026-11-14 without the
    'shared' condition: 35 tests broke, since a write inside an unclassified command has no 动手改 step either."""
    changes = (record or {}).get('changes') or {}
    if not eid or not (record or {}).get('shared') or not any(changes.values()):
        return None
    with net.lock:
        edited = net.db.execute("SELECT 1 FROM execution_events WHERE execution=? AND phase='动手改' LIMIT 1", (eid,)).fetchone()
    return None if edited else changes


def handoff_detail(text):
    text = scrub(text).strip()
    return text[:4000] if len(text) > 80 or '\n' in text else ''


def reply_timing(net, reply_id, *, show_handoff=False):
    # Only an explicit reply link is evidence; member + turn is not unique.
    with net.lock:
        row = net.db.execute('SELECT * FROM executions WHERE reply_id=? ORDER BY started DESC LIMIT 1', (reply_id,)).fetchone()
        if not row:
            return None
        result = view(net, row, include_activity=False)
        # How often she looked into the memory for this reply (round_stats.fetches, written by the software itself;
        # user 2026-11-14: show under the reply that memory was used). Absent table or row: nothing is shown.
        try:
            fetched = net.db.execute('SELECT SUM(fetches) FROM round_stats WHERE execution=?', (row['id'],)).fetchone()[0] or 0
        except Exception:
            fetched = 0
        meta = result['metadata']
        timing = {k: result[k] for k in ('id', 'kind', 'seconds', 'segments', 'chapter')}
        timing.update(queue_seconds=meta.get('queue_seconds', 0), fetches=fetched)
        if show_handoff and (call := meta.get('handoff_id')):
            detail = meta.get('handoff_detail')
            if detail is None:  # Older handovers kept their full instructions on the receiving execution.
                receiver = net.db.execute("SELECT task FROM executions WHERE parent=? "
                                          "AND json_extract(metadata,'$.incoming_handoff_id')=? "
                                          "ORDER BY started LIMIT 1", (row['id'], call)).fetchone()
                detail = handoff_detail(receiver['task']) if receiver else ''
            if detail:
                timing['handoff_detail'] = detail
        return timing
