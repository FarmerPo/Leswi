"""QQ native media pairing against synthetic DBs and account-local files only."""
from contextlib import closing
from dataclasses import replace
from datetime import datetime
import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from memorynet import chat_media as media
from memorynet.chat_media_qq import QQMediaResolver
from tests.test_chat_media import PNG, SILK, blob, field, ref


class QQMediaResolverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='leswi-qq-media-synthetic-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cache = self.root / 'account' / 'nt_data'
        self.cache.mkdir(parents=True)
        self.db = self.root / 'nt_msg.db'
        with closing(sqlite3.connect(self.db)) as db, db:
            for table in ('c2c_msg_table', 'group_msg_table'):
                db.execute(f'CREATE TABLE {table} ("40001", "40003", "40020", "40021", '
                           '"40050", "40800", "40013")')
        self.stamp = int(datetime(2026, 12, 3, 12).timestamp())
        self.digest = hashlib.md5(PNG).digest()
        self.name = self.digest.hex() + '.png'

    def item(self, kind=2, data=PNG, **changes):
        item = {45002: kind, 45402: (hashlib.md5(data).hexdigest() + ('.amr' if kind == 4 else '.png')).encode(),
                45405: len(data), 45406: hashlib.md5(data).digest()}
        item.update({int(k): v for k, v in changes.items()})
        return item

    def message(self, i=1, items=None, group=False, peer='peer', sent=0, **changes):
        r = ref(i, account_id='account', sender_id='self', timestamp=self.stamp,
                source_table='group_msg_table' if group else 'c2c_msg_table',
                chat_id=('group:' if group else '') + peer)
        values = dict(ident=i, seq=r.sequence, sender=r.sender_id, peer=peer,
                      stamp=r.timestamp, data=blob(*(items if items is not None else [self.item()])), sent=sent)
        values.update(changes)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute(f'INSERT INTO {r.source_table} VALUES (?,?,?,?,?,?,?)', tuple(values.values()))
        return r

    def file(self, data=PNG, month='2026-12', family='Pic', name=None, directory='Ori'):
        folder = self.cache / family / month / directory
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (name or (hashlib.md5(data).hexdigest() + ('.amr' if family == 'Ptt' else '.png')))
        path.write_bytes(data)
        return path

    def resolver(self, refs, **kw):
        return QQMediaResolver(refs, self.db, self.cache, account_id='account',
                               allowed_roots=[self.root], scratch_root=self.root, **kw)

    def status(self, resolver, r, expected):
        with self.assertRaisesRegex(media.MediaError, '^' + expected + '$'):
            resolver(r)
        self.assertNotIn(r.identity, resolver.links)
        self.assertTrue(any(i['message_id'] == r.message_id and i['status'] == expected for i in resolver.issues))

    def test_current_month_original_is_exact_bound_snapshot_and_sources_unchanged(self):
        r = self.message()
        path = self.file()
        before_db, before_file = self.db.read_bytes(), path.read_bytes()
        resolver = self.resolver([r])
        self.assertEqual(resolver(r).data, PNG)
        self.assertEqual(resolver(r).message_identity, r.identity)
        self.assertEqual(resolver.links[r.identity], dict(message_table='c2c_msg_table', element_index=0,
                         family='Pic', month='2026-12', md5=self.digest.hex(), size=len(PNG)))
        self.assertEqual(resolver.issues, [])
        self.assertEqual(self.db.read_bytes(), before_db)
        self.assertEqual(path.read_bytes(), before_file)
        self.assertFalse(list(self.root.glob('media-read-*')))
        path.write_bytes(b'changed synthetic data')
        self.assertEqual(resolver(r).data, PNG)

    def test_scanned_refs_feed_resolver_for_mixed_message_indices_and_stickers(self):
        items = [{45002: 1, 45101: b'synthetic'}, self.item(), self.item(kind=4, data=SILK),
                 self.item(**{'45003': 1})]
        self.message(items=items)
        self.file()
        self.file(SILK, family='Ptt')
        refs = media.qq_media_refs(self.db, 'account', ['peer'], allowed_roots=[self.root], scratch_root=self.root)
        resolver = self.resolver(refs)
        self.assertEqual([r.element_index for r in refs], [1, 2, 3])
        self.assertEqual([r.kind for r in refs], ['image', 'voice', 'sticker'])
        self.assertEqual([resolver(r).data for r in refs], [PNG, SILK, PNG])
        rows = media.extract_media(refs, resolver, self.root / 'out', scratch_root=self.root)
        self.assertEqual([r['status'] for r in rows], ['ready', 'decoder_required', 'ready'])
        self.assertEqual(sum(r['recent_sticker'] for r in rows), 1)
        for row in rows:
            self.assertEqual((self.root / 'out' / row['original_file']).read_bytes(),
                             SILK if row['kind'] == 'voice' else PNG)

    def test_group_and_private_same_id_never_cross_match(self):
        private = self.message()
        group = self.message(group=True, items=[self.item(kind=4, data=SILK)])
        group = replace(group, kind='voice')
        self.file()
        self.file(SILK, family='Ptt')
        resolver = self.resolver([private, group])
        self.assertEqual(resolver(private).data, PNG)
        self.assertEqual(resolver(group).data, SILK)

    def test_only_selected_peer_is_read(self):
        wanted = self.message()
        self.message(2, peer='unselected', data=b'\xff')
        self.file()
        resolver = self.resolver([wanted])
        self.assertEqual(resolver(wanted).data, PNG)
        self.assertEqual(resolver.issues, [])

    def test_unique_cross_month_match_and_current_month_preference(self):
        r = self.message()
        self.file(month='2026-10')
        resolver = self.resolver([r])
        self.assertEqual(resolver.links[r.identity]['month'], '2026-10')
        self.file(month='2026-11')
        self.status(self.resolver([r]), r, 'ambiguous_qq_media_source')
        self.file()
        resolver = self.resolver([r])
        self.assertEqual(resolver.links[r.identity]['month'], '2026-12')

    def test_multiple_candidates_do_not_dedupe_even_identical_bytes(self):
        r = self.message()
        self.file(month='2026-10')
        self.file(month='2026-11')
        resolver = self.resolver([r])
        self.status(resolver, r, 'ambiguous_qq_media_source')
        rows = media.extract_media([r], resolver, self.root / 'out', scratch_root=self.root)
        self.assertFalse(rows[0]['stored'])
        self.assertEqual(rows[0]['status'], 'ambiguous_qq_media_source')

    def test_thumbnail_only_never_returns_original_or_consumes_sticker_slot(self):
        r = replace(self.message(items=[self.item(**{'45003': 1})]), kind='sticker')
        self.file(name=self.digest.hex() + '_720.png', directory='Thumb')
        resolver = self.resolver([r])
        self.status(resolver, r, 'thumbnail_only')
        rows = media.extract_media([r], resolver, self.root / 'out', scratch_root=self.root)
        self.assertFalse(rows[0]['recent_sticker'])
        self.assertFalse(rows[0]['stored'])

    def test_thumbnail_zero_variant_cross_month_and_missing_voice_distinct(self):
        image = self.message()
        voice = replace(self.message(2, items=[self.item(kind=4, data=SILK)]), kind='voice')
        self.file(month='2026-11', name=self.digest.hex() + '_0.png', directory='Thumb')
        resolver = self.resolver([image, voice])
        self.status(resolver, image, 'thumbnail_only')
        self.status(resolver, voice, 'missing_source')

    def test_no_original_and_urls_never_trigger_network_or_path_fallback(self):
        item = self.item(**{'45802': b'/download?appid=1&fileid=synthetic',
                            '45803': b'https://invalid.example/a.png', '45804': b'C:\\private\\a.png'})
        r = self.message(items=[item])
        self.status(self.resolver([r]), r, 'missing_source')

    def test_non_md5_filename_is_supported_but_contents_must_match(self):
        r = self.message(items=[self.item(**{'45402': b'original-name.png'})])
        self.file(name='original-name.png')
        self.assertEqual(self.resolver([r])(r).data, PNG)

    def test_wrong_hash_or_size_is_never_archived_as_original(self):
        wrong_hash = self.message()
        wrong_size = self.message(2, items=[self.item(**{'45402': b'different.png', '45405': len(PNG) + 1})])
        self.file(data=b'x' * len(PNG), name=self.name)
        self.file(name='different.png')
        resolver = self.resolver([wrong_hash, wrong_size])
        self.status(resolver, wrong_hash, 'source_hash_mismatch')
        self.status(resolver, wrong_size, 'source_size_mismatch')
        rows = media.extract_media([wrong_hash, wrong_size], resolver, self.root / 'out', scratch_root=self.root)
        self.assertTrue(all(not row['stored'] for row in rows))
        self.assertEqual(list((self.root / 'out').iterdir()), [])

    def test_wrong_current_month_does_not_fall_back_to_other_month(self):
        r = self.message()
        self.file(month='2026-11')
        self.file(data=b'x' * len(PNG), name=self.name)
        self.status(self.resolver([r]), r, 'source_hash_mismatch')

    def test_each_identity_field_and_full_ref_are_rechecked(self):
        r = self.message()
        self.file()
        resolver = self.resolver([r])
        for changes in ({'sender_id': 'other'}, {'timestamp': self.stamp + 1}, {'sequence': 2},
                        {'kind': 'voice'}, {'element_index': 1}, {'content_md5': 'a' * 32}):
            altered = replace(r, **changes)
            with self.subTest(changes=changes):
                self.assertIsNone(resolver(altered))
                self.status(self.resolver([altered]), altered, 'source_message_mismatch')

    def test_missing_and_duplicate_messages_are_not_selected_arbitrarily(self):
        r = self.message()
        missing = replace(r, message_id='404')
        self.message()
        self.file()
        resolver = self.resolver([r, missing])
        self.status(resolver, r, 'ambiguous_qq_message')
        self.status(resolver, missing, 'missing_qq_message')

    def test_withdrawn_group_message_is_not_a_media_original(self):
        r = self.message(group=True, sent=3)
        self.file()
        self.status(self.resolver([r]), r, 'source_message_mismatch')

    def test_invalid_or_oversized_blob_is_isolated(self):
        bad = self.message(data=b'\xff')
        huge = self.message(2, data=b'x' * 501)
        good = self.message(3)
        self.file()
        resolver = self.resolver([bad, huge, good], max_metadata_bytes=500)
        self.status(resolver, bad, 'invalid_qq_media_record')
        self.status(resolver, huge, 'invalid_qq_media_record')
        self.assertEqual(resolver(good).data, PNG)

    def test_duplicate_protobuf_fields_and_too_many_elements_fail_closed(self):
        duplicated = field(40800, b''.join(field(k, v) for k, v in self.item().items()) + field(45405, len(PNG)))
        bad = self.message(data=duplicated)
        huge = self.message(2, data=blob(*([{45002: 1}] * 4097)))
        resolver = self.resolver([bad, huge])
        self.status(resolver, bad, 'invalid_qq_media_record')
        self.status(resolver, huge, 'invalid_qq_media_record')

    def test_missing_hash_size_or_name_is_not_inferred(self):
        refs = []
        expected = []
        for i, (field_no, code) in enumerate(((45406, 'qq_media_hash_required'),
                                            (45405, 'qq_media_size_required'),
                                            (45402, 'qq_media_filename_required')), 1):
            item = self.item()
            del item[field_no]
            refs.append(self.message(i, items=[item]))
            expected.append(code)
        self.file()
        resolver = self.resolver(refs)
        for r, code in zip(refs, expected):
            self.status(resolver, r, code)

    def test_invalid_hash_and_zero_size_are_isolated(self):
        first = self.message(items=[self.item(**{'45406': b'bad'})])
        second = self.message(2, items=[self.item(**{'45405': 0})])
        resolver = self.resolver([first, second])
        self.status(resolver, first, 'qq_media_hash_required')
        self.status(resolver, second, 'qq_media_size_required')

    def test_unsafe_filenames_never_escape_account_or_become_urls(self):
        refs = [self.message(i, items=[self.item(**{'45402': name})]) for i, name in enumerate(
            (b'../a.png', b'..\\a.png', b'C:\\a.png', b'https://a.png', b'CON.png', b'a.png:stream',
             b'\\\\server\\a.png', b'a.png ', b'a\x00.png', b'\xff.png', b'a' * 201 + b'.png'), 1)]
        resolver = self.resolver(refs)
        for r in refs:
            self.status(resolver, r, 'invalid_qq_media_filename')

    def test_builtin_emoji_has_no_native_original_rule(self):
        r = replace(self.message(items=[{45002: 6}]), kind='sticker')
        self.status(self.resolver([r]), r, 'unsupported_qq_media_element')

    def test_account_database_platform_and_table_binding(self):
        r = self.message()
        for changes in ({'account_id': 'other'}, {'platform': 'wechat'}, {'source_db': 'other.db'},
                        {'source_table': 'arbitrary'}, {'chat_id': 'group:peer'}):
            with self.subTest(changes=changes), self.assertRaisesRegex(media.MediaError, '^invalid_qq_media_ref$'):
                self.resolver([replace(r, **changes)])
        with self.assertRaisesRegex(media.MediaError, '^source_outside_allowed_roots$'):
            QQMediaResolver([r], self.db, self.cache, account_id='account',
                            allowed_roots=[self.db], scratch_root=self.root)

    def test_other_account_original_is_not_searched(self):
        r = self.message()
        other = self.root / 'other-account' / 'nt_data' / 'Pic' / '2026-12' / 'Ori'
        other.mkdir(parents=True)
        (other / self.name).write_bytes(PNG)
        self.status(self.resolver([r]), r, 'missing_source')

    def test_directory_junction_to_other_account_is_rejected(self):
        r = self.message()
        outside = self.root / 'other-account'
        outside.mkdir()
        (outside / self.name).write_bytes(PNG)
        parent = self.cache / 'Pic' / '2026-12'
        parent.mkdir(parents=True)
        alias = parent / 'Ori'
        if os.name == 'nt':
            result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(alias), str(outside)],
                                    capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0)
        else:
            alias.symlink_to(outside, target_is_directory=True)
        # Remove only the test junction, never its target; TemporaryDirectory owns the rest.
        self.addCleanup(lambda: alias.rmdir() if os.name == 'nt' else alias.unlink())
        with self.assertRaisesRegex(media.MediaError, '^source_outside_account_root$'):
            self.resolver([r])
        self.assertEqual((outside / self.name).read_bytes(), PNG)

    def test_opened_handle_identity_is_rechecked(self):
        r = self.message()
        self.file()
        with patch.object(media, '_opened_path', return_value=self.cache / 'other.png'):
            with self.assertRaisesRegex(media.MediaError, '^source_outside_account_root$'):
                self.resolver([r])

    def test_index_and_cumulative_read_limits_abort(self):
        first = self.message()
        second = self.message(2)
        self.file()
        with self.assertRaisesRegex(media.MediaError, '^qq_media_index_limit$'):
            self.resolver([first], max_entries=1)
        with self.assertRaisesRegex(media.MediaError, '^source_budget_exceeded$'):
            self.resolver([first, second], max_total_bytes=len(PNG))

    def test_per_file_limit_is_receipted_and_other_refs_continue(self):
        first = self.message()
        second = replace(self.message(2, items=[self.item(kind=4, data=SILK)]), kind='voice')
        self.file()
        self.file(SILK, family='Ptt')
        resolver = self.resolver([first, second], max_bytes=len(SILK))
        self.status(resolver, first, 'media_too_large_or_invalid')
        self.assertEqual(resolver(second).data, SILK)

    def test_wrong_size_files_still_charge_cumulative_budget(self):
        first = self.message(items=[self.item(**{'45405': 1})])
        second = self.message(2, items=[self.item(**{'45405': 1})])
        self.file()
        with self.assertRaisesRegex(media.MediaError, '^source_budget_exceeded$'):
            self.resolver([first, second], max_total_bytes=len(PNG))

    def test_recent_ten_backfill_after_native_thumbnail_and_hash_failures(self):
        from tests.test_chat_media_step2 import tiny_png
        refs = []
        for i in range(1, 14):
            data = tiny_png(i)
            r = replace(self.message(i, items=[self.item(data=data, **{'45003': 1})]), kind='sticker')
            refs.append(r)
            digest = hashlib.md5(data).hexdigest()
            if i == 13:
                self.file(data=data, name=digest + '_0.png', directory='Thumb')
            elif i == 12:
                self.file(data=b'x' * len(data), name=digest + '.png')
            else:
                self.file(data=data)
        resolver = self.resolver(refs)
        rows = media.extract_media(refs, resolver, self.root / 'out', scratch_root=self.root)
        self.assertEqual([r['status'] for r in rows[:2]], ['thumbnail_only', 'source_hash_mismatch'])
        self.assertTrue(all(not r['stored'] for r in rows[:2]))
        self.assertEqual([r['message_id'] for r in rows if r['recent_sticker']],
                         [str(i) for i in range(11, 1, -1)])

    def test_schema_and_uncheckpointed_wal_fail_with_stable_codes(self):
        r = self.message()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('ALTER TABLE c2c_msg_table RENAME COLUMN "40800" TO broken')
        with self.assertRaisesRegex(media.MediaError, '^unsupported_qq_media_schema$'):
            self.resolver([r])
        Path(str(self.db) + '-wal').write_bytes(b'uncheckpointed synthetic')
        with self.assertRaisesRegex(media.MediaError, '^plaintext_snapshot_requires_checkpoint$'):
            self.resolver([r])

    def test_bulk_messages_use_one_selected_table_pass(self):
        refs = [ref(i, account_id='account', sender_id='self', timestamp=self.stamp) for i in range(1, 601)]
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executemany('INSERT INTO c2c_msg_table VALUES (?,?,?,?,?,?,?)',
                           ((i, i, 'self', 'peer', self.stamp, blob(self.item()), 0) for i in range(1, 601)))
        self.file()
        from contextlib import contextmanager
        readonly = media._readonly
        statements = []
        @contextmanager
        def traced(*args, **kwargs):
            with readonly(*args, **kwargs) as db:
                db.set_trace_callback(statements.append)
                yield db
        with patch.object(media, '_readonly', new=traced):
            resolver = self.resolver(refs)
        self.assertTrue(all(resolver(r).data == PNG for r in refs))
        self.assertEqual(len([s for s in statements if s.startswith('SELECT ')]), 1)

    def test_repeated_unknown_fields_are_not_identity_ambiguity(self):
        element = b''.join(field(k, v) for k, v in self.item().items()) + field(49000, 1) + field(49000, 2)
        r = self.message(data=field(40800, element))
        self.file()
        self.assertEqual(self.resolver([r])(r).data, PNG)

    def test_filename_case_follows_host_filesystem_rules(self):
        r = self.message(items=[self.item(**{'45402': self.name.upper().encode()})])
        self.file()
        resolver = self.resolver([r])
        if os.name == 'nt':
            self.assertEqual(resolver(r).data, PNG)
        else:
            self.status(resolver, r, 'missing_source')

    def test_oversized_sender_and_noninteger_order_are_rejected(self):
        first = self.message(sender='x' * 3000)
        second = self.message(2, seq='1')
        resolver = self.resolver([first, second])
        self.status(resolver, first, 'source_message_mismatch')
        self.status(resolver, second, 'source_message_mismatch')

    def test_source_larger_than_limit_is_rejected_before_read(self):
        r = self.message(items=[self.item(**{'45405': 1})])
        self.file()
        self.status(self.resolver([r], max_bytes=len(PNG) - 1), r, 'media_too_large_or_invalid')

    def test_unreadable_candidate_is_receipted_and_does_not_leak_exception(self):
        r = self.message()
        path = self.file()
        opened = Path.open
        def denied(p, *args, **kwargs):
            if p == path:
                raise PermissionError('synthetic private path')
            return opened(p, *args, **kwargs)
        with patch.object(Path, 'open', new=denied):
            resolver = self.resolver([r])
        self.status(resolver, r, 'source_read_failed')
        self.assertNotIn('private path', repr(resolver.issues))

    def test_invalid_limits(self):
        r = self.message()
        for kwargs in ({'max_bytes': 0}, {'max_total_bytes': -1}, {'max_entries': True},
                       {'max_metadata_bytes': 0}):
            with self.subTest(kwargs=kwargs), self.assertRaises(media.MediaError):
                self.resolver([r], **kwargs)

    def test_receipts_do_not_contain_paths_urls_or_payload(self):
        r = self.message(items=[self.item(**{'45402': b'https://private.invalid/secret.png'})])
        resolver = self.resolver([r])
        text = repr(resolver.issues) + repr(resolver.links)
        self.assertNotIn(str(self.root), text)
        self.assertNotIn('private.invalid', text)
        self.assertNotIn('secret', text)
        self.assertNotIn(repr(PNG), text)


    def test_indexed_peer_filter_avoids_unselected_large_group_under_small_budget(self):
        r = self.message(group=True, peer='12345')
        payload = blob(self.item())
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('CREATE INDEX group_peer ON group_msg_table("40021")')
            db.executemany('INSERT INTO group_msg_table VALUES (?,?,?,?,?,?,?)',
                           ((i, i, 'self', 'unselected', self.stamp, payload, 0)
                            for i in range(2, 50002)))
        self.file()
        from contextlib import contextmanager
        readonly, statements = media._readonly, []
        @contextmanager
        def traced(*args, **kwargs):
            with readonly(*args, **kwargs) as db:
                db.set_trace_callback(statements.append)
                yield db
        with patch.object(media, '_readonly', new=traced):
            resolver = self.resolver([r], max_sql_operations=1000)
        self.assertEqual(resolver(r).data, PNG)
        selects = [s for s in statements if s.startswith('SELECT ')]
        self.assertEqual(len(selects), 1)
        self.assertIn('WHERE "40021" IN (', selects[0])
        with closing(sqlite3.connect(self.db)) as db:
            # EXPLAIN needs the exact same predicate function registration.
            db.create_function('_leswi_qq_requested', 2, lambda ident, peer: 1)
            plans = db.execute('EXPLAIN QUERY PLAN ' + selects[0]).fetchall()
        self.assertTrue(any('SEARCH' in row[3] and 'group_peer' in row[3] for row in plans), plans)
        self.assertFalse(list(self.root.glob('media-read-*')))

    def test_unindexed_query_exhaustion_has_its_own_safe_error_and_cleans_snapshot(self):
        r = self.message()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executemany('INSERT INTO c2c_msg_table VALUES (?,?,?,?,?,?,?)',
                           ((i, i, 'self', 'unselected', self.stamp, b'', 0) for i in range(2, 10002)))
        self.file()
        with self.assertRaisesRegex(media.MediaError, '^qq_media_query_limit$') as caught:
            self.resolver([r], max_sql_operations=1000)
        self.assertNotIn(str(self.root), str(caught.exception))
        self.assertFalse(list(self.root.glob('media-read-*')))

    def test_integer_and_text_peer_storage_preserve_exact_string_identities(self):
        refs = []
        for i, peer in enumerate(('12345', '-12345', '00123', '9223372036854775808'), 1):
            refs.append(self.message(i, peer=peer))
        numeric = self.message(5, peer='67890')
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('UPDATE c2c_msg_table SET "40021"=67890 WHERE "40001"=5')
        refs.append(numeric)
        self.file()
        resolver = self.resolver(refs)
        self.assertTrue(all(resolver(r).data == PNG for r in refs))
        self.assertIsNone(resolver(replace(refs[2], chat_id='123')))

    def test_chunked_peer_filter_handles_more_than_sql_parameter_chunk(self):
        payload = blob(self.item())
        refs = [ref(i, account_id='account', sender_id='self', timestamp=self.stamp,
                    chat_id=str(i + 10000)) for i in range(1, 452)]
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('CREATE INDEX private_peer ON c2c_msg_table("40021")')
            db.executemany('INSERT INTO c2c_msg_table VALUES (?,?,?,?,?,?,?)',
                           ((i, i, 'self', str(i + 10000), self.stamp, payload, 0)
                            for i in range(1, 452)))
        self.file()
        from contextlib import contextmanager
        readonly, statements = media._readonly, []
        @contextmanager
        def traced(*args, **kwargs):
            with readonly(*args, **kwargs) as db:
                db.set_trace_callback(statements.append)
                yield db
        with patch.object(media, '_readonly', new=traced):
            resolver = self.resolver(refs)
        self.assertTrue(all(resolver(r).data == PNG for r in refs))
        self.assertEqual(len([s for s in statements if s.startswith('SELECT ')]), 3)

    def test_nocase_collation_across_chunks_does_not_create_false_duplicates(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('DROP TABLE c2c_msg_table')
            db.execute('CREATE TABLE c2c_msg_table ("40001", "40003", "40020", '
                       '"40021" TEXT COLLATE NOCASE, "40050", "40800", "40013")')
            db.execute('CREATE INDEX private_peer ON c2c_msg_table("40021")')
        # Sorted "A" and "a" fall in different chunks; IN matches both under NOCASE.
        peers = ['A', *(f'B{i:03}' for i in range(200)), 'a']
        refs = [self.message(i, peer=peer) for i, peer in enumerate(peers, 1)]
        self.file()
        resolver = self.resolver(refs)
        self.assertEqual(resolver.issues, [])
        self.assertTrue(all(resolver(r).data == PNG for r in refs))

    def test_chunked_filter_does_not_hide_duplicate_rows(self):
        refs = [self.message(i, peer=str(i)) for i in range(1, 203)]
        self.message(202, peer='202')
        self.file()
        resolver = self.resolver(refs)
        self.status(resolver, refs[-1], 'ambiguous_qq_message')
        self.assertTrue(all(resolver(r).data == PNG for r in refs[:-1]))

    def test_lazy_construction_never_reads_original_bytes_and_does_not_cache_payloads(self):
        r = self.message()
        self.file()
        with patch.object(QQMediaResolver, '_load', side_effect=AssertionError('eager read')):
            resolver = self.resolver([r], lazy=True)
        self.assertEqual(resolver.links, {})
        self.assertEqual(resolver._sources, {})
        source = resolver(r)
        self.assertEqual(source.data, PNG)
        self.assertEqual(source.message_identity, r.identity)
        self.assertEqual(resolver._sources, {})
        self.assertEqual(resolver._total_bytes, len(PNG))
        self.assertIn(r.identity, resolver.links)

    def test_lazy_many_refs_fit_without_upfront_total_bytes_and_budget_stops_batch(self):
        refs = [self.message(i) for i in range(1, 21)]
        self.file()
        resolver = self.resolver(refs, lazy=True, max_total_bytes=len(PNG))
        self.assertEqual(resolver._total_bytes, 0)
        self.assertEqual(resolver(refs[0]).data, PNG)
        for r in (refs[1], refs[2], refs[0]):
            with self.assertRaisesRegex(media.MediaError, '^source_budget_exceeded$'):
                resolver(r)
        self.assertEqual(resolver._total_bytes, len(PNG))
        self.assertEqual(resolver._sources, {})

    def test_lazy_repeat_reads_charge_again_but_returned_bytes_are_immutable(self):
        r = self.message()
        path = self.file()
        resolver = self.resolver([r], lazy=True, max_total_bytes=2 * len(PNG))
        first, second = resolver(r), resolver(r)
        self.assertEqual(first.data, second.data)
        self.assertEqual(resolver._total_bytes, 2 * len(PNG))
        path.write_bytes(b'x' * len(PNG))
        self.assertEqual(first.data, PNG)
        with self.assertRaisesRegex(media.MediaError, '^source_budget_exceeded$'):
            resolver(r)
        self.assertEqual(resolver._sources, {})

    def test_lazy_changed_file_is_rejected_and_failure_receipt_is_not_duplicated(self):
        r = self.message()
        path = self.file()
        resolver = self.resolver([r], lazy=True)
        path.write_bytes(b'x' * len(PNG))
        for _ in range(2):
            self.status(resolver, r, 'source_hash_mismatch')
        self.assertEqual(len(resolver.issues), 1)
        self.assertEqual(resolver._total_bytes, len(PNG))

    def test_lazy_wrong_size_attempt_charges_budget_and_good_ref_remains_usable(self):
        first = self.message(items=[self.item(**{'45405': 1})])
        second = replace(self.message(2, items=[self.item(kind=4, data=SILK)]), kind='voice')
        self.file()
        self.file(SILK, family='Ptt')
        resolver = self.resolver([first, second], lazy=True, max_total_bytes=len(PNG) + len(SILK))
        self.status(resolver, first, 'source_size_mismatch')
        self.assertEqual(resolver(second).data, SILK)
        self.assertEqual(resolver._total_bytes, len(PNG) + len(SILK))

    def test_lazy_removed_original_has_per_message_failure(self):
        r = self.message()
        path = self.file()
        resolver = self.resolver([r], lazy=True)
        path.unlink()
        self.status(resolver, r, 'source_read_failed')
        self.assertEqual(resolver._total_bytes, 0)

    def test_lazy_uses_metadata_snapshot_after_database_cleanup(self):
        r = self.message()
        self.file()
        resolver = self.resolver([r], lazy=True)
        self.db.unlink()
        self.assertEqual(resolver(r).data, PNG)
        self.assertFalse(list(self.root.glob('media-read-*')))

    def test_lazy_full_ref_mismatch_does_not_read_source(self):
        r = self.message()
        self.file()
        resolver = self.resolver([r], lazy=True)
        with patch.object(QQMediaResolver, '_load', side_effect=AssertionError('invalid ref read')):
            self.assertIsNone(resolver(replace(r, timestamp=r.timestamp + 1)))
            self.assertIsNone(resolver(replace(r, account_id='other')))
        self.assertEqual(resolver._total_bytes, 0)

    def test_lazy_junction_inserted_after_indexing_aborts_without_cross_account_read(self):
        r = self.message()
        path = self.file()
        resolver = self.resolver([r], lazy=True)
        original_dir = path.parent
        original_dir.rename(original_dir.with_name('original-safe'))
        foreign = self.root / 'foreign'
        foreign.mkdir()
        (foreign / self.name).write_bytes(PNG)
        if os.name == 'nt':
            result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(original_dir), str(foreign)],
                                    capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0)
        else:
            original_dir.symlink_to(foreign, target_is_directory=True)
        self.addCleanup(lambda: original_dir.rmdir() if os.name == 'nt' else original_dir.unlink())
        with self.assertRaisesRegex(media.MediaError, '^source_outside_account_root$'):
            resolver(r)
        self.assertEqual(resolver._total_bytes, 0)
        self.assertEqual((foreign / self.name).read_bytes(), PNG)

    def test_lazy_actual_handle_scope_is_rechecked_and_stops_followup_calls(self):
        r = self.message()
        self.file()
        resolver = self.resolver([r], lazy=True)
        with patch.object(media, '_opened_path', return_value=self.cache / 'other.png'):
            with self.assertRaisesRegex(media.MediaError, '^source_outside_account_root$'):
                resolver(r)
        with self.assertRaisesRegex(media.MediaError, '^source_outside_account_root$'):
            resolver(r)
        self.assertEqual(resolver._total_bytes, 0)

    def test_lazy_extract_media_retains_ready_images_and_original_voice_without_cache(self):
        image = self.message()
        voice = replace(self.message(2, items=[self.item(kind=4, data=SILK)]), kind='voice')
        self.file()
        self.file(SILK, family='Ptt')
        resolver = self.resolver([image, voice], lazy=True)
        rows = media.extract_media([image, voice], resolver, self.root / 'out', scratch_root=self.root)
        self.assertEqual({row['kind']: row['status'] for row in rows},
                         {'image': 'ready', 'voice': 'decoder_required'})
        self.assertTrue(all(row['stored'] for row in rows))
        self.assertEqual(resolver._sources, {})
        self.assertEqual(resolver._total_bytes, len(PNG) + len(SILK))

    def test_lazy_missing_and_thumbnail_receipts_are_available_without_any_read(self):
        image = self.message()
        voice = replace(self.message(2, items=[self.item(kind=4, data=SILK)]), kind='voice')
        self.file(name=self.digest.hex() + '_0.png', directory='Thumb')
        with patch.object(QQMediaResolver, '_load', side_effect=AssertionError('missing source read')):
            resolver = self.resolver([image, voice], lazy=True)
            self.status(resolver, image, 'thumbnail_only')
            self.status(resolver, voice, 'missing_source')

    def test_new_query_and_lazy_options_are_validated_before_database_access(self):
        r = self.message()
        for options in ({'max_sql_operations': 999}, {'max_sql_operations': True},
                        {'max_sql_operations': 10000001}, {'lazy': 1}, {'lazy': 'yes'}):
            with self.subTest(options=options), patch.object(media, '_readonly',
                    side_effect=AssertionError('invalid config read')):
                with self.assertRaisesRegex(media.MediaError, '^invalid_media_limit$'):
                    self.resolver([r], **options)


    def test_lazy_success_then_mutation_revokes_link_without_changing_returned_bytes(self):
        r = self.message()
        path = self.file()
        resolver = self.resolver([r], lazy=True)
        first = resolver(r)
        self.assertIn(r.identity, resolver.links)
        path.write_bytes(b'x' * len(PNG))
        self.status(resolver, r, 'source_hash_mismatch')
        self.assertEqual(first.data, PNG)
        self.assertEqual(resolver._total_bytes, 2 * len(PNG))

    def test_lazy_read_time_mutation_is_charged_before_failure(self):
        r = self.message()
        path = self.file()
        resolver = self.resolver([r], lazy=True)
        original_open = Path.open
        class MutatingRead:
            def __init__(self, handle):
                self.handle = handle
            def __enter__(self):
                self.handle.__enter__()
                return self
            def __exit__(self, *args):
                return self.handle.__exit__(*args)
            def fileno(self):
                return self.handle.fileno()
            def read(self, limit):
                data = self.handle.read(limit)
                with original_open(path, 'ab') as writer:
                    writer.write(b'x')
                return data
        def opened(p, *args, **kwargs):
            handle = original_open(p, *args, **kwargs)
            return MutatingRead(handle) if p == path and args == ('rb',) else handle
        with patch.object(Path, 'open', new=opened):
            self.status(resolver, r, 'source_changed_during_read')
        self.assertEqual(resolver._total_bytes, len(PNG))
        self.assertEqual(resolver._sources, {})

    def test_lazy_real_size_limit_is_checked_at_read_not_only_metadata(self):
        first = self.message(items=[self.item(**{'45405': 1})])
        voice = replace(self.message(2, items=[self.item(kind=4, data=SILK)]), kind='voice')
        self.file()
        self.file(SILK, family='Ptt')
        resolver = self.resolver([first, voice], lazy=True, max_bytes=len(SILK))
        self.status(resolver, first, 'media_too_large_or_invalid')
        self.assertEqual(resolver(voice).data, SILK)
        self.assertEqual(resolver._total_bytes, len(SILK))

    def test_database_limit_remains_closed_before_sql_and_can_be_tested_without_huge_fixture(self):
        r = self.message()
        self.file()
        from contextlib import contextmanager
        readonly = media._readonly
        @contextmanager
        def tiny_database_budget(*args, **kwargs):
            with readonly(*args, **kwargs, max_database_bytes=1) as db:
                yield db
        with patch.object(media, '_readonly', new=tiny_database_budget):
            with self.assertRaisesRegex(media.MediaError, '^database_limit$'):
                self.resolver([r], lazy=True)
        self.assertFalse(list(self.root.glob('media-read-*')))


if __name__ == '__main__':
    unittest.main()
