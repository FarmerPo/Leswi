"""File-card metadata and safe, in-memory HTTP responses (window layer)."""
import mimetypes
import hmac
import os
import pathlib
import re
import subprocess
import tempfile
import threading
import time
import urllib.parse

from . import attachments, chapters, life_voice

TEXT = attachments.TEXT | {'.markdown'}
OFFICE = {'.docx', '.xlsx', '.pptx'}
# Sounds the window can play itself; Windows' own type table misses some of these, so the type is set here.
AUDIO = {'.wav': 'audio/wav', '.mp3': 'audio/mpeg', '.ogg': 'audio/ogg', '.opus': 'audio/ogg',
         '.m4a': 'audio/mp4', '.aac': 'audio/aac', '.flac': 'audio/flac'}
SYSTEM_OPEN = (attachments.SHOWN | set(attachments.VIDEOS) | attachments.DOCUMENTS
               | {'.xls', '.ods', '.ppt', '.odp', '.txt', '.log', '.md', '.markdown', '.csv',
                  '.json', '.xml', '.html', '.htm', '.gif', '.webp', '.bmp', '.tif', '.tiff'})
PREVIEW_BYTES = 256 * 1024
CACHE_NAME = 'opened-files'
KEEP_OPEN_DAYS = 7
_cache_lock = threading.Lock()
_kept_name = re.compile(r'(\d+)_(\d+)_(.+)\.mna')
_copy_folder_name = re.compile(r'\d+_\d+')


def _download_key(token, path, space):
    # The drag can expose a ticket for this one file to its recipient, never the window credential.
    return hmac.digest(token.encode(), (path + '\n' + space).encode(), 'sha256').hex()


def download_allowed(token, path, query):
    if not re.fullmatch(r'/api/file/\d+/\d+', path) or set(query) != {'download', 'space', 'file_key'}:
        return False
    key, space = query['file_key'], query['space']
    return (query['download'] == ['1'] and len(key) == len(space) == 1 and
            bool(re.fullmatch(r'[a-f0-9]{64}', key[0])) and
            hmac.compare_digest(key[0], _download_key(token, path, space[0])))


def preview_kind(item):
    suffix = pathlib.Path(item['name']).suffix.lower()
    if item['image'] or suffix in {'.gif', '.webp', '.bmp', '.ico'}:
        return 'image'
    if suffix in {'.html', '.htm'}:
        return 'html'
    if suffix == '.pdf':
        return 'pdf'
    if suffix in OFFICE:
        return 'office'
    if suffix in AUDIO:
        return 'audio'
    return 'text' if suffix in TEXT or not suffix else ''


def _display_name(chat, name):
    match = re.fullmatch(r'导入表情[0-9a-f]{16}(\.(?:png|jpe?g|gif|webp))', name) if chat.in_life() else None
    return '表情' + match[1] if match else name


def describe(chat, original_id, token):
    out = []
    space = urllib.parse.quote(chat.space_id, safe='')
    try:
        voice_paths = life_voice.media_paths(chat, original_id, ('txt', 'wav'))
        note = voice_paths.get('txt')
        caption = life_voice.open_media(note) if note else None
        playable = 'wav' in voice_paths
        if caption or playable:
            out.append({'name': '语音', 'image': False, 'preview': 'voice', 'original': original_id,
                        'index': 0, 'caption': caption.decode('utf-8') if caption else '',
                        'url': f'/api/file/{original_id}/0?t={token}&space={space}' if playable else ''})
    except (OSError, ValueError, RuntimeError):
        pass
    for item in chat.files_for(original_id):
        path = f"/api/file/{original_id}/{item['index']}"
        url = f'{path}?t={token}&space={space}'
        download_url = f'{path}?space={space}&download=1&file_key={_download_key(token, path, chat.space_id)}'
        try:
            _name, raw = chat.read_file(original_id, item['index'])
            size = len(raw)
        except (OSError, KeyError, ValueError):
            size = None
        system_open = pathlib.Path(item['name']).suffix.lower() in SYSTEM_OPEN
        row = dict(item, name=_display_name(chat, item['name']), url=url, download_url=download_url, original=original_id, size=size,
                   preview=preview_kind(item), system_open=system_open)
        if chat.in_life() and item['index'] == 1 and (member := chat._photo_owner(chat.net, original_id)):
            row.update(life_photo=True, liked=f'{chat.space_id}/{original_id}' in chat.pulse.photo_likes(member))
        out.append(row)
    return out


def history(chat, query, token):
    lane = query.get('lane', [''])[0]
    before = int(query.get('before', ['0'])[0])
    ids = set()
    for path in (chat.net.folder / 'attachments').glob('*.mna'):
        match = _kept_name.fullmatch(path.name)
        if match and (not before or int(match[1]) < before):
            ids.add(int(match[1]))
    ids = sorted(ids, reverse=True)
    rows = []
    for offset in range(0, len(ids), 100):
        batch = ids[offset:offset + 100]
        sql = 'SELECT id, created, lane FROM originals WHERE id IN (' + ','.join('?' for _ in batch) + ')'
        if lane:
            sql += ' AND lane=?'
            batch.append(lane)
        if not chat.developer_mode():
            sql += ' AND session!=?'
            batch.append(chapters.PRIVATE)
        with chat.net.lock:
            rows.extend(chat.net.db.execute(sql + ' ORDER BY id DESC', batch).fetchall())
        if len(rows) > 30:
            break
    return {'items': [dict(row, files=describe(chat, row['id'], token)) for row in rows[:30]],
            'before': rows[29]['id'] if len(rows) > 30 else None}


def _require_visible(chat, original):
    with chat.net.lock:
        row = chat.net.db.execute('SELECT session FROM originals WHERE id=?', (original,)).fetchone()
    if not row or (row['session'] == chapters.PRIVATE and not chat.developer_mode()):
        raise KeyError('没有这个文件。')


def _cache_folder(folder):
    cache = folder / CACHE_NAME
    if cache.is_symlink() or cache.is_junction():
        raise ValueError('临时文件夹指向别处，无法打开文件。')
    return cache


def tidy(chat, now=None):
    cutoff = (time.time() if now is None else now) - KEEP_OPEN_DAYS * 86400
    folders = {chat.net.folder}
    if chat.spaces:
        folders.update(chat.spaces.root / space['folder'] for space in chat.spaces.all())
    with _cache_lock:
        for folder in folders:
            try:
                for path in _cache_folder(folder).iterdir():
                    try:
                        if path.is_symlink() or path.is_junction():
                            continue
                        bundle = bool(_copy_folder_name.fullmatch(path.name)) and path.is_dir()
                        for file in path.iterdir() if bundle else (path,):
                            if not file.is_symlink() and file.is_file() and file.stat().st_mtime <= cutoff:
                                file.unlink()
                        if bundle and not any(path.iterdir()):
                            path.rmdir()
                    except OSError:
                        continue  # An open document gets another chance next hour.
            except (OSError, ValueError):
                continue


def _copy_for_shell(chat, original, index, opening, *, preserve_name=False):
    item = next((item for item in chat.files_for(original) if item['index'] == index), None)
    if item is None:
        raise KeyError('没有这个文件。')
    name = _display_name(chat, item['name'])
    if opening and pathlib.Path(name).suffix.lower() not in SYSTEM_OPEN:
        raise ValueError('此格式可能运行代码，请另存为或在文件夹中查看。')
    cache = _cache_folder(chat.net.folder)
    cache.mkdir(exist_ok=True)
    filename = attachments.safe_name(name).rstrip('. ') or 'file'
    if preserve_name:
        if os.name == 'nt' and os.path.isreserved(filename):
            raise ValueError('Windows 不支持这个文件名，请换一个名称另存为。')
        cache = cache / f'{original}_{index}'
        if cache.is_symlink() or cache.is_junction():
            raise ValueError('临时文件夹指向别处，无法复制文件。')
        cache.mkdir(exist_ok=True)
    else:
        filename = f'{original}_{index}_{filename}'
    path = cache / filename
    if path.is_symlink() or path.is_junction():
        raise ValueError('临时文件指向别处，无法打开文件。')
    if not path.is_file():
        _, raw = chat.read_file(original, index)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=cache, delete=False) as stream:
                temp = pathlib.Path(stream.name)
                stream.write(raw)
            os.replace(temp, path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
    return path


def _renew_copy(path):
    try:
        os.utime(path)
    except PermissionError:
        pass  # The default app may already have the copy open.


def drag_copy(chat, original, index):
    original, index = int(original), int(index)
    _require_visible(chat, original)
    with _cache_lock:
        path = _copy_for_shell(chat, original, index, False, preserve_name=True)
        _renew_copy(path)
        return path


def action(app, kind, body):
    original, index = int(body['original']), int(body['index'])
    chat = app.chat
    _require_visible(chat, original)
    if kind == 'save_file':
        name, raw = chat.read_file(original, index)
        path = app.native('save_as', _display_name(chat, name))
        if not path:
            return {'ok': False}
        destination = pathlib.Path(path)
        if destination.resolve().is_relative_to((chat.net.folder / CACHE_NAME).resolve()):
            raise ValueError('请选择临时文件夹以外的位置另存为。')
        destination.write_bytes(raw)
        return {'ok': True, 'path': path}
    with _cache_lock:
        path = _copy_for_shell(chat, original, index, kind == 'open_file', preserve_name=kind == 'copy_file')
        if kind in ('open_file', 'copy_file'):
            _renew_copy(path)
        if kind == 'copy_file':
            try:
                subprocess.run(
                    ['powershell.exe', '-NoProfile', '-NonInteractive', '-STA', '-Command',
                     'Set-Clipboard -LiteralPath $env:LESWI_CLIPBOARD_FILE -ErrorAction Stop'],
                    env=dict(os.environ, LESWI_CLIPBOARD_FILE=str(path)), check=True, capture_output=True,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=10)
            except (OSError, subprocess.SubprocessError) as exc:
                raise ValueError('系统未能复制这个文件，请重试或另存为。') from exc
        elif kind == 'open_file':
            try:
                os.startfile(str(path))
            except OSError as exc:
                raise ValueError('系统无法用默认软件打开此文件，可以另存为。') from exc
        else:
            subprocess.Popen(['explorer.exe', '/select,' + str(path)])
    return {'ok': True}


def imported(name, data):
    """An imported chat's picture or voice, shown inline in her window and never run as a page."""
    kind = mimetypes.guess_type(name)[0] or 'application/octet-stream'
    for magic, sniffed in ((b'\xff\xd8\xff', 'image/jpeg'), (b'\x89PNG', 'image/png'), (b'GIF8', 'image/gif')):
        if data.startswith(magic):
            kind = sniffed
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        kind = 'image/webp'
    if not kind.startswith(('image/', 'audio/')) or kind == 'image/svg+xml':
        kind = 'application/octet-stream'
    return data, kind, {'Content-Security-Policy': "sandbox; default-src 'none'", 'X-Content-Type-Options': 'nosniff',
                        'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'}


def audio_range(data, kind, headers, requested):
    """Serve a single byte range so the browser can seek within a voice message."""
    headers = {**headers, 'Accept-Ranges': 'bytes'}
    match = re.fullmatch(r'bytes=([0-9]{0,20})-([0-9]{0,20})', requested)
    if not match or not any(match.groups()):
        return 200, data, kind, headers
    left, right = match.groups()
    size = len(data)
    if left:
        start, end = int(left), min(size - 1, int(right)) if right else size - 1
    else:
        start, end = max(0, size - int(right)), size - 1
    if start > end:
        return 416, b'', kind, {**headers, 'Content-Range': f'bytes */{size}'}
    return 206, data[start:end + 1], kind, {**headers, 'Content-Range': f'bytes {start}-{end}/{size}'}


def response(chat, original, index, query):
    original, index = int(original), int(index)
    _require_visible(chat, original)
    if index == 0:
        raw = life_voice.read(chat, original, 'wav')
        if not raw:
            raise KeyError('没有这条语音。')
        return raw, 'audio/wav', {'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store'}
    name, data = chat.read_file(original, index)
    suffix = pathlib.Path(name).suffix.lower()
    kind = {'.svg': 'image/svg+xml', '.pdf': 'application/pdf', '.webp': 'image/webp', **AUDIO}.get(suffix) or mimetypes.guess_type(name)[0] or 'application/octet-stream'
    if kind.startswith('image/') and data.startswith(b'\xff\xd8\xff'):
        kind = 'image/jpeg'
    if query.get('preview') == ['office']:
        from .office_preview import document
        if suffix not in OFFICE:
            raise ValueError('这个文件不是可预览的 Office 格式。')
        return document(suffix, data), 'application/json; charset=utf-8', {'X-Content-Type-Options': 'nosniff'}
    if query.get('preview') == ['pdf']:
        page = int(query.get('page', ['1'])[0])
        if suffix != '.pdf' or page < 1:
            raise ValueError('PDF 文件或页码不正确。')
        with tempfile.TemporaryDirectory(prefix='leswi-pdf-preview-') as folder:
            path = pathlib.Path(folder) / 'document.pdf'
            path.write_bytes(data)
            total, [(_, picture, _)] = attachments.pdf_pages(path, [page], folder)
        return picture, 'image/png', {'X-Leswi-PDF-Pages': str(total), 'X-Content-Type-Options': 'nosniff'}
    if query.get('preview') == ['text']:
        if suffix and suffix not in TEXT and suffix != '.htm':
            raise ValueError('这个文件不能按文字预览，请打开或另存为。')
        sample = data[:PREVIEW_BYTES]
        try:
            text = attachments.decode(sample)
        except ValueError:
            # A bounded preview can end in the middle of an otherwise valid character.
            text = attachments.decode(sample[:-4]) if len(data) > PREVIEW_BYTES else attachments.decode(data)
        if len(data) > PREVIEW_BYTES:
            text += '\n\n（预览仅显示前 256 KB，完整内容请打开或另存为。）'
        data, kind = text.encode('utf-8'), 'text/plain; charset=utf-8'
    elif suffix in TEXT or kind.startswith('text/'):
        # Without a charset the browser guesses the system code page (GBK) and garbles UTF-8.
        try:
            data.decode('utf-8')
            charset = 'utf-8'
        except UnicodeError:
            charset = 'gb18030'
        kind += '; charset=' + charset
    disposition = 'attachment' if query.get('download') == ['1'] else 'inline'
    return data, kind, {
        'Content-Disposition': disposition + "; filename*=UTF-8''" + urllib.parse.quote(_display_name(chat, name), safe=''),
        'Content-Security-Policy': "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:",
        'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'}
