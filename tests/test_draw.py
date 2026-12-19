"""Drawing in the group chat: who draws, where the pictures go, and using them again."""
import http.client
import json
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import modes, paths, web
from memorynet.attachments import Attachment
from memorynet.connectors import CLIConnector
from memorynet.groupchat import GroupChat
from memorynet.spaces import Spaces
from test_attachments import PNG
from test_caretaker import FakeModels
import test_attachments as attachment_helpers
from test_groupchat import FakeMember

Seeing = attachment_helpers.ChatTests.Seeing  # a member that also takes pictures

ALL = ['codex', 'claude', 'gpt']


class Drawer(FakeMember):
    can_draw = True

    def send(self, prompt, cancelled=None, images=(), drawn=None):
        self.images, self.drawn_asked = list(images), drawn is not None
        if drawn is not None:
            drawn.append(('image-1.png', PNG, 'png'))
        return super().send(prompt, cancelled)


# A drawing round starts only from the 画图 card (user decision 2026-11-10): these tests ask for one that way.
DRAW = {'way': ('draw', ['codex'])}


class RuleTests(unittest.TestCase):
    def test_codex_draws_in_its_restricted_sandbox_with_image_generation(self):
        args = ' '.join(CLIConnector('codex').args('out.txt', draw=True))
        self.assertIn('--sandbox read-only -c features.image_generation=true', args)  # only draws: nothing to write
        self.assertNotIn('danger-full-access', args)
        self.assertIn('read-only', CLIConnector('codex').args('out.txt'))
        self.assertTrue(CLIConnector('codex').can_draw)
        self.assertFalse(CLIConnector('claude').can_draw)

    def test_pictures_are_taken_from_codexs_own_folder_and_its_copy_removed(self):
        import time
        with tempfile.TemporaryDirectory() as d:
            old = pathlib.Path(d) / 'from-before'
            old.mkdir()
            (old / 'mine.png').write_bytes(PNG)
            time.sleep(1.2)
            since = time.time()
            for name in ('session-a', 'session-b'):  # e.g. three drawn at once: one folder each
                (pathlib.Path(d) / name).mkdir()
                (pathlib.Path(d) / name / 'exec-1.png').write_bytes(PNG)
            drawn = CLIConnector.take_drawn(since, [], root=d)
            self.assertEqual([n for n, _, _ in drawn], ['image-1.png', 'image-2.png'])
            self.assertEqual(sorted(p.name for p in pathlib.Path(d).iterdir()), ['from-before'])  # the user's own stay

    def test_concurrent_cli_calls_take_only_their_own_thread_pictures(self):
        import concurrent.futures
        import os
        from unittest.mock import patch
        from memorynet import connectors
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            shim = root / 'codex.cmd'
            shim.write_text(f'@"{sys.executable}" "{pathlib.Path(__file__).with_name("fake_cli.py")}" codex %*\r\n', encoding='utf-8')
            with patch.dict(os.environ, CODEX_HOME=str(root / 'codex-home'), FAKE_CLI_LOG=str(root / 'log.json')), \
                    patch.object(paths, 'APP_DATA', root / 'appdata'):
                def call(session, chat=False):
                    pictures = []
                    connector = CLIConnector('codex', exe=str(shim), timeout=30)
                    options = {'collected' if chat else 'drawn': pictures}
                    connector.send('SESSION_DRAW:' + session, **options)
                    return pictures
                # A chat-tool call and an explicit drawing overlap, in separate connector instances (rooms).
                with concurrent.futures.ThreadPoolExecutor(2) as pool:
                    a = pool.submit(call, 'session-a', True)
                    b = pool.submit(call, 'session-b')
                    self.assertEqual([raw for _, raw, _ in a.result(timeout=20)], [b'\xff\xd8\xffsession-a'])
                    self.assertEqual([raw for _, raw, _ in b.result(timeout=20)], [b'\xff\xd8\xffsession-b'])
                self.assertEqual(list((root / 'codex-home' / 'generated_images').iterdir()), [])
                # A direct caller without a destination must leave its generated copy intact.
                CLIConnector('codex', exe=str(shim), timeout=30).send('SESSION_DRAW:unclaimed')
                unclaimed = list((root / 'codex-home' / 'generated_images').glob('*/exec.jpg'))
                self.assertEqual(len(unclaimed), 1)
                self.assertEqual(unclaimed[0].read_bytes(), b'\xff\xd8\xffunclaimed')
                # Missing/unsafe session ids must never fall back to scanning another call's folder.
                untouched = root / 'codex-home' / 'generated_images' / 'other-call'
                untouched.mkdir()
                (untouched / 'exec.png').write_bytes(PNG)
                self.assertEqual(CLIConnector.take_drawn(0, [], root=untouched.parent, sessions=[]), [])
                self.assertEqual(CLIConnector.take_drawn(0, [], root=untouched.parent, sessions=['../other-call']), [])
                self.assertTrue((untouched / 'exec.png').exists())

    def test_pictures_are_collected_from_the_drawing_folder(self):
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / 'image-1.png').write_bytes(PNG)
            (pathlib.Path(d) / 'notes.txt').write_text('x')
            drawn = []
            CLIConnector.collect_drawn(pathlib.Path(d), drawn)
            self.assertEqual(drawn, [('image-1.png', PNG, 'png')])


class WebDrawer(FakeMember):
    """Stands in for GPT drawing through the ChatGPT website."""
    draw_on_web = True

    def send(self, prompt, cancelled=None, images=(), drawn=None, brief=None):
        self.brief, self.images = brief, list(images)
        if drawn is not None:
            drawn.append(('chatgpt-1.png', PNG, 'png'))
            return '画好了。'
        return super().send(prompt, cancelled)


class EngineTests(unittest.TestCase):
    def test_gpt_draws_on_the_website_when_chosen_with_only_the_request(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        codex, gpt = Drawer('codex', reply='Codex 画好了'), WebDrawer('gpt')
        chat = GroupChat(members={'codex': codex, 'gpt': gpt}, models=FakeModels(), spaces=Spaces(pathlib.Path(t.name)), autosave_seconds=3600)
        chat.gallery.thumbnailer = lambda raw: b'T'
        chat.start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        self.assertEqual(list(chat.send('画一条白龙', **DRAW)), ['codex'])
        chat.gallery.close_open()
        chat.set_draw_engine('gpt_web')
        self.assertEqual(chat.draw_engine(), 'codex')  # switched off (bot check, account risk): still Codex
        from unittest.mock import patch
        from memorynet import pictures
        patch.object(pictures, 'GPT_WEB_ENABLED', True).start()
        self.addCleanup(patch.stopall)
        self.assertEqual(list(chat.send('画一条白龙', way=('draw', ['gpt']))), ['gpt'])
        self.assertEqual(gpt.brief, '画一条白龙')  # the website gets the request, not Leswi's prompt
        self.assertEqual(list(chat.send('角改成金色', way=('draw', ['gpt']))), ['gpt'])
        self.assertEqual(gpt.brief, '这是对上一版的修改（参考图就是上一版）。之前的要求：画一条白龙。这次的修改：角改成金色')
        self.assertEqual(gpt.images[0][1], PNG)  # the previous version goes along as the reference
        self.assertIn('chatgpt-1.png', [i['name'] for i in chat.gallery.all()])
        with self.assertRaises(ValueError):
            chat.set_draw_engine('nobody')


class SeveralAtOnceTests(unittest.TestCase):
    def test_how_many(self):
        cases = {'画一张猫': 1, '画三张让我挑': 3, '来几张森林背景': 3, '出 2 版': 2, '画三种风格的按钮': 3,
                 '画两只猫在一起': 1, '画十张': 4, '画一条龙': 1}
        for text, n in cases.items():
            with self.subTest(text=text):
                self.assertEqual(modes.draw_count(text), n)

    def test_they_really_run_at_the_same_time_with_a_short_prompt(self):
        import threading
        barrier = threading.Barrier(3, timeout=5)  # three calls one after another could never pass this

        class Parallel(Drawer):
            def send(self, prompt, cancelled=None, images=(), drawn=None):
                if drawn is not None:
                    barrier.wait()
                return super().send(prompt, cancelled, images, drawn)

        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        codex = Parallel('codex', reply='画好了')
        chat = GroupChat(members={'codex': codex, 'claude': FakeMember('claude')}, models=FakeModels(),
                         spaces=Spaces(pathlib.Path(t.name)), autosave_seconds=3600)
        chat.gallery.thumbnailer = lambda raw: b'T'
        chat.start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        chat.send('先聊一句：主角叫阿肥，是一只橘猫')
        result = chat.send('画三张阿肥的头像让我挑', **DRAW)['codex']
        self.assertEqual(result['text'], '同时画了 3 张，挑一张喜欢的。')
        self.assertEqual(sorted(i['version'] for i in chat.gallery.all()), [1, 2, 3])
        prompts = codex.prompts[-3:]
        self.assertEqual(sorted(p.count('[同时画多张] 这是同时画的第') for p in prompts), [1, 1, 1])
        self.assertTrue(all('[画图]' in p and '主角叫阿肥' in p for p in prompts))  # the last few lines come along
        for absent in ('<记忆>', '[规则]', '需要更多记忆时'):  # no notes, rules or fetching in a drawing round
            self.assertFalse(any(absent in p for p in prompts), absent)


class ChatTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.events = []
        self.drawer = Drawer('codex', reply='画好了：一只坐在草地上的橘猫。')
        self.chat = GroupChat(members={'codex': self.drawer, 'claude': Seeing('claude', reply='好看')}, models=FakeModels(),
                              spaces=Spaces(pathlib.Path(t.name)), autosave_seconds=3600, on_event=lambda k, d: self.events.append((k, d)))
        self.chat.gallery.thumbnailer = lambda raw: b'THUMB'
        self.chat.start()
        self.addCleanup(lambda: (self.chat.caretaker.stop(save=False), self.chat.net.db.close()))

    def test_a_drawing_round_keeps_the_picture_with_the_reply(self):
        results = self.chat.send('画一张橘猫', attachments=[Attachment('参考.png', PNG, 'png')], **DRAW)
        self.assertEqual(list(results), ['codex'])
        self.assertTrue(self.drawer.drawn_asked)
        self.assertEqual(self.drawer.images, [('参考.png', PNG, 'png')])  # the reference picture reaches the drawer
        self.assertIn('[画图]', self.drawer.prompts[-1])
        self.assertIn('不要运行任何命令', self.drawer.prompts[-1])  # Codex only draws; Leswi takes the picture
        reply_id = results['codex']['id']
        kept = self.chat.gallery.for_reply(reply_id)                 # in the gallery, not in the memory
        self.assertEqual([(i['name'], i['version']) for i in kept], [('image-1.png', 1)])
        self.assertEqual(self.chat.gallery.picture(kept[0]['id'])[0], PNG)
        self.assertEqual(self.chat.files_for(reply_id), [])
        self.assertTrue(self.chat.transcript()[-1][1].endswith('（画了 1 张图，在画廊里）'))  # the conversation knows a picture was made
        self.assertTrue(next(d for k, d in self.events if k == 'reply')['drew'])

    def test_drawing_words_alone_start_no_drawing(self):
        # User decision 2026-11-10: the one asked answers and, if she thinks a picture is wanted, asks with the card
        for text in ('@Codex 画一张橘猫', 'Codex 生成一个头像', '画一张橘猫'):
            with self.subTest(text=text):
                self.chat.send(text)
                self.assertFalse(self.drawer.drawn_asked)
                self.assertNotIn('[画图] 用户要你画图', self.drawer.prompts[-1])
        self.assertEqual(self.chat.gallery.all(), [])
        self.assertNotIn('draw', [d.get('way') for k, d in self.events if k == 'user'])

    def test_the_window_shows_reuses_and_serves_pictures(self):
        # Do not reuse the running user's saved window port or its authorization token.
        window = self.enterContext(tempfile.TemporaryDirectory(prefix='leswi-draw-window-'))
        self.enterContext(patch.object(web, 'data_dir', return_value=pathlib.Path(window)))
        app = web.WebApp(self.chat)
        app.serve()
        self.addCleanup(app.server.server_close)
        self.addCleanup(app.server.shutdown)
        self.chat.send('画一张橘猫', **DRAW)
        item = app.messages()[-1]
        picture = item['gallery'][0]
        self.assertEqual((picture['name'], picture['version'], picture['days_left']), ('image-1.png', 1, 30))
        conn = http.client.HTTPConnection('127.0.0.1', app.server.server_port, timeout=5)
        self.addCleanup(conn.close)
        conn.request('GET', picture['url'], headers={'Host': f'127.0.0.1:{app.server.server_port}'})
        r = conn.getresponse()
        self.assertEqual((r.status, r.getheader('Content-Type'), r.read()), (200, 'image/png', PNG))
        self.assertTrue(app.act('gallery', {'do': 'favorite', 'id': picture['id'], 'on': True})['item']['favorite'])
        again = app.act('gallery', {'do': 'reuse', 'id': picture['id']})
        self.assertEqual((again['name'], again['kind']), ('image-1.png', 'png'))
        q = app.hub.subscribe(app.hub.seq)
        app.act('send', {'text': 'Claude 看看这张', 'attachments': [again['id']]})
        seen = []
        while not any(e['kind'] == 'done' for e in seen):
            seen.append(q.get(timeout=10))
        user_event = next(e['data'] for e in seen if e['kind'] == 'user')
        self.assertEqual(user_event['files'][0]['name'], 'image-1.png')  # shown in the user's own bubble too
        self.assertEqual(self.chat.members['claude'].prompts[-1].count('[附图：image-1.png'), 1)


if __name__ == '__main__':
    unittest.main()
