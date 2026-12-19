"""Reading private chats straight from desktop QQ NT, against encrypted look-alike databases built here."""
import hashlib
import hmac
import io
import json
from pathlib import Path
import sqlite3
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from memorynet import chat_archive, chat_direct, chat_import, chat_qq, chat_sources
from tests import test_two_rooms
from tests.test_chat_direct import _check_damaged_log, _encrypt, _wal_sums, _write_index

PASS = b'abcd1234EFGH5678'
ME, LIN, YUAN, NOBODY = 'u_me', 'u_lin', 'u_yuan', 'u_nobody'


def _varint(value):
    out = bytearray()
    while True:
        byte, value = value & 0x7F, value >> 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _field(number, value):
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    value = value.encode() if isinstance(value, str) else value
    return _varint(number << 3 | 2) + _varint(len(value)) + value


def _content(*elements):
    """Column 40800: one element message per {field: value}."""
    return b''.join(_field(40800, b''.join(_field(k, v) for k, v in element.items())) for element in elements)


def text(words):
    return {45001: 7, 45002: 1, 45101: words, 45102: 0}


def _cipher_page(aes, plain, number, salt, passphrase=PASS):
    """A page as QQ NT writes it: encrypted body, then IV, HMAC-SHA1 and padding in the 48 reserved bytes."""
    start = 16 if number == 1 else 0
    iv = hashlib.sha256(salt + struct.pack('<I', number)).digest()[:16]
    body = (salt if number == 1 else b'') + _encrypt(aes, plain[start:chat_qq.PAGE - 48], iv) + iv
    mac = hmac.new(chat_qq._keys(passphrase, salt)[1], body[start:], hashlib.sha1)
    mac.update(struct.pack('<I', number))
    return body + mac.digest() + bytes(12)


def _reserved(path):
    sqlite3.connect(path).execute('PRAGMA user_version = 1').connection.close()
    data = bytearray(Path(path).read_bytes())
    data[20] = 48
    data[105:107] = struct.pack('>H', chat_qq.PAGE - 48)
    Path(path).write_bytes(bytes(data))
    return sqlite3.connect(path)


def _encrypt_file(plain_path, target, salt, passphrase=PASS):
    aes = chat_direct._Aes(chat_qq._keys(passphrase, salt)[0])
    try:
        data = Path(plain_path).read_bytes()
        pages = [data[i:i + chat_qq.PAGE] for i in range(0, len(data), chat_qq.PAGE)]
        Path(target).write_bytes(b'Q' * chat_qq.HEADER + b''.join(
            _cipher_page(aes, page, n, salt, passphrase) for n, page in enumerate(pages, 1)))
        wal = Path(str(plain_path) + '-wal')
        if not wal.exists() or not wal.stat().st_size:
            return
        raw = wal.read_bytes()
        order = '>' if struct.unpack_from('>I', raw)[0] & 1 else '<'
        out, sums = bytearray(raw[:32]), struct.unpack_from('>2I', raw, 24)
        for off in range(32, len(raw) - 24 - chat_qq.PAGE + 1, 24 + chat_qq.PAGE):
            head = raw[off:off + 16]
            page = _cipher_page(aes, raw[off + 24:off + 24 + chat_qq.PAGE], struct.unpack_from('>I', head)[0], salt,
                                passphrase)
            sums = _wal_sums(page, *_wal_sums(head[:8], *sums, order), order)
            out += head + struct.pack('>2I', *sums) + page
        Path(str(target) + '-wal').write_bytes(bytes(out))
        _write_index(str(target) + '-wal', chat_qq.PAGE)
    finally:
        aes.close()


@unittest.skipUnless(sys.platform == 'win32', 'QQ direct import reads through Windows CNG')
class QQTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-qq-test-', ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.plain = self.root / 'plain'
        self.storage = self.root / 'docs' / 'Tencent Files' / '10001' / 'nt_qq' / 'nt_db'
        for folder in (self.plain, self.storage):
            folder.mkdir(parents=True)
        system_temp = self.root / 'system-temp'
        system_temp.mkdir()
        patcher = patch.object(tempfile, 'tempdir', str(system_temp))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.system_temp = system_temp

    def build(self, rows, *, unflushed=(), profile_pass=PASS, groups=(), group_titles=()):
        """rows: [(seconds, peer, sender, content)]; unflushed rows stay in the log."""
        db = _reserved(self.plain / 'nt_msg.db')
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA wal_autocheckpoint=0')
        db.execute('CREATE TABLE c2c_msg_table ("40001" INTEGER PRIMARY KEY, "40003" INTEGER, "40020" TEXT, '
                   '"40021" TEXT, "40027" INTEGER, "40050" INTEGER, "40800" BLOB)')
        db.execute('CREATE TABLE recent_contact_v3_table ("40021" TEXT, "40095" TEXT, "40093" TEXT, "40027" INTEGER)')
        db.executemany('INSERT INTO recent_contact_v3_table VALUES (?, ?, ?, ?)',
                       [(YUAN, '', '阿远', 20002), (NOBODY, '', '', 0)])
        uins = {LIN: 20001, YUAN: 20002, NOBODY: 0}
        insert = 'INSERT INTO c2c_msg_table ("40003", "40020", "40021", "40027", "40050", "40800") VALUES (?, ?, ?, ?, ?, ?)'
        db.executemany(insert, [(i, sender, peer, uins[peer], stamp, content)
                                for i, (stamp, peer, sender, content) in enumerate(rows)])
        if groups:
            db.execute('CREATE TABLE group_msg_table ("40001" INTEGER PRIMARY KEY, "40003" INTEGER, "40013" INTEGER, '
                       '"40020" TEXT, "40021" TEXT, "40033" INTEGER, "40050" INTEGER, "40090" TEXT, "40093" TEXT, "40800" BLOB)')
            db.executemany('INSERT INTO group_msg_table VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)', groups)
        db.commit()
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        for stamp, peer, sender, content in unflushed:
            db.execute(insert, (999, sender, peer, uins[peer], stamp, content))
            db.commit()
        profile = _reserved(self.plain / 'profile_info.db')
        profile.execute('CREATE TABLE profile_info_v6 ("1000" TEXT, "1001" TEXT, "1002" INTEGER, "20002" TEXT, '
                        '"20009" TEXT)')
        profile.executemany('INSERT INTO profile_info_v6 VALUES (?, ?, ?, ?, ?)',
                            [(LIN, '', 20001, '林林', '小林'), (ME, '', 10001, '我', '')])
        profile.commit()
        profile.close()
        _encrypt_file(self.plain / 'nt_msg.db', self.storage / 'nt_msg.db', b'M' * 16)
        _encrypt_file(self.plain / 'profile_info.db', self.storage / 'profile_info.db', b'P' * 16, profile_pass)
        if group_titles:
            group_info = self.plain / 'group_info.db'
            with _reserved(group_info) as info:
                info.execute('CREATE TABLE group_detail_info_ver1 ("60001" INTEGER, "60002" TEXT, "60007" TEXT, '
                             '"60026" TEXT, "60267" TEXT)')
                info.executemany('INSERT INTO group_detail_info_ver1 VALUES (?, ?, ?, ?, ?)', group_titles)
            info.close()
            _encrypt_file(group_info, self.storage / group_info.name, b'G' * 16)
        db.close()

    def export(self, who=''):
        return chat_qq.export(who, storage=self.storage, passphrase=PASS)

    def conversations(self, files):
        found, warnings = chat_sources.inspect(files, {})
        self.assertEqual(warnings, [])
        return list(found.values())

    def sample(self, **options):
        ark = json.dumps({'app': 'com.tencent.miniapp', 'prompt': '一个小程序'})
        self.build([
            (1767231000, LIN, LIN, _content(text('早上好'))),
            (1767231060, LIN, ME, _content(text('早，看这个'), {45002: 2, 45003: 0, 45402: 'a.jpg'})),
            (1767231120, LIN, LIN, _content({45002: 6, 47601: 212, 47602: '/托腮'})),
            (1767231180, LIN, '', _content({45002: 8, 47201: 1})),                       # grey tip, no sender
            (1767231240, LIN, LIN, _content({45002: 7, 47401: 1}, text('回你上面那句'))),  # a quote, then words
            (1767231300, LIN, ME, _content({45002: 10, 47901: ark})),
            (1767231360, LIN, LIN, _content({45002: 21, 48153: '通话时长 02:44'})),
            (1767231420, LIN, ME, _content({45002: 3, 45402: '报告.pdf'})),
            (1767100000, YUAN, YUAN, _content(text('好久不见'))),
            (1767000000, NOBODY, NOBODY, _content(text('没名字的人'))),
            (1767000100, NOBODY, NOBODY, b'\xff\xff\xff'),                               # damaged: left out
        ], unflushed=[(1767232000, LIN, LIN, _content(text('还在日志里的一句')))], **options)

    def test_group_catalog_uses_metadata_and_selection_exports_members_and_direction(self):
        stamp, room = 1767240000, '90210'
        owner_uid, other_uid = 'u_' + 'a' * 22, 'u_' + 'b' * 22
        self.sample(groups=[(1, 0, LIN, room, 20001, stamp, '群里的小林', '林林', _content(text('我是小林'))),
                            (2, 0, YUAN, room, 20002, stamp, '', '阿远', _content(text('我是阿远'))),
                            (3, 2, ME, room, 10001, stamp + 1, '', '我的昵称', _content(text('我是自己'))),
                            (4, 3, ME, room, 0, stamp + 2, '', '', _content(text('系统消息'))),
                            (1, 0, LIN, '90500', 20001, stamp - 1, '', '林林', _content(text('另一群'))),
                            (1, 0, LIN, '90600', 20001, stamp - 2, '', '林林', _content(text('没有群资料')))],
                    group_titles=[(int(room), owner_uid, ' 体育小组 ', None, other_uid),
                                  (90500, other_uid, other_uid, '', owner_uid)])
        options = {'storage': self.storage, 'passphrase': PASS}
        with patch.object(chat_qq, 'message_text', side_effect=AssertionError('catalog must not decode content')):
            scope, catalog = chat_qq.export(catalog=True, **options)
        self.assertEqual(len(catalog), 6)
        self.assertEqual((catalog[0]['id'], catalog[0]['group'], catalog[0]['last'], catalog[0]['count']),
                         ('group:90210', True, stamp + 1, 3))
        self.assertEqual([(row['id'], row['title']) for row in catalog if row['group']],
                         [('group:90210', '体育小组'), ('group:90500', '群聊 90500'), ('group:90600', '群聊 90600')])
        files, warnings = chat_qq.export(selected={'group:90210': '体育小组'}, scope=scope, **options)
        self.assertEqual(warnings, [])
        group, = self.conversations(files)
        self.assertEqual((group['source'], group['title']), ('qq', '体育小组'))
        self.assertEqual([(row['speaker'], row['role']) for row in group['messages']],
                         [('群里的小林', ''), ('阿远', ''), ('用户', 'user')])
        files, warnings = chat_qq.export(selected={'group:90500': '群聊 90500'}, scope=scope, **options)
        self.assertEqual(warnings, [])
        fallback, = self.conversations(files)
        self.assertEqual(fallback['title'], '群聊 90500')

    def test_group_remarks_prefer_display_text_and_can_be_missing_from_schema(self):
        uid = 'u_' + 'aB1_-' * 4 + 'cD'
        db = sqlite3.connect(self.plain / 'group_info.db')
        self.addCleanup(db.close)
        with db:
            db.execute('CREATE TABLE group_detail_info_ver1 ("60001" INTEGER, "60007" TEXT)')
            db.executemany('INSERT INTO group_detail_info_ver1 VALUES (?, ?)',
                           [(90210, '原来的群名'), (90500, '体育小组'), (90600, '  ')])
        self.assertEqual(chat_qq._group_names(self.plain), {'90210': '原来的群名', '90500': '体育小组'})
        with db:
            db.execute('ALTER TABLE group_detail_info_ver1 ADD COLUMN "60026" TEXT')
            db.executemany('UPDATE group_detail_info_ver1 SET "60026" = ? WHERE "60001" = ?',
                           [(' 群备注 ', 90210), (f' {uid} ', 90500)])
        self.assertEqual(chat_qq._group_names(self.plain), {'90210': '群备注', '90500': '体育小组'})

    def test_export_reads_private_chats_with_log_and_names_and_leaves_no_plain_copy(self):
        self.sample()
        self.assertTrue((self.storage / 'nt_msg.db-wal').stat().st_size)
        rows = self.conversations(self.export())
        self.assertEqual([item['title'] for item in rows], ['小林', '阿远', NOBODY])
        self.assertEqual({item['source'] for item in rows}, {'qq'})
        self.assertEqual([(row['speaker'], row['text']) for row in rows[0]['messages']], [
            ('小林', '早上好'), ('用户', '早，看这个 [图片]'), ('小林', '[托腮]'), ('小林', '回你上面那句'),
            ('用户', '[分享] 一个小程序'), ('小林', '[通话] 通话时长 02:44'), ('用户', '[文件] 报告.pdf'),
            ('小林', '还在日志里的一句')])
        self.assertEqual(len(rows[2]['messages']), 1)
        self.assertEqual(list(self.system_temp.iterdir()), [])
        for who in ('林林', '20001', '小林'):
            self.assertEqual([item['title'] for item in self.conversations(self.export(who))], ['小林'])
        self.assertEqual([item['title'] for item in self.conversations(self.export('阿远'))], ['阿远'])
        with self.assertRaisesRegex(ValueError, 'QQ 里没找到和「老王」的私聊'):
            self.export('老王')
        self.assertEqual(list(self.system_temp.iterdir()), [])

    def test_contacts_file_under_another_key_still_gives_chats_by_number(self):
        self.sample(profile_pass=b'zzzz9999YYYY8888')
        self.assertEqual([item['title'] for item in self.conversations(self.export())], ['20001', '阿远', NOBODY])

    def test_qq_files_are_only_read(self):
        self.sample()
        before = {path: (path.stat().st_mtime_ns, path.read_bytes()) for path in self.storage.rglob('*') if path.is_file()}
        self.export()
        after = {path: (path.stat().st_mtime_ns, path.read_bytes()) for path in self.storage.rglob('*') if path.is_file()}
        self.assertEqual(before, after)

    def test_key_search_and_errors_say_what_to_do(self):
        self.sample()
        other = self.root / 'docs' / 'Tencent Files' / '10002' / 'nt_qq' / 'nt_db'
        other.mkdir(parents=True)
        (other / 'nt_msg.db').write_bytes(b'Q' * (chat_qq.HEADER + chat_qq.PAGE))
        self.assertEqual(set(chat_qq.accounts([self.root / 'docs'])), {self.storage, other})
        self.assertEqual(chat_qq.find_key([other, self.storage], candidates=[None, iter([b'x' * 16, PASS])]),
                         (self.storage, PASS))
        with self.assertRaisesRegex(ValueError, '读不到聊天记录'):
            chat_qq.find_key([self.storage], candidates=[None])
        with self.assertRaisesRegex(ValueError, '可能是 QQ 更新了'):
            chat_qq.find_key([self.storage], candidates=[[b'x' * 16]])
        with patch.object(chat_direct, '_processes', return_value=[]), patch.object(chat_direct, '_kernel'):
            with self.assertRaisesRegex(ValueError, 'QQ 没有打开'):
                chat_qq.find_key([self.storage])
        with self.assertRaisesRegex(ValueError, '没找到电脑版 QQ'):
            chat_qq.export('', storage=self.root / 'nowhere')
        with patch.object(chat_qq, 'accounts', return_value=[]):
            with self.assertRaisesRegex(ValueError, '没找到电脑版 QQ'):
                chat_qq.export('')

    def test_a_damaged_page_stops_the_import_instead_of_misreading(self):
        self.build([(1767231000 + i, LIN, LIN, _content(text(f'第{i}句' + 'z' * 200))) for i in range(40)])
        path = self.storage / 'nt_msg.db'
        data = bytearray(path.read_bytes())
        self.assertGreater(len(data), chat_qq.HEADER + 3 * chat_qq.PAGE)
        data[chat_qq.HEADER + 2 * chat_qq.PAGE + 100] ^= 1  # page 3, inside the part the page check covers
        path.write_bytes(bytes(data))
        with self.assertRaisesRegex(ValueError, '有一处对不上'):
            self.export()
        self.assertEqual(list(self.system_temp.iterdir()), [])
        path.write_bytes(bytes(data[:chat_qq.HEADER + 2 * chat_qq.PAGE + 100]))  # cut short in the middle of a page
        with self.assertRaisesRegex(ValueError, '有一处对不上'):
            self.export()

    def test_a_damaged_log_stops_the_import_instead_of_dropping_messages(self):
        self.build([(1767231000, LIN, LIN, _content(text('早上好')))],
                   unflushed=[(1767232000, LIN, LIN, _content(text('还在日志里的一句')))])
        _check_damaged_log(self, self.storage / 'nt_msg.db-wal', chat_qq.PAGE, self.export, 'QQ 的聊天文件',
                           chat_qq.HEADER)

    def test_key_search_stops_at_its_time_limit_also_between_strings(self):
        self.sample()
        memory = b' ' + PASS + b'\x00'
        with patch.object(chat_direct, '_kernel'), patch.object(chat_direct, '_processes', return_value=[1]), \
                patch.object(chat_direct, '_regions', return_value=[(0, len(memory))]), \
                patch.object(chat_direct, '_peek', return_value=memory):
            # A clock that moves one second per look: the deadline is set at 0, the region check sees 1, the string 2.
            for seconds, found in ((90, True), (1.5, False)):
                with patch.object(chat_qq, 'SEARCH_SECONDS', seconds), \
                        patch.object(chat_qq.time, 'monotonic', side_effect=iter(range(100)).__next__):
                    if found:
                        self.assertEqual(chat_qq.find_key([self.storage]), (self.storage, PASS))
                    else:
                        with self.assertRaisesRegex(ValueError, '可能是 QQ 更新了'):
                            chat_qq.find_key([self.storage])

    def test_long_qq_lines_are_accepted_and_split_like_wechat(self):
        lines = [(1767231000 + i, i % 2 == 0, f'{i:03d}' + 'z' * 120) for i in range(60)]
        files = list(chat_direct.files_for(LIN, '小林', lines, 1, 'qq'))
        with patch.object(chat_import, 'MAX_BYTES', 2000):
            found, warnings = chat_sources.inspect(files, {})
            self.assertEqual(warnings, [])
            item, = found.values()
            self.assertEqual((item['source'], len(item['messages'])), ('qq', 60))
            bundle = chat_sources.prepare(files, found, [item['id']], split_wechat=True)
        with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
            record, = json.loads(archive.read('import.json'))['conversations']
            self.assertGreater(len(record['message_parts']), 1)
            self.assertNotIn('messages', record)


@unittest.skipUnless(sys.platform == 'win32', 'QQ direct import reads through Windows CNG')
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

    def test_read_from_qq_goes_through_the_same_preview_and_confirm(self):
        line = {'c': LIN, 'n': '小林', 'me': False, 't': 1767231000, 'x': 'QQ 直连带来的一句', 'src': 'qq'}
        files = [('qq-1-1.jsonl', json.dumps(line, ensure_ascii=False).encode('utf-8'))]
        stage = self.call('open')
        with patch.object(chat_qq, 'export', return_value=files) as export, \
                patch.object(chat_direct, 'export') as wechat:
            stage = self.call('files', stage, direct='qq', who=' 小林 ')
        direct = export.call_args.kwargs['media']
        self.assertEqual(direct.platform, 'qq')
        export.assert_called_once_with(' 小林 ', media=direct)
        wechat.assert_not_called()
        row, = stage['conversations']
        self.assertEqual((row['source'], row['title'], row['owner']), ('qq', '小林', 'dafeiyu'))
        self.call('confirm', stage, conversations=[row['id']])
        self.assertTrue(chat_archive.search(self.life.net, 'QQ 直连带来', self.life.label))

    def test_qq_problem_reaches_the_window_in_words(self):
        stage = self.call('open')
        with patch.object(chat_qq, 'export', side_effect=chat_direct.DirectError(chat_qq.NOT_RUNNING)):
            with self.assertRaisesRegex(ValueError, 'QQ 没有打开'):
                self.call('files', stage, direct='qq', who='')
        self.assertEqual(self.call('status', stage)['state'], 'ready')


if __name__ == '__main__':
    unittest.main()
