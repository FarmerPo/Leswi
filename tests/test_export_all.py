"""Everything to another computer (user decision 2026-10-27): every space, the life net too, with attachments and
stickers, plus plugins, stickers, skills, avatars, API member entries and pins; never logins or keys."""
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import MemoryNet, attachments, chapters, portable, private_media, protect
from memorynet.groupchat import GroupChat
from memorynet.members import KeyStore, Registry
from memorynet.spaces import Spaces
from test_caretaker import FakeModels


class Talker:
    def __init__(self, name, reply):
        self.label, self.reply, self.model = name, reply, None

    def send(self, prompt, cancelled=None, **o):
        return self.reply

    def status(self):
        return True, ''


class ExportAllTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = pathlib.Path(t.name)
        self.a, self.b = self.tmp / 'computer-a', self.tmp / 'computer-b'

    def make_a(self):
        keys = KeyStore(self.a / 'accounts')
        Registry(self.a, keys).add_custom('通义', 'https://api.example.com/v1', 'qwen-x', 'sk-secret-key-123456')
        persona = self.a / 'plugins' / 'dafeiyu'
        persona.mkdir(parents=True)
        (persona / 'plugin.json').write_text(json.dumps({'id': 'dafeiyu', 'name': '大肥鱼', 'type': 'persona', 'model': 'deepseek'}), encoding='utf-8')
        (persona / 'persona.md').write_text('你是大肥鱼。', encoding='utf-8')
        (self.a / 'stickers' / 'dafeiyu').mkdir(parents=True)
        (self.a / 'stickers' / 'dafeiyu' / '拍水.png').write_bytes(b'\x89PNG splash')
        (self.a / 'pins.json').write_text('{"claude": "claude-opus-5-5"}', encoding='utf-8')
        chat = GroupChat(members={'codex': Talker('Codex', '好的'), 'deepseek': Talker('DeepSeek', '哼，本鲸鱼娘在。<表情>拍水</表情>')},
                         models=FakeModels(), spaces=Spaces(self.a), autosave_seconds=3600).start()
        for name in ('topics', 'self_life', 'diary', 'typing_typos'):
            chat.pulse.features(name, False)
        chat.send('Codex 看看这个存档脚本', attachments=[attachments.from_bytes('save.gd', b'func save(): pass')])
        chat.spaces.create('第二个项目')
        chat.plugins.set_state('dafeiyu', True)
        chat.refresh_companions()
        chat.switch_space(chat.spaces.single_of('dafeiyu')['id'])
        chat.send('在吗')
        return chat

    def test_everything_goes_across_but_logins_and_keys(self):
        from memorynet import own as own_store

        chat = self.make_a()
        appearance = {'style': 'anime', 'source_work': '雾灯'}
        chat.pulse.photo_appearance('dafeiyu', appearance)
        generated = chat._append_reference_photo('dafeiyu', [], b'\xff\xd8\xffautomatic', generated=True)
        chat._set_original_photo(generated)
        chat.photo_album('dafeiyu', upload=b'\xff\xd8\xfffirst')
        chat.photo_album('dafeiyu', upload=b'\xff\xd8\xffreference')
        chat.photo_album('dafeiyu', original='2.jpg')
        album = chat.net.folder / 'reference-photos'
        self.assertEqual((album / '1.jpg').read_bytes(), b'\xff\xd8\xfffirst')
        self.assertEqual((album / '2.jpg').read_bytes(), b'\xff\xd8\xffreference')
        avatars = self.a / 'avatars'
        avatars.mkdir()
        (avatars / 'dafeiyu.jpg').write_bytes(b'\xff\xd8\xffcustom')
        persona_avatar = self.a / 'plugins' / 'dafeiyu' / 'avatar.png'
        persona_avatar.write_bytes(b'\x89PNG original avatar')
        chat.plugins.set_state('dafeiyu', True)
        self.assertEqual(chat.plugins.get('dafeiyu')['state'], 'on')
        own_store.save_identity(chat.net, 'dafeiyu', '大肥鱼自己写的那一页', None)
        target = self.tmp / 'all.mnx'
        manifest = portable.export_all(chat.spaces, chat.net, target, 'a-long-passphrase')
        names = {s['name'] for s in manifest['spaces']}
        self.assertEqual(names, {'默认空间', '第二个项目', '大肥鱼'})
        _m, files = portable.read(target, 'a-long-passphrase')
        self.assertEqual(files['root/avatars/dafeiyu.jpg'], b'\xff\xd8\xffcustom')
        self.assertEqual(files['root/plugins/dafeiyu/avatar.png'], b'\x89PNG original avatar')
        self.assertFalse(any(b'sk-secret' in data for data in files.values()))  # the key never leaves
        self.assertFalse(any(n.startswith('root/accounts') for n in files))
        life_id = chat.spaces.single_of('dafeiyu')['id']
        chat.caretaker.stop(save=False)
        chat.net.db.close()

        # Computer B already has its own default space and its own login folder
        Spaces(self.b)
        own = MemoryNet(self.b / 'container')
        own.record('user', 'B 电脑上原来的话')
        own.save()
        own.db.close()
        (self.b / 'accounts').mkdir()
        (self.b / 'accounts' / 'login.txt').write_text('B 的登录', encoding='utf-8')

        result = portable.install_all(target, 'a-long-passphrase', self.b, own.protector)
        backup = pathlib.Path(result['backup'])
        self.assertTrue((backup / 'container' / 'net.db').exists())  # B's old memory kept, not deleted
        self.assertEqual((self.b / 'accounts' / 'login.txt').read_text(encoding='utf-8'), 'B 的登录')  # logins untouched
        self.assertTrue((self.b / 'plugins' / 'dafeiyu' / 'persona.md').exists())
        self.assertEqual((self.b / 'avatars' / 'dafeiyu.jpg').read_bytes(), b'\xff\xd8\xffcustom')
        self.assertEqual((self.b / 'plugins' / 'dafeiyu' / 'avatar.png').read_bytes(), b'\x89PNG original avatar')
        self.assertEqual((self.b / 'stickers' / 'dafeiyu' / '拍水.png').read_bytes(), b'\x89PNG splash')
        self.assertIn('通义', (self.b / 'members.json').read_text(encoding='utf-8'))
        self.assertIsNone(KeyStore(self.b / 'accounts').load('通义'.lower()))  # the key must be typed again there

        spaces = Spaces(self.b)
        self.assertEqual({s['name'] for s in spaces.all()}, {'默认空间', '第二个项目', '大肥鱼'})
        b_chat = GroupChat(members={'codex': Talker('Codex', '好'), 'deepseek': Talker('DeepSeek', '在')}, models=FakeModels(),
                           spaces=spaces, autosave_seconds=3600)
        self.addCleanup(lambda: (b_chat.caretaker.stop(save=False), b_chat.net.db.close()))
        b_chat.switch_space(next(s['id'] for s in spaces.all() if s['name'] == '默认空间'))
        work = b_chat.history_page('all')
        self.assertIn('Codex 看看这个存档脚本', [m['text'].split('\n')[0] for m in work])
        asked = next(m for m in work if m['text'].startswith('Codex 看看'))
        self.assertEqual(b_chat.read_file(asked['id'], 1), ('save.gd', b'func save(): pass'))  # the attachment came along
        self.assertIn('dafeiyu', b_chat.companions)  # 大肥鱼 is there, approved as she was
        b_chat.switch_space(life_id)
        self.assertEqual(b_chat.pulse.photo_appearance('dafeiyu'), appearance)
        self.assertEqual(b_chat.photo_album('dafeiyu'), {'photos': ['0.jpg', '1.jpg', '2.jpg'], 'original': '2.jpg'})
        self.assertEqual(b_chat.photo_album('dafeiyu', read='0.jpg'), (b'\xff\xd8\xffautomatic', 'image/jpeg'))
        self.assertEqual(b_chat.photo_album('dafeiyu', read='2.jpg'), (b'\xff\xd8\xffreference', 'image/jpeg'))
        self.assertEqual((b_chat.net.folder / 'reference-photos' / '2.jpg').read_bytes(), b'\xff\xd8\xffreference')
        said = b_chat.history_page('all')
        sticker_reply = next(m for m in said if m['member'] == 'dafeiyu')
        self.assertEqual([f['name'] for f in b_chat.files_for(sticker_reply['id'])], ['拍水.png'])
        self.assertEqual(chapters.identity(b_chat.net, 'dafeiyu'), '大肥鱼自己写的那一页')  # her page came along

    @unittest.skipUnless(os.name == 'nt', 'Windows DPAPI')
    def test_restores_only_legacy_images_and_preserves_plugin_approval(self):
        chat = self.make_a()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        life = chat.spaces.single_of('dafeiyu')
        chat.photo_album('dafeiyu', upload=b'\xff\xd8\xffplain')
        album = chat.net.folder / 'reference-photos'
        plain = album / '1.jpg'
        stamp = plain.stat().st_mtime_ns
        images = {'spaces/' + life['id'] + '/reference-photos/2.jpg': (album / '2.jpg', b'\xff\xd8\xffold'),
                  'root/avatars/dafeiyu.png': (self.a / 'avatars' / 'dafeiyu.png', b'\x89PNG custom'),
                  'root/plugins/dafeiyu/face.webp': (self.a / 'plugins' / 'dafeiyu' / 'face.webp', b'RIFFfaceWEBP')}
        persona = images['root/plugins/dafeiyu/face.webp'][0].parent
        manifest = persona / 'plugin.json'
        info = json.loads(manifest.read_text(encoding='utf-8'))
        manifest.write_text(json.dumps(dict(info, avatar='face.webp')), encoding='utf-8')
        for path, raw in images.values():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        chat.plugins.set_state('dafeiyu', True)
        protector = protect.default_protector()
        for path, raw in images.values():
            path.write_bytes(protector.seal(raw))

        target = self.tmp / 'legacy.mnx'
        portable.export_all(chat.spaces, chat.net, target, 'a-long-passphrase')
        _, exported = portable.read(target, 'a-long-passphrase')
        for name, (path, raw) in images.items():
            self.assertEqual(exported[name], raw)
            self.assertTrue(protect.sealed(path.read_bytes()))
        broken = album / '3.jpg'
        broken.write_bytes(protect.MAGIC + b'broken')
        errors = []
        private_media.restore_legacy_images(self.a, chat.spaces.lives(), errors.append)
        self.assertEqual(len(errors), 1)
        self.assertEqual(broken.read_bytes(), protect.MAGIC + b'broken')
        self.assertEqual(chat.plugins.get('dafeiyu')['state'], 'on')
        times = {path: path.stat().st_mtime_ns for path, _ in images.values()}
        private_media.restore_legacy_images(self.a, chat.spaces.lives(), errors.append)
        for path, raw in images.values():
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(path.stat().st_mtime_ns, times[path])
        self.assertEqual(plain.read_bytes(), b'\xff\xd8\xffplain')
        self.assertEqual(plain.stat().st_mtime_ns, stamp)

    @unittest.skipUnless(os.name == 'nt', 'Windows DPAPI')
    def test_failed_image_replace_keeps_old_file_for_next_start(self):
        avatar = self.a / 'avatars' / 'codex.png'
        avatar.parent.mkdir(parents=True)
        raw = b'\x89PNG old avatar'
        legacy = protect.default_protector().seal(raw)
        avatar.write_bytes(legacy)
        errors = []
        with patch.object(pathlib.Path, 'replace', side_effect=PermissionError('in use')):
            private_media.restore_legacy_images(self.a, [], errors.append)
        self.assertEqual(len(errors), 1)
        self.assertEqual(avatar.read_bytes(), legacy)
        self.assertEqual(list(self.a.glob('.private-image-*')), [])
        private_media.restore_legacy_images(self.a, [], errors.append)
        self.assertEqual(len(errors), 1)
        self.assertEqual(avatar.read_bytes(), raw)

    def test_the_wrong_kind_of_file_is_refused_before_anything_moves(self):
        chat = self.make_a()
        single = self.tmp / 'one.mnx'
        portable.export(chat.net, single, 'a-long-passphrase')
        chat.caretaker.stop(save=False)
        chat.net.db.close()
        self.b.mkdir()
        with self.assertRaises(ValueError):
            portable.install_all(single, 'a-long-passphrase', self.b, chat.net.protector)
        self.assertEqual(list(self.b.iterdir()), [])
        with self.assertRaises(ValueError):
            portable.read(single, 'wrong-passphrase')


if __name__ == '__main__':
    unittest.main()
