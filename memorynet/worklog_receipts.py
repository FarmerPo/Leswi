"""Lossless, space-local sharing of long tool fields in work records."""

import hashlib
import json
import re
import struct
import zlib

MIN_BYTES = 256
PREVIEW = json.dumps('（完整回执需用新版查看）', ensure_ascii=False)
ANCHOR = struct.Struct('>IQ')
STRINGS = re.compile(r'"(?:[^"\\]|\\.)*"')
COLON = re.compile(r'\s*:')
TOOL_ROWS = {'工具调用', '工具结果', '本机工具', '翻记录'}
TOOL_TYPES = {'tool_use', 'tool_call', 'tool_result', 'tool_response', 'function_call', 'function_call_output',
              'command_execution', 'mcp_tool_call', 'custom_tool_call', 'custom_tool_call_output',
              'web_search_call', 'computer_call_output'}
TOOL_FIELDS = {'tool_call', 'tool_calls', 'tool_result', 'tool_results', 'tool_use_result', 'tool_result_meta'}
CONTENT_FIELDS = {'input', 'arguments', 'output', 'result', 'content', 'text', 'stdout', 'stderr', 'aggregated_output',
                  'rawOutput', 'combinedOutput', 'parsedJsonOutput', 'data', '详情', '参数', '返回', '结果'}
PRIVATE_FIELDS = {'encrypted_content', 'reasoning', 'reasoning_content', 'thinking', 'signature'}
PRIVATE_TYPES = {'reasoning', 'thinking', 'redacted_thinking', 'analysis'}
TABLES = '''
CREATE TABLE IF NOT EXISTS worklog.work_tool_text(
    id INTEGER PRIMARY KEY, digest BLOB NOT NULL UNIQUE, token TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS worklog.work_tool_refs(
    step INTEGER NOT NULL, private INTEGER NOT NULL, anchors BLOB NOT NULL,
    PRIMARY KEY(step, private)) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS worklog.work_tool_text_no_update BEFORE UPDATE ON work_tool_text
BEGIN SELECT RAISE(ABORT, 'work tool text is append-only'); END;
CREATE TRIGGER IF NOT EXISTS worklog.work_tool_text_no_delete BEFORE DELETE ON work_tool_text
BEGIN SELECT RAISE(ABORT, 'work tool text is append-only'); END;
CREATE TRIGGER IF NOT EXISTS worklog.work_tool_refs_no_update BEFORE UPDATE ON work_tool_refs
BEGIN SELECT RAISE(ABORT, 'work tool references are append-only'); END;
CREATE TRIGGER IF NOT EXISTS worklog.work_tool_refs_no_delete BEFORE DELETE ON work_tool_refs
BEGIN SELECT RAISE(ABORT, 'work tool references are append-only'); END;
'''
ARCHIVE_TABLE = '''CREATE TABLE IF NOT EXISTS receipt_text(
    id INTEGER PRIMARY KEY, digest BLOB NOT NULL UNIQUE, token BLOB NOT NULL)'''


def attach_archive(db, path):
    if not path.is_file():
        return
    db.execute('ATTACH DATABASE ? AS receipt_archive', (path.resolve().as_uri() + '?mode=ro&immutable=1',))
    if not db.execute("SELECT 1 FROM receipt_archive.sqlite_master WHERE name='receipt_text'").fetchone():
        db.execute('DETACH DATABASE receipt_archive')


def _has_archive(db):
    return any(row[1] == 'receipt_archive' for row in db.execute('PRAGMA database_list'))


def _values(node, found, protected, *, tool=False, content=False, private=False):
    if isinstance(node, dict):
        event = node.get('type')
        event = event if isinstance(event, str) else ''
        tool = tool or event in TOOL_TYPES or node.get('role') in ('tool', 'function')
        private = private or event in PRIVATE_TYPES or event.startswith('response.reasoning') or node.get('channel') == 'analysis'
        for key, value in node.items():
            _values(value, found, protected, tool=tool or key in TOOL_FIELDS,
                    content=content or key in CONTENT_FIELDS or key in TOOL_FIELDS,
                    private=private or key in PRIVATE_FIELDS)
    elif isinstance(node, list):
        for item in node:
            _values(item, found, protected, tool=tool, content=content, private=private)
    elif isinstance(node, str) and (private or tool and content) and len(node.encode('utf-8')) >= MIN_BYTES:
        (protected if private else found).add(node)


def _spans(kind, text):
    if len(text) < MIN_BYTES // 4:
        return []
    found, protected = set(), set()
    try:
        _values(json.loads(text), found, protected, tool=kind in TOOL_ROWS, content=kind in TOOL_ROWS)
    except (ValueError, RecursionError):
        return []
    tokens = {json.dumps(value, ensure_ascii=ascii_only) for value in found - protected for ascii_only in (True, False)}
    if not tokens:
        return []
    return [match for match in STRINGS.finditer(text) if match[0] in tokens and not COLON.match(text, match.end())]


def _store(db, text, spans):
    parts, anchors, seen = [], bytearray(), {}
    previous = length = 0
    archived = _has_archive(db) if spans else False
    for match in spans:
        token = match[0]
        if token not in seen:
            digest = hashlib.sha256(token.encode('utf-8')).digest()
            seen[token] = _find_or_store(db, digest, token, archived)
        if (ident := seen[token]) is not None:
            part = text[previous:match.start()]
            length += len(part)
            anchors.extend(ANCHOR.pack(length, ident))
            parts.extend((part, PREVIEW))
            length += len(PREVIEW)
            previous = match.end()
    parts.append(text[previous:])
    return ''.join(parts), anchors


def _find_or_store(db, digest, token, archived):
    if archived:
        row = db.execute('SELECT id,token FROM receipt_archive.receipt_text WHERE digest=?', (digest,)).fetchone()
        if row and zlib.decompress(row[1]).decode('utf-8') == token:
            return row[0]
        db.execute('''INSERT INTO work_tool_text(id,digest,token)
            SELECT max(coalesce((SELECT max(id) FROM work_tool_text),0),
                       coalesce((SELECT max(id) FROM receipt_archive.receipt_text),0))+1,?,?
            ON CONFLICT(digest) DO NOTHING''', (digest, token))
    else:
        db.execute('INSERT INTO work_tool_text(digest,token) VALUES(?,?) ON CONFLICT(digest) DO NOTHING',
                   (digest, token))
    ident, stored = db.execute('SELECT id,token FROM work_tool_text WHERE digest=?', (digest,)).fetchone()
    return ident if stored == token else None


def insert_step(db, kind, public, private, insert):
    values = (public, private)
    plans = [_spans(kind, text) for text in values]
    if not any(plans):
        return insert(*values)
    # The step, its anchors and first copies are committed or rolled back together.
    db.execute('SAVEPOINT work_tool_receipt')
    try:
        encoded = [_store(db, text, plan) for text, plan in zip(values, plans)]
        step = insert(*(text for text, _ in encoded))
        db.executemany('INSERT INTO work_tool_refs VALUES(?,?,?)',
                       ((step, private, anchors) for private, (_, anchors) in enumerate(encoded) if anchors))
        db.execute('RELEASE work_tool_receipt')
        return step
    except BaseException:
        db.execute('ROLLBACK TO work_tool_receipt')
        db.execute('RELEASE work_tool_receipt')
        raise


def read(db, step, private, text):
    if PREVIEW not in text:
        return text
    if not db.execute("SELECT 1 FROM worklog.sqlite_master WHERE name='work_tool_refs'").fetchone():
        return text  # A legacy record can contain the same literal as ordinary text.
    row = db.execute('SELECT anchors FROM work_tool_refs WHERE step=? AND private=?', (step, private)).fetchone()
    if not row:
        return text
    parts, seen, previous = [], {}, 0
    archived = _has_archive(db)
    local = db.execute("SELECT 1 FROM worklog.sqlite_master WHERE name='work_tool_text'").fetchone()
    for start, ident in ANCHOR.iter_unpack(row[0]):
        if start < previous or not text.startswith(PREVIEW, start):
            raise ValueError('工具回执的内容引用已损坏。')
        if ident not in seen:
            seen[ident] = _read_token(db, ident, local, archived)
        parts.extend((text[previous:start], seen[ident]))
        previous = start + len(PREVIEW)
    parts.append(text[previous:])
    return ''.join(parts)


def _read_token(db, ident, local, archived):
    row = db.execute('SELECT token FROM work_tool_text WHERE id=?', (ident,)).fetchone() if local else None
    if row:
        return row[0]
    if archived:
        row = db.execute('SELECT token FROM receipt_archive.receipt_text WHERE id=?', (ident,)).fetchone()
        if row:
            return zlib.decompress(row[0]).decode('utf-8')
    raise ValueError('工具回执缺少已存内容。')
