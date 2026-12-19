"""Synthetic-only full-pixel decoding and real OS job checks, no account access."""
import base64
import ctypes
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from memorynet import chat_media as media, media_image as images, media_process, media_image_format as framing
from tests.test_chat_media import JPEG, VALID_JPEG, PNG, ref
from tests.test_chat_media_step2 import tiny_png

GIF = base64.b64decode('R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAICRAEAOw==')
# One global palette, two independent 1x1 LZW frames; both are synthetic.
ANIMATED = GIF[:-1] + GIF[19:-1] + b';'
# Synthetic 1x1 static WebP; native WIC pixel decoding is exercised, not mocked.
WEBP = base64.b64decode('UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA')
# Four literal pixels: 3-bit clear/0/1/2, then 4-bit 3/end (dictionary grows).
GIF_GROW = (b'GIF89a' + struct.pack('<HHBBB', 4, 1, 0x81, 0, 0)
            + bytes(range(12)) + b',' + struct.pack('<HHHHB', 0, 0, 4, 1, 0)
            + b'\x02\x03\x44\x34\x05\x00;')


@unittest.skipUnless(os.name == 'nt', 'Windows WIC and job objects')
class ImageChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='leswi-image-synthetic-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def validate(self, data):
        images.validate_image(data, scratch_root=self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_real_wic_decodes_png_jpeg_gif_and_animation(self):
        for data in (PNG, tiny_png(4), VALID_JPEG, VALID_JPEG + b'legal trailing data', GIF, ANIMATED, GIF_GROW, WEBP):
            with self.subTest(signature=data[:12]):
                self.validate(data)

    def test_marker_framed_but_undecodable_jpeg_is_rejected(self):
        self.assertEqual(media.image_format(JPEG), 'jpg')
        with self.assertRaisesRegex(images.ImageError, '^image_decode_failed$'):
            self.validate(JPEG)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_png_payload_corruption_and_truncated_animation_rejected(self):
        # Keep plausible signatures/trailers; require strict compressed streams
        # in addition to the OS decoder, which may recover pixels permissively.
        value = bytearray(tiny_png(4))
        start = value.index(b'IDAT') + 4
        value[start:start + 4] = b'\x00\x00\x00\x00'
        bad_gif = GIF[:-1] + GIF[19:29] + b'\x08\xffbroken;'  # Bad second frame.
        for data in (bytes(value), bad_gif):
            with self.subTest(signature=data[:10]), self.assertRaises(images.ImageError):
                self.validate(data)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_all_frames_and_cumulative_pixels_checked(self):
        path = self.root / 'animated.gif'
        path.write_bytes(ANIMATED)
        images._decode_pixels(path, max_frames=2, max_total_pixels=2)
        for limits in ({'max_frames': 1}, {'max_total_pixels': 1}, {'max_pixels': 0}):
            with self.subTest(limits=limits), self.assertRaisesRegex(images.ImageError, '^image_decode_limit$'):
                images._decode_pixels(path, **limits)

    def test_excessive_dimensions_rejected_before_pixel_allocation(self):
        value = bytearray(tiny_png(4))
        value[16:24] = struct.pack('>II', 100000, 100000)
        import zlib
        value[29:33] = struct.pack('>I', zlib.crc32(value[12:29]))
        with self.assertRaisesRegex(images.ImageError, '^image_decode_limit$'):
            self.validate(bytes(value))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_recent_ten_backfills_full_decode_failures_and_keeps_original_bytes(self):
        refs = [ref(i, kind='sticker') for i in range(1, 13)]
        before = {i: tiny_png(i) for i in range(1, 11)}
        before[11], before[12] = VALID_JPEG + b'legal tail', JPEG
        refs = [replace(r, content_md5=hashlib.md5(before[r.timestamp]).hexdigest()) for r in refs]
        rows = media.extract_media(refs, lambda r: media.MediaSource(data=before[r.timestamp]),
                                   self.root / 'out', scratch_root=self.root)
        self.assertEqual(rows[0]['status'], 'image_decode_failed')
        self.assertFalse(rows[0]['stored'])
        self.assertFalse(rows[0]['recent_sticker'])
        usable = [r for r in rows if r['recent_sticker']]
        self.assertEqual([r['timestamp'] for r in usable], list(range(11, 1, -1)))
        for row in usable:
            self.assertEqual((self.root / 'out' / row['original_file']).read_bytes(), before[row['timestamp']])
        self.assertEqual([p.name for p in self.root.iterdir()], ['out'])

    def test_missing_codec_preserves_original_without_counting_as_usable(self):
        with patch.object(images, 'validate_image', side_effect=images.ImageError('image_decoder_unavailable')):
            rows = media.extract_media([ref(kind='sticker')], lambda r: media.MediaSource(data=PNG),
                                       self.root / 'out', scratch_root=self.root)
        self.assertEqual(rows[0]['status'], 'stored_image_decoder_unavailable')
        self.assertTrue(rows[0]['stored'])
        self.assertFalse(rows[0]['recent_sticker'])
        self.assertEqual((self.root / 'out' / rows[0]['original_file']).read_bytes(), PNG)

    def test_timeout_and_job_initialization_failure_clean_input_copy(self):
        for error in (subprocess.TimeoutExpired('private', 1), OSError('private')):
            with self.subTest(error=type(error).__name__):
                with patch.object(media_process, 'CodecProcess') as factory:
                    if isinstance(error, OSError):
                        factory.side_effect = error
                    else:
                        factory.return_value.__enter__.return_value.wait.side_effect = error
                    with self.assertRaises(images.ImageError) as raised:
                        self.validate(PNG)
                    self.assertNotIn('private', str(raised.exception))
                self.assertEqual(list(self.root.iterdir()), [])

    def test_interrupt_cleans_copy_and_closes_job(self):
        with patch.object(media_process, 'CodecProcess') as factory:
            process = factory.return_value.__enter__.return_value
            process.wait.side_effect = KeyboardInterrupt
            with self.assertRaises(KeyboardInterrupt):
                self.validate(PNG)
            factory.return_value.__exit__.assert_called_once()
        self.assertEqual(list(self.root.iterdir()), [])


@unittest.skipUnless(os.name == 'nt', 'Windows job objects')
class CodecJobChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='leswi-codec-job-synthetic-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def process(self, script, **kw):
        return media_process.CodecProcess([sys.executable, '-B', '-I', '-c', script], cwd=self.root, **kw)

    def test_real_child_exit_and_os_job_limits(self):
        from ctypes import wintypes as w
        with self.process('pass', memory_bytes=64 << 20, cpu_seconds=2) as proc:
            k = proc.k
            query = k.QueryInformationJobObject
            query.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p]
            query.restype = w.BOOL
            info = media_process.Limits()
            self.assertTrue(query(proc.job, 9, ctypes.byref(info), ctypes.sizeof(info), None))
            self.assertEqual(info.basic.flags & 0x230c, 0x230c)
            self.assertEqual(info.basic.active, 1)
            self.assertEqual(info.basic.job_time, 20_000_000)
            self.assertEqual(info.process_memory, 64 << 20)
            self.assertEqual(info.job_memory, 64 << 20)
            self.assertEqual(proc.wait(5), 0)

    def test_memory_allocation_is_refused_by_os(self):
        script = ('import sys\na=[]\ntry:\n while True: a.append(bytearray(1024*1024))\n'
                  'except MemoryError: sys.exit(7)\n')
        with self.process(script, memory_bytes=32 << 20) as proc:
            self.assertEqual(proc.wait(10), 7)

    def test_cpu_limit_terminates_real_busy_child(self):
        with self.process('while True: pass', cpu_seconds=1) as proc:
            # Windows checks accumulated user-mode time periodically, not elapsed wall time.
            # Require a quota exit, so a crash or the test's own cleanup cannot pass this check.
            self.assertIn(proc.wait(30), (0xc0000044, 1816))  # STATUS_QUOTA_EXCEEDED / ERROR_NOT_ENOUGH_QUOTA

    def test_real_child_cannot_spawn_another_process(self):
        script = ("import subprocess,sys\ntry:\n subprocess.run([sys.executable,'-I','-c','pass'],check=True)\n"
                  'except (OSError, subprocess.CalledProcessError): sys.exit(9)\n')
        with self.process(script) as proc:
            self.assertEqual(proc.wait(5), 9)

    def test_standard_output_is_explicitly_inherited_and_stderr_captured(self):
        path = self.root / 'decoder.log'
        with path.open('wb') as log:
            with self.process("import os;os.write(1,b'out');os.write(2,b'err')", stdout=log, stderr=log) as proc:
                self.assertEqual(proc.wait(5), 0)
        self.assertEqual(path.read_bytes(), b'outerr')

    def test_close_terminates_process_and_releases_handles(self):
        with self.process('import time; time.sleep(60)') as proc:
            duplicate = ctypes.c_void_p()
            current = proc.k.GetCurrentProcess()
            self.assertTrue(proc.k.DuplicateHandle(current, proc.process, current, ctypes.byref(duplicate), 0, False, 2))
        try:
            self.assertEqual(proc.k.WaitForSingleObject(duplicate, 5000), 0)
            self.assertIsNone(proc.process)
            self.assertIsNone(proc.job)
        finally:
            proc.k.CloseHandle(duplicate)

    def test_job_setup_failure_never_launches_program(self):
        k = media_process._kernel()
        from types import SimpleNamespace
        proxy = SimpleNamespace(**{n: getattr(k, n) for n in (
            'CreateJobObjectW', 'CloseHandle', 'SetInformationJobObject')})
        proxy.SetInformationJobObject = lambda *args: False
        with patch.object(media_process, '_kernel', return_value=proxy):
            with self.assertRaises(OSError):
                self.process("open('should-not-exist','w').write('x')")
        self.assertFalse((self.root / 'should-not-exist').exists())

    def test_invalid_configuration_never_launches(self):
        for kw in ({'shell': True}, {'memory_bytes': 1}, {'cpu_seconds': 0}, {'creationflags': 8}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                self.process("open('should-not-exist','w').write('x')", **kw)
        self.assertFalse((self.root / 'should-not-exist').exists())


class StrictFramingChecks(unittest.TestCase):
    @staticmethod
    def chunk(kind, body):
        import zlib
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))

    def png(self, raw, *, width=1, height=1, interlace=0, suffix=b''):
        import zlib
        return (b'\x89PNG\r\n\x1a\n' + self.chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, interlace))
                + self.chunk(b'IDAT', zlib.compress(raw) + suffix) + self.chunk(b'IEND', b''))

    def test_crc_correct_but_invalid_zlib_is_rejected(self):
        data = tiny_png(3)
        header = data[:33]
        bad = header + self.chunk(b'IDAT', b'not zlib') + self.chunk(b'IEND', b'')
        with self.assertRaises(framing.StructureError):
            framing.check(bad)

    def test_invalid_png_filter_short_or_extra_pixel_stream_rejected(self):
        for raw in (b'\x05\x00\x00\x00', b'\x00\x00', b'\x00\x00\x00\x00\x00'):
            with self.subTest(raw=raw), self.assertRaises(framing.StructureError):
                framing.check(self.png(raw))
        framing.check(self.png(b'\x00\x00\x00\x00'))

    def test_png_truncated_zlib_and_extra_stream_rejected(self):
        import zlib
        data = tiny_png(3)
        for body in (zlib.compress(b'\x00\x00\x00\x00')[:-2],
                     zlib.compress(b'\x00\x00\x00\x00') + zlib.compress(b'extra')):
            with self.subTest(body=body), self.assertRaises(framing.StructureError):
                framing.check(data[:33] + self.chunk(b'IDAT', body) + self.chunk(b'IEND', b''))

    def test_png_split_idat_and_adam7_passes(self):
        import zlib
        # Adam7 2x2 RGB: pass 1=1 pixel, pass 6=1 pixel, pass 7=2 pixels.
        raw = b'\x00' + b'abc' + b'\x00' + b'def' + b'\x00' + b'ghijkl'
        framing.check(self.png(raw, width=2, height=2, interlace=1))
        compressed = zlib.compress(b'\x00abc')
        data = tiny_png(3)[:33] + b''.join(self.chunk(b'IDAT', bytes([v])) for v in compressed) + self.chunk(b'IEND', b'')
        framing.check(data)

    def test_png_unknown_critical_and_chunk_order_rejected(self):
        data = tiny_png(3)
        end = self.chunk(b'IEND', b'')
        for value in (data + b'extra', data[:-1], data[:33] + self.chunk(b'FAKE', b'') + data[33:],
                      data[:33] + end,
                      data[:33] + data[33:-12] + self.chunk(b'tEXt', b'x') + self.chunk(b'IDAT', b'x') + end):
            with self.subTest(length=len(value)), self.assertRaises(framing.StructureError):
                framing.check(value)

    def test_apng_and_animated_webp_are_explicitly_unavailable(self):
        png = tiny_png(3)
        apng = png[:33] + self.chunk(b'acTL', struct.pack('>II', 2, 0)) + png[33:]
        chunk = b'VP8X' + struct.pack('<I', 10) + b'\x02' + b'\x00' * 9
        webp = b'RIFF' + struct.pack('<I', len(chunk) + 4) + b'WEBP' + chunk
        for data in (apng, webp):
            with self.subTest(signature=data[:12]), self.assertRaisesRegex(framing.StructureError, '^image_decoder_unavailable$'):
                framing.check(data)

    def test_corrupt_webp_chunk_size_and_padding_rejected(self):
        for chunk in (b'VP8 ' + struct.pack('<I', 100) + b'xx', b'VP8 ' + struct.pack('<I', 1) + b'x'):
            data = b'RIFF' + struct.pack('<I', len(chunk) + 4) + b'WEBP' + chunk
            with self.subTest(chunk=chunk), self.assertRaises(framing.StructureError):
                framing.check(data)

    def test_gif_end_code_pixel_count_palette_and_clear_code(self):
        framing.check(GIF)
        for data, minimum, expected, colors in ((b'\x00', 2, 1, 2),  # No initial clear code.
                                                (b'\x44', 2, 1, 2),  # Truncated end code.
                                                (b'\x44\x01', 2, 2, 2),  # Not enough pixels.
                                                (b'\x54\x01', 2, 1, 2),  # Palette index 2, but only 2 entries.
                                                (b'\x44\x01', 1, 1, 2)):
            with self.subTest(data=data, expected=expected), self.assertRaises(framing.StructureError):
                framing._gif_lzw(data, minimum, expected, colors)

    def test_gif_lzw_dictionary_growth_and_clear_reset(self):
        framing.check(GIF_GROW)
        framing._gif_lzw(b'\x44\x34\x05', 2, 4, 4)
        # clear/0/clear/1/end, all at three bits, after the dictionary reset.
        codes = 4 | 0 << 3 | 4 << 6 | 1 << 9 | 5 << 12
        framing._gif_lzw(codes.to_bytes(2, 'little'), 2, 2, 2)

    def test_gif_animation_frame_count_budget_is_enforced(self):
        framing.check(ANIMATED)
        too_many = GIF[:19] + GIF[19:-1] * 257 + b';'
        with self.assertRaisesRegex(framing.StructureError, '^image_decode_limit$'):
            framing.check(too_many)

    def test_gif_missing_terminator_out_of_canvas_and_trailing_bytes_rejected(self):
        outside = bytearray(GIF)
        image = outside.index(0x2c, 19)
        outside[image + 1:image + 3] = struct.pack('<H', 2)
        for data in (GIF[:-1], GIF + b'x', bytes(outside), GIF[:20]):
            with self.subTest(length=len(data)), self.assertRaises(framing.StructureError):
                framing.check(data)


if __name__ == '__main__':
    unittest.main()
