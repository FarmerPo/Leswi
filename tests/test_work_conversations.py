"""A side thread (附栏) begins empty and shares the workspace's saved memory; the 「新对话 N」 opened from the sidebar's
own button (12-09, removed the same day) stay as ordinary side threads."""
import json
import pathlib
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from memorynet import MemoryNet, chapters, chat_continuity, fetch, lane_background, lanes, layers, own, portable, web
from memorynet.connectors import CLIConnector
from memorynet.groupchat import GroupChat
from memorynet.spaces import Spaces
from tests.test_caretaker import FakeModels
from tests.test_groupchat import FakeMember


class WorkConversationsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.data = self.root / 'data'
        self.enterContext(patch.object(web, 'data_dir', return_value=self.root / 'window'))
        self.addCleanup(own.close_all)
        self.member = FakeMember('测试成员', reply='收到。')

    def open_app(self):
        spaces = Spaces(self.data)
        chat = GroupChat(members={'gpt': self.member}, spaces=spaces, models=FakeModels(), wait=0)
        chat.release_home = self.root / 'release'
        app = web.WebApp(chat)
        def close():
            for room in app.rooms():
                room.close()
        self.addCleanup(close)
        return app

    def action(self, app, action, **body):
        return app.window_action(action, {'space': app.view.space_id, **body})

    def send(self, app, text, tab):
        room = app.view
        with patch.object(room, '_space_thread', side_effect=lambda work, **_: work()):
            self.action(app, 'send', text=text, lane=tab, targets=['gpt'])
        self.assertEqual(room.history_page(lane=tab)[1]['text'], text)
        return self.member.prompts[-1]

    def test_background_send_failures_keep_the_requested_lane(self):
        app = self.open_app()
        room = app.view
        for tab in ('', '星图'):
            for recorded in (False, True):
                with self.subTest(tab=tab, recorded=recorded):
                    def fail(text, **options):
                        self.assertEqual(options.get('lane', ''), tab)
                        if recorded:
                            user = room.net.record('user', text, lane=tab)
                            app.on_engine_event('user', {'id': user, 'text': text}, room=room)
                        raise RuntimeError('发送测试失败')

                    with patch.object(room, 'send', side_effect=fail), patch.object(room, '_space_thread') as thread:
                        self.action(app, 'send', lane=tab, text='失败测试消息', request_id='send', send_window='window')
                        thread.call_args.args[0]()
                    event = app.hub.recent[-1]
                    self.assertEqual(event['kind'], 'failed')
                    self.assertEqual(event['data'], {'lane': tab, 'event_space': room.space_id, 'recorded': recorded,
                                                     'text': '发送测试失败', 'request_id': 'send', 'send_window': 'window'})

    def test_side_thread_starts_blank_with_shared_memory_and_separate_rounds(self):
        app = self.open_app()
        room, net = app.view, app.view.net
        project = self.root / 'project'
        project.mkdir()
        room.set_project(project)
        before = net.record('user', '紫铜罗盘放在工具柜。')
        self.assertNotIn('conversations', app.state())
        for gone in ('new_conversation', 'select_conversation'):
            with self.assertRaises(Exception):
                self.action(app, gone)
        own.save_identity(net, 'gpt', '我记得自己喜欢地图。', None)
        tab = '星图'
        self.assertEqual(app.messages(lane=tab), [])
        self.assertEqual(room.project(), str(project))

        prompt = self.send(app, '蓝星应该怎么找？', tab)
        self.assertFalse(prompt.recent)
        # the main lane's words come only as the background taken when the side thread began (12-14), never as its chat
        background = str(prompt).split(lane_background.SAID_INTRO)
        self.assertEqual(len(background), 2)
        self.assertIn('用户：紫铜罗盘放在工具柜', background[1].split('\n\n')[0])
        self.assertNotIn('紫铜罗盘放在工具柜', background[0])
        self.assertIn('我记得自己喜欢地图', str(prompt))
        self.assertEqual(app.state()['lanes'], [tab])
        late = net.record('ai', '主栏的迟到回复。', member='gpt')
        self.assertEqual(lanes.round_of(net, late), before)
        self.assertEqual(lanes.finished_rounds(net), [])
        old_prompt = self.send(app, '主栏继续。', '')
        self.assertIn('主栏的迟到回复', ''.join(old_prompt.recent))
        self.assertNotIn('蓝星应该怎么找', ''.join(old_prompt.recent))
        prompt = self.send(app, '接着看星图。', tab)
        self.assertIn('蓝星应该怎么找', ''.join(prompt.recent))
        self.assertNotIn('主栏继续', ''.join(prompt.recent))

        writer = room.caretaker.chapters
        writer.online = None
        writer.models.answers = [
            ('蓝星', {'标题': '蓝星定位', '讲了': ['查看星图']}),
            ('紫铜罗盘', {'标题': '紫铜罗盘放置', '讲了': ['紫铜罗盘放在工具柜']}),
        ]
        room.caretaker._chapters(bookmarks=2)
        main_book, new_book = net.db.execute(
            'SELECT o.lane, c.id, c.title FROM chapters c JOIN originals o ON o.id=c.first_round ORDER BY c.first_round').fetchall()
        self.assertEqual((main_book['lane'], main_book['title']), ('', '紫铜罗盘放置'))
        self.assertEqual(new_book['lane'], tab)
        self.assertTrue(writer.write(new_book['id']))
        self.assertEqual(chapters.title(net, new_book['id']), '蓝星定位')
        self.assertIn('紫铜罗盘放置', '\n'.join(fetch.search_memory(room, net, 'gpt', '紫铜罗盘', False)))
        self.assertIn('紫铜罗盘放在工具柜', chapters.search_originals(net, f'#{before}', room.label)[0])
        self.assertEqual(chapters.identity(net, 'gpt'), '我记得自己喜欢地图。')

    def test_old_new_conversations_are_side_threads(self):
        """A save from before 12-09 16:00 with 「新对话 1」 (talked in) and 「新对话 2」 (empty): both show as side threads
        under their names, switch, rename and close like any other, and nothing in them or the old list is changed."""
        app = self.open_app()
        net = app.view.net
        work = net.folder
        first, empty = '~' + 'a' * 19, '~' + 'b' * 19
        old = json.dumps({'active': first, 'items': {first: '新对话 1', empty: '新对话 2'}}, ensure_ascii=False)
        net._set_meta('conversations', old)
        before = net.record('user', '主栏原话')
        original = net.record('user', '新对话内容', lane=first)
        self.action(app, 'draft', lane=first, text='新草稿', seq=1)
        state = app.state()
        self.assertEqual(state['lanes'], [first, empty])
        self.assertEqual(state['lane_titles'], {first: '新对话 1', empty: '新对话 2'})
        self.assertEqual(lanes.where(first, net), '（在附栏「新对话 1」聊的）')
        self.assertEqual([(i['id'], i['text']) for i in app.messages(lane=first)], [(original, '新对话内容')])
        self.assertEqual(app.messages(lane=empty), [])

        with self.assertRaisesRegex(ValueError, '已经有叫「新对话 2」'):
            self.action(app, 'rename_lane', lane=first, title='新对话 2')
        self.assertEqual(self.action(app, 'rename_lane', lane=first, title='星图')['lane_titles'][first], '星图')
        self.assertEqual(self.action(app, 'close_lane', lane=empty)['lanes'], [first])
        app.view.close()

        reopened = self.open_app()
        state = reopened.state()
        self.assertEqual((state['lanes'], state['lane_titles']), ([first], {first: '星图', empty: '新对话 2'}))
        self.assertEqual([(i['id'], i['text']) for i in reopened.messages(lane='')], [(before, '主栏原话')])
        self.assertEqual([(i['id'], i['text']) for i in reopened.messages(lane=first)], [(original, '新对话内容')])
        self.assertEqual(self.action(reopened, 'draft', lane=first)['text'], '新草稿')
        room = reopened.view
        self.assertEqual(room.net._meta('conversations'), old)
        self.assertEqual(self.action(reopened, 'close_lane', lane=first)['lanes'], [])
        self.assertEqual([r['text'] for r in room.net.read_original('gpt', [original], track=False)], ['新对话内容'])
        room.net.record('user', '回到星图', lane=first)  # a new line brings a closed tab back
        self.assertEqual(reopened.state()['lanes'], [first])

        for whole in (False, True):
            with self.subTest(whole=whole):
                p = self.root / f'{whole}.mnx'
                target = self.root / f'import-{whole}'
                password = 'test-passphrase'
                if whole:
                    portable.export_all(room.spaces, room.net, p, password)
                    portable.install_all(p, password, target, room.net.protector)
                    target /= work.relative_to(self.data)
                else:
                    portable.export(room.net, p, password)
                    portable.install(p, password, target, room.net.protector)
                restored = MemoryNet(target, read_only=True, protector=room.net.protector)
                self.addCleanup(restored.close)
                self.assertEqual((lanes.all_lanes(restored), lanes.titles(restored)), ([first], {first: '星图', empty: '新对话 2'}))
                self.assertEqual([r['text'] for r in restored.read_original('gpt', [before, original], track=False)],
                                 ['主栏原话', '新对话内容'])

    def test_old_new_conversation_and_a_side_thread_of_the_same_name(self):
        """0.1.280 let the user's own side thread be called 「新对话 1」 (opened so, or renamed to it) next to the old one.
        The two look different, each keeps its own originals and draft, and a rename writes only that rename."""
        app = self.open_app()
        net = app.view.net
        first, second = '~' + 'a' * 19, '~' + 'b' * 19
        old = json.dumps({'active': '', 'items': {first: '新对话 1', second: '新对话 2'}}, ensure_ascii=False)
        net._set_meta('conversations', old)
        net._set_meta('lane_titles', json.dumps({'甲': '新对话 2'}, ensure_ascii=False))  # renamed onto it in 0.1.280
        in_old = net.record('user', '旧新对话里的话', lane=first)
        in_plain = net.record('user', '普通附栏里的话', lane='新对话 1')
        net.record('user', '甲里的话', lane='甲')
        self.action(app, 'draft', lane=first, text='旧的草稿', seq=1)
        self.action(app, 'draft', lane='新对话 1', text='普通的草稿', seq=1)

        state = app.state()
        self.assertEqual(state['lanes'], [first, '新对话 1', '甲', second])
        self.assertEqual(state['lane_titles'], {first: '新对话 1（旧）', second: '新对话 2（旧）', '甲': '新对话 2'})
        shown = [state['lane_titles'].get(tab, tab) for tab in state['lanes']]
        self.assertEqual(len(set(shown)), len(shown))
        self.assertEqual(lanes.where(first, net), '（在附栏「新对话 1（旧）」聊的）')
        self.assertEqual([i['id'] for i in app.messages(lane=first)], [in_old])
        self.assertEqual([i['id'] for i in app.messages(lane='新对话 1')], [in_plain])
        self.assertEqual(self.action(app, 'draft', lane=first)['text'], '旧的草稿')
        self.assertEqual(self.action(app, 'draft', lane='新对话 1')['text'], '普通的草稿')

        for tab, title in ((first, '新对话 1'), (second, '新对话 2'), ('新对话 1', '新对话 1（旧）')):
            with self.subTest(tab=tab, title=title), self.assertRaisesRegex(ValueError, '已经有叫'):
                self.action(app, 'rename_lane', lane=tab, title=title)
        self.action(app, 'rename_lane', lane=first, title='星图')
        self.action(app, 'rename_lane', lane='新对话 1', title='月相')
        self.assertEqual(json.loads(net._meta('lane_titles')), {'甲': '新对话 2', first: '星图', '新对话 1': '月相'})
        self.assertEqual(app.state()['lane_titles'][second], '新对话 2（旧）')
        self.action(app, 'rename_lane', lane='甲', title='甲')  # back to its own name: 「新对话 2」 is free again
        self.assertEqual(app.state()['lane_titles'], {first: '星图', '新对话 1': '月相', second: '新对话 2'})
        self.assertEqual(json.loads(net._meta('lane_titles')), {first: '星图', '新对话 1': '月相'})
        self.action(app, 'rename_lane', lane=second, title='太阳')
        self.action(app, 'rename_lane', lane=second, title='新对话 2')  # its old name again: nothing of it kept
        self.assertEqual(json.loads(net._meta('lane_titles')), {first: '星图', '新对话 1': '月相'})
        self.assertEqual(net._meta('conversations'), old)
        app.view.close()
        reopened = self.open_app()
        self.assertEqual(reopened.state()['lane_titles'], {first: '星图', '新对话 1': '月相', second: '新对话 2'})
        self.assertEqual([i['id'] for i in reopened.messages(lane='新对话 1')], [in_plain])

    def test_old_new_conversation_and_a_drafted_side_thread_of_the_same_name(self):
        """The user's 「新对话 1」 of 0.1.280 may hold only a draft: nothing said, not listed, its name still taken. The old
        one shows 「新对话 1（旧）」 and each keeps its own draft after a reopen (Codex review 2026-12-09)."""
        app = self.open_app()
        net = app.view.net
        first = '~' + 'a' * 19
        old = json.dumps({'active': '', 'items': {first: '新对话 1'}}, ensure_ascii=False)
        net._set_meta('conversations', old)
        net.record('user', '旧新对话里的话', lane=first)
        self.assertEqual(app.state()['lane_titles'], {first: '新对话 1'})  # nothing of the user's by that name yet
        self.action(app, 'draft', lane='新对话 1', text='普通附栏只存了草稿', seq=1)
        self.action(app, 'draft', lane=first, text='旧的草稿', seq=1)
        self.action(app, 'draft', lane='空的', text='  ', seq=1)  # an empty draft takes no name

        state = app.state()
        self.assertEqual(state['lanes'], [first])
        self.assertEqual(state['lane_titles'], {first: '新对话 1（旧）'})
        with self.assertRaisesRegex(ValueError, '已经有叫'):
            self.action(app, 'rename_lane', lane=first, title='新对话 1')
        self.action(app, 'rename_lane', lane=first, title='空的')
        self.assertEqual(json.loads(net._meta('lane_titles') or '{}'), {first: '空的'})
        with self.assertRaisesRegex(ValueError, '已经有叫'):  # renamed, its old name is still the drafted one's
            self.action(app, 'rename_lane', lane=first, title='新对话 1')
        self.action(app, 'rename_lane', lane=first, title='新对话 1（旧）')
        self.assertEqual(json.loads(net._meta('lane_titles')), {first: '新对话 1（旧）'})
        app.view.close()
        reopened = self.open_app()
        self.assertEqual(reopened.state()['lane_titles'], {first: '新对话 1（旧）'})
        self.assertEqual(self.action(reopened, 'draft', lane='新对话 1')['text'], '普通附栏只存了草稿')
        self.assertEqual(self.action(reopened, 'draft', lane=first)['text'], '旧的草稿')
        self.assertEqual(reopened.view.net._meta('conversations'), old)

    def test_empty_open_side_thread_still_reserves_its_name(self):
        app = self.open_app()
        net, space = app.view.net, app.view.space_id
        old_lane, plain = '~' + 'a' * 19, '新对话 1'
        net._set_meta('conversations', json.dumps({'items': {old_lane: plain}}))
        self.action(app, 'draft', lane=plain, text='普通附栏草稿', seq=1)
        self.assertEqual(app.state()['lane_titles'], {old_lane: '新对话 1（旧）'})
        self.action(app, 'draft', lane=plain, text='', seq=2)

        query = {'space': [space], 'tabs_space': [space], 'open_lane': [plain]}
        state, = app.window_read('/api/state', query)
        self.assertEqual(state['lanes'], [old_lane])
        self.assertEqual(state['lane_titles'], {old_lane: '新对话 1（旧）'})
        with self.assertRaisesRegex(ValueError, '已经有叫'):
            self.action(app, 'rename_lane', lane=old_lane, title=plain, open_lanes=[plain])

        other_window, = app.window_read('/api/state', {**query, 'tabs_space': ['other']})
        self.assertEqual(other_window['lane_titles'], {old_lane: plain})
        closed, = app.window_read('/api/state', {'space': [space]})
        self.assertEqual(closed['lane_titles'], {old_lane: plain})
        self.assertEqual(self.action(app, 'draft', lane=plain)['text'], '')
        self.assertFalse(net._meta('lane_titles'))

    def test_cli_session_never_resumes_another_lane(self):
        app = self.open_app()
        room = app.view
        tab = '星图'
        users = [room.net.record('user', '模拟消息', lane=key) for key in ('', tab, '', tab)]
        prompt = layers.Layered('固定内容', '', [], '当前消息', claude_chat=True, separate_chat_context=True)
        options = {'read': True, 'tool_session': SimpleNamespace(mcp_config={'leswi-memory': {'env': {}}})}
        for provider, implementation in (('claude', 'Session'), ('codex', 'CodexSession')):
            with self.subTest(provider=provider):
                connector = CLIConnector(provider, exe='fake.exe')
                room.members[provider] = connector
                made = []

                def process(_base, _memory, _exe, _read, _system, _env, signature, **_opts):
                    session = Mock(signature=signature, user_id=0, process=Mock(poll=Mock(return_value=None)))
                    made.append(session)

                    def send(_prompt, user, *_args, **_kwargs):
                        session.user_id = user
                        return str(made.index(session)), True

                    session.send.side_effect = send
                    return session

                with patch.object(connector, 'env', return_value={}), patch.object(connector, 'executable', return_value='fake.exe'), \
                        patch.object(chat_continuity.mcp_list, 'for_request', return_value={}), \
                        patch.object(chat_continuity.claude_memory, 'fingerprint', return_value=None), \
                        patch.object(chat_continuity, implementation, side_effect=process):
                    replies = []
                    for user in users:
                        with room._task_scope({provider: {'since': user}}):
                            call = chat_continuity.for_round(room, SimpleNamespace(stats={}), provider, 0, prompt, options)
                            replies.append(call.send_turn(prompt, threading.Event(), **options))
                    self.assertEqual(replies, ['0', '1', '0', '1'])
