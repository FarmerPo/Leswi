"""The real HTTPS boundary and work room, on loopback with simulated members."""
import http.client
import json
import pathlib
import ssl
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import chapters, phone_qr, progress, web, web_phone
from memorynet.groupchat import GroupChat
from memorynet.spaces import Spaces
from test_caretaker import FakeModels
from test_groupchat import FakeMember


class PhoneTests(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.chat = GroupChat(members={'codex': FakeMember('Codex', reply='改好了'), 'claude': FakeMember('Claude')},
                              models=FakeModels(), spaces=Spaces(self.root / 'data'), autosave_seconds=3600)
        self.app = web.WebApp(self.chat)
        self.addCleanup(self.chat.close)
        self.assertIsNone(self.app.phone)
        self.enterContext(patch.object(web_phone, 'addresses', return_value=['127.0.0.1']))
        self.enterContext(patch.object(web_phone, 'private', side_effect=lambda address: address == '127.0.0.1'))
        self.enterContext(patch.object(web_phone, 'LINGER_SECONDS', 5))  # ended listeners must not outlive the test run long
        self.info = self.desktop('open', address='127.0.0.1')
        self.server = self.app.phone
        self.addCleanup(self.server.close)
        self.token = ''

    def desktop(self, action, **body):
        return self.app.window_action('phone', dict(space=self.chat.space_id, do=action, **body))

    def request(self, path, body=None, *, status=200, headers=None, method='POST'):
        conn = http.client.HTTPSConnection('127.0.0.1', self.server.server_port, timeout=8, context=ssl._create_unverified_context())
        self.addCleanup(conn.close)
        fields = {'Content-Type': 'application/json', 'Origin': self.server.origin, 'X-Phone': self.token}
        fields.update(headers or {})
        conn.request(method, path, json.dumps(body or {}).encode() if method == 'POST' else None, fields)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        self.assertEqual(response.status, status, path)
        return json.loads(raw) if response.getheader('Content-Type').startswith('application/json') else raw

    def pair(self):
        pair = self.request('/pair')
        self.token = pair['token']
        self.desktop('approve', code=pair['code'])

    def extend(self, kind, **body):
        here = self.app.view.space_id
        current = self.app.window_action('phone', dict(space=here, do='status'))
        return self.app.window_action('phone', dict(space=here, do='extend', kind=kind, grant=current['grant'], **body))

    def test_temporary_certificate_is_not_implicitly_trusted_and_fingerprint_matches(self):
        import hashlib
        import socket
        address = ('127.0.0.1', self.server.server_port)
        # A fresh, empty trust store refuses this certificate. No changes to system trust.
        with socket.create_connection(address, timeout=5) as sock:
            with self.assertRaises(ssl.SSLCertVerificationError):
                ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).wrap_socket(sock, server_hostname=address[0])
        der = ssl.PEM_cert_to_DER_cert(ssl.get_server_certificate(address, timeout=5))
        self.assertEqual(hashlib.sha256(der).hexdigest().upper(), self.info['fingerprint'].replace(':', ''))

    def test_default_work_switch_still_revokes(self):
        self.pair()
        self.app.switch_to(self.chat.spaces.create('工作乙')['id'])
        self.assertEqual(self.ended(), 'space')

    def test_workspace_grant_stale_click_same_ids_and_revoke(self):
        self.pair()
        a = self.chat.net.record('user', '甲内容')
        self.chat._keep_files(a, [('同名.txt', b'alpha')])
        old = self.extend('keep')
        end = self.server.deadline
        other = self.chat.spaces.create('工作乙')['id']
        self.app.switch_to(other)
        self.assertIsNot(self.chat, self.app.view)
        b = self.app.view.net.record('user', '乙内容')
        self.assertEqual(a, b)
        self.app.view._keep_files(b, [('同名.txt', b'beta')])
        def stamp():
            return self.app.window_action('phone', dict(space=other, do='status'))['grant']
        def grant(key):
            return self.app.window_action('phone', dict(space=other, do='extend', kind='space', grant=key))
        with self.assertRaises(ValueError):
            grant(old['grant'])
        stale = stamp()
        folder = self.root / '新项目'
        folder.mkdir()
        self.app.view.set_project(folder)
        with self.assertRaises(ValueError):
            grant(stale)
        before = self.request('/state', {'space': other})
        self.assertNotIn('工作乙', str(before))
        self.assertNotIn('乙内容', str(before))
        self.assertNotIn('新项目', str(before))
        self.request('/state', {'route': other}, status=400)
        self.request('/extend', dict(kind='space', grant=stamp()), status=400)
        grant(stamp())
        self.assertEqual(self.server.deadline, end)
        alpha, beta = self.request('/state')['directory']
        self.assertEqual(beta['space'], '工作乙')
        for route, content, raw in ((beta['key'], '乙内容', b'beta'), (alpha['key'], '甲内容', b'alpha')):
            self.assertEqual(self.request('/state', {'route': route})['messages'][0]['text'], content)
            self.assertEqual(self.request('/file', dict(route=route, message=a, index=1)), raw)
        self.assertEqual(self.app.view.space_id, other)
        self.app.switch_to(self.chat.space_id)
        self.assertEqual(self.request('/file', dict(route=beta['key'], message=a, index=1)), b'beta')
        self.app.window_action('project', {'space': other, 'do': 'clear'})
        self.assertEqual(self.ended(), 'project')

    def test_lane_grants_and_private_files_tasks_and_answer(self):
        self.pair()
        chat = self.chat
        main = chat.net.record('user', '主消息')
        card = {'questions': [{'question': '颜色？', 'multiple': False, 'options': ['甲', '乙']}], 'after': 0}
        side = chat.net.record('ai', '附栏内容', 'codex', lane='设计', question_card=card)
        other = chat.net.record('user', '不共享', lane='隐私附栏')
        hidden = chat.net.record('ai', '秘密', 'codex', lane='设计', session=chapters.PRIVATE)
        for mid in (main, side, other, hidden):
            chat._keep_files(mid, [('同名.txt', str(mid).encode())])
        origin = progress.create(chat.net, 'codex', '', '提问', metadata={'lane': '设计'})
        progress.update(chat.net, origin, reply_id=side, ended=time.time(), status='完成')
        primary = progress.create(chat.net, 'claude', '', '主任务')
        job = progress.create(chat.net, 'codex', '', '附栏任务', metadata={'lane': '设计'})
        self.app.track_reply(chat, 'partial', dict(member='codex', execution=job, text='附栏草稿', lane='设计'))
        self.assertNotIn('设计', str(self.request('/state')))
        self.request('/new-thread', status=400)
        self.request('/state', {'route': '设计'}, status=400)
        with self.assertRaises(ValueError):
            self.extend('thread', lane='不存在')
        self.extend('thread', lane='设计')
        directory = self.request('/state')['directory']
        self.assertNotIn('隐私附栏', str(directory))
        key = directory[0]['threads'][0]['key']
        state = self.request('/state', {'route': key})
        self.assertEqual([m['id'] for m in state['messages']], [side])
        self.assertEqual([t['id'] for t in state['tasks']], [job])
        self.assertEqual([p['text'] for p in state['partials']], ['附栏草稿'])
        self.assertNotIn('附栏草稿', str(self.request('/state')))
        for mid in (main, other, hidden):
            self.request('/file', dict(message=mid, index=1, route=key), status=400)
        self.assertEqual(self.request('/file', dict(message=side, index=1, route=key)), str(side).encode())
        self.request('/stop', dict(route=key, id=primary), status=400)
        self.request('/stop', dict(id=job), status=400)
        self.request('/review', dict(route=key), status=400)
        self.request('/build', dict(route=key), status=400)
        data = dict(id=side, answers=[{'choices': [0], 'other': ''}])
        self.request('/answer', data, status=400)
        with patch.object(chat, '_deliver_lane_waiting'):
            self.assertEqual(self.request('/answer', dict(data, route=key)), {'state': 'answered'})
            self.assertEqual(chat.lane_waiting('codex')[-1]['lane'], '设计')
        self.app.window_action('close_lane', dict(space=chat.space_id, lane='设计'))
        self.assertEqual(self.ended(), 'thread')

    def test_new_thread_background_upload_is_not_a_desktop_draft(self):
        self.pair()
        self.chat.start()
        self.chat.net.record('user', '历史不应重开', lane='旧栏')
        self.app.window_action('close_lane', dict(space=self.chat.space_id, lane='旧栏'))
        self.extend('new')
        self.extend('keep')
        other = self.chat.spaces.create('别处')['id']
        self.app.switch_to(other)
        key = self.request('/new-thread', {'lane': '旧栏'})['key']
        state = self.request('/state', {'route': key})
        self.assertEqual(state['messages'], [])
        self.assertNotIn('旧栏', str(state))
        self.request('/new-thread', {'route': key}, status=400)
        body = dict(route=key, member='codex', text='新对话', files=[dict(name='举例.txt', data='YWJj')],
                    lane='旧栏', space=other, id='c'*32)
        events = self.app.hub.subscribe(0)
        self.addCleanup(self.app.hub.unsubscribe, events)
        self.request('/send-files', body)
        self.request('/send-files', body)
        while True:
            event = events.get(timeout=8)
            self.assertNotEqual(event['kind'], 'failed')
            # Background rooms notify the foreground through attention, not a desktop 'done'.
            if event['kind'] == 'attention_event' and event['data']['kind'] == 'free': 
                break
        item, reply = self.request('/state', {'route': key})['messages']
        self.assertEqual((item['text'], reply['text']), ('新对话', '改好了'))
        self.server.routes[key].last_send = -1  # even after throttling, no replay on another route
        self.request('/send-files', dict(body, route=self.server.work.key), status=400)
        self.assertEqual(self.request('/file', dict(route=key, message=item['id'], index=1)), b'abc')
        self.request('/file', dict(message=item['id'], index=1), status=400)
        self.assertFalse(self.request('/state')['messages'])
        self.assertFalse(self.app.view.history_page())
        self.assertEqual(self.app.view.space_id, other)
        self.assertEqual(len(self.chat.history_page(lane='旧栏')), 1)
        self.assertFalse(self.app.uploads)
        self.app.switch_to(self.chat.spaces.ensure_single('companion','陪伴')['id'])
        self.assertEqual(self.ended(), 'space')


    def test_upload_from_phone_bound_to_message_not_existing_desktop_upload(self):
        import base64
        self.pair()
        self.chat.start()
        events = self.app.hub.subscribe(0)
        self.addCleanup(self.app.hub.unsubscribe, events)
        own = self.app.upload('电脑.txt', b'not on phone')['id']
        raw = b'content' * 6000
        item = {'name': '介绍.txt', 'data': base64.b64encode(raw).decode('ascii')}
        body = dict(member='codex', text='', files=[item], attachments=[own], id='f' * 32)
        for bad in ('../bad.txt', 'a.mp4', 'a.exe'):
            self.request('/send-files', dict(body, files=[dict(item, name=bad)]), status=400)
        self.request('/send-files', dict(body, files=[dict(item, data='!')]), status=400)
        self.request('/send-files', dict(body, files=[item, dict(item, name='bad.jpg')]), status=400)
        self.assertEqual(list(self.app.uploads), [own])
        self.request('/send-files', body)
        self.request('/send-files', body)
        self.request('/send-files', dict(body, files=[dict(item, data='eA==')]), status=400)
        while True:
            event = events.get(timeout=8)
            self.assertNotEqual(event['kind'], 'failed')
            if event['kind'] == 'done':
                break
        self.assertEqual(list(self.app.uploads), [own])
        row, reply = self.request('/state')['messages']
        self.assertEqual(row['text'], '请看附件。')
        self.assertEqual(row['files'], [{'index': 1, 'name': '介绍.txt'}])
        self.assertEqual(self.request('/file', {'message': row['id'], 'index': 1}), raw)

    def test_only_the_desktop_can_approve_one_phone(self):
        self.assertNotIn(self.app.token, str(self.info))
        self.request('/state', status=403)
        self.request('/pair', headers={'Origin': 'https://example.org'}, status=403)
        self.request('/pair', headers={'Host': 'localhost'}, status=403)
        pair = self.request('/pair')
        self.token = pair['token']
        self.assertNotEqual(self.token, self.app.token)
        self.assertEqual(self.request('/state'), {'code': pair['code']})
        self.assertNotIn('code', self.desktop('status'))
        self.request('/send', status=403)
        self.request('/api/do/phone', {'do': 'approve', 'code': pair['code']}, status=403)
        with self.assertRaises(ValueError):
            self.desktop('approve', code='bad')
        self.desktop('approve', code=pair['code'])
        self.request('/pair', headers={'X-Phone': ''}, status=403)
        self.request('/state', headers={'X-Phone': self.app.token}, status=403)
        with self.assertRaises(PermissionError):
            self.server.dispatch('/state', '192.168.0.4', self.token, {})
        for path in ('/api/state', '/api/do/power', '/api/memory_tool', '/api/file/1/1', '/app.js', '/../web.py'):
            self.request(path, status=404, method='GET')
            self.request(path, status=400)
        self.request('/send', {'text': 'x' * 40000}, status=413)
        self.desktop('close')
        self.assertIsNone(self.app.phone)
        with self.assertRaises(PermissionError):
            self.server.dispatch('/state', '127.0.0.1', self.token, {})

    def test_send_once_and_read_real_group_reply(self):
        self.pair()
        self.chat.start()
        events = self.app.hub.subscribe(0)
        self.addCleanup(self.app.hub.unsubscribe, events)
        data = {'member': 'codex', 'text': '请处理这一项', 'id': 'a' * 32, 'targets': ['claude'],
                'lane': 'elsewhere', 'space': 'elsewhere', 'project': 'elsewhere', 'attachments': ['no']}
        self.request('/send', dict(data, member='nobody'), status=400)
        self.request('/send', data)
        self.request('/send', data)
        self.request('/send', dict(data, text='不同内容'), status=400)
        while True:
            event = events.get(timeout=8)
            self.assertNotEqual(event['kind'], 'failed')
            if event['kind'] == 'done':
                break
        state = self.request('/state')
        self.assertEqual([(m['member'], m['text']) for m in state['messages']], [(None, data['text']), ('codex', '改好了')])
        self.assertNotIn('messages', self.request('/state', {'since': state['revision']}))
        self.assertEqual(self.chat.project(), '')
        self.assertFalse(self.chat.members['claude'].prompts)

    def test_main_chat_review_is_bound_to_phone_project(self):
        self._phone_review('', 'free')

    def test_side_chat_review_is_bound_to_phone_project(self):
        self._phone_review('设计', 'auto')

    def _phone_review(self, lane, mode):
        chat = self.chat
        project = self._pair_in_project('乙')
        old = self.root / '甲'
        old.mkdir()
        chat.set_mode(mode)

        def deliver(folder, run_lane, where=lane):
            uid = chat.net.record('user', '交付', lane=where)
            mid = chat.net.record('ai', '交付 #' + str(uid), 'codex', lane=where)
            eid = progress.create(chat.net, 'codex', folder, '交付', uid, metadata={'lane': run_lane})
            progress.update(chat.net, eid, reply_id=mid, ended=time.time(), status='完成')
            return mid, eid

        deliver(project, lane)  # An earlier eligible result must not be silently substituted.
        wrong, _ = deliver(str(old), lane)
        if lane:
            self.extend('thread', lane=lane)
            key = self.request('/state')['directory'][0]['threads'][0]['key']
        else:
            key = self.request('/state')['route']

        def send(number, reject):
            events = self.app.hub.subscribe(self.app.hub.seq)
            self.addCleanup(self.app.hub.unsubscribe, events)
            rid = str(number) * 32
            for work in self.server.routes.values():
                work.last_send = -1  # separate legitimate sends without sleeping for the device cooldown
            self.request('/send', dict(member='claude', id=rid, route=key, text='@Claude 验收一下', project=str(old), lane='别栏'))
            while True:
                event = events.get(timeout=8)
                if event['kind'] in ('failed', 'done'):
                    self.assertEqual(event['kind'], 'failed' if reject else 'done', event)
                    if reject:
                        self.assertEqual(event['data']['request_id'], rid)
                        self.assertIn(rid, self.request('/state', dict(route=key))['failed'])
                    break

        with patch.object(chat, '_take_call') as take, patch.object(chat, '_deliver_calls'), \
                patch.object(chat.net, 'care_original_text', wraps=chat.net.care_original_text) as read:
            send(1, True)
            take.assert_not_called()
            self.assertNotIn(wrong, [c.args[0] for c in read.call_args_list])
            # Desktop still supports asking for the most recent delivery from another project.
            chat.send('@Claude 验收一下', lane=lane)
            self.assertEqual(take.call_args.kwargs['context']['project'], str(old))
            take.reset_mock()
            read.reset_mock()
            bad, _ = deliver(project, '别栏')
            send(2, True)
            take.assert_not_called()
            right, eid = deliver(project, lane)
            outside, _ = deliver(project, '别栏', '别栏')
            send(3, False)
            take.assert_called_once()
            context = take.call_args.kwargs['context']
            self.assertEqual((context['parent'], context['project'], context['lane']), (eid, project, lane))
            self.assertTrue(context['readonly'])
            self.assertEqual([c.args[0] for c in read.call_args_list if c.args[0] in (wrong, bad, right, outside)], [right])
            # Revalidate at dispatch, not only when the original candidate list was obtained.
            take.reset_mock()
            real_files = chat.files_for
            def moved(mid):
                if mid == right:
                    progress.metadata(chat.net, eid, lane='别栏')
                return real_files(mid)
            with patch.object(chat, 'files_for', side_effect=moved):
                send(4, True)
            take.assert_not_called()

    def test_only_this_phones_ordinary_project_request_can_start(self):
        self.desktop('close')
        project = self.root / 'project'
        project.mkdir()
        self.chat.set_project(project)
        self.desktop('open', address='127.0.0.1')
        self.server = self.app.phone
        self.addCleanup(self.server.close)
        self.pair()
        self.chat.start()
        events = self.app.hub.subscribe(0)
        self.addCleanup(self.app.hub.unsubscribe, events)
        self.request('/send', {'member': 'codex', 'text': '改说明', 'id': 'b' * 32})
        uid = None
        while True:
            event = events.get(timeout=8)
            if event['kind'] == 'user':
                uid = event['data']['id']
            if event['kind'] == 'done':
                break
        self.assertIsNotNone(uid)
        rid = self.chat._offer_build('codex', '修改说明', '改说明', uid, ['说明.txt'], require_confirmation=True)
        card = self.chat.build_requests[rid]
        for key, extra in [('outside', {'external_write': {}}), ('switch', {'switch_task': {}}),
                           ('other', {'member': 'claude'}), ('local', {'user_id': uid + 5}),
                           ('new', {'unknown': 1}), ('other_project', {'project': 'elsewhere'})]:
            self.chat.build_requests[key] = dict(card, id=key, **extra)
            self.request('/build', {'id': key, 'accepted': True}, status=400)
        self.assertEqual([c['id'] for c in self.request('/state')['builds']], [rid])
        with patch.object(self.chat, '_space_thread') as worker:
            self.request('/build', {'id': rid, 'accepted': 'false'}, status=400)
            self.request('/build', {'id': rid, 'accepted': True})
            self.request('/build', {'id': rid, 'accepted': True}, status=400)
            self.assertEqual(worker.call_count, 1)
        self.assertNotIn(rid, self.chat.build_requests)
        self.assertEqual(self.request('/state')['builds'], [])

    def test_main_chat_and_visible_files_only(self):
        self.pair()
        self.chat.net.set_setting('dev_mode', 1)
        old = self.chat.net.record('user', '很久以前')
        for i in range(30):
            self.chat.net.record('user', str(i))
        hidden = self.chat.net.record('ai', '隐藏内容', 'codex', session=chapters.PRIVATE)
        side = self.chat.net.record('ai', '另一栏', 'codex', lane='side')
        visible = self.chat.net.record('ai', '交付', 'codex', prompt_details={'a': '内部提示'})
        for mid in (old, hidden, side, visible):
            self.chat._keep_files(mid, [('说明.txt', '可以验收'.encode())])
        state = self.request('/state')
        self.assertEqual(state['messages'][-1]['files'], [{'name': '说明.txt', 'index': 1}])
        for secret in (self.app.token, str(self.root), '另一栏', '内部提示', '隐藏内容', '很久以前'):
            self.assertNotIn(secret, str(state))
        self.assertEqual(self.request('/file', {'message': visible, 'index': 1}), '可以验收'.encode())
        for mid in (old, hidden, side, -1):
            self.request('/file', {'message': mid, 'index': 1}, status=400)
        self.request('/file', {'message': visible, 'gallery': 1}, status=400)

    def test_only_visible_live_replies_and_no_hidden_blocks(self):
        self.pair()
        eid = progress.create(self.chat.net, 'codex', '', '起草')
        other = progress.create(self.chat.net, 'claude', 'other', '不在本项目')
        def show(mid, run, text, lane=''):
            self.app.track_reply(self.chat, 'partial', dict(member=mid, execution=run, text=text, lane=lane))
        show('codex', eid, '一段话<记忆>不能显示')
        show('claude', other, '别的项目')
        show('codex', 'unrelated', '未绑定的草稿', 'side')
        self.assertEqual([p['text'] for p in self.request('/state')['partials']], ['一段话'])
        show('codex', eid, '一段话，写完了')
        self.assertEqual(self.request('/state')['partials'][0]['text'], '一段话，写完了')
        self.app.track_reply(self.chat, 'reply', dict(member='codex', execution=eid))
        self.assertEqual(self.request('/state')['partials'], [])

    def _pair_in_project(self, name):
        self.desktop('close')
        project = self.root / name
        project.mkdir()
        self.chat.set_project(project)
        self.desktop('open', address='127.0.0.1')
        self.server = self.app.phone
        self.addCleanup(self.server.close)
        self.pair()
        return self.chat.project()

    def test_question_card_selected_member_open_and_once(self):
        project = self._pair_in_project('project')
        card = {'questions': [{'question': '选哪个？', 'multiple': True, 'options': ['甲', '乙']}], 'after': 0}
        side = self.chat.net.record('ai', '其他', 'codex', lane='side', question_card=card)
        eid = progress.create(self.chat.net, 'codex', project, '提问')
        progress.update(self.chat.net, eid, reply_id=side, ended=time.time(), status='完成')
        self.chat.start()
        reply = '请选择。<答题卡>{"题":[{"问":"选哪个？","选项":["甲","乙"],"多选":true}]}</答题卡>'
        with patch.object(self.chat.members['codex'], 'reply', reply):
            mid = self.chat.send('给我选项', targets=['codex'])['codex']['id']
        self.assertEqual(self.request('/state')['messages'][-1]['card']['state'], 'open')
        data = {'id': mid, 'answers': [{'choices': [1, 2], 'other': '补充'}]}
        self.request('/answer', dict(data, id=side), status=400)
        self.request('/answer', dict(data, answers=[{'choices': [8]}]), status=400)
        # Exercise the real dequeue, stopping only at the thread boundary before calling a model.
        with patch.object(self.chat, '_space_thread') as start:
            self.assertEqual(self.request('/answer', data), {'state': 'answered'})
            self.request('/answer', data, status=400)
        rows = self.request('/state')['messages']
        self.assertEqual(rows[-2]['card']['state'], 'answered')
        self.assertIn('补充', rows[-1]['text'])
        start.assert_called_once()
        _, member, item, _ = start.call_args.args
        self.assertEqual((member, item['project'], item['lane'], item['user_id']), ('codex', project, '', rows[-1]['id']))

    def test_cards_from_another_project_or_without_unique_origin_are_read_only(self):
        first = self._pair_in_project('A')
        card = {'questions': [{'question': '选哪个？', 'multiple': False, 'options': ['甲', '乙']}], 'after': 0}
        def record(*origins):
            mid = self.chat.net.record('ai', '请选择', 'codex', question_card=card)
            for member, project in origins:
                eid = progress.create(self.chat.net, member, project, '提问')
                progress.update(self.chat.net, eid, reply_id=mid, ended=time.time(), status='完成')
            return mid
        a = ('codex', first)
        old = record(a)
        self.assertEqual(self.request('/state')['messages'][-1]['card']['state'], 'open')
        second = self._pair_in_project('B')
        b = ('codex', second)
        ids = [old, record(a), record(), record(a, b), record(('claude', second))]
        before = self.request('/state')['messages']
        self.assertEqual([m['id'] for m in before], ids)
        with patch.object(self.chat, '_deliver_lane_waiting') as deliver:
            for row in before:
                self.assertEqual(row['card']['state'], 'readonly')
                self.assertEqual(row['card']['questions'][0]['question'], '选哪个？')
                self.request('/answer', {'id': row['id'], 'answers': [{'choices': [0]}], 'project': first}, status=400)
            deliver.assert_not_called()
        self.assertEqual(self.request('/state')['messages'], before)
        for member in ('codex', 'claude'):
            self.assertFalse(self.chat.lane_waiting(member))

    def test_file_lines_only_hidden_for_matching_kept_files(self):
        self.pair()
        cases = [
            (None, '正文提到展览 1.png\n（附件：展览 1.png、简介.txt）', ['展览 1.png', '简介.txt'], '正文提到展览 1.png'),
            (None, '电脑单张\n（附件：一、封面.png）', ['一、封面.png'], '电脑单张'),
            ('codex', '成员附图\n（图片：一、封面.png）', ['一、封面.png', '交付.txt'], '成员附图'),
            (None, '混排\n（附件：一、封面.png、简介.txt）', ['一、封面.png', '简介.txt'], '混排'),
            (None, '反向混排\n（附件：简介.txt、一、二、封面.png）', ['简介.txt', '一、二、封面.png'], '反向混排'),
            ('codex', '两张\n（图片：一、封面.png、二、内页.jpg）', ['一、封面.png', '二、内页.jpg', '交付.png'], '两张'),
            (None, '缺件\n（附件：一、封面.png、丢失.txt）', ['一、封面.png'], None),
            ('codex', '缺图\n（图片：一、封面.png、二、内页.jpg）', ['一、封面.png'], None),
            (None, '次序不同\n（附件：一、封面.png、简介.txt）', ['简介.txt', '一、封面.png'], None),
            (None, '两种分法\n（附件：甲 、 、 乙.png）', ['甲 ', ' 、 乙.png'], None),
            (None, '长名不能吞掉缺件\n（附件：丢失.png、' + 'a' * 76 + '.png）', ['a' * 76 + '.png'], None),
            (None, '视频\n（附件：一、演示.mp4（视频，抽了 1 帧画面，原文件没有保存））', ['一、演示.mp4 第 1 帧 0.0 秒.jpg'], None),
            ('codex', '封面\n（图片：封面.png）', ['封面.png', '交付.txt'], '封面'),
            ('codex', '（图片：正文.png）\n（图片：海 报.png、封面.png）', ['海 报.png', '封面.png'], '（图片：正文.png）'),
            ('codex', '找不到原件\n（图片：丢失.png）', [], None),
            ('codex', '这行要保留\n（图片：另一张.png）', ['封面.png'], None),
            (None, '请核对\n（附件：展览 1.png、丢失.txt）', ['展览 1.png'], None),
            (None, '（附件：展览 1.png）\n正文', ['展览 1.png'], None),
        ]
        for member, original, names, _ in cases:
            mid = self.chat.net.record('ai' if member else 'user', original, member or '')
            if names:
                self.chat._keep_files(mid, [(name, b'content') for name in names])
        rows = self.request('/state')['messages']
        self.assertEqual(len(rows), len(cases))
        for row, (_, original, names, expected) in zip(rows, cases):
            self.assertEqual(row['text'], original if expected is None else expected)
            self.assertEqual(len(row['files']), len(names))
            self.assertEqual(self.chat.net.care_original(row['id'])['text'], original)

    def test_desktop_and_member_write_names_with_ideographic_commas(self):
        from memorynet.attachments import from_bytes
        from tests.test_attachments import PNG
        project = self._pair_in_project('pictures')
        (pathlib.Path(project) / '二、内页.png').write_bytes(PNG)
        self.chat.start()
        reply = '内页如下\n<附图>{"文件":["二、内页.png"]}</附图>'
        with patch.object(self.chat.members['codex'], 'send', return_value=reply):
            self.chat.send('请看封面', targets=['codex'], attachments=[from_bytes('一、封面.png', PNG)])
        user, member = self.request('/state')['messages']
        for row, body, tail, saved in [(user, '请看封面', '（附件：一、封面.png）', '一_封面.png'),
                                       (member, '内页如下', '（图片：二、内页.png）', '二_内页.png')]:
            self.assertEqual(self.chat.net.care_original(row['id'])['text'], body + '\n' + tail)
            self.assertEqual(row['text'], body)
            self.assertEqual(row['files'], [{'index': 1, 'name': saved}])
            self.assertEqual(self.request('/file', {'message': row['id'], 'index': 1}), PNG)

    def test_restore_time_follows_approval_not_application(self):
        pair = self.request('/pair')
        self.token = pair['token']
        self.assertGreater(pair['restoreMs'], web_phone.SESSION_SECONDS * 1000)
        self.server.deadline = time.monotonic() + 5
        self.desktop('approve', code=pair['code'])
        ms = self.request('/state')['restoreMs']
        self.assertAlmostEqual(ms, web_phone.SESSION_SECONDS * 1000, delta=2000)
        self.server.deadline = time.monotonic() + 25
        self.assertAlmostEqual(self.request('/state')['restoreMs'], 25000, delta=2000)

    def test_phone_document_preview_uses_only_visible_attachments(self):
        from tests.test_attachment_input import pdf
        from tests.test_attachments import docx
        self.pair()
        mid = self.chat.net.record('user', '看看\n（附件：介绍.docx、展览.pdf、说明.txt）')
        self.chat._keep_files(mid, [('介绍.docx', docx([('这是', '介绍')])), ('展览.pdf', pdf()), ('说明.txt', b'test')])
        self.assertEqual(self.request('/state')['messages'][-1]['text'], '看看')
        data = {'message': mid, 'index': 1}
        self.assertEqual(self.request('/document', data)['blocks'], [['p', '这是介绍']])
        self.request('/document', dict(data, gallery=2), status=400)
        self.request('/document', dict(data, index=3), status=400)
        self.request('/document', dict(data, index=2, page=True), status=400)
        self.request('/document', dict(data, message=mid + 1), status=400)
        doc = self.request('/document', dict(data, index=2))
        self.assertEqual(doc['pages'], 1)
        self.assertTrue(doc['png'].startswith('iVBOR'))
        def revoke(*args):
            self.desktop('close')
            return {'blocks': [['p', '不应送达']]}
        with patch.object(web_phone.phone, 'preview_document', side_effect=revoke):
            self.assertNotIn('blocks', self.request('/document', data, status=403))

    def test_live_progress_and_scoped_review(self):
        self.pair()
        eid = progress.create(self.chat.net, 'codex', '', '校对说明')
        side = progress.create(self.chat.net, 'codex', '', '其他任务', metadata={'lane': 'side'})
        progress.create(self.chat.net, 'claude', 'other', '另一项目')
        self.assertEqual([t['id'] for t in self.request('/state')['tasks']], [eid])
        self.request('/stop', {'id': side}, status=400)
        progress.update(self.chat.net, eid, ended=time.time(), status='完成')
        self.assertEqual(self.request('/state')['tasks'], [])
        rid = self.chat.relay.create('', [{'id': 'a', 'member': 'codex', 'what': '校对说明', 'reviewer': '用户'}], lane='')
        self.chat.relay.update(rid, 0, status='完成', output={'交付': '已校对'})
        review, = self.request('/state')['reviews']
        self.assertEqual(review['delivery'], '已校对')
        self.request('/review', dict(review, accepted=True, round=3), status=400)
        self.request('/review', dict(review, accepted=True))
        self.assertEqual(self.chat.relay.step(rid, 0)[0]['review'], '通过')
        self.request('/review', dict(review, accepted=False), status=400)

    def test_project_change_revokes_even_when_switching_back(self):
        self.pair()
        project = self.root / 'project'
        project.mkdir()
        target = self.chat.add_project(project)
        self.app.window_action('project', {'space': self.chat.space_id, 'do': 'pick', 'id': target['id']})
        self.app.window_action('project', {'space': self.chat.space_id, 'do': 'clear'})
        self.assertIsNone(self.app.phone)
        self.assertTrue(self.server.closed)

    def test_space_switch_revokes_and_life_area_cannot_open(self):
        self.pair()
        life = self.chat.spaces.ensure_single('companion', '陪伴')
        self.app.switch_to(life['id'])
        self.assertIsNone(self.app.phone)
        with self.assertRaises(ValueError):
            self.app.window_action('phone', {'space': life['id'], 'do': 'open', 'address': '127.0.0.1'})

    def test_second_phone_cannot_take_over_and_leave_expires(self):
        self.pair()
        self.request('/state', headers={'X-Phone': 'bad'}, status=403)
        self.request('/leave', headers={'X-Phone': 'bad'}, status=403)
        self.request('/state')
        self.request('/leave')
        self.assertIsNone(self.app.phone)
        self.assertEqual(self.server.reason, 'left')
        self.assertIsNone(self.server.token)
        # Re-pairing from the phone leaves first: the desktop window then offers a fresh pairing at once.
        self.assertIn('addresses', self.desktop('status'))
        self.assertTrue(self.desktop('open', address='127.0.0.1')['qr'])
        self.addCleanup(self.app.phone.close)

    def test_unpaired_static_assets_are_a_small_allowlist(self):
        for path in ('/', '/phone.js', '/phone.css', '/icon.svg'):
            data = self.request(path, method='GET')
            self.assertNotIn(self.app.token.encode(), data)
            self.assertNotIn(b'/api/do/', data)

    def test_rejection_only_for_a_visible_review(self):
        self.pair()
        rid = self.chat.relay.create('', [{'id': 'a', 'member': 'codex', 'what': '文字', 'reviewer': '用户'}], lane='')
        self.chat.relay.update(rid, 0, status='完成')
        review, = self.request('/state')['reviews']
        with patch.object(self.chat, 'answer_user_review', return_value={'ok': True}) as answer:
            self.request('/review', dict(review, accepted=False))
            answer.assert_called_once_with(rid, 0, False)
            self.chat.relay.state['runs'][rid]['lane'] = 'side'
            self.request('/review', dict(review, accepted=False), status=400)
            self.assertEqual(answer.call_count, 1)

    def ended(self, path='/state'):
        return self.request(path, status=403).get('ended')

    def test_paired_phone_is_told_why_it_ended_in_either_order(self):
        project = self.root / 'project'
        project.mkdir()
        target = self.chat.add_project(project)
        real, flip = self.chat.power_members, []  # the fake members have no full-permission switch
        self.enterContext(patch.object(self.chat, 'power_members', side_effect=lambda: dict(real(), **{m: {'on': True} for m in flip})))
        cases = {
            'closed': lambda: self.desktop('close'),
            'project': lambda: self.app.window_action('project', {'space': self.chat.space_id, 'do': 'pick', 'id': target['id']}),
            'power': lambda: flip.append('codex'),
            'expired': lambda: setattr(self.server, 'deadline', time.monotonic() - 1),
        }
        for desktop_first in (True, False):
            for reason, end in cases.items():
                with self.subTest(reason=reason, desktop_first=desktop_first):
                    if self.chat.project():
                        self.app.window_action('project', {'space': self.chat.space_id, 'do': 'clear'})
                    flip.clear()
                    self.server.close()
                    self.desktop('open', address='127.0.0.1')
                    self.server = self.app.phone
                    self.addCleanup(self.server.close)
                    self.pair()
                    self.request('/state')
                    end()
                    if desktop_first:  # the desktop window's own check closes it before the phone asks
                        self.desktop('status')
                        self.assertIsNone(self.app.phone)
                    self.assertEqual(self.ended(), reason)
                    # The listener stays only to say so: nothing works and nobody can pair again.
                    self.assertEqual(self.ended('/send'), reason)
                    self.request('/pair', headers={'X-Phone': ''}, status=403)
                    self.assertEqual(self.request('/state', headers={'X-Phone': 'bad'}, status=403), {})
                    self.assertTrue(self.server.closed)

    def test_pairing_timeout_space_switch_and_leaving_are_named(self):
        pair = self.request('/pair')
        self.token = pair['token']
        self.server.deadline = time.monotonic() - 1
        self.assertEqual(self.ended(), 'pairing')
        self.desktop('open', address='127.0.0.1')
        self.server = self.app.phone
        self.addCleanup(self.server.close)
        self.pair()
        self.app.switch_to(self.chat.spaces.ensure_single('companion', '陪伴')['id'])
        self.assertEqual(self.ended(), 'space')
        self.assertEqual(self.server.reason, 'space')

    def test_listener_lingers_only_after_a_paired_ending(self):
        with patch.object(web_phone, 'LINGER_SECONDS', 0.6):
            self.pair()
            self.desktop('close')
            time.sleep(0.2)
            self.assertEqual(self.ended(), 'closed')
            for _ in range(40):
                if self.server.socket.fileno() == -1:
                    break
                time.sleep(0.1)
            self.assertEqual(self.server.socket.fileno(), -1)
            self.desktop('open', address='127.0.0.1')
            unpaired = self.app.phone
            unpaired.close('closed')
            self.assertIsNone(unpaired.gone)
            self.assertEqual(unpaired.linger, 0)

    def test_timeout_and_wrong_address(self):
        self.server.deadline = time.monotonic() - 1
        with self.assertRaises(PermissionError):
            self.server.dispatch('/pair', '127.0.0.1', '', {})
        with self.assertRaises(ValueError):
            self.desktop('open', address='0.0.0.0')


class AddressTests(unittest.TestCase):
    def test_qr_contains_the_url_with_valid_error_correction(self):
        url = 'https://192.168.123.234:54321/'
        rows = phone_qr.matrix(url)
        self.assertEqual((len(rows), len(rows[0])), (25, 25))
        self.assertEqual(rows[0][:8], '11111110')
        bits = ''
        columns = [c for c in range(24, -1, -1) if c != 6]
        for i, x in enumerate(columns[::2]):
            for y in range(25) if i % 2 else range(24, -1, -1):
                for col in (x, x - 1):
                    if (col == 6 or y == 6 or (col < 9 and (y < 9 or y > 16)) or (col > 16 and y < 9)
                            or (16 <= col <= 20 and 16 <= y <= 20)):
                        continue
                    bits += str(int(rows[y][col]) ^ int((y + col) % 2 == 0))
        self.assertEqual(len(bits), 359)
        self.assertEqual(int(bits[:4], 2), 4)
        count = int(bits[4:12], 2)
        self.assertEqual(int(bits[12:12 + count * 8], 2).to_bytes(count, 'big'), url.encode())
        for power in range(10):
            value = 0
            for i in range(0, 352, 8):
                for _ in range(power):
                    value = value * 2 ^ (0x11d if value >= 128 else 0)
                value ^= int(bits[i:i + 8], 2)
            self.assertEqual(value, 0)

    def test_lan_only(self):
        for addr in ('10.1.1.1', '192.168.0.6', '172.31.1.1'):
            self.assertTrue(web_phone.private(addr))
        for addr in ('0.0.0.0', '127.0.0.1', '172.32.1.1', '169.254.5.5', '8.8.8.8'):
            self.assertFalse(web_phone.private(addr))
