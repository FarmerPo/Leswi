"""Sidebar summaries/preferences tested only with temporary, synthetic chats."""
import pathlib
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from memorynet import chapters, sidebar_preview, web
from memorynet.net import MemoryNet
from memorynet.spaces import Spaces


class SidebarPreviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.net = MemoryNet(self.root / 'chat')
        self.addCleanup(self.net.close)

    def test_visible_messages_and_private_drafts(self):
        oid = self.net.record('user', '第一句\n下一行')
        self.assertEqual(sidebar_preview.latest(self.net)['preview'], '第一句 下一行')
        self.net.record('ai', '不该出现在侧栏的草稿', member='a', session=chapters.PRIVATE)
        self.assertEqual(sidebar_preview.latest(self.net)['preview'], '第一句 下一行')
        self.assertEqual(self.net.db.execute('SELECT count(*) FROM access_log').fetchone()[0], 0)

    def test_hidden_delivery_never_leaks_and_partial_delivery_changes_preview(self):
        self.net.record('user', '等你回复')
        oid = self.net.record('ai', '还没有递出的后半句', member='a',
                              life_delivery={'parts': ['已递出的第一句', '没递出的第二句'], 'shown': 0, 'due': 0})
        self.assertEqual(sidebar_preview.latest(self.net)['preview'], '等你回复')
        self.net.move_life_delivery(oid, 1, 0, 'waiting')
        self.assertEqual(sidebar_preview.latest(self.net)['preview'], '已递出的第一句')
        self.assertNotIn('第二句', sidebar_preview.latest(self.net)['preview'])

    def test_picture_and_attachment_placeholders(self):
        oid = self.net.record('user', '请看附件。\n（附件：照片.png）')
        folder = self.net.folder / 'attachments'
        folder.mkdir()
        (folder / f'{oid}_1_照片.png.mna').write_bytes(b'test-only')
        self.assertEqual(sidebar_preview.latest(self.net)['preview'], '【图片】')
        self.net.record('ai', '照片发给你', member='a')
        gallery = SimpleNamespace(for_reply=lambda _: [{'id': 1}])
        self.assertEqual(sidebar_preview.latest(self.net, gallery)['preview'], '【图片】')
        oid = self.net.record('user', '请看附件。')
        (folder / f'{oid}_1_说明.txt.mna').write_bytes(b'test-only')
        self.assertEqual(sidebar_preview.latest(self.net)['preview'], '【附件】')

    def test_closed_space_preview_is_read_only_and_cached_then_invalidated(self):
        spaces = Spaces(self.root / 'spaces')
        space = spaces.create('单聊', 'life', life='single', members=['a'])
        other = MemoryNet(spaces.folder(space['id']))
        other.record('ai', '上一次的回复', member='a')
        other.close()
        chat = SimpleNamespace(spaces=spaces, net=self.net)
        app = SimpleNamespace(open_room=lambda _: None)
        folder = spaces.folder(space['id'])
        before = {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob('*') if p.is_file()}
        self.assertEqual(sidebar_preview.for_space(app, chat, space)['preview'], '上一次的回复')
        with patch.object(sidebar_preview, 'MemoryNet', side_effect=AssertionError('cache miss')):
            self.assertEqual(sidebar_preview.for_space(app, chat, space)['preview'], '上一次的回复')
        after = {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob('*') if p.is_file()}
        # SQLite may create shared-memory helper files on a read-only connection; content stays untouched.
        self.assertEqual({k: v for k, v in after.items() if not k.endswith(('-wal', '-shm'))},
                         {k: v for k, v in before.items() if not k.endswith(('-wal', '-shm'))})
        other = MemoryNet(folder)
        other.record('user', '刚刚的新消息')
        other.close()
        self.assertEqual(sidebar_preview.for_space(app, chat, space)['preview'], '刚刚的新消息')

    def test_unopened_empty_chat_does_not_create_container(self):
        spaces = Spaces(self.root / 'spaces')
        space = spaces.create('空单聊', 'life', life='single', members=['a'])
        chat = SimpleNamespace(spaces=spaces, net=self.net)
        self.assertEqual(sidebar_preview.for_space(SimpleNamespace(open_room=lambda _: None), chat, space), sidebar_preview.EMPTY)
        self.assertFalse(spaces.folder(space['id']).exists())

    def test_order_persists_without_changing_other_preferences_and_rejects_bad_inputs(self):
        app = SimpleNamespace(attention_lock=threading.RLock())
        with patch.object(web, 'data_dir', return_value=self.root):
            web.WebApp.attention_settings(app, {'life_hidden': True, 'theme': 'light'})
            got = web.WebApp.attention_settings(app, {'work_space_order': ['b', 'default', 'a']})
            self.assertEqual(got['work_space_order'], ['b', 'default', 'a'])
            self.assertTrue(got['life_hidden'])
            self.assertEqual(web.WebApp.attention_settings(app)['theme'], 'light')
            for bad in ('b,a', ['a', 'a'], [True], [''], [None], [1], {}):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    web.WebApp.attention_settings(app, {'work_space_order': bad})
            self.assertEqual(web.WebApp.attention_settings(app)['work_space_order'], ['b', 'default', 'a'])

    def test_new_logo_is_vector_and_desktop_icons_have_multiple_sizes(self):
        import struct
        assets = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui'
        svg = (assets / 'icon.svg').read_text(encoding='utf-8')
        self.assertNotIn('base64', svg)
        self.assertEqual(svg.count('<path '), 2)
        self.assertIn('<circle', svg)
        ico = (assets / 'icon.ico').read_bytes()
        self.assertEqual(struct.unpack('<HHH', ico[:6]), (0, 1, 8))
        self.assertEqual(struct.unpack('>II', (assets / 'icon.png').read_bytes()[16:24]), (256, 256))
