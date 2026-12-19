"""Photo persistence and user broadcasts, with disposable data and an isolated HTTP server."""
import base64
import http.client
import json
import pathlib
import re
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from memorynet import homecall, homenet, web, yard_layout


PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a4mQAAAAASUVORK5CYII=')
# A header fixture tests byte preservation, not playable video or a real camera capture.
VIDEO = b'\x1a\x45\xdf\xa3isolated-video-fixture'


def capture(frame=None):
    body = {'png': 'data:image/png;base64,' + base64.b64encode(PNG).decode(),
            'video': 'data:video/webm;codecs=vp9;base64,' + base64.b64encode(VIDEO).decode()}
    if frame is not None:
        body['frame'] = frame
    return json.dumps(body).encode()


class YardPhotoHTTPTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-photo-backend-')
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name) / 'data'
        patcher = patch.object(web, 'data_dir', return_value=self.folder)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = object.__new__(web.WebApp)
        self.app.token = 'isolated-photo-test'
        self.app.serve()
        self.addCleanup(self.app.server.server_close)
        self.addCleanup(self.app.server.shutdown)

    def call(self, method, path='/api/yard/photos', body=None, token=True, host='127.0.0.1', headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.app.server.server_port, timeout=5)
        try:
            given = {'Host': host, **(headers or {})}
            if token:
                given['X-Leswi-Token'] = self.app.token
            conn.request(method, path, body=body, headers=given)
            response = conn.getresponse()
            kind, raw = response.getheader('Content-Type'), response.read()
            return response.status, json.loads(raw) if 'application/json' in kind else raw
        finally:
            conn.close()

    def test_save_list_hang_and_restart_preserve_both_plain_media_files(self):
        self.assertEqual(self.call('GET'), (200, {'photos': []}))
        status, first = self.call('POST', body=capture('photo-1'))
        self.assertEqual(status, 200)
        self.assertEqual(first['frame'], 'photo-1')
        self.assertEqual(self.call('GET', first['png']), (200, PNG))
        self.assertEqual(self.call('GET', first['video']), (200, VIDEO))
        _, second = self.call('POST', body=capture())
        self.assertIsNone(second['frame'])
        status, hung = self.call('POST', '/api/yard/photos/hang',
                                json.dumps({'id': second['id'], 'frame': 'photo-1'}).encode())
        self.assertEqual(status, 200)
        self.assertEqual(hung['frame'], 'photo-1')
        # No in-memory store: a new application object sees the same album and bytes.
        restarted = object.__new__(web.WebApp)
        photos = yard_layout.photos(restarted.home_data_dir())['photos']
        self.assertEqual({p['id']: p['frame'] for p in photos}, {first['id']: None, second['id']: 'photo-1'})
        self.assertEqual(list((self.folder / 'yard-photos').glob('*.png'))[0].read_bytes(), PNG)
        self.assertTrue(all(p.read_bytes() == VIDEO for p in (self.folder / 'yard-photos').glob('*.webm')))
        self.assertEqual(self.call('GET', first['png']), (200, PNG))
        yard_layout.save(self.folder, b'{"items":[]}')
        yard_layout.reset(self.folder, b'{}')
        self.assertEqual(yard_layout.photos(self.folder)['photos'], photos)

    def test_photo_routes_keep_token_host_size_and_path_checks(self):
        _, saved = self.call('POST', body=capture('photo-1'))
        for method, path, body in [('GET', '/api/yard/photos', None), ('POST', '/api/yard/photos', capture()),
                                   ('GET', saved['png'], None), ('GET', saved['video'], None),
                                   ('POST', '/api/yard/photos/hang', b'{}')]:
            self.assertEqual(self.call(method, path, body, token=False)[0], 403)
            self.assertEqual(self.call(method, path, body, host='evil.example')[0], 403)
        self.assertEqual(self.call('POST', headers={'Content-Length': str(yard_layout.PHOTO_MAX_BYTES + 1)})[0], 413)
        for path in ['/api/yard/photos/../png', '/api/yard/photos/' + '0' * 32 + '/png',
                     '/api/yard/photos/' + saved['id'] + '/../../yard-layout.json']:
            self.assertNotEqual(self.call('GET', path)[0], 200)
        before = self.call('GET')[1]
        self.assertEqual(self.call('POST', '/api/yard/photos/hang',
                                   json.dumps({'id': '0' * 32, 'frame': 'photo-1'}).encode())[0], 400)
        self.assertEqual(self.call('GET')[1], before)

    def test_invalid_upload_and_failed_write_leave_no_partial_photo(self):
        for raw in [b'null', b'[]', b'{', b'{}', b'\xff', b'{"png":"a","png":"b"}',
                    json.dumps({'png': 'data:image/png;base64,bm90LXBuZw==',
                                'video': 'data:video/webm;base64,AAAA'}).encode(),
                    capture('../source')]:
            self.assertEqual(self.call('POST', body=raw)[0], 400)
        self.assertEqual(self.call('GET'), (200, {'photos': []}))
        with patch.object(yard_layout.pathlib.Path, 'write_bytes', side_effect=OSError('write failed')):
            self.assertEqual(self.call('POST', body=capture())[0], 400)
        self.assertEqual(self.call('GET'), (200, {'photos': []}))
        self.assertEqual(list((self.folder / 'yard-photos').glob('*.png')), [])
        self.assertEqual(list((self.folder / 'yard-photos').glob('*.webm')), [])

    def test_missing_browser_recording_saves_the_photo_without_claiming_a_video(self):
        for value in (None, '', 'omitted'):
            with self.subTest(video=value):
                body = json.loads(capture('common-1'))
                if value == 'omitted':
                    del body['video']
                else:
                    body['video'] = value
                status, photo = self.call('POST', body=json.dumps(body).encode())
                self.assertEqual(status, 200)
                self.assertIsNone(photo['video'])
                self.assertEqual(self.call('GET', photo['png']), (200, PNG))
                self.assertEqual(photo['frame'], 'common-1')
                self.assertEqual(list((self.folder / 'yard-photos').glob('*.webm')), [])
                restarted = object.__new__(web.WebApp)
                kept = yard_layout.photos(restarted.home_data_dir())['photos']
                self.assertEqual(next(p for p in kept if p['id'] == photo['id']), photo)
                status, hung = self.call('POST', '/api/yard/photos/hang',
                                        json.dumps({'id': photo['id'], 'frame': 'other-frame'}).encode())
                self.assertEqual(status, 200)
                self.assertIsNone(hung['video'])
                self.assertIsNone(next(p for p in hung['photos'] if p['id'] == photo['id'])['video'])
                status, error = self.call('GET', '/api/yard/photos/' + photo['id'] + '/video')
                self.assertEqual(status, 400)
                self.assertEqual(error['error'], '这张照片没有录像。')

    def test_optional_video_still_rejects_invalid_nonempty_data(self):
        for video in (False, [], 1, 'not-webm', 'data:video/webm;base64,'):
            with self.subTest(video=video):
                body = json.loads(capture())
                body['video'] = video
                self.assertEqual(self.call('POST', body=json.dumps(body).encode())[0], 400)
        self.assertEqual(self.call('GET'), (200, {'photos': []}))

    def test_parallel_frontend_image_fields_use_the_same_photo_and_hang_list(self):
        body = json.loads(capture())
        body['image'] = body.pop('png')
        status, saved = self.call('POST', body=json.dumps(body).encode())
        self.assertEqual(status, 200)
        self.assertEqual(saved['image'], saved['png'])
        self.assertTrue(saved['taken'].endswith('Z'))
        status, result = self.call('POST', '/api/yard/photos/hang',
                                   json.dumps({'id': saved['id'], 'frame': 'common-1'}).encode())
        self.assertEqual(status, 200)
        self.assertEqual(result['photos'][0]['frame'], result['frame'])
        self.assertEqual(self.call('GET', result['photos'][0]['image']), (200, PNG))
        body['png'] = body['image']
        self.assertEqual(self.call('POST', body=json.dumps(body).encode())[0], 400)

    def test_a_failed_video_write_preserves_the_previous_frame_and_cleans_the_new_png(self):
        _, saved = self.call('POST', body=capture('common-1'))
        before = set((self.folder / 'yard-photos').iterdir())
        write = pathlib.Path.write_bytes
        def fail_video(path, data):
            if path.suffix == '.webm':
                raise OSError('video write failed')
            return write(path, data)
        with patch.object(pathlib.Path, 'write_bytes', fail_video):
            self.assertEqual(self.call('POST', body=capture('common-1'))[0], 400)
        self.assertEqual(set((self.folder / 'yard-photos').iterdir()), before)
        self.assertEqual(self.call('GET')[1]['photos'], [saved])

    def test_user_words_wake_every_present_member_without_choosing_any_action(self):
        engine = homenet.Home(self.folder / 'home')
        self.addCleanup(engine.close)
        self.app.view = SimpleNamespace(work_members={'claude': {}, 'gpt': {}, 'codex': {}}, companions={})
        self.app.yard_engine = lambda: engine
        self.app.yard_roster = lambda: {'members': [{'member': m} for m in ('claude', 'gpt')]}
        self.app.home_lock = threading.Lock()
        page = engine.open_page()
        engine.keep_scene(page, {'people': [{'member': 'claude'}, {'member': 'gpt'}]})
        wakes = []
        engine.wake = lambda member, reason, gen=0: wakes.append(member)
        for text in ('大家过来拍照了', '今晚想聊什么？'):
            self.assertEqual(self.call('POST', '/api/yard/happened',
                                       json.dumps({'kind': 'say', 'text': text, 'perceivers': {}}).encode())[0], 200)
            self.assertEqual(wakes[-2:], ['claude', 'gpt'])
            for member in ('claude', 'gpt'):
                self.assertIn(text, engine.waking(member, '', '', '用户说话'))
            self.assertEqual(engine.poll_commands(page), [])
        self.assertNotIn('codex', engine.nets)
        self.assertEqual(len(engine.recent()), 2)
        # A newly connected page may speak before its first scene poll; use its physical roster then.
        engine.scene = None
        self.assertEqual(self.call('POST', '/api/yard/happened', b'{"kind":"say","text":"hello"}')[0], 200)
        self.assertEqual(wakes[-2:], ['claude', 'gpt'])
        self.assertEqual(len(wakes), 6)
        engine.keep_scene(page, {'people': [{'member': 'claude'}, {'member': 'gpt'}]})
        engine.close_page(page)
        self.assertEqual(self.call('POST', '/api/yard/happened', b'{"kind":"say","text":"late"}')[0], 200)
        self.assertEqual(len(wakes), 6)

    def test_focus_explains_the_user_broadcast_exception_and_keeps_other_interruptions_out(self):
        engine = homenet.Home(self.folder / 'home')
        self.addCleanup(engine.close)
        self.app.view = SimpleNamespace(work_members={'claude': {}}, companions={})
        self.app.yard_engine = lambda: engine
        page = engine.open_page()
        engine.keep_scene(page, {'people': [{'member': 'claude'}]})
        wakes = []
        engine.wake = lambda member, reason, gen=0: wakes.append(member)
        receipt = homecall.HomeRound(engine, 'claude', []).run('home_plan',
                                                            {'step': '看书', 'focus': True, 'except': []})
        self.assertIn('用户在院子里的广播也会叫醒你', receipt)
        plan_tool = next(t for t in homecall.tools([]) if t['name'] == 'home_plan')
        self.assertIn('用户在院子里的广播', plan_tool['parameters']['properties']['focus']['description'])
        self.assertEqual(engine.happened('addressed', 'user', '用户对Claude说：你好', target='claude'), [])
        self.assertEqual(engine.happened('weather', 'world', '下雨了', perceivers={'claude': '看见'}), [])
        self.assertEqual(self.call('POST', '/api/yard/happened',
                                   json.dumps({'kind': 'say', 'text': '大家过来拍照了'}).encode())[0], 200)
        self.assertEqual(wakes, ['claude'])
        self.assertEqual(engine.poll_commands(page), [])

    def test_camera_countdown_is_a_world_event_not_user_speech_and_respects_focus(self):
        engine = homenet.Home(self.folder / 'home')
        self.addCleanup(engine.close)
        self.app.view = SimpleNamespace(work_members={'claude': {}, 'gpt': {}, 'codex': {}}, companions={})
        self.app.yard_engine = lambda: engine
        page = engine.open_page()
        engine.keep_scene(page, {'people': [{'member': 'claude'}, {'member': 'gpt'}]})
        engine.plan('gpt', '看书', focus=[])
        wakes = []
        engine.wake = lambda member, reason, gen=0: wakes.append((member, reason))
        with patch.object(engine, 'user_said') as user_said:
            self.assertEqual(self.call('POST', '/api/yard/happened',
                                       b'{"kind":"camera","what":"countdown","seconds":3}')[0], 200)
            user_said.assert_not_called()
        self.assertEqual(wakes, [('claude', '相机开始倒数')])
        _, _, kind, who, what, _, views = engine.recent()[0]
        self.assertEqual((kind, who, what), ('camera', 'world', '相机开始倒数：3、2、1，即将拍照'))
        self.assertEqual(set(views), {'claude', 'gpt'})
        for member in ('claude', 'gpt'):
            pending = [r[0] for r in engine._db(member).execute('SELECT text FROM home_pending')]
            self.assertIn(what, pending)
            self.assertTrue(all('用户说' not in text for text in pending))
        self.assertNotIn('world', engine.nets)
        self.assertNotIn('codex', engine.nets)
        self.assertEqual(engine.poll_commands(page), [])
        engine.close_page(page)
        self.assertEqual(self.call('POST', '/api/yard/happened',
                                   b'{"kind":"camera","what":"countdown","seconds":3}')[0], 200)
        self.assertEqual(len(wakes), 1)
        for body in ({'kind': 'camera'}, {'kind': 'camera', 'what': 'countdown', 'seconds': 0},
                     {'kind': 'camera', 'what': 'speech', 'seconds': 3}):
            self.assertEqual(self.call('POST', '/api/yard/happened', json.dumps(body).encode())[0], 400)
        self.assertEqual(len(engine.recent()), 2)


class YardExpressionTests(unittest.TestCase):
    def test_tool_expression_names_match_the_frontend_face_rig(self):
        page = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui/yard/dyn.html'
        source = page.read_text(encoding='utf-8')
        block = re.search(r'\bconst EXPR\s*=\s*\{(.*?)\n\};', source, re.S)
        self.assertIsNotNone(block, '前端表情定义没找到')
        names = re.findall(r'^\s*(\w+)\s*:\s*\{', block.group(1), re.M)
        self.assertCountEqual(names, homecall.EXPRESSIONS)

    def test_selected_expression_survives_tool_sequence_poll_and_restart(self):
        with tempfile.TemporaryDirectory(prefix='leswi-photo-expression-') as folder:
            root = pathlib.Path(folder)
            engine = homenet.Home(root)
            try:
                page = engine.open_page()
                call = homecall.HomeRound(engine, 'claude', ['挥手'])
                self.assertIn('已提交', call.run('home_do', {'steps': [{'act': '挥手', 'expression': 'smile'}]}))
                command, = engine.poll_commands(page)
                self.assertEqual(command['expression'], 'smile')
            finally:
                engine.close()
            engine = homenet.Home(root)
            try:
                self.assertEqual(engine.suspension('claude')['steps'], [{'act': '挥手', 'expression': 'smile'}])
            finally:
                engine.close()

    def test_invalid_expression_is_refused_without_submitting_or_replacing(self):
        for expression in ('missing', '', None, [], 3):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                homenet.Home._steps([{'act': '挥手', 'expression': expression}])
        self.assertEqual(homenet.Home._steps([{'act': '挥手'}]), [{'act': '挥手'}])


if __name__ == '__main__':
    unittest.main()
