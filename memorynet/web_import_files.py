"""File selection, streaming drops and local export discovery for the import guide."""
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import time
import uuid

from . import chat_import, chat_sources


SECRET_NAME = re.compile(r'auth|account|credential|login|secret|token|password|api[-_ ]?key|wallet|'
                         r'账号|登录|密钥|密码', re.I)
SEARCH_SUFFIXES = chat_sources.TEXT | {'.zip'}


def _search_folders():
    home = Path.home()
    return [str(home / name) for name in ('Downloads', 'Desktop', 'OneDrive/Desktop', 'OneDrive/桌面')]


def _search_paths(folders, *, recursive=False):
    def visible(name):
        return not name.startswith('.') and not SECRET_NAME.search(name)

    for value in folders:
        root = Path(value)
        try:
            if root.resolve() != root or not root.is_dir():
                continue
        except (OSError, RuntimeError):
            continue
        for folder, dirs, files in os.walk(root):
            dirs[:] = [name for name in dirs if visible(name) and not (Path(folder) / name).is_junction()]
            if not recursive and len(Path(folder).relative_to(root).parts) >= 2:
                dirs.clear()
            for name in files:
                path = Path(folder) / name
                if visible(name) and path.suffix.lower() in SEARCH_SUFFIXES:
                    yield path


def _find_exports(search, identities, owner, cancel=None):
    """Use the import parser and match metadata or message text locally."""
    files, found = [], {}
    for count, path in enumerate(_search_paths(search['folders'], recursive=bool(search.get('custom')))):
        if cancel and cancel.is_set():
            break
        if count >= 400 or len(files) >= 6 or len(found) >= 500:
            break
        try:
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or path.resolve() != path or not info.st_size):
                continue
            source = (path.name, str(path))
            items, _ = chat_sources.inspect([source], identities, companion=owner)
        except (OSError, RuntimeError, ValueError):
            continue
        platform = search.get('platform')
        matches = {row['id'] for term in search['terms'] or ['']
                   for row in chat_sources.preview(items, [], query=term)['conversations']
                   if not platform or row['source'] == platform
                   or platform in ('wechat', 'qq') and row['source'] == 'generic' and term}
        if matches - found.keys():
            picked = [(key, dict(item, _input=len(files))) for key, item in items.items()
                      if key in matches and key not in found]
            found.update(picked[:500 - len(found)])
            files.append(source)
    return files, found


def choose_search_folder(app):
    folder = app.native('folder', '选择要搜索的文件夹')
    return str(Path(folder).resolve(strict=True)) if folder else ''


SOURCE_NAME = re.compile(r'welcome-drop-[0-9a-f]{32}[.]input')


def staged_names(spaces, files):
    return [Path(source).name for _, source in files if isinstance(source, str)
            and Path(source).parent == spaces.root and SOURCE_NAME.fullmatch(Path(source).name)]


def post_drop(handler, app, length, query):
    handler.close_connection = True
    try:
        item = receive_drop(app, handler.rfile, length, query)
    except (OSError, ValueError) as exc:
        return handler._send(400, {'error': str(exc)})
    return handler._send(200, item)


def receive_drop(app, stream, length, query):
    space, name, stage_id = ((query.get(key) or [''])[0] for key in ('space', 'name', 'stage'))
    path = PureWindowsPath(name)
    if (length <= 0 or path.name != name or path.suffix.lower() not in SEARCH_SUFFIXES
            or name.startswith('.') or SECRET_NAME.search(path.stem)):
        raise ValueError('请选择有效的聊天导出文件（JSON、JSONL、TXT、CSV 或 ZIP）。')

    def current(room):
        guide = room.spaces.creation() if room.spaces and room is app.view else None
        if (not guide or guide.get('deferred') or guide.get('page') not in ('files', 'extra_files')
                or stage_id not in (guide.get('pending_import'), guide.get('pending_card')) or not stage_id):
            raise ValueError('导入窗口已变化，请重新选择文件。')
        return room.spaces.root

    with app.request_space(space) as room:
        manager = chat_import._manager(app)
        root = current(room)
    key = uuid.uuid4().hex
    target = root / f'welcome-drop-{key}.input'
    try:
        with target.open('xb') as output:
            remaining = length
            while remaining:
                data = stream.read(min(remaining, 1024 * 1024))
                if not data:
                    raise ValueError('文件没有完整传入，请重新拖放。')
                output.write(data)
                remaining -= len(data)
        with app.request_space(space) as room, manager.lock:
            if current(room) != root:
                raise ValueError('导入窗口已变化，请重新选择文件。')
            vars(manager).setdefault('picked', {})[key] = ((name, str(target)), time.monotonic() + chat_import.STAGE_SECONDS)
        return {'name': name, 'pick': key}
    except BaseException:
        target.unlink(missing_ok=True)
        raise
