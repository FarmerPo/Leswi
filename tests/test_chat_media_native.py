"""Synthetic native media-DB joins; never discover keys or read real accounts."""
from contextlib import closing
from dataclasses import replace
import hashlib
import importlib
from pathlib import Path
import sqlite3
import tempfile
import unittest

from memorynet import chat_media as media
from tests.test_chat_media import SILK, ref


class WechatVoiceResolverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='leswi-native-media-synthetic-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.counter = 0

    def voice(self, i=1, **kw):
        defaults = dict(platform='wechat', kind='voice', account_id='account', chat_id='peer',
                        source_db='message_0.db', source_table=media.chat_direct._table('peer'),
                        server_id=str(9000 + i))
        defaults.update(kw)
        return ref(i, **defaults)

    def database(self, rows=(), names=('unrelated', 'peer', 'other'), name=None):
        self.counter += 1
        path = self.root / (name or f'media_{self.counter}.db')
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE Name2Id (user_name TEXT)')
            db.executemany('INSERT INTO Name2Id VALUES (?)', ((n,) for n in names))
            db.execute('CREATE TABLE VoiceInfo (chat_name_id INTEGER, local_id INTEGER, svr_id INTEGER, '
                       'create_time INTEGER, voice_data BLOB, data_index INTEGER)')
            db.executemany('INSERT INTO VoiceInfo VALUES (?,?,?,?,?,?)', rows)
        return path

    def row(self, r=None, data=SILK, **changes):
        r = r or self.voice()
        values = dict(chat_name_id=2, local_id=int(r.message_id), svr_id=int(r.server_id),
                      create_time=r.timestamp, voice_data=data, data_index=7)
        values.update(changes)
        return tuple(values[k] for k in ('chat_name_id', 'local_id', 'svr_id', 'create_time',
                                         'voice_data', 'data_index'))

    def resolver(self, refs, paths, **kw):
        module = importlib.import_module('memorynet.chat_media_native')
        return module.WechatVoiceResolver(refs, paths, account_id='account',
                                          allowed_roots=[self.root], scratch_root=self.root, **kw)

    def test_native_join_archives_original_with_exact_message_binding(self):
        r = self.voice()
        path = self.database([self.row(r)])
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        resolver = self.resolver([r], [path])
        source = resolver(r)
        self.assertEqual(source.data, SILK)
        self.assertEqual(source.message_identity, r.identity)
        self.assertEqual(resolver.links[r.identity], dict(media_db=path.name, media_table='VoiceInfo',
                         media_rowid=1, chat_name_id=2, local_id=1, svr_id=9001, create_time=1))
        rows = media.extract_media([r], resolver, self.root / 'out', scratch_root=self.root)
        self.assertEqual(rows[0]['status'], 'decoder_required')
        self.assertTrue(rows[0]['stored'])
        self.assertEqual((self.root / 'out' / rows[0]['original_file']).read_bytes(), SILK)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.assertEqual(resolver.issues, [])
        self.assertFalse(any(p.name.startswith('media-read-') for p in self.root.iterdir()))

    def test_chat_mapping_comes_from_each_media_database_not_message_sender_ids(self):
        r = self.voice(sender_id='self')
        first = self.database([self.row(r, chat_name_id=3)], names=('peer', 'other', 'unselected'))
        second = self.database([self.row(r, chat_name_id=3)], names=('unselected', 'other', 'peer'))
        resolver = self.resolver([r], [first, second])
        self.assertEqual(resolver(r).data, SILK)
        self.assertEqual(resolver.links[r.identity]['media_db'], second.name)
        self.assertEqual(resolver.links[r.identity]['chat_name_id'], 3)

    def test_no_fallback_from_server_local_or_chat_identity_to_timestamp(self):
        r = self.voice()
        for changes in ({'chat_name_id': 3}, {'local_id': 2}, {'svr_id': 9999}, {'create_time': 2}):
            with self.subTest(changes=changes):
                path = self.database([self.row(r, **changes)])
                resolver = self.resolver([r], [path])
                self.assertIsNone(resolver(r))
                self.assertEqual(resolver.issues[0]['status'], 'missing_source')

    def test_duplicate_rows_and_cross_shard_duplicates_fail_closed_even_for_same_bytes(self):
        r = self.voice()
        first = self.database([self.row(r)])
        second = self.database([self.row(r)])
        duplicate = self.database([self.row(r), self.row(r)])
        for paths in ([duplicate], [first, second], [first, first]):
            with self.subTest(paths=paths):
                resolver = self.resolver([r], paths)
                with self.assertRaisesRegex(media.MediaError, '^ambiguous_voice_source$'):
                    resolver(r)
                self.assertNotIn(r.identity, resolver.links)
                rows = media.extract_media([r], resolver, self.root / f'out-{len(list(self.root.glob("out-*")))}',
                                           scratch_root=self.root)
                self.assertEqual(rows[0]['status'], 'ambiguous_voice_source')
                self.assertFalse(rows[0]['stored'])

    def test_missing_or_noncanonical_message_ids_are_receipted_not_guessed(self):
        good = self.voice(100)
        bad = [replace(self.voice(i), **change) for i, change in enumerate((
            {'server_id': ''}, {'server_id': '0'}, {'server_id': '09001'}, {'server_id': '9e3'},
            {'server_id': '9223372036854775808'}, {'message_id': '0'}, {'message_id': '01'},
            {'timestamp': 9223372036854775808}, {'source_table': 'Msg_wrong'}), 1)]
        path = self.database([self.row(good)])
        resolver = self.resolver([*bad, good], [path])
        self.assertEqual(resolver(good).data, SILK)
        for r in bad:
            with self.subTest(r=r), self.assertRaisesRegex(media.MediaError, '^voice_message_identity_required$'):
                resolver(r)
        self.assertEqual(len(resolver.issues), len(bad))

    def test_account_platform_and_kind_scope_is_not_interchangeable(self):
        r = self.voice()
        path = self.database([self.row(r)])
        for change in ({'account_id': 'different'}, {'platform': 'qq'}, {'kind': 'image'}):
            other = replace(r, **change)
            with self.subTest(change=change), self.assertRaisesRegex(media.MediaError, '^invalid_wechat_voice_ref$'):
                self.resolver([other], [path])
        resolver = self.resolver([r], [path])
        for change in ({'account_id': 'different'}, {'platform': 'qq'}, {'kind': 'image'},
                       {'server_id': '9999'}, {'timestamp': 999}, {'sender_id': 'different'},
                       {'sequence': 999}, {'content_md5': 'a' * 32}):
            self.assertIsNone(resolver(replace(r, **change)))

    def test_invalid_blob_rows_are_isolated_and_later_valid_message_survives(self):
        bad = [self.voice(i) for i in range(1, 4)]
        good = self.voice(4)
        path = self.database([self.row(bad[0], data=None), self.row(bad[1], data='not a blob'),
                              self.row(bad[2], data=b''), self.row(good)])
        resolver = self.resolver([*bad, good], [path])
        self.assertEqual(resolver(good).data, SILK)
        for r in bad:
            with self.assertRaisesRegex(media.MediaError, '^invalid_voice_blob$'):
                resolver(r)
        self.assertEqual(len(resolver.issues), 3)

    def test_blob_single_and_cumulative_budgets_are_checked_before_fetch(self):
        from unittest.mock import patch
        r = self.voice()
        path = self.database([self.row(r, data=b'x' * 100)])
        with patch.object(media, 'MediaSource', side_effect=AssertionError('must not construct source')):
            resolver = self.resolver([r], [path], max_bytes=50)
        with self.assertRaisesRegex(media.MediaError, '^media_too_large_or_invalid$'):
            resolver(r)
        refs = [self.voice(i) for i in (1, 2)]
        path = self.database([self.row(r) for r in refs])
        with self.assertRaisesRegex(media.MediaError, '^source_budget_exceeded$'):
            self.resolver(refs, [path], max_total_bytes=len(SILK))
        self.assertFalse(any(p.name.startswith('media-read-') for p in self.root.iterdir()))

    def test_count_database_and_total_snapshot_budgets(self):
        r = self.voice()
        one, two = self.database(), self.database()
        for kw, code in (({'max_databases': 1}, 'too_many_media_databases'),
                         ({'max_total_database_bytes': one.stat().st_size}, 'database_budget_exceeded')):
            with self.subTest(kw=kw), self.assertRaisesRegex(media.MediaError, '^' + code + '$'):
                self.resolver([r], iter([one, two]), **kw)
        with self.assertRaisesRegex(media.MediaError, '^database_limit$'):
            self.resolver([r], [one], max_total_database_bytes=one.stat().st_size - 1)
        self.assertFalse(any(p.name.startswith('media-read-') for p in self.root.iterdir()))

    def test_bad_configuration_and_duplicate_ref_do_not_read_database(self):
        r = self.voice()
        path = self.root / 'nonexistent.db'
        for kw in ({'max_bytes': 0}, {'max_total_bytes': True}, {'max_databases': 33},
                   {'max_total_database_bytes': 0}):
            with self.subTest(kw=kw), self.assertRaisesRegex(media.MediaError, '^invalid_media_limit$'):
                self.resolver([r], [path], **kw)
        with self.assertRaisesRegex(media.MediaError, '^duplicate_message_element$'):
            self.resolver([r, r], [path])

    def test_unselected_large_blob_does_not_use_source_budget(self):
        r = self.voice()
        path = self.database([self.row(r, data=b'x' * 1000, chat_name_id=3), self.row(r)])
        resolver = self.resolver([r], [path], max_bytes=len(SILK), max_total_bytes=len(SILK))
        self.assertEqual(resolver(r).data, SILK)

    def test_signed_server_id_and_sent_received_identities_are_kept(self):
        refs = [self.voice(1, server_id='-9001', sender_id='self'), self.voice(2, sender_id='peer')]
        path = self.database([self.row(r) for r in refs])
        resolver = self.resolver(refs, [path])
        for r in refs:
            self.assertEqual(resolver(r).message_identity, r.identity)
            self.assertEqual(resolver.links[r.identity]['svr_id'], int(r.server_id))

    def test_missing_database_schema_and_live_wal_fail_closed(self):
        r = self.voice()
        path = self.root / 'unsupported.db'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE unrelated(value)')
        with self.assertRaisesRegex(media.MediaError, '^unsupported_wechat_voice_schema$'):
            self.resolver([r], [path])
        valid = self.database([self.row(r)])
        Path(str(valid) + '-wal').write_bytes(b'not checkpointed')
        with self.assertRaisesRegex(media.MediaError, '^plaintext_snapshot_requires_checkpoint$'):
            self.resolver([r], [valid])
        self.assertFalse(any(p.name.startswith('media-read-') for p in self.root.iterdir()))

    def test_roots_and_actual_handle_boundary_still_apply_to_resource_database(self):
        from unittest.mock import patch
        r = self.voice()
        valid = self.database([self.row(r)])
        outside = self.root / 'allowed'
        outside.mkdir()
        module = importlib.import_module('memorynet.chat_media_native')
        with self.assertRaisesRegex(media.MediaError, '^source_outside_allowed_roots$'):
            module.WechatVoiceResolver([r], [valid], account_id='account', allowed_roots=[outside],
                                       scratch_root=self.root)
        with patch.object(media, '_opened_path', return_value=self.root.parent / 'foreign.db'):
            with self.assertRaisesRegex(media.MediaError, '^source_outside_allowed_roots$'):
                self.resolver([r], [valid])
        self.assertFalse(any(p.name.startswith('media-read-') for p in self.root.iterdir()))

    def test_snapshot_cleanup_after_interrupt_and_corrupt_sqlite(self):
        from unittest.mock import patch
        r = self.voice()
        valid = self.database([self.row(r)])
        with patch.object(media, '_columns', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.resolver([r], [valid])
        corrupt = self.root / 'corrupt.db'
        corrupt.write_bytes(b'not a database')
        with self.assertRaisesRegex(media.MediaError, '^database_read_failed$'):
            self.resolver([r], [corrupt])
        self.assertFalse(any(p.name.startswith('media-read-') for p in self.root.iterdir()))

    def test_bad_silk_is_not_decoded_by_resolver_and_original_is_preserved(self):
        r = self.voice()
        data = SILK + b'\x04\x00x'
        path = self.database([self.row(r, data=data)])
        resolver = self.resolver([r], [path])
        called = []
        rows = media.extract_media([r], resolver, self.root / 'out', scratch_root=self.root,
                                   decoder=lambda data, rate: called.append(True))
        self.assertTrue(rows[0]['stored'])
        self.assertEqual(rows[0]['status'], 'invalid_silk_packets')
        self.assertEqual((self.root / 'out' / rows[0]['original_file']).read_bytes(), data)
        self.assertEqual(called, [])

    def test_successful_source_is_independent_of_later_database_changes(self):
        r = self.voice()
        path = self.database([self.row(r)])
        resolver = self.resolver([r], [path])
        path.write_bytes(b'replaced after snapshot')
        self.assertEqual(resolver(r).data, SILK)

    def test_empty_database_list_is_missing_not_success(self):
        r = self.voice()
        resolver = self.resolver([r], [])
        self.assertIsNone(resolver(r))
        self.assertEqual(resolver.issues[0]['status'], 'missing_source')

    def test_non_string_server_identity_is_receipted_not_a_type_error(self):
        for value in (None, 9001, b'9001', ['9001']):
            with self.subTest(value=value):
                r = self.voice(server_id=value)
                resolver = self.resolver([r], [])
                with self.assertRaisesRegex(media.MediaError, '^voice_message_identity_required$'):
                    resolver(r)

    def test_declared_rowid_alias_cannot_redirect_blob_or_chat_join(self):
        r = self.voice()
        for table in ('VoiceInfo', 'Name2Id'):
            with self.subTest(table=table):
                path = self.database([self.row(r)])
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute(f'ALTER TABLE "{table}" ADD COLUMN rowid INTEGER')
                    db.execute(f'UPDATE "{table}" SET rowid=2')
                with self.assertRaisesRegex(media.MediaError, '^unsupported_wechat_voice_schema$'):
                    self.resolver([r], [path])

    def test_views_and_without_rowid_are_rejected_before_blob_fetch(self):
        r = self.voice()
        for layout in ('view', 'without_rowid'):
            with self.subTest(layout=layout):
                path = self.database([self.row(r)])
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute('ALTER TABLE VoiceInfo RENAME TO hidden_data')
                    if layout == 'view':
                        db.execute('CREATE VIEW VoiceInfo AS SELECT * FROM hidden_data')
                    else:
                        db.execute('CREATE TABLE VoiceInfo (chat_name_id, local_id PRIMARY KEY, '
                                   'svr_id, create_time, voice_data, data_index) WITHOUT ROWID')
                with self.assertRaisesRegex(media.MediaError, '^unsupported_wechat_voice_schema$'):
                    self.resolver([r], [path])

    def test_message_scanner_to_native_join_to_archive_with_null_body(self):
        path = self.root / 'message_0.db'
        table = media.chat_direct._table('peer')
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE Name2Id (user_name TEXT)')
            db.executemany('INSERT INTO Name2Id VALUES (?)', [('self',), ('peer',)])
            db.execute(f'CREATE TABLE "{table}" (local_id,server_id,local_type,real_sender_id,create_time,'
                       'sort_seq,message_content,WCDB_CT_message_content)')
            db.executemany(f'INSERT INTO "{table}" VALUES (?,?,?,?,?,?,?,?)', [
                (1, 9001, 34, 1, 101, 1, None, 0), (2, 9002, 34, 2, 102, 2, None, 0)])
        refs = media.wechat_media_refs(path, 'account', ['peer'], allowed_roots=[self.root], scratch_root=self.root)
        voice_db = self.database([self.row(r) for r in refs])
        resolver = self.resolver(refs, [voice_db])
        rows = media.extract_media(refs, resolver, self.root / 'out', scratch_root=self.root)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r['sender_id'] for r in rows}, {'self', 'peer'})
        self.assertEqual([r['server_id'] for r in rows], ['9002', '9001'])
        self.assertTrue(all(r['stored'] and r['status'] == 'decoder_required' for r in rows))
        self.assertEqual(len(list((self.root / 'out').iterdir())), 1)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['media_1.db', 'message_0.db', 'out'])

    def test_real_sqlite_instruction_budget_interrupts_unindexed_queries_and_cleans_snapshot(self):
        refs = [self.voice(i) for i in range(1, 501)]
        # These rows cannot match, but an unindexed scan would otherwise repeat.
        path = self.database([self.row(self.voice(1000 + i)) for i in range(10000)])
        before = path.read_bytes()
        with self.assertRaisesRegex(media.MediaError, '^database_read_failed$'):
            self.resolver(refs, [path])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual([p.name for p in self.root.iterdir()], [path.name])


if __name__ == '__main__':
    unittest.main()
