"""Approved drawing over a local fake App Server and disposable chat data."""

import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from memorynet import connectors, paths, web
from memorynet.attachments import Attachment
from memorynet.groupchat import GroupChat
from memorynet.spaces import Spaces
from tests import test_attachments
from tests.test_caretaker import FakeModels
from tests.test_skills import Member

PNG = test_attachments.PictureListTests.png(25)
SAMPLE_2 = test_attachments.PictureListTests.png(220)


SERVER = r'''
import json, os, pathlib, sys, time

root = pathlib.Path(os.environ['LESWI_DRAW_FIXTURE'])
thread = 'fixture-' + str(os.getpid())
draw = 'features.image_generation=true' in sys.argv
def out(**value):
    print(json.dumps(value), flush=True)
def event(method, **params):
    out(method=method, params=dict(threadId=thread, turnId='turn-1', **params))
for line in sys.stdin:
    request = json.loads(line)
    method, p = request['method'], request.get('params', {})
    if method == 'initialized':
        continue
    rid = request['id']
    if method == 'initialize':
        out(id=rid, result={})
    elif method == 'account/read':
        assert p == {'refreshToken': False}
        out(id=rid, result={'account': {'type': (root / 'auth-type').read_text().strip()}})
    elif method == 'config/read':
        assert p == {'cwd': os.getcwd(), 'includeLayers': False}
        out(id=rid, result={'config': {'mcp_servers': {'fixture': {'command': 'must-not-run'}}}})
    elif method == 'thread/start':
        if draw:
            assert '--ignore-user-config' not in sys.argv and '--ignore-rules' not in sys.argv
            assert '--disable' in sys.argv and 'shell_tool' in sys.argv and 'notify=[]' in sys.argv
            assert 'model_provider="openai"' in sys.argv
            assert p['sandbox'] == 'read-only' and p['ephemeral']
            assert p['config'] == {'mcp_servers': {'fixture': {'enabled': False}}}
            (root / (thread + '.system')).write_text(p.get('developerInstructions', ''), encoding='utf-8')
        out(id=rid, result={'thread': {'id': thread}, 'model': 'fixture'})
    elif method == 'turn/start':
        out(id=rid, result={'turn': {'id': 'turn-1', 'status': 'inProgress'}})
        if draw:
            trace = root / (thread + '.json')
            trace.write_text(json.dumps(p['input']), encoding='utf-8')
            while (root / 'hold-draw').exists():
                time.sleep(.01)
            folder = pathlib.Path(os.environ['CODEX_HOME']) / 'generated_images' / thread
            folder.mkdir(parents=True)
            image = folder / 'sample.png'
            sample = 'sample-2.png' if any(mark in p['input'][0]['text'] for mark in ('第 2/', 'variation 2 of 2')) else 'sample.png'
            image.write_bytes((root / sample).read_bytes())
            event('item/completed', item={'id':'img', 'type':'imageGeneration', 'status': 'completed',
                                          'savedPath': str(image)})
        else:
            (root / 'working').touch()
            while not (root / 'finish-work').exists():
                time.sleep(.01)
        event('item/completed', item={'id':'text','type':'agentMessage','phase':'final_answer',
                                      'text':'画完了' if draw else '原来的任务完成了'})
        event('turn/completed', turn={'id': 'turn-1', 'status': 'completed'})
'''


class BackgroundDrawingTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory(prefix='leswi-test-background-'))
        self.root = Path(self.temp)
        self.enterContext(patch.object(paths, 'APP_DATA', self.root / 'app'))
        self.enterContext(patch.object(web, 'data_dir', return_value=self.root / 'app'))
        self.enterContext(patch.dict(os.environ, {'LESWI_DRAW_FIXTURE': self.temp, 'CODEX_HOME': str(self.root / 'codex')}))
        self.script = self.root / 'server.py'
        self.script.write_text(SERVER, encoding='utf-8')
        (self.root / 'sample.png').write_bytes(PNG)
        (self.root / 'sample-2.png').write_bytes(SAMPLE_2)
        (self.root / 'auth-type').write_text('chatgpt')
        self.enterContext(patch.object(connectors, 'cli_args',
            side_effect=lambda _exe, args, **_: [sys.executable, '-I', str(self.script), *args]))
        self.codex = connectors.CLIConnector('codex', exe=sys.executable, timeout=12)
        self.requester = Member('Claude', [])
        self.events = []
        self.chat = GroupChat(spaces=Spaces(self.root / 'rooms'), members={'codex': self.codex, 'claude': self.requester},
            models=FakeModels(), autosave_seconds=3600, on_event=lambda k, d: self.events.append((k, dict(d)))).start()
        self.chat.release_home = self.root / 'release'
        self.app = web.WebApp(self.chat)
        self.app.attention_settings({'language': 'zh'})
        window_event = self.chat.on_event

        def observe(kind, data):
            self.events.append((kind, dict(data)))
            window_event(kind, data)

        self.chat.on_event = observe
        self.addCleanup(self.close_chat)

    def close_chat(self):
        (self.root / 'hold-draw').unlink(missing_ok=True)
        (self.root / 'finish-work').touch()
        self.wait_for(lambda: not self.chat.busy_members() and not self.chat.space_holds)
        self.chat.codex_chats.close()
        self.chat.close()

    def wait_for(self, condition):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if result := condition():
                return result
            time.sleep(.01)
        self.fail('Timed out waiting for fake drawing task: ' + repr(self.events[-5:]))

    def ask(self, **options):
        content = dict(技能='画图', 请求='专用长提示：灰模站台样图', **options)
        answer = '先看图。<用技能>' + json.dumps(content, ensure_ascii=False) + '</用技能>'
        self.requester.replies = [answer, '用收到的原图接着做。']
        user = self.chat.send('@Claude 画一下站台', targets=['claude'], lane='村庄',
                              attachments=[Attachment('位置图.png', PNG, 'png')])['claude']['id']
        return next(card for card in self.chat.skill_request_cards() if card['user_id'] < user)

    def status(self, rid, state):
        return next((d for k, d in reversed(self.events) if k == 'skill_update' and d['id'] == rid and d['status'] == state), None)

    def user_messages(self):
        return [row[0] for row in self.chat.net.db.execute("SELECT id FROM originals WHERE speaker='user'")]

    def test_one_click_draws_while_codex_is_busy_and_returns_original_to_requester(self):
        thread = threading.Thread(target=lambda: self.chat.send('@Codex 做原来的工作', targets=['codex'], lane='车厢'))
        thread.start()
        try:
            self.wait_for(lambda: (self.root / 'working').exists())
            card = self.ask()
            self.assertTrue(card['background'])
            self.assertFalse(list(self.root.glob('fixture-*.json')))
            users = self.user_messages()
            (self.root / 'hold-draw').touch()
            self.app.act('skill_answer', {'id': card['id'], 'accept': True})
            self.wait_for(lambda: self.status(card['id'], 'drawing'))
            with self.assertRaises(KeyError):
                self.chat.answer_skill(card['id'], True)
            (self.root / 'hold-draw').unlink()
            result = self.wait_for(lambda: self.status(card['id'], 'done'))
            self.wait_for(lambda: any(k == 'reply' and d.get('text') == '用收到的原图接着做。' for k, d in self.events))
            self.assertIn('codex', self.chat.busy_members())
            self.assertFalse(any(item['kind'] == 'attention_event' and item['data']['kind'] == 'reply'
                                 and item['data']['event'].get('id') == result['reply']
                                 for item in list(self.app.hub.recent)))
            self.assertEqual(users, self.user_messages())
            original = self.chat.net.care_original(result['reply'])
            self.assertEqual(original['lane'], '村庄')
            self.assertEqual(self.chat.gallery.picture(result['results'][0])[0], PNG)
            self.assertEqual(self.requester.images[0][1], PNG)
            self.assertIn('软件交回的画图结果', self.requester.prompts[-1])
            followup = next(row for row in self.chat.progress_state()['executions'] if row['user_id'] == result['reply'])
            self.assertEqual(followup['parent'], card['origin'])
            trace, = self.root.glob('fixture-*.json')
            request = json.loads(trace.read_text(encoding='utf-8'))
            self.assertIn('专用长提示', request[0]['text'])
            self.assertEqual(request[1]['type'], 'localImage')
        finally:
            (self.root / 'finish-work').touch()
            thread.join(10)
        self.assertFalse(thread.is_alive())

    def test_samples_wait_for_selection_and_only_deliver_the_selected_picture(self):
        self.app.attention_settings({'language': 'en'})
        card = self.ask(需选图=True, 张数=2)
        users = self.user_messages()
        self.app.act('skill_answer', {'id': card['id'], 'accept': True})
        result = self.wait_for(lambda: self.status(card['id'], 'choose'))
        self.assertEqual(len(result['results']), 2)
        instructions = [path.read_text(encoding='utf-8') for path in self.root.glob('fixture-*.system')]
        self.assertEqual(len(instructions), 2)
        self.assertTrue(all('Use your image generation tool' in wording for wording in instructions))
        self.assertEqual(len(self.requester.prompts), 1)
        with self.assertRaises(ValueError):
            self.app.act('draw_sample_answer', {'id': card['id'], 'picture': -1})
        chosen = result['results'][1]
        self.app.act('draw_sample_answer', {'id': card['id'], 'picture': chosen})
        with self.assertRaises(KeyError):
            self.app.act('draw_sample_answer', {'id': card['id'], 'picture': chosen})
        self.wait_for(lambda: any(k == 'reply' and d.get('text') == '用收到的原图接着做。' for k, d in self.events))
        self.assertEqual(users, self.user_messages())
        self.assertIn(f'用户已选中 画廊{chosen}', self.requester.prompts[-1])
        self.assertEqual([image[1] for image in self.requester.images], [SAMPLE_2])

    def test_cancelling_waiting_samples_preserves_images_and_leaves_the_other_group_waiting(self):
        first = self.ask(需选图=True, 张数=2)
        self.app.act('skill_answer', {'id': first['id'], 'accept': True})
        first = self.wait_for(lambda: self.status(first['id'], 'choose'))
        self.ask(需选图=True, 张数=2)
        second = next(r for r in self.chat.skill_request_cards() if r['id'] != first['id'])
        self.app.act('skill_answer', {'id': second['id'], 'accept': True})
        second = self.wait_for(lambda: self.status(second['id'], 'choose'))
        users = self.user_messages()

        self.app.act('draw_sample_answer', {'id': first['id'], 'cancel': True})
        self.assertTrue(self.status(first['id'], 'discarded'))
        self.assertEqual([r['id'] for r in self.chat.skill_request_cards()], [second['id']])
        self.assertEqual([self.chat.gallery.picture(i)[0] for i in first['results']], [PNG, SAMPLE_2])
        self.assertEqual((self.user_messages(), len(self.requester.prompts)), (users, 2))
        self.assertFalse(any(self.chat.lane_waiting('claude')))
        self.assertTrue(any(n['after'] == first['reply'] and '取消选图' in n['text']
                            for n in self.chat.notices(lane='村庄')))
        with self.assertRaises(KeyError):
            self.app.act('draw_sample_answer', {'id': first['id'], 'picture': first['results'][0]})

    def test_native_drawing_member_does_not_receive_the_background_path(self):
        self.requester.can_draw = True  # capability advertised by the connector, independent of its provider
        self.assertFalse(self.ask().get('background'))

    def test_api_key_session_is_refused_before_any_image_request(self):
        (self.root / 'auth-type').write_text('apiKey')
        card = self.ask()
        self.app.act('skill_answer', {'id': card['id'], 'accept': True})
        self.assertIn('ChatGPT 订阅', self.wait_for(lambda: self.status(card['id'], 'failed'))['reason'])
        self.assertEqual(len(self.requester.prompts), 1)
        self.assertFalse(list(self.root.glob('fixture-*.json')))
        self.assertFalse(self.chat.gallery.all())

    def test_stop_cancels_background_drawing_without_resuming_the_requester(self):
        card = self.ask()
        (self.root / 'hold-draw').touch()
        self.app.act('skill_answer', {'id': card['id'], 'accept': True})
        self.wait_for(lambda: list(self.root.glob('fixture-*.json')))
        self.chat.stop_round()
        self.wait_for(lambda: self.status(card['id'], 'cancelled'))
        self.assertEqual(len(self.requester.prompts), 1)
        self.assertFalse(self.chat.gallery.all())
