from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
from unittest import TestCase
from unittest.mock import patch

from memorynet import backup, chapters, portable, work_archive, worklog
from memorynet.net import MemoryNet
from memorynet.protect import default_protector
from tools.probe_work_archive import build, encode_receipts, restore_legacy


class JointWorkArchiveTests(TestCase):
    def test_one_receipt_pool_across_active_writes_and_two_archives(self):
        shared = '完全相同的一份回执' * 500
        private = '只给作者看的工具细节' * 500
        new = '不同的后续回执' * 500

        def write(net, date, public, personal=''):
            with patch.object(worklog, 'now', return_value=date):
                journal = worklog.Journal(net, 'author', '', 1)
                step = journal.append('工具结果', public, private=json.dumps(personal, ensure_ascii=False) if personal else '')
                journal.finish('已经核对')
                return journal.id, step

        def value(net, step, own=False):
            row = net.db.execute('SELECT * FROM work_steps WHERE id=?', (step,)).fetchone()
            return worklog.step_value(net, row, own)

        def archive_value(folder, pair, own=False):
            with work_archive.open_record(folder, pair[0]) as net:
                return value(net, pair[1], own)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original, first, second = root/'original', root/'first', root/'second'
            with closing(MemoryNet(original)) as net:
                cold = write(net, '2026-09-01T00:00:00.000+00:00', shared)
                hot = write(net, '2026-11-20T00:00:00.000+00:00', shared, private)
                expected_public = value(net, cold[1])
                expected_private = value(net, hot[1], True)
            self.assertEqual(build(original/'work.db', first, datetime(2026,12,8,tzinfo=timezone.utc),
                                   protected=set()), [cold[0]])
            self.assertEqual(archive_value(first, cold), expected_public)

            with closing(MemoryNet(first)) as net:
                self.assertEqual(value(net, hot[1]), expected_public)
                self.assertEqual(value(net, hot[1], True), expected_private)
                repeated = write(net, '2027-01-08T00:00:00.000+00:00', shared)
                unique = write(net, '2027-01-09T00:00:00.000+00:00', new)
                self.assertEqual(value(net, repeated[1]), expected_public)
                self.assertIn(new, value(net, unique[1]))
                self.assertEqual(net.db.execute('SELECT count(*) FROM work_tool_text').fetchone()[0], 2)
                self.assertEqual(net.db.execute('SELECT count(*) FROM receipt_archive.receipt_text').fetchone()[0], 1)

            self.assertEqual(build(first/'work.db', second, datetime(2027,1,15,tzinfo=timezone.utc),
                                   protected=set()), [hot[0]])
            self.assertEqual(archive_value(second, cold), expected_public)
            self.assertEqual(archive_value(second, hot), expected_public)
            self.assertEqual(archive_value(second, hot, True), expected_private)
            with closing(MemoryNet(second, read_only=True)) as net:
                self.assertEqual(value(net, repeated[1]), expected_public)
                self.assertIn(new, value(net, unique[1]))
                self.assertEqual(net.db.execute('SELECT count(*) FROM work_tool_text').fetchone()[0], 1)
            with closing(sqlite3.connect(second/work_archive.FILENAME)) as archive:
                self.assertEqual(archive.execute('SELECT count(*) FROM receipt_text').fetchone()[0], 2)

            bundle, imported = root/'record.mnx', root/'imported'
            with closing(MemoryNet(second, read_only=True)) as net:
                chapters.ensure(net.db)
                portable.export(net, bundle, 'isolated-fixture-password')
            portable.install(bundle, 'isolated-fixture-password', imported, default_protector())
            self.assertEqual(archive_value(imported, hot, True), expected_private)
            with closing(MemoryNet(imported)) as net:
                self.assertEqual(value(net, repeated[1]), expected_public)

            with closing(MemoryNet(second)) as net:
                self.assertEqual(value(net, repeated[1]), expected_public)
            destination = root/'restore'
            space = {'id': 'demo', 'name': 'demo', 'folder': 'second'}
            with patch.object(backup, '_spaces', return_value=[space]):
                saved = backup.make(root, 'night')
                shutil.copytree(backup.folder(root), backup.folder(destination))
                backup.restore(destination, saved)
            restored = destination/'second'
            self.assertEqual(archive_value(restored, hot, True), expected_private)
            with closing(MemoryNet(restored)) as net:
                self.assertEqual(value(net, repeated[1]), expected_public)

            compatible = root/'compatible'
            compatible.mkdir()
            self.assertEqual(restore_legacy(second/'work.db', compatible/'work.db'),
                             {'archived_restored': 2, 'chapters': 4})
            with closing(MemoryNet(compatible, read_only=True)) as net:
                self.assertEqual(value(net, cold[1]), expected_public)
                self.assertEqual(value(net, hot[1], True), expected_private)
                self.assertEqual(value(net, repeated[1]), expected_public)
                self.assertIn(new, value(net, unique[1]))
                self.assertIsNone(net.db.execute("SELECT 1 FROM worklog.sqlite_master "
                                                 "WHERE name='work_tool_refs'").fetchone())

    def test_early_archive_preserves_the_encoded_database_when_no_chapter_qualifies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            baseline, target = root/'plain', root/'encoded'
            with closing(MemoryNet(baseline)) as net:
                journal = worklog.Journal(net, 'author', '', 1)
                # A freshly upgraded store already has the receipt tables, with older rows still inline.
                receipt = '尚未去重的旧回执' * 80
                with patch.object(worklog.worklog_receipts, 'MIN_BYTES', 100_000):
                    journal.append('工具结果', receipt)
                journal.finish('已经核对')
                expected = worklog.open_chapter(net, 'author', '工1:0', str)
            target.mkdir()
            encode_receipts(baseline/'work.db', target/'work.db')
            prepared = root/'prepared'
            self.assertEqual(build(target/'work.db', prepared, datetime(2000,1,1,tzinfo=timezone.utc), protected=()), [])
            with closing(MemoryNet(prepared, read_only=True)) as net:
                self.assertEqual(worklog.open_chapter(net, 'author', '工1:0', str), expected)
                self.assertEqual(net.db.execute('SELECT count(*) FROM work_tool_refs').fetchone()[0], 1)
