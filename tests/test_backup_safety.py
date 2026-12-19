"""Faults at the memory replacement boundary, using only disposable data roots."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from memorynet import backup, portable
from memorynet.net import MemoryNet
from memorynet.protect import data_protector
from memorynet.spaces import Spaces
from memorynet.web_spaces import SpaceSwitching


# Die without unwinding the context manager. The subsequent startup must not rely on finally blocks.
CRASH = r'''
import os, sys
from pathlib import Path
from memorynet import backup, portable
from memorynet.protect import data_protector
root, op, point = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
rename = Path.rename

def cut(src, dst):
    result = rename(src, dst)
    if Path(dst).relative_to(root).as_posix() == point:
        os._exit(77)
    return result

Path.rename = cut
with backup.session(root) as acquired:
    assert acquired
    if op == 'import':
        portable.install_all(root.parent / 'all.mnx', 'test-passphrase', root, data_protector())
    elif op == 'undo':
        backup.recover(root)
    else:
        backup.on_start(root, 'test')
'''


class MemoryProtection(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / '临时 #1'
        self.bundle = self.base / 'all.mnx'
        self.spaces = Spaces(self.root)
        self.spaces.ensure_index()
        self.netfile = self.root / 'container/net.db'
        self.record('原来的话')
        self.key = backup.make(self.root, 'upgrade')
        self.saved = backup.folder(self.root) / self.key
        self.record('后来的一句话')
        self.current = self.netfile.read_bytes()

    def record(self, text):
        net = MemoryNet(self.netfile.parent)
        try:
            net.record('user', text)
        finally:
            net.close()

    def export(self):
        spaces = Spaces(self.base / 'other')
        (spaces.root / 'names.json').write_text('{}', encoding='utf8')
        net = MemoryNet(spaces.root / 'container')
        try:
            net.record('user', '另一台电脑的新话')
            portable.export_all(spaces, net, self.bundle, 'test-passphrase')
        finally:
            net.close()

    def crash(self, op, point):
        proc = subprocess.run([sys.executable, '-B', '-c', CRASH, str(self.root), op, point],
                              cwd=Path(__file__).resolve().parents[1], timeout=30, capture_output=True)
        self.assertEqual(proc.returncode, 77, proc.stderr)

    def test_missing_and_same_size_corruption_never_rotate_or_replace(self):
        target = self.saved / 'container/net.db'
        stamp = target.stat().st_mtime_ns
        original = target.read_bytes()
        target.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        os.utime(target, ns=(stamp, stamp))
        for fault in ('same size and time', 'missing'):
            with self.subTest(fault=fault):
                if fault == 'missing':
                    target.unlink()
                with self.assertRaises(ValueError):
                    backup.restore(self.root, self.key)
                self.assertEqual(self.netfile.read_bytes(), self.current)
                self.assertEqual(len(backup.all_backups(self.root)), 1)
                self.assertFalse((self.root / backup.SWITCH).exists())

    def test_old_backup_without_hashes_still_requires_a_valid_database(self):
        index = self.saved / 'manifest.json'
        data = json.loads(index.read_bytes())
        for key in ('version', 'files', 'checksum'):
            data.pop(key)
        index.write_text(json.dumps(data), encoding='utf8')
        target = self.saved / 'container/net.db'
        good = target.read_bytes()
        target.write_bytes(b'not a database')
        with self.assertRaises(ValueError):
            backup.restore(self.root, self.key)
        self.assertEqual(self.netfile.read_bytes(), self.current)
        target.write_bytes(good)
        backup.restore(self.root, self.key)
        self.assertEqual(self.netfile.read_bytes(), good)

    def test_restore_rotation_does_not_prune_the_chosen_point_mid_restore(self):
        first = backup.make(self.root, 'restore')
        backup.make(self.root, 'restore')
        backup.restore(self.root, first)
        self.assertTrue((backup.folder(self.root) / first / 'manifest.json').exists())

    def test_space_checked_before_copy_close_or_rotation(self):
        self.export()
        close = Mock()
        with patch.object(backup.shutil, 'disk_usage', return_value=SimpleNamespace(free=0)):
            with self.assertRaisesRegex(OSError, '空间不足'):
                backup.make(self.root, 'upgrade')
            with self.assertRaisesRegex(OSError, '空间不足'):
                backup.restore(self.root, self.key)
            with self.assertRaisesRegex(OSError, '空间不足'):
                portable.install_all(self.bundle, 'test-passphrase', self.root, data_protector(), before_switch=close)
        close.assert_not_called()
        self.assertFalse((self.root / backup.SWITCH).exists())
        self.assertFalse(list(self.root.glob('before-import-*')))
        self.assertEqual(len(backup.all_backups(self.root)), 1)
        self.assertEqual(self.netfile.read_bytes(), self.current)

    def test_failure_late_in_staging_keeps_rooms_open(self):
        self.export()
        close = Mock()
        with patch.object(backup, 'check_database', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(OSError, 'disk full'):
                portable.install_all(self.bundle, 'test-passphrase', self.root, data_protector(), before_switch=close)
        close.assert_not_called()
        self.assertEqual(self.netfile.read_bytes(), self.current)
        self.assertFalse((self.root / backup.SWITCH).exists())

    def test_web_whole_import_decrypts_once_and_closes_after_validation(self):
        self.export()
        app = SimpleNamespace(native=lambda *_: self.bundle, imported=False, anyone_busy=lambda: False,
                              chat=Mock(spaces=self.spaces, net=Mock(protector=data_protector())), hub=Mock())
        def close():
            self.assertTrue((self.root / backup.SWITCH / 'new/container/net.db').is_file())
            self.assertEqual(self.netfile.read_bytes(), self.current)
        app.chat.close.side_effect = close
        with patch.object(portable, 'read', wraps=portable.read) as read:
            self.assertTrue(SpaceSwitching.import_everything(app, 'test-passphrase')['ok'])
        read.assert_called_once()
        app.chat.close.assert_called_once()
        self.assertTrue(app.imported)
        self.assertEqual(next(self.root.glob('before-import-*/container/net.db')).read_bytes(), self.current)

    def test_restore_killed_then_undo_killed_then_start(self):
        backup.ask_restore(self.root, self.key)
        self.crash('restore', 'container/net.db')
        self.assertNotEqual(self.netfile.read_bytes(), self.current)
        self.crash('undo', '.memory-switch/new/container/net.db')
        self.assertFalse(self.netfile.exists())
        with backup.session(self.root) as acquired:
            self.assertTrue(acquired)
            with backup.session(self.root) as second:
                self.assertFalse(second)
            with patch.object(backup, 'unseal_all', return_value=[]):
                self.assertTrue(backup.on_start(self.root, 'test')['interrupted'])
        self.assertEqual(self.netfile.read_bytes(), self.current)
        self.assertFalse(backup.recover(self.root))

    def test_import_killed_restores_old_and_removes_only_new_file(self):
        self.export()
        self.crash('import', 'names.json')
        self.assertTrue((self.root / 'names.json').exists())
        self.assertTrue(backup.recover(self.root))
        self.assertFalse((self.root / 'names.json').exists())
        self.assertEqual(self.netfile.read_bytes(), self.current)

    def test_after_commit_keeps_import_and_exact_previous_copy(self):
        self.export()
        backup.ask_restore(self.root, self.key)
        self.crash('import', '.memory-switch/finished')
        self.assertFalse(backup.recover(self.root))
        self.assertIsNone(backup.pending_restore(self.root))
        self.assertEqual(backup.pending_restore(next(self.root.glob('before-import-*'))), self.key)
        self.assertNotEqual(self.netfile.read_bytes(), self.current)
        self.assertEqual(next(self.root.glob('before-import-*/container/net.db')).read_bytes(), self.current)

    def test_failure_mid_switch_restores_the_entire_set_including_side_files(self):
        root = self.base / 'switch'
        root.mkdir()
        original = {'net.db': b'first', 'net.db-wal': b'wal', 'spaces.json': b'last'}
        for name, data in original.items():
            (root / name).write_bytes(data)
        rename = Path.rename
        def deny(src, dst):
            if dst == root / 'spaces.json' and src.parent.name == 'new':
                raise PermissionError('in use')
            return rename(src, dst)
        with patch.object(Path, 'rename', deny), self.assertRaises(PermissionError):
            with backup.staged(root, original) as (stage, _):
                (stage / 'net.db').write_bytes(b'new')
                (stage / 'spaces.json').write_bytes(b'new index')
        self.assertEqual({f.name: f.read_bytes() for f in root.iterdir()}, original)

    def test_bad_manifest_cannot_turn_missing_data_into_a_smaller_valid_backup(self):
        index = self.saved / 'manifest.json'
        data = json.loads(index.read_bytes())
        data['spaces'] = []
        data['files'] = {}
        index.write_text(json.dumps(data), encoding='utf8')
        with self.assertRaisesRegex(ValueError, '清单校验失败'):
            backup.restore(self.root, self.key)
        self.assertEqual(self.netfile.read_bytes(), self.current)

    def test_damaged_journal_is_not_discarded(self):
        backup.ask_restore(self.root, self.key)
        self.crash('restore', 'container/net.db')
        journal = self.root / backup.SWITCH / 'undo.json'
        data = json.loads(journal.read_bytes())
        data['moves'] = []
        journal.write_text(json.dumps(data), encoding='utf8')
        with self.assertRaises(ValueError), patch.object(backup, 'unseal_all', side_effect=AssertionError):
            backup.on_start(self.root, 'test')
        self.assertEqual((journal.parent / 'old/container/net.db').read_bytes(), self.current)
        self.assertTrue(journal.is_file())

    def test_parallel_hashes_include_every_byte_and_small_files(self):
        large = b'abcd' * (2 << 20)
        path = self.base / 'big'
        path.write_bytes(large)
        with patch.object(backup, 'ThreadPoolExecutor', wraps=backup.ThreadPoolExecutor) as pool:
            self.assertEqual(backup.digests({'a': path, 'b': large, 'tiny': b'1'}),
                             {k: hashlib.sha256(v).hexdigest() for k, v in [('a', large), ('b', large), ('tiny', b'1')]})
            pool.assert_called_once()

    def test_untrusted_paths_and_unknown_import_roots_are_rejected(self):
        for name in ('../other', 'bad/../../x', 'C:/outside', 'root\\other', 'root/x:stream'):
            with self.assertRaises(ValueError):
                backup.relative(name)
        self.export()
        manifest, files = portable.read(self.bundle, 'test-passphrase')
        files['root/accounts/test'] = b'no'
        with patch.object(portable, 'read', return_value=(manifest, files)), self.assertRaises(ValueError):
            portable.install_all(self.bundle, 'test-passphrase', self.root, data_protector())
        self.assertEqual(self.netfile.read_bytes(), self.current)
