"""The user's own notepad (2026-11-26): write, edit, delete, screenshots in and out."""
import base64
import pathlib
import tempfile
import unittest
from unittest import mock

from memorynet import notepad

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32


class NotepadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        folder = pathlib.Path(self.tmp.name) / 'notepad'
        patcher = mock.patch.object(notepad, '_folder', lambda: folder)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.images = folder / 'images'

    def test_write_edit_delete(self):
        note = notepad.act({'op': 'add', 'text': '买牛奶'})['notes'][0]
        notepad.act({'op': 'add', 'text': '第二条'})
        self.assertEqual([n['text'] for n in notepad.act({})['notes']], ['第二条', '买牛奶'])
        notepad.act({'op': 'edit', 'id': note['id'], 'text': '买两盒牛奶'})
        self.assertEqual(notepad.act({})['notes'][1]['text'], '买两盒牛奶')
        notepad.act({'op': 'delete', 'id': note['id']})
        self.assertEqual([n['text'] for n in notepad.act({})['notes']], ['第二条'])
        with self.assertRaises(ValueError):
            notepad.act({'op': 'add', 'text': '   '})

    def test_every_write_raises_rev_and_a_list_keeps_it(self):
        """The page orders replies by rev, not by when it asked (GPT review 2026-11-26 11:17)."""
        start = notepad.act({})['rev']
        added = notepad.act({'op': 'add', 'text': '一'})
        self.assertGreater(added['rev'], start)
        self.assertEqual(notepad.act({})['rev'], added['rev'])
        edited = notepad.act({'op': 'edit', 'id': added['notes'][0]['id'], 'text': '二'})
        self.assertGreater(edited['rev'], added['rev'])
        with self.assertRaises(ValueError):
            notepad.act({'op': 'add', 'text': ''})
        self.assertEqual(notepad.act({})['rev'], edited['rev'])
        self.assertLess(edited['rev'], 2 ** 53)  # a JS number holds it exactly

    def test_screenshots(self):
        url = 'data:image/png;base64,' + base64.b64encode(PNG).decode()
        note = notepad.act({'op': 'add', 'text': '', 'images': [url]})['notes'][0]
        first = note['images'][0]
        self.assertEqual(notepad.image(first), (PNG, 'image/png'))
        note = notepad.act({'op': 'add_image', 'id': note['id'], 'image': url})['notes'][0]
        self.assertEqual(len(note['images']), 2)
        notepad.act({'op': 'drop_image', 'id': note['id'], 'name': first})
        self.assertFalse((self.images / first).exists())
        notepad.act({'op': 'delete', 'id': note['id']})
        self.assertEqual(list(self.images.iterdir()), [])

    def test_refuses_what_is_not_a_picture(self):
        with self.assertRaises(ValueError):
            notepad.act({'op': 'add', 'images': [base64.b64encode(b'<script>').decode()]})
        self.assertEqual(list(self.images.iterdir()) if self.images.exists() else [], [])
        with self.assertRaises(KeyError):
            notepad.image('../notes.json')

    def test_too_long_or_too_many_is_refused_whole(self):
        long = 'a' * (notepad.TEXT_MAX + 1)
        with self.assertRaises(ValueError):
            notepad.act({'op': 'add', 'text': long})
        note = notepad.act({'op': 'add', 'text': '短的'})['notes'][0]
        with self.assertRaises(ValueError):
            notepad.act({'op': 'edit', 'id': note['id'], 'text': long})
        self.assertEqual(notepad.act({})['notes'][0]['text'], '短的')
        url = 'data:image/png;base64,' + base64.b64encode(PNG).decode()
        with self.assertRaises(ValueError):
            notepad.act({'op': 'add', 'text': 'x', 'images': [url] * (notepad.IMAGES_PER_NOTE + 1)})
        self.assertEqual(len(notepad.act({})['notes']), 1)
        self.assertEqual(list(self.images.iterdir()) if self.images.exists() else [], [])

    def test_pictures_stay_when_the_save_fails(self):
        url = 'data:image/png;base64,' + base64.b64encode(PNG).decode()
        note = notepad.act({'op': 'add', 'text': 'x', 'images': [url]})['notes'][0]
        name = note['images'][0]
        with mock.patch.object(notepad, '_write', side_effect=OSError('disk')):
            for body in ({'op': 'drop_image', 'id': note['id'], 'name': name}, {'op': 'delete', 'id': note['id']}):
                with self.assertRaises(OSError):
                    notepad.act(body)
                self.assertTrue((self.images / name).exists())
            with self.assertRaises(OSError):  # a new picture whose note did not save goes too
                notepad.act({'op': 'add_image', 'id': note['id'], 'image': url})
        self.assertEqual([p.name for p in self.images.iterdir()], [name])

    def test_an_unreadable_notepad_is_not_written_over(self):
        notepad.act({'op': 'add', 'text': '原来的'})
        file = self.images.parent / 'notes.json'
        file.write_text('[{"id": "a", "text": "原来的"', encoding='utf-8')  # cut off mid-way
        for body in ({}, {'op': 'add', 'text': '新的'}):
            with self.assertRaises(RuntimeError):
                notepad.act(body)
        self.assertEqual(file.read_text(encoding='utf-8'), '[{"id": "a", "text": "原来的"')

    def test_member_file_tools_refuse_the_notepad(self):
        from memorynet.gpt_tools import _secret
        from memorynet.paths import APP_DATA
        self.assertTrue(_secret((APP_DATA / 'notepad' / 'notes.json').resolve()))
        self.assertTrue(_secret((APP_DATA / 'notepad' / 'images' / 'a.png').resolve()))
        self.assertFalse(_secret((APP_DATA / 'notepad-other').resolve()))


if __name__ == '__main__':
    unittest.main()
