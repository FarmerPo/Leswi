"""Explicit, account-scoped native resource joins, separate from media codecs.

No discovery, process access, credentials, network, import or persistent storage.
The caller supplies authorized, checkpointed plaintext DBs belonging to ONE account.
Current support: WeChat 4 VoiceInfo + database-local Name2Id, schema checked at runtime.
Join fields were independently described in kclx/WeChatDecrypted's voice recovery
notes and observed during step one. Unsupported layouts fail closed, never guessed.
"""
from pathlib import Path
import re

from . import chat_media as media


def _message_numbers(ref):
    """SQLite signed int64 identities, canonical spelling; zero is not a server ID."""
    values = []
    for text in (ref.message_id, ref.server_id):
        if not isinstance(text, str) or not re.fullmatch(r'-?[0-9]{1,19}', text):
            raise media.MediaError('voice_message_identity_required')
        value = int(text)
        if str(value) != text or not -(1 << 63) <= value < 1 << 63:
            raise media.MediaError('voice_message_identity_required')
        values.append(value)
    if (values[0] <= 0 or not values[1] or ref.timestamp >= 1 << 63
            or ref.source_table != media.chat_direct._table(ref.chat_id)):
        raise media.MediaError('voice_message_identity_required')
    return values


class WechatVoiceResolver:
    """Bounded snapshot reads of exact selected voice-message originals.

    Name2Id is resolved afresh in EACH media shard; message sender rowids are never
    reused as chat IDs. Chat + local ID + server ID + creation time must all match.
    Even identical duplicate rows are ambiguous, rather than silently picked.
    Bytes are copied in memory within a cumulative budget and survive snapshot
    cleanup. There is no decoder invocation or text transcription here.

    `links` contains resource-row evidence, not keys or absolute source paths.
    `issues` contains one final receipt per unavailable requested message. Missing
    identity/bad BLOBs affect one message; schema, boundary and total-budget errors
    abort construction. Ownership of supplied DBs is the caller's responsibility:
    the VoiceInfo schema itself cannot prove which account owns a file.
    """
    def __init__(self, refs, plain_databases, *, account_id, allowed_roots=(), scratch_root=None,
                 max_bytes=16 << 20, max_total_bytes=128 << 20,
                 max_databases=32, max_total_database_bytes=512 << 20):
        if (not isinstance(account_id, str) or not account_id
                or type(max_bytes) is not int or not 0 < max_bytes <= 16 << 20
                or type(max_total_bytes) is not int or not 0 < max_total_bytes <= 512 << 20
                or type(max_databases) is not int or not 0 < max_databases <= 32
                or type(max_total_database_bytes) is not int or not 0 < max_total_database_bytes <= 2 << 30):
            raise media.MediaError('invalid_media_limit')
        ordered = media._ordered_refs(refs, 100000)
        root, roots = media._private_root(scratch_root), media._roots(allowed_roots)
        self._refs, self._sources, self._failures = {}, {}, {}
        self.links, self.issues = {}, []
        requested = []
        for ref in ordered:
            if ref.platform != 'wechat' or ref.account_id != account_id or ref.kind != 'voice':
                raise media.MediaError('invalid_wechat_voice_ref')
            self._refs[ref.identity] = ref
            try:
                local_id, server_id = _message_numbers(ref)
            except media.MediaError as exc:
                self._failures[ref.identity] = str(exc)
                continue
            requested.append((ref, local_id, server_id))
        matched, byte_count, database_bytes = set(), 0, 0
        for index, path in enumerate(plain_databases):
            if index >= max_databases:
                raise media.MediaError('too_many_media_databases')
            remaining = max_total_database_bytes - database_bytes
            if remaining <= 0:
                raise media.MediaError('database_budget_exceeded')
            with media._readonly(path, allowed_roots=roots, scratch_root=root,
                                 max_database_bytes=min(256 << 20, remaining)) as db:
                snapshot = Path(db.execute('PRAGMA database_list').fetchone()[2])
                database_bytes += snapshot.stat().st_size
                for table, required in (
                        ('Name2Id', {'user_name'}),
                        ('VoiceInfo', {'chat_name_id', 'local_id', 'svr_id', 'create_time', 'voice_data'})):
                    info = db.execute(f'PRAGMA main.table_list("{table}")').fetchall()
                    columns = media._columns(db, table)
                    if (len(info) != 1 or info[0][2] != 'table' or info[0][4]
                            or not required <= columns
                            or {'rowid', '_rowid_', 'oid'} & {c.casefold() for c in columns}):
                        # Rowid shadowing could redirect a later BLOB fetch. Views,
                        # virtual tables and WITHOUT ROWID layouts are not this schema.
                        raise media.MediaError('unsupported_wechat_voice_schema')
                # Bound work as well as memory on unindexed/hostile resource databases.
                operations = 0
                def query_budget():
                    nonlocal operations
                    operations += 1000
                    return int(operations > 10_000_000)
                db.set_progress_handler(query_budget, 1000)
                for ref, local_id, server_id in requested:
                    key = ref.identity
                    rows = db.execute(
                        'SELECT v.rowid, n.rowid, length(v.voice_data), typeof(v.voice_data) '
                        'FROM VoiceInfo AS v JOIN Name2Id AS n ON n.rowid=v.chat_name_id '
                        'WHERE n.user_name=? AND v.local_id=? AND v.svr_id=? AND v.create_time=? LIMIT 2',
                        (ref.chat_id, local_id, server_id, ref.timestamp)).fetchall()
                    if not rows:
                        continue
                    if len(rows) > 1 or key in matched:
                        matched.add(key)
                        self._sources.pop(key, None)
                        self.links.pop(key, None)
                        self._failures[key] = 'ambiguous_voice_source'
                        continue
                    matched.add(key)
                    rowid, chat_id, length, kind = rows[0]
                    if kind != 'blob' or not length:
                        self._failures[key] = 'invalid_voice_blob'
                        continue
                    if length > max_bytes:
                        self._failures[key] = 'media_too_large_or_invalid'
                        continue
                    if length > max_total_bytes - byte_count:
                        raise media.MediaError('source_budget_exceeded')
                    # Keep the SQL guard at the actual BLOB fetch as well. No large
                    # unselected payload is ever materialized by the metadata query.
                    data = db.execute(
                        "SELECT CASE WHEN typeof(voice_data)='blob' AND length(voice_data) BETWEEN 1 AND ? "
                        'THEN voice_data END FROM VoiceInfo WHERE rowid=?', (max_bytes, rowid)).fetchone()[0]
                    if not isinstance(data, bytes) or len(data) != length:
                        raise media.MediaError('database_changed_during_copy')
                    byte_count += len(data)
                    self._sources[key] = media.MediaSource(data=data, message_identity=key)
                    self.links[key] = dict(media_db=Path(path).name, media_table='VoiceInfo',
                                           media_rowid=rowid, chat_name_id=chat_id, local_id=local_id,
                                           svr_id=server_id, create_time=ref.timestamp)
        for ref in ordered:
            code = self._failures.get(ref.identity)
            if code or ref.identity not in self._sources:
                media._issue(self.issues, ref.platform, ref.source_db, ref.source_table,
                             ref.message_id, code or 'missing_source')

    def __call__(self, ref):
        # Identity omits server ID, timestamp and sender: compare the FULL request
        # before returning a source, including for a subsequent altered request.
        if not isinstance(ref, media.MediaRef) or self._refs.get(ref.identity) != ref:
            return None
        code = self._failures.get(ref.identity)
        if code:
            raise media.MediaError(code)
        return self._sources.get(ref.identity)
