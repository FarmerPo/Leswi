"""Synthetic-only checks for the independent chat media module."""
import base64
from dataclasses import replace
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

from memorynet import chat_media as media

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=')
# Marker-framed synthetic JPEG, not a claim of full image decodability.
JPEG = (b'\xff\xd8\xff\xe0\x00\x12' + b'synthetic-header'
        + b'\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00'
        + b'\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00'
        + b'\x01\xff\x00\x02\xff\xd0\x03\xff\xd9')
# Generated locally from a synthetic 2x2 bitmap with the Windows JPEG encoder.
VALID_JPEG = base64.b64decode(
    '/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAMCAgMCAgMDAwMEAwMEBQgFBQQEBQoHBwYIDAoMDAsKCwsNDhIQDQ4R'
    'DgsLEBYQERMUFRUVDA8XGBYUGBIUFRT/2wBDAQMEBAUEBQkFBQkUDQsNFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQU'
    'FBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBT/wAARCAACAAIDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAA'
    'AAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAk'
    'M2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKT'
    'lJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QA'
    'HwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdh'
    'cRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hp'
    'anN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk'
    '5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD8rZ55LmaSaaRpZZGLvI7EszE5JJPUmiiis6fwL0OvF/7xU/xP'
    '8z//2Q==')
SILK = b'\x02#!SILK_V3\x01\x00x'


def ref(i=1, **kw):
    defaults = dict(platform='qq', account_id='synthetic-account', chat_id='peer', message_id=str(i),
                    sender_id='self' if i % 2 else 'peer', timestamp=i, kind='image',
                    source_db='nt_msg.db', source_table='c2c_msg_table', sequence=i)
    defaults.update(kw)
    return media.MediaRef(**defaults)


def varint(value):
    out = bytearray()
    while value > 127:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def field(number, value):
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    return varint(number << 3 | 2) + varint(len(value)) + value


def blob(*items):
    return b''.join(field(40800, b''.join(field(k, v) for k, v in item.items())) for item in items)


class DatTests(unittest.TestCase):
    def test_plain_png(self):
        self.assertEqual(media.decode_dat(PNG), (PNG, 'png'))

    def test_legacy_xor_every_key(self):
        for key in range(256):
            with self.subTest(key=key):
                self.assertEqual(media.decode_dat(bytes(b ^ key for b in PNG)), (PNG, 'png'))

    def test_v2_partition_and_padding(self):
        prefix, tail = PNG[:20], PNG[-10:]
        padded = prefix + bytes([12]) * 12
        encrypted = b'X' * 32
        data = b'\x07\x08V2\x08\x07' + struct.pack('<II', 20, 10) + b'\x00'
        data += encrypted + PNG[20:-10] + bytes(b ^ 123 for b in tail)
        def decrypt(cipher, key):
            self.assertEqual(cipher, encrypted)
            self.assertEqual(key, b'k' * 16)
            return padded
        self.assertEqual(media.decode_dat(data, image_key=b'k' * 16, xor_key=123,
                                         aes_decrypt=decrypt), (PNG, 'png'))

    def test_v1_key_and_zero_tail(self):
        pad = 16 - len(PNG) % 16
        data = b'\x07\x08V1\x08\x07' + struct.pack('<II', len(PNG), 0) + b'\x00'
        data += b'X' * (len(PNG) + pad)
        def decrypt(cipher, key):
            self.assertEqual(key, b'cfcd208495d565ef')
            return PNG + bytes([pad]) * pad
        self.assertEqual(media.decode_dat(data, aes_decrypt=decrypt), (PNG, 'png'))

    def test_v2_requires_separate_image_key(self):
        data = b'\x07\x08V2\x08\x07' + struct.pack('<II', 0, 0) + b'\x00' + b'X' * 16
        with self.assertRaisesRegex(media.MediaError, 'image_key_required'):
            media.decode_dat(data)
        with self.assertRaisesRegex(media.MediaError, 'invalid_image_key'):
            media.decode_dat(data, image_key=b'k' * 32)

    def test_unknown_v4_truncated_and_wrong_padding(self):
        for data in (b'\x07\x08V4\x08\x07' + b'x' * 50, b'\x07\x08V2\x08\x07', b'garbage'):
            with self.subTest(data=data), self.assertRaises(media.MediaError):
                media.decode_dat(data)
        data = b'\x07\x08V2\x08\x07' + struct.pack('<II', 0, 0) + b'\x00' + b'X' * 16
        with self.assertRaisesRegex(media.MediaError, 'invalid_image_padding'):
            media.decode_dat(data, image_key=b'k' * 16, aes_decrypt=lambda d, k: b'x' * 16)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows CNG')
    def test_actual_cng_ecb(self):
        import ctypes
        key = b'k' * 16
        plain = PNG
        pad = 16 - len(plain) % 16
        padded = plain + bytes([pad]) * pad
        aes = media.chat_direct._Aes(key)
        try:
            mode = ctypes.create_unicode_buffer('ChainingModeECB')
            aes._check(aes._dll.BCryptSetProperty(aes._key, ctypes.c_wchar_p('ChainingMode'),
                                                 mode, ctypes.sizeof(mode), 0))
            source = ctypes.create_string_buffer(padded, len(padded))
            target = ctypes.create_string_buffer(len(padded))
            done = ctypes.c_ulong()
            aes._check(aes._dll.BCryptEncrypt(aes._key, source, len(padded), None, None, 0,
                                              target, len(padded), ctypes.byref(done), 0))
            cipher = target.raw[:done.value]
        finally:
            aes.close()
        data = b'\x07\x08V2\x08\x07' + struct.pack('<II', len(plain), 0) + b'\x00' + cipher
        self.assertEqual(media.decode_dat(data, image_key=key), (PNG, 'png'))


class SelectionTests(unittest.TestCase):
    def test_both_senders_and_only_last_ten_unique(self):
        refs = [ref(i, kind='sticker', content_md5=f'{i:032x}') for i in range(1, 13)]
        refs.append(ref(13, kind='sticker', content_md5=f'{12:032x}'))
        selected = media.select_media(refs)
        self.assertEqual([r.timestamp for r in selected], [13, 11, 10, 9, 8, 7, 6, 5, 4, 3])
        self.assertEqual({r.sender_id for r in selected}, {'self', 'peer'})

    def test_scopes_are_independent(self):
        refs = [ref(i, chat_id=chat, kind='sticker', content_md5=f'{i:032x}')
                for chat in ('a', 'b') for i in range(1, 14)]
        self.assertEqual(len(media.select_media(refs)), 20)
        refs += [replace(r, account_id='other') for r in refs]
        self.assertEqual(len(media.select_media(refs)), 40)

    def test_images_voices_not_limited(self):
        refs = [ref(i, kind='voice' if i % 2 else 'image') for i in range(30)]
        self.assertEqual(len(media.select_media(refs)), 30)

    def test_duplicate_identity_rejected(self):
        with self.assertRaisesRegex(media.MediaError, 'duplicate_message_element'):
            media.select_media([ref(), ref()])

    def test_missing_hash_does_not_falsely_dedupe(self):
        self.assertEqual(len(media.select_media([ref(i, kind='sticker') for i in range(20)])), 10)

    def test_identity_required(self):
        for change in ({'message_id': ''}, {'sender_id': ''}, {'timestamp': -1}, {'content_md5': 'bad'}):
            with self.subTest(change=change), self.assertRaises(media.MediaError):
                ref(**change)


class VoiceTests(unittest.TestCase):
    def test_fake_decoder_pcm_is_wrapped_as_wav(self):
        raw = media.silk_to_wav(SILK, lambda data, rate: b'\x01\x00' * 240)
        with wave.open(io.BytesIO(raw)) as wav:
            self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getnframes()),
                             (1, 2, 24000, 240))

    def test_decoder_required_and_bad_inputs(self):
        for data, decoder in ((SILK, None), (b'#!AMR', lambda d, r: b'xx'),
                              (b'#!SILK_V3', lambda d, r: b'xx'), (SILK, lambda d, r: b'x')):
            with self.subTest(data=data), self.assertRaises(media.MediaError):
                media.silk_to_wav(data, decoder)

    def test_decoder_exceptions_do_not_leak(self):
        def bad(data, rate):
            raise RuntimeError('private source path and key')
        with self.assertRaisesRegex(media.MediaError, '^voice_decode_failed$'):
            media.silk_to_wav(SILK, bad)


class SdkDecoderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='leswi-sdk-synthetic-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.exe = self.root / 'decoder.exe'
        self.exe.write_bytes(b'synthetic executable; never launched')
        self.decoder = media.SdkSilkDecoder(self.exe, self.root)

    def test_packet_validation_rejects_bad_lengths(self):
        for data in (b'#!SILK_V3', b'#!SILK_V3\x01', b'#!SILK_V3\xff\xff',
                     b'#!SILK_V3\x04\x00x', b'#!SILK_V3\x00\x00'):
            with self.subTest(data=data), self.assertRaises(media.MediaError):
                media._silk_packets(data)
        self.assertEqual(media._silk_packets(SILK), 1)
        self.assertEqual(media._silk_packets(SILK + b'\xff\xff'), 1)

    def test_cli_uses_short_paths_no_shell_and_requested_rate(self):
        def run(args, **kw):
            self.assertEqual(args[1:3], ['input.silk', 'output.pcm'])
            self.assertEqual(args[3:], ['-Fs_API', '24000', '-quiet'])
            self.assertIs(kw['shell'], False)
            (kw['cwd'] / 'output.pcm').write_bytes(b'\x01\x00' * 10)
            return 0
        with patch.object(media, '_run_sdk', side_effect=run):
            self.assertEqual(self.decoder(SILK, 24000), b'\x01\x00' * 10)

    def test_zero_exit_with_error_log_is_not_success(self):
        def run(args, **kw):
            kw['stdout'].write(b'Error: synthetic failure')
            (kw['cwd'] / 'output.pcm').write_bytes(b'\x00\x00')
            return 0
        with patch.object(media, '_run_sdk', side_effect=run):
            with self.assertRaisesRegex(media.MediaError, '^voice_decode_failed$'):
                self.decoder(SILK, 24000)

    def test_timeout_has_no_private_exception_text(self):
        import subprocess
        with patch.object(media, '_run_sdk', side_effect=subprocess.TimeoutExpired('private', 1)):
            with self.assertRaisesRegex(media.MediaError, '^voice_decode_failed$'):
                self.decoder(SILK, 24000)

    def test_nonzero_exit_is_failure(self):
        with patch.object(media, '_run_sdk', return_value=1):
            with self.assertRaisesRegex(media.MediaError, '^voice_decode_failed$'):
                self.decoder(SILK, 24000)


class ExtractTests(unittest.TestCase):
    def extract(self, *args, **kwargs):
        kwargs.setdefault("scratch_root", self.root)
        return media.extract_media(*args, **kwargs)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='leswi-media-synthetic-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_complete_manifest_and_content(self):
        rows = self.extract([ref(), ref(2, kind='voice')],
                                   lambda r: media.MediaSource(data=SILK if r.kind == 'voice' else PNG),
                                   self.root / 'out', decoder=lambda d, r: b'\x00\x00' * 240)
        self.assertEqual([r['status'] for r in rows], ['ready', 'ready'])
        self.assertTrue(all({'platform', 'account_id', 'chat_id', 'message_id', 'sender_id', 'timestamp',
                             'media_id', 'source_db', 'source_table', 'sha256', 'recent_sticker'} <= r.keys()
                            for r in rows))
        self.assertNotIn('image_key', json.dumps(rows))
        self.assertEqual((self.root / 'out' / rows[1]['original_file']).read_bytes(), PNG)

    def test_no_source_and_no_decoder_preserve_status_and_silk(self):
        rows = self.extract([ref(), ref(2, kind='voice')],
                                   lambda r: media.MediaSource(data=SILK) if r.kind == 'voice' else None,
                                   self.root / 'out')
        self.assertEqual([r['status'] for r in rows], ['decoder_required', 'missing_source'])
        self.assertTrue(rows[0]['original_file'])
        self.assertFalse(rows[0]['wav_file'])

    def test_older_stickers_are_never_resolved(self):
        seen = []
        originals = {i: VALID_JPEG + bytes([i]) for i in range(20)}
        refs = [ref(i, kind='sticker', content_md5=hashlib.md5(originals[i]).hexdigest()) for i in range(20)]
        def resolver(r):
            seen.append(r.timestamp)
            return media.MediaSource(data=originals[r.timestamp])
        rows = self.extract(refs, resolver, self.root / 'out')
        self.assertEqual(seen, list(range(19, 9, -1)))
        self.assertEqual(sum(r['recent_sticker'] for r in rows), 10)

    def test_wrong_hash_is_not_written(self):
        rows = self.extract([ref(content_md5='a' * 32)],
                                   lambda r: media.MediaSource(data=PNG), self.root / 'out')
        self.assertEqual(rows[0]['status'], 'source_hash_mismatch')
        self.assertEqual(list((self.root / 'out').iterdir()), [])

    def test_allowed_root_and_thumbnail_guards(self):
        source = self.root / 'sample.png'
        source.write_bytes(PNG)
        rows = self.extract([ref()], lambda r: media.MediaSource(path=source), self.root / 'no-root')
        self.assertEqual(rows[0]['status'], 'source_outside_allowed_roots')
        rows = self.extract([ref()], lambda r: media.MediaSource(path=source), self.root / 'allowed',
                                   allowed_roots=[self.root])
        self.assertEqual(rows[0]['status'], 'ready')
        thumb = self.root / 'sample_t.png'
        thumb.write_bytes(PNG)
        rows = self.extract([ref()], lambda r: media.MediaSource(path=thumb), self.root / 'thumb',
                                   allowed_roots=[self.root])
        self.assertEqual(rows[0]['status'], 'thumbnail_not_allowed')

    def test_ambiguous_source_size_limit_and_resolver_error(self):
        def bad(r):
            raise ValueError('private chat text')
        for index, resolver in enumerate((lambda r: media.MediaSource(path=self.root, data=PNG),
                                          lambda r: media.MediaSource(data=b'x' * 11), bad)):
            rows = self.extract([ref()], resolver, self.root / str(index), max_bytes=10)
            self.assertNotEqual(rows[0]['status'], 'ready')
            self.assertNotIn('private', json.dumps(rows))

    def test_existing_output_cannot_be_overwritten(self):
        existing = self.root / 'already-exists'
        existing.mkdir()
        with self.assertRaises(FileExistsError):
            self.extract([], lambda r: None, existing)


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='leswi-media-db-synthetic-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_qq_source_ids_group_and_media_indices(self):
        path = self.root / 'nt_msg.db'
        db = sqlite3.connect(path)
        for table in ('c2c_msg_table', 'group_msg_table'):
            db.execute(f'CREATE TABLE {table} ("40001", "40003", "40020", "40021", "40050", "40800")')
        db.execute('INSERT INTO c2c_msg_table VALUES (?,?,?,?,?,?)',
                   ('id-1', 10, 'sender', 'peer', 100, blob({45002: 1, 45101: b'not media'},
                                                          {45002: 2}, {45002: 4})))
        db.execute('INSERT INTO group_msg_table VALUES (?,?,?,?,?,?)',
                   ('id-2', 11, 'sender-2', 'group-id', 101, blob({45002: 2, 45003: 1}, {45002: 6})))
        db.commit()
        db.close()
        before = path.read_bytes()
        rows = media.qq_media_refs(path, 'account', ['peer', 'group:group-id'], allowed_roots=[self.root], scratch_root=self.root)
        self.assertEqual([r.kind for r in rows], ['image', 'voice', 'sticker', 'sticker'])
        self.assertEqual([r.element_index for r in rows], [1, 2, 0, 1])
        self.assertEqual(rows[-1].chat_id, 'group:group-id')
        self.assertEqual(rows[0].message_id, 'id-1')
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(media.qq_media_refs(path, 'account', []), [])

    def test_wechat_shard_identity_sender_hash_and_server_id(self):
        path = self.root / 'message_1.db'
        table = media.chat_direct._table('peer')
        db = sqlite3.connect(path)
        db.execute('CREATE TABLE Name2Id (user_name)')
        db.execute('INSERT INTO Name2Id VALUES (?)', ('sender',))
        db.execute(f'CREATE TABLE "{table}" (local_id,server_id,local_type,real_sender_id,create_time,sort_seq,'
                   'message_content,WCDB_CT_message_content)')
        digest = hashlib.md5(PNG).hexdigest()
        db.execute(f'INSERT INTO "{table}" VALUES (?,?,?,?,?,?,?,?)',
                   (1, 'server-1', 47, 1, 100, 2, f'<msg><emoji md5="{digest}"/></msg>', 0))
        db.commit()
        db.close()
        before = path.read_bytes()
        rows = media.wechat_media_refs(path, 'account', ['peer'], allowed_roots=[self.root], scratch_root=self.root)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].message_id, rows[0].server_id, rows[0].sender_id, rows[0].content_md5),
                         ('1', 'server-1', 'sender', digest))
        self.assertEqual(rows[0].source_db, 'message_1.db')
        self.assertEqual(path.read_bytes(), before)

    def test_strict_protobuf_rejects_truncation(self):
        for data in (b'\x80', b'\x0a\x10x', b'\x00', b'\x0f', b'\x80' * 11):
            with self.subTest(data=data), self.assertRaises(media.MediaError):
                list(media._fields(data))

    def test_decrypt_reuses_existing_qq_reader_and_checks_key(self):
        source = self.root / 'encrypted.db'
        source.write_bytes(b'fake encrypted db')
        target = self.root / 'plain.db'
        def decrypt(snapshot, partial, key):
            self.assertEqual(snapshot.read_bytes(), source.read_bytes())
            self.assertNotEqual(snapshot, source)
            self.assertTrue(snapshot.is_relative_to(self.root))
            self.assertNotEqual(partial, target)
            self.assertEqual(key, b'synthetic-key')
            partial.write_bytes(b'synthetic plain data')
        with patch.object(media.chat_qq, 'first_page', return_value=b'page'), \
             patch.object(media.chat_qq, 'key_fits', return_value=True), \
             patch.object(media.chat_qq, 'decrypt', side_effect=decrypt) as called:
            media.decrypt_database('qq', source, target, b'synthetic-key',
                                   scratch_root=self.root, allowed_roots=[self.root])
            called.assert_called_once()
        self.assertEqual(target.read_bytes(), b'synthetic plain data')
        self.assertEqual(source.read_bytes(), b'fake encrypted db')
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['encrypted.db', 'plain.db'])
        with patch.object(media.chat_qq, 'key_fits', return_value=False):
            with self.assertRaisesRegex(media.MediaError, 'database_key_mismatch'):
                media.decrypt_database('qq', source, self.root / 'missing.db', b'synthetic-key',
                                       scratch_root=self.root, allowed_roots=[self.root])
        self.assertFalse((self.root / 'missing.db').exists())


if __name__ == '__main__':
    unittest.main()
