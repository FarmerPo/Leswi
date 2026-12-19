"""Which body each member has in the yard: one table, member id -> body file (user 2026-11-07).

Nothing is guessed from a file name. Until the user changes a body or imports a character, the table is DEFAULTS;
assign() writes the whole table to the data folder and from then on that file is the table.
A .bbmodel is read from yard/codex_sf/, a .vrm from yard/ (where dyn.html loads them).
"""
import json
import os
import re
import tempfile
import threading

FILENAME = 'yard-bodies.json'
MAX_BYTES = 16 * 1024
DEFAULTS = {'claude': 'Claude_v5f.bbmodel', 'codex': 'Codex_v4p_kf.bbmodel',
            'gpt': 'GPT_priest_sf.bbmodel', 'deepseek': 'DeepSeek_v3p_rf.bbmodel'}
_LOCK = threading.Lock()
_BODY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\.(bbmodel|vrm)', re.ASCII)
_MEMBER = re.compile(r'[A-Za-z0-9][A-Za-z0-9_:-]{0,63}', re.ASCII)


def _validate(table):
    if not isinstance(table, dict):
        raise ValueError('身体对应表格式不正确。')
    for member, body in table.items():
        if not isinstance(member, str) or not _MEMBER.fullmatch(member):
            raise ValueError('身体对应表里的成员不正确。')
        if not isinstance(body, str) or not _BODY.fullmatch(body) or '..' in body:
            raise ValueError('身体文件名不正确。')
    return table


def read(folder):
    """The whole table: the saved one, or DEFAULTS before anything was changed."""
    with _LOCK:
        try:
            with (folder / FILENAME).open('rb') as stream:
                raw = stream.read(MAX_BYTES + 1)
        except FileNotFoundError:
            return dict(DEFAULTS)
    if len(raw) > MAX_BYTES:
        raise ValueError('身体对应表太大。')
    try:
        table = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeError) as exc:
        raise ValueError('身体对应表格式不正确。') from exc
    return _validate(table)


def assign(folder, member, body):
    """Give one member a body (body None: she has none, so she is not placed in the yard). Returns the new table."""
    table = read(folder)
    if body is None:
        table.pop(member, None)
    else:
        table[member] = body
    data = json.dumps(_validate(table), ensure_ascii=False, separators=(',', ':'))
    with _LOCK:
        folder.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=folder,
                                             prefix='yard-bodies-', suffix='.tmp', delete=False) as stream:
                temp = stream.name
                stream.write(data)
            os.replace(temp, folder / FILENAME)
        finally:
            if temp and os.path.exists(temp):
                os.unlink(temp)
    return table


def body_path(yard, body):
    """Where dyn.html loads this body from, under the yard folder."""
    return yard / 'codex_sf' / body if body.endswith('.bbmodel') else yard / body


def roster(folder, yard, members, label):
    """The members to place, in order: [{member, name, body}]. A member with no body in the table, or whose file is
    missing, is left out (never given someone else's body)."""
    table = read(folder)
    return [{'member': m, 'name': label(m), 'body': table[m]} for m in members
            if m in table and body_path(yard, table[m]).is_file()]
