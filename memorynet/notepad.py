"""The user's own notepad (user decision 2026-11-25, built 2026-11-26): what she jots down, text and screenshots, at
the bottom of the right column. One notepad for the whole window, every space shares it. Only for her: it never goes
into a round and no tool hands it out; GPT's and DeepSeek's file tools refuse the folder (gpt_tools._secret). Claude
and Codex read with their own official tools, which Leswi does not filter, so this is "never sent", not sealed.

notepad/notes.json holds [{id, text, images: [file names], at, updated}], newest first; the pictures sit beside it in
notepad/images/. Deleting a note deletes its pictures, only after the notes saved. Nothing is cut short: too long or
too many pictures is refused whole, and a notes.json that cannot be read stops every write instead of starting over.
"""
import base64
import json
import os
import re
import secrets
import threading
import time

from .paths import data_dir

TEXT_MAX = 20000
IMAGE_MAX = 10 * 1024 * 1024
IMAGES_PER_NOTE = 12
KINDS = {b'\x89PNG': ('png', 'image/png'), b'\xff\xd8\xff': ('jpg', 'image/jpeg'), b'GIF8': ('gif', 'image/gif'),
         b'RIFF': ('webp', 'image/webp')}
_NAME = re.compile(r'[a-f0-9]{24}\.(png|jpg|gif|webp)')
_LOCK = threading.Lock()
# Bumped on every write, under _LOCK, and sent with every reply: the page compares it, not the order it asked in, to
# tell which list is newer (a request sent later can be answered from an earlier state). Starts from the clock in
# microseconds so a restarted app never counts below a page still open; stays well inside a JS number.
_REV = [time.time_ns() // 1000]


def _folder():
    return data_dir() / 'notepad'


def _read():
    """First use (no file yet) is an empty notepad; a file that is there but unreadable is an error, never [] (an
    empty list written back would replace everything she wrote)."""
    file = _folder() / 'notes.json'
    if not file.exists():
        return []
    try:
        notes = json.loads(file.read_text(encoding='utf-8'))
    except (OSError, ValueError) as e:
        raise RuntimeError(f'记事本文件读不出来（{file}），先不往里写，免得把原来的盖掉。') from e
    if not isinstance(notes, list):
        raise RuntimeError(f'记事本文件内容不对（{file}），先不往里写，免得把原来的盖掉。')
    return [n for n in notes if isinstance(n, dict) and isinstance(n.get('id'), str)]


def _text(body):
    text = str(body.get('text') or '')
    if len(text) > TEXT_MAX:
        raise ValueError(f'一条最多 {TEXT_MAX} 字，现在是 {len(text)} 字，没存。分成几条记吧。')
    return text


def _write(notes):
    folder = _folder()
    folder.mkdir(parents=True, exist_ok=True)
    temp = folder / ('notes.' + secrets.token_hex(8) + '.tmp')
    try:
        temp.write_text(json.dumps(notes, ensure_ascii=False, indent=1), encoding='utf-8')
        os.replace(temp, folder / 'notes.json')
    finally:
        temp.unlink(missing_ok=True)


def _kind(raw):
    for head, kind in KINDS.items():
        if raw.startswith(head) and (head != b'RIFF' or raw[8:12] == b'WEBP'):
            return kind
    return None


def _save_image(data):
    """A pasted or picked picture (base64, a data: URL is fine) -> its file name."""
    text = str(data or '')
    raw = base64.b64decode(text.split(',', 1)[1] if text.startswith('data:') else text, validate=False)
    if not raw or len(raw) > IMAGE_MAX:
        raise ValueError('图片太大了（最多 10 MB）。' if raw else '图片是空的。')
    kind = _kind(raw)
    if kind is None:
        raise ValueError('只能放 PNG、JPG、GIF、WebP 图片。')
    name = secrets.token_hex(12) + '.' + kind[0]
    folder = _folder() / 'images'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(raw)
    return name


def _drop_images(names):
    for name in names:
        if _NAME.fullmatch(str(name)):
            (_folder() / 'images' / name).unlink(missing_ok=True)


def image(name):
    """(bytes, mime) of one picture, for the page."""
    if not _NAME.fullmatch(name):
        raise KeyError('没有这张图。')
    file = _folder() / 'images' / name
    if not file.is_file():
        raise KeyError('这张图已经删掉了。')
    raw = file.read_bytes()
    return raw, (_kind(raw) or ('', 'application/octet-stream'))[1]


def _find(notes, nid):
    found = next((n for n in notes if n['id'] == nid), None)
    if found is None:
        raise KeyError('这条已经不在了。')
    return found


def act(body):
    """One request from the page: {op: list | add | edit | delete | add_image | drop_image, ...} -> {notes, rev}; rev
    is the write count the notes were read at, so a reply with a higher rev holds every change of a lower one."""
    op = body.get('op', 'list')
    with _LOCK:
        notes = _read()
        if op == 'list':
            return {'notes': notes, 'rev': _REV[0]}
        now = time.strftime('%Y-%m-%d %H:%M')
        new, gone = [], []  # pictures written this time / to remove once the notes are saved
        try:
            if op == 'add':
                text = _text(body)
                pictures = body.get('images') or []
                if len(pictures) > IMAGES_PER_NOTE:
                    raise ValueError(f'一条最多放 {IMAGES_PER_NOTE} 张图，现在是 {len(pictures)} 张，没存。')
                for d in pictures:
                    new.append(_save_image(d))
                if not text.strip() and not new:
                    raise ValueError('写点字或放张图再记。')
                notes.insert(0, {'id': secrets.token_hex(8), 'text': text, 'images': new, 'at': now, 'updated': now})
            elif op == 'edit':
                note = _find(notes, body.get('id'))
                note.update(text=_text(body), updated=now)
            elif op == 'add_image':
                note = _find(notes, body.get('id'))
                if len(note.get('images') or []) >= IMAGES_PER_NOTE:
                    raise ValueError(f'一条最多放 {IMAGES_PER_NOTE} 张图。')
                new.append(_save_image(body.get('image')))
                note['images'] = (note.get('images') or []) + new
                note['updated'] = now
            elif op == 'drop_image':
                note = _find(notes, body.get('id'))
                name = str(body.get('name') or '')
                if name in (note.get('images') or []):
                    note['images'].remove(name)
                    gone.append(name)
                    note['updated'] = now
            elif op == 'delete':
                note = _find(notes, body.get('id'))
                notes.remove(note)
                gone += note.get('images') or []
            else:
                raise ValueError('记事本没有这个操作。')
            _write(notes)
        except Exception:  # not saved: the pictures written for it go, the ones it would have removed stay
            _drop_images(new)
            raise
        _REV[0] = max(_REV[0] + 1, time.time_ns() // 1000)
        _drop_images(gone)
        return {'notes': notes, 'rev': _REV[0]}
