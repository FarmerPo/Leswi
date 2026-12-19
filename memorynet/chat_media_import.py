"""Bind verified direct-read media to the exact rows admitted to the import preview."""
from collections import Counter, defaultdict
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import zipfile

from . import attachments, chat_archive, chat_direct, chat_media as media, chat_sources
from .chat_media_native import WechatVoiceResolver
from .chat_media_qq import QQMediaResolver
from .chat_media_wechat import WechatImageResolver


PLATFORMS = {'wechat': '微信', 'qq': 'QQ'}
KINDS = {'image': '图片', 'sticker': '表情', 'voice': '语音'}
OVER_CAPACITY = '超出本批容量'
COUNTS = ('检查数', '成功数', '只有缩略图', '原件缺失', '多个候选', '哈希不符', OVER_CAPACITY, '其他失败')
SCAN_FAILURES = {'source_index_unavailable': '索引读取失败', 'image_index_snapshot_missing': '图片索引没有读出',
                 'database_changed_during_copy': '读取时微信资料正在变化', 'wechat_image_query_limit': '索引扫描达到上限',
                 'image_key_required': '加密图片暂不可读', 'image_xor_key_required': '加密图片暂不可读',
                 'sticker_candidate_unreadable': '本机表情候选无法读取或核对'}
SCAN_ERROR_CODES = set(SCAN_FAILURES) | {
    'database_decrypt_failed', 'database_key_mismatch', 'database_limit', 'database_read_failed',
    'fresh_database_target_required', 'invalid_allowed_roots', 'invalid_database_limit',
    'output_outside_private_scratch', 'plaintext_snapshot_requires_checkpoint', 'private_scratch_required',
    'source_budget_exceeded', 'source_handle_unresolved', 'source_not_file', 'source_outside_allowed_roots',
    'source_path_unresolved', 'source_read_failed', 'too_many_media_records', 'too_many_media_sources',
    'too_many_wechat_senders', 'unsupported_qq_media_schema', 'unsupported_wechat_image_schema',
    'unsupported_wechat_media_schema', 'unsupported_wechat_voice_schema',
}


def _scan_error_code(exc, fallback):
    code = str(exc) if isinstance(exc, media.MediaError) else ''
    return code if code in SCAN_ERROR_CODES else fallback


def preview_selection(platform, catalog, picks):
    catalog = catalog or {}
    available = {row['id']: row['title'] for row in catalog.get('chats', [])}
    if (catalog.get('platform') != platform or not isinstance(picks, list)
            or not 1 <= len(picks) <= chat_direct.PREVIEW_LIMIT
            or any(not isinstance(item, str) or item not in available for item in picks)):
        raise ValueError('请在当前列表勾选要预览的会话，每批最多 30 个。')
    return {item: available[item] for item in picks}


def _status(row):
    code = row['status']
    if row['stored']:
        return '成功数'
    if code in {'thumbnail_only', 'thumbnail_not_allowed'}:
        return '只有缩略图'
    if code in {'missing_source', 'missing_image_resource', 'source_not_file', 'source_read_failed'}:
        return '原件缺失'
    if code.startswith('ambiguous_') or code == 'wechat_image_candidate_limit':
        return '多个候选'
    if code == 'output_budget_exceeded':
        return OVER_CAPACITY
    if code in SCAN_FAILURES:
        return SCAN_FAILURES[code]
    return '哈希不符' if code == 'source_hash_mismatch' else '其他失败'


def _persist_store(account):
    # Only original candidates from a named PersistStore enter the hash index.
    entries = 0
    for branch in ('cache', 'msg', 'business'):
        root = account / branch
        if root.resolve() != root:
            continue
        for folder, dirs, files in root.walk():
            entries += len(dirs) + len(files)
            if entries > 100000:
                raise media.MediaError('too_many_media_sources')
            inside = any(part.casefold() == 'persiststore' for part in folder.relative_to(root).parts)
            dirs[:] = [name for name in dirs if name.casefold() not in {'attach', 'video', 'thumb', 'thumbnail'}
                       and (folder / name).resolve() == folder / name]
            if inside:
                for name in files:
                    path = folder / name
                    if path.resolve() == path and not path.stem.lower().endswith(('_t', '_thumb')):
                        yield media.MediaSource(path=path)


def _wechat_stickers(account, refs):
    wanted = {ref.content_md5 for ref in refs if ref.kind == 'sticker' and ref.content_md5}
    candidates = set()

    def sources():
        for source in _persist_store(account):
            if source.path.stem.lower() in wanted:
                candidates.add(source.path.stem.lower())
            yield source
        # Recent WeChat versions also keep per-chat and shared emoticon cache files.
        entries = 0
        for branch in (account / 'cache', account / 'business' / 'emoticon'):
            if branch.resolve() != branch:
                continue
            folders = ([branch] if branch.name == 'emoticon' else
                       sorted(branch.glob('[0-9][0-9][0-9][0-9]-[0-9][0-9]/Emoticon')))
            for root in folders:
                if root.resolve() != root:
                    continue
                for folder, dirs, files in root.walk():
                    entries += len(dirs) + len(files)
                    if entries > 100000:
                        raise media.MediaError('too_many_media_sources')
                    dirs[:] = [name for name in dirs if name.casefold() != 'persiststore'
                               and (folder / name).resolve() == folder / name]
                    for name in files:
                        path = folder / name
                        digest = path.stem.lower()
                        if (digest in wanted and path.suffix.lower() in ('', '.gif', '.png', '.webp', '.jpg', '.jpeg')
                                and path.resolve() == path):
                            candidates.add(digest)
                            yield media.MediaSource(path=path)

    index = media.HashMediaResolver(sources(), allowed_roots=[account])

    def resolve(ref):
        source = index(ref)
        if source is None and ref.content_md5 in candidates:
            raise media.MediaError('sticker_candidate_unreadable')
        return source

    return resolve


def _wechat_image_keys(account, appdata=None):
    """{'image_key', 'xor_key'} for WeChat 4's V2 .dat pictures; {} when no candidate opens them.

    The AES key is md5(account number + wxid)[:16] and the XOR byte the number's lowest byte (found 2026-12-06 on
    the user's WeChat: 300 of 300 pictures read). The number is not in the account folder; WeChat names its kvcomm
    files after it. A candidate is used only after it opens real pictures of this account.
    """
    kvcomm = Path(appdata or os.environ.get('APPDATA', '')) / 'Tencent' / 'xwechat' / 'net' / 'kvcomm'
    numbers = set()
    with contextlib.suppress(OSError):
        for path in kvcomm.iterdir():
            if (found := re.match(r'(?:key_|monitordata_)?([1-9][0-9]{0,9})_', path.name)) and int(found[1]) < 1 << 32:
                numbers.add(int(found[1]))
    if not numbers:
        return {}

    def samples():
        # Scoped like imported media, but thumbnails are fine samples; the scan limit counts every entry seen.
        entries, found = 0, 0
        with contextlib.suppress(OSError):
            for folder, dirs, files in (account / 'msg' / 'attach').walk():
                entries += len(dirs)
                if entries > 20000 or found == 8:
                    return
                for name in files:
                    entries += 1
                    if entries > 20000 or found == 8:
                        return
                    if not name.endswith('.dat'):
                        continue
                    try:
                        with media._checked_open(folder / name, (account,)) as (handle, _):
                            data = handle.read((2 << 20) + 1)
                    except media.MediaError:
                        continue
                    if len(data) > 2 << 20:
                        continue
                    if data[:6] == b'\x07\x08V2\x08\x07':
                        found += 1
                        yield data

    candidates = [(number, hashlib.md5(f'{number}{wxid}'.encode()).hexdigest()[:16].encode())
                  for number in sorted(numbers)
                  for wxid in dict.fromkeys((account.name.rsplit('_', 1)[0], account.name))]
    for data in samples():
        # A damaged sample opens with no key; skip it and let the next one decide.
        for number, key in candidates:
            with contextlib.suppress(media.MediaError):
                media.decode_dat(data, image_key=key, xor_key=number & 0xff)
                return {'image_key': key, 'xor_key': number & 0xff}
    return {}


class DirectMedia:
    def __init__(self, platform):
        self.platform = platform
        self.rows = defaultdict(list)
        self.errors = Counter()
        self.scan_failures = set()
        self.snapshot_failures = {}
        self.blobs = b''
        self.scope = ''

    @staticmethod
    def is_wechat_resource(path):
        return path.name in {'message_resource.db', 'hardlink.db'} or bool(re.fullmatch(r'media_\d+\.db', path.name))

    def wechat_databases(self, storage):
        storage = Path(storage).absolute()
        message = storage / 'message'
        paths = [message / 'message_resource.db', storage / 'hardlink' / 'hardlink.db']
        paths.extend(sorted(path for path in message.glob('media_*.db') if self.is_wechat_resource(path))[:32])
        return [path for path in paths if path.is_file() and path.resolve() == path]

    def snapshot_wechat(self, folder, storage, path, key):
        try:
            media.decrypt_database('wechat', path, folder / path.name, key, scratch_root=folder,
                                   allowed_roots=[Path(storage).parent])
        except media.MediaError as exc:
            code = _scan_error_code(exc, 'database_snapshot_failed')
            self.snapshot_failures[path.name] = code
            self.scan_failures.add(('生成媒体索引副本', path.name, code))

    def fetch(self, reader, who, selected, catalog):
        if selected is not None:
            return reader.export(selected=selected, scope=catalog['scope'], media=self)
        return reader.export(who[:80] if isinstance(who, str) else '', media=self), []

    def _resolvers(self, refs, folder, account, scope, options):
        if self.platform == 'qq':
            data = account / 'nt_data'
            resolver = (self._resolver(QQMediaResolver, refs, folder / 'nt_msg.db', data,
                                       account_id=scope, lazy=True, strict=True, **options)
                        if data.is_dir() else lambda ref: None)
            return dict.fromkeys(KINDS, resolver)
        images = [ref for ref in refs if ref.kind == 'image']
        voices = [ref for ref in refs if ref.kind == 'voice']
        image = None
        if images:
            resource, hardlink = folder / 'message_resource.db', folder / 'hardlink.db'
            missing = [path.name for path in (resource, hardlink) if not path.is_file()]
            if missing:
                for name in missing:
                    if name not in self.snapshot_failures:
                        self.scan_failures.add(('检查图片索引副本', name, 'image_index_snapshot_missing'))
                failed = self.snapshot_failures.get(missing[0])
                image = self._unavailable(failed if failed in SCAN_FAILURES else 'image_index_snapshot_missing')
            else:
                image = self._resolver(WechatImageResolver, images, resource, hardlink,
                                       account, account_id=scope, **options, **_wechat_image_keys(account))
        voice = self._resolver(WechatVoiceResolver, voices, sorted(folder.glob('media_*.db')),
                               account_id=scope, **options) if voices else None
        sticker = (self._resolver(_wechat_stickers, account, refs)
                   if any(ref.kind == 'sticker' and ref.content_md5 for ref in refs) else None)
        return {'image': image, 'voice': voice, 'sticker': sticker}

    def _resolver(self, make, *args, **kw):
        try:
            return make(*args, **kw)
        except (media.MediaError, OSError, sqlite3.Error) as exc:
            code = _scan_error_code(exc, 'source_index_unavailable')
            self.scan_failures.add(('建立媒体索引', '', code))
            return self._unavailable(code if code in SCAN_FAILURES else 'source_index_unavailable')

    @staticmethod
    def _unavailable(code):
        def resolve(ref):
            raise media.MediaError(code)
        return resolve

    def read(self, files, folder, account, scope):
        self.scope = scope
        origins, seen = {}, Counter()
        for filename, raw in files:
            for line in raw.splitlines():
                if ident := json.loads(line).get('id'):
                    origins[ident] = filename
                    seen[ident] += 1
                else:
                    self.scan_failures.add(('读取消息编号', '', 'missing_message_identity'))
        peers = {ident.rsplit('/', 3)[0] for ident in origins}
        if not peers:
            return
        account = account.absolute()
        if account.resolve() != account:
            self.scan_failures.add(('检查媒体目录', '', 'invalid_media_root'))
            return
        options = {'allowed_roots': [account, folder], 'scratch_root': folder}
        refs, ids, by_native_id = [], {}, defaultdict(list)
        for ident in origins:
            peer, db, table, local_id = ident.rsplit('/', 3)
            by_native_id[db, table, local_id].append(ident)
        if self.platform == 'wechat':
            paths = sorted(path for path in folder.glob('message_*.db') if not self.is_wechat_resource(path))
            scan = media.wechat_media_refs
        else:
            paths, scan = [folder / 'nt_msg.db'], media.qq_media_refs
        for path in paths:
            try:
                scanned = scan(path, scope, peers, **options)
            except media.MediaError as exc:
                self.scan_failures.add(('扫描媒体消息', path.name, _scan_error_code(exc, 'media_scan_failed')))
                continue
            for issue in scanned.issues:
                matches = by_native_id[issue['source_db'], issue['source_table'], issue['message_id']]
                if len(matches) == 1:
                    self.errors[origins[matches[0]]] += 1
                else:
                    self.scan_failures.add(('核对媒体消息编号', path.name, 'unmatched_media_record'))
            for ref in scanned:
                ident = '/'.join((ref.chat_id, ref.source_db, ref.source_table, ref.message_id))
                if ident not in origins:
                    continue
                if seen[ident] != 1:
                    self.rows[origins[ident]].append((ident, ref.kind, '多个候选', None))
                else:
                    refs.append(ref)
                    ids[ref.identity] = ident
        if not refs:
            return
        resolvers = self._resolvers(refs, folder, account, scope, options)

        def resolve(ref):
            resolver = resolvers[ref.kind]
            if resolver is None:
                return None
            return resolver(ref)

        def identity(row):
            return (row['platform'], row['account_id'], row['chat_id'], row['source_db'],
                    row['source_table'], row['message_id'], row['element_index'])

        output = folder / 'import-media'
        try:
            manifest = media.extract_media(refs, resolve, output, originals_only=True,
                                           max_total_bytes=chat_sources.MEDIA_BYTES,
                                           max_files=attachments.ZIP_ENTRIES - 1, **options)
        except media.MediaError as exc:
            self.scan_failures.add(('收集媒体原件', '', _scan_error_code(exc, 'media_extract_failed')))
            return
        archive, written = io.BytesIO(), set()
        with zipfile.ZipFile(archive, 'w') as bundle:
            for row in manifest:
                ident = ids[identity(row)]
                original = row['original_file']
                if original and original not in written:
                    bundle.write(output / original, original)
                    written.add(original)
                self.rows[origins[ident]].append((ident, row['kind'], _status(row), row if original else None))
        if written:
            self.blobs = archive.getvalue()

    def attach(self, stage):
        index = len(stage['files'])
        if self.blobs:
            stage['files'].append(('media-originals.zip', self.blobs))
        for item in stage['found'].values():
            filename = stage['files'][item['_input']][0]
            item['_direct_report'] = self.platform, self.errors[filename], int(bool(self.scan_failures))
            if self.scan_failures:
                item['_direct_scan_failures'] = sorted(self.scan_failures)
            counts = item['_direct_counts'] = {kind: Counter() for kind in KINDS}
            messages = {row.get('original_id'): row for row in item['messages']}
            rows = sorted(self.rows[filename], key=lambda entry: entry[-1]['element_index'] if entry[-1] else -1)
            for ident, kind, status, row in rows:
                counts[kind].update(('检查数', status))
                if row and ident in messages:
                    ref = {'name': KINDS[kind] + '-' + row['original_file'], 'path': row['original_file'],
                           'status': row['status'], 'kind': kind, 'element_index': row['element_index'], '_input': index}
                    if kind == 'sticker' and row['recent_sticker']:
                        ref['_order'] = (row['timestamp'], row['sequence'], ident, row['element_index'])
                    messages[ident]['media'].append(ref)
            if self.scope:
                for message in item['messages']:
                    if ident := message.get('original_id'):
                        message['original_id'] = self.scope + '/' + ident


def select_stickers(found, *, collect):
    """Select ten distinct usable originals per source chat across confirmed parts and both senders."""
    candidates, seen = defaultdict(list), set()
    for key, item in found.items():
        if '_direct_report' not in item:
            continue
        messages = [dict(row, media=[ref.copy() for ref in row['media']]) for row in item['messages']]
        found[key] = dict(item, messages=messages)
        for row in messages:
            for ref in row['media']:
                if order := ref.get('_order'):
                    candidates[order[2].rsplit('/', 3)[0]].append(ref)
    for refs in candidates.values():
        seen.clear()
        for ref in sorted(refs, key=lambda ref: ref['_order'], reverse=True):
            if len(seen) >= 10 or ref['path'] in seen:
                continue
            seen.add(ref['path'])
            ref['_keep'] = True
            if collect:
                ref['recent_sticker'] = True
    for item in found.values():
        if '_direct_report' in item:
            for row in item['messages']:
                row['media'] = [ref for ref in row['media'] if ref['kind'] != 'sticker' or ref.get('_keep')]


def backfill_wechat(net, owner, stage, selection):
    found = stage['found']
    if (not isinstance(selection, list) or not selection
            or any(not isinstance(key, str) or key not in found or found[key].get('_direct_report', ())[:1] != ('wechat',)
                   for key in selection)):
        raise ValueError('请先从微信读取并勾选当时导入的会话。')
    found = {key: found[key] for key in selection}
    seen = Counter(row['original_id'] for item in found.values() for row in item['messages'] if row.get('original_id'))

    def choose(targets):
        matching = {key: dict(item, messages=[row for row in item['messages']
                    if (ident := row.get('original_id')) in targets and seen[ident] == 1 and
                    row.get('timestamp') == targets[ident]]) for key, item in found.items()}
        select_stickers(matching, collect=True)
        return {row['original_id']: [ref for ref in row['media'] if ref.get('path') and (
                    ref.get('kind') == 'image' or ref.get('recent_sticker'))]
                for item in matching.values() for row in item['messages']}

    name, raw = stage['files'][-1]
    if name == 'media-originals.zip' and isinstance(raw, bytes):
        with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
            return chat_archive.backfill_media(net, owner, choose, bundle.read)
    return chat_archive.backfill_media(net, owner, choose)


def save_report(folder, batch, found):
    """Write the selected conversations' report and return completion details."""
    report = {}
    failures = defaultdict(set)
    for item in found.values():
        if '_direct_report' not in item:
            continue
        platform, errors, incomplete = item['_direct_report']
        totals = report.setdefault(PLATFORMS[platform], {'扫描失败': 0, '扫描未完成': 0,
                                   **{label: dict.fromkeys(COUNTS, 0) for label in KINDS.values()}})
        totals['扫描失败'] += errors
        totals['扫描未完成'] = max(totals['扫描未完成'], incomplete)
        if details := item.get('_direct_scan_failures'):
            failures[PLATFORMS[platform]].update(details)
        for kind, counts in item['_direct_counts'].items():
            report_counts = totals[KINDS[kind]]
            for status, number in counts.items():
                report_counts[status] = report_counts.get(status, 0) + number
    for platform, details in failures.items():
        report[platform]['扫描未完成详情'] = [
            {'阶段': stage, '数据库': database, '错误码': code} if database else {'阶段': stage, '错误码': code}
            for stage, database, code in sorted(details)
        ]
    if not report:
        return {}
    directory = folder / '导入'
    directory.mkdir(exist_ok=True)
    target = directory / f'媒体配对-{batch}.json'
    pending = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=directory, delete=False) as handle:
            pending = Path(handle.name)
            json.dump(report, handle, ensure_ascii=False, indent=2)
            handle.write('\n')
        os.replace(pending, target)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
    over_capacity = sum(totals[label][OVER_CAPACITY] for totals in report.values() for label in KINDS.values())
    result = {'media_report': str(target)}
    if over_capacity:
        result['media_capacity_notice'] = f'有 {over_capacity} 个媒体原件因超出本批容量未保存，可以拆成小批再导。'
    blocked = Counter()
    for totals in report.values():
        for label in KINDS.values():
            blocked.update({status: totals[label].get(status, 0) for status in set(SCAN_FAILURES.values())})
    if blocked.total():
        result['media_source_notice'] = '本次预览中' + '、'.join(
            f'{count} 个{status}' for status, count in sorted(blocked.items()) if count) + '。'
    return result
