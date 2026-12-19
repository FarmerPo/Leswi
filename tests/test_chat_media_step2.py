"""Second-step synthetic media hardening checks; no real accounts or credentials."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

from compression import zstd
from memorynet import chat_media as media
from tests.test_chat_media import JPEG, PNG, SILK, blob, ref


def tiny_png(value):
    def chunk(kind, data):
        body = kind + data
        return struct.pack('>I', len(data)) + body + struct.pack('>I', zlib.crc32(body))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(b'\x00' + bytes((value % 256, value // 256, 0))))
            + chunk(b'IEND', b''))


class StepTwoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='leswi-media-step2-synthetic-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def extract(self, refs, resolver, name='out', **kwargs):
        return media.extract_media(refs, resolver, self.root / name, scratch_root=self.root, **kwargs)

    def test_jpeg_trailer_plain_xor_and_v2_preserves_all_bytes(self):
        original = JPEG + b'\x00trailing data'
        self.assertEqual(media.decode_dat(original), (original, 'jpg'))
        self.assertEqual(media.decode_dat(bytes(v ^ 77 for v in original)), (original, 'jpg'))
        prefix, tail_len = original[:20], 10
        data = (b'\x07\x08V2\x08\x07' + struct.pack('<II', 20, tail_len) + b'\x00'
                + b'X' * 32 + original[20:-tail_len] + bytes(v ^ 77 for v in original[-tail_len:]))
        self.assertEqual(media.decode_dat(data, image_key=b'k' * 16, xor_key=77,
                                         aes_decrypt=lambda d, k: prefix + b'\x0c' * 12), (original, 'jpg'))
        with self.assertRaises(media.MediaError):
            media.decode_dat(JPEG[:-2] + b'trailer without an end marker')

    def test_wechat_image_keys_come_from_the_account_number_and_are_checked_on_real_pictures(self):
        from memorynet import chat_media_import
        number, wxid = 2_000_000_185, 'wxid_abc'
        key = hashlib.md5(f'{number}{wxid}'.encode()).hexdigest()[:16].encode()
        prefix, tail_len = JPEG[:20], 10
        picture = (b'\x07\x08V2\x08\x07' + struct.pack('<II', 20, tail_len) + b'\x00' + b'X' * 32
                   + JPEG[20:-tail_len] + bytes(v ^ (number & 0xff) for v in JPEG[-tail_len:]))
        account = self.root / 'xwechat_files' / (wxid + '_ea46')
        (account / 'msg' / 'attach' / 'peer' / 'Img').mkdir(parents=True)
        (account / 'msg' / 'attach' / 'peer' / 'Img' / 'a_t.dat').write_bytes(picture)
        kvcomm = self.root / 'appdata' / 'Tencent' / 'xwechat' / 'net' / 'kvcomm'
        kvcomm.mkdir(parents=True)
        for name in ('key_0_1_input.statistic', 'monitordata_123456_1', f'key_{number}_4065599755_1_input.statistic'):
            (kvcomm / name).write_bytes(b'')
        opens = lambda data, k: prefix + b'\x0c' * 12 if k == key else b'\x00' * 32  # a wrong key: bad padding
        with patch.object(media, '_ecb_decrypt', opens):
            self.assertEqual(chat_media_import._wechat_image_keys(account, self.root / 'appdata'),
                             {'image_key': key, 'xor_key': number & 0xff})
            # A damaged picture scanned first opens with no key; the next one still decides.
            (account / 'msg' / 'attach' / 'aa').mkdir()
            (account / 'msg' / 'attach' / 'aa' / 'broken.dat').write_bytes(picture[:40])
            self.assertEqual(chat_media_import._wechat_image_keys(account, self.root / 'appdata'),
                             {'image_key': key, 'xor_key': number & 0xff})
            (kvcomm / f'key_{number}_4065599755_1_input.statistic').unlink()
            self.assertEqual(chat_media_import._wechat_image_keys(account, self.root / 'appdata'), {})

    def test_jpeg_embedded_thumbnail_does_not_complete_truncated_main_image(self):
        # The APP segment is opaque: its thumbnail EOI cannot end the main JPEG.
        app = b'Exif\x00\x00' + JPEG
        embedded = b'\xff\xe1' + struct.pack('>H', len(app) + 2) + app
        complete = JPEG[:2] + embedded + JPEG[2:]
        truncated = complete[:-2]
        self.assertEqual(media.image_format(complete + b'legal trailer'), 'jpg')
        for value in (truncated, truncated + b'no main end',
                      b'\xff\xd8\xff\xe1\xff\xff' + JPEG,
                      b'\xff\xd8\xff\xe1\x00\x01\xff\xd9'):
            with self.subTest(value=value), self.assertRaises(media.MediaError):
                media.decode_dat(value)
        refs = [ref(i, kind='sticker') for i in range(1, 12)]
        rows = self.extract(refs, lambda r: media.MediaSource(
            data=truncated if r.timestamp == 11 else tiny_png(r.timestamp)))
        self.assertFalse(rows[0]['recent_sticker'])
        self.assertFalse(rows[0]['stored'])
        self.assertEqual([r['timestamp'] for r in rows if r['recent_sticker']], list(range(10, 0, -1)))

    def test_jpeg_marker_scan_handles_multiple_scans_and_stuffed_bytes(self):
        # The entropy fixture already includes FF00 and a restart marker.
        progressive = JPEG[:-2] + b'\xff\xda\x00\x08\x01\x01\x00\x01\x3f\x00\x04\xff\xd9'
        for value in (JPEG, progressive, JPEG + b'\xff\xd8arbitrary tail'):
            with self.subTest(value=value):
                self.assertEqual(media.decode_dat(value), (value, 'jpg'))
        with self.assertRaises(media.MediaError):
            media.decode_dat(JPEG[:-2] + b'\xff\x00\xd9')

    def test_wxgf_is_stored_but_not_marked_ready_or_recent(self):
        original = b'wxgf' + b'synthetic opaque container'
        item = ref(kind='sticker', content_md5=hashlib.md5(original).hexdigest())
        rows = self.extract([item], lambda r: media.MediaSource(data=original))
        self.assertEqual(rows[0]['status'], 'stored_unsupported_format')
        self.assertTrue(rows[0]['stored'])
        self.assertFalse(rows[0]['recent_sticker'])
        self.assertEqual(rows[0]['format'], 'wxgf')
        self.assertEqual((self.root / 'out' / rows[0]['original_file']).read_bytes(), original)
        self.assertEqual(media.decode_dat(bytes(v ^ 91 for v in original)), (original, 'wxgf'))

    def test_wxgf_wrong_hash_never_written(self):
        rows = self.extract([ref(content_md5='a' * 32)], lambda r: media.MediaSource(data=b'wxgf synthetic'))
        self.assertEqual(rows[0]['status'], 'source_hash_mismatch')
        self.assertFalse(rows[0]['stored'])
        self.assertEqual(list((self.root / 'out').iterdir()), [])

    def test_recent_ten_backfills_missing_corrupt_and_unsupported(self):
        refs = [ref(i, kind='sticker') for i in range(1, 16)]
        def resolve(r):
            if r.timestamp == 15:
                return None
            if r.timestamp == 14:
                return media.MediaSource(data=b'wxgf opaque')
            if r.timestamp == 13:
                return media.MediaSource(data=b'invalid')
            return media.MediaSource(data=tiny_png(r.timestamp))
        rows = self.extract(refs, resolve)
        self.assertEqual([r['timestamp'] for r in rows if r['recent_sticker']], list(range(12, 2, -1)))
        self.assertEqual([r['status'] for r in rows[:3]],
                         ['missing_source', 'stored_unsupported_format', 'unsupported_or_corrupt_image'])
        self.assertEqual({r['sender_id'] for r in rows if r['recent_sticker']}, {'self', 'peer'})

    def test_hashless_qq_duplicates_dedupe_by_original_bytes(self):
        refs = [ref(i, kind='sticker') for i in range(15)]
        rows = self.extract(refs, lambda r: media.MediaSource(data=PNG))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['timestamp'], 14)
        self.assertTrue(rows[0]['recent_sticker'])

    def test_newest_missing_copy_does_not_hide_older_usable_duplicate(self):
        digest = hashlib.md5(PNG).hexdigest()
        rows = self.extract([ref(2, kind='sticker', content_md5=digest), ref(1, kind='sticker', content_md5=digest)],
                            lambda r: None if r.timestamp == 2 else media.MediaSource(data=PNG))
        self.assertEqual([r['timestamp'] for r in rows if r['recent_sticker']], [1])

    def test_persiststore_candidates_are_joined_by_bytes_not_names(self):
        store = self.root / 'PersistStore'
        store.mkdir()
        sources = []
        for i in range(160):
            path = store / f'unrelated-name-{159-i}'
            path.write_bytes(tiny_png(i))
            sources.append(media.MediaSource(path=path))
        resolve = media.HashMediaResolver(sources, allowed_roots=[store])
        refs = [ref(i, platform='wechat', kind='sticker', content_md5=hashlib.md5(tiny_png(i)).hexdigest())
                for i in range(160)]
        rows = self.extract(refs, resolve, allowed_roots=[store])
        self.assertEqual([r['timestamp'] for r in rows], list(range(159, 149, -1)))
        self.assertTrue(all(r['stored'] and r['recent_sticker'] and r['status'] == 'ready' for r in rows))
        missing = ref(content_md5='a' * 32)
        self.assertIsNone(resolve(missing))
        self.assertEqual((store / 'unrelated-name-0').read_bytes(), tiny_png(159))

    def test_candidate_source_count_and_total_budget(self):
        for kwargs, code in (({'max_sources': 1}, 'too_many_media_sources'),
                             ({'max_total_bytes': len(PNG)}, 'source_budget_exceeded')):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(media.MediaError, code):
                media.HashMediaResolver([media.MediaSource(data=PNG)] * 2, **kwargs)

    def test_stale_hash_candidates_are_isolated_and_ten_valid_stickers_backfill(self):
        missing, denied = self.root / 'missing.png', self.root / 'denied.png'
        denied.write_bytes(PNG)
        sources = [media.MediaSource(path=missing), media.MediaSource(path=denied),
                   media.MediaSource(data=b'corrupt')]
        sources.extend(media.MediaSource(data=tiny_png(i)) for i in range(1, 11))
        real_open = Path.open
        def opened(path, *args, **kwargs):
            if path == denied:
                raise PermissionError('synthetic private path')
            return real_open(path, *args, **kwargs)
        with patch.object(Path, 'open', new=opened):
            resolver = media.HashMediaResolver(sources, allowed_roots=[self.root])
        self.assertEqual(resolver.issues, [
            {'source_index': 0, 'status': 'source_read_failed'},
            {'source_index': 1, 'status': 'source_read_failed'},
            {'source_index': 2, 'status': 'unsupported_or_corrupt_image'}])
        self.assertNotIn('private path', repr(resolver.issues))
        refs = [ref(i, kind='sticker', content_md5=hashlib.md5(tiny_png(i)).hexdigest())
                for i in range(1, 11)]
        rows = self.extract(refs, resolver)
        self.assertEqual([r['timestamp'] for r in rows if r['recent_sticker']], list(range(10, 0, -1)))

    def test_stale_candidate_isolation_keeps_boundary_and_cumulative_budget_fatal(self):
        source = self.root / 'source.png'
        source.write_bytes(PNG)
        missing = media.MediaSource(path=self.root / 'missing.png')
        with self.assertRaisesRegex(media.MediaError, '^source_outside_allowed_roots$'):
            media.HashMediaResolver([missing, media.MediaSource(path=source), media.MediaSource(data=PNG)])
        with patch.object(media, '_opened_path', return_value=self.root.parent / 'outside.png'):
            with self.assertRaisesRegex(media.MediaError, '^source_outside_allowed_roots$'):
                media.HashMediaResolver([media.MediaSource(path=source)], allowed_roots=[self.root])
        with self.assertRaisesRegex(media.MediaError, '^source_budget_exceeded$'):
            media.HashMediaResolver([missing, media.MediaSource(data=PNG), missing,
                                     media.MediaSource(data=PNG)], allowed_roots=[self.root],
                                    max_total_bytes=len(PNG))

    def test_missing_outside_candidates_abort_without_later_existing_path(self):
        allowed = self.root / 'allowed'
        allowed.mkdir()
        cases = (
            (self.root / 'missing.png', [allowed]),
            (self.root / 'missing-parent' / 'missing.png', [allowed]),
            (allowed / '..' / 'missing.png', [allowed]),
            (allowed / 'missing.png', []),
        )
        for path, roots in cases:
            with self.subTest(path=path, roots=roots):
                self.assertFalse(path.exists())
                # No later path can mask a swallowed boundary error.
                with patch.object(Path, 'open', side_effect=AssertionError('must reject before open')):
                    with self.assertRaisesRegex(media.MediaError, '^source_outside_allowed_roots$'):
                        media.HashMediaResolver([media.MediaSource(path=path), media.MediaSource(data=PNG)],
                                                allowed_roots=roots)

    def test_unresolved_candidate_boundary_is_not_isolated_as_read_failure(self):
        candidate = self.root / 'missing.png'
        real_resolve = Path.resolve
        def resolve(path, strict=False):
            if path == candidate and strict is not True:
                raise PermissionError('synthetic unresolved boundary')
            return real_resolve(path, strict=strict)
        with patch.object(Path, 'resolve', new=resolve):
            with self.assertRaisesRegex(media.MediaError, '^source_path_unresolved$'):
                media.HashMediaResolver([media.MediaSource(path=candidate), media.MediaSource(data=PNG)],
                                        allowed_roots=[self.root])

    @unittest.skipUnless(os.name == 'nt', 'Windows path resolver regression')
    def test_windows_boundary_resolution_does_not_swallow_access_denied(self):
        import ntpath
        parent = self.root / 'denied-parent'
        candidate = parent / 'candidate.png'
        real_final = ntpath._getfinalpathname
        real_link = ntpath._nt_readlink
        real_find = ntpath._findfirstfile
        for missing_leaf in (False, True):
            with self.subTest(missing_leaf=missing_leaf):
                visited = []
                def blocked(path):
                    value = ntpath.normcase(ntpath.normpath(os.fspath(path)))
                    if value == ntpath.normcase(str(candidate)) and missing_leaf:
                        error = FileNotFoundError(2, 'synthetic missing leaf')
                        error.winerror = 2
                        raise error
                    if value in {ntpath.normcase(str(candidate)), ntpath.normcase(str(parent))}:
                        error = PermissionError(13, 'synthetic Windows access denied')
                        error.winerror = 5
                        raise error
                def final_path(path):
                    visited.append(ntpath.normcase(os.fspath(path)))
                    blocked(path)
                    return real_final(path)
                def read_link(path):
                    blocked(path)
                    return real_link(path)
                def find_file(path):
                    blocked(path)
                    return real_find(path)
                # Keep real Path.resolve/ntpath.realpath, including their fallback.
                with patch.object(ntpath, '_getfinalpathname', side_effect=final_path), \
                     patch.object(ntpath, '_nt_readlink', side_effect=read_link), \
                     patch.object(ntpath, '_findfirstfile', side_effect=find_file):
                    # Reproduce partial resolution: permissive mode hides winerror 5.
                    self.assertEqual(candidate.resolve(strict=False), candidate)
                    if missing_leaf:
                        self.assertIn(ntpath.normcase(str(parent)), visited)
                    with patch.object(Path, 'open', side_effect=AssertionError('boundary must fail before open')):
                        with self.assertRaisesRegex(media.MediaError, '^source_path_unresolved$'):
                            media.HashMediaResolver(
                                [media.MediaSource(path=candidate), media.MediaSource(data=PNG)],
                                allowed_roots=[self.root])

    def test_cross_message_source_binding_is_rejected(self):
        rows = self.extract([ref(1)], lambda r: media.MediaSource(data=PNG, message_identity=ref(2).identity))
        self.assertEqual(rows[0]['status'], 'source_message_mismatch')
        self.assertEqual(list((self.root / 'out').iterdir()), [])

    def test_explicit_private_root_required_and_outside_target_rejected(self):
        with self.assertRaisesRegex(media.MediaError, 'private_scratch_required'):
            media.extract_media([], lambda r: None, self.root / 'out')
        nested = self.root / 'nested'
        nested.mkdir()
        with self.assertRaisesRegex(media.MediaError, 'output_outside_private_scratch'):
            media.extract_media([], lambda r: None, nested / 'out', scratch_root=self.root)
        self.assertFalse((nested / 'out').exists())

    def test_actual_opened_handle_must_remain_inside_roots(self):
        source = self.root / 'source.png'
        source.write_bytes(PNG)
        with patch.object(media, '_opened_path', return_value=self.root.parent / 'outside.png'):
            rows = self.extract([ref()], lambda r: media.MediaSource(path=source), allowed_roots=[self.root])
        self.assertEqual(rows[0]['status'], 'source_outside_allowed_roots')
        self.assertFalse(rows[0]['stored'])

    def test_output_budget_caps_cumulative_disk_bytes(self):
        rows = self.extract([ref(2), ref(1)], lambda r: media.MediaSource(data=tiny_png(r.timestamp)),
                            max_total_bytes=len(tiny_png(2)))
        self.assertEqual([r['status'] for r in rows], ['ready', 'output_budget_exceeded'])
        self.assertEqual(sum(p.stat().st_size for p in (self.root / 'out').iterdir()), len(tiny_png(2)))

    def test_reference_and_single_source_limits(self):
        with self.assertRaisesRegex(media.MediaError, 'too_many_media_refs'):
            self.extract([ref(1), ref(2)], lambda r: None, max_refs=1)
        self.assertFalse((self.root / 'out').exists())
        rows = self.extract([ref()], lambda r: media.MediaSource(data=PNG), max_bytes=len(PNG) - 1)
        self.assertEqual(rows[0]['status'], 'media_too_large_or_invalid')

    def test_failed_atomic_commit_leaves_no_partial_output(self):
        with patch.object(media.os, 'link', side_effect=OSError('private path')):
            rows = self.extract([ref()], lambda r: media.MediaSource(data=PNG))
        self.assertEqual(rows[0]['status'], 'source_read_or_resolve_failed')
        self.assertEqual(list((self.root / 'out').iterdir()), [])
        self.assertNotIn('private path', repr(rows))

    def test_write_failure_and_interrupt_close_before_removing_partial(self):
        factory, real_unlink = media.tempfile.NamedTemporaryFile, Path.unlink
        for error in (OSError('synthetic write failure'), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__):
                handles, unlinks = [], []
                class FailingWriter:
                    def __init__(self, handle):
                        self.handle, self.name = handle, handle.name
                    def __enter__(self):
                        return self
                    def __exit__(self, *args):
                        return self.handle.__exit__(*args)
                    def write(self, data):
                        self.handle.write(data[:8])
                        self.handle.flush()
                        raise error
                def temporary(**kwargs):
                    handle = factory(**kwargs)
                    handles.append(handle)
                    return FailingWriter(handle)
                def unlink(path, *args, **kwargs):
                    if path.name.startswith('.part-'):
                        self.assertTrue(handles[-1].closed, 'Windows forbids unlinking the open media file')
                        unlinks.append(path)
                    return real_unlink(path, *args, **kwargs)
                budget = [1000]
                with patch.object(media.tempfile, 'NamedTemporaryFile', side_effect=temporary), \
                     patch.object(Path, 'unlink', new=unlink):
                    with self.assertRaises(type(error)) as caught:
                        media._store(self.root, PNG, 'png', budget)
                self.assertIs(caught.exception, error)
                self.assertTrue(handles[0].closed)
                self.assertEqual(len(unlinks), 1)
                self.assertEqual(list(self.root.iterdir()), [])
                self.assertEqual(budget, [1000])

    def test_partial_cleanup_error_does_not_replace_original_commit_error(self):
        error = OSError('synthetic commit failure')
        with patch.object(media.os, 'link', side_effect=error), \
             patch.object(Path, 'unlink', side_effect=PermissionError('synthetic cleanup failure')):
            with self.assertRaises(OSError) as caught:
                media._store(self.root, PNG, 'png', [1000])
        self.assertIs(caught.exception, error)
        self.assertEqual(len(list(self.root.glob('.part-*'))), 1)

    def test_racing_commit_does_not_overwrite_existing_target(self):
        target = self.root / (hashlib.sha256(PNG).hexdigest() + '.png')
        real_link = media.os.link
        def race(partial, output):
            target.write_bytes(b'existing target')
            real_link(partial, output)
        with patch.object(media.os, 'link', side_effect=race):
            with self.assertRaises(FileExistsError):
                media._store(self.root, PNG, 'png', [1000])
        self.assertEqual(target.read_bytes(), b'existing target')
        self.assertEqual(list(self.root.iterdir()), [target])

    def test_reused_content_is_not_read_with_unbounded_read_bytes(self):
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('unbounded read')):
            rows = self.extract([ref(2), ref(1)], lambda r: media.MediaSource(data=PNG))
        self.assertTrue(all(r['status'] == 'ready' for r in rows))
        self.assertEqual(len(list((self.root / 'out').iterdir())), 1)

    def test_bad_silk_packet_never_reaches_injected_decoder(self):
        called = []
        with self.assertRaisesRegex(media.MediaError, 'invalid_silk_packets'):
            media.silk_to_wav(SILK + b'\x04\x00x', lambda d, r: called.append(True))
        self.assertEqual(called, [])
        with self.assertRaisesRegex(media.MediaError, 'invalid_pcm'):
            media.silk_to_wav(SILK, lambda d, r: b'\x00\x00' * 4, max_pcm_bytes=6)

    def test_silk_without_decoder_is_explicitly_stored(self):
        rows = self.extract([ref(kind='voice')], lambda r: media.MediaSource(data=SILK))
        self.assertEqual(rows[0]['status'], 'decoder_required')
        self.assertTrue(rows[0]['stored'])
        self.assertEqual((self.root / 'out' / rows[0]['original_file']).read_bytes(), SILK)

    def sdk(self):
        exe = self.root / 'decoder.exe'
        exe.write_bytes(b'synthetic never executed')
        return media.SdkSilkDecoder(exe, self.root)

    def test_sdk_upstream_returned_diagnostic_is_failure_and_cleaned(self):
        decoder = self.sdk()
        def run(args, **kw):
            kw['stdout'].write(b'SKP_Silk_SDK_Decode returned -12\n')
            (kw['cwd'] / 'output.pcm').write_bytes(b'\x00\x00')
            return 0
        with patch.object(media, '_run_sdk', side_effect=run):
            with self.assertRaisesRegex(media.MediaError, '^voice_decode_failed$'):
                decoder(SILK, 24000)
        self.assertEqual([p.name for p in self.root.iterdir()], ['decoder.exe'])

    def test_sdk_success_timeout_and_interrupt_all_clean_private_work(self):
        decoder = self.sdk()
        def run(args, **kw):
            (kw['cwd'] / 'output.pcm').write_bytes(b'\x00\x00')
            return 0
        with patch.object(media, '_run_sdk', side_effect=run):
            self.assertEqual(decoder(SILK, 24000), b'\x00\x00')
        for error in (subprocess.TimeoutExpired('private', 1), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__), patch.object(media, '_run_sdk', side_effect=error):
                with self.assertRaises((media.MediaError, KeyboardInterrupt)):
                    decoder(SILK, 24000)
            self.assertEqual([p.name for p in self.root.iterdir()], ['decoder.exe'])

    def test_watchdog_kills_running_process_at_pcm_or_log_limit(self):
        class Process:
            returncode = None
            killed = False
            waited = False
            def poll(self):
                return self.returncode
            def kill(self):
                self.killed = True
                self.returncode = 1
            def wait(self):
                self.waited = True
                return self.returncode
            def close(self):
                self.closed = True
        for name in ('output.pcm', 'decoder.log'):
            with self.subTest(name=name):
                work = self.root / name.replace('.', '-')
                work.mkdir()
                (work / name).write_bytes(b'x' * 11)
                process = Process()
                with patch.object(media, 'CodecProcess', return_value=process):
                    with self.assertRaisesRegex(media.MediaError, 'voice_decoder_limit'):
                        media._run_sdk(['not-executed'], cwd=work, stdout=None, stderr=None, shell=False,
                                       timeout=2, creationflags=0, max_pcm_bytes=10, max_log_bytes=10)
                self.assertTrue(process.killed)
                self.assertTrue(process.waited)
                self.assertTrue(process.closed)

    def test_watchdog_with_real_python_child_stops_growth(self):
        work = self.root / 'watchdog'
        work.mkdir()
        program = ("import time; f=open('output.pcm','wb',buffering=0); "
                   "f.write(b'x'*131072); time.sleep(10)")
        with (work / 'decoder.log').open('wb') as log:
            with self.assertRaisesRegex(media.MediaError, 'voice_decoder_limit'):
                media._run_sdk([sys.executable, '-B', '-c', program], cwd=work, stdout=log, stderr=log,
                               shell=False, timeout=5, creationflags=0, max_pcm_bytes=65536,
                               max_log_bytes=65536)
        # Watchdog termination is proven; a strict filesystem quota is NOT claimed.
        self.assertEqual((work / 'output.pcm').stat().st_size, 131072)

    def qq_db(self, values):
        path = self.root / 'qq.db'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE c2c_msg_table ("40001","40003","40020","40021","40050","40800")')
            for ident, data in values:
                db.execute('INSERT INTO c2c_msg_table VALUES (?,?,?,?,?,?)',
                           (ident, ident, 'sender', 'peer', 100, data))
        return path

    def test_bad_qq_record_is_isolated_and_receipt_is_not_lost(self):
        path = self.qq_db([(1, blob({45002: 2})), (2, b'\x80'), (3, blob({45002: 4}))])
        before = path.read_bytes()
        rows = media.qq_media_refs(path, 'account', ['peer'], allowed_roots=[self.root], scratch_root=self.root)
        self.assertEqual([r.message_id for r in rows], ['1', '3'])
        self.assertEqual(rows.issues[0]['message_id'], '2')
        self.assertEqual(rows.issues[0]['status'], 'invalid_qq_media_record')
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['qq.db'])

    def test_large_qq_blob_and_scan_count_are_bounded(self):
        path = self.qq_db([(1, b'x' * 100), (2, blob({45002: 2}))])
        rows = media.qq_media_refs(path, 'account', ['peer'], allowed_roots=[self.root], scratch_root=self.root,
                                   max_metadata_bytes=50)
        self.assertEqual([r.message_id for r in rows], ['2'])
        self.assertEqual(rows.issues[0]['message_id'], '1')
        with self.assertRaisesRegex(media.MediaError, 'too_many_media_records'):
            media.qq_media_refs(path, 'account', ['peer'], allowed_roots=[self.root], scratch_root=self.root,
                                max_records=1)
        self.assertEqual([p.name for p in self.root.iterdir()], ['qq.db'])

    def wx_db(self, values):
        path = self.root / 'message.db'
        table = media.chat_direct._table('peer')
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE Name2Id (user_name)')
            db.execute('INSERT INTO Name2Id VALUES (?)', ('sender',))
            db.execute(f'CREATE TABLE "{table}" (local_id,server_id,local_type,real_sender_id,create_time,sort_seq,'
                       'message_content,WCDB_CT_message_content)')
            for ident, sender, content, compressed in values:
                db.execute(f'INSERT INTO "{table}" VALUES (?,?,?,?,?,?,?,?)',
                           (ident, f'server-{ident}', 47, sender, 100, ident, content, compressed))
        return path

    def test_bad_wechat_sender_and_xml_isolated_namespaces_supported(self):
        digest = hashlib.md5(PNG).hexdigest()
        good = f'<n:emoji xmlns:n="urn:synthetic" md5="{digest}"/>'
        path = self.wx_db([(1, 1, good, 0), (2, 99, good, 0), (3, 1, '<msg>', 0), (4, 1, good, 0)])
        rows = media.wechat_media_refs(path, 'account', ['peer'], allowed_roots=[self.root], scratch_root=self.root)
        self.assertEqual([r.message_id for r in rows], ['1', '4'])
        self.assertEqual([r.content_md5 for r in rows], [digest, digest])
        self.assertEqual([r['message_id'] for r in rows.issues], ['2', '3'])
        self.assertEqual([p.name for p in self.root.iterdir()], ['message.db'])

    def test_wechat_voice_without_usable_body_keeps_server_identity(self):
        path = self.wx_db([(1, 1, None, 0), (2, 1, b'not zstd', 4),
                           (3, 1, 'x' * 200, 0), (4, 1, None, 0), (5, 1, '<emoji/>', 0)])
        table = media.chat_direct._table('peer')
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(f'UPDATE "{table}" SET local_type=? WHERE local_id<=3', (34 | (1 << 32),))
        before = path.read_bytes()
        with patch.object(media, '_metadata_text', wraps=media._metadata_text) as parse:
            rows = media.wechat_media_refs(path, 'account', ['peer'], allowed_roots=[self.root],
                                           scratch_root=self.root, max_metadata_bytes=128)
        self.assertEqual([r.message_id for r in rows], ['1', '2', '3', '5'])
        self.assertEqual([r.kind for r in rows], ['voice', 'voice', 'voice', 'sticker'])
        self.assertEqual([r.server_id for r in rows[:3]], ['server-1', 'server-2', 'server-3'])
        self.assertTrue(all(not r.content_md5 for r in rows[:3]))
        self.assertEqual(parse.call_count, 2)  # Only the two stickers need XML metadata.
        self.assertEqual([r['message_id'] for r in rows.issues], ['4'])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual([p.name for p in self.root.iterdir()], ['message.db'])

    def test_zstd_metadata_expansion_limit_and_entity_rejection(self):
        large = zstd.compress(b'x' * 10000)
        path = self.wx_db([(1, 1, large, 4), (2, 1, '<emoji/>', 0)])
        rows = media.wechat_media_refs(path, 'account', ['peer'], allowed_roots=[self.root], scratch_root=self.root,
                                       max_metadata_bytes=100)
        self.assertEqual([r.message_id for r in rows], ['2'])
        self.assertEqual(rows.issues[0]['message_id'], '1')
        with self.assertRaisesRegex(media.MediaError, 'invalid_media_xml'):
            media._xml_md5('<!DOCTYPE a [<!ENTITY s "secret">]><emoji/>', 47)

    def test_plaintext_scanner_rejects_live_wal_and_foreign_sources(self):
        path = self.qq_db([(1, blob({45002: 2}))])
        with self.assertRaisesRegex(media.MediaError, 'source_outside_allowed_roots'):
            media.qq_media_refs(path, 'account', ['peer'], scratch_root=self.root)
        Path(str(path) + '-wal').write_bytes(b'not checkpointed')
        with self.assertRaisesRegex(media.MediaError, 'plaintext_snapshot_requires_checkpoint'):
            media.qq_media_refs(path, 'account', ['peer'], allowed_roots=[self.root], scratch_root=self.root)

    def test_database_failure_and_interrupt_remove_partial_plaintext(self):
        source = self.root / 'encrypted.db'
        source.write_bytes(b'synthetic')
        for error in (ValueError('private information'), KeyboardInterrupt()):
            def fail(snapshot, partial, key):
                partial.write_bytes(b'partial plaintext')
                raise error
            with self.subTest(error=type(error).__name__), \
                 patch.object(media.chat_qq, 'first_page', return_value=b'page'), \
                 patch.object(media.chat_qq, 'key_fits', return_value=True), \
                 patch.object(media.chat_qq, 'decrypt', side_effect=fail):
                with self.assertRaises((media.MediaError, KeyboardInterrupt)):
                    media.decrypt_database('qq', source, self.root / 'result.db', b'fake',
                                           allowed_roots=[self.root], scratch_root=self.root)
            self.assertEqual([p.name for p in self.root.iterdir()], ['encrypted.db'])

    def test_database_input_wal_and_advertised_output_limits(self):
        source = self.root / 'encrypted.db'
        source.write_bytes(b'synthetic' * 10)
        with patch.object(media.chat_qq, 'decrypt') as called:
            with self.assertRaisesRegex(media.MediaError, 'database_limit'):
                media.decrypt_database('qq', source, self.root / 'result.db', b'fake',
                                       allowed_roots=[self.root], scratch_root=self.root, max_database_bytes=10)
            called.assert_not_called()
        wal = Path(str(source) + '-wal')
        wal.write_bytes(b'x' * 50)
        with self.assertRaisesRegex(media.MediaError, 'database_limit'):
            media.decrypt_database('qq', source, self.root / 'result.db', b'fake',
                                   allowed_roots=[self.root], scratch_root=self.root, max_wal_bytes=10)
        wal.unlink()
        with patch.object(media.chat_direct, '_wal_frames', return_value=({}, 1000000)):
            with self.assertRaisesRegex(media.MediaError, 'database_limit'):
                media.decrypt_database('qq', source, self.root / 'result.db', b'fake',
                                       allowed_roots=[self.root], scratch_root=self.root)
        self.assertEqual([p.name for p in self.root.iterdir()], ['encrypted.db'])

    def test_database_target_must_be_fresh_and_inside_scratch(self):
        source = self.root / 'encrypted.db'
        source.write_bytes(b'synthetic')
        for target, code in ((source, 'fresh_database_target_required'),
                             (self.root / 'nested' / 'result.db', 'output_outside_private_scratch')):
            with self.subTest(code=code), self.assertRaisesRegex(media.MediaError, code):
                media.decrypt_database('wechat', source, target, b'fake',
                                       allowed_roots=[self.root], scratch_root=self.root)
        self.assertEqual(source.read_bytes(), b'synthetic')

    @unittest.skipUnless(sys.platform == 'win32', 'Windows CNG synthetic encrypted fixtures')
    def test_real_sqlcipher_page_checks_snapshot_commit_and_failure_cleanup(self):
        from tests import test_chat_direct as wx, test_chat_qq as qq
        for platform, fixture, key in (('wechat', wx, wx.KEY), ('qq', qq, qq.PASS)):
            with self.subTest(platform=platform):
                work = self.root / platform
                work.mkdir()
                original, encrypted, output = work / 'original.db', work / 'encrypted.db', work / 'result.db'
                db = fixture._reserved(original)
                db.execute('CREATE TABLE sample (value)')
                db.execute('INSERT INTO sample VALUES (?)', ('合成数据',))
                db.commit()
                db.close()
                fixture._encrypt_file(original, encrypted, b's' * 16)
                before = encrypted.read_bytes()
                media.decrypt_database(platform, encrypted, output, key, allowed_roots=[work], scratch_root=work)
                with closing(sqlite3.connect(output)) as read:
                    self.assertEqual(read.execute('SELECT value FROM sample').fetchone()[0], '合成数据')
                self.assertEqual(encrypted.read_bytes(), before)
                output.unlink()
                corrupt = bytearray(before)
                corrupt[-100] ^= 1
                encrypted.write_bytes(corrupt)
                with self.assertRaisesRegex(media.MediaError, 'database_decrypt_failed'):
                    media.decrypt_database(platform, encrypted, output, key, allowed_roots=[work], scratch_root=work)
                self.assertFalse(output.exists())
                self.assertEqual(sorted(p.name for p in work.iterdir()), ['encrypted.db', 'original.db'])

    @unittest.skipUnless(sys.platform == 'win32', 'Windows CNG synthetic WAL fixtures')
    def test_actual_committed_wal_is_copied_and_decrypted_for_both_platforms(self):
        from tests import test_chat_direct as wx, test_chat_qq as qq
        for platform, fixture, key in (('wechat', wx, wx.KEY), ('qq', qq, qq.PASS)):
            with self.subTest(platform=platform):
                work = self.root / platform
                work.mkdir()
                original, encrypted, output = work / 'original.db', work / 'encrypted.db', work / 'result.db'
                with closing(fixture._reserved(original)) as db:
                    db.execute('PRAGMA journal_mode=WAL')
                    db.execute('PRAGMA wal_autocheckpoint=0')
                    db.execute('CREATE TABLE sample (value)')
                    db.execute('INSERT INTO sample VALUES (?)', ('磁盘中的合成文字',))
                    db.commit()
                    db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                    db.execute('INSERT INTO sample VALUES (?)', ('日志中的合成文字',))
                    db.commit()
                    fixture._encrypt_file(original, encrypted, b's' * 16)
                    source_files = [encrypted, Path(str(encrypted) + '-wal'), Path(str(encrypted) + '-shm')]
                    before = {p: p.read_bytes() for p in source_files}
                    media.decrypt_database(platform, encrypted, output, key,
                                           allowed_roots=[work], scratch_root=work)
                    with closing(sqlite3.connect(output)) as read:
                        self.assertEqual(read.execute('SELECT value FROM sample').fetchall(),
                                         [('磁盘中的合成文字',), ('日志中的合成文字',)])
                    self.assertEqual({p: p.read_bytes() for p in source_files}, before)
                    self.assertFalse(any(p.name.startswith('media-db-') for p in work.iterdir()))

    def test_database_changed_sidecar_aborts_instead_of_mixing_snapshots(self):
        source = self.root / 'encrypted.db'
        source.write_bytes(b'synthetic')
        real_copy = media._copy_bounded
        def changed(path, target, roots, limit):
            stamp = real_copy(path, target, roots, limit)
            if str(path).endswith('-shm'):
                source.write_bytes(b'changed synthetic')
            return stamp
        Path(str(source) + '-shm').write_bytes(b'index')
        with patch.object(media, '_copy_bounded', side_effect=changed):
            with self.assertRaisesRegex(media.MediaError, 'database_changed_during_copy'):
                media.decrypt_database('qq', source, self.root / 'result.db', b'fake',
                                       allowed_roots=[self.root], scratch_root=self.root)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['encrypted.db', 'encrypted.db-shm'])

    @unittest.skipUnless(sys.platform == 'win32', 'Windows junction boundary')
    def test_real_junction_cannot_escape_input_or_private_scratch(self):
        with tempfile.TemporaryDirectory(prefix='leswi-media-outside-synthetic-') as outside_name:
            outside = Path(outside_name)
            (outside / 'sample.png').write_bytes(PNG)
            alias = self.root / 'escape'
            result = subprocess.run(['cmd.exe', '/c', 'mklink', '/J', str(alias), str(outside)],
                                    capture_output=True, shell=False)
            if result.returncode:
                self.skipTest('junction creation not available')
            try:
                rows = self.extract([ref()], lambda r: media.MediaSource(path=alias / 'sample.png'),
                                    allowed_roots=[self.root])
                self.assertEqual(rows[0]['status'], 'source_outside_allowed_roots')
                with self.assertRaisesRegex(media.MediaError, 'private_scratch_required'):
                    media.extract_media([], lambda r: None, alias / 'out', scratch_root=alias)
                self.assertFalse((outside / 'out').exists())
                self.assertEqual((outside / 'sample.png').read_bytes(), PNG)
            finally:
                alias.rmdir()

    def test_unsupported_schema_and_corrupt_database_have_stable_codes(self):
        path = self.root / 'unsupported.db'
        with closing(sqlite3.connect(path)) as db:
            db.execute('CREATE TABLE unrelated (value)')
            db.commit()
        with self.assertRaisesRegex(media.MediaError, 'unsupported_wechat_media_schema'):
            media.wechat_media_refs(path, 'account', ['peer'],
                                    allowed_roots=[self.root], scratch_root=self.root)
        path.write_bytes(b'not a sqlite database')
        with self.assertRaisesRegex(media.MediaError, '^database_read_failed$'):
            media.wechat_media_refs(path, 'account', ['peer'],
                                    allowed_roots=[self.root], scratch_root=self.root)
        self.assertEqual([p.name for p in self.root.iterdir()], ['unsupported.db'])

    def test_corrupt_silk_original_is_preserved_without_claiming_decode_success(self):
        bad = SILK + b'\x04\x00x'
        called = []
        rows = self.extract([ref(kind='voice')], lambda r: media.MediaSource(data=bad),
                            decoder=lambda d, r: called.append(True))
        self.assertEqual(rows[0]['status'], 'invalid_silk_packets')
        self.assertTrue(rows[0]['stored'])
        self.assertEqual((self.root / 'out' / rows[0]['original_file']).read_bytes(), bad)
        self.assertFalse(rows[0]['wav_file'])
        self.assertEqual(called, [])

    def test_oversized_single_qq_element_list_does_not_abort_other_records(self):
        path = self.qq_db([(1, blob(*([{45002: 2}] * 4097))), (2, blob({45002: 4}))])
        rows = media.qq_media_refs(path, 'account', ['peer'],
                                  allowed_roots=[self.root], scratch_root=self.root)
        self.assertEqual([r.message_id for r in rows], ['2'])
        self.assertEqual(rows.issues[0]['message_id'], '1')


if __name__ == '__main__':
    unittest.main()
