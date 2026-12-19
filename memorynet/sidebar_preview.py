"""Read-only companion sidebar summaries, never member memory context or delivery acknowledgements."""
import datetime
import re
import sqlite3

from . import attachments, chapters, imported_transcript
from .gallery import Gallery
from .net import MemoryNet
from .notes import hide_internals, strip_tool_calls


EMPTY = {'preview': '', 'latest_at': 0}


def _stamp(value):
    try:
        moment = datetime.datetime.fromisoformat(value)
        return (moment if moment.tzinfo else moment.replace(tzinfo=datetime.timezone.utc)).timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return 0


def _summary(text, image=False, file=False):
    if image:
        return '【图片】'
    if file and (not text.strip() or text.startswith(attachments.ALONE)):
        return '【附件】'
    text = hide_internals(strip_tool_calls(text))
    text = re.sub(r'!\[[^\]]*\]\([^)]*\)', '【图片】', text)
    text = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', text)
    return ' '.join(text.split())[:160]


def latest(net, gallery=None):
    """Only delivered public messages; not drafts, private reasoning or queued bubbles."""
    with net.lock:
        rows = net.db.execute("SELECT id, created FROM originals WHERE speaker IN ('user','ai') AND session!=? "
                              'ORDER BY id DESC', (chapters.PRIVATE,))
        for row in rows:
            original = net.care_original(row['id'])
            if not original:
                continue
            kept = list((net.folder / 'attachments').glob(f"{row['id']}_*.mna"))
            image = any(p.name.lower().removesuffix('.mna').endswith(('.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg')) for p in kept)
            image = image or bool(gallery and gallery.for_reply(row['id']))
            text = _summary(original['text'], image=image, file=bool(kept))
            if text:
                return {'preview': text, 'latest_at': _stamp(original['created'])}
        # A newly imported companion may have opening history but no live reply yet.
        items = imported_transcript.items(net)['items']
        if items:
            item = items[-1]
            return {'preview': _summary(item['text'], image=any(m['kind'] == 'image' for m in item['media']),
                                        file=bool(item['media'])), 'latest_at': _stamp(item['sent_at'])}
    return dict(EMPTY)


def for_space(app, chat, space):
    """Closed chats use a read-only snapshot; rendering never starts rooms or marks unread as read."""
    folder = chat.spaces.folder(space['id'])
    room = app.open_room(space['id'])
    opened = room is not None and not room.net.closed
    files = [folder / n for n in ('net.db', 'net.db-wal', 'net.mnc', 'gallery/index.mns', 'attachments')]
    def file_stamp(path):
        try:
            stat = path.stat()
            return None if path.name.endswith('-wal') and not stat.st_size else (stat.st_mtime_ns, stat.st_size)
        except OSError:
            return None
    def fingerprint():
        signature = tuple(file_stamp(p) for p in files)
        if opened:
            signature += (id(room.net), room.net.db.total_changes, getattr(room.net, 'life_delivery_revision', 0))
        return signature
    signature = fingerprint()
    cache = getattr(app, '_sidebar_previews', None)
    if cache is None:
        cache = app._sidebar_previews = {}
    key = str(folder)
    if key in cache and cache[key][0] == signature:
        return dict(cache[key][1])
    if not opened and not any(p.is_file() for p in files[:3]):
        return dict(EMPTY)
    snapshot = None
    try:
        net = room.net if opened else (snapshot := MemoryNet(folder, protector=chat.net.protector, read_only=True))
        gallery = room.gallery if opened else Gallery(folder / 'gallery', net.protector)
        result = latest(net, gallery)
    except (OSError, ValueError, KeyError, sqlite3.DatabaseError):
        # One damaged room must not prevent navigating the rest; do not cache a transient read failure.
        return dict(EMPTY)
    finally:
        if snapshot is not None:
            snapshot.close()
    cache[key] = (signature, result)
    return dict(result)
