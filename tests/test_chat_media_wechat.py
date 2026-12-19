"""Synthetic-only image joins: supplied DBs, keys and roots; never live WeChat."""
from contextlib import closing
import ctypes
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zlib

from memorynet import chat_media as media
from memorynet.chat_media_wechat import WechatImageResolver
from tests.test_chat_media import PNG, VALID_JPEG, ref


class WechatImageResolverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='leswi-wechat-image-synthetic-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.account = self.root / 'account'
        self.account.mkdir()
        self.resources = self.root / 'message_resource.db'
        self.hardlinks = self.root / 'hardlink.db'
        with closing(sqlite3.connect(self.resources)) as db, db:
            db.execute('CREATE TABLE ChatName2Id (user_name TEXT)')
            db.executemany('INSERT INTO ChatName2Id VALUES (?)', [('other',), ('peer',)])
            db.execute('CREATE TABLE SenderName2Id (user_name TEXT)')
            db.executemany('INSERT INTO SenderName2Id VALUES (?)', [('other',), ('self',)])
            db.execute('CREATE TABLE MessageResourceInfo (chat_id, sender_id, message_local_id, '
                       'message_svr_id, message_local_type, packed_info)')
            db.execute('CREATE INDEX selected_images ON MessageResourceInfo(chat_id,message_local_id,message_svr_id)')
        with closing(sqlite3.connect(self.hardlinks)) as db, db:
            db.execute('CREATE TABLE dir2id (username TEXT)')
            db.executemany('INSERT INTO dir2id VALUES (?)', [('dir-a',), ('2026-12',)])
            db.execute('CREATE TABLE image_hardlink_info_v4 (md5 TEXT, file_name TEXT, dir1, dir2)')
            db.execute('CREATE INDEX exact_image_hash ON image_hardlink_info_v4(md5)')

    def sql(self, path, query, values=()):
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(query, values)

    def image(self, i=1, data=PNG, **kw):
        defaults = dict(platform='wechat', account_id='account', chat_id='peer', sender_id='self',
                        kind='image', source_db='message_0.db', source_table=media.chat_direct._table('peer'),
                        server_id=str(9000 + i), content_md5=hashlib.md5(data).hexdigest())
        defaults.update(kw)
        return ref(i, **defaults)

    def resource(self, r=None, **changes):
        r = r or self.image()
        row = dict(chat=2, sender=2, local=int(r.message_id), server=int(r.server_id), kind=3, packed=b'ignored')
        row.update(changes)
        self.sql(self.resources, 'INSERT INTO MessageResourceInfo VALUES (?,?,?,?,?,?)', tuple(row.values()))

    def original(self, r=None, data=PNG, name=None, dir1=1, dir2=2, digest=None, create=True):
        r = r or self.image(data=data)
        name = name or r.content_md5 + '.dat'
        self.sql(self.hardlinks, 'INSERT INTO image_hardlink_info_v4 VALUES (?,?,?,?)',
                 (digest or r.content_md5, name, dir1, dir2))
        path = self.account / 'msg' / 'attach' / 'dir-a' / '2026-12' / 'Img' / name
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return path

    def resolver(self, refs, **kw):
        options = dict(account_id='account', allowed_roots=[self.root], scratch_root=self.root)
        options.update(kw)
        return WechatImageResolver(refs, self.resources, self.hardlinks, self.account, **options)

    def status(self, resolver, r, expected):
        with self.assertRaisesRegex(media.MediaError, '^' + expected + '$'):
            resolver(r)
        self.assertNotIn(r.identity, resolver.links)
        self.assertTrue(any(i['message_id'] == r.message_id and i['status'] == expected for i in resolver.issues))

    def ready(self, data=PNG):
        r = self.image(data=data)
        self.resource(r)
        return r, self.original(r, data=data)

    def test_exact_resource_sender_and_hash_join_returns_bound_plain_original(self):
        r, path = self.ready()
        before = [p.read_bytes() for p in (self.resources, self.hardlinks, path)]
        resolver = self.resolver([r])
        source = resolver(r)
        self.assertEqual(source.data, PNG)
        self.assertEqual(source.message_identity, r.identity)
        self.assertEqual(resolver.issues, [])
        self.assertEqual(resolver.links[r.identity], dict(resource_table='MessageResourceInfo', resource_rowid=1,
                         hardlink_table='image_hardlink_info_v4', hardlink_rowid=1, md5=r.content_md5, size=len(PNG)))
        self.assertEqual(before, [p.read_bytes() for p in (self.resources, self.hardlinks, path)])
        self.assertFalse(list(self.root.glob('media-read-*')))

    def test_scanner_to_resolver_uses_existing_message_columns_and_xml(self):
        from compression import zstd
        r = self.image()
        self.resource(r)
        self.original(r)
        shard = self.root / 'message_0.db'
        with closing(sqlite3.connect(shard)) as db, db:
            db.execute('CREATE TABLE Name2Id (user_name TEXT)')
            db.execute("INSERT INTO Name2Id VALUES ('self')")
            db.execute(f'CREATE TABLE "{r.source_table}" (local_id,server_id,local_type,real_sender_id,'
                       'create_time,sort_seq,message_content,WCDB_CT_message_content)')
            xml = f'<msg><img md5="{r.content_md5}"/></msg>'.encode()
            db.execute(f'INSERT INTO "{r.source_table}" VALUES (1,9001,3,1,1,1,?,4)', (zstd.compress(xml),))
        refs = media.wechat_media_refs(shard, 'account', ['peer'], allowed_roots=[self.root], scratch_root=self.root)
        self.assertEqual(refs, [r])
        self.assertEqual(self.resolver(refs)(refs[0]).data, PNG)

    def test_extract_media_preserves_original_byte_for_byte(self):
        r, _ = self.ready()
        rows = media.extract_media([r], self.resolver([r]), self.root / 'out', scratch_root=self.root)
        self.assertEqual(rows[0]['status'], 'ready')
        self.assertEqual((self.root / 'out' / rows[0]['original_file']).read_bytes(), PNG)

    def test_missing_resource_never_falls_back_to_hardlink_hash_alone(self):
        r = self.image()
        self.original(r)
        self.status(self.resolver([r]), r, 'missing_image_resource')

    def test_wrong_chat_local_or_server_id_does_not_match(self):
        r = self.image()
        self.original(r)
        for change in ({'chat': 1}, {'local': 2}, {'server': 1}):
            with self.subTest(change=change):
                self.sql(self.resources, 'DELETE FROM MessageResourceInfo')
                self.resource(r, **change)
                self.status(self.resolver([r]), r, 'missing_image_resource')

    def test_sender_mismatch_fails_even_with_same_hash(self):
        r = self.image()
        self.resource(r, sender=1)
        self.original(r)
        self.status(self.resolver([r]), r, 'source_message_mismatch')

    def test_unresolved_sender_fails(self):
        r = self.image()
        self.resource(r, sender=99)
        self.original(r)
        self.status(self.resolver([r]), r, 'source_message_mismatch')

    def test_duplicate_resources_are_ambiguous_even_if_same_sender(self):
        r, _ = self.ready()
        self.resource(r)
        self.status(self.resolver([r]), r, 'ambiguous_image_resource')

    def test_wrong_media_kind_does_not_match(self):
        r = self.image()
        self.resource(r, kind=47)
        self.original(r)
        self.status(self.resolver([r]), r, 'missing_image_resource')

    def test_high_local_type_bits_keep_image_base_kind(self):
        r = self.image()
        self.resource(r, kind=(1 << 32) + 3)
        self.original(r)
        self.assertEqual(self.resolver([r])(r).data, PNG)

    def test_missing_server_or_noncanonical_numbers_fail_closed(self):
        for changes in ({'server_id': ''}, {'server_id': '0'}, {'message_id': '01'},
                        {'message_id': '-1'}, {'server_id': str(1 << 63)}, {'server_id': '+9001'}):
            with self.subTest(changes=changes):
                r = self.image(**changes)
                self.status(self.resolver([r]), r, 'image_message_identity_required')

    def test_wrong_source_table_and_nonzero_element_fail_closed(self):
        for changes in ({'source_table': media.chat_direct._table('other')}, {'element_index': 1}):
            with self.subTest(changes=changes):
                r = self.image(**changes)
                self.status(self.resolver([r]), r, 'image_message_identity_required')

    def test_message_hash_required(self):
        r = self.image(content_md5='')
        self.status(self.resolver([r]), r, 'image_message_hash_required')

    def test_platform_account_and_kind_must_match(self):
        for changes in ({'platform': 'qq'}, {'account_id': 'other'}, {'kind': 'sticker'}):
            with self.subTest(changes=changes), self.assertRaisesRegex(media.MediaError, '^invalid_wechat_image_ref$'):
                self.resolver([self.image(**changes)])

    def test_altered_request_is_not_returned_even_if_identity_equal(self):
        r, _ = self.ready()
        resolver = self.resolver([r])
        for changes in ({'server_id': '9002'}, {'sender_id': 'other'}, {'timestamp': 2},
                        {'sequence': 5}, {'content_md5': 'a' * 32}):
            with self.subTest(changes=changes):
                self.assertIsNone(resolver(replace(r, **changes)))
        self.assertIsNone(resolver(None))

    def test_uppercase_hardlink_md5_matches(self):
        r = self.image()
        self.resource(r)
        self.original(r, digest=r.content_md5.upper())
        self.assertEqual(self.resolver([r])(r).data, PNG)

    def test_plain_hash_index_large_table_keeps_batch_within_shared_query_budget(self):
        with closing(sqlite3.connect(self.hardlinks)) as db, db:
            db.executemany('INSERT INTO image_hardlink_info_v4 VALUES (?,NULL,1,2)',
                           ((f'{i:032x}',) for i in range(30000)))
        images = []
        for i in range(1, 25):
            # Distinct valid PNGs: insert a CRC-checked tEXt chunk before IEND.
            text = b'synthetic\x00' + str(i).encode('ascii')
            chunk = (struct.pack('>I', len(text)) + b'tEXt' + text
                     + struct.pack('>I', zlib.crc32(b'tEXt' + text)))
            data = PNG[:-12] + chunk + PNG[-12:]
            r = self.image(i, data=data)
            self.resource(r)
            self.original(r, data=data, digest=r.content_md5.upper() if i % 2 else r.content_md5)
            images.append((r, data))
        resolver = self.resolver([r for r, _ in images], max_sql_operations=20000)
        for r, data in images:
            with self.subTest(message_id=r.message_id):
                self.assertEqual(resolver(r).data, data)
        self.assertEqual(resolver.issues, [])
        self.assertEqual(len(resolver.links), len(images))

    def test_lower_and_upper_hash_candidates_share_ambiguity_and_candidate_limit(self):
        r, _ = self.ready()
        self.original(r, name='second.dat', digest=r.content_md5.upper())
        self.status(self.resolver([r]), r, 'ambiguous_wechat_image_source')
        self.status(self.resolver([r], max_candidates=1), r, 'wechat_image_candidate_limit')

    def test_missing_hardlink_or_missing_file_never_searches_other_directories(self):
        r = self.image()
        self.resource(r)
        self.status(self.resolver([r]), r, 'missing_source')
        self.original(r, create=False)
        other = self.root / 'other-account'
        other.mkdir()
        (other / (r.content_md5 + '.dat')).write_bytes(PNG)
        self.status(self.resolver([r]), r, 'missing_source')

    def test_thumb_and_t_suffix_never_accepted_even_with_matching_content(self):
        r = self.image()
        self.resource(r)
        for suffix in ('_t', '_thumb', '_THUMB'):
            self.original(r, name=r.content_md5 + suffix + '.dat')
        self.status(self.resolver([r]), r, 'thumbnail_only')

    def test_missing_thumb_with_index_row_reports_missing_source(self):
        r = self.image()
        self.resource(r)
        self.original(r, name=r.content_md5 + '_t.dat', create=False)
        self.status(self.resolver([r]), r, 'missing_source')

    def test_thumbnail_and_unique_original_choose_only_original(self):
        r, _ = self.ready()
        self.original(r, name=r.content_md5 + '_thumb.dat')
        self.assertEqual(self.resolver([r])(r).data, PNG)

    def test_plain_and_full_size_pair_takes_full_size_only_for_matching_names(self):
        # The message's hash is the full size picture's; the plain copy beside it is smaller.
        r, plain = self.ready(data=VALID_JPEG)
        plain.write_bytes(PNG)
        self.original(r, data=VALID_JPEG, name=r.content_md5 + '_h.dat')
        self.assertEqual(self.resolver([r])(r).data, VALID_JPEG)
        self.sql(self.hardlinks, 'DELETE FROM image_hardlink_info_v4 WHERE rowid=2')
        self.original(r, name='other_h.dat')
        self.status(self.resolver([r]), r, 'ambiguous_wechat_image_source')

    def test_plain_and_full_size_in_different_folders_are_not_a_pair(self):
        r, _ = self.ready(data=VALID_JPEG)
        self.sql(self.hardlinks, "INSERT INTO dir2id VALUES ('2026-11')")
        full = self.original(r, data=VALID_JPEG, name=r.content_md5 + '_h.dat', dir2=3, create=False)
        full = full.parents[2] / '2026-11' / 'Img' / full.name
        full.parent.mkdir(parents=True)
        full.write_bytes(VALID_JPEG)
        self.status(self.resolver([r]), r, 'ambiguous_wechat_image_source')

    def test_multiple_originals_are_ambiguous_including_duplicate_path_rows(self):
        r, _ = self.ready()
        self.original(r)
        self.status(self.resolver([r]), r, 'ambiguous_wechat_image_source')
        self.sql(self.hardlinks, 'DELETE FROM image_hardlink_info_v4 WHERE rowid=2')
        self.original(r, name='second.dat')
        self.status(self.resolver([r]), r, 'ambiguous_wechat_image_source')

    def test_hardlink_candidate_limit_has_receipt(self):
        r = self.image()
        self.resource(r)
        for i in range(3):
            self.original(r, name=f'{i}.dat', create=False)
        self.status(self.resolver([r], max_candidates=2), r, 'wechat_image_candidate_limit')

    def test_md5_is_of_decoded_content_not_cipher_or_filename(self):
        r = self.image()
        self.resource(r)
        self.original(r, data=bytes(b ^ 123 for b in PNG))
        self.assertEqual(self.resolver([r])(r).data, PNG)

    def test_content_md5_mismatch_does_not_return_wrong_original(self):
        r = self.image()
        self.resource(r)
        self.original(r, data=VALID_JPEG)
        self.status(self.resolver([r]), r, 'source_hash_mismatch')

    def test_missing_directory_mapping_has_receipt(self):
        r = self.image()
        self.resource(r)
        self.original(r, dir1=99)
        self.status(self.resolver([r]), r, 'invalid_wechat_media_path')

    def test_unsafe_windows_filename_components_rejected_without_open(self):
        r = self.image()
        self.resource(r)
        for name in ('../escape.dat', r'..\escape.dat', 'C:escape.dat', 'CON.dat', 'a.dat:ads',
                     'a.dat ', 'a.dat.', 'NUL.dat', 'x/y.dat', '*', 'a\x00b'):
            with self.subTest(name=name):
                self.sql(self.hardlinks, 'DELETE FROM image_hardlink_info_v4')
                self.original(r, name=name, create=False)
                with patch.object(media, '_checked_open', wraps=media._checked_open) as opened:
                    resolver = self.resolver([r])
                    self.status(resolver, r, 'invalid_wechat_media_path')
                    self.assertEqual(opened.call_count, 2)  # Only the two DB snapshots.

    def test_directory_components_cannot_escape_or_use_ads(self):
        r, _ = self.ready()
        for value in ('..', '../other', r'..\other', 'CON', 'x:stream', 'x.'):
            with self.subTest(value=value):
                self.sql(self.hardlinks, 'UPDATE dir2id SET username=? WHERE rowid=1', (value,))
                self.status(self.resolver([r]), r, 'invalid_wechat_media_path')

    def test_metadata_strings_are_bounded_before_materialization(self):
        r, _ = self.ready()
        self.sql(self.hardlinks, 'UPDATE image_hardlink_info_v4 SET file_name=?', ('x' * 100000,))
        self.status(self.resolver([r]), r, 'invalid_wechat_media_path')

    def test_root_requires_explicit_allowed_scope_and_private_scratch(self):
        r = self.image()
        for kw, code in (({'allowed_roots': []}, 'source_outside_allowed_roots'),
                         ({'scratch_root': None}, 'private_scratch_required')):
            with self.subTest(kw=kw), self.assertRaisesRegex(media.MediaError, '^' + code + '$'):
                self.resolver([r], **kw)

    def junction(self, alias, target):
        if os.name == 'nt':
            result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(alias), str(target)],
                                    capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0)
        else:
            alias.symlink_to(target, target_is_directory=True)
        self.addCleanup(lambda: alias.rmdir() if os.name == 'nt' else alias.unlink())

    def test_junction_to_other_account_rejected_at_index_time(self):
        r = self.image()
        self.resource(r)
        path = self.original(r, create=False)
        path.parent.parent.mkdir(parents=True)
        other = self.root / 'other'
        other.mkdir()
        (other / path.name).write_bytes(PNG)
        self.junction(path.parent, other)
        with self.assertRaisesRegex(media.MediaError, '^source_outside_account_root$'):
            self.resolver([r])

    def test_junction_inserted_after_metadata_snapshot_aborts_whole_batch(self):
        r, path = self.ready()
        resolver = self.resolver([r])
        original_folder = path.parent.with_name('saved')
        path.parent.rename(original_folder)
        self.junction(path.parent, original_folder)
        self.status(resolver, r, 'source_outside_account_root')
        self.assertEqual(resolver._total_bytes, 0)
        self.assertEqual(resolver._stopped, 'source_outside_account_root')

    def test_actual_opened_handle_checked_again(self):
        r, _ = self.ready()
        resolver = self.resolver([r])
        with patch.object(media, '_opened_path', return_value=self.account / 'different.dat'):
            self.status(resolver, r, 'source_outside_account_root')
        self.assertEqual(resolver._total_bytes, 0)

    def test_lazy_reads_do_not_cache_media_and_db_cleanup_is_safe(self):
        r, path = self.ready()
        resolver = self.resolver([r])
        self.assertEqual(resolver._total_bytes, 0)
        self.resources.unlink()
        self.hardlinks.unlink()
        self.assertEqual(resolver(r).data, PNG)
        path.write_bytes(VALID_JPEG)
        self.status(resolver, r, 'source_hash_mismatch')

    def test_deleted_lazy_source_has_sanitized_failure(self):
        r, path = self.ready()
        resolver = self.resolver([r])
        path.unlink()
        self.status(resolver, r, 'source_read_failed')
        self.assertNotIn(str(self.root), repr(resolver.issues))

    def test_size_limit_affects_only_one_image(self):
        r, _ = self.ready()
        r2 = self.image(2, data=b'wxgfX')
        self.resource(r2)
        self.original(r2, data=b'wxgfX', name='small.dat')
        resolver = self.resolver([r, r2], max_bytes=10)
        self.status(resolver, r, 'media_too_large_or_invalid')
        self.assertEqual(resolver(r2).data, b'wxgfX')
        self.assertEqual(resolver._stopped, '')

    def test_total_budget_charged_for_repeated_reads_and_stops_batch(self):
        r, _ = self.ready()
        resolver = self.resolver([r], max_total_bytes=len(PNG))
        self.assertEqual(resolver(r).data, PNG)
        self.status(resolver, r, 'source_budget_exceeded')
        self.assertEqual(resolver._total_bytes, len(PNG))
        self.assertEqual(resolver._stopped, 'source_budget_exceeded')

    def test_failed_hash_read_consumes_budget_for_other_images(self):
        r, _ = self.ready()
        r = replace(r, content_md5=hashlib.md5(VALID_JPEG).hexdigest())
        self.sql(self.hardlinks, 'UPDATE image_hardlink_info_v4 SET md5=?', (r.content_md5,))
        r2 = self.image(2)
        self.resource(r2)
        self.original(r2)
        resolver = self.resolver([r, r2], max_total_bytes=len(PNG))
        self.status(resolver, r, 'source_hash_mismatch')
        self.assertEqual(resolver._total_bytes, len(PNG))
        self.status(resolver, r2, 'source_budget_exceeded')

    def test_invalid_limits_and_keys_rejected(self):
        for kw in ({'max_bytes': 0}, {'max_bytes': True}, {'max_bytes': (16 << 20) + 1},
                   {'max_total_bytes': -1}, {'max_candidates': 0}, {'max_candidates': 129},
                   {'max_sql_operations': 999}, {'max_sql_operations': True}):
            with self.subTest(kw=kw), self.assertRaisesRegex(media.MediaError, '^invalid_media_limit$'):
                self.resolver([], **kw)
        for kw, code in (({'image_key': b'wrong'}, 'invalid_image_key_or_block'),
                         ({'xor_key': True}, 'invalid_xor_key'), ({'xor_key': 256}, 'invalid_xor_key')):
            with self.subTest(kw=kw), self.assertRaisesRegex(media.MediaError, '^' + code + '$'):
                self.resolver([], **kw)

    def test_unknown_schema_views_without_rowid_and_shadowed_rowid_rejected(self):
        r = self.image()
        for definition in ('CREATE VIEW ChatName2Id AS SELECT 1 AS user_name',
                           'CREATE TABLE ChatName2Id (user_name TEXT PRIMARY KEY) WITHOUT ROWID',
                           'CREATE TABLE ChatName2Id (user_name TEXT, rowid INTEGER)',
                           'CREATE TABLE ChatName2Id (wrong TEXT)'):
            with self.subTest(definition=definition):
                self.sql(self.resources, 'DROP TABLE ChatName2Id')
                self.sql(self.resources, definition)
                with self.assertRaisesRegex(media.MediaError, '^unsupported_wechat_image_schema$'):
                    self.resolver([r])
                self.sql(self.resources, ('DROP VIEW' if 'VIEW' in definition else 'DROP TABLE') + ' ChatName2Id')
                self.sql(self.resources, 'CREATE TABLE ChatName2Id (user_name TEXT)')

    def test_wechat4_hardlink_table_with_declared_underscore_rowid_column_still_joins(self):
        # Shape seen on WeChat 4 (2026-12-06): a real `_rowid_` column beside the true rowid.
        self.sql(self.hardlinks, 'DROP TABLE image_hardlink_info_v4')
        self.sql(self.hardlinks, 'CREATE TABLE image_hardlink_info_v4 (md5_hash, md5 TEXT, type, file_name TEXT, '
                                 'file_size, modify_time, dir1, dir2, _rowid_, extra_buffer)')
        r = self.image()
        self.resource(r)
        self.sql(self.hardlinks, 'INSERT INTO image_hardlink_info_v4 (rowid, md5, file_name, dir1, dir2, _rowid_) '
                                 'VALUES (7, ?, ?, 1, 2, 99)', (r.content_md5, r.content_md5 + '.dat'))
        path = self.account / 'msg' / 'attach' / 'dir-a' / '2026-12' / 'Img' / (r.content_md5 + '.dat')
        path.parent.mkdir(parents=True)
        path.write_bytes(PNG)
        resolver = self.resolver([r])
        self.assertEqual(resolver(r).data, PNG)
        self.assertEqual(resolver.links[r.identity]['hardlink_rowid'], 7)

    def test_uncheckpointed_database_rejected_and_private_copies_removed(self):
        wal = Path(str(self.resources) + '-wal')
        wal.write_bytes(b'uncheckpointed synthetic log')
        with self.assertRaisesRegex(media.MediaError, '^plaintext_snapshot_requires_checkpoint$'):
            self.resolver([])
        self.assertFalse(list(self.root.glob('media-read-*')))

    def test_query_budget_has_distinct_error_and_cleans_snapshot(self):
        r = self.image()
        with closing(sqlite3.connect(self.resources)) as db, db:
            db.execute('DROP INDEX selected_images')
            db.executemany('INSERT INTO MessageResourceInfo VALUES (2,2,?,9001,3,NULL)',
                           ((i,) for i in range(2, 30002)))
        with self.assertRaisesRegex(media.MediaError, '^wechat_image_query_limit$'):
            self.resolver([r], max_sql_operations=1000)
        self.assertFalse(list(self.root.glob('media-read-*')))

    def test_hardlink_query_budget_also_distinguishes_interruption(self):
        r = self.image()
        self.resource(r)
        with closing(sqlite3.connect(self.hardlinks)) as db, db:
            db.execute('DROP INDEX exact_image_hash')
            db.executemany('INSERT INTO image_hardlink_info_v4 VALUES (?,NULL,1,2)',
                           ((f'{i:032x}',) for i in range(30000)))
        with self.assertRaisesRegex(media.MediaError, '^wechat_image_query_limit$'):
            self.resolver([r], max_sql_operations=1000)

    def test_nocase_peer_alias_is_not_exact_peer_evidence(self):
        r, _ = self.ready()
        self.sql(self.resources, 'DROP TABLE ChatName2Id')
        self.sql(self.resources, 'CREATE TABLE ChatName2Id (user_name TEXT COLLATE NOCASE)')
        self.sql(self.resources, "INSERT INTO ChatName2Id(rowid,user_name) VALUES (2,'PEER')")
        self.status(self.resolver([r]), r, 'source_message_mismatch')

    def test_noninteger_resource_identity_does_not_pass_sql_affinity(self):
        r, _ = self.ready()
        self.sql(self.resources, 'UPDATE MessageResourceInfo SET message_local_type=3.5')
        self.status(self.resolver([r]), r, 'source_message_mismatch')

    def test_wxgf_original_stored_without_claiming_rendering_or_usable_sticker(self):
        data = b'wxgf' + b'synthetic-original'
        r, _ = self.ready(data)
        rows = media.extract_media([r], self.resolver([r]), self.root / 'out', scratch_root=self.root)
        self.assertEqual(rows[0]['status'], 'stored_unsupported_format')
        self.assertTrue(rows[0]['stored'])
        self.assertFalse(rows[0]['recent_sticker'])
        self.assertEqual((self.root / 'out' / rows[0]['original_file']).read_bytes(), data)

    def container(self, data, key=b'k' * 16, xor=123, prefix=20, tail=10):
        # Encrypt synthetic media using CNG, never a real client's key/material.
        head = data[:prefix]
        pad = 16 - len(head) % 16
        head += bytes([pad]) * pad
        aes = media.chat_direct._Aes(key)
        try:
            mode = ctypes.create_unicode_buffer('ChainingModeECB')
            aes._check(aes._dll.BCryptSetProperty(aes._key, ctypes.c_wchar_p('ChainingMode'),
                                                  mode, ctypes.sizeof(mode), 0))
            source, target = ctypes.create_string_buffer(head, len(head)), ctypes.create_string_buffer(len(head))
            done = ctypes.c_ulong()
            aes._check(aes._dll.BCryptEncrypt(aes._key, source, len(head), None, None, 0,
                                              target, len(head), ctypes.byref(done), 0))
            cipher = target.raw[:done.value]
        finally:
            aes.close()
        return (b'\x07\x08V2\x08\x07' + struct.pack('<II', prefix, tail) + b'\x00' + cipher
                + data[prefix:len(data) - tail] + bytes(b ^ xor for b in data[len(data) - tail:]))

    @unittest.skipUnless(os.name == 'nt', 'Windows CNG synthetic V2 image fixture')
    def test_real_cng_v2_decode_uses_only_explicit_separate_image_key_and_xor(self):
        r = self.image()
        self.resource(r)
        self.original(r, data=self.container(PNG))
        resolver = self.resolver([r], image_key=b'k' * 16, xor_key=123)
        self.assertEqual(resolver(r).data, PNG)
        self.assertNotIn('kkkk', repr(resolver.links) + repr(resolver.issues))
        self.status(self.resolver([r]), r, 'image_key_required')
        self.status(self.resolver([r], image_key=b'k' * 16), r, 'image_xor_key_required')

    @unittest.skipUnless(os.name == 'nt', 'Windows CNG synthetic V2 JPEG fixture')
    def test_jpeg_tail_xor_inference_still_requires_final_message_hash(self):
        r = self.image(data=VALID_JPEG)
        self.resource(r)
        self.original(r, data=self.container(VALID_JPEG))
        self.assertEqual(self.resolver([r], image_key=b'k' * 16)(r).data, VALID_JPEG)
        wrong = replace(r, content_md5=hashlib.md5(PNG).hexdigest())
        self.sql(self.hardlinks, 'UPDATE image_hardlink_info_v4 SET md5=?', (wrong.content_md5,))
        self.status(self.resolver([wrong], image_key=b'k' * 16), wrong, 'source_hash_mismatch')


if __name__ == '__main__':
    unittest.main()
