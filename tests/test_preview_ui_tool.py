"""The UI preview entry (preview_ui.py at the source root): the copy it makes never carries sign-ins, keeps what
the window shows, and holds a consistent database even while the real one is open with unfolded writes."""
import importlib.util
import pathlib
import sqlite3
import tempfile
import unittest

ENTRY = pathlib.Path(__file__).resolve().parents[1] / 'preview_ui.py'
# Publishing tests a copy of memorynet/ and tests/ only; the preview entry is a source-folder tool, never shipped.
HERE = unittest.skipUnless(ENTRY.is_file(), '界面预览入口只在开发目录里，发布用的测试副本没有它')
preview_ui = None
if ENTRY.is_file():
    _spec = importlib.util.spec_from_file_location('preview_ui', ENTRY)
    preview_ui = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(preview_ui)


@HERE
class SnapshotTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.real, self.copy = pathlib.Path(t.name) / 'real', pathlib.Path(t.name) / 'copy'
        for rel in ('accounts/deepseek.json', 'auth-dependencies/x.bin', 'app/current.json', 'backups/a/net.db',
                    'checkpoints/c.txt', 'window/Default/Cookies', 'plugins/p/plugin.json', 'mcp.json', 'window.json',
                    'spaces.json', 'names.json', 'avatars/codex.png', 'spaces/s1/attachments/1_a.png.mna'):
            f = self.real / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b'x')

    def test_sign_ins_and_the_real_app_are_never_copied(self):
        preview_ui.snapshot(self.real, self.copy)
        copied = {p.relative_to(self.copy).as_posix() for p in self.copy.rglob('*') if p.is_file()}
        self.assertEqual(copied, {'spaces.json', 'names.json', 'avatars/codex.png', 'spaces/s1/attachments/1_a.png.mna'})

    def test_a_database_in_use_is_copied_with_its_unfolded_writes(self):
        db = self.real / 'spaces' / 's1' / 'net.db'
        live = sqlite3.connect(str(db))
        self.addCleanup(live.close)
        live.execute('pragma journal_mode=wal')
        live.execute('pragma wal_autocheckpoint=0')  # the rows stay in net.db-wal, as in a running Leswi
        live.execute('create table originals (id integer primary key, text text)')
        live.execute("insert into originals (text) values ('刚说的话')")
        live.commit()
        self.assertTrue((db.parent / 'net.db-wal').exists())
        preview_ui.snapshot(self.real, self.copy)
        self.assertFalse((self.copy / 'spaces' / 's1' / 'net.db-wal').exists())  # never a raw half
        got = sqlite3.connect(str(self.copy / 'spaces' / 's1' / 'net.db'))
        self.addCleanup(got.close)
        self.assertEqual(got.execute('select text from originals').fetchall(), [('刚说的话',)])

    def test_a_second_copy_replaces_the_first(self):
        preview_ui.snapshot(self.real, self.copy)
        (self.copy / 'left-over.txt').write_text('old', encoding='utf-8')
        (self.real / 'names.json').write_bytes(b'new')
        preview_ui.snapshot(self.real, self.copy)
        self.assertFalse((self.copy / 'left-over.txt').exists())
        self.assertEqual((self.copy / 'names.json').read_bytes(), b'new')


@HERE
class MarkTests(unittest.TestCase):
    def test_the_mark_is_in_the_title_and_errors_show_on_the_page(self):
        mark = preview_ui.banner('11-12 20:42').decode('utf-8')
        self.assertIn('界面预览（11-12 20:42 的数据副本，成员不会回复）', mark)
        self.assertIn('document.title', mark)
        self.assertIn('页面出错', mark)
        self.assertIn('unhandledrejection', mark)


if __name__ == '__main__':
    unittest.main()
