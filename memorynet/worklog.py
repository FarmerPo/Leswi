"""Append-only work chapters, outside the chat index and caretaker's input.

Raw reasoning is retained only for its author. Public views are built from a
separate, stripped payload; unknown native events default to private.
"""
import copy
import base64
import datetime
import json
import os
import pathlib
import re

from .secret_scrub import scrub
from . import progress, work_archive, worklog_receipts

IMAGE_LIMIT = 100 * 1024 * 1024  # Per space, including every work chapter; never evict old steps.
RECENT_LIMIT = 1200
PAGE_SIZE = 8000  # Same per-chapter text budget as chapters.OPEN_CHARS.
LOOKUP_PREVIEW_STEPS = 16
KEY = re.compile(r'^工(\d+)(?::(\d+|结束))?(?::(\d+))?$')
_PRIVATE_TYPES = {'reasoning', 'thinking', 'redacted_thinking', 'analysis', 'thinking_delta', 'signature_delta'}
_PRIVATE_KEYS = {'reasoning_content', 'encrypted_content', 'thinking', 'signature', 'reasoning'}


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds')


def project_key(project):
    return os.path.normcase(str(pathlib.Path(project).resolve())) if project else ''


def schema(net):
    db, file = net.db, net.folder / 'work.db'
    worklog_receipts.attach_archive(db, net.folder / work_archive.FILENAME)
    # A memory restore may replace net.db, never this append-only record of work.
    if net.read_only and file.exists():
        # Looking at chat titles in another space must not copy all work images/reasoning into memory.
        db.execute('ATTACH DATABASE ? AS worklog', (file.resolve().as_uri() + '?mode=ro',))
        return
    db.execute('ATTACH DATABASE ? AS worklog', (':memory:' if net.read_only else str(file),))
    if not net.read_only:
        # Activity fragments are frequent; use the same durable WAL policy as net.db.
        db.execute('PRAGMA worklog.journal_mode=WAL')
        db.execute('PRAGMA worklog.synchronous=NORMAL')
    db.executescript('''
        CREATE TABLE IF NOT EXISTS worklog.work_chapters(
            id INTEGER PRIMARY KEY, member TEXT NOT NULL, project TEXT NOT NULL,
            turn INTEGER NOT NULL, created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS worklog.work_steps(
            id INTEGER PRIMARY KEY, chapter INTEGER NOT NULL, created TEXT NOT NULL,
            kind TEXT NOT NULL, public TEXT NOT NULL, private TEXT NOT NULL DEFAULT '',
            image BLOB);
        CREATE INDEX IF NOT EXISTS worklog.work_project ON work_chapters(project, id);
        CREATE INDEX IF NOT EXISTS worklog.work_chapter_steps ON work_steps(chapter, id);
        CREATE TABLE IF NOT EXISTS worklog.work_fragments(
            id INTEGER PRIMARY KEY, step INTEGER NOT NULL, created TEXT NOT NULL,
            public TEXT NOT NULL, private TEXT NOT NULL DEFAULT '');
        CREATE INDEX IF NOT EXISTS worklog.work_step_fragments ON work_fragments(step, id);
        CREATE TRIGGER IF NOT EXISTS worklog.work_fragments_no_update BEFORE UPDATE ON work_fragments
            BEGIN SELECT RAISE(ABORT, 'work fragments are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS worklog.work_fragments_no_delete BEFORE DELETE ON work_fragments
            BEGIN SELECT RAISE(ABORT, 'work fragments are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS worklog.work_steps_no_update BEFORE UPDATE ON work_steps
            BEGIN SELECT RAISE(ABORT, 'work steps are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS worklog.work_steps_no_delete BEFORE DELETE ON work_steps
            BEGIN SELECT RAISE(ABORT, 'work steps are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS worklog.work_chapters_no_update BEFORE UPDATE ON work_chapters
            BEGIN SELECT RAISE(ABORT, 'work chapters are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS worklog.work_chapters_no_delete BEFORE DELETE ON work_chapters
            BEGIN SELECT RAISE(ABORT, 'work chapters are append-only'); END;
    ''')
    db.executescript(worklog_receipts.TABLES)
    progress.schema(net)


def snapshot(net):
    with net.lock:
        data = bytearray(net.db.serialize(name='worklog'))
        data[18:20] = b'\x01\x01'
        return bytes(data)


_DROP = object()


def public_payload(value):
    cleaned = _public(value)
    return None if cleaned is _DROP else cleaned


def update_text(source, value):
    """Only completed assistant blocks. Unlabelled final replies are matched at display time."""
    if source == '回复' and isinstance(value, list):
        has_call = any(isinstance(i, dict) and i.get('type') == 'function_call' for i in value)
        return '\n\n'.join(update_text('message', i) for i in value
                           if isinstance(i, dict) and i.get('type') == 'message'
                           and (has_call or i.get('phase') == 'commentary')).strip()
    if not isinstance(value, dict):
        return ''
    if source == 'codex' and value.get('type') == 'item.completed':
        message = value.get('item')
        if not isinstance(message, dict) or message.get('type') != 'agent_message':
            return ''
    elif source == 'claude' and value.get('type') == 'assistant':
        message = value.get('message')
    elif source == 'message' or source == '回复' and value.get('tool_calls'):
        message = value
    else:
        return ''
    if (not isinstance(message, dict) or message.get('role', 'assistant') != 'assistant'
            or message.get('phase') not in (None, 'commentary')):
        return ''
    content = message.get('text') if source == 'codex' else message.get('content')
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ''
    return '\n\n'.join(b['text'] for b in content if isinstance(b, dict) and b.get('type') in ('text', 'output_text')
                       and isinstance(b.get('text'), str)).strip()


def _preview_images(source, value):
    """Only images directly in public tool results, never user input or nested private payloads."""
    def public(part):
        return (isinstance(part, dict) and part.get('channel') != 'analysis' and not part.get('is_error')
                and not (isinstance(part.get('type'), str) and part['type'] in _PRIVATE_TYPES))

    def blocks(part):
        content = part.get('content') if public(part) else None
        return [b for b in content if public(b)] if isinstance(content, list) else []

    if public(value):
        if source == 'claude' and value.get('type') == 'user':
            return {id(p) for b in blocks(value.get('message')) if b.get('type') == 'tool_result' for p in blocks(b)}
        if source == 'codex' and value.get('type') == 'item.completed':
            item = value.get('item')
            if public(item) and item.get('type') == 'mcp_tool_call' and not item.get('error'):
                return {id(p) for p in blocks(item.get('result'))}
    return set()


def _public(value):
    # Plain nulls and empty private keys stay, so an event without private text equals its public copy and is
    # stored once (12-08: almost every step was stored twice because nulls were dropped).
    if isinstance(value, dict):
        kind = value.get('type')  # a tool's JSON schema may have a property named "type" whose value is a dict
        if (isinstance(kind, str) and (kind in _PRIVATE_TYPES or kind.startswith('response.reasoning'))
                or value.get('channel') == 'analysis'):
            return _DROP
        return {k: cleaned for k, v in value.items() if (k not in _PRIVATE_KEYS or v in (None, ''))
                and (cleaned := _public(v)) is not _DROP}
    if isinstance(value, list):
        return [cleaned for v in value if (cleaned := _public(v)) is not _DROP]
    return value


def text_delta(source, value):
    """Recognize streamed text and streamed tool arguments (user 2026-11-11: one step per argument piece was too many);
    outputs and unknown events keep their own steps."""
    if not isinstance(value, dict):
        return None
    path = None
    fields = {'text_delta': 'text', 'thinking_delta': 'thinking', 'input_json_delta': 'partial_json'}
    if source == 'claude' and value.get('type') == 'stream_event':
        event = value.get('event') or {}
        delta = event.get('delta') or {}
        if event.get('type') == 'content_block_delta' and delta.get('type') in fields:
            path = ('event', 'delta', fields[delta['type']])
            key = (event.get('index'), delta['type'])
    elif source == 'gpt-stream' and (value.get('type') in ('response.output_text.delta', 'response.function_call_arguments.delta')
                                    or str(value.get('type', '')).startswith('response.reasoning')):
        path = ('delta',)
        key = tuple(value.get(k) for k in ('type', 'item_id', 'output_index', 'content_index', 'summary_index'))
    elif source == 'deepseek-stream' and len(value.get('choices') or []) == 1:
        delta = value['choices'][0].get('delta') or {}
        # DeepSeek sends the other field as null; 12-08 every character had become its own step.
        fields = {k for k in ('content', 'reasoning_content') if isinstance(delta.get(k), str)}
        if len(fields) > 1:
            fields = {k for k in fields if delta[k]}
        if len(fields) == 1 and not delta.get('tool_calls'):
            path = ('choices', 0, 'delta', fields.pop())
            key = (value.get('id'), value['choices'][0].get('index'), path[-1])
    if path is None:
        return None
    target = value
    for part in path[:-1]:
        target = target[part]
    text = target.get(path[-1])
    if not isinstance(text, str):
        return None
    # Only text-block identity belongs in the key, never per-event transport metadata.
    return (source, *key), path, text


def carries_more(source, value):
    """A DeepSeek piece that also carries finish_reason, usage, a role or anything else piece_event would drop keeps
    its own step (Codex 12-08: the empty closing chunk lost finish_reason and usage). Write side only: text_delta
    still reads older fragments that carry these."""
    if source != 'deepseek-stream':
        return False
    choice = value['choices'][0]
    return any(v is not None and k not in keep for part, keep in (
        (value, {'id', 'object', 'created', 'model', 'system_fingerprint', 'choices'}),
        (choice, {'index', 'delta'}), (choice.get('delta') or {}, {'content', 'reasoning_content'}))
        for k, v in part.items())


def piece_event(value, path, text):
    """The smallest event text_delta still reads: only the 'type' markers along the path and the text. A released
    version that Leswi falls back to reads these fragments as before (12-08: a 5-character piece took 570 bytes)."""
    if not path:
        return text
    if isinstance(path[0], int):
        return [piece_event(value[path[0]], path[1:], text)]
    out = {'type': value['type']} if 'type' in value else {}
    out[path[0]] = piece_event(value[path[0]], path[1:], text)
    return out


class Journal:
    def __init__(self, net, member, project, turn, active=True):
        if net.read_only:
            raise RuntimeError('只读空间不能记录工作过程。')
        self.net, self.member, self.project, self.turn = net, member, project_key(project), turn
        self.id, self.pending = None, []
        self.stream = None
        self.tool_names = {}
        self.on_tool_event = None
        self.blocked = None
        current = progress.CURRENT.get()
        self.execution = current[2] if current and current[:2] == (net, member) else None
        if active:
            self.activate()

    def activate(self):
        with self.net.lock:
            if self.id is None:
                self.id = self.net.db.execute('INSERT INTO work_chapters(member,project,turn,created) VALUES(?,?,?,?)',
                                              (self.member, self.project, self.turn, now())).lastrowid
                for args, fragments in self.pending:
                    step = self._append(*args)
                    for fragment in fragments:
                        self._fragment(step, fragment)
                if self.stream and self.pending:
                    self.stream = (self.stream[0], step)
                self.pending.clear()
                if self.execution:
                    progress.update(self.net, self.execution, chapter=self.id)

    def begin(self, prompt, project, *, blocked=None):
        self.blocked = blocked
        public = {'请求': str(getattr(prompt, 'user', '')), '目录': str(project or '')}
        self.append('开始', public)

    def append(self, kind, public=None, private='', image=None, stream=None, texts=None):
        if self.net.read_only:
            raise RuntimeError('只读空间不能记录工作过程。')
        with self.net.lock:  # keys in a tool's output or her words are kept as placeholders (secret_scrub.py)
            args = (now(), kind, scrub(json.dumps(public, ensure_ascii=False)), scrub(private), image)
            if self.execution:
                progress.observe(self.net, self.execution, kind, json.loads(args[2]))
            if stream is not None and self.stream and self.stream[0] == stream:
                if texts is not None:
                    # A continuation keeps only its piece_event; the step's first event holds the metadata.
                    public_piece, own_piece = texts
                    args = (args[0], kind, scrub(json.dumps(public_piece, ensure_ascii=False)),
                            '' if own_piece == public_piece else scrub(json.dumps(own_piece, ensure_ascii=False)), None)
                if self.id is None:
                    self.pending[-1][1].append(args)
                else:
                    self._fragment(self.stream[1], args)
                return self.stream[1]
            self.stream = None
            if self.id is None:
                self.pending.append((args, []))
                if stream is not None:
                    self.stream = (stream, None)
                return None
            step = self._append(*args)
            if stream is not None:
                self.stream = (stream, step)
            return step

    def _fragment(self, step, args):
        created, _, public, private, _ = args
        # Persist every fragment immediately without rewriting any previously stored text.
        self.net.db.execute('INSERT INTO work_fragments(step,created,public,private) VALUES(?,?,?,?)',
                            (step, created, public, private))

    def _append(self, created, kind, public, private, image):
        step = self._insert(created, kind, public, private, image)
        if self.execution and kind in ('codex', 'claude', '回复', '截图'):
            value = json.loads(public)
            # Link the existing public step, never copy text or image bytes into a polling response.
            if (update_text(kind, value) or kind == '截图' and image and isinstance(value, dict)
                    and value.get('进度预览') and self.net.db.execute(
                        'SELECT image IS NOT NULL FROM work_steps WHERE id=?', (step,)).fetchone()[0]):
                self.net.db.execute("""UPDATE executions SET metadata=json_insert(metadata,
                    '$.update_steps',json('[]'),'$.update_steps[#]',?) WHERE id=? AND ended IS NULL""",
                    (step, self.execution))
        return step

    def _insert(self, created, kind, public, private, image):
        with self.net.lock:
            if image:
                full = json.dumps({'结果': json.loads(public), '截图': '工作截图已达总上限，本步未存图。'}, ensure_ascii=False)
                # One statement keeps the cap atomic even with two connections to this space.
                return self.net.db.execute('''WITH budget AS (
                    SELECT coalesce(sum(length(image)),0) AS used FROM work_steps)
                    INSERT INTO work_steps(chapter,created,kind,public,private,image)
                    SELECT :chapter,:created,:kind,
                    CASE WHEN used+:size<=:limit THEN :public ELSE :full END,:private,
                    CASE WHEN used+:size<=:limit THEN :image ELSE NULL END FROM budget''',
                    {'chapter': self.id, 'created': created, 'kind': kind, 'public': public, 'private': private,
                     'image': image, 'size': len(image), 'limit': IMAGE_LIMIT, 'full': full}).lastrowid
            def insert(shown, own):
                return self.net.db.execute('INSERT INTO work_steps(chapter,created,kind,public,private,image) VALUES(?,?,?,?,?,?)',
                                           (self.id, created, kind, shown, own, image)).lastrowid
            return worklog_receipts.insert_step(self.net.db, kind, public, private, insert)

    def tool_result(self, name, result, *, kind='本机工具', arguments=None):
        text = str(result)
        status = '未成功' if text.startswith('错误') else '已登记' if text.startswith('已登记') else '已返回'
        self._tool_step(kind, name, status, {'参数': arguments, '返回': text} if arguments is not None else text)

    def _tool_step(self, kind, name, state, details, call_id=''):
        self.activate()
        public = {'工具': name, '状态': state}
        if call_id:
            public['id'] = call_id
        self.append(kind, public, private=json.dumps(dict(public, 详情=details), ensure_ascii=False))

    def _unbound_event(self, source, value):
        # API replies can contain planned calls. Only take real dispatch/results and native tool observations.
        kind = value.get('type') if isinstance(value, dict) else None
        hosted = (source == 'gpt-stream' and kind == 'response.output_item.done'
                  and (value.get('item') or {}).get('type') in ('web_search', 'web_search_call'))
        if not (source in ('工具调用', '工具结果', 'codex') or source == 'claude' and kind in ('assistant', 'user') or hosted):
            return
        with self.net.lock:
            for _, _, data in progress.actions(source, value):
                call_id = data.get('call_id')
                name = data.get('tool') or self.tool_names.get(call_id)
                if not name:
                    continue
                done = data.get('done') or hosted
                if call_id and not done:
                    self.tool_names[call_id] = name
                if done:
                    self.tool_names.pop(call_id, None)
                failed = (data.get('is_error') or data.get('exit_code') not in (None, 0)
                          or str(data.get('output') or '').startswith('错误'))
                state = data.get('status') or (('未成功' if failed else '已返回') if done else '已调用')
                self._tool_step('工具结果' if done else '工具调用', name, state, value, call_id)

    def event(self, source, event):
        # Copy before the shell folds old tool results or an adapter reuses its objects.
        raw = event if isinstance(event, str) else json.dumps(copy.deepcopy(event), ensure_ascii=False)
        try:
            value = json.loads(raw)
        except (ValueError, TypeError):
            if self.project:
                self.append(source, private=raw)
            return
        if (self.execution and source == 'claude' and isinstance(value, dict)
                and value.get('type') == 'system' and progress.claude_background(value)[0]):
            progress.observe(self.net, self.execution, source, value)
        if self.blocked and source == 'claude' and progress.claude_safety_blocked(value):
            self.blocked(progress.CLAUDE_SAFETY_BLOCK)
        if not self.project:
            self._unbound_event(source, value)
            return
        def acts(value):
            if isinstance(value, dict):
                return (value.get('type') in ('function_call', 'tool_use', 'command_execution', 'file_change',
                                               'mcp_tool_call', 'web_search', 'web_search_call') or bool(value.get('tool_calls'))
                        or any(acts(v) for v in value.values()))
            return isinstance(value, list) and any(acts(v) for v in value)
        if source == '工具调用' or acts(value):
            self.activate()
        images = []
        preview = _preview_images(source, value)
        def extract(value):
            if isinstance(value, dict):
                encoded = None
                if value.get('type') == 'image':
                    encoded = (value.get('source') or {}).get('data') or value.get('data')
                elif value.get('type') in ('input_image', 'image_url'):
                    url = value.get('image_url') or ''
                    url = url.get('url', '') if isinstance(url, dict) else url
                    if url.startswith('data:image/') and ';base64,' in url:
                        encoded = url.split(';base64,', 1)[1]
                if isinstance(encoded, str):
                    self.activate()
                    try:
                        data = base64.b64decode(encoded, validate=True)
                        from .attachments import image_kind
                        image_kind(data)
                        step = self.append('截图', {'来源': source, '进度预览': id(value) in preview}, image=data)
                        images.append(step)
                        return {'type': 'image', '记录': f'工图{self.id}-{step}'}
                    except (ValueError, TypeError):
                        return {'type': 'image', '记录': '图片格式无法读取，未存图。'}
                return {k: extract(v) for k, v in value.items()}
            if isinstance(value, list):
                return [extract(v) for v in value]
            return value
        value = extract(value)
        if images:
            raw = json.dumps(value, ensure_ascii=False)
        if source in ('codex', 'claude'):
            allowed = {'item.started', 'item.completed', 'assistant', 'user', 'stream_event', 'result'}
            if not isinstance(value, dict) or value.get('type') not in allowed:
                self.append(source, private=raw)
                return
        piece = text_delta(source, value)
        if piece and carries_more(source, value):
            piece = None
        if piece and source == 'deepseek-stream':
            # The other text field is null or empty; 0.1.278 only joins a DeepSeek step whose delta has one of them.
            delta = value['choices'][0]['delta']
            for field in {'content', 'reasoning_content'} - {piece[1][-1]}:
                delta.pop(field, None)
            raw = json.dumps(value, ensure_ascii=False)
        cleaned = public_payload(value)
        if isinstance(value, dict) and value.get('is_error'):
            cleaned = {'type': value.get('type'), 'is_error': True}
        if self.on_tool_event and source in ('codex', 'claude', '工具调用', '工具结果'):
            self.on_tool_event(source, cleaned)
        texts = None
        if piece:
            shown = text_delta(source, cleaned)
            texts = (piece_event(cleaned, *shown[1:]) if shown and shown[0] == piece[0] else None,
                     piece_event(value, *piece[1:]))
        self.append(source, cleaned, raw if cleaned != value else '', stream=piece[0] if piece else None, texts=texts)

    def finish(self, reply, error=None):
        # The handoff itself is the bookmark: no caretaker call, no rewritten summary.
        if self.id is not None:
            public = {'总结': reply or '', '状态': '异常或停止' if error else '完成',
                      '错误': '本轮异常或停止，错误详情仅本人可见。' if error else ''}
            private = json.dumps(dict(public, 错误=str(error)), ensure_ascii=False) if error else ''
            self.append('结束', public, private=private)
        self.pending.clear()


def recent(net, project, label, since=None, reader=None, *, english=False):
    """The last three work chapters of the project. since (UTC ISO, as originals.created; when she last spoke): only
    work that ended, or unfinished began, after it. reader: her own work reads 我. -> None when the project has no
    work chapters at all (the caller falls back to the older build records), '' when none is new to her."""
    key = project_key(project)
    with net.lock:
        if not net.db.execute('SELECT 1 FROM work_chapters WHERE project=? LIMIT 1', (key,)).fetchone():
            return None
        where, args = '', [key]
        if since:
            where = ' AND coalesce(s.created, c.created)>?'
            args.append(since)
        # Seek backward to the last ending, like open_chapter; avoid scanning every streamed step of an old chapter.
        rows = net.db.execute(f'''SELECT c.id,c.member,s.public FROM work_chapters c
            LEFT JOIN work_steps s ON s.id=(SELECT id FROM work_steps WHERE chapter=c.id AND kind='结束'
                                          ORDER BY id DESC LIMIT 1)
            WHERE c.project=?{where} ORDER BY c.id DESC LIMIT 3''', args).fetchall()
    lines = []
    for row in rows:
        data = json.loads(row['public']) if row['public'] else {'总结': (
            'Still open. See the work log.' if english else '未收尾，可翻过程。')}
        summary = ' '.join((data['总结'] or data['错误'] or data['状态']).split())
        who = ('me' if english else '我') if reader and row['member'] == reader else label(row['member'])
        colon, cut = (': ', '… (open the full log)') if english else ('：', '…（可翻全文）')
        lines.append(f"工{row['id']} · {who}{colon}{summary[:320]}" + (cut if len(summary) > 320 else ''))
    heading = '[Recent work in this project]\n' if english else '[这个项目最近的工作]\n'
    return (heading + '\n'.join(lines))[:RECENT_LIMIT] if lines else ''


def review_evidence(net, chapter):
    with net.lock:
        shots = net.db.execute("SELECT id FROM work_steps WHERE chapter=? AND image IS NOT NULL ORDER BY id DESC LIMIT 3",
                               (chapter,)).fetchall()
    refs = f'验收证据位置：工{chapter}:结束（结论和宿主核对）'
    if shots:
        refs += '；最近截图：' + '、'.join(f'工图{chapter}-{row["id"]}' for row in reversed(shots))
    return refs + '。\n'


def host_result(net, chapter, result):
    if chapter:
        with net.lock:
            net.db.execute('INSERT INTO work_steps(chapter,created,kind,public) VALUES(?,?,?,?)',
                           (chapter, now(), '宿主核对', scrub(json.dumps(result, ensure_ascii=False))))
            row = net.db.execute('SELECT id FROM executions WHERE chapter=?', (chapter,)).fetchone()
            if row:
                progress.metadata(net, row['id'], host_result=result)


def step_value(net, row, own):
    private = bool(own and row['private'])
    value = row['private'] if private else row['public']
    with net.lock:
        value = worklog_receipts.read(net.db, row['id'], private, value)
        # Read-only containers from before streaming groups have no fragment table.
        if not net.db.execute("SELECT 1 FROM worklog.sqlite_master WHERE name='work_fragments'").fetchone():
            return value
        fragments = net.db.execute('SELECT public,private FROM work_fragments WHERE step=? ORDER BY id',
                                   (row['id'],)).fetchall()
    if not fragments:
        return value
    merged = json.loads(value)
    piece = text_delta(row['kind'], merged)
    if piece is None:  # All private text has already been stripped from the public payload.
        return value
    texts = [piece[2]]
    for fragment in fragments:
        data = json.loads(fragment['private'] if own and fragment['private'] else fragment['public'])
        texts.append(text_delta(row['kind'], data)[2])
    target = merged
    for part in piece[1][:-1]:
        target = target[part]
    target[piece[1][-1]] = ''.join(texts)
    return json.dumps(merged, ensure_ascii=False)


def step_line(net, row, own, chapter):
    value = step_value(net, row, own)
    if value == 'null':
        return ''
    line = f"步骤 {row['id']}（{row['created']}，{row['kind']}）：{value}"
    if row['image_size']:
        line += f'\n截图：工图{chapter}-{row["id"]}，用 <取图>{{"图":["工图{chapter}-{row["id"]}"]}}</取图> 打开。'
    return line


def open_chapter(net, member, key, label):
    match = KEY.fullmatch(str(key))
    if not match:
        return '工作记录编号不正确。'
    chapter, offset = int(match[1]), int(match[3] or 0)
    first = match[2] is None
    tail, after = match[2] == '结束', int(match[2] or 0) if match[2] != '结束' else 0
    with net.lock:
        head = net.db.execute('SELECT * FROM work_chapters WHERE id=?', (chapter,)).fetchone()
    if not head:
        folder = getattr(net, 'folder', None)
        if folder is not None:
            with work_archive.open_record(folder, chapter) as archived:
                if archived is not None:
                    return open_chapter(archived, member, key, label)
        return f'没有工作记录 工{chapter}。'
    with net.lock:
        ending = net.db.execute("SELECT *,length(image) AS image_size FROM work_steps WHERE chapter=? AND kind='结束' "
                                'ORDER BY id DESC LIMIT 1', (chapter,)).fetchone()
        verified = net.db.execute("SELECT *,length(image) AS image_size FROM work_steps "
                                  "WHERE chapter=? AND kind='宿主核对' ORDER BY id", (chapter,)).fetchall() if tail else ()
        lookup_steps = net.db.execute("""
            SELECT id, json_extract(public,'$.工具') AS tool, json_extract(public,'$.状态') AS state
            FROM work_steps WHERE chapter=? AND kind='翻记录' AND
                CASE WHEN json_valid(public) THEN
                    json_type(public,'$.工具')='text' AND json_type(public,'$.状态')='text'
                END
            ORDER BY id LIMIT ?
        """, (chapter, LOOKUP_PREVIEW_STEPS + 1)).fetchall() if first and head['project'] else ()
        beginning = net.db.execute("SELECT *,length(image) AS image_size FROM work_steps WHERE chapter=? AND kind='开始' "
                                   "ORDER BY id LIMIT 1", (chapter,)).fetchone() if lookup_steps else None
        rows = net.db.execute('SELECT id,created,kind,public,private,length(image) AS image_size FROM work_steps '
                              'WHERE chapter=? AND id>? ORDER BY id LIMIT 40', (chapter, after)).fetchall() if not tail and not lookup_steps else ()
    out = [f"工作记录 工{chapter} · {label(head['member'])} · {head['project'] or '未选项目'} · {head['created']}"]
    last = after
    remaining = PAGE_SIZE
    own = member == head['member']
    if tail:
        if not ending:
            return out[0] + '\n这份工作记录还没有结束，暂无结论。'
        line = '\n'.join(step_line(net, row, own, chapter) for row in (ending, *verified))
        out.append(line[offset:offset + remaining])
        if len(line) > offset + remaining:
            out.append(f'本步还有内容，接着翻：工{chapter}:结束:{offset + remaining}。')
        return '\n'.join(out)
    if first and ending:
        line = step_line(net, ending, own, chapter)
        preview = line[:PAGE_SIZE // 2]
        out.append('最后的结束步骤（先看结论）：\n' + preview)
        out.append(f'直接跳到结尾：工{chapter}:结束。')
        remaining -= len(preview)
    if lookup_steps:
        if beginning:
            out.append(step_line(net, beginning, own, chapter)[:1200])
        out.append('翻记录步骤：')
        for row in lookup_steps[:LOOKUP_PREVIEW_STEPS]:
            out.append(f"步骤 {row['id']}：{row['tool'][:64]}（{row['state'][:16]}） · 详情：工{chapter}:{row['id'] - 1}")
        if len(lookup_steps) > LOOKUP_PREVIEW_STEPS:
            out.append('还有翻记录步骤，见完整过程。')
        out.append(f'完整过程和其他工具：工{chapter}:0。')
        return '\n'.join(out)
    if first and ending:
        out.append('从头翻过程：')
    for row in rows:
        if first and ending and row['id'] == ending['id']:
            last = row['id']
            continue  # Already shown above; process cursors otherwise keep their original meaning.
        line = step_line(net, row, own, chapter)
        if not line:
            last = row['id']
            continue
        if len(line) - offset > remaining:
            out.append(line[offset:offset + remaining])
            out.append(f'本步还有内容，接着翻：工{chapter}:{last}:{offset + remaining}。')
            return '\n'.join(out)
        out.append(line[offset:])
        remaining -= len(line) - offset
        offset = 0
        last = row['id']
        if remaining <= 0:
            break
    with net.lock:
        more = net.db.execute('SELECT 1 FROM work_steps WHERE chapter=? AND id>? LIMIT 1', (chapter, last)).fetchone()
    if more:
        out.append(f'后面还有步骤，接着翻：工{chapter}:{last}。')
    return '\n'.join(out)


def picture(net, chapter, step):
    with net.lock:
        row = net.db.execute('SELECT image FROM work_steps WHERE chapter=? AND id=?', (chapter, step)).fetchone()
    if row is None and (folder := getattr(net, 'folder', None)) is not None:
        with work_archive.open_record(folder, chapter) as archived:
            if archived is not None:
                return picture(archived, chapter, step)
    if not row or not row['image']:
        raise KeyError(step)
    return bytes(row['image'])
