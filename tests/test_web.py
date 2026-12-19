"""The window's local service: token, host check, actions, uploads and pushed events (no browser needed)."""
import contextlib
import http.client
import json
import pathlib
import queue
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.parse

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import mcp_list, modes, tray, web
from memorynet.connectors import GPTConnector
from memorynet.groupchat import GroupChat
from memorynet.spaces import Spaces
from memorynet import testrun
from test_caretaker import FakeModels
from test_groupchat import FakeMember


class WelcomeTests(unittest.TestCase):
    """First-use welcome needs the full app, while launcher tests also run with a minimal package."""

    def test_welcome_only_while_nobody_is_connected(self):
        for members, expected in (({}, {'step': 1}), ({'deepseek': FakeMember('模拟连接器')}, None)):
            with self.subTest(members=list(members)), tempfile.TemporaryDirectory() as folder:
                chat = GroupChat(members=members, models=FakeModels(), spaces=Spaces(pathlib.Path(folder)))
                try:
                    self.assertEqual(chat.space()['id'], 'default')
                    self.assertEqual(web.WebApp(chat).state()['welcome'], expected)
                finally:
                    chat.close()

    def test_guide_goes_on_after_the_restart_and_names_the_space(self):
        """User 2026-11-28: members just added need Leswi opened again; the guide goes on from the screen reached."""
        from memorynet import web_guide
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            chat = GroupChat(members={}, models=FakeModels(), spaces=Spaces(root / 'data'))
            try:
                app = web.WebApp(chat)
                self.assertEqual(web_guide.act(app, chat, {'do': 'step', 'step': 2})['welcome']['step'], 2)
                flag = root / 'relaunch.flag'
                with unittest.mock.patch.dict('os.environ', {'LESWI_RELAUNCH': str(flag)}):
                    web_guide.act(app, chat, {'do': 'restart'})
                self.assertTrue(flag.is_file() and app.restarting)
                self.assertEqual(web.closing_reason(app, time.monotonic(), time.monotonic()), '重新打开')
                self.assertEqual(tray.after_close(app, '重新打开', True), 'quit')  # not into the tray
            finally:
                chat.close()
            # opened again: a member is in now, the guide still shows where it was
            again = GroupChat(members={'deepseek': FakeMember('模拟连接器')}, models=FakeModels(), spaces=Spaces(root / 'data'))
            try:
                app = web.WebApp(again)
                self.assertEqual(app.state()['welcome']['step'], 2)
                self.assertTrue(again.spaces.guide()['restarted'])
                app.record_status('deepseek', True, '已连接')
                web_guide.act(app, again, {'do': 'step', 'step': 3})
                with unittest.mock.patch.object(web_guide, 'folder_root', return_value=root / 'Leswi'):
                    shown = web_guide.act(app, again, {'do': 'space', 'kind': 'work', 'name': '小站: 一',
                                                      'work': ['deepseek']})
                self.assertEqual((shown['welcome']['step'], shown['welcome']['kind']), (4, 'work'))
                self.assertEqual(again.space()['name'], '小站: 一')
                self.assertTrue((root / 'Leswi' / '小站_ 一').is_dir())
                self.assertEqual(pathlib.Path(again.project()).resolve(), (root / 'Leswi' / '小站_ 一').resolve())
                with self.assertRaises(ValueError):
                    web_guide.act(app, again, {'do': 'space', 'kind': 'other', 'name': 'x'})
                done = web_guide.act(app, again, {'do': 'done'})
                self.assertIsNone(done['welcome'])
                self.assertEqual(done['appearance'], {'members': ['deepseek']})
                self.assertIsNone(done['first_chat'])
                confirmed = web_guide.act(app, again, {'do': 'confirm_appearance'})
                self.assertEqual(again.spaces.guide(), {'done': True, 'kind': 'work', 'greet': True,
                                                      'target': 'default', 'appearance_confirmed': ['deepseek']})
                # the greeting is Leswi's state, so a reload shows it again (the page shows it while the chat is empty)
                self.assertEqual((confirmed['first_chat'], app.state()['first_chat']), ({'kind': 'work'}, {'kind': 'work'}))
            finally:
                again.close()

    def test_guide_never_takes_over_a_folder_or_file_already_there(self):
        """Codex review 2026-11-28: a folder of that name with things in it, or a file of that name, is left alone;
        when no folder can be made, the space keeps its name and its project."""
        from memorynet import web_guide
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            (root / 'Leswi' / '小站').mkdir(parents=True)
            (root / 'Leswi' / '小站' / '旧.txt').write_text('旧的', encoding='utf-8')
            (root / 'Leswi' / '小站 (2)').write_text('同名文件', encoding='utf-8')
            chat = GroupChat(members={'deepseek': FakeMember('模拟连接器')}, models=FakeModels(), spaces=Spaces(root / 'data'))
            try:
                app = web.WebApp(chat)
                before = (chat.space()['name'], chat.project())
                app.record_status('deepseek', True, '已连接')
                chat.spaces.set_guide({'step': 3})
                pick = {'do': 'space', 'kind': 'work', 'name': '小站', 'work': ['deepseek']}
                with unittest.mock.patch.object(web_guide, 'folder_root', return_value=root / 'Leswi'), \
                        unittest.mock.patch.object(pathlib.Path, 'mkdir', side_effect=PermissionError(13, '拒绝访问')):
                    with self.assertRaisesRegex(ValueError, '没改名'):
                        web_guide.act(app, chat, pick)
                self.assertEqual((chat.space()['name'], chat.project()), before)
                with unittest.mock.patch.object(web_guide, 'folder_root', return_value=root / 'Leswi'):
                    shown = web_guide.act(app, chat, pick)
                made = root / 'Leswi' / '小站 (3)'
                self.assertEqual(pathlib.Path(shown['welcome']['folder']), made)
                self.assertEqual(pathlib.Path(chat.project()).resolve(), made.resolve())
                self.assertEqual([p.name for p in (root / 'Leswi' / '小站').iterdir()], ['旧.txt'])
                self.assertEqual((root / 'Leswi' / '小站 (2)').read_text(encoding='utf-8'), '同名文件')
            finally:
                chat.close()

    def test_new_work_space_gets_a_folder_of_its_name_once(self):
        """User 2026-12-06: a work space made later gets 文档\\Leswi\\name the first time it opens, never a life chat;
        a name already there gets the next number, and a folder that cannot be made is said once."""
        from memorynet import web_guide
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            (root / 'Leswi' / '小站').mkdir(parents=True)
            (root / 'Leswi' / '小站' / '旧.txt').write_text('旧的', encoding='utf-8')
            spaces = Spaces(root / 'data', own_folders=True)
            chat = GroupChat(members={'deepseek': FakeMember('模拟连接器')}, models=FakeModels(), spaces=spaces)
            try:
                app = web.WebApp(chat)
                with unittest.mock.patch.object(web_guide, 'folder_root', return_value=root / 'Leswi'):
                    app.create_space('小站')  # not opened yet: nothing made
                    self.assertFalse((root / 'Leswi' / '小站 (2)').exists())
                    made = next(s for s in spaces.all() if s['name'] == '小站')
                    app._show(made['id'])
                    self.assertEqual(pathlib.Path(app.view.project()).resolve(), (root / 'Leswi' / '小站 (2)').resolve())
                    self.assertNotIn('needs_folder', spaces.get(made['id']))
                    app.view.remove_project(app.view.project())
                    app._show('default')
                    app._show(made['id'])  # taken off the list by the user: not made again
                    self.assertEqual(app.view.projects(), [])
                    self.assertFalse((root / 'Leswi' / '小站 (3)').exists())
                    with unittest.mock.patch.object(web_guide, 'new_folder', side_effect=PermissionError(13, '拒绝访问')):
                        app.create_space('别处', switch=True)
                    self.assertEqual(app.view.project(), '')
                    self.assertNotIn('needs_folder', app.view.space())
                    notices = [e['data']['text'] for e in app.hub.recent if e['kind'] == 'notice']
                    self.assertEqual(sum('没能在 文档\\Leswi 里给「别处」建文件夹' in t for t in notices), 1)
                    life = spaces.create('群', 'life', life='group', members=['a', 'b'])
                    self.assertNotIn('needs_folder', spaces.get(life['id']))
            finally:
                chat.close()

    def test_space_folder_is_never_shared_and_survives_a_break(self):
        """Codex review 2026-12-06: an empty folder already there is not taken; the wizard, a retry, a reopened Leswi
        and the default work space found again after a life-chat guide all get their folder, and only one."""
        import sqlite3
        from memorynet import projects, web_guide
        with contextlib.ExitStack() as test:
            root = pathlib.Path(test.enter_context(tempfile.TemporaryDirectory()))
            (root / 'Leswi' / '小站_一').mkdir(parents=True)  # empty, left by someone else
            test.enter_context(unittest.mock.patch.object(web_guide, 'folder_root', return_value=root / 'Leswi'))
            spaces = Spaces(root / 'data', own_folders=True)
            spaces.set_guide({'done': True})
            chat = GroupChat(members={'deepseek': FakeMember('模拟连接器')}, models=FakeModels(), spaces=spaces)
            test.callback(lambda: [room.close() for room in chat.open_rooms()])
            app = web.WebApp(chat)
            app.record_status('deepseek', True, '已连接')
            # the real wizard; the first time the project list cannot be written
            app.space_action({'do': 'create_start', 'kind': 'work'})
            choose = {'do': 'create_choose', 'name': '小站:一', 'work': ['deepseek']}
            with unittest.mock.patch.object(projects.ProjectsMixin, 'add_project', side_effect=sqlite3.OperationalError('locked')):
                app.space_action(choose)
            first = app.view.space()
            self.assertEqual((first['name'], app.view.project()), ('小站:一', ''))
            self.assertTrue(first['needs_folder'])
            app.space_action(choose)  # asked again on the same space
            self.assertEqual(pathlib.Path(app.view.project()), root / 'Leswi' / '小站_一 (2)')
            self.assertNotIn('made_folder', app.view.space())
            self.assertEqual(list((root / 'Leswi' / '小站_一').iterdir()), [])
            app.space_action({'do': 'create_finish'})
            # another name cleaning to the same folder, closed right after the switch
            other = spaces.create('小站_一')
            spaces.set_current(other['id'])
            for room in chat.open_rooms():
                room.close()
            again = GroupChat(members={'deepseek': FakeMember('模拟连接器')}, models=FakeModels(),
                              spaces=Spaces(root / 'data', own_folders=True))
            test.callback(lambda: [room.close() for room in again.open_rooms()])
            app = web.WebApp(again)
            self.assertEqual(again.space_id, other['id'])
            self.assertEqual(pathlib.Path(again.project()), root / 'Leswi' / '小站_一 (3)')
            # the guide went to a life chat and hid the empty default work space; found again, it gets a folder once
            life = again.spaces.ensure_single('companion', '小伴')
            again.spaces.set_guide({'done': True, 'kind': 'life', 'target': life['id'], 'default_decision': 'empty'})
            self.assertTrue(again.spaces.hidden_default())
            app.space_action({'do': 'restore_default'})
            self.assertEqual(app.view.space_id, 'default')
            self.assertEqual(pathlib.Path(app.view.project()), root / 'Leswi' / '默认空间')
            app.view.remove_project(app.view.project())
            app.space_action({'do': 'restore_default'})
            self.assertEqual(app.view.projects(), [])
            self.assertEqual(sorted(p.name for p in (root / 'Leswi').iterdir()),
                             ['小站_一', '小站_一 (2)', '小站_一 (3)', '默认空间'])

    def test_space_folder_retry_yields_to_a_chosen_project_and_never_stops_opening(self):
        """Codex review 2026-12-06: a folder chosen at the tag after the automatic one failed stands; a done mark that
        cannot be saved when Leswi opens is said and kept for the next opening, the window still opens."""
        import sqlite3
        from memorynet import projects, spaces as spaces_module, web_guide
        with contextlib.ExitStack() as test:
            root = pathlib.Path(test.enter_context(tempfile.TemporaryDirectory()))
            test.enter_context(unittest.mock.patch.object(web_guide, 'folder_root', return_value=root / 'Leswi'))
            mine = root / '我的项目'
            mine.mkdir()
            spaces = Spaces(root / 'data', own_folders=True)
            spaces.set_guide({'done': True})
            chat = GroupChat(members={'deepseek': FakeMember('模拟连接器')}, models=FakeModels(), spaces=spaces)
            test.callback(lambda: [room.close() for room in chat.open_rooms()])
            app = web.WebApp(chat)
            with unittest.mock.patch.object(projects.ProjectsMixin, 'add_project', side_effect=sqlite3.OperationalError('locked')):
                app.create_space('小站', switch=True)
            made = app.view.space()
            self.assertTrue(made['needs_folder'])
            app.view.choose_project(app.view.add_project(str(mine))['id'])  # the user's own folder, at the tag
            app._show('default')
            app._show(made['id'])
            self.assertEqual(pathlib.Path(app.view.project()), mine.resolve())
            self.assertNotIn('needs_folder', app.view.space())
            # bound, but the done mark is not saved, in the window and again when Leswi opens
            with unittest.mock.patch.object(spaces_module.Spaces, 'folder_given', side_effect=OSError(28, '磁盘已满')):
                app.create_space('别处', switch=True)
            other = app.view.space()
            bound = app.view.project()
            self.assertEqual(pathlib.Path(bound), root / 'Leswi' / '别处')
            self.assertTrue(app.view.space()['needs_folder'])
            for room in chat.open_rooms():
                room.close()
            again = GroupChat(members={'deepseek': FakeMember('模拟连接器')}, models=FakeModels(),
                              spaces=Spaces(root / 'data', own_folders=True))
            test.callback(lambda: [room.close() for room in again.open_rooms()])
            # the disk is so full the notice cannot be recorded either: the first window's state still carries it, once
            with unittest.mock.patch.object(spaces_module.Spaces, '_save', side_effect=OSError(28, '磁盘已满')), \
                    unittest.mock.patch.object(GroupChat, 'keep_notice', lambda *a, **k: None):
                app = web.WebApp(again)
            self.assertEqual((again.space_id, again.project()), (other['id'], bound))
            self.assertTrue(again.space()['needs_folder'])
            notices = [e['data']['text'] for e in app.hub.recent if e['kind'] == 'notice']
            self.assertTrue(any('没能存下「别处」的文件夹设置' in t for t in notices))
            self.assertEqual(len(again.notices(30)), 1)  # only the one said in the window before, nothing new kept
            opening = app.state()['opening_notes']
            self.assertEqual(len(opening), 1)
            self.assertIn('没能存下「别处」的文件夹设置', opening[0])
            self.assertEqual(app.state()['opening_notes'], [])
            self.assertTrue(Spaces(root / 'data', own_folders=True).get(other['id'])['needs_folder'])
            app._show('default')
            app._show(other['id'])  # saved this time: done, nothing new made
            self.assertNotIn('needs_folder', Spaces(root / 'data', own_folders=True).get(other['id']))
            self.assertEqual(sorted(p.name for p in (root / 'Leswi').iterdir()), ['别处', '小站'])

    def test_guide_work_space_admits_members_who_become_available_later(self):
        from memorynet import web_guide

        root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        roster = {m: FakeMember(m) for m in ('deepseek', 'claude', 'codex')}
        chat = GroupChat(members=roster, models=FakeModels(), spaces=Spaces(root))
        try:
            chat.spaces.set_guide({'step': 3})
            app = web.WebApp(chat)
            for member in ('deepseek', 'claude'):
                app.record_status(member, True, '已连接')
            self.assertEqual([m['id'] for m in app.state()['welcome']['work_choices']], ['deepseek', 'claude'])
            with unittest.mock.patch.object(web_guide, 'folder_root', return_value=root / 'Leswi'):
                app.window_action('welcome', {'space': 'default', 'do': 'space', 'kind': 'work', 'name': '小站',
                                              'work': ['deepseek']})
            self.assertNotIn('claude', chat.members)
            stage = app.window_action('import_assistant_open', {'space': 'default', 'kind': 'work', 'welcome': True})
            self.assertEqual(set(stage['members']), {'deepseek'})
            app.window_action('import_assistant_cancel', {'space': 'default', 'kind': 'work', 'welcome': True,
                                                         'id': stage['id']})
            app.window_action('welcome', {'space': 'default', 'do': 'done'})
        finally:
            chat.close()

        reopened = GroupChat(members={m: FakeMember(m) for m in (*roster, 'gpt')}, models=FakeModels(),
                             spaces=Spaces(root))
        self.addCleanup(reopened.close)
        self.assertEqual(set(reopened.members), {'deepseek', 'codex', 'gpt'})
        stage = web.WebApp(reopened).window_action('import_assistant_open', {'space': 'default', 'kind': 'work'})
        self.assertEqual(set(stage['members']), set(reopened.members))

    def test_guide_adds_a_member_in_the_open_window_and_confirms_appearance_once(self):
        from memorynet import members

        with contextlib.ExitStack() as test:
            folder = test.enter_context(tempfile.TemporaryDirectory())
            root = pathlib.Path(folder)
            keys = unittest.mock.Mock()
            registry = members.Registry(root, keys=keys)
            registry.initialize()
            old, new = FakeMember('已接入'), FakeMember('Codex')
            new.login = unittest.mock.Mock()
            chat = GroupChat(members={'deepseek': old}, models=FakeModels(), spaces=Spaces(root))
            test.callback(chat.close)
            app = web.WebApp(chat)

            def act(action, **data):
                return app.window_action(action, {'space': 'default', **data})

            with (unittest.mock.patch.object(web, 'data_dir', return_value=root),
                  unittest.mock.patch.object(members, 'KeyStore', return_value=keys),
                  unittest.mock.patch.object(members, 'builtin_connector', return_value=new),
                  unittest.mock.patch.object(app, 'check_members') as check_members,
                  unittest.mock.patch.object(web.web_guide, 'folder_root', return_value=root / 'Leswi')):
                act('welcome', do='step', step=2)
                result = act('member', do='hide', id='codex', hidden=False)
                self.assertIs(chat.work_members['deepseek'], old)
                self.assertIs(chat.work_members['codex'], new)
                self.assertFalse(app.restarting)
                self.assertFalse(next(m for m in result['connections'] if m['id'] == 'codex')['by_key'])
                check_members.assert_called_once_with('codex', waits=())

                for member in ('deepseek', 'codex'):
                    app.record_status(member, True, '已登录')
                act('welcome', do='step', step=3)
                legacy = chat.spaces.guide()
                legacy.pop('known_work')
                legacy['work_members'] = ['deepseek', 'codex']
                chat.spaces.set_guide(legacy)
                act('welcome', do='space', kind='work', name='我的项目', work=['deepseek', 'codex'])
                self.assertEqual(set(chat.members), {'deepseek', 'codex'})
                act('member_name', member='codex', name='小克', nicks='小 C')
                self.assertIsNone(act('welcome', do='done')['first_chat'])
                self.assertEqual(web.web_guide.state(chat)['appearance'], {'members': ['codex']})
                self.assertEqual(Spaces(root).guide()['appearance_pending'], ['codex'])
                act('member_name', member='codex', name='可可')
                self.assertEqual(chat.names.get('codex'), {'name': '可可', 'nicks': ['小 C']})
                self.assertEqual(act('welcome', do='confirm_appearance')['first_chat'], {'kind': 'work'})
                self.assertIsNone(act('welcome', do='done')['appearance'])
                self.assertNotIn('appearance_pending', Spaces(root).guide())

    def test_guide_adds_an_api_member_without_reopening(self):
        from memorynet import members

        root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        chat = GroupChat(members={}, models=FakeModels(), spaces=Spaces(root))
        self.addCleanup(chat.close)
        app = web.WebApp(chat)
        keys = unittest.mock.Mock()
        keys.load.return_value = 'test-only-key'
        with (unittest.mock.patch.object(web, 'data_dir', return_value=root),
              unittest.mock.patch.object(members, 'KeyStore', return_value=keys),
              unittest.mock.patch.object(members, 'fetch_models', return_value=['deepseek-chat']),
              unittest.mock.patch.object(members, 'try_chat')):
            app.window_action('welcome', {'space': 'default', 'do': 'step', 'step': 2})
            app.window_action('member', {'space': 'default', 'do': 'add', 'preset': 'deepseek', 'key': 'test-only-key'})
            self.assertIn('deepseek', chat.work_members)
            app.window_action('member', {'space': 'default', 'do': 'custom', 'label': 'Fixture API',
                                         'base_url': 'https://example.test/v1', 'model': 'fixture', 'key': 'test-only-key'})
            self.assertIn('fixture-api', chat.work_members)
            self.assertEqual(Spaces(root).guide()['added_work'], ['deepseek', 'fixture-api'])
            self.assertFalse(app.restarting)

    def test_companion_guide_reuses_the_chosen_chat_and_confirms_appearance_once(self):
        from memorynet import web_guide

        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as cleanup:
            chat = GroupChat(members={'deepseek': FakeMember('模拟连接器')}, models=FakeModels(),
                             spaces=Spaces(pathlib.Path(folder)))
            cleanup.callback(chat.close)
            app = web.WebApp(chat)
            app.record_status('deepseek', True, '已连接')
            from tests.test_two_rooms import TwoRoomsTests

            rooms = TwoRoomsTests()
            rooms.root = chat.root
            (chat.root / 'plugins').mkdir(exist_ok=True)
            rooms.add_companion(app, 'mia', '米娅')
            rooms.add_companion(app, 'second', '另一位')
            single = chat.spaces.single_of('second')
            count = len(chat.spaces.lives())
            web_guide.act(app, chat, {'do': 'step', 'step': 2})
            web_guide.act(app, chat, {'do': 'step', 'step': 3})
            pick = {'do': 'space', 'kind': 'life', 'companion': 'second'}
            chosen = web_guide.act(app, chat, pick)
            target = app.view
            self.assertEqual(target.space_id, single['id'])
            self.assertEqual(target.space()['members'], ['second'])
            self.assertEqual(chosen['welcome']['step'], 4)
            with self.assertRaisesRegex(ValueError, '首次引导'):
                app.window_action('send', {'space': target.space_id, 'text': '不应提前发出'})
            web_guide.act(app, target, {'do': 'step', 'step': 3})
            self.assertEqual(Spaces(chat.root).guide()['life_member'], 'second')
            web_guide.act(app, target, pick)
            self.assertEqual(len(chat.spaces.lives()), count)
            done = web_guide.act(app, target, {'do': 'done'})
            self.assertEqual(done['target'], single['id'])
            self.assertEqual(done['appearance'], {'members': ['second']})
            self.assertIsNone(done['first_chat'])
            self.assertTrue(done['hidden_default'])
            self.assertNotIn('default', {s['id'] for s in app.state()['spaces']})
            self.assertEqual(Spaces(chat.root).current()['id'], single['id'])
            confirmed = web_guide.act(app, target, {'do': 'confirm_appearance'})
            self.assertIsNone(confirmed['appearance'])
            self.assertIsNone(confirmed['first_chat'])
            self.assertIsNone(web_guide.act(app, target, {'do': 'done'})['appearance'])
            app.switch_to('default')
            self.assertEqual(app.view.space_id, single['id'])
            restored = app.space_action({'do': 'restore_default'})
            self.assertEqual(restored['space']['id'], 'default')
            self.assertFalse(restored['hidden_default'])
            self.assertEqual(len(chat.spaces.lives()), count)

    def test_companion_guide_requires_an_available_companion(self):
        from memorynet import web_guide

        with tempfile.TemporaryDirectory() as folder:
            chat = GroupChat(members={'deepseek': FakeMember('模拟连接器')}, models=FakeModels(),
                             spaces=Spaces(pathlib.Path(folder)))
            try:
                app = web.WebApp(chat)
                chat.spaces.set_guide({'step': 3})
                with self.assertRaisesRegex(ValueError, '角色卡'):
                    web_guide.act(app, chat, {'do': 'space', 'kind': 'life', 'companion': 'deepseek'})
                with self.assertRaisesRegex(ValueError, '先在引导'):
                    web_guide.act(app, chat, {'do': 'done'})
                self.assertEqual(chat.spaces.guide()['step'], 3)
                self.assertEqual(chat.space_id, 'default')
            finally:
                chat.close()

    def test_initial_default_is_preserved_when_used_or_unknown(self):
        from memorynet.web_guide import default_decision

        for signal, expected in (('project', 'projects'), ('side', 'content'), ('archive', 'content'),
                                 ('last', 'used'), ('relay', 'tasks'), ('unknown', 'unknown'), ('error', 'unknown')):
            with self.subTest(signal=signal), tempfile.TemporaryDirectory() as folder:
                path = pathlib.Path(folder)
                spaces = Spaces(path)
                chat = GroupChat(members={}, models=FakeModels(), spaces=spaces)
                try:
                    self.assertEqual(default_decision(chat), 'empty')
                    if signal == 'project':
                        project = path / 'project'
                        project.mkdir()
                        chat.add_project(project)
                    elif signal == 'side':
                        chat.net.record('user', '保留附栏的话', lane='另一个附栏')
                    elif signal == 'archive':
                        chat.net.db.execute('CREATE TABLE work_imports(id INTEGER)')
                        chat.net.db.execute('INSERT INTO work_imports VALUES(1)')
                    elif signal == 'last':
                        spaces.set_current('default')
                    elif signal == 'relay':
                        chat.relay.create('', [{'member': 'codex', 'what': '保留未完成接力'}])
                    elif signal == 'unknown':
                        spaces.state.pop('initial_default')
                    else:
                        chat.net._set_meta('projects', '无法读取')
                    self.assertEqual(default_decision(chat), expected)
                finally:
                    chat.close()

    def test_guide_restart_without_launcher_says_what_to_do(self):
        from memorynet import web_guide
        app = unittest.mock.Mock(restarting=False)
        with tempfile.TemporaryDirectory() as folder, unittest.mock.patch.dict('os.environ', {'LESWI_RELAUNCH': ''}):
            with self.assertRaisesRegex(RuntimeError, '托盘'):
                web_guide.restart(app, home=folder)
        self.assertFalse(app.restarting)


class WebTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        # Window port and attention settings must never come from the running user's profile.
        window_data = pathlib.Path(t.name) / 'window-data'
        window_data.mkdir()
        self.enterContext(unittest.mock.patch.object(web, 'data_dir', return_value=window_data))
        self.member = FakeMember('codex', reply='**收到**')
        self.chat = GroupChat(members={'codex': self.member, 'claude': FakeMember('claude', reply='好')}, models=FakeModels(),
                              spaces=Spaces(pathlib.Path(t.name)), autosave_seconds=3600)
        self.app = web.WebApp(self.chat)
        # Keep a real server per test, but let shutdown notice the stop request within one short poll.
        serve = web.QuietServer.serve_forever
        with unittest.mock.patch.object(web.QuietServer, 'serve_forever', lambda server: serve(server, poll_interval=.02)):
            self.app.serve()
        self.addCleanup(self.app.server.server_close)
        self.chat.start()
        self.addCleanup(lambda: (self.app.server.shutdown(), self.chat.caretaker.stop(save=False), self.chat.net.db.close()))
        self.port = self.app.server.server_port

    def call(self, method, path, body=None, token=True, host='127.0.0.1', raw=None, scope=True):
        if scope and method == 'POST':
            url = urllib.parse.urlsplit(path)
            if url.path.startswith('/api/do/') and raw is None:
                body = {'space': self.app.view.space_id, **(body or {})}
            elif url.path in ('/api/avatar', '/api/upload', '/api/plugins/upload') and 'space' not in urllib.parse.parse_qs(url.query, keep_blank_values=True):
                path += ('&' if url.query else '?') + urllib.parse.urlencode({'space': self.app.view.space_id})
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        headers = {'Host': f'{host}:{self.port}'}
        if token:
            headers['X-Leswi-Token'] = self.app.token
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        conn.request(method, path, body=data, headers=headers)
        r = conn.getresponse()
        payload = r.read()
        conn.close()
        try:
            return r.status, json.loads(payload)
        except ValueError:
            return r.status, payload

    def test_the_members_yard_is_served_with_its_chinese_folder_names(self):
        # 2026-11-07: the yard moved into Leswi (webui/yard); its third-party motions sit in 第三方动作/.
        status, page = self.call('GET', '/yard/dyn.html', token=False)
        self.assertEqual(status, 200)
        self.assertIn(b'yard_world.js', page)
        status, _ = self.call('GET', '/yard/' + urllib.parse.quote('第三方动作/授权账本.md'), token=False)
        self.assertEqual(status, 200)
        status, _ = self.call('GET', '/yard/' + urllib.parse.quote('../../web.py'), token=False)
        self.assertEqual(status, 404)  # nothing outside the window's own folder

    def test_on_the_developer_computer_the_home_opens_the_yard_in_the_source(self):
        # User decision 2026-11-07: the members change the yard in Leswi's source; the home shows it on the next click.
        with tempfile.TemporaryDirectory() as t:
            yard = pathlib.Path(t) / 'memorynet' / 'webui' / 'yard'
            yard.mkdir(parents=True)
            (yard / 'dyn.html').write_text('source yard', encoding='utf-8')
            (yard.parent / 'app.js').write_text('source app', encoding='utf-8')
            with unittest.mock.patch('memorynet.watch.dev_source', return_value=pathlib.Path(t)):
                self.app.yard_root = web.yard_root()
            status, page = self.call('GET', '/yard/dyn.html', token=False)
            self.assertEqual((status, page), (200, b'source yard'))
            status, _ = self.call('GET', '/yard/' + urllib.parse.quote('../app.js'), token=False)
            self.assertEqual(status, 404)  # only the yard comes from the source, nothing beside it
            status, page = self.call('GET', '/app.js', token=False)
            self.assertNotEqual(page, b'source app')  # the window itself is still the installed version
            with unittest.mock.patch('memorynet.watch.dev_source', return_value=None):
                self.assertEqual(web.yard_root(), web.STATIC)  # no source: the yard that came with the version

    def test_a_not_logged_in_at_start_is_asked_again_and_a_reply_clears_it(self):
        # Found 2026-10-28: Codex showed "未登录" on every start although it was logged in.
        answers = iter([(False, '未登录'), (True, '已登录 · ChatGPT 账号')])
        self.member.status = lambda: next(answers)
        self.member.last_status_raw = '退出码 1：Not logged in'
        logs = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__('shutil').rmtree(logs, ignore_errors=True))
        with unittest.mock.patch.object(web, 'data_dir', lambda: logs):
            self.app.check_members('codex', waits=(0, 0))
            for _ in range(50):
                if 'codex' in self.app.login_status:
                    break
                time.sleep(.05)
        self.assertEqual(self.app.login_status['codex'], (True, '已登录 · ChatGPT 账号'))
        self.assertIn('Not logged in', (logs / 'status.log').read_text(encoding='utf-8'))  # what Codex said is kept
        # Still red after every try: an answer from her clears it
        self.app.login_status['codex'] = (False, '未登录')
        self.member.status = lambda: (True, '已登录')
        self.app.on_engine_event('reply', {'member': 'codex', 'text': '好'})
        for _ in range(50):
            if self.app.login_status['codex'][0]:
                break
            time.sleep(.05)
        self.assertEqual(self.app.login_status['codex'], (True, '已登录'))

    def test_the_refresh_beside_members_asks_again_at_once(self):
        # 2026-11-22: after logging in in the browser the sidebar stayed "未登录" until someone talked.
        self.app.login_status['codex'] = (False, '未登录')
        self.member.status = lambda: (True, '已登录')
        status, out = self.call('POST', '/api/do/recheck', {})
        self.assertEqual((status, out['ok']), (200, True))
        for _ in range(50):
            if self.app.login_status['codex'][0]:
                break
            time.sleep(.05)
        self.assertEqual(self.app.login_status['codex'], (True, '已登录'))

    def test_member_install_opens_only_the_fixed_official_pages_in_the_system_browser(self):
        from memorynet.web_spaces import MEMBER_INSTALL_URLS
        expected = {'codex': 'https://developers.openai.com/codex/cli/',
                    'claude': 'https://code.claude.com/docs/en/setup'}
        self.assertEqual(MEMBER_INSTALL_URLS, expected)
        with unittest.mock.patch('memorynet.web_spaces.webbrowser.open', return_value=True) as opened:
            for member, url in expected.items():
                with self.subTest(member=member):
                    # No room is required, even during first-time setup; caller-supplied URLs are ignored.
                    status, result = self.call('POST', '/api/do/member_install',
                                               {'member': member, 'url': 'file:///C:/not-allowed'}, scope=False)
                    self.assertEqual((status, result), (200, {'ok': True}))
                    opened.assert_called_with(url, new=2)
            self.assertEqual(opened.call_count, 2)
            opened.reset_mock()
            for member in ('gpt', 'https://example.com/', 'file:///C:/bad', '', None, [], {}):
                with self.subTest(bad_member=member):
                    status, _ = self.call('POST', '/api/do/member_install', {'member': member}, scope=False)
                    self.assertEqual(status, 400)
            status, _ = self.call('POST', '/api/do/member_install', {'member': 'codex'}, token=False, scope=False)
            self.assertEqual(status, 403)
            opened.assert_not_called()

    def test_member_install_reports_a_browser_open_failure(self):
        with unittest.mock.patch('memorynet.web_spaces.webbrowser.open', return_value=False) as opened:
            status, result = self.call('POST', '/api/do/member_install', {'member': 'claude'}, scope=False)
            self.assertEqual(status, 400)
            self.assertIn('复制安装网址', result['error'])
            opened.assert_called_once_with('https://code.claude.com/docs/en/setup', new=2)

    def test_open_link_hands_web_links_to_the_default_browser(self):
        # (user 2026-12-05: a link in the chat opened a bare Edge; it should open in their own Chrome)
        with unittest.mock.patch('memorynet.web_spaces.webbrowser.open', return_value=True) as opened:
            status, result = self.call('POST', '/api/do/open_link', {'url': 'https://example.com/a?b=1'}, scope=False)
            self.assertEqual((status, result), (200, {'ok': True}))
            opened.assert_called_once_with('https://example.com/a?b=1', new=2)
            opened.reset_mock()
            for url in ('file:///C:/Windows/notepad.exe', 'javascript:alert(1)', 'https://u:p@example.com/',
                        'https://exa mple.com/', 'https:///nohost', '', None, ['https://example.com/'],
                        'https://example.com/' + 'a' * 5000,
                        # Codex 12-05 review: Unicode spaces, DEL, format chars and bad ports passed the old check
                        'https://example.com/ x', 'https://example.com/　', 'https://example.com/ ',
                        'https://example.com/\x7f', 'https://example.com/​x', 'https://example.com:99999/',
                        'https://example.com:abc/', 'https://example.com:0/', 'https://[::1/'):
                with self.subTest(url=url):
                    status, result = self.call('POST', '/api/do/open_link', {'url': url}, scope=False)
                    self.assertEqual((status, result['error']), (400, '只能打开 http 或 https 网址。'))
            status, _ = self.call('POST', '/api/do/open_link', {'url': 'https://example.com/'}, token=False, scope=False)
            self.assertEqual(status, 403)
            opened.assert_not_called()
        with unittest.mock.patch('memorynet.web_spaces.webbrowser.open', return_value=False):
            status, result = self.call('POST', '/api/do/open_link', {'url': 'https://example.com/'}, scope=False)
            self.assertEqual(status, 400)
            self.assertIn('复制网址', result['error'])

    def test_keep_awake_ac_preference_is_live_persistent_and_strict(self):
        path = '/api/do/attention_settings'
        self.assertTrue(self.app.keep_awake_ac)
        status, prefs = self.call('POST', path, {'keep_awake_ac': False})
        self.assertEqual((status, prefs['keep_awake_ac'], self.app.keep_awake_ac), (200, False, False))
        self.call('POST', path, {'theme': 'light'})
        for bad in (1, 'false', None, []):
            self.assertNotEqual(self.call('POST', path, {'keep_awake_ac': bad})[0], 200)
        self.assertFalse(self.app.keep_awake_ac)
        self.assertFalse(self.app.attention_settings()['keep_awake_ac'])
        with unittest.mock.patch.object(web.os, 'replace', side_effect=OSError('write failed')):
            with self.assertRaises(OSError):
                self.app.attention_settings({'keep_awake_ac': True})
        self.assertFalse(self.app.keep_awake_ac)
        self.assertEqual(self.call('POST', path, {'keep_awake_ac': True})[0], 200)
        self.assertTrue(self.app.keep_awake_ac)
        self.assertEqual(self.app.attention_settings()['theme'], 'light')

    def test_window_language_is_kept_per_computer_and_checked(self):
        # (user 2026-11-19: the window follows the system language; settings can pin Chinese or English)
        status, prefs = self.call('POST', '/api/do/attention_settings', {})
        self.assertEqual((status, prefs['language']), (200, 'auto'))
        status, prefs = self.call('POST', '/api/do/attention_settings', {'language': 'en'})
        self.assertEqual((status, prefs), (200, {'sound': True, 'popup': True, 'keep_awake_ac': True, 'language': 'en', 'theme': 'dark',
                                                 'life_hidden': False, 'work_space_order': []}))
        status, prefs = self.call('POST', '/api/do/attention_settings', {'sound': False})
        self.assertEqual((prefs['language'], prefs['sound']), ('en', False))  # one switch does not reset another
        for bad in ('fr', True, None, ''):
            with self.subTest(bad=bad):
                status, _ = self.call('POST', '/api/do/attention_settings', {'language': bad})
                self.assertNotEqual(status, 200)
                self.assertEqual(self.app.attention_settings()['language'], 'en')
        (web.data_dir() / 'attention.json').write_text('{"language": "xx", "popup": false}', encoding='utf-8')
        self.assertEqual(self.app.attention_settings(), {'sound': True, 'popup': False, 'keep_awake_ac': True, 'language': 'auto', 'theme': 'dark',
                                                         'life_hidden': False, 'work_space_order': []})

    def test_client_language_controls_the_next_prompt_sent_to_a_member(self):
        path = '/api/do/attention_settings'
        text = '原话保留。Please answer in French.'
        self.chat.net.record('user', '旧对话不翻译')
        for settings, english in (({'system_language': 'en'}, True),
                                  ({'language': 'zh'}, False),
                                  ({'language': 'en', 'system_language': 'zh'}, True),
                                  ({'language': 'auto'}, False)):
            with self.subTest(settings=settings):
                self.assertEqual(self.call('POST', path, settings)[0], 200)
                self.chat.send(text, targets=['codex'])
                sent = self.member.prompts[-1]
                self.assertEqual(sent.english, english)
                self.assertEqual(sent.user, text)
                self.assertIn('旧对话不翻译', '\n'.join(sent.recent))
                self.assertEqual('Reply in the language the user requests' in sent.base, english)
                self.assertEqual('回复语言：用户说了用哪种语言就照办' in sent.base, not english)
                self.assertEqual('[File delivery]' in sent.base, english)
                self.assertEqual(sent.base.count('Mermaid'), 1)
        self.assertNotIn('system_language', json.loads((web.data_dir() / 'attention.json').read_text(encoding='utf-8')))

    def test_hidden_companion_area_is_kept_per_computer_not_per_port(self):
        # (user 2026-12-03: the hidden companion area must stay hidden when the window comes back on another port)
        status, prefs = self.call('POST', '/api/do/attention_settings', {'life_hidden': True})
        self.assertEqual((status, prefs['life_hidden']), (200, True))
        status, prefs = self.call('POST', '/api/do/attention_settings', {'theme': 'light'})
        self.assertTrue(prefs['life_hidden'])  # one switch does not reset another
        self.assertTrue(json.loads((web.data_dir() / 'attention.json').read_text(encoding='utf-8'))['life_hidden'])
        for bad in ('1', 1, None):
            with self.subTest(bad=bad):
                status, _ = self.call('POST', '/api/do/attention_settings', {'life_hidden': bad})
                self.assertNotEqual(status, 200)
                self.assertTrue(self.app.attention_settings()['life_hidden'])
        self.call('POST', '/api/do/attention_settings', {'life_hidden': False})
        self.assertFalse(self.app.attention_settings()['life_hidden'])

    def test_window_theme_is_kept_per_computer_and_checked(self):
        # (user 2026-11-23: a white version of the window; dark stays the default)
        status, prefs = self.call('POST', '/api/do/attention_settings', {})
        self.assertEqual((status, prefs['theme']), (200, 'dark'))
        for theme in ('light', 'auto', 'dark', 'light'):
            status, prefs = self.call('POST', '/api/do/attention_settings', {'theme': theme})
            self.assertEqual((status, prefs['theme']), (200, theme))
        status, prefs = self.call('POST', '/api/do/attention_settings', {'language': 'en'})
        self.assertEqual((prefs['theme'], prefs['language']), ('light', 'en'))  # one switch does not reset another
        for bad in ('white', True, None, ''):
            with self.subTest(bad=bad):
                status, _ = self.call('POST', '/api/do/attention_settings', {'theme': bad})
                self.assertNotEqual(status, 200)
                self.assertEqual(self.app.attention_settings()['theme'], 'light')
        (web.data_dir() / 'attention.json').write_text('{"theme": "sepia"}', encoding='utf-8')
        self.assertEqual(self.app.attention_settings()['theme'], 'dark')

    def test_ordinary_startup_defaults_follow_installer_and_saved_settings_win(self):
        root = web.data_dir()
        (root / 'install-language').write_text('en', encoding='ascii')
        with (unittest.mock.patch.object(web, 'ORDINARY', True),
              unittest.mock.patch.object(web, 'DEFAULT_THEME', 'light')):
            self.assertEqual((self.app.attention_settings()['language'], self.app.attention_settings()['theme']), ('en', 'light'))
            self.assertTrue(self.chat.prompt_english())
            status, html = self.call('GET', '/')
            self.assertEqual(status, 200)
            self.assertIn(b'data-theme="light"', html)
            self.app.attention_settings({'language': 'auto', 'theme': 'dark'})
            self.assertEqual((self.app.attention_settings()['language'], self.app.attention_settings()['theme']), ('auto', 'dark'))
            self.assertIn(b'data-theme="dark"', self.call('GET', '/')[1])

    def test_desktop_attention_only_sends_sound_with_a_native_popup(self):
        from memorynet import desktop_window

        mock = unittest.mock
        self.app.notification_tray = mock.Mock()
        notify = self.app.notification_tray.notify
        title = web.WINDOW_TITLE
        notice = {'title': '验收回复了', 'body': '打开 Leswi'}
        body = {'title': title, 'notice': notice}
        with (mock.patch.object(desktop_window, 'window_attention', return_value={'away': True, 'flashed': True}) as window,
              mock.patch.object(desktop_window, 'time', mock.Mock(wraps=desktop_window.time)) as clock):
            clock.monotonic.return_value = 10
            notify.return_value = True
            status, result = self.call('POST', '/api/do/attention', body)
            self.assertEqual((status, result['native'], result['sound']), (200, True, True))
            window.assert_called_once_with(title, 'alert')
            notify.assert_called_once_with(notice['title'], notice['body'], sound=True)
            self.assertTrue(self.call('POST', '/api/do/attention', body)[1]['throttled'])
            notify.assert_called_once()

            clock.monotonic.return_value = 13
            self.app.attention_settings({'sound': False})
            status, result = self.call('POST', '/api/do/attention', body)
            self.assertEqual((status, result['native'], result['sound']), (200, True, False))
            notify.assert_called_with(notice['title'], notice['body'], sound=False)
            notify.reset_mock()

            clock.monotonic.return_value = 16
            self.app.attention_settings({'popup': False, 'sound': True})
            self.assertFalse(self.call('POST', '/api/do/attention', body)[1]['popup'])
            notify.assert_not_called()

            clock.monotonic.return_value = 19
            self.app.attention_settings({'popup': True})
            window.return_value = {'away': False, 'flashed': False}
            self.assertFalse(self.call('POST', '/api/do/attention', body)[1]['away'])
            notify.assert_not_called()

            clock.monotonic.return_value = 22
            window.return_value = {'away': True, 'flashed': True}
            self.call('POST', '/api/do/attention', dict(body, mode='seen'))
            self.call('POST', '/api/do/attention', {'title': title})
            notify.assert_not_called()

    def test_a_home_round_ending_sends_no_system_popup(self):
        # (user 2026-11-16: in the home, every waking popped a system notification -- one message, several pops)
        q = self.app.hub.subscribe(10 ** 9)
        self.addCleanup(self.app.hub.unsubscribe, q)
        self.app.on_engine_event('free', {'member': 'codex', 'home': True})
        self.app.on_engine_event('error', {'member': 'codex', 'text': '在家这次没有回复：x', 'home': True})
        self.app.on_engine_event('free', {'member': 'codex', 'attention_execution': 'same-round'})
        kinds = []
        while not q.empty():
            item = q.get_nowait()
            if item['kind'] == 'attention_event':
                event = item['data']['event']
                kinds.append((item['kind'], (item['data']['kind'], event['member'], event['execution'])))
            else:
                kinds.append((item['kind'], None))
        self.assertEqual([k for k in kinds if k[0] == 'attention_event'], [('attention_event', ('free', 'codex', 'same-round'))])
        self.assertEqual([k[0] for k in kinds].count('free'), 2)  # the window still learns she is free

    def test_background_reply_notification_uses_the_originating_members_name_and_avatar(self):
        from test_attachments import PNG

        member = 'imported-persona-test'
        work = self.chat
        life = work.room(work.spaces.ensure_single(member, '小岚')['id'])
        self.addCleanup(life.close_room)
        person = FakeMember('小岚')
        avatar = work.net.folder / '小岚.png'
        avatar.write_bytes(PNG)
        person.avatar = avatar
        life.members = {member: person}
        self.assertNotIn(member, work.members)
        q = self.app.hub.subscribe(10 ** 9)
        self.addCleanup(self.app.hub.unsubscribe, q)
        self.app.on_engine_event('reply', {'id': 1, 'member': member, 'text': '聊天内容'}, room=life)
        notice = q.get_nowait()
        self.assertEqual((notice['kind'], notice['data']['kind']), ('attention_event', 'reply'))
        event = notice['data']['event']
        self.assertEqual((event['label'], event['scope']), ('小岚', life.space_id))
        self.assertNotIn('text', event)
        self.assertEqual(self.call('GET', event['avatar'], token=False), (200, PNG))

    def test_background_checkpoints_and_parallel_completion_do_not_announce_member_finished(self):
        room = self.chat.room(self.chat.spaces.create('游戏验收')['id'])
        self.addCleanup(room.close_room)
        q = self.app.hub.subscribe(10 ** 9)
        self.addCleanup(self.app.hub.unsubscribe, q)
        member = 'claude'
        with room.busy_lock:
            running = room._register_task(member, {'execution_id': 'main'})
            parallel = room._register_task(member, {'execution_id': 'parallel'})
        self.addCleanup(room._release_task, member, running)
        self.addCleanup(room._release_task, member, parallel)

        for i in range(3):
            self.app.on_engine_event('build_done', {'member': member, 'id': i + 1, 'execution': f'checkpoint-{i}'}, room)
        self.assertTrue(room._release_task(member, parallel))
        self.app.on_engine_event('free', room._task_free_event(member, parallel), room)
        self.assertEqual(room.busy_members(), {member: running})
        self.assertTrue(q.empty(), list(q.queue))

        self.app.on_engine_event('reply', {'member': member, 'id': 1, 'execution': 'main', 'text': '已交付'}, room)
        self.assertTrue(room._release_task(member, running))
        self.app.on_engine_event('free', room._task_free_event(member, running), room)
        frames = [q.get_nowait() for _ in range(q.qsize())]
        self.assertEqual([f['data']['text'] for f in frames if f['kind'] == 'space_news'], ['claude 回复了'])
        attention = [f['data'] for f in frames if f['kind'] == 'attention_event']
        self.assertEqual([(d['kind'], d['event']['execution'], d['event']['scope']) for d in attention],
                         [('reply', 'main', room.space_id), ('free', 'main', room.space_id)])

    def test_token_and_host_are_required(self):
        self.assertEqual(self.call('GET', '/api/state', token=False)[0], 403)
        self.assertEqual(self.call('GET', '/api/state', host='evil.example')[0], 403)
        self.assertEqual(self.call('GET', '/', token=False)[0], 403)  # the page itself needs the token in its address
        self.assertEqual(self.call('GET', '/?t=' + self.app.token, token=False)[0], 200)
        self.assertEqual(self.call('GET', '/../web.py', token=False)[0], 404)
        status, state = self.call('GET', '/api/state')
        self.assertEqual(status, 200)
        self.assertEqual([m['id'] for m in state['members']], ['codex', 'claude'])
        self.assertEqual(state['space']['name'], '默认空间')

    def test_project_list_pick_and_a_message_for_an_unlisted_project(self):
        # roadmap 20: several projects in one space; a message names one from the list or is refused before recording
        folders = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__('shutil').rmtree(folders, ignore_errors=True))
        (folders / 'game').mkdir()
        (folders / 'leswi').mkdir()
        for name in ('game', 'leswi'):
            status, out = self.call('POST', '/api/do/project', {'do': 'add', 'folder': str(folders / name), 'name': name})
            self.assertEqual(status, 200)
        self.assertEqual([p['name'] for p in out['projects']], ['game', 'leswi'])
        leswi = out['projects'][1]
        self.assertEqual(self.call('POST', '/api/do/project', {'do': 'pick', 'id': leswi['id']})[1]['project'], leswi['folder'])
        state = self.call('GET', '/api/state')[1]
        self.assertEqual((state['project'], len(state['projects'])), (leswi['folder'], 2))
        status, _ = self.call('POST', '/api/do/send', {'text': '改一下', 'request_id': 'p', 'project': str(folders / 'nope')})
        self.assertNotEqual(status, 200)
        self.assertEqual(self.chat.net.db.execute("SELECT count(*) FROM originals WHERE speaker='user'").fetchone()[0], 0)
        self.assertEqual(self.call('POST', '/api/do/builds', {'project': leswi['id']})[1]['builds'], [])
        self.call('POST', '/api/do/project', {'do': 'remove', 'id': leswi['id']})
        self.assertEqual(self.call('GET', '/api/state')[1]['project'], '')

    def test_a_switch_card_is_in_the_state_and_its_answer_moves_the_tag(self):
        # roadmap 25: a member judged the message is another project's; the window shows the card and switches on a click
        with tempfile.TemporaryDirectory() as temp:
            game, leswi = pathlib.Path(temp) / 'game', pathlib.Path(temp) / 'leswi'
            game.mkdir()
            leswi.mkdir()
            self.chat.set_project(game)
            other = self.chat.add_project(leswi, 'Leswi')
            rid = self.chat._offer_switch('claude', {'project': other, 'what': ''}, '这个拖动栏', 1)
            cards = self.call('GET', '/api/state')[1]['switch_requests']
            self.assertEqual([(c['id'], c['name'], c['from']) for c in cards], [(rid, 'Leswi', 'game')])
            self.assertNotIn('text', cards[0])
            status, out = self.call('POST', '/api/do/switch_answer', {'id': rid, 'accept': True})
            self.assertEqual((status, out['project']), (200, other['folder']))
            self.assertEqual(self.call('GET', '/api/state')[1]['switch_requests'], [])
            self.assertNotEqual(self.call('POST', '/api/do/switch_answer', {'id': rid, 'accept': True})[0], 200)

    def test_her_slip_card_is_only_in_the_life_area_and_the_page_draws_it(self):
        # roadmap 31: a slip waiting for the user's 确定 is not listed in a work space; the page has the card for it
        self.chat.meetings.ask('dafeiyu', {'需求': '一套表情', '找谁': 'Codex', '完成标准': '能发'})
        self.assertEqual(self.call('GET', '/api/state')[1]['slip_requests'], [])
        status, page = self.call('GET', '/app.js?t=' + self.app.token)
        self.assertEqual(status, 200)
        page = page.decode('utf-8') if isinstance(page, bytes) else str(page)
        for part in ("case 'slip_request'", "act('slip_answer'", 'S.slip_requests'):
            self.assertIn(part, page)

    def test_send_pins_the_project_before_its_worker_starts(self):
        with tempfile.TemporaryDirectory() as temp:
            game, leswi = pathlib.Path(temp) / 'game', pathlib.Path(temp) / 'leswi'
            game.mkdir()
            leswi.mkdir()
            self.chat.set_project(game)
            other = self.chat.add_project(leswi)
            for explicit in (False, True):
                self.chat.set_project(game)
                pending, seen = [], []
                body = {'text': '看看'}
                if explicit:
                    body['project'] = other['id']
                # Hold the worker until the user has switched the default again.
                with unittest.mock.patch.object(web.threading, 'Thread') as thread:
                    thread.side_effect = lambda **kw: unittest.mock.Mock(start=lambda: pending.append(kw['target']))
                    self.app.act('send', body)
                expected = other['folder'] if explicit else str(game.resolve())
                self.chat.choose_project(str(game) if explicit else other['id'])
                with unittest.mock.patch.object(self.chat, '_send', side_effect=lambda *a: seen.append(self.chat.project())):
                    pending[0]()
                self.assertEqual(seen, [expected])
                self.assertEqual(self.chat.project(), str(game.resolve()) if explicit else other['folder'])

    def test_send_holds_its_space_before_its_worker_starts(self):
        """Codex review 2026-11-22: sent in one space and switched before the worker ran, the line and its answers went
        into the other space. The space is checked and held in one step, before the thread starts."""
        home, other = self.chat.space_id, self.chat.spaces.create('另一空间')['id']
        pending = []
        with unittest.mock.patch.object(web.threading, 'Thread') as thread:
            thread.side_effect = lambda **kw: unittest.mock.Mock(start=lambda: pending.append(kw['target']))
            self.app.act('send', {'text': '看看', 'draft': {'space': home, 'text': '', 'seq': 1}})
            with self.assertRaises(RuntimeError):
                self.chat.switch_space(other)
            with self.assertRaises(ValueError):  # a page still showing the other space
                self.app.act('send', {'text': '看看', 'draft': {'space': other, 'text': '', 'seq': 1}})
        self.assertEqual(len(pending), 1)
        with unittest.mock.patch.object(self.chat, '_send'):
            pending[0]()
        self.assertEqual(self.chat.space_holds, 0)
        self.chat.switch_space(other)
        self.assertEqual(self.chat.space_id, other)

    def test_a_drawing_request_belongs_to_its_space(self):
        """Codex's fifth review 2026-11-22: a drawing request stayed on screen after a switch, and 同意 there read the
        reference pictures and kept the drawing in the other space. It is shown and answered only where it was asked,
        and the space is held from the click until the drawing is done."""
        home, other = self.chat.space_id, self.chat.spaces.create('另一空间')['id']
        self.chat.skill_requests['r1'] = {'id': 'r1', 'member': 'codex', 'label': 'Codex', 'skill': '画图', 'request': '一条龙',
                                          'count': 1, 'user_id': None, 'pictures_from': None, 'pictures': [],
                                          'references': [], 'space': home, 'drawers': []}
        self.assertEqual([r['id'] for r in self.call('GET', '/api/state')[1]['skill_requests']], ['r1'])
        self.chat.switch_space(other)  # a waiting card holds nothing
        self.assertEqual(self.call('GET', '/api/state')[1]['skill_requests'], [])
        for accept in (True, False):
            with self.assertRaises(ValueError):
                self.app.act('skill_answer', {'id': 'r1', 'accept': accept})
        with self.assertRaises(ValueError):
            self.chat.answer_skill('r1', True)
        self.assertIn('r1', self.chat.skill_requests)  # refused here, still clickable back there
        self.chat.switch_space(home)
        pending, drawn = [], []
        with unittest.mock.patch.object(web.threading, 'Thread') as thread:
            thread.side_effect = lambda **kw: unittest.mock.Mock(start=lambda: pending.append(kw['target']))
            self.app.act('skill_answer', {'id': 'r1', 'accept': True})
        with self.assertRaises(RuntimeError):
            self.chat.switch_space(other)
        with unittest.mock.patch.object(self.chat, 'answer_skill', side_effect=lambda *a: drawn.append(self.chat.space_id)):
            pending[0]()
        self.assertEqual(drawn, [home])
        self.assertEqual(self.chat.space_holds, 0)
        self.chat.switch_space(other)

    def test_logo_assets_are_served_without_an_api_token(self):
        import base64
        import re
        import struct

        status, page = self.call('GET', '/?t=' + self.app.token, token=False)
        self.assertEqual(status, 200)
        self.assertIn(b'<svg class="logo" viewBox="0 0 64 64"', page)
        self.assertIn(b'href="icon.svg"', page)
        self.assertIn(b'href="icon.ico"', page)
        assets = {}
        for name in ('icon.png', 'icon.svg', 'icon.ico'):
            status, assets[name] = self.call('GET', '/' + name, token=False)
            self.assertEqual(status, 200)
        png = assets['icon.png']
        self.assertEqual(png[:8], b'\x89PNG\r\n\x1a\n')
        self.assertEqual(struct.unpack_from('>II', png, 16), (256, 256))
        # The approved continuity mark is real vector geometry, not a PNG hidden in an SVG shell.
        import xml.etree.ElementTree as ET
        mark = ET.fromstring(assets['icon.svg'])
        self.assertEqual(mark.attrib['viewBox'], '0 0 64 64')
        paths = mark.findall('.//{http://www.w3.org/2000/svg}path')
        self.assertEqual([p.attrib['d'] for p in paths], ['M14 18a22 22 0 0 1 40 14', 'M50 46A22 22 0 0 1 10 32'])
        self.assertEqual(len(mark.findall('.//{http://www.w3.org/2000/svg}circle')), 1)
        self.assertNotIn(b'data:image', assets['icon.svg'])
        self.assertNotIn(b'<image', assets['icon.svg'])
        self.assertIn(b'currentColor', assets['icon.svg'])
        self.assertIn(b'prefers-color-scheme:dark', assets['icon.svg'])
        ico = assets['icon.ico']
        self.assertEqual(struct.unpack_from('<HHH', ico), (0, 1, 8))
        for i, size in enumerate((16, 20, 24, 32, 48, 64, 128, 256)):
            width, height, _, _, planes, bits, length, offset = struct.unpack_from('<BBBBHHII', ico, 6 + i * 16)
            self.assertEqual((width or 256, height or 256, planes, bits), (size, size, 1, 32))
            frame = ico[offset:offset + length]
            self.assertEqual(len(frame), length)
            self.assertEqual(frame[:8], png[:8])
            self.assertEqual(struct.unpack_from('>II', frame, 16), (size, size))

    def test_a_stop_is_kept_as_a_plain_notice_not_an_error(self):
        kept = []
        room = unittest.mock.Mock(label=lambda m: 'Codex', keep_notice=lambda *args: kept.append(args))
        web.WebApp.keep_event(room, 'error', {'member': 'codex', 'text': '已按你的要求停止。', 'stopped': True})
        web.WebApp.keep_event(room, 'error', {'member': 'codex', 'text': '模拟失败'})
        self.assertEqual(kept, [('Codex 已按你的要求停止。',), ('Codex 未能回答：模拟失败', 'error')])

    def test_send_with_an_upload_and_the_events_arrive(self):
        events = []
        q = self.app.hub.subscribe(0)
        status, up = self.call('POST', '/api/upload?name=' + urllib.parse.quote('存档.gd'), raw='func save(): pass'.encode())
        self.assertEqual((status, up['kind'], up['chars']), (200, 'file', 17))
        with unittest.mock.patch.object(self.chat, 'send', side_effect=ValueError('Codex 正在忙')):
            self.assertEqual(self.call('POST', '/api/do/send', {'text': 'Codex 看看', 'attachments': [up['id']], 'request_id': 'refused'})[0], 200)
            failed = q.get(timeout=5)
        self.assertEqual((failed['kind'], failed['data']['recorded']), ('failed', False))
        self.assertIn(up['id'], self.app.uploads)
        self.assertEqual(self.call('POST', '/api/do/send', {'text': 'Codex 看看', 'attachments': [up['id']], 'request_id': 'upload'})[0], 200)
        deadline = time.time() + 10
        while time.time() < deadline and not any(e['kind'] == 'done' for e in events):
            try:
                events.append(q.get(timeout=1))
            except Exception:
                pass
        kinds = [e['kind'] for e in events]
        self.assertIn('user', kinds)
        working = events[kinds.index('working')]['data']
        started = events[kinds.index('member_call_started')]['data']
        self.assertLess(kinds.index('working'), kinds.index('member_call_started'))
        self.assertEqual((working['member'], working['lane'], working['execution']), ('codex', '', started['execution']))
        self.assertTrue(working['execution'])
        self.assertEqual(next(e for e in events if e['kind'] == 'user')['data']['request_id'], 'upload')
        self.assertEqual(next(e for e in events if e['kind'] == 'reply')['data']['text'], '**收到**')
        self.assertIn('func save(): pass', self.member.prompts[-1])
        self.assertNotIn(up['id'], self.app.uploads)
        self.assertEqual([f['name'] for f in next(e for e in events if e['kind'] == 'user')['data']['files']], ['存档.gd'])
        status, items = self.call('GET', f'/api/messages?limit=10&space={self.chat.space_id}')
        self.assertEqual([i['label'] for i in items], ['你', 'codex'])

    def test_drafts_are_separate_ordered_and_survive_a_new_app(self):
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(web, 'data_dir', lambda: pathlib.Path(d)):
            work = self.chat.space_id
            other = self.chat.spaces.create('草稿测试')['id']
            def save(space, text, seq):
                return self.call('POST', '/api/do/draft', {'space': space, 'text': text, 'seq': seq})
            self.assertEqual(save(work, '工作', 10)[0], 200)
            self.assertEqual(save(other, '生活', 11)[0], 200)
            save(work, '旧内容', 9)
            self.assertEqual(self.app.draft(work)['text'], '工作')
            self.assertEqual(self.app.draft(other)['text'], '生活')
            self.assertEqual(web.WebApp(self.chat).draft(work)['text'], '工作')
            (pathlib.Path(d) / 'drafts.json').write_text('{坏', encoding='utf-8')
            self.assertEqual(self.app.draft(work)['text'], '')
            self.assertEqual(save(work, '恢复', 12)[0], 200)
            self.assertEqual(self.call('POST', '/api/do/draft', {'space': '不存在'})[0], 400)
            # each tab keeps its own draft (user 2026-11-19): typing in a side tab leaves the main tab's alone
            self.assertEqual(self.call('POST', '/api/do/draft', {'space': work, 'lane': '测试', 'text': '附栏', 'seq': 13})[0], 200)
            self.assertEqual(self.app.draft(work)['text'], '恢复')
            self.assertEqual(self.call('POST', '/api/do/draft', {'space': work, 'lane': '测试'})[1]['text'], '附栏')
            self.assertEqual(self.app.draft(work, lane='别的')['text'], '')

    def test_draft_is_cleared_only_after_record_and_not_over_new_typing(self):
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(web, 'data_dir', lambda: pathlib.Path(d)):
            space = self.chat.space_id
            gate = threading.Event()
            events = self.app.hub.subscribe(0)
            def send(text, attachments=(), talking_to=None):
                if text == '失败':
                    raise ValueError('失败')
                gate.wait(5)
                self.chat.on_event('user', {'text': text})
            with unittest.mock.patch.object(self.chat, 'send', side_effect=send):
                def submit(text, seq):
                    return self.call('POST', '/api/do/send', {'text': text, 'request_id': str(seq),
                        'draft': {'space': space, 'text': text, 'seq': seq}})
                submit('失败', 1)
                self.assertEqual(events.get(timeout=5)['kind'], 'failed')
                self.assertEqual(self.app.draft(space)['text'], '失败')
                submit('发出', 2)
                self.assertEqual(self.app.draft(space)['text'], '发出')
                self.app.draft(space, '新输入', 3)
                gate.set()
                self.assertEqual(events.get(timeout=5)['kind'], 'user')
                self.assertEqual(self.app.draft(space)['text'], '新输入')
                submit('最后', 4)
                self.assertEqual(events.get(timeout=5)['kind'], 'user')
                self.assertEqual(self.app.draft(space)['text'], '')
                self.app.draft(space, '迟到', 4)
                self.assertEqual(self.app.draft(space)['text'], '')

    def test_draft_after_a_failure_once_recorded_and_typing_in_another_space(self):
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(web, 'data_dir', lambda: pathlib.Path(d)):
            space = self.chat.space_id
            other = self.chat.spaces.create('另一个空间')['id']
            gate = threading.Event()
            events = self.app.hub.subscribe(0)
            def send(text, attachments=(), talking_to=None):
                gate.wait(5)
                self.chat.on_event('user', {'text': text})
                if text == '记下后失败':
                    raise ValueError('后续失败')
            with unittest.mock.patch.object(self.chat, 'send', side_effect=send):
                # Recorded, then failed: the message is in the history, so its draft goes
                gate.set()
                self.call('POST', '/api/do/send', {'text': '记下后失败', 'request_id': 'a',
                                                   'draft': {'space': space, 'text': '记下后失败', 'seq': 1}})
                self.assertEqual([events.get(timeout=5)['kind'] for _ in range(2)], ['user', 'failed'])
                self.assertEqual(self.app.draft(space)['text'], '')
                # Sent here, then the user typed in the other space before it was recorded
                gate.clear()
                self.call('POST', '/api/do/send', {'text': '这里', 'request_id': 'b',
                                                   'draft': {'space': space, 'text': '这里', 'seq': 2}})
                self.app.draft(other, '那边接着打', 3)
                gate.set()
                self.assertEqual(events.get(timeout=5)['kind'], 'user')
                self.assertEqual(self.app.draft(space)['text'], '')
                self.assertEqual(self.app.draft(other)['text'], '那边接着打')
                # Sent from a side tab: once recorded only that tab's draft goes, the main tab's typing stays
                self.app.draft(space, '主栏没发的', 4)
                self.call('POST', '/api/do/send', {'text': '附栏', 'request_id': 'c',
                                                   'draft': {'space': space, 'lane': '测试', 'text': '附栏', 'seq': 5}})
                self.assertEqual(events.get(timeout=5)['kind'], 'user')
                self.assertEqual(self.app.draft(space, lane='测试')['text'], '')
                self.assertEqual(self.app.draft(space)['text'], '主栏没发的')

    def test_a_send_refused_before_it_starts_still_keeps_the_last_typing(self):
        # app.js cancels the pending save when sending; if the send is refused right away (too many attachments),
        # the backend must still keep what was typed, or the last few hundred milliseconds of typing are gone.
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(web, 'data_dir', lambda: pathlib.Path(d)):
            space = self.chat.space_id
            self.app.draft(space, '前半句', 1)
            with unittest.mock.patch.object(web.attachments, 'check_limits', side_effect=ValueError('附件太多')):
                status, _ = self.call('POST', '/api/do/send', {'text': '前半句后半句', 'request_id': 'x',
                                                               'draft': {'space': space, 'text': '前半句后半句', 'seq': 2}})
            self.assertEqual(status, 400)
            self.assertEqual(self.app.draft(space)['text'], '前半句后半句')
            # Refused because the space changed meanwhile: the text still stays with the space it was typed in
            other = self.chat.spaces.create('另一个空间')['id']
            status, _ = self.call('POST', '/api/do/send', {'space': other, 'text': '那边的字', 'request_id': 'y',
                                                           'draft': {'space': other, 'text': '那边的字', 'seq': 3}})
            self.assertEqual(status, 400)
            self.assertEqual(self.app.draft(other)['text'], '那边的字')
            self.assertEqual(self.call('POST', '/api/do/send', {'space': '不存在', 'text': '乱填', 'request_id': 'z',
                                                                'draft': {'space': '不存在', 'text': '乱填', 'seq': 4}})[0], 400)

    def test_video_upload_and_send_passes_frames_to_the_member(self):
        from test_attachments import PNG
        frames = [('录像.mp4 第 0.500 秒.png', PNG, 'png')]
        seen = []
        def send(prompt, cancelled=None, images=()):
            seen.append((prompt, list(images)))
            return '看到了'
        self.member.send = send
        with unittest.mock.patch.object(web.attachments, 'video_frames', return_value=frames):
            status, up = self.call('POST', '/api/upload?name=video.mp4', raw=b'video')
            self.assertEqual((status, up['kind']), (200, 'video'))
            events = self.app.hub.subscribe(0)
            self.assertEqual(self.call('POST', '/api/do/send', {'text': 'Codex 看看视频', 'attachments': [up['id']]})[0], 200)
            deadline = time.time() + 10
            while time.time() < deadline:
                if events.get(timeout=1)['kind'] == 'done':
                    break
            self.assertEqual(seen[0][1], frames)
            self.assertIn('没有声音', seen[0][0])

    def test_concurrent_sends_are_matched_and_failures_reported(self):
        events = self.app.hub.subscribe(0)
        gate = threading.Event()
        def send(text, attachments=(), talking_to=None):
            if text == '第一条':
                gate.wait(5)
            if text == '失败':
                raise ValueError('测试失败')
            self.chat.on_event('user', {'text': text})
            if text == '保存后失败':
                raise ValueError('后续失败')
        with unittest.mock.patch.object(self.chat, 'send', side_effect=send):
            for text, request in [('第一条', 'one'), ('第二条', 'two'), ('失败', 'three')]:
                self.assertEqual(self.call('POST', '/api/do/send', {'text': text, 'request_id': request})[0], 200)
            received = [events.get(timeout=5), events.get(timeout=5)]
            gate.set()
            received.append(events.get(timeout=5))
        by_id = {e['data']['request_id']: e for e in received}
        self.assertEqual(by_id['one']['data']['text'], '第一条')
        self.assertEqual(by_id['two']['data']['text'], '第二条')
        self.assertEqual(by_id['three']['kind'], 'failed')
        self.assertFalse(by_id['three']['data']['recorded'])
        with unittest.mock.patch.object(self.chat, 'send', side_effect=send):
            self.call('POST', '/api/do/send', {'text': '保存后失败', 'request_id': 'four'})
            saved, failed = events.get(timeout=5), events.get(timeout=5)
        self.assertEqual(saved['data']['request_id'], 'four')
        self.assertTrue(failed['data']['recorded'])

    def test_settings_inventory_uses_installed_entries_and_cached_tools(self):
        self.member.model = 'configured-chat-model'
        self.app.login_status['codex'] = (True, '已登录')
        skill = self.chat.work_skills.add_from_member('codex', '校对', '检查错别字', '先通读一遍')
        self.chat.work_skills.set_state(skill, True)
        self.chat.work_skills.set_spaces(skill, [])
        root = self.chat.plugins.folder
        plugin = root / 'catalog-demo'
        plugin.mkdir(parents=True)
        manifest = {'name': '清单实例', 'description': '查询资料', 'type': 'mcp', 'command': sys.executable}
        (plugin / 'plugin.json').write_text(json.dumps(manifest), encoding='utf-8')
        self.chat.plugins.set_state('catalog-demo', True)
        entry = mcp_list.entry('catalog-demo', manifest)
        cache_file = mcp_list.path(self.chat.mcp_root).with_name(mcp_list.CACHE)
        tools = [{'name': 'lookup', 'description': '查询'},
                 {'name': 'auxiliary', 'description': '辅助查询'},
                 {'name': 'lookup', 'description': '查询'}]
        cache_file.write_text(json.dumps({mcp_list.cache_key(entry): tools}), encoding='utf-8')
        self.chat.plugins.set_tools('catalog-demo', ['lookup'])
        before = {path: path.read_bytes() for path in root.rglob('*') if path.is_file()}
        with unittest.mock.patch('memorynet.mcp_client.Bridge.start', side_effect=AssertionError('inventory started a plugin')):
            status, info = self.call('GET', '/api/settings?' + urllib.parse.urlencode({'space': self.chat.space_id}))
        self.assertEqual(status, 200, info)
        inventory = info['inventory']
        rows = {group: {item['name']: item for item in entries} for group, entries in inventory.items()}
        self.assertEqual(set(rows), {'models', 'tools', 'skills', 'plugins'})
        self.assertEqual(rows['models']['configured-chat-model']['status'], '可用')
        self.assertEqual(rows['skills']['校对']['reason'], '当前空间未启用')
        self.assertEqual(rows['tools']['lookup']['status'], '可用')
        self.assertEqual(sum(t['name'] == 'lookup' for t in inventory['tools']), 1)
        self.assertEqual(rows['tools']['auxiliary']['reason'], '工具已停用')
        self.assertEqual(rows['tools']['get_tool_instructions']['status'], '不可用')
        self.assertEqual(rows['tools']['call_tool']['status'], '不可用')
        self.assertEqual(rows['plugins']['Codex 画图（Images 2）']['status'], '可用')
        self.assertEqual(rows['plugins']['清单实例']['status'], '可用')
        self.assertNotIn('未安装的清单实例', rows['plugins'])
        self.assertEqual({path: path.read_bytes() for path in root.rglob('*') if path.is_file()}, before)

    def test_settings_inventory_requires_an_eligible_mcp_member(self):
        plugin = self.chat.plugins.folder / 'restricted'
        plugin.mkdir(parents=True)
        manifest = {'name': '受限插件', 'type': 'mcp', 'command': sys.executable,
                    'members': ['gpt']}
        (plugin / 'plugin.json').write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
        self.chat.plugins.set_state('restricted', True)
        legacy = dict(manifest, args=['legacy'])
        config = mcp_list.path(self.chat.mcp_root)
        config.write_text(json.dumps({'servers': {'restricted-old': legacy}}), encoding='utf-8')
        cache = config.with_name(mcp_list.CACHE)
        cache.write_text(json.dumps({
            mcp_list.cache_key(mcp_list.entry('restricted', manifest)): [{'name': 'restricted_lookup'}],
            mcp_list.cache_key(mcp_list.entry('restricted-old', legacy)): [{'name': 'legacy_lookup'}],
        }), encoding='utf-8')
        self.app.login_status['codex'] = (True, '已登录')
        gpt = GPTConnector()
        with (unittest.mock.patch.object(gpt, 'status', side_effect=AssertionError('inventory checked a live connection')) as check,
              unittest.mock.patch.object(gpt, 'send', side_effect=AssertionError('inventory called a member')) as send,
              unittest.mock.patch('memorynet.mcp_client.Bridge.start', side_effect=AssertionError('inventory started a plugin')) as start):
            for case, connected, enabled, login, expected in (
                ('absent', False, False, None, ('不可用', '没有可使用此插件的成员')),
                ('unchecked', True, True, None, ('未核实', '连接状态尚未核实')),
                ('failed', True, True, (False, '连接出错'), ('不可用', '连接检查未通过')),
                ('ready', True, True, (True, '已登录'), ('可用', '')),
                ('disabled here', True, False, (True, '已登录'), ('不可用', '没有可使用此插件的成员')),
            ):
                with self.subTest(case=case):
                    if connected:
                        self.chat.work_members['gpt'] = gpt
                    if enabled:
                        self.chat.enabled.add('gpt')
                    else:
                        self.chat.enabled.discard('gpt')
                    if login:
                        self.app.login_status['gpt'] = login
                    status, info = self.call('GET', '/api/settings?' + urllib.parse.urlencode({'space': self.chat.space_id}))
                    self.assertEqual(status, 200, info)
                    inventory = info['inventory']
                    rows = {item['name']: (item['status'], item['reason'])
                            for group in ('plugins', 'tools') for item in inventory[group]}
                    self.assertEqual([rows[name] for name in ('受限插件', 'restricted-old', 'restricted_lookup', 'legacy_lookup')],
                                     [expected] * 4)
                    catalog = expected if enabled else ('不可用', '没有可用的 MCP 插件工具')
                    self.assertEqual([rows[name] for name in ('get_tool_instructions', 'call_tool')], [catalog] * 2)
            check.assert_not_called()
            send.assert_not_called()
            start.assert_not_called()

    def test_event_stream_replays_what_was_missed(self):
        self.app.hub.put('notice', {'text': '一'})
        self.app.hub.put('notice', {'text': '二'})
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        conn.request('GET', f'/api/events?since=1&t={self.app.token}', headers={'Host': f'127.0.0.1:{self.port}'})
        r = conn.getresponse()
        line = b''
        while b'data:' not in line:
            line = r.fp.readline()
        self.assertEqual(json.loads(line.decode('utf-8')[5:])['data']['text'], '二')
        conn.close()

    def test_event_replay_keeps_other_spaces_out_and_probe_stays_available(self):
        a = self.chat.space_id
        b = self.chat.spaces.create('另一个空间')['id']
        self.app.hub.put('notice', {'text': '只给 B', 'event_space': b, 'kept': True})
        self.app.hub.put('notice', {'text': '只给 A', 'event_space': a, 'kept': True})
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        self.addCleanup(conn.close)
        conn.request('GET', f'/api/events?space={a}', headers={'X-Leswi-Token': self.app.token})
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        response.fp.readline()  # event ID
        first = response.fp.readline().decode('utf-8')
        self.assertEqual(json.loads(first.removeprefix('data: '))['data']['text'], '只给 A')
        conn.close()
        self.assertEqual(self.call('GET', f'/api/events?space={b}')[0], 400)
        with self.app.space_lock:
            self.assertEqual(self.call('GET', '/api/state?alive=1'), (200, {'ok': True}))

    def test_send_failure_replays_to_its_window_across_spaces(self):
        work = self.chat
        life = work.room(work.spaces.ensure_single('companion', '陪伴')['id'])
        self.app._watch_room(life)
        self.addCleanup(life.close_room)
        a, b = work.space_id, life.space_id
        tab = '附栏'
        before = self.app.hub.seq
        release = threading.Event()

        def fail(*args, **kwargs):
            if not release.wait(5):
                raise RuntimeError('未切到生活区')
            raise ValueError('发送测试失败')

        with unittest.mock.patch.object(work, 'send', side_effect=fail):
            # The worker fails after the switch and before the replacement stream opens.
            events = self.app.hub.subscribe(before)
            self.addCleanup(self.app.hub.unsubscribe, events)
            body = {'lane': tab, 'text': '工作草稿', 'request_id': 'send-a', 'send_window': 'our-window',
                    'draft': {'space': a, 'lane': tab, 'text': '工作草稿', 'seq': 1}}
            self.assertEqual(self.call('POST', '/api/do/send', body)[0], 200)
            self.assertEqual(self.call('POST', '/api/do/space', {'do': 'switch', 'id': b})[0], 200)
            release.set()
            failed = events.get(timeout=5)
            self.assertEqual(failed['kind'], 'failed')
        self.app.hub.put('notice', {'text': '生活区旧通知', 'event_space': b, 'kept': True})
        snapshot = self.call('GET', f'/api/state?space={b}')[1]['seq']
        self.app.hub.put('notice', {'text': '工作通知', 'event_space': a, 'kept': True})
        self.app.hub.put('failed', {'text': '工作画图失败', 'event_space': a})
        self.app.hub.put('notice', {'text': '生活通知', 'event_space': b, 'kept': True})

        def read(window, *, last=None):
            conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
            self.addCleanup(conn.close)
            query = urllib.parse.urlencode(dict(space=b, since=snapshot, send_since=before, send_window=window))
            headers = {'X-Leswi-Token': self.app.token}
            if last is not None:
                headers['Last-Event-ID'] = str(last)
            conn.request('GET', '/api/events?' + query, headers=headers)
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            received = []
            while True:
                line = response.fp.readline().decode('utf-8')
                if line.startswith('data: '):
                    item = json.loads(line.removeprefix('data: '))
                    received.append(item)
                    if item['data'].get('text') == '生活通知':
                        return received

        self.assertGreaterEqual(snapshot, failed['seq'])
        own = read('our-window')
        self.assertEqual([e['kind'] for e in own], ['failed', 'notice'])
        self.assertEqual(own[0]['data'], {'text': '发送测试失败', 'request_id': 'send-a',
                                         'recorded': False, 'event_space': a, 'lane': tab})
        self.assertEqual(read('other-window'), own[1:])
        self.assertEqual(read('our-window', last=failed['seq']), own[1:])
        self.assertEqual(self.app.draft(a, lane=tab)['text'], '工作草稿')
        self.assertEqual(self.app.draft(a)['text'], '')
        self.assertEqual(self.app.draft(b)['text'], '')

    def test_successful_send_ack_replays_after_a_newer_state_snapshot(self):
        space = self.chat.space_id
        before = self.app.hub.seq
        events = self.app.hub.subscribe(before)
        self.addCleanup(self.app.hub.unsubscribe, events)
        payload = {'text': '@Codex 验收一下', 'lane': '测试2', 'request_id': 'send-review', 'send_window': 'sender'}
        self.assertEqual(self.call('POST', '/api/do/send', payload)[0], 200)
        while (saved := events.get(timeout=5))['kind'] != 'user':
            pass
        snapshot = self.call('GET', f'/api/state?space={space}')[1]['seq']
        self.assertGreaterEqual(snapshot, saved['seq'])
        self.app.hub.put('notice', {'text': 'stream marker', 'event_space': space})
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        self.addCleanup(conn.close)
        query = urllib.parse.urlencode(dict(space=space, since=snapshot, send_since=before, send_window='sender'))
        conn.request('GET', '/api/events?' + query, headers={'X-Leswi-Token': self.app.token})
        response = conn.getresponse()
        for line in response.fp:
            if line.startswith(b'data: '):
                item = json.loads(line.removeprefix(b'data: '))
                self.assertEqual((item['kind'], item['data']), ('send_recorded', {'request_id': 'send-review'}))
                break

    def test_review_question_is_kept_under_its_own_lane_and_message(self):
        emit = self.chat.on_event
        review = []

        def interrupted(kind, data):
            emit(kind, data)
            if kind == 'user' and data.get('lane') == '测试2':
                review.append(data['id'])
                self.chat.net.record('user', '主栏同时说了一句。', lane='')

        with unittest.mock.patch.object(self.chat, 'on_event', side_effect=interrupted):
            self.chat.send('@Codex 验收一下', lane='测试2')
        [message] = review
        scope = {'space': self.chat.space_id}
        status, in_lane = self.call('GET', '/api/notices?' + urllib.parse.urlencode({**scope, 'lane': json.dumps('测试2')}))
        self.assertEqual(status, 200)
        [question] = [n for n in in_lane if '哪一份交付' in n['text']]
        self.assertEqual(question['after'], message)
        main = self.call('GET', '/api/notices?' + urllib.parse.urlencode({**scope, 'lane': '""'}))[1]
        self.assertFalse(any('哪一份交付' in n['text'] for n in main))

    def test_relay_notices_are_kept_in_the_lane_that_started_the_call(self):
        chat = self.chat
        original = chat.net.record('user', '交接原话', lane='原附栏')
        chat.net.record('user', '后来打开了别处', lane='另一栏')
        chat.keep_notice('旧的全局记录', 'call_started')
        chat._call_stopped('codex', '交给用户等决定', '待确认事项', context={'lane': '原附栏'})
        self.assertEqual([(n['after'], n['text']) for n in chat.notices(lane='原附栏')],
                         [(original, f'交给用户等决定：{chat.label("codex")}；待确认事项')])
        self.assertEqual(chat.notices(lane='另一栏'), [])
        self.assertEqual(chat.notices(lane='从未聊过的附栏'), [])
        self.assertEqual([n['text'] for n in chat.notices(lane='')], ['旧的全局记录'])

    def test_chat_history_shows_a_brief_dispatch_status_and_hides_leaked_handoff_markup(self):
        chat = self.chat
        user_id = chat.net.record('user', '看看状态')
        chat.dispatch_event(user_id, '', '分派', '计划', '计划和具体规则')
        chat.dispatch_event(user_id, 'codex', '回答', '开始调用，未确认送达')
        chat.dispatch_event(user_id, 'codex', '回答', '收到回复')
        chat.net.record('ai', '正文<handoff"><what>内部记号</what></handoff>', member='codex')
        rows = self.app.messages()
        self.assertEqual(rows[0]['route'], f'已回复：{chat.label("codex")}')
        self.assertIn('开始调用，未确认送达', chat.dispatch_history(user_id))
        self.assertEqual(rows[1]['text'], '正文')

    def test_handoff_details_follow_the_senders_reply_live_and_in_history(self):
        from memorynet import progress

        chat = self.chat
        original = chat.net.record('user', '复审', lane='验收栏')
        detail = '需修改三处。\n\n- 原文照录\n- 补实测\n- 复审'

        def reply():
            reply_id = chat.net.record('ai', '已交给 Claude。', member='codex', lane='验收栏')
            run = progress.create(chat.net, 'codex', '', '复审', original, metadata={'lane': '验收栏'})
            progress.update(chat.net, run, reply_id=reply_id)
            return run, reply_id

        older, old_reply = reply()
        progress.metadata(chat.net, older, handoff_id='old')
        progress.create(chat.net, 'claude', '', '无关的\n其他执行', parent=older,
                        metadata={'incoming_handoff_id': 'different'})
        progress.create(chat.net, 'claude', '', detail + '\n<handoff>内部字段</handoff>', parent=older,
                        metadata={'incoming_handoff_id': 'old'})

        outgoing, new_reply = reply()
        q = self.app.hub.subscribe(10 ** 9)
        self.addCleanup(self.app.hub.unsubscribe, q)
        self.assertTrue(chat._take_call('codex', 'claude', detail, context={'parent': outgoing, 'handoff': True}))
        event = q.get_nowait()['data']
        self.assertEqual((event['after'], event['lane'], event['handoff_detail']), (new_reply, '验收栏', detail))
        rows = {row['id']: row for row in self.app.messages(lane='验收栏')}
        for reply_id in (old_reply, new_reply):
            self.assertEqual(rows[reply_id]['text'], '已交给 Claude。')
            self.assertEqual(rows[reply_id]['handoff_detail'], detail)
        self.assertEqual(self.app.messages(lane='其他栏'), [])

    def test_avatars_built_in_generated_and_the_users_own(self):
        from unittest.mock import patch
        from memorynet import web_avatars
        from test_attachments import PNG
        with tempfile.TemporaryDirectory() as d, patch.object(web, 'data_dir', lambda: pathlib.Path(d)):
            status, svg = self.call('GET', '/api/avatar/claude')
            self.assertEqual(status, 200)
            self.assertEqual(svg, (web.STATIC / 'avatars' / 'claude.png').read_bytes())  # the bundled Claude character
            self.chat.members['lab'] = FakeMember('测试成员')
            self.assertEqual(self.call('GET', '/api/avatar/lab'), (200, web_avatars.badge(None)))
            with patch.dict(self.chat.companions, {'dragon': FakeMember('大肥鱼')}):
                self.app.colors['dragon'] = '#7b3fa0'
                dragon = self.call('GET', '/api/avatar/dragon')[1]
                self.assertTrue(dragon.startswith(b'<svg') and b'<title>dragon</title>' in dragon)
                self.assertEqual(dragon, self.call('GET', '/api/avatar/dragon')[1])  # the same face every time
            self.assertEqual(self.call('POST', '/api/avatar?member=claude', raw=PNG)[0], 200)
            self.assertEqual((pathlib.Path(d) / 'avatars' / 'claude.png').read_bytes(), PNG)
            self.assertEqual(self.call('GET', '/api/avatar/claude')[1], PNG)
            self.assertTrue(next(m for m in self.app.state()['members'] if m['id'] == 'claude')['custom_avatar'])
            self.assertIn('只支持 PNG', self.call('POST', '/api/avatar?member=claude', raw=b'GIF89a')[1]['error'])
            self.call('POST', '/api/do/avatar_reset', {'member': 'claude'})
            self.assertTrue(self.call('GET', '/api/avatar/claude')[1].startswith(b'\x89PNG'))
            self.assertEqual(self.call('GET', '/api/avatar/claude', token=False)[0], 403)

    def test_reset_request_is_gated_by_the_test_profile_and_confirmation(self):
        with self.assertRaisesRegex(ValueError, '测试副本'):
            self.app.act('reset_companion_test', {'confirm': True})
        self.assertFalse(self.app.restarting)
        self.app.companion_test = True
        with self.assertRaisesRegex(ValueError, '确认'):
            self.app.act('reset_companion_test', {})
        self.assertFalse(self.app.restarting)
        self.assertEqual(self.app.act('reset_companion_test', {'confirm': True}), {'ok': True})
        self.assertTrue(self.app.reset_test)
        self.assertTrue(self.app.restarting)

    def test_drawing_an_avatar_with_codex(self):
        from unittest.mock import patch
        from memorynet import avatar_draw
        from test_attachments import PNG
        seen = {}

        def fake_send(self, prompt, cancelled=None, project=None, images=(), drawn=None):
            seen['prompt'], seen['provider'] = prompt, self.provider
            drawn.append(('image-1.png', PNG, 'png'))
            return '画好了'
        with patch.object(avatar_draw, 'resolve', lambda name: 'codex.exe'), patch.object(avatar_draw.CLIConnector, 'send', fake_send):
            self.assertEqual(avatar_draw.draw('大肥鱼', '胖乎乎的蓝色小鱼'), PNG)
        self.assertEqual(seen['provider'], 'codex')
        self.assertIn('“大肥鱼”', seen['prompt'])
        self.assertIn('胖乎乎的蓝色小鱼', seen['prompt'])
        self.assertIn('不要运行任何命令', seen['prompt'])  # Codex only draws; Leswi takes the picture

    def test_spaces_mode_and_bad_requests(self):
        status, state = self.call('POST', '/api/do/space', {'do': 'create', 'name': '猫咪跑酷', 'switch': True})
        self.assertEqual(state['space']['name'], '猫咪跑酷')
        self.assertEqual(self.call('POST', '/api/do/mode', {'mode': 'auto'})[0], 200)
        self.assertEqual(self.chat.mode(), 'auto')
        status, err = self.call('POST', '/api/do/space', {'do': 'create', 'name': '猫咪跑酷'})
        self.assertEqual(status, 400)
        self.assertIn('已经有', err['error'])
        self.assertEqual(self.call('POST', '/api/do/nothing', {})[0], 400)
        status, err = self.call('POST', '/api/upload?name=a.exe', raw=b'MZ')
        self.assertIn('暂不支持', err['error'])

    def test_history_and_standing_agreements_require_the_displayed_space(self):
        a = self.chat.space_id
        b = self.chat.spaces.create('另一个空间')['id']
        a_message = self.chat.net.record('user', 'A 的历史')
        self.chat._keep_files(a_message, [('记录.txt', b'A file')])
        self.assertEqual(self.call('POST', '/api/do/standing', {'space': a, 'texts': ['A 的约定']})[0], 200)
        status, items = self.call('GET', f'/api/messages?view=all&space={a}')
        self.assertEqual((status, [i['text'] for i in items]), (200, ['A 的历史']))
        file_url = items[0]['files'][0]['url']
        self.assertEqual(self.call('GET', file_url), (200, b'A file'))
        self.assertEqual(self.call('GET', f'/api/settings?space={a}')[1]['standing'][0]['text'], 'A 的约定')

        self.assertEqual(self.call('POST', '/api/do/space', {'do': 'switch', 'id': b})[0], 200)
        b_message = self.chat.net.record('user', 'B 的历史')
        self.assertEqual(b_message, a_message)
        self.chat._keep_files(b_message, [('记录.txt', b'B file')])
        self.assertEqual(self.call('POST', '/api/do/standing', {'space': b, 'texts': ['B 的约定']})[0], 200)

        for url in ('/api/messages?view=all', '/api/messages?view=all&q=B', '/api/notices?limit=5', '/api/settings'):
            with self.subTest(url=url):
                self.assertEqual(self.call('GET', url)[0], 400)
                separator = '&' if '?' in url else '?'
                self.assertEqual(self.call('GET', f'{url}{separator}space={a}')[0], 400)
        with self.subTest(operation='attachment'):
            self.assertEqual(self.call('GET', file_url)[0], 400)
        with self.subTest(operation='gallery'):
            self.assertEqual(self.call('POST', '/api/do/gallery', {'do': 'list', 'space': a})[0], 400)
            self.assertEqual(self.call('POST', '/api/do/gallery', {'do': 'list', 'space': b})[0], 200)
        for wrong in ({}, {'space': a}):
            with self.subTest(operation='save', target=wrong):
                self.assertEqual(self.call('POST', '/api/do/standing', dict(wrong, texts=['在 A 编辑']), scope=False)[0], 400)
        self.assertEqual(self.call('GET', f'/api/settings?space={b}')[1]['standing'][0]['text'], 'B 的约定')
        self.assertEqual(self.call('GET', f'/api/messages?view=all&space={b}')[1][0]['text'], 'B 的历史')
        self.assertEqual(self.call('POST', '/api/do/space', {'do': 'switch', 'id': a})[0], 200)
        self.assertEqual(self.call('GET', f'/api/settings?space={a}')[1]['standing'][0]['text'], 'A 的约定')

    def test_file_history_lists_whole_space_or_exact_lane_and_pages(self):
        from memorynet.chapters import PRIVATE

        ids = []
        for index in range(32):
            oid = self.chat.net.record('user', '只有一份附件', lane='乙' if index == 31 else '甲' if index else '')
            self.chat._keep_files(oid, [(f'{index}.txt', b'fixture')])
            ids.append(oid)
        private = self.chat.net.record('ai', '内部草稿', 'codex', session=PRIVATE, lane='甲')
        self.chat._keep_files(private, [('private.txt', b'not for history')])
        address = '/api/files?space=' + self.chat.space_id
        self.assertEqual(self.call('GET', address, token=False)[0], 403)
        first = self.call('GET', address + '&lane=')[1]
        self.assertEqual([row['id'] for row in first['items']], ids[:1:-1])
        second = self.call('GET', address + '&before=' + str(first['before']))[1]
        self.assertEqual([row['id'] for row in second['items']], ids[1::-1])
        self.assertIsNone(second['before'])
        status, lane = self.call('GET', address + '&' + urllib.parse.urlencode({'lane': '甲'}))
        self.assertEqual(status, 200)
        self.assertEqual([row['id'] for row in lane['items']], ids[-2:0:-1])
        self.assertEqual(self.call('GET', lane['items'][0]['files'][0]['url']), (200, b'fixture'))
        self.assertEqual(self.call('GET', f'/api/file/{private}/1?space={self.chat.space_id}')[0], 400)
        download = lane['items'][0]['files'][0]['download_url']
        target = urllib.parse.urlsplit(download)
        self.assertNotIn('t', urllib.parse.parse_qs(target.query, keep_blank_values=True))
        self.assertEqual(self.call('GET', download, token=False), (200, b'fixture'))
        for other in ('/api/state?' + target.query, target.path + '?' + target.query + '&preview=text',
                      f'/api/file/{private}/1?' + target.query, download.replace('space=', 'space=other')):
            self.assertEqual(self.call('GET', other, token=False)[0], 403)
        self.assertEqual(self.call('GET', download, token=False, host='not-local.test')[0], 403)

    def test_gallery_files_and_settings_use_the_named_open_room(self):
        from test_attachments import PNG

        work = self.chat
        life = work.room(work.spaces.ensure_single('companion', '陪伴')['id'])
        self.app._watch_room(life)
        self.addCleanup(life.close_room)
        project = work.net.folder.parent / 'project-a'
        project.mkdir()
        work.set_project(project)

        def seed(room, marker):
            original = room.net.record('user', marker + ' 的原话')
            room._keep_files(original, [('记录.txt', marker.encode())])
            room.gallery.thumbnailer = lambda _: b'\xff\xd8\xffthumb'
            task = room.gallery.start_task(marker + ' 的图', original, marker)
            pics = room.gallery.add(task, original, [(marker + '.png', PNG), (marker + '-draft.png', PNG)])
            return original, pics[0]['id'], pics[1]['id'], task

        original, picture, draft, task = seed(work, 'A')
        self.assertEqual(seed(life, 'B'), (original, picture, draft, task))
        a, b = work.space_id, life.space_id
        self.assertEqual(self.call('POST', '/api/do/space', {'do': 'switch', 'id': b})[0], 200)
        self.assertIn('codex', [m['member'] for m in self.call('GET', '/api/yard/watch')[1]['members']])

        def post(action, **body):
            status, result = self.call('POST', '/api/do/' + action, {'space': a, **body})
            self.assertEqual(status, 200, (action, body, result))
            return result

        items = post('gallery', do='list')['items']
        self.assertEqual([item['name'] for item in items], ['A-draft.png', 'A.png'])
        self.assertEqual(self.call('GET', items[0]['url']), (200, PNG))
        self.assertEqual(self.call('GET', f'/api/messages?space={a}&q=A')[1][0]['text'], 'A 的原话')
        self.assertEqual(self.call('GET', f'/api/messages?space={a}')[1][0]['text'], 'A 的原话')
        self.assertEqual(self.call('GET', f'/api/file/{original}/1?space={a}'), (200, b'A'))
        self.assertEqual(self.call('GET', '/api/files?' + urllib.parse.urlencode({'space': a}))[1]['items'][0]['files'][0]['size'], 1)
        self.assertIn(f'space={b}', self.call('GET', f'/api/files?space={b}')[1]['items'][0]['files'][0]['url'])
        self.assertEqual(post('gallery', do='reuse', id=picture)['name'], 'A.png')
        exported = project / '另存的文件.txt'
        with unittest.mock.patch.object(self.app, 'native', return_value=str(exported)):
            self.assertTrue(post('save_file', original=original, index=1)['ok'])
        self.assertEqual(exported.read_bytes(), b'A')
        upload = post('reuse', original=original, index=1)['id']
        self.assertEqual(self.app.uploads[upload].raw, b'A')
        self.assertEqual(self.call('POST', '/api/do/send', {'space': b, 'attachments': [upload]})[0], 400)
        self.assertIn(upload, self.app.uploads)
        self.assertTrue(post('gallery', do='favorite', id=picture, on=True)['item']['favorite'])
        result = post('gallery', do='final', id=picture)
        saved = pathlib.Path(result['saved_to'])
        self.assertEqual(saved.parent, project / 'assets' / 'leswi')
        self.assertEqual(saved.read_bytes(), PNG)
        self.assertTrue(work.gallery.task(task)['summary'])
        self.assertEqual(post('gallery', do='clean')['dropped'], 1)
        self.assertFalse(work.gallery.item(draft)['full'])
        self.assertTrue(life.gallery.item(draft)['full'])
        self.assertFalse(life.gallery.item(picture)['favorite'] or life.gallery.item(picture)['final'])
        self.assertFalse(life.gallery.task(task).get('summary'))
        for action, payload in (('gallery', {'do': 'final', 'id': picture}), ('settings', {'values': {'recent_chars': 42}}),
                                ('reuse', {'original': original, 'index': 1})):
            self.assertEqual(self.call('POST', '/api/do/' + action, payload, scope=False)[0], 400)
        before = life.net.setting('recent_chars')
        post('settings', values={'recent_chars': before + 20})
        post('standing', texts=['A 的约定'])
        self.assertEqual((work.net.setting('recent_chars'), life.net.setting('recent_chars')), (before + 20, before))
        self.assertEqual(self.call('GET', f'/api/settings?space={a}')[1]['standing'][0]['text'], 'A 的约定')
        self.assertEqual(self.call('GET', f'/api/settings?space={b}')[1]['standing'], [])
        self.assertEqual(self.call('GET', f'/api/state?space={a}')[1]['space']['id'], a)
        self.assertEqual(self.call('GET', '/api/state')[1]['space']['id'], b)

    def test_space_switch_restores_only_live_replies_including_text_streamed_away(self):
        work = self.chat
        a, b = work.space_id, work.spaces.create('游戏')['id']
        with work.busy_lock:
            task = work._register_task('codex', {'execution_id': 'one'})
        self.addCleanup(work._release_task, 'codex', task)
        turn = {'member': 'codex', 'execution': 'one', 'lane': '', 'opening': False}
        work.on_event('partial', dict(turn, text='前半句'))
        self.app.switch_to(b)
        game = self.app.view
        self.addCleanup(game.close_room)
        work.on_event('partial', dict(turn, text='前半句和后半句'))
        self.assertEqual(self.call('GET', '/api/state')[1].get('partials'), [])
        self.app.switch_to(a)
        self.assertEqual(self.call('GET', '/api/state')[1]['partials'], [dict(turn, text='前半句和后半句')])

        self.app.switch_to(b)
        side = dict(turn, execution='two', lane='甲', opening=True)
        work.on_event('partial', dict(side, text='先检查。\n\n工作结果'))
        work.on_event('partial', dict(side, text='先检查。', held=True))
        work.on_event('reply', dict(turn, text='已完成'))
        self.app.switch_to(a)
        self.assertEqual(self.app.state()['partials'], [dict(side, text='先检查。\n\n工作结果', keep='先检查。')])
        work.on_event('free', {'member': 'codex', 'attention_execution': 'two'})
        self.assertEqual(self.app.state()['partials'], [])
        work.on_event('partial', dict(turn, text='随后停止'))
        work.on_event('error', dict(turn, stopped=True, text='已停止'))
        self.assertEqual(self.app.state()['partials'], [])

    def test_stale_send_to_a_closed_work_room_keeps_its_draft(self):
        a, b = self.chat.space_id, self.chat.spaces.create('另一个工作空间')['id']
        self.assertEqual(self.call('POST', '/api/do/space', {'do': 'switch', 'id': b})[0], 200)
        draft = {'space': a, 'text': '在 A 输入', 'seq': 1}
        status, _ = self.call('POST', '/api/do/send', {'space': a, 'text': draft['text'], 'draft': draft})
        self.assertEqual(status, 400)
        self.assertEqual(self.app.draft(a)['text'], draft['text'])
        self.assertEqual(self.chat.history_page(), [])

    def test_the_upgrade_button(self):
        # User request 2026-10-28: a button beside 设置 switches to a ready version and reopens Leswi by itself,
        # and cannot be pressed while something is running.
        from memorynet import release
        home = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__('shutil').rmtree(home, ignore_errors=True))
        restarts = []
        with unittest.mock.patch('memorynet.version.VERSION', '0.1.5'):
            info = self.app.upgrade_info(home)
            self.assertEqual((info['ready'], info['preparing'], info['failed']), (None, None, None))
            with self.assertRaises(RuntimeError):
                self.app.upgrade(home, restart=lambda *a: restarts.append(a))
            release.write_state(home, {'current': '0.1.4', 'pending': '0.1.4', 'pending_reason': 'rollback'})
            self.assertIsNone(self.app.upgrade_info(home)['ready'])  # going back is not an upgrade
            release.write_state(home, {'current': '0.1.5', 'pending': '0.1.6'})
            self.assertEqual(self.app.upgrade_info(home)['ready'], '0.1.6')
            self.chat.busy['claude'] = {'task': '改项目'}
            info = self.app.upgrade_info(home)
            self.assertIn('正在忙', info['busy'])
            with self.assertRaises(RuntimeError):
                self.app.upgrade(home, restart=lambda *a: restarts.append(a))
            self.assertEqual((restarts, self.app.upgrading), ([], None))  # nothing was closed
            del self.chat.busy['claude']
            self.assertEqual(self.app.upgrade(home, restart=lambda *a: restarts.append(a)), {'ok': True, 'version': '0.1.6'})
        self.assertEqual(len(restarts), 1)
        self.assertEqual(self.app.upgrading, '0.1.6')  # main() closes Leswi on this; the launcher opens 0.1.6

    def test_the_button_offers_publishing_the_held_changes(self):
        # User decision 2026-11-01: members' changes are held; the button says how many and publishes them on a click.
        from memorynet import release
        home = pathlib.Path(tempfile.mkdtemp())  # never the real app folder
        self.addCleanup(lambda: __import__('shutil').rmtree(home, ignore_errors=True))
        with unittest.mock.patch.object(release, 'app_home', lambda: home):
            self.assertEqual(self.app.upgrade_info(home)['unreleased'], 0)
            release.note_unreleased(home, source='src', member='claude', build_id=1, space_id='x')
            release.note_unreleased(home, source='src', member='codex', build_id=2, space_id='x')
            info = self.app.upgrade_info(home)
            self.assertEqual((info['unreleased'], info['queued']), (2, False))
            started = []
            self.chat.release_home = home
            with unittest.mock.patch.object(self.chat, 'start_release', side_effect=lambda *a, **k: started.append((a, k))):
                status, r = self.call('POST', '/api/do/publish', {})
        self.assertEqual(status, 200, r)
        self.assertEqual(r['changes'], 2)
        self.assertEqual(len(started), 1)
        self.assertEqual(started[0][0][0], 'src')

    def test_held_changes_are_on_the_upgrade_button_with_no_background_suite(self):
        # (11-15: the background pre-run full suite was removed; the button only counts the held changes.)
        from memorynet import release
        home = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__('shutil').rmtree(home, ignore_errors=True))
        release.note_unreleased(home, source='src', member='gpt', build_id=3, space_id='x')
        with unittest.mock.patch.object(release, 'app_home', lambda: home):
            code, result = self.call('POST', '/api/do/ping', {})
        self.assertEqual(code, 200)
        self.assertEqual(result['upgrade']['unreleased'], 1)
        self.assertNotIn('background', result['upgrade'])
        self.assertIsNone(result['upgrade']['ready'])
        self.assertFalse((home / 'test-proofs' / 'background').exists())

    def test_ordinary_edition_keeps_ping_without_developer_publishing(self):
        self.app.watcher = unittest.mock.Mock()
        (web.data_dir() / 'watch.json').write_text('{"claude":{"tool":"1.2.3"}}', encoding='utf-8')
        with (unittest.mock.patch.object(web, 'ORDINARY', True),
              unittest.mock.patch('memorynet.release.read_state') as state,
              unittest.mock.patch.object(self.chat, 'publish_held') as publish):
            for space in (self.chat.space_id, 'closed-room'):
                status, result = self.call('POST', '/api/do/ping', {'space': space})
                self.assertEqual(status, 200, result)
                self.assertIsNone(result['upgrade'])
            status, result = self.call('POST', '/api/do/publish', {})
            self.assertEqual((status, result['error']), (400, '普通版不提供开发版的发布操作。'))
            status, info = self.call('GET', '/api/settings?' + urllib.parse.urlencode({'space': self.chat.space_id}))
            self.assertEqual(status, 200, info)
            self.assertEqual(info['watch'], {'state': {'claude': {'tool': '1.2.3'}}, 'repairs': False})
            self.assertIsNone(info['pending'])
            self.assertIsNone(info['previous'])
        state.assert_not_called()
        publish.assert_not_called()
        self.app.watcher.source.assert_not_called()

    def test_app_update_actions_are_app_wide_and_open_the_confirmed_release_only(self):
        import io
        from memorynet import watch
        action = '/api/do/app_update_'
        call = lambda suffix, body=None, **opts: self.call('POST', action + suffix, body, scope=False, **opts)
        with unittest.mock.patch('memorynet.web_spaces.webbrowser.open', return_value=True) as opened:
            self.assertEqual(call('check')[0], 400)  # development edition
            self.app.app_updates = watch.AppUpdates('0.1.280')
            fake = {'tag_name': 'v0.1.281', 'draft': False, 'prerelease': False, 'html_url': 'file:///setup.exe'}
            with (unittest.mock.patch.object(watch, 'APP_UPDATE_REPO', 'Example/Leswi'),
                  unittest.mock.patch.object(watch.urllib.request, 'build_opener') as opener):
                opener.return_value.open.return_value = io.BytesIO(json.dumps(fake).encode())
                self.assertEqual(call('check', token=False)[0], 403)
                self.assertEqual(call('open', {'version': '0.1.281'})[0], 400)
                self.assertEqual(call('check', {'space': 'closed-room'}), (200, {'state': 'available', 'version': '0.1.281'}))
            self.assertEqual(self.call('POST', '/api/do/ping', {'space': 'closed-room'})[1]['app_update'], '0.1.281')
            self.assertEqual(call('open', {'version': '0.1.281'}, token=False)[0], 403)
            self.assertEqual(call('open', {'version': '0.1.282'})[0], 400)
            opened.assert_not_called()
            self.assertEqual(call('open', {'version': '0.1.281', 'url': 'file:///setup.exe'}), (200, {'ok': True}))
            opened.assert_called_once_with('https://github.com/Example/Leswi/releases/tag/v0.1.281', new=2)

    def test_a_failed_publish_shows_on_the_button_and_the_ping_carries_it(self):
        from memorynet import release
        home = pathlib.Path(tempfile.mkdtemp())  # never the real app folder
        self.addCleanup(lambda: __import__('shutil').rmtree(home, ignore_errors=True))
        self.app.on_engine_event('release_done', {'ok': False, 'stage': 'tests', 'detail': '1 个测试没过'})
        with unittest.mock.patch.object(release, 'app_home', lambda: home):
            status, r = self.call('POST', '/api/do/ping', {})
        self.assertEqual(status, 200)
        self.assertEqual(r['upgrade']['failed']['stage'], 'tests')
        self.app.on_engine_event('release_done', {'ok': True, 'version': '0.1.9', 'tests': {}})
        self.assertIsNone(self.app.release_failed)

    def test_unticking_the_member_being_talked_to_takes_the_line_down(self):
        # Reproduced 2026-11-11: Codex unticked, "正在和 Codex 说" stayed while messages went by the window's mode.
        self.chat.talking_to = 'codex'
        status, _ = self.call('POST', '/api/do/enable', {'member': 'claude', 'on': False})
        self.assertEqual(status, 200)
        self.assertEqual(self.chat.talking_to, 'codex')  # someone else unticked: still talking to her
        status, _ = self.call('POST', '/api/do/enable', {'member': 'codex', 'on': False})
        self.assertEqual(status, 200)
        self.assertIsNone(self.chat.talking_to)
        self.assertEqual(self.chat.net._meta('talking_to'), '')  # kept with the window since 2026-11-19: cleared there too
        status, state = self.call('GET', '/api/state')
        self.assertEqual(status, 200)
        self.assertIn('talking_to', state)
        self.assertIsNone(state['talking_to'])

    def test_the_mode_list_has_no_members_and_says_what_each_mode_does(self):
        # User decision 2026-11-19: "回答方式：Codex" is gone (@ is how to talk to one); each mode has a line
        status, state = self.call('GET', '/api/state')
        self.assertEqual(status, 200)
        self.assertEqual([m['id'] for m in state['modes']], list(modes.MODES))
        self.assertTrue(all(m['hint'] for m in state['modes']))
        self.assertEqual(self.call('POST', '/api/do/mode', {'mode': 'codex'})[0], 400)
        page = (pathlib.Path(web.STATIC) / 'index.html').read_text(encoding='utf-8')
        # User 2026-11-27: the mode is a pill beside +, not folded behind "消息选项".
        bar = page.partition('<div class="composer-bar">')[2].partition('id="send"')[0]
        self.assertIn('<select id="mode"', bar)
        self.assertNotIn('composerOptions', page)
        self.assertEqual(self.call('POST', '/api/do/mode', {'mode': 'joint'})[0], 200)
        current = self.call('GET', '/api/state')[1]
        self.assertEqual(current['mode'], 'discuss')
        self.assertEqual([m['label'] for m in current['modes'] if m['id'] == 'discuss'], ['合作讨论'])
        self.assertNotIn('joint', [m['id'] for m in current['modes']])

    def test_unnamed_discussion_send_waits_for_the_lane_selection(self):
        self.assertEqual(self.call('POST', '/api/do/mode', {'mode': 'discuss'})[0], 200)
        body = {'text': '在甲栏讨论存档', 'lane': '甲'}
        self.assertEqual(self.call('POST', '/api/do/send', body), (200, {'pick_discussion': True}))
        self.assertFalse(self.chat.last_user_text())
        status, selected = self.call('POST', '/api/do/discussion_members', {'lane': '甲', 'members': ['claude', 'codex']})
        self.assertEqual(status, 200)
        self.assertEqual(selected['joint_members'], ['claude', 'codex'])
        self.assertEqual(self.call('POST', '/api/do/send', {**body, 'lane': '乙'}), (200, {'pick_discussion': True}))
        self.assertEqual(self.call('GET', '/api/state')[1]['discussions'], {'甲': {'members': ['claude', 'codex']}})
        self.assertEqual(self.call('POST', '/api/do/discussion_exit', {'lane': '甲'}), (200, {'ok': True, 'mode': 'auto'}))
        state = self.call('GET', '/api/state')[1]
        self.assertEqual(state['mode'], 'auto')
        self.assertEqual(state['discussions'], {})
        self.assertFalse(self.chat.last_user_text())

    def test_preview_says_where_the_message_would_go(self):
        status, got = self.call('POST', '/api/do/preview', {'text': '@Codex 看看', 'talking_to': None})
        self.assertEqual(status, 200)
        self.assertTrue(got['line'].startswith('将发给：'), got)
        self.assertIn(self.chat.label('codex'), got['line'])
        status, got = self.call('POST', '/api/do/preview', {'text': '那存档呢', 'talking_to': 'codex'})
        self.assertIn('接着刚才的对话', got['line'])
        status, got = self.call('POST', '/api/do/preview', {'text': '那存档呢', 'talking_to': 'nobody'})
        self.assertEqual(status, 200)
        self.assertNotIn('接着刚才的对话', got['line'])
        # left out: who the room is talking to now, as send takes it (review 2026-11-19)
        self.chat.talking_to = 'codex'
        self.addCleanup(setattr, self.chat, 'talking_to', None)
        status, got = self.call('POST', '/api/do/preview', {'text': '那存档呢'})
        self.assertIn('接着刚才的对话', got['line'])
        self.assertFalse(self.chat.busy)  # nothing was sent

    def test_a_message_is_sent_to_whoever_the_line_named_when_it_was_sent(self):
        # User decision 2026-11-11: each message decides for itself; the page says what its line showed.
        got = queue.Queue()
        with unittest.mock.patch.object(self.chat, 'send', lambda text, **kw: got.put((text, kw.get('talking_to')))):
            self.chat.talking_to = 'codex'  # the message before has just named Codex
            for body, expected in [({'talking_to': None}, None), ({'talking_to': 'claude'}, 'claude'),
                                   ({}, 'codex'), ({'talking_to': ['codex']}, None), ({'talking_to': 'nobody'}, None)]:
                status, _ = self.call('POST', '/api/do/send', dict(body, text='嗯', request_id='t'))
                self.assertEqual(status, 200)
                self.assertEqual(got.get(timeout=5), ('嗯', expected), body)
        page = (pathlib.Path(web.STATIC) / 'app.js').read_text(encoding='utf-8')
        self.assertIn('talking_to }', page[page.index('async function send()'):])

    def test_switching_space_takes_the_talking_line_down(self):
        # Found 2026-11-11: "正在和 Codex 说" went along into the other space.
        self.chat.talking_to = 'codex'
        status, state = self.call('POST', '/api/do/space', {'do': 'create', 'name': '另一个', 'switch': True})
        self.assertEqual(status, 200)
        self.assertEqual(state['space']['name'], '另一个')
        self.assertIsNone(self.chat.talking_to)
        self.assertIsNone(state['talking_to'])

    def test_explicit_send_target_wins_over_window_and_other_names(self):
        events = self.app.hub.subscribe(0)
        for mode, text in [('joint', '这一条要作为普通消息'), ('discuss', '这一条还是给原成员'),
                           ('free', '看看 Claude 上次说的那处')]:
            with self.subTest(mode=mode, text=text):
                self.chat.set_mode(mode)
                status, _ = self.call('POST', '/api/do/send', {'text': text, 'targets': ['codex'], 'talking_to': 'claude'})
                self.assertEqual(status, 200)
                replies, users = [], []
                while True:
                    event = events.get(timeout=10)
                    self.assertNotEqual(event['kind'], 'failed', event)
                    if event['kind'] == 'user':
                        users.append(event['data'])
                    if event['kind'] == 'reply':
                        replies.append(event['data']['member'])
                    if event['kind'] == 'done':
                        break
                self.assertEqual([u['invited'] for u in users], [['codex']])
                self.assertEqual(replies, ['codex'])

    def test_send_rejects_invalid_explicit_targets(self):
        for targets in ([], 'codex', ['nobody'], [None], [['codex']]):
            with self.subTest(targets=targets):
                self.assertEqual(self.call('POST', '/api/do/send', {'text': '请回答', 'targets': targets})[0], 400)

    def test_the_window_no_longer_cuts_a_failed_publish_itself(self):
        # 2026-11-11: release.short_detail keeps it within 1500 already; the page's own slice(-1500) did nothing.
        page = (pathlib.Path(web.STATIC) / 'app.js').read_text(encoding='utf-8')
        self.assertNotIn('slice(-1500)', page)
        self.assertIn("String(d.detail) : ''", page)

    def test_a_long_failed_publish_keeps_its_first_line(self):
        # 2026-11-11: only the last 1500 characters were kept, and the window said "有全部通过，未发布".
        sent = []
        detail = '测试没有全部通过，未发布。\n' + '输出' * 1500 + '\nFAILED (errors=1)'
        with unittest.mock.patch.object(self.app.hub, 'put', lambda kind, data: sent.append((kind, data))):
            self.app.on_engine_event('release_done', {'ok': False, 'stage': 'tests', 'detail': detail})
        shown = next(d for k, d in sent if k == 'release_done')['detail']
        self.assertTrue(shown.startswith('测试没有全部通过，未发布。\n'))
        self.assertTrue(shown.endswith('FAILED (errors=1)'))
        self.assertLessEqual(len(shown), 1500)
        self.assertEqual(self.app.release_failed['detail'], shown)


class AlreadyOpenTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'win32', 'native window is Windows-only')
    def test_main_window_uses_the_native_host_with_edge_as_fallback(self):
        from unittest.mock import patch
        url = 'http://127.0.0.1:1/'
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(web, 'data_dir', return_value=pathlib.Path(folder)), \
                patch('memorynet.window_host.launch', side_effect=['native', None]) as launch, \
                patch.object(web, 'open_window', return_value='edge') as edge:
            self.assertEqual(web.open_main_window(url), 'native')
            edge.assert_not_called()
            self.assertEqual(web.open_main_window(url), 'edge')
            launch.assert_called_with(url, pathlib.Path(folder) / 'window-webview2')
            edge.assert_called_once_with(url)


    def test_opening_again_says_so_with_its_own_exit_code(self):
        # The launcher keeps a pending version on this code instead of calling it broken (launcher.ALREADY_OPEN).
        from unittest.mock import patch
        with patch.object(web, 'running_window', return_value='http://127.0.0.1:1/'), \
                patch.object(web, 'focus_window', return_value=True):
            self.assertEqual(web.main(), web.ALREADY_OPEN)
        launcher = (pathlib.Path(web.__file__).with_name('launcher.py')).read_text(encoding='utf-8')
        self.assertIn(f'ALREADY_OPEN = {web.ALREADY_OPEN}', launcher)


class CrashLogTests(unittest.TestCase):
    def test_errors_nobody_caught_end_up_in_the_crash_log(self):
        # Found 2026-10-28: Leswi closed by itself a few times and nothing said why.
        import faulthandler
        from unittest.mock import patch
        old_hooks = (sys.excepthook, threading.excepthook)
        with tempfile.TemporaryDirectory() as d, patch.object(web, 'data_dir', lambda: pathlib.Path(d)):
            log = pathlib.Path(d) / web.CRASH_LOG
            log.write_bytes(b'x' * (web.CRASH_KEEP + 10))
            root = type('Root', (), {})()
            stream = web.record_crashes(root)
            try:
                self.assertLessEqual(log.stat().st_size, web.CRASH_KEEP // 2)  # an old, long log is cut down
                self.assertTrue(faulthandler.is_enabled())

                def broken():
                    raise ValueError('后台线程坏了')
                t = threading.Thread(target=broken, name='整理')
                # The exception is the point of this test, so the runner must not fail the group for it -- but only
                # for this thread and this class (2026-11-11): any other thread's error still fails the group.
                testrun.expect_thread_errors(thread='整理', error=ValueError)
                with patch('sys.stderr'):
                    t.start()
                    t.join()
                try:
                    raise KeyError('窗口回调坏了')
                except KeyError as exc:
                    root.report_callback_exception(type(exc), exc, exc.__traceback__)
                with patch('sys.stderr'):
                    try:
                        raise RuntimeError('主线程坏了')
                    except RuntimeError as exc:
                        sys.excepthook(type(exc), exc, exc.__traceback__)
                web.crash_note('关闭：窗口 30 秒没有回应')
            finally:
                faulthandler.disable()
                if stream:
                    stream.close()
                sys.excepthook, threading.excepthook = old_hooks
            text = log.read_text(encoding='utf-8', errors='replace')
        self.assertIn('后台出错（线程 整理）', text)
        self.assertIn('ValueError: 后台线程坏了', text)
        self.assertIn('窗口出错', text)
        self.assertIn('窗口回调坏了', text)
        self.assertIn('未处理的错误', text)
        self.assertIn('RuntimeError: 主线程坏了', text)
        self.assertIn('关闭：窗口 30 秒没有回应', text)


@unittest.skipUnless(web.os.name == 'nt', 'dedicated Windows Edge profile')
class WindowNotificationProfileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='window-notifications-')
        self.addCleanup(temp.cleanup)
        self.home = pathlib.Path(temp.name)
        self.enterContext(unittest.mock.patch.object(web, 'data_dir', return_value=self.home))
        self.path = self.home / 'window' / 'Default' / 'Preferences'
        self.url = 'http://127.0.0.1:12345/private-window/'
        self.origin = 'http://127.0.0.1:12345,*'

    def seed(self, value):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(value), encoding='utf-8')

    def test_new_profile_is_granted_only_its_local_origin(self):
        self.assertTrue(web.prepare_window_profile(self.url, 'dark'))
        prefs = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(prefs, {'browser': {'theme': {'color_scheme2': 2}},
                                 'profile': {'content_settings': {'exceptions': {
                                     'notifications': {self.origin: {'setting': 1}}}}}})
        self.assertFalse((self.home / 'Default').exists())

    def test_preserves_other_sites_settings_and_does_not_reenable_popup_switch(self):
        original = {'unrelated': {'value': 3}, 'browser': {'theme': {'other': 3}},
                    'profile': {'content_settings': {'exceptions': {
            'notifications': {'https://example.com:443,*': {'setting': 2},
                              self.origin: {'setting': 2, 'last_modified': 'original'}},
            'geolocation': {'*': {'setting': 2}}}}}}
        self.seed(original)
        switches = self.home / 'attention.json'
        switches.write_text('{"sound": false, "popup": false}', encoding='utf-8')
        self.assertTrue(web.prepare_window_profile(self.url, 'light'))
        original['browser']['theme']['color_scheme2'] = 1
        original['profile']['content_settings']['exceptions']['notifications'][self.origin]['setting'] = 1
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8')), original)
        self.assertEqual(json.loads(switches.read_text(encoding='utf-8')), {'sound': False, 'popup': False})

    def test_invalid_or_external_origins_do_not_touch_any_profile(self):
        for url in ('https://example.com/', 'http://localhost:12345/', 'http://127.0.0.1/',
                    'http://127.0.0.1:bad/', 'http://name@127.0.0.1:12345/', 'file:///window'):
            with self.subTest(url=url):
                self.assertFalse(web.prepare_window_profile(url, 'dark'))
                self.assertFalse(self.path.exists())

    def test_bad_preferences_are_not_overwritten(self):
        for text in ('{', '[]', '{"profile":null}', '{"profile":{"content_settings":[]}}'):
            with self.subTest(text=text):
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(text, encoding='utf-8')
                self.assertFalse(web.prepare_window_profile(self.url, 'dark'))
                self.assertEqual(self.path.read_text(encoding='utf-8'), text)

    def test_live_edge_profile_is_not_edited(self):
        import ctypes
        import ctypes.wintypes as w
        self.seed({'unrelated': True})
        before = self.path.read_bytes()
        create = ctypes.WinDLL('kernel32', use_last_error=True).CreateFileW
        create.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
        create.restype = w.HANDLE
        handle = create(str(self.home / 'window' / 'lockfile'), 0xC0000000, 0, None, 4, 0x80, None)
        self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
        try:
            self.assertFalse(web.prepare_window_profile(self.url, 'dark'))
            self.assertEqual(self.path.read_bytes(), before)
        finally:
            close = ctypes.WinDLL('kernel32').CloseHandle
            close.argtypes = [w.HANDLE]
            close.restype = w.BOOL
            self.assertTrue(close(handle))

    def test_profile_is_written_before_launching_edge(self):
        import os
        edge = next((pathlib.Path(os.environ.get(key, '')) / 'Microsoft/Edge/Application/msedge.exe'
                     for key in ('PROGRAMFILES(X86)', 'PROGRAMFILES')
                     if (pathlib.Path(os.environ.get(key, '')) / 'Microsoft/Edge/Application/msedge.exe').exists()), None)
        if edge is None:
            self.skipTest('Edge unavailable')
        def launch(command):
            prefs = json.loads(self.path.read_text(encoding='utf-8'))
            self.assertEqual(prefs['profile']['content_settings']['exceptions']['notifications'][self.origin]['setting'], 1)
            self.assertIn('--user-data-dir=' + str(self.home / 'window'), command)
            return 'fixture process'
        with unittest.mock.patch('subprocess.Popen', side_effect=launch):
            self.assertEqual(web.open_window(self.url), 'fixture process')

    def test_window_frame_follows_the_chosen_look(self):
        launches = []
        def launch(command):
            prefs = json.loads(self.path.read_text(encoding='utf-8'))
            launches.append((prefs['browser']['theme']['color_scheme2'], '--force-dark-mode' in command))
        with unittest.mock.patch.object(web, 'find_edge', return_value='edge.exe'), \
             unittest.mock.patch('subprocess.Popen', side_effect=launch):
            web.open_window(self.url)
            for theme in ('light', 'auto', 'dark', 'sepia'):
                (self.home / 'attention.json').write_text(json.dumps({'theme': theme}), encoding='utf-8')
                web.open_window(self.url)
        self.assertEqual(launches, [(2, True), (1, False), (0, False), (2, True), (2, True)])

    def test_real_edge_reads_explicit_grant_despite_existing_prompt_embargo(self):
        import http.server
        import os
        import subprocess
        edge = next((pathlib.Path(os.environ.get(key, '')) / 'Microsoft/Edge/Application/msedge.exe'
                     for key in ('PROGRAMFILES(X86)', 'PROGRAMFILES')
                     if (pathlib.Path(os.environ.get(key, '')) / 'Microsoft/Edge/Application/msedge.exe').exists()), None)
        if edge is None:
            self.skipTest('Edge unavailable')
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.end_headers()
                self.wfile.write(b'<body><script>document.body.textContent="permission:"+Notification.permission</script>')
            def log_message(self, *args):
                pass
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}/'
        stamp = (time.time() + 11644473600) * 1000000  # Chromium's microseconds since the Windows epoch.
        self.seed({'profile': {'content_settings': {'exceptions': {'permission_autoblocking_data': {
            url.rstrip('/') + ',*': {'last_modified': str(int(stamp)), 'setting': {
                'Notifications': {'dismiss_count': 4, 'ignore_count': 4,
                                  'dismissal_embargo_days': stamp, 'ignore_embargo_days': stamp}}}}}}}})
        def probe():
            result = subprocess.run([str(edge), '--headless', '--dump-dom', '--no-first-run',
                                     '--disable-gpu', '--no-default-browser-check',
                                     '--user-data-dir=' + str(self.home / 'window'), url],
                                    capture_output=True, timeout=45)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace')[-1000:])
            return result.stdout
        self.assertIn(b'permission:denied', probe(), 'fixture must actually reproduce the embargo')
        self.assertTrue(web.prepare_window_profile(url, 'auto'))
        self.assertIn(b'permission:granted', probe())


class WindowWatchTests(unittest.TestCase):
    """Found 2026-10-28: Leswi closed by itself while its window was minimized; Edge slowed the page's ping."""

    def app(self, last_seen, opened=True, bye_at=None, in_tray=False, imported=False, upgrading=False, restarting=False):
        return type('App', (), {'upgrading': upgrading, 'restarting': restarting, 'opened': opened, 'last_seen': last_seen,
                                'bye_at': bye_at, 'in_tray': in_tray, 'imported': imported})()

    def test_edge_keeps_a_background_window_ticking(self):
        flags = ' '.join(web.EDGE_FLAGS)
        self.assertIn('--disable-background-timer-throttling', flags)
        self.assertIn('--disable-renderer-backgrounding', flags)
        self.assertIn('IntensiveWakeUpThrottling', flags)
        self.assertEqual(sum(f.startswith('--disable-features=') for f in web.EDGE_FLAGS), 1)  # a second one would win

    def test_a_throttled_ping_once_a_minute_does_not_close_leswi(self):
        self.assertGreaterEqual(web.QUIET_LIMIT, 90)
        self.assertIsNone(web.closing_reason(self.app(1000), 1065, 1064))
        self.assertEqual(web.closing_reason(self.app(1000), 1000 + web.QUIET_LIMIT + 1, 1000 + web.QUIET_LIMIT),
                         f'窗口 {web.QUIET_LIMIT + 1} 秒没有回应')

    def test_waking_from_sleep_gives_the_page_a_fresh_chance(self):
        app = self.app(1000)
        self.assertIsNone(web.closing_reason(app, 5000, 1001))  # the watch itself was asleep for over an hour
        self.assertEqual(app.last_seen, 5000)

    def test_closing_the_window_still_ends_quickly(self):
        self.assertIsNone(web.closing_reason(self.app(1000, bye_at=1000), 1003, 1002))
        self.assertEqual(web.closing_reason(self.app(1000, bye_at=1000), 1005, 1004), '窗口已关闭')
        self.assertIsNone(web.closing_reason(self.app(1001, bye_at=1000), 1005, 1004))  # a reload came back


class TrayTests(unittest.TestCase):
    """User 2026-11-19: the main window's × hides Leswi in the tray; only 退出 there ends it."""

    app = WindowWatchTests.app

    def test_a_closed_or_silent_window_goes_to_the_tray(self):
        self.assertEqual(tray.after_close(self.app(1000), '窗口已关闭', True), 'tray')
        self.assertEqual(tray.after_close(self.app(1000), '窗口 121 秒没有回应', True), 'tray')

    def test_upgrade_import_or_no_icon_still_ends_leswi(self):
        self.assertEqual(tray.after_close(self.app(1000), '升级', True), 'quit')
        self.assertEqual(tray.after_close(self.app(1000, imported=True), '窗口已关闭', True), 'quit')
        self.assertEqual(tray.after_close(self.app(1000), '窗口已关闭', False), 'quit')  # no way back without the icon

    def test_in_the_tray_nothing_but_an_upgrade_closes_it(self):
        self.assertIsNone(web.closing_reason(self.app(1000, in_tray=True), 1000 + 10 * web.QUIET_LIMIT, 1000 + 10 * web.QUIET_LIMIT - 1))
        self.assertIsNone(web.closing_reason(self.app(1000, bye_at=1000, in_tray=True), 1005, 1004))
        self.assertEqual(web.closing_reason(self.app(1000, in_tray=True, upgrading='0.2'), 1005, 1004), '升级')
        # the first-use guide's restart ends it too, never into the tray (user 2026-11-28)
        self.assertEqual(web.closing_reason(self.app(1000, in_tray=True, restarting=True), 1005, 1004), '重新打开')

    def test_the_launcher_takes_a_leswi_in_the_tray_as_in_use(self):
        import json
        import pathlib
        import tempfile
        from unittest import mock
        from memorynet import launcher
        with tempfile.TemporaryDirectory() as d:
            home = pathlib.Path(d) / 'app'
            home.mkdir()
            with mock.patch.object(launcher, 'HOME', home):
                (home.parent / 'window.json').write_text(json.dumps({'pid': 1, 'tray': True}), encoding='utf-8')
                self.assertTrue(launcher.window_open())
                (home.parent / 'window.json').write_text(json.dumps({'pid': 1}), encoding='utf-8')  # closing now
                if __import__('os').name == 'nt':
                    import ctypes
                    with mock.patch.object(ctypes.windll.user32, 'EnumWindows', lambda *a: True):  # no window on screen
                        self.assertFalse(launcher.window_open())

    def test_native_popup_uses_the_tray_icon_and_silence_flag(self):
        import ctypes
        shell_calls = []
        opened = []
        icon = tray.Tray('test.ico', '验收', lambda: opened.append(True), lambda: None)
        self.assertFalse(icon.notify('回复了', '测试', sound=False))
        icon.hwnd, icon.icon, icon.shown = 1, 2, True

        def shell(action, pointer):
            data = ctypes.cast(pointer, ctypes.POINTER(tray.NOTIFYICONDATAW)).contents
            shell_calls.append((action, data.uFlags, data.szInfoTitle, data.szInfo, data.dwInfoFlags))
            return True

        from types import SimpleNamespace
        icon.s = SimpleNamespace(Shell_NotifyIconW=shell)
        self.assertTrue(icon.notify('回复了', '验收😀' * 100, sound=False))
        self.assertTrue(icon.notify('回复了', '测试', sound=True))
        action, flags, title, body, options = shell_calls[0]
        self.assertEqual((action, flags, title), (tray.NIM_MODIFY, tray.NIF_INFO, '回复了'))
        self.assertLessEqual(len(body.encode('utf-16-le')), 510)
        self.assertTrue(options & tray.NIIF_NOSOUND)
        self.assertFalse(shell_calls[1][-1] & tray.NIIF_NOSOUND)
        icon._proc(icon.hwnd, tray.CALLBACK, 0, tray.NIN_BALLOONUSERCLICK)
        self.assertEqual(opened, [True])

    def test_the_menu_offers_open_and_quit_in_chinese(self):
        from memorynet import tray
        self.assertEqual([t for c, t in tray.MENU if c], ['打开 Leswi', '退出'])
        if __import__('os').name == 'nt':
            import ctypes
            self.assertEqual(ctypes.sizeof(tray.NOTIFYICONDATAW), 976 if ctypes.sizeof(ctypes.c_void_p) == 8 else 956)


if __name__ == '__main__':
    unittest.main()
