"""WeChat image resource joins from step-one probe (work3624; attachment8726-1).

Caller supplies selected MediaRefs (wechat_media_refs), checkpointed plaintext
message_resource/hardlink DBs, ONE authorized account root and optional image keys.
No process access, key discovery, import, network, persistent storage or analysis.
The caller binds DB/account ownership; schema and directory names cannot prove it.
"""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import sqlite3

from . import chat_media as media


def _schema(db, tables):
    # Joins name only `rowid`, so only a column called that can redirect them. WeChat 4's own
    # image_hardlink_info_v4 declares a `_rowid_` column, which must not reject the table.
    for table, required in tables:
        info = db.execute(f'PRAGMA main.table_list("{table}")').fetchall()
        columns = media._columns(db, table)
        if (len(info) != 1 or info[0][2] != 'table' or info[0][4]
                or not required <= columns
                or 'rowid' in {c.casefold() for c in columns}):
            raise media.MediaError('unsupported_wechat_image_schema')


@contextmanager
def _query_budget(db, limit):
    operations, interrupted = 0, False
    def budget():
        nonlocal operations, interrupted
        operations += 1000
        interrupted = operations > limit
        return int(interrupted)
    db.set_progress_handler(budget, 1000)
    try:
        yield
    except sqlite3.DatabaseError:
        if interrupted:
            raise media.MediaError('wechat_image_query_limit') from None
        raise
    finally:
        db.set_progress_handler(None, 0)


def _text_sql(column):
    # Limit allocation BEFORE SQLite returns strings from an untrusted snapshot.
    return (f"CASE WHEN typeof({column})='text' AND length(CAST({column} AS BLOB))<=2048 "
            f'THEN {column} END')


def _component(value):
    # Literal single Windows filename component; no ADS, normalization or globbing.
    reserved = {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)),
                *(f'LPT{i}' for i in range(1, 10)), 'CONIN$', 'CONOUT$'}
    if (not isinstance(value, str) or not 0 < len(value) <= 200
            or value in {'.', '..'} or value[-1] in '. '
            or any(ord(c) < 32 or c in '<>:"/\\|?*' for c in value)
            or value.split('.')[0].upper() in reserved):
        raise media.MediaError('invalid_wechat_media_path')
    return value


def _numbers(ref):
    values = []
    for text in (ref.message_id, ref.server_id):
        if not isinstance(text, str) or not re.fullmatch(r'-?[0-9]{1,19}', text):
            raise media.MediaError('image_message_identity_required')
        value = int(text)
        if str(value) != text or not -(1 << 63) <= value < 1 << 63:
            raise media.MediaError('image_message_identity_required')
        values.append(value)
    if (values[0] <= 0 or not values[1] or ref.element_index != 0
            or ref.source_table != media.chat_direct._table(ref.chat_id)):
        raise media.MediaError('image_message_identity_required')
    if not ref.content_md5:
        raise media.MediaError('image_message_hash_required')
    return values


class WechatImageResolver:
    """Snapshot resource metadata; lazily read/decrypt exactly one original at a time.

    Exact peer/local/server IDs and sender are required; no timestamp fallback.
    Repeated resource rows, or multiple existing non-thumbnail hardlink paths, are
    ambiguous even if content might be identical. This is deliberately stricter
    than the one-off probe's 'first passing candidate'. Missing and thumbnail-only
    originals get receipts, not fabricated sources. Metadata and SQL work are bounded.

    Calls on one instance must be SERIAL. Each call (even repeated/failed reads)
    charges encrypted input bytes against the shared budget, without caching them.
    Source files must remain available until calls finish; DB snapshots may be removed
    after construction. Returned MediaSource owns immutable DECRYPTED original bytes.
    Image format/pixel validation stays in extract_media; WXGF is not rendered here.
    """
    def __init__(self, refs, resource_database, hardlink_database, account_root, *,
                 account_id, allowed_roots=(), scratch_root=None, image_key=None, xor_key=None,
                 max_bytes=16 << 20, max_total_bytes=512 << 20, max_candidates=32,
                 max_sql_operations=10_000_000):
        if (not isinstance(account_id, str) or not account_id
                or type(max_bytes) is not int or not 0 < max_bytes <= 16 << 20
                or type(max_total_bytes) is not int or not 0 < max_total_bytes <= 512 << 20
                or type(max_candidates) is not int or not 0 < max_candidates <= 128
                or type(max_sql_operations) is not int or not 1000 <= max_sql_operations <= 10_000_000):
            raise media.MediaError('invalid_media_limit')
        if image_key is not None and (not isinstance(image_key, bytes) or len(image_key) != 16):
            raise media.MediaError('invalid_image_key_or_block')
        if xor_key is not None and (type(xor_key) is not int or not 0 <= xor_key <= 255):
            raise media.MediaError('invalid_xor_key')
        roots = media._roots(allowed_roots)
        media._private_root(scratch_root)
        try:
            self._root = Path(account_root).absolute()
            if not self._root.is_dir():
                raise media.MediaError('invalid_wechat_media_root')
            if self._root.resolve(strict=True) != self._root:
                raise media.MediaError('source_outside_account_root')
        except (OSError, TypeError, ValueError, RuntimeError) as exc:
            if isinstance(exc, media.MediaError):
                raise
            raise media.MediaError('invalid_wechat_media_root') from None
        if not any(self._root.is_relative_to(root) for root in roots):
            raise media.MediaError('source_outside_allowed_roots')
        self._refs, self._pending, self._failures = {}, {}, {}
        self.links, self.issues = {}, []
        self._total_bytes, self._stopped = 0, ''
        self._max_bytes, self._max_total_bytes = max_bytes, max_total_bytes
        self._image_key, self._xor_key = image_key, xor_key
        ordered = media._ordered_refs(refs, 100000)
        requested, joined = [], {}
        for ref in ordered:
            if ref.platform != 'wechat' or ref.account_id != account_id or ref.kind != 'image':
                raise media.MediaError('invalid_wechat_image_ref')
            self._refs[ref.identity] = ref
            try:
                requested.append((ref, *_numbers(ref)))
            except media.MediaError as exc:
                self._fail(ref, str(exc))
        with media._readonly(resource_database, allowed_roots=roots, scratch_root=scratch_root) as db:
            _schema(db, [('ChatName2Id', {'user_name'}), ('SenderName2Id', {'user_name'}),
                         ('MessageResourceInfo', {'chat_id', 'sender_id', 'message_local_id',
                                                  'message_svr_id', 'message_local_type'})])
            with _query_budget(db, max_sql_operations):
                for ref, local, server in requested:
                    rows = db.execute(
                        'SELECT r.rowid, ' + _text_sql('c.user_name') + ', '
                        + _text_sql('s.user_name') + ', r.message_local_id, r.message_svr_id, '
                        'r.message_local_type FROM MessageResourceInfo AS r '
                        'JOIN ChatName2Id AS c ON c.rowid=r.chat_id '
                        'LEFT JOIN SenderName2Id AS s ON s.rowid=r.sender_id '
                        'WHERE c.user_name=? AND r.message_local_id=? AND r.message_svr_id=? '
                        'AND (r.message_local_type & 4294967295)=3 LIMIT 2',
                        (ref.chat_id, local, server)).fetchall()
                    if not rows:
                        self._fail(ref, 'missing_image_resource')
                    elif len(rows) != 1:
                        self._fail(ref, 'ambiguous_image_resource')
                    else:
                        rowid, peer, sender, lid, sid, kind = rows[0]
                        if (peer != ref.chat_id or sender != ref.sender_id
                                or any(type(n) is not int for n in (lid, sid, kind))
                                or (lid, sid) != (local, server) or kind & 0xffffffff != 3):
                            self._fail(ref, 'source_message_mismatch')
                        else:
                            joined[ref.identity] = rowid
        with media._readonly(hardlink_database, allowed_roots=roots, scratch_root=scratch_root) as db:
            _schema(db, [('dir2id', {'username'}),
                         ('image_hardlink_info_v4', {'md5', 'file_name', 'dir1', 'dir2'})])
            with _query_budget(db, max_sql_operations):
                for ref in ordered:
                    if ref.identity not in joined:
                        continue
                    rows = db.execute(
                        'SELECT h.rowid, ' + ', '.join(_text_sql(c) for c in
                        ('h.md5', 'h.file_name', 'd1.username', 'd2.username'))
                        + ' FROM image_hardlink_info_v4 AS h '
                        'LEFT JOIN dir2id AS d1 ON d1.rowid=h.dir1 '
                        'LEFT JOIN dir2id AS d2 ON d2.rowid=h.dir2 '
                        # Keep plain MD5 indexes usable; both canonical cases share one limit.
                        'WHERE h.md5 IN (?, ?) LIMIT ?',
                        (ref.content_md5, ref.content_md5.upper(), max_candidates + 1)).fetchall()
                    if len(rows) > max_candidates:
                        self._fail(ref, 'wechat_image_candidate_limit')
                        continue
                    paths, thumbnails, invalid = [], False, False
                    for rowid, digest, name, dir1, dir2 in rows:
                        if not isinstance(digest, str) or digest.lower() != ref.content_md5:
                            invalid = True
                            continue
                        try:
                            name, dir1, dir2 = map(_component, (name, dir1, dir2))
                        except media.MediaError:
                            invalid = True
                            continue
                        path = self._scoped(self._root / 'msg' / 'attach' / dir1 / dir2 / 'Img' / name)
                        if Path(name).stem.lower().endswith(('_t', '_thumb')):
                            thumbnails |= path.is_file()
                            continue
                        if path.is_file():
                            paths.append((path, rowid))
                    if len(paths) == 2:
                        # WeChat keeps a picture as `x.dat` plus its full-size `x_h.dat`; take the full size.
                        plain, full = sorted(paths, key=lambda item: item[0].stem.lower().endswith('_h'))
                        if (full[0].parent == plain[0].parent
                                and full[0].stem.lower() == plain[0].stem.lower() + '_h'):
                            paths = [full]
                    if invalid:
                        self._fail(ref, 'invalid_wechat_media_path')
                    elif len(paths) > 1:
                        self._fail(ref, 'ambiguous_wechat_image_source')
                    elif not paths:
                        self._fail(ref, 'thumbnail_only' if thumbnails else 'missing_source')
                    else:
                        self._pending[ref.identity] = (*paths[0], joined[ref.identity])

    def _scoped(self, path):
        try:
            resolved = path.resolve(strict=os.path.ALLOW_MISSING)
        except (OSError, RuntimeError):
            raise media.MediaError('source_path_unresolved') from None
        if resolved != path or not resolved.is_relative_to(self._root):
            raise media.MediaError('source_outside_account_root')
        return resolved

    def _fail(self, ref, code):
        if ref.identity not in self._failures:
            media._issue(self.issues, 'wechat', ref.source_db, ref.source_table, ref.message_id, code)
        self._failures[ref.identity] = code
        self.links.pop(ref.identity, None)

    def _read(self, ref):
        path, hardlink_rowid, resource_rowid = self._pending[ref.identity]
        self._scoped(path)
        remaining = self._max_total_bytes - self._total_bytes
        limit = min(self._max_bytes, remaining)
        with media._checked_open(path, (self._root,)) as (handle, actual):
            if actual != path:
                raise media.MediaError('source_outside_account_root')
            before = os.fstat(handle.fileno())
            if not 0 < before.st_size <= self._max_bytes:
                raise media.MediaError('media_too_large_or_invalid')
            if before.st_size > remaining:
                raise media.MediaError('source_budget_exceeded')
            data = handle.read(limit + 1)
            self._total_bytes += len(data)
            after = os.fstat(handle.fileno())
            if len(data) > limit:
                raise media.MediaError('source_budget_exceeded')
            if (len(data) != before.st_size
                    or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)):
                raise media.MediaError('source_changed_during_read')
        plain, _ = media.decode_dat(data, image_key=self._image_key, xor_key=self._xor_key)
        if hashlib.md5(plain).hexdigest() != ref.content_md5:
            raise media.MediaError('source_hash_mismatch')
        self.links[ref.identity] = dict(resource_table='MessageResourceInfo', resource_rowid=resource_rowid,
                                       hardlink_table='image_hardlink_info_v4', hardlink_rowid=hardlink_rowid,
                                       md5=ref.content_md5, size=len(plain))
        return media.MediaSource(data=plain, message_identity=ref.identity)

    def __call__(self, ref):
        if not isinstance(ref, media.MediaRef) or self._refs.get(ref.identity) != ref:
            return None
        if self._stopped:
            raise media.MediaError(self._stopped)
        code = self._failures.get(ref.identity)
        if code:
            raise media.MediaError(code)
        if ref.identity not in self._pending:
            return None
        try:
            return self._read(ref)
        except media.MediaError as exc:
            code = str(exc)
            if code in {'source_outside_account_root', 'source_outside_allowed_roots', 'source_budget_exceeded'}:
                self._stopped = code
            self._fail(ref, code)
            raise
        except OSError:
            self._fail(ref, 'source_read_failed')
            raise media.MediaError('source_read_failed') from None
