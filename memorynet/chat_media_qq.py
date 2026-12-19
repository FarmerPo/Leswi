"""QQ NT message-element -> account-local original joins, based on the 2026-12-03 probe.

Independent of import/key discovery. Callers supply selected MediaRefs, a checkpointed
plaintext nt_msg.db and ONE explicitly authorized account's nt_data root. Neither
folder names nor this schema can prove account ownership: the caller binds both.
No rich_media.db join or URL/path field is guessed. No media is decoded here.
"""
from datetime import datetime
import hashlib
import os
from pathlib import Path
import re
import sqlite3

from . import chat_media as media


def _selected_metadata(db, requests, max_metadata_bytes, max_sql_operations, failures):
    """Indexed peer prefilter, then exact ID/peer predicate; never select message text."""
    metadata = {}
    operations, interrupted = 0, False
    def query_budget():
        nonlocal operations, interrupted
        operations += 1000
        interrupted = operations > max_sql_operations
        return int(interrupted)
    db.set_progress_handler(query_budget, 1000)
    try:
        for table in sorted({key[0] for key in requests}):
            required = {'40001', '40003', '40020', '40021', '40050', '40800'}
            info = db.execute(f'PRAGMA main.table_list("{table}")').fetchall()
            columns = media._columns(db, table)
            if len(info) != 1 or info[0][2] != 'table' or not required <= columns:
                raise media.MediaError('unsupported_qq_media_schema')
            group = table == 'group_msg_table'
            wanted_rows = {(ident, chat[6:] if group else chat): wanted
                           for (source_table, chat, ident), wanted in requests.items() if source_table == table}
            peers = sorted({peer for _, peer in wanted_rows})
            direction = ('CASE WHEN typeof("40013")=\'integer\' THEN "40013" END'
                         if group and '40013' in columns else 'NULL')
            matched = set()
            # Each chunk has <=400 peer parameters. Do not CAST the indexed column:
            # supply canonical integers as well as strings for no-affinity schemas.
            # The Python predicate remains exact even with affinity/collation aliases.
            for start in range(0, len(peers), 200):
                chunk = set(peers[start:start + 200])
                parameters = []
                for peer in sorted(chunk):
                    parameters.append(peer)
                    if re.fullmatch(r'-?[0-9]{1,19}', peer):
                        number = int(peer)
                        if str(number) == peer and -(1 << 63) <= number < 1 << 63:
                            parameters.append(number)
                db.create_function('_leswi_qq_requested', 2, lambda ident, peer: int(
                    str(peer) in chunk and (str(ident), str(peer)) in wanted_rows))
                placeholders = ','.join('?' for _ in parameters)
                query = f'''SELECT "40001", "40021",
                    CASE WHEN typeof("40003")='integer' THEN "40003" END,
                    CASE WHEN typeof("40020") IN ('integer','text')
                         AND length(CAST("40020" AS BLOB))<=2048 THEN CAST("40020" AS TEXT) END,
                    CASE WHEN typeof("40050")='integer' THEN "40050" END,
                    CASE WHEN typeof("40800")='blob' AND length("40800")<=? THEN "40800" END,
                    {direction} FROM "{table}" WHERE "40021" IN ({placeholders}) AND CASE
                    WHEN typeof("40001") IN ('integer','text')
                         AND typeof("40021") IN ('integer','text')
                         AND length(CAST("40001" AS BLOB))<=128
                         AND length(CAST("40021" AS BLOB))<=2048
                    THEN _leswi_qq_requested("40001", "40021") ELSE 0 END'''
                for ident, peer, seq, sender, stamp, data, sent in db.execute(
                        query, (max_metadata_bytes, *parameters)):
                    row_key = (str(ident), str(peer))
                    wanted = wanted_rows[row_key]
                    duplicate = row_key in matched
                    matched.add(row_key)
                    if duplicate:
                        for ref in wanted:
                            metadata.pop(ref.identity, None)
                            failures[ref.identity] = 'ambiguous_qq_message'
                        continue
                    try:
                        elements = QQMediaResolver._elements(data)
                    except media.MediaError:
                        for ref in wanted:
                            failures[ref.identity] = 'invalid_qq_media_record'
                        continue
                    for ref in wanted:
                        try:
                            if (sent == 3 or type(stamp) is not int or type(seq) is not int
                                    or not sender
                                    or (ref.sequence, ref.sender_id, ref.timestamp) != (seq, sender, stamp)):
                                raise media.MediaError('source_message_mismatch')
                            if ref.element_index >= len(elements):
                                raise media.MediaError('source_message_mismatch')
                            metadata[ref.identity] = QQMediaResolver._metadata(elements[ref.element_index], ref)
                        except media.MediaError as exc:
                            failures[ref.identity] = str(exc)
            for row_key in wanted_rows.keys() - matched:
                for ref in wanted_rows[row_key]:
                    failures[ref.identity] = 'missing_qq_message'
    except sqlite3.DatabaseError:
        if interrupted:
            raise media.MediaError('qq_media_query_limit') from None
        raise
    finally:
        db.set_progress_handler(None, 0)
        db.create_function('_leswi_qq_requested', 2, None)
    return metadata


class QQMediaResolver:
    """Snapshot selected originals after exact message and element verification.

    Month is a search preference, NOT identity evidence. MD5 AND byte count from
    fields 45406/45405 must match. Current-month originals take precedence; absent
    those, multiple other-month candidates remain ambiguous even if bytes match.
    With strict=True, any multiple originals are ambiguous regardless of month.
    Thumbnails, transformed originals and URL fields never become MediaSources.
    Missing/invalid resources get per-message receipts; boundaries and cumulative
    budgets abort. Returned bytes remain stable if the caller removes its DB copy.
    Default eager mode snapshots all selected bytes. With lazy=True, construction
    snapshots only verified message metadata and candidate paths; each call checks
    the original again and returns fresh immutable bytes, without retaining them.
    Lazy calls (including repeats and failed reads) share a cumulative read budget;
    no caller may assume source-file cleanup is safe before those calls finish.
    """
    def __init__(self, refs, plain_database, nt_data_root, *, account_id,
                 allowed_roots=(), scratch_root=None, max_bytes=32 << 20,
                 max_total_bytes=512 << 20, max_entries=100000,
                 max_metadata_bytes=1 << 20, max_sql_operations=10_000_000, lazy=False, strict=False):
        if (not isinstance(account_id, str) or not account_id
                or type(max_bytes) is not int or not 0 < max_bytes <= 128 << 20
                or type(max_total_bytes) is not int or not 0 < max_total_bytes <= 2 << 30
                or type(max_entries) is not int or not 0 < max_entries <= 1000000
                or type(max_sql_operations) is not int or not 1000 <= max_sql_operations <= 10_000_000
                or type(lazy) is not bool):
            raise media.MediaError('invalid_media_limit')
        media._scan_limits(max_metadata_bytes, 100000)
        roots = media._roots(allowed_roots)
        try:
            self._root = Path(nt_data_root).resolve(strict=True)
            if not self._root.is_dir():
                raise media.MediaError('invalid_qq_media_root')
        except OSError:
            raise media.MediaError('invalid_qq_media_root') from None
        if not any(self._root.is_relative_to(r) for r in roots):
            raise media.MediaError('source_outside_allowed_roots')
        ordered = media._ordered_refs(refs, 100000)
        self._refs, self._sources, self._failures = {}, {}, {}
        self.links, self.issues = {}, []
        self._pending, self._total_bytes, self._stopped = {}, 0, ''
        self._max_bytes, self._max_total_bytes = max_bytes, max_total_bytes
        requests = {}
        for ref in ordered:
            if (ref.platform != 'qq' or ref.account_id != account_id
                    or ref.source_db != Path(plain_database).name
                    or ref.source_table not in {'c2c_msg_table', 'group_msg_table'}
                    or ref.chat_id.startswith('group:') != (ref.source_table == 'group_msg_table')):
                raise media.MediaError('invalid_qq_media_ref')
            self._refs[ref.identity] = ref
            requests.setdefault((ref.source_table, ref.chat_id, ref.message_id), []).append(ref)
        with media._readonly(plain_database, allowed_roots=roots, scratch_root=scratch_root) as db:
            metadata = _selected_metadata(db, requests, max_metadata_bytes, max_sql_operations, self._failures)
        wanted_names = {'Pic': set(), 'Ptt': set()}
        wanted_hashes = set()
        for family, name, digest, size, month in metadata.values():
            wanted_names[family].add(name)
            if family == 'Pic':
                wanted_hashes.add(digest)
        originals, thumbs = {}, set()
        entries = 0
        def children(folder):
            nonlocal entries
            folder = self._scoped(folder)
            if not folder.exists():
                return
            try:
                with os.scandir(folder) as iterator:
                    for entry in iterator:
                        entries += 1
                        if entries > max_entries:
                            raise media.MediaError('qq_media_index_limit')
                        yield entry
            except OSError:
                raise media.MediaError('source_read_failed') from None
        for family, names in wanted_names.items():
            if not names:
                continue
            for month in children(self._root / family):
                if not re.fullmatch(r'[0-9]{4}-(?:0[1-9]|1[0-2])', month.name):
                    continue
                month_path = self._scoped(Path(month.path))
                if not month_path.is_dir():
                    continue
                for entry in children(month_path / 'Ori'):
                    lookup = os.path.normcase(entry.name)
                    if lookup in names:
                        path = self._scoped(Path(entry.path))
                        if path.is_file():
                            originals.setdefault((family, lookup), []).append((month.name, path))
                if family == 'Pic':
                    for entry in children(month_path / 'Thumb'):
                        match = re.fullmatch(r'([0-9a-fA-F]{32})_[0-9]+\.[A-Za-z0-9]+', entry.name)
                        if match and match[1].lower() in wanted_hashes:
                            path = self._scoped(Path(entry.path))
                            if path.is_file():
                                thumbs.add(match[1].lower())
        for ref in ordered:
            key = ref.identity
            if key in metadata:
                family, name, digest, size, month = metadata[key]
                candidates = originals.get((family, name), [])
                current = [path for found_month, path in candidates if found_month == month]
                paths = current if current and not strict else [path for _, path in candidates]
                if len(paths) > 1:
                    self._failures[key] = 'ambiguous_qq_media_source'
                elif not paths:
                    self._failures[key] = 'thumbnail_only' if digest in thumbs and family == 'Pic' else 'missing_source'
                elif size > max_bytes:
                    self._failures[key] = 'media_too_large_or_invalid'
                else:
                    self._pending[key] = (paths[0], digest, size, family)
            if key in self._failures:
                media._issue(self.issues, 'qq', ref.source_db, ref.source_table,
                             ref.message_id, self._failures[key])
            elif not lazy and key in self._pending:
                try:
                    self._sources[key] = self._read_source(ref)
                except media.MediaError:
                    if self._stopped:
                        raise
                    # _read_source recorded the per-message failure already.
        if not lazy:
            self._pending.clear()

    def _read_source(self, ref):
        key = ref.identity
        path, digest, size, family = self._pending[key]
        try:
            # Repeat lexical/reparse and actual-handle checks on every lazy read.
            self._scoped(path)
            data = self._load(path, self._max_bytes, self._max_total_bytes - self._total_bytes)
            if len(data) != size:
                raise media.MediaError('source_size_mismatch')
            if hashlib.md5(data).hexdigest() != digest:
                raise media.MediaError('source_hash_mismatch')
            source = media.MediaSource(data=data, message_identity=key)
            self.links[key] = dict(message_table=ref.source_table, element_index=ref.element_index,
                                   family=family, month=path.parent.parent.name, md5=digest, size=size)
            return source
        except media.MediaError as exc:
            code = str(exc)
            if code in {'source_outside_account_root', 'source_outside_allowed_roots', 'source_budget_exceeded'}:
                self._stopped = code
                raise
            self.links.pop(key, None)
            self._failures[key] = code
            media._issue(self.issues, 'qq', ref.source_db, ref.source_table, ref.message_id, code)
            raise

    @staticmethod
    def _elements(data):
        if not isinstance(data, bytes):
            raise media.MediaError('invalid_media_elements')
        elements = []
        for field, value in media._fields(data):
            if field != 40800:
                continue
            if not isinstance(value, bytes) or len(elements) >= 4096:
                raise media.MediaError('invalid_media_elements')
            item = {}
            for number, inner in media._fields(value):
                if number in item and number in {45002, 45003, 45402, 45405, 45406}:
                    raise media.MediaError('invalid_media_elements')
                item.setdefault(number, inner)
            elements.append(item)
        return elements

    @staticmethod
    def _metadata(item, ref):
        kind = item.get(45002)
        expected = 'voice' if kind == 4 else ('sticker' if item.get(45003) == 1 else 'image') if kind == 2 else ''
        if not expected:
            raise media.MediaError('unsupported_qq_media_element')
        if ref.kind != expected:
            raise media.MediaError('source_message_mismatch')
        name, digest, size = item.get(45402), item.get(45406), item.get(45405)
        if not isinstance(name, bytes):
            raise media.MediaError('qq_media_filename_required')
        try:
            name = name.decode('ascii')
        except UnicodeError:
            raise media.MediaError('invalid_qq_media_filename') from None
        if (len(name) > 200 or not re.fullmatch(r'[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+', name)
                or name.split('.')[0].upper() in {'CON', 'PRN', 'AUX', 'NUL',
                                                  *(f'COM{i}' for i in range(1, 10)),
                                                  *(f'LPT{i}' for i in range(1, 10))}):
            raise media.MediaError('invalid_qq_media_filename')
        if not isinstance(digest, bytes) or len(digest) != 16:
            raise media.MediaError('qq_media_hash_required')
        if type(size) is not int or size <= 0:
            raise media.MediaError('qq_media_size_required')
        if ref.content_md5 and ref.content_md5 != digest.hex():
            raise media.MediaError('source_message_mismatch')
        try:
            # QQ's local month directories follow local time. A wrong month only
            # changes preference; every accepted original still needs size+MD5.
            month = datetime.fromtimestamp(ref.timestamp).strftime('%Y-%m')
        except (ValueError, OverflowError, OSError):
            raise media.MediaError('invalid_qq_media_time') from None
        return ('Ptt' if kind == 4 else 'Pic', os.path.normcase(name), digest.hex(), size, month)

    def _scoped(self, path):
        try:
            resolved = path.resolve(strict=os.path.ALLOW_MISSING)
        except (OSError, RuntimeError):
            raise media.MediaError('source_path_unresolved') from None
        # Do not follow junctions/symlinks, even into another location in this account.
        if resolved != path or not resolved.is_relative_to(self._root):
            raise media.MediaError('source_outside_account_root')
        return resolved

    def _load(self, path, max_bytes, remaining):
        limit = min(max_bytes, remaining)
        with media._checked_open(path, (self._root,)) as (handle, actual):
            if actual != path:
                raise media.MediaError('source_outside_account_root')
            before = os.fstat(handle.fileno())
            if before.st_size > max_bytes:
                raise media.MediaError('media_too_large_or_invalid')
            if before.st_size > limit:
                raise media.MediaError('source_budget_exceeded')
            data = handle.read(limit + 1)
            # Charge bytes before checking for mutation/size/hash failures too.
            self._total_bytes += len(data)
            after = os.fstat(handle.fileno())
            if len(data) > limit:
                raise media.MediaError('source_budget_exceeded')
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise media.MediaError('source_changed_during_read')
            return data

    def __call__(self, ref):
        if not isinstance(ref, media.MediaRef) or self._refs.get(ref.identity) != ref:
            return None
        if self._stopped:
            raise media.MediaError(self._stopped)
        code = self._failures.get(ref.identity)
        if code:
            raise media.MediaError(code)
        if ref.identity in self._pending:
            return self._read_source(ref)
        return self._sources.get(ref.identity)
