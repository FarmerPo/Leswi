"""Plain image storage and recovery of portraits sealed by the test build."""
import json
import os
from pathlib import Path
import re
import tempfile
import zlib

from .protect import MAGIC, data_protector, sealed

REFERENCE_PHOTO = re.compile(r'[0-9]+\.(?:jpg|png)')
IMAGE_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.gif', '.webp')


def read(path):
    return data_protector().open(path.read_bytes())


def write(path, raw, *, staging=None):
    fd, name = tempfile.mkstemp(prefix='.private-image-', dir=staging or path.parent)
    pending = Path(name)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
        if pending.read_bytes() != raw:
            raise OSError('图片保存校验失败。')
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def persona_avatar(folder):
    folder = Path(folder)
    if folder.is_symlink() or folder.is_junction() or (folder / 'plugin.json').is_symlink():
        return None
    try:
        info = json.loads((folder / 'plugin.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(info, dict) or info.get('type') != 'persona':
        return None
    name = info.get('avatar', 'avatar.png')
    if (isinstance(name, str) and not any(mark in name for mark in ('/', '\\', ':'))
            and Path(name).suffix.lower() in IMAGE_EXTENSIONS):
        path = folder / name
        if not path.is_symlink() and path.is_file():
            return path
    return None


def restore_legacy_images(root, lives, on_error):
    avatars = root / 'avatars'
    plugins = root / 'plugins'
    albums = [root / space['folder'] / 'reference-photos' for space in lives if space.get('life') == 'single']
    for folder in (avatars, plugins, *albums):
        try:
            if not folder.is_dir() or folder.resolve() != root.resolve() / folder.relative_to(root):
                continue
            for item in folder.iterdir():
                if item.is_symlink() or item.is_junction():
                    continue
                if folder == plugins:
                    path = persona_avatar(item)
                elif item.is_file() and (item.suffix.lower() in IMAGE_EXTENSIONS if folder == avatars
                                         else REFERENCE_PHOTO.fullmatch(item.name)):
                    path = item
                else:
                    continue
                if path:
                    try:
                        with path.open('rb') as stream:
                            head = stream.read(len(MAGIC))
                            if not sealed(head):
                                continue
                            raw = data_protector().open(head + stream.read())
                        # An interrupted restore must not add a file to the plugin approval digest.
                        write(path, raw, staging=root)
                    except (OSError, ValueError, RuntimeError, zlib.error) as exc:
                        on_error('有一张旧头像或参考照片未能还原：' + str(exc))
        except (OSError, ValueError) as exc:
            on_error('无法检查旧头像或参考照片：' + str(exc))
