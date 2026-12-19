"""Find sendable stickers inside the member's already-archived imports."""
import hashlib
import io
import json
import sqlite3
import zipfile

from . import attachments, chat_archive
from .protect import data_protector

_ARCHIVE_ERRORS = (OSError, ValueError, KeyError, RuntimeError, zipfile.BadZipFile)


def _extension(raw):
    if raw.startswith((b'GIF87a', b'GIF89a')) and len(raw) >= 13:
        return '.gif'
    if raw.startswith(b'RIFF') and raw[8:16] in (b'WEBPVP8 ', b'WEBPVP8L', b'WEBPVP8X'):
        return '.webp'
    if len(raw) >= 24:
        try:
            return '.' + attachments.image_kind(raw)
        except ValueError:
            pass
    return ''


def _references(db, chat, packed):
    lines = {row[0] for row in db.execute(
        "SELECT l.line FROM external_lines l LEFT JOIN external_holdout h USING(chat,line) "
        "WHERE l.chat=? AND l.role='self' AND h.line IS NULL", (chat,))}
    with zipfile.ZipFile(io.BytesIO(data_protector().open(packed))) as archive:
        record, = json.loads(archive.read('import.json'))['conversations']
        seen = set()
        for line, row in enumerate(record['messages'], 1):
            if line not in lines:
                continue
            for ref in row['media']:
                path = ref.get('path')
                if not path or path in seen or ref.get('status') or not (ref.get('kind') == 'sticker'
                                                      or ref['name'].lower().endswith('.webp-sticker')):
                    continue
                seen.add(path)
                if archive.getinfo(path).file_size > attachments.ZIP_ENTRY:
                    continue
                raw = archive.read(path)
                if ext := _extension(raw):
                    yield ('导入表情' + hashlib.sha256(raw).hexdigest()[:16], ext, path)


class ImportedStickers:
    def __init__(self, store, member, archive=None):
        self.store, self.member, self.archive = store, member, archive

    def _direct(self, name=None):
        if self.archive and self.archive.is_file():
            try:
                return chat_archive.stickers(self.archive, self.member, name)
            except (sqlite3.Error, *_ARCHIVE_ERRORS):
                pass

    def names(self):
        with self.store.lock:
            db = self.store.db
            pending = db.execute(
                'SELECT p.chat FROM external_chat_packages p JOIN external_chats c ON c.id=p.chat '
                "WHERE c.member=? AND NOT EXISTS(SELECT 1 FROM external_sticker_refs r WHERE r.chat=p.chat AND r.name='')",
                (self.member,)).fetchall()
            for (chat,) in pending:
                packed, = db.execute('SELECT data FROM external_chat_packages WHERE chat=?', (chat,)).fetchone()
                try:
                    refs = list(_references(db, chat, packed))
                except _ARCHIVE_ERRORS:
                    continue
                db.executemany('INSERT OR IGNORE INTO external_sticker_refs VALUES(?,?,?,?)',
                               ((chat, name, ext, path) for name, ext, path in [*refs, ('', '', '')]))
            names = [name for (name,) in db.execute(
                "SELECT DISTINCT r.name FROM external_sticker_refs r JOIN external_chats c ON c.id=r.chat "
                "WHERE c.member=? AND r.name<>''", (self.member,))]
        return sorted(set(names).union(self._direct() or ()))

    def file(self, name):
        if not name.startswith('导入表情'):
            return None
        if direct := self._direct(name):
            return direct
        if name not in self.names():
            return None
        with self.store.lock:
            row = self.store.db.execute(
                'SELECT r.ext,r.path,p.data FROM external_sticker_refs r JOIN external_chats c ON c.id=r.chat '
                'JOIN external_chat_packages p ON p.chat=r.chat WHERE c.member=? AND r.name=? ORDER BY r.chat LIMIT 1',
                (self.member, name)).fetchone()
        if row:
            try:
                with zipfile.ZipFile(io.BytesIO(data_protector().open(row['data']))) as archive:
                    return name + row['ext'], archive.read(row['path'])
            except _ARCHIVE_ERRORS:
                pass
        return None
