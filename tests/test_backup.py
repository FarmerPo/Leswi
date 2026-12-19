"""Backups made by themselves and one-click restore (user decision 2026-10-29); the user's data written plain."""
import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import backup, chapters
from memorynet.net import MemoryNet
from memorynet.protect import MAGIC, default_protector
from memorynet.spaces import Spaces


class BackupTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        self.spaces = Spaces(self.root)
        self.second = self.spaces.create('第二个项目')
        self.net = MemoryNet(self.root / 'container')
        self.addCleanup(self.net.close)
        self.said = self.net.record('user', '存档用 SQLite')
        chapters.set_standing(self.net, ['存档用 SQLite'])  # since 2026-10-31 no cards: an agreement stands in for a memory
        other = MemoryNet(self.root / self.second['folder'])
        other.record('user', '第二个项目的话')
        other.close()

    def count(self, folder):
        net = MemoryNet(folder, read_only=True)
        try:
            return len(chapters.standing(net)[0])
        finally:
            net.db.close()

    def test_her_page_shared_by_the_spaces_is_backed_up_and_restored_too(self):
        from memorynet import own
        own.bind(self.net, self.root, False, 'default')
        chapters.take_identity(self.net, 'claude', '<我是谁>备份前的那一页</我是谁>')
        made = backup.make(self.root, 'upgrade', {self.net.folder: self.net})
        chapters.take_identity(self.net, 'claude', '<我是谁>后来写坏了</我是谁>')
        self.net.close()
        backup.ask_restore(self.root, made)
        backup.on_start(self.root, '0.1.201')
        own.close_all()
        again = own.bind(MemoryNet(self.root / 'container'), self.root, False, 'default')
        self.addCleanup(again.close)
        self.assertEqual(chapters.identity(again, 'claude'), '备份前的那一页')

    def test_a_backup_copies_every_space_and_a_restore_brings_it_back_without_losing_words(self):
        made = backup.make(self.root, 'night', {self.net.folder: self.net})  # the open net copied through its connection
        listed = backup.all_backups(self.root)
        self.assertEqual(listed[0]['id'], made)
        self.assertIn('旧版整理前', listed[0]['label'])  # 'night': only older versions made these (the night shift is gone)
        self.assertEqual(set(listed[0]['spaces']), {'默认空间', '第二个项目'})
        # then something goes wrong: the agreement is gone; the user keeps talking
        chapters.set_standing(self.net, [])
        later = self.net.record('user', '恢复之前说的新话')
        self.net.close()
        backup.ask_restore(self.root, made)
        done = backup.on_start(self.root, '0.1.200')  # the next start, before any net is open
        self.assertIn('restored', done)
        self.assertIsNone(backup.pending_restore(self.root))
        again = MemoryNet(self.root / 'container')
        self.addCleanup(again.close)
        self.assertEqual(chapters.standing(again)[0], ['存档用 SQLite'])  # it is back
        self.assertEqual(again.care_original_text(later), '恢复之前说的新话')  # and nothing said was lost
        reasons = [b['reason'] for b in backup.all_backups(self.root)]
        self.assertIn('restore', reasons)  # what it replaced, kept too: a wrong choice can be undone

    def test_a_new_version_backs_up_once_before_it_opens_anything(self):
        self.net.close()
        self.assertIn('upgrade', backup.on_start(self.root, '0.1.200'))
        self.assertNotIn('upgrade', backup.on_start(self.root, '0.1.200'))  # once per version
        self.assertIn('upgrade', backup.on_start(self.root, '0.1.201'))
        self.assertIn('从 0.1.200 升级到 0.1.201', backup.all_backups(self.root)[0]['label'])

    def test_only_the_newest_are_kept(self):
        for _ in range(5):
            backup.make(self.root, 'night', {self.net.folder: self.net})
        self.assertEqual(len([b for b in backup.all_backups(self.root) if b['reason'] == 'night']), backup.KEEP['night'])


class PlainDataTests(unittest.TestCase):
    def test_what_was_sealed_is_written_plain_once_and_the_sealed_kept_for_older_versions(self):
        with tempfile.TemporaryDirectory() as t:
            root = pathlib.Path(t)
            folder = root / 'container'
            sealer = default_protector()
            # a space as versions before 2026-10-29 left it: sealed originals, picture, list of spaces
            (folder / 'originals').mkdir(parents=True)
            (folder / 'originals' / 'seg-000000.mns').write_bytes(sealer.seal(json.dumps([
                {'id': 1, 'speaker': 'user', 'member': '', 'session': '', 'text': '旧的原话', 'created': '2026-10-28T00:00:00+00:00'}],
                ensure_ascii=False).encode('utf-8')))
            (folder / 'gallery').mkdir()
            (folder / 'gallery' / '1.thumb.mna').write_bytes(sealer.seal(b'\xff\xd8 jpeg'))
            (folder / 'attachments').mkdir()
            (folder / 'attachments' / '1_1_a.txt.mna').write_bytes(sealer.seal(b'attached'))
            (root / 'spaces.mns').write_bytes(sealer.seal(json.dumps({'current': 'default', 'spaces': [
                {'id': 'default', 'name': '默认空间', 'folder': 'container'}]}).encode('utf-8')))
            spaces = Spaces(root)
            self.assertEqual(spaces.current()['name'], '默认空间')  # the sealed list still opens
            self.assertTrue((root / 'spaces.json').read_bytes().startswith(b'{'))  # and is written plain at once
            self.assertTrue((root / 'spaces.mns').read_bytes().startswith(MAGIC))  # an older version still opens it
            net = MemoryNet(folder)
            self.assertEqual(net.care_original_text(1), '旧的原话')  # recovered from the sealed segment
            self.assertIn('旧的原话', (folder / 'originals' / 'seg-000000.mnp').read_text(encoding='utf-8'))
            self.assertTrue((folder / 'originals' / 'seg-000000.mns').read_bytes().startswith(MAGIC))
            self.assertEqual((folder / 'gallery' / '1.thumb.mna').read_bytes(), b'\xff\xd8 jpeg')
            self.assertTrue((folder / 'before-plain' / 'gallery' / '1.thumb.mna').read_bytes().startswith(MAGIC))
            self.assertEqual((folder / 'attachments' / '1_1_a.txt.mna').read_bytes(), b'attached')  # attachments too
            self.assertTrue((folder / 'before-plain' / 'attachments' / '1_1_a.txt.mna').read_bytes().startswith(MAGIC))
            self.assertEqual(net._meta('unsealed'), '1')
            net.record('user', '新的原话')
            self.assertIn('新的原话', (folder / 'originals' / 'seg-000000.mnp').read_text(encoding='utf-8'))
            net.close()

    def test_a_space_the_user_never_opens_is_made_plain_on_start_too(self):
        with tempfile.TemporaryDirectory() as t:
            root = pathlib.Path(t)
            spaces = Spaces(root)
            quiet = spaces.create('很久没用的项目')
            folder = root / quiet['folder']
            (folder / 'originals').mkdir(parents=True)
            (folder / 'originals' / 'seg-000000.mns').write_bytes(default_protector().seal(json.dumps([
                {'id': 1, 'speaker': 'user', 'member': '', 'session': '', 'text': '很久以前的话', 'created': '2026-10-01T00:00:00+00:00'}],
                ensure_ascii=False).encode('utf-8')))
            net = MemoryNet(root / 'container')  # only the default space is ever opened
            net.record('user', '平时的话')
            net.close()
            (folder / 'net.mnc').write_bytes(default_protector().seal(self.old_net()))
            done = backup.on_start(root, '0.1.102')
            self.assertEqual(done['plain'], [])  # nothing left locked
            self.assertTrue((folder / 'net.db').exists())
            self.assertIn('很久以前的话', (folder / 'originals' / 'seg-000000.mnp').read_text(encoding='utf-8'))

    def old_net(self):
        """An empty net as versions before 2026-10-29 kept it (bytes of the database)."""
        import sqlite3
        from memorynet.net import SCHEMA
        db = sqlite3.connect(':memory:')
        db.executescript(SCHEMA)
        db.execute("INSERT INTO meta VALUES('version','1'),('turn','0')")
        db.commit()
        data = db.serialize()
        db.close()
        return data


if __name__ == '__main__':
    unittest.main()
