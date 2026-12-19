"""Reading private chats straight from desktop WeChat, against encrypted look-alike databases built here."""
import contextlib
import ctypes
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import sqlite3
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from compression import zstd

from memorynet import chat_archive, chat_direct, chat_media_import, chat_sources
from tests import test_two_rooms

KEY = bytes(range(1, 33))
ME, FRIEND, OTHER = 'wxid_me', 'wxid_friend', 'wxid_other'


def _encrypt(aes, data, iv):
    """CNG encryption through the same key handle the module opened, so the test needs nothing new either."""
    source, target = ctypes.create_string_buffer(data, len(data)), ctypes.create_string_buffer(len(data))
    vector, done = ctypes.create_string_buffer(iv, 16), ctypes.c_ulong()
    aes._check(aes._dll.BCryptEncrypt(aes._key, source, len(data), None, vector, 16, target, len(data),
                                      ctypes.byref(done), 0))
    return target.raw


def _cipher_page(aes, plain, number, salt):
    """A SQLCipher 4 page as WCDB writes it: encrypted body, then IV and HMAC-SHA512 in the reserved tail."""
    start = 16 if number == 1 else 0
    iv = hashlib.sha256(salt + struct.pack('<I', number)).digest()[:16]
    body = (salt if number == 1 else b'') + _encrypt(aes, plain[start:chat_direct.PAGE - 80], iv) + iv
    mac = hmac.new(chat_direct._mac_key(KEY, salt), body[start:], hashlib.sha512)
    mac.update(struct.pack('<I', number))
    return body + mac.digest()


def _wal_sums(data, s0, s1, order):
    words = struct.unpack(f'{order}{len(data) // 4}I', data)
    for i in range(0, len(words), 2):
        s0 = (s0 + words[i] + s1) & 0xFFFFFFFF
        s1 = (s1 + words[i + 1] + s0) & 0xFFFFFFFF
    return s0, s1


def _write_index(wal_path, page):
    """The -shm header a running SQLite keeps beside the log: how many frames are committed, and so on."""
    raw = Path(wal_path).read_bytes()
    order = '>' if struct.unpack_from('>I', raw)[0] & 1 else '<'
    sums, frames, count, pages, last = struct.unpack_from('>2I', raw, 24), 0, 0, 0, (0, 0)
    for off in range(32, len(raw) - 24 - page + 1, 24 + page):
        count += 1
        sums = struct.unpack_from('>2I', raw, off + 16)
        if struct.unpack_from('>I', raw, off + 4)[0]:
            frames, pages, last = count, struct.unpack_from('>I', raw, off + 4)[0], sums
    head = struct.pack('=3I2BH4I', 3007000, 0, 1, 1, 0, page, frames, pages, *last) + raw[16:24]
    head += struct.pack('=2I', *_wal_sums(head, 0, 0, '='))
    Path(str(wal_path)[:-4] + '-shm').write_bytes(head * 2 + bytes(32768 - 96))


def _with_ckpt(index, backfill, attempted):
    """The index with its checkpoint record set: frames copied into the main file, and frames a copy has begun on."""
    moved = bytearray(index)
    moved[96:100], moved[128:132] = struct.pack('=I', backfill), struct.pack('=I', attempted)
    return bytes(moved)


def _check_damaged_log(test, wal, page, export, says, header=0):
    """Damage to the committed part of the log, or to its header, stops the import, as does a log that cannot be read
    or has no index, and a checkpoint copying newer writes into the main file while it is read. A write in progress or
    what a rolled-back write left past the committed end does not, nor do frames of an older round of the log."""
    good, shm = wal.read_bytes(), Path(str(wal)[:-4] + '-shm')
    index = shm.read_bytes()
    last = '还在日志里的一句'
    texts = lambda: [row['text'] for item in test.conversations(export()) for row in item['messages']]

    def stops(bad_log, bad_index=index):
        if bad_log is not None:
            wal.write_bytes(bad_log)
        shm.write_bytes(bad_index)
        with test.assertRaisesRegex(ValueError, says + '有一处对不上'):
            export()
        test.assertEqual(list(test.system_temp.iterdir()), [])

    test.assertIn(last, texts())
    frames = struct.unpack_from('=I', index, 16)[0]
    stops(good, b'')  # a log without the app's index: which frames are committed is not known
    stops(b'')  # the index counts committed frames, but the log holding them is empty
    wal.unlink()
    stops(None)  # ... or not there
    wal.mkdir()
    stops(None)  # ... or cannot be read
    wal.rmdir()
    stops(b'', _with_ckpt(index, frames + 1, frames))  # copied-in count past the committed end: not trusted
    main = Path(str(wal)[:-4])
    kept = main.read_bytes()
    copied = bytearray(kept)
    for off in range(32, 32 + frames * (24 + page), 24 + page):  # copy the committed frames in, as a checkpoint does
        at = header + (struct.unpack_from('>I', good, off)[0] - 1) * page
        copied.extend(bytes(max(0, at + page - len(copied))))
        copied[at:at + page] = good[off + 24:off + 24 + page]
    main.write_bytes(bytes(copied))
    wal.write_bytes(b'')
    shm.write_bytes(_with_ckpt(index, frames, frames))
    test.assertIn(last, texts())  # every committed frame already copied in, as the index says: no log needed
    main.write_bytes(kept)
    wal.write_bytes(good)
    shm.write_bytes(index)
    real = chat_direct._read_index

    def checkpoint_meanwhile(upto):
        """The second look at the index, once the main file is read, finds a checkpoint begun up to frame `upto`."""
        calls = []

        def read(source):
            calls.append(source)
            again = Path(str(source) + '-wal') == wal and calls.count(source) > 1
            return _with_ckpt(real(source), 0, upto) if again else real(source)
        return patch.object(chat_direct, '_read_index', read)

    with checkpoint_meanwhile(frames + 1):
        stops(good)  # newer writes may already be in the main file, under older log pages
    with checkpoint_meanwhile(frames):
        test.assertIn(last, texts())  # it copies only what was counted: the same pages either way
    flipped = bytearray(good)
    flipped[-50] ^= 1
    bad_magic, bad_size = bytearray(good), bytearray(good)
    bad_magic[3] ^= 0x10
    bad_size[8:12] = struct.pack('>I', page * 2)
    for bad in (good[:-100], good[:-(24 + page) + 10], bytes(flipped), good[:20], bytes(bad_magic), bytes(bad_size)):
        stops(bad)
        stops(bad, b'')  # without the app's index too
    torn = bytearray(index)
    torn[48 + 16] ^= 1  # the second copy of the header differs while the app rewrites it
    stops(good, bytes(torn))
    moved = bytearray(index)
    moved[32] ^= 1
    moved[40:48] = struct.pack('=2I', *_wal_sums(bytes(moved[:40]), 0, 0, '='))
    stops(good, bytes(moved) * 2)  # the log was restarted with a new salt after the index was read
    salt1, salt2 = struct.unpack_from('>2I', good, 16)
    left = struct.pack('>6I', 2, 0, salt1, salt2, 1, 2) + bytes(page)  # this round's salt, but past the committed end
    for after in (left, left[:100], struct.pack('>6I', 2, 2, salt1 + 1, salt2, 0, 0) + bytes(page)):
        wal.write_bytes(good + after)
        shm.write_bytes(index)
        test.assertIn(last, texts())
    wal.write_bytes(good)
    shm.write_bytes(index)


def _reserved(path):
    """A new database that leaves 80 bytes free at the end of every page, as WCDB's do, then opened."""
    sqlite3.connect(path).execute('PRAGMA user_version = 1').connection.close()
    data = bytearray(Path(path).read_bytes())
    data[20] = 80
    data[105:107] = struct.pack('>H', chat_direct.PAGE - 80)  # the empty schema page's content now starts there
    Path(path).write_bytes(bytes(data))
    return sqlite3.connect(path)


def _encrypt_file(plain_path, target, salt):
    """Encrypt a plain database (and its uncheckpointed log) the way WeChat keeps them on disk."""
    aes = chat_direct._Aes(KEY)
    try:
        data = Path(plain_path).read_bytes()
        pages = [data[i:i + chat_direct.PAGE] for i in range(0, len(data), chat_direct.PAGE)]
        Path(target).write_bytes(b''.join(_cipher_page(aes, page, n, salt) for n, page in enumerate(pages, 1)))
        wal = Path(str(plain_path) + '-wal')
        if not wal.exists() or not wal.stat().st_size:
            return
        raw = wal.read_bytes()
        order = '>' if struct.unpack_from('>I', raw)[0] & 1 else '<'
        out, sums = bytearray(raw[:32]), struct.unpack_from('>2I', raw, 24)
        for off in range(32, len(raw) - 24 - chat_direct.PAGE + 1, 24 + chat_direct.PAGE):
            head = raw[off:off + 16]
            page = _cipher_page(aes, raw[off + 24:off + 24 + chat_direct.PAGE], struct.unpack_from('>I', head)[0], salt)
            sums = _wal_sums(page, *_wal_sums(head[:8], *sums, order), order)
            out += head + struct.pack('>2I', *sums) + page
        Path(str(target) + '-wal').write_bytes(bytes(out))
        _write_index(str(target) + '-wal', chat_direct.PAGE)
    finally:
        aes.close()


@unittest.skipUnless(sys.platform == 'win32', 'WeChat direct import reads through Windows CNG')
class DirectTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-direct-test-', ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.plain = self.root / 'plain'
        self.storage = self.root / 'xwechat_files' / 'wxid_me_ab12' / 'db_storage'
        for folder in (self.plain, self.storage / 'contact', self.storage / 'message'):
            folder.mkdir(parents=True)
        system_temp = self.root / 'system-temp'
        system_temp.mkdir()
        patcher = patch.object(tempfile, 'tempdir', str(system_temp))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.system_temp = system_temp

    def build(self, chats, *, unflushed=None, members=None):
        """chats: {user: [(seconds, sender, local_type, content, compressed)]}; unflushed rows stay in the log."""
        contact = _reserved(self.plain / 'contact.db')
        contact.execute('CREATE TABLE contact (id INTEGER PRIMARY KEY, username TEXT, local_type INTEGER, alias TEXT, '
                        'remark TEXT, nick_name TEXT)')
        contact.executemany('INSERT INTO contact (username, alias, remark, nick_name) VALUES (?, ?, ?, ?)', [
            (FRIEND, 'lin_alias', '小林', '林林'), (OTHER, '', '', '阿远'), ('123@chatroom', '', '', '群'),
            ('gh_news', '', '', '公众号')])
        if members:
            contact.execute('CREATE TABLE chat_room (id INTEGER PRIMARY KEY, username TEXT)')
            contact.execute('CREATE TABLE chatroom_member (room_id INTEGER, member_id INTEGER)')
            for index, (room, users) in enumerate(members.items(), 1):
                contact.execute('INSERT INTO chat_room VALUES (?, ?)', (index, room))
                contact.executemany('INSERT INTO chatroom_member SELECT ?, id FROM contact WHERE username = ?',
                                    [(index, user) for user in users])
        contact.commit()
        contact.close()
        db = _reserved(self.plain / 'message_0.db')
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA wal_autocheckpoint=0')
        db.execute('CREATE TABLE Name2Id (user_name TEXT, is_session INTEGER)')
        users = [ME, *chats]
        db.executemany('INSERT INTO Name2Id VALUES (?, 1)', [(user,) for user in users])
        ids = {user: index for index, user in enumerate(users, 1)}
        for user, rows in chats.items():
            table = 'Msg_' + hashlib.md5(user.encode()).hexdigest()
            db.execute(f'CREATE TABLE "{table}" (local_id INTEGER PRIMARY KEY, local_type INTEGER, sort_seq INTEGER, '
                       f'real_sender_id INTEGER, create_time INTEGER, message_content TEXT, '
                       f'WCDB_CT_message_content INTEGER)')
            db.executemany(f'INSERT INTO "{table}" (local_type, sort_seq, real_sender_id, create_time, message_content, '
                           f'WCDB_CT_message_content) VALUES (?, ?, ?, ?, ?, ?)',
                           [(kind, stamp * 1000, ids[sender], stamp, zstd.compress(text.encode()) if packed else text,
                             4 if packed else 0) for stamp, sender, kind, text, packed in rows])
        db.commit()
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        for user, rows in (unflushed or {}).items():
            table = 'Msg_' + hashlib.md5(user.encode()).hexdigest()
            db.executemany(f'INSERT INTO "{table}" (local_type, sort_seq, real_sender_id, create_time, message_content, '
                           f'WCDB_CT_message_content) VALUES (?, ?, ?, ?, ?, 0)',
                           [(kind, stamp * 1000, ids[sender], stamp, text) for stamp, sender, kind, text, _ in rows])
            db.commit()
        _encrypt_file(self.plain / 'contact.db', self.storage / 'contact' / 'contact.db', b'C' * 16)
        _encrypt_file(self.plain / 'message_0.db', self.storage / 'message' / 'message_0.db', b'M' * 16)
        db.close()

    def keys(self):
        return chat_direct.find_keys(self.storage, candidates=[None, [bytes(32), KEY]])

    def conversations(self, files):
        found, warnings = chat_sources.inspect(files, {})
        self.assertEqual(warnings, [])
        return list(found.values())

    def test_media_reads_wechat_originals_and_joins_to_exact_messages(self):
        from tests.test_chat_media import PNG, SILK, VALID_JPEG

        stamp = 1767231000
        image_hash, sticker_hash = [hashlib.md5(raw).hexdigest() for raw in (PNG, VALID_JPEG)]
        self.build({FRIEND: [(stamp, FRIEND, 3, f'<img md5="{image_hash}"/>', False),
                             (stamp, ME, 34, '', False),
                             (stamp, ME, 47, f'<emoji md5="{sticker_hash}"/>', False)]})
        table = chat_direct._table(FRIEND)
        message = self.plain / 'message_0.db'
        with contextlib.closing(sqlite3.connect(message)) as db, db:
            db.execute(f'ALTER TABLE "{table}" ADD server_id INTEGER')
            db.execute(f'UPDATE "{table}" SET server_id=9000+local_id')
        _encrypt_file(message, self.storage / 'message' / message.name, b'M' * 16)

        def resource(folder, name, statements):
            target = self.storage / folder / name
            target.parent.mkdir(exist_ok=True)
            plain = self.plain / name
            with contextlib.closing(_reserved(plain)) as db, db:
                for sql, params in statements:
                    db.execute(sql, params)
            _encrypt_file(plain, target, b'R' * 16)

        resource('message', 'message_resource.db', [
            ('CREATE TABLE ChatName2Id(user_name)', ()), ('CREATE TABLE SenderName2Id(user_name)', ()),
            ('INSERT INTO ChatName2Id VALUES (?)', (FRIEND,)), ('INSERT INTO SenderName2Id VALUES (?)', (FRIEND,)),
            ('CREATE TABLE MessageResourceInfo(chat_id,sender_id,message_local_id,message_svr_id,message_local_type)', ()),
            ('INSERT INTO MessageResourceInfo VALUES (1,1,1,9001,3)', ()),
        ])
        resource('hardlink', 'hardlink.db', [
            ('CREATE TABLE dir2id(username)', ()), ('INSERT INTO dir2id VALUES ("bucket"),("2026-01")', ()),
            ('CREATE TABLE image_hardlink_info_v4(md5,file_name,dir1,dir2)', ()),
            ('INSERT INTO image_hardlink_info_v4 VALUES (?,"original.dat",1,2)', (image_hash,)),
        ])
        resource('message', 'media_0.db', [
            ('CREATE TABLE Name2Id(user_name)', ()), ('INSERT INTO Name2Id VALUES (?)', (FRIEND,)),
            ('CREATE TABLE VoiceInfo(chat_name_id,local_id,svr_id,create_time,voice_data)', ()),
            ('INSERT INTO VoiceInfo VALUES (1,2,9002,?,?)', (stamp, SILK)),
        ])
        for relative, raw in [('msg/attach/bucket/2026-01/Img/original.dat', PNG),
                              ('cache/2026-01/Emoticon/PersistStore/arbitrary', VALID_JPEG)]:
            path = self.storage.parent / relative
            path.parent.mkdir(parents=True)
            path.write_bytes(raw)
        direct = chat_media_import.DirectMedia('wechat')
        with patch.object(chat_direct, '_running_keys', return_value=[[KEY]]):
            files, warnings = chat_direct.export(storage=self.storage, selected={FRIEND: '小林'}, media=direct)
        self.assertEqual(warnings, [])
        self.assertEqual(list(self.system_temp.iterdir()), [])
        found, _ = chat_sources.inspect(files, {}, companion='companion')
        stage = {'files': files, 'found': found}
        direct.attach(stage)
        chat_media_import.select_stickers(found, collect=True)
        item, = found.values()
        self.assertEqual(item['_direct_report'], ('wechat', 0, 0))
        raw = chat_sources.prepare(files, found, list(found))
        with zipfile.ZipFile(io.BytesIO(raw)) as package:
            rows = json.loads(package.read('import.json'))['conversations'][0]['messages']
            refs = [row['media'][0] for row in rows]
            self.assertEqual([row['original_id'].rsplit('/', 1)[-1] for row in rows], ['1', '2', '3'])
            self.assertEqual([package.read(ref['path']) for ref in refs], [PNG, SILK, VALID_JPEG])
            self.assertEqual(refs[1]['status'], 'decoder_required')
            self.assertTrue(refs[2]['recent_sticker'])

    def test_monthly_emoticon_cache_requires_matching_decoded_content(self):
        from tests.test_chat_media import PNG, VALID_JPEG, ref

        account = self.storage.parent
        cache = account / 'cache' / '2026-12' / 'Emoticon' / 'bucket'
        cache.mkdir(parents=True)
        digest = hashlib.md5(PNG).hexdigest()
        wrong = hashlib.md5(VALID_JPEG).hexdigest()
        (cache / digest).write_bytes(PNG)
        (cache / wrong).write_bytes(b'not an image')
        photo = ref(1, kind='sticker', content_md5=digest)
        unsupported = ref(2, kind='sticker', content_md5=wrong)
        resolver = chat_media_import._wechat_stickers(account, [photo, unsupported])
        self.assertEqual(resolver(photo).path.read_bytes(), PNG)
        with self.assertRaisesRegex(chat_media_import.media.MediaError, 'sticker_candidate_unreadable'):
            resolver(unsupported)

    def test_media_report_explains_incomplete_scan_without_raw_errors(self):
        direct = chat_media_import.DirectMedia('wechat')
        for name, code in [('message_resource.db', 'database_changed_during_copy'),
                           ('media_0.db', 'unstructured exception with private details')]:
            with patch.object(chat_media_import.media, 'decrypt_database',
                              side_effect=chat_media_import.media.MediaError(code)):
                direct.snapshot_wechat(self.plain, self.storage, self.storage / 'message' / name, b'')
        with patch.object(chat_media_import.media, 'wechat_media_refs',
                          side_effect=chat_media_import.media.MediaError('unsupported_wechat_media_schema')):
            (self.plain / 'message_0.db').touch()
            files = [('one.jsonl', '{"id":"peer/message_0.db/table/1"}'),
                     ('two.jsonl', '{"id":"peer/message_0.db/table/2"}')]
            direct.read(files, self.plain, self.storage.parent, 'test')
        found = {key: {'_input': i, 'messages': []} for i, key in enumerate(('one', 'two'))}
        direct.attach({'files': files, 'found': found})
        result = chat_media_import.save_report(self.root, 'test', found)
        report = json.loads(Path(result['media_report']).read_text(encoding='utf-8'))['微信']
        self.assertEqual(report['扫描未完成'], 1)
        self.assertEqual(report['扫描未完成详情'], [
            {'阶段': '扫描媒体消息', '数据库': 'message_0.db', '错误码': 'unsupported_wechat_media_schema'},
            {'阶段': '生成媒体索引副本', '数据库': 'media_0.db', '错误码': 'database_snapshot_failed'},
            {'阶段': '生成媒体索引副本', '数据库': 'message_resource.db', '错误码': 'database_changed_during_copy'},
        ])

    def test_export_reads_private_chats_with_log_and_compression_and_leaves_no_plain_copy(self):
        share = '<msg><appmsg><title>一篇文章</title></appmsg></msg>'
        self.build({FRIEND: [(1767231000, FRIEND, 1, '早上好', False), (1767231060, ME, 1, '早，今天去哪', True),
                             (1767231120, FRIEND, 3, '<img/>', False), (1767231180, FRIEND, 10000, '撤回了一条消息', False),
                             (1767231240, ME, (5 << 32) | 49, share, False)],
                    OTHER: [(1767100000, OTHER, 1, '好久不见', False)],
                    '123@chatroom': [(1767300000, OTHER, 1, 'wxid_other:\n群里的话', False)],
                    'gh_news': [(1767300000, 'gh_news', 1, '推送', False)]},
                   unflushed={FRIEND: [(1767232000, FRIEND, 1, '还在日志里的一句', False)]})
        self.assertTrue((self.storage / 'message' / 'message_0.db-wal').stat().st_size)
        files = chat_direct.export('', storage=self.storage, keys=self.keys())
        rows = self.conversations(files)
        self.assertEqual([item['title'] for item in rows], ['小林', '阿远'])
        friend = rows[0]['messages']
        self.assertEqual([(row['speaker'], row['text']) for row in friend], [
            ('小林', '早上好'), ('用户', '早，今天去哪'), ('小林', '[图片]'), ('用户', '[分享] 一篇文章'),
            ('小林', '还在日志里的一句')])
        self.assertEqual({item['source'] for item in rows}, {'wechat'})
        self.assertEqual(list(self.system_temp.iterdir()), [])
        self.assertEqual([item['title'] for item in self.conversations(
            chat_direct.export('林林', storage=self.storage, keys=self.keys()))], ['小林'])
        self.assertEqual([item['title'] for item in self.conversations(
            chat_direct.export('lin_alias', storage=self.storage, keys=self.keys()))], ['小林'])
        with self.assertRaisesRegex(ValueError, '没找到和「老王」的私聊'):
            chat_direct.export('老王', storage=self.storage, keys=self.keys())
        self.assertEqual(list(self.system_temp.iterdir()), [])

    def test_wechat_files_are_only_read(self):
        self.build({FRIEND: [(1767231000, FRIEND, 1, '你好', False)]})
        before = {path: (path.stat().st_mtime_ns, path.read_bytes()) for path in self.storage.rglob('*') if path.is_file()}
        chat_direct.export('', storage=self.storage, keys=self.keys())
        after = {path: (path.stat().st_mtime_ns, path.read_bytes()) for path in self.storage.rglob('*') if path.is_file()}
        self.assertEqual(before, after)

    def test_catalog_lists_older_private_chats_and_exports_selected_group_speakers(self):
        stamp = 1767231000
        room = '123@chatroom'
        older = {f'friend{i}': [(stamp - i, f'friend{i}', 1, '旧消息', False)] for i in range(40)}
        self.build({**older, FRIEND: [(stamp, FRIEND, 1, '私聊', False)],
                    OTHER: [(stamp, OTHER, 1, '私聊', False)],
                    room: [(stamp + 1, OTHER, 1, 'wxid_other:\n群里的话', True),
                           (stamp + 2, ME, 1, '我在群里的话', False)]})
        scope, catalog = chat_direct.export(storage=self.storage, keys=self.keys(), catalog=True)
        self.assertEqual(len(catalog), 43)
        self.assertEqual((catalog[0]['title'], catalog[0]['group'], catalog[0]['last'], catalog[0]['count']),
                         ('群', True, stamp + 2, 2))
        self.assertEqual(catalog[-1]['id'], 'friend39')
        with self.assertRaisesRegex(ValueError, '请重新读取会话列表'):
            chat_direct.export(storage=self.storage, keys=self.keys(), selected={room: '群'}, scope='different')
        files, warnings = chat_direct.export(storage=self.storage, keys=self.keys(), selected={room: '群'}, scope=scope)
        self.assertEqual(warnings, [])
        group, = self.conversations(files)
        self.assertEqual([(row['speaker'], row['text'], row['role']) for row in group['messages']],
                         [('阿远', '群里的话', ''), ('用户', '我在群里的话', 'user')])

    def test_unnamed_group_uses_members_and_keeps_the_same_title_in_preview(self):
        room, missing = '456@chatroom', '789@chatroom'
        stamp = 1767231000
        self.build({FRIEND: [(stamp, FRIEND, 1, '私聊', False)],
                    room: [(stamp + 1, FRIEND, 1, '群聊', False)],
                    missing: [(stamp + 2, ME, 1, '群聊', False)]},
                   members={room: [FRIEND, OTHER]})
        options = {'storage': self.storage, 'keys': self.keys()}
        scope, catalog = chat_direct.export(catalog=True, **options)
        titles = {row['id']: row['title'] for row in catalog}
        self.assertEqual(titles, {FRIEND: '小林', room: '小林、阿远', missing: '未命名群聊'})
        files, warnings = chat_direct.export(selected={room: titles[room]}, scope=scope, **options)
        self.assertEqual(warnings, [])
        group, = self.conversations(files)
        self.assertEqual(group['title'], titles[room])

    def test_long_chat_is_cut_by_time_and_each_part_stays_readable(self):
        rows = [(1767231000 + i * 86400 * 10, FRIEND if i % 2 else ME, 'x' * 300 + str(i)) for i in range(120)]
        with patch.object(chat_direct, 'FILE_LIMIT', 8000):
            files = list(chat_direct.files_for(FRIEND, '小林', [(t, s == ME, x) for t, s, x in rows], 1))
        self.assertGreater(len(files), 2)
        self.assertTrue(all(len(data) <= 8000 for _, data in files))
        found = self.conversations(files)
        self.assertEqual(sum(len(item['messages']) for item in found), len(rows))
        self.assertTrue(all(item['title'].startswith('小林（') for item in found))
        self.assertEqual(len({item['title'] for item in found}), len(found))

    def test_batch_over_limit_keeps_the_most_recent_parts(self):
        self.build({FRIEND: [(1767231000 + i, FRIEND, 1, f'{i:04d}' + 'y' * 200, False) for i in range(200)]})
        with patch.object(chat_direct, 'FILE_LIMIT', 6000), patch.object(chat_direct, 'TOTAL_LIMIT', 15000):
            files = chat_direct.export('小林', storage=self.storage, keys=self.keys())
        self.assertLessEqual(sum(len(data) for _, data in files), 15000)
        texts = [row['text'] for item in self.conversations(files) for row in item['messages']]
        self.assertTrue(texts[-1].startswith('0199'))
        self.assertFalse(any(text.startswith('0000') for text in texts))

    def test_selected_batch_reports_partial_and_missing_chats_and_keeps_looking_for_ones_that_fit(self):
        found = {user: (user, 1, 1) for user in ('long', 'oversize', 'short')}
        rows = {'long': [(1, False, f'{i}: ' + 'x' * 200) for i in range(12)],
                'oversize': [(1, False, 'x' * 2000)], 'short': [(1, False, '短')]}
        with patch.object(chat_direct, 'FILE_LIMIT', 1000), patch.object(chat_direct, 'TOTAL_LIMIT', 1000):
            files, warnings = chat_direct.pack(found, {}, '', rows.get, selected={key: key for key in found})
        self.assertEqual([row['file'] for row in warnings], ['long', 'oversize'])
        self.assertTrue(all('未进入本次预览' in row['reason'] for row in warnings))
        self.assertEqual(self.conversations(files)[-1]['title'], 'short')
        self.assertLessEqual(sum(len(data) for _, data in files), 1000)

    def test_a_damaged_page_stops_the_import_instead_of_misreading(self):
        self.build({FRIEND: [(1767231000 + i, FRIEND, 1, f'第{i}句' + 'y' * 200, False) for i in range(40)]})
        path = self.storage / 'message' / 'message_0.db'
        data = bytearray(path.read_bytes())
        page = chat_direct.PAGE
        self.assertGreater(len(data), 3 * page)
        data[2 * page + 100] ^= 1  # page 3
        path.write_bytes(bytes(data))
        with self.assertRaisesRegex(ValueError, '有一处对不上'):
            chat_direct.export('', storage=self.storage, keys=self.keys())
        self.assertEqual(list(self.system_temp.iterdir()), [])
        path.write_bytes(bytes(data[:2 * page + 100]))  # cut short in the middle of a page
        with self.assertRaisesRegex(ValueError, '有一处对不上'):
            chat_direct.export('', storage=self.storage, keys=self.keys())

    def test_a_damaged_log_stops_the_import_instead_of_dropping_messages(self):
        self.build({FRIEND: [(1767231000, FRIEND, 1, '早上好', False)]},
                   unflushed={FRIEND: [(1767232000, FRIEND, 1, '还在日志里的一句', False)]})
        _check_damaged_log(self, self.storage / 'message' / 'message_0.db-wal', chat_direct.PAGE,
                           lambda: chat_direct.export('', storage=self.storage, keys=self.keys()), '微信的聊天文件')

    def test_errors_say_what_to_do(self):
        self.build({FRIEND: [(1767231000, FRIEND, 1, '你好', False)]})
        with self.assertRaisesRegex(ValueError, '读不到聊天记录'):
            chat_direct.find_keys(self.storage, candidates=[None, None])
        with self.assertRaisesRegex(ValueError, '可能是微信更新了'):
            chat_direct.find_keys(self.storage, candidates=[[bytes(32)]])
        with patch.object(chat_direct, '_processes', return_value=[]), patch.object(chat_direct, '_kernel'):
            with self.assertRaisesRegex(ValueError, '微信没有打开'):
                chat_direct.find_keys(self.storage)
        with self.assertRaisesRegex(ValueError, '没找到电脑版微信'):
            chat_direct.export('', storage=self.root / 'nowhere')
        appdata = self.root / 'appdata'
        config = appdata / 'Tencent' / 'xwechat' / 'config'
        config.mkdir(parents=True)
        (config / 'a.ini').write_text(str(self.root), encoding='utf-8')
        self.assertEqual(chat_direct.accounts(appdata), [self.storage])

    def test_aes_matches_the_published_cbc_vector(self):
        # NIST SP 800-38A F.2.6, CBC-AES256.Decrypt, first block.
        key = bytes.fromhex('603deb1015ca71be2b73aef0857d77811f352c073b6108d72d9810a30914dff4')
        aes = chat_direct._Aes(key)
        try:
            plain = aes.decrypt(bytes.fromhex('f58c4c04d6e5f1ba779eabfb5f7bfbd6'), bytes(range(16)))
        finally:
            aes.close()
        self.assertEqual(plain.hex(), '6bc1bee22e409f96e93d7e117393172a')


class LiveLogTests(unittest.TestCase):
    """The log of a real SQLite database while it is being written: only what is committed is read, and no error."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-live-log-test-', ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'live.db'
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(self.db.close)
        for pragma in ('page_size = 4096', 'journal_mode = WAL', 'wal_autocheckpoint = 0', 'cache_size = 2'):
            self.db.execute('PRAGMA ' + pragma)
        self.db.execute('CREATE TABLE t (x TEXT)')
        self.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        self.db.executemany('INSERT INTO t VALUES (?)', [('已提交' + 'y' * 500,)] * 20)

    def committed(self):
        """Rows in the main file with the committed log pages laid over it, read as SQLite would."""
        shm, wal = chat_direct._read_log(self.path)
        frames, pages = chat_direct._wal_frames(wal, chat_direct.DAMAGED, shm)
        data = self.path.read_bytes()
        copy = self.path.with_name('copy.db')
        copy.write_bytes(b''.join(frames.get(n) or data[(n - 1) * 4096:n * 4096] for n in range(1, pages + 1)))
        with contextlib.closing(sqlite3.connect(copy)) as plain:
            return plain.execute('SELECT x FROM t').fetchall()

    def test_a_write_in_progress_is_left_out(self):
        log = Path(str(self.path) + '-wal')
        before = log.stat().st_size
        self.db.execute('BEGIN')
        self.db.executemany('INSERT INTO t VALUES (?)', [('未提交' + 'z' * 500,)] * 200)  # spills past the cache
        self.assertGreater(log.stat().st_size, before)  # uncommitted frames are already in the log
        self.assertEqual(len(self.committed()), 20)
        self.db.execute('ROLLBACK')

    def test_what_a_rolled_back_write_left_is_left_out(self):
        self.db.execute('BEGIN')
        self.db.executemany('INSERT INTO t VALUES (?)', [('未提交' + 'z' * 500,)] * 200)
        self.db.execute('ROLLBACK')
        self.db.execute("INSERT INTO t VALUES ('回滚后的一句')")
        rows = self.committed()
        self.assertEqual((len(rows), rows[-1]), (21, ('回滚后的一句',)))

    def test_a_checkpoint_of_newer_writes_while_reading_is_caught(self):
        shm, _ = chat_direct._read_log(self.path)
        self.db.execute('PRAGMA wal_checkpoint(PASSIVE)')  # copies only what the index read already counted
        chat_direct._log_kept_still(self.path, shm, chat_direct.DAMAGED)
        self.db.execute("UPDATE t SET x = '提交后'")  # committed after the index was read ...
        self.db.execute('PRAGMA wal_checkpoint(PASSIVE)')  # ... and copied into the main file before it is read
        with self.assertRaisesRegex(ValueError, '有一处对不上'):
            chat_direct._log_kept_still(self.path, shm, chat_direct.DAMAGED)
        shm, _ = chat_direct._read_log(self.path)
        self.db.execute("UPDATE t SET x = '再提交'")
        self.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')  # the log restarted
        with self.assertRaisesRegex(ValueError, '有一处对不上'):
            chat_direct._log_kept_still(self.path, shm, chat_direct.DAMAGED)

    def test_a_restart_between_the_two_parts_of_the_index_is_not_mixed(self):
        """The index is read in two parts. The log restarting, and its new round copied in, between them: the header of
        the old round and the checkpoint record of the new one are never put together and let through."""
        self.db.execute("UPDATE t SET x = '提交前'")
        shm, _ = chat_direct._read_log(self.path)
        real, restarts = open, []

        def restart():
            self.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            self.db.execute("UPDATE t SET x = '提交后'")  # the log starts over, with a new salt
            self.db.execute('PRAGMA wal_checkpoint(PASSIVE)')

        class Torn:
            def __init__(self, handle, times):
                self.handle, self.times = handle, times

            def __enter__(self):
                return self

            def __exit__(self, *rest):
                self.handle.close()

            def seek(self, at):
                return self.handle.seek(at)

            def read(self, n):
                data = self.handle.read(n)
                if n == 120 and len(restarts) < self.times:
                    restarts.append(n)
                    restart()  # right after the header, before the checkpoint record
                return data

        def torn(times):
            return patch.object(chat_direct, 'open', create=True,
                                new=lambda path, *rest, **named: Torn(real(path, *rest, **named), times))

        with torn(1), self.assertRaisesRegex(ValueError, '有一处对不上'):
            chat_direct._log_kept_still(self.path, shm, chat_direct.DAMAGED)
        self.assertEqual(len(restarts), 1)
        restarts.clear()
        with torn(3):
            self.assertIsNone(chat_direct._read_index(self.path))  # never still: try again later
            with self.assertRaisesRegex(ValueError, '有一处对不上'):
                chat_direct._wal_index(None, chat_direct.DAMAGED)


@unittest.skipUnless(sys.platform == 'win32', 'WeChat direct import reads through Windows CNG')
class WindowTests(unittest.TestCase):
    def setUp(self):
        rooms = test_two_rooms.TwoRoomsTests()
        rooms.setUp()
        self.addCleanup(rooms.doCleanups)
        self.work, self.app, _ = rooms.open()
        self.life = self.work.sibling

    def call(self, action, stage=None, **body):
        return self.app.window_action('import_assistant_' + action, {
            'space': self.life.space_id, 'kind': 'life', 'id': stage and stage['id'], **body})

    def test_read_from_wechat_goes_through_the_same_preview_and_confirm(self):
        line = {'c': FRIEND, 'n': '小林', 'me': False, 't': 1767231000, 'x': '直连带来的一句'}
        files = [('wechat-1-1.jsonl', json.dumps(line, ensure_ascii=False).encode('utf-8'))]
        stage = self.call('open')
        with patch.object(chat_direct, 'export', return_value=files) as export:
            stage = self.call('files', stage, direct='wechat', who=' 小林 ')
        direct = export.call_args.kwargs['media']
        self.assertEqual(direct.platform, 'wechat')
        export.assert_called_once_with(' 小林 ', media=direct)
        row, = stage['conversations']
        self.assertEqual((row['source'], row['title'], row['owner']), ('wechat', '小林', 'dafeiyu'))
        self.call('confirm', stage, conversations=[row['id']])
        self.assertTrue(chat_archive.search(self.life.net, '直连带来', self.life.label))

    def test_wechat_problem_reaches_the_window_in_words(self):
        stage = self.call('open')
        with patch.object(chat_direct, 'export', side_effect=chat_direct.DirectError(chat_direct.NOT_RUNNING)):
            with self.assertRaisesRegex(ValueError, '微信没有打开'):
                self.call('files', stage, direct='wechat', who='')
        self.assertEqual(self.call('status', stage)['state'], 'ready')

    def test_direct_catalog_requires_a_current_explicit_selection_before_preview(self):
        stage = self.call('open')
        room = '123@chatroom'
        catalog = [{'id': room, 'title': '群', 'group': True, 'last': 1767231000, 'count': 1}]
        line = {'c': room, 'n': '群', 's': '小林', 'me': False, 't': 1767231000, 'x': '明确勾选的群消息'}
        files = [('wechat-1-1.jsonl', json.dumps(line, ensure_ascii=False).encode('utf-8'))]
        warning = {'file': '群', 'reason': '有 1 段未进入本次预览。'}
        with patch.object(chat_direct, 'export', side_effect=[('fake-source', catalog), (files, [warning])]) as export:
            stage = self.call('catalog', stage, direct='wechat')
            self.assertEqual(stage['direct_catalog'], {'platform': 'wechat', 'chats': catalog})
            self.assertEqual(stage['conversations'], [])
            with self.assertRaisesRegex(ValueError, '当前列表'):
                self.call('files', stage, direct='wechat', direct_selection=[FRIEND])
            stage = self.call('files', stage, direct='wechat', direct_selection=[room])
        self.assertEqual(export.call_count, 2)
        direct = export.call_args.kwargs['media']
        self.assertEqual(direct.platform, 'wechat')
        export.assert_called_with(selected={room: '群'}, scope='fake-source', media=direct)
        self.assertIsNone(stage['direct_catalog'])
        self.assertTrue(stage['direct_preview'])
        self.assertTrue(self.call('status', stage)['direct_preview'])
        self.assertEqual(stage['warnings'], [warning])
        row, = stage['conversations']
        self.assertEqual(row['sample'][0]['speaker'], '小林')
        self.call('confirm', stage, conversations=[row['id']])
        self.assertTrue(chat_archive.search(self.life.net, '明确勾选的群消息', self.life.label))


if __name__ == '__main__':
    unittest.main()
