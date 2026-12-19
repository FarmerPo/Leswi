"""Plan step 4, the page side: the inbox, dropped files and grey rows, with fake files only."""
from pathlib import Path
from io import BytesIO
import json
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from memorynet import mcp_list, plugin_import, web_plugins
from memorynet.connector_claude import claude_args
from memorynet.connectors import CLIConnector
from memorynet.groupchat import GroupChat
from memorynet.memory_tools import MemoryTools
from memorynet.plugins import Plugins
from memorynet.skills import Skills
from memorynet.spaces import Spaces
from memorynet.web import WebApp
from tests.test_caretaker import FakeModels

SKILL = '---\nname: 查天气\ndescription: 教成员查天气\n---\n先看城市\n'
BATCH = 'a' * 32


def zipped(name, data):
    raw = BytesIO()
    with zipfile.ZipFile(raw, 'w') as archive:
        archive.writestr(name, data)
    return raw.getvalue()


class ChatInstallTests(unittest.TestCase):
    def test_settings_install_skills_in_the_current_area_and_keep_enablement_on_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            spaces = Spaces(root)
            work = spaces.current()['id']
            life = spaces.ensure_single('sample', '陪伴测试')['id']
            spaces.set_current(life)
            for reopened in (False, True):
                chat = GroupChat(spaces=Spaces(root), members={}, models=FakeModels())
                try:
                    self.assertTrue(chat.in_life())
                    app = WebApp(chat)
                    with patch.object(app, 'settings', side_effect=lambda: web_plugins.skill_listing(chat)):
                        if not reopened:
                            work_id = chat.work_skills.add_from_member('sample', '查天气', '工作技能', '工作区用的版本')
                            chat.work_skills.set_state(work_id, True)
                            web_plugins.upload(chat, BATCH, 'SKILL.md', SKILL.encode('utf-8'))
                            [card] = web_plugins.upload_done(chat, BATCH)['cards']
                            self.assertIsNone(chat.skills.find('查天气'))
                            result = web_plugins.act(app, 'plugin_install', {'id': card['id'], 'enable': True})
                            self.assertEqual(len(result['installed']), 1)
                            [skill] = [row for row in app.settings() if not row['builtin']]
                            self.assertEqual((skill['name'], skill['state']), ('查天气', 'on'))
                            self.assertIn('先看城市', chat.skills.read('查天气'))
                            updated = web_plugins.act(app, 'skill_state', {'id': skill['id'], 'on': False})
                            self.assertEqual(next(s['state'] for s in updated if s['id'] == skill['id']), 'off')
                        else:
                            [skill] = [row for row in app.settings() if not row['builtin']]
                            self.assertEqual((skill['name'], skill['state']), ('查天气', 'off'))
                        self.assertIsNone(chat.skills.find('查天气'))
                        self.assertIn('工作区用的版本', chat.work_skills.read('查天气', work))
                        self.assertNotIn('先看城市', chat.work_skills.read('查天气', work))
                finally:
                    chat.close()

    def test_one_card_installs_zip_attachments_for_the_next_claude_round(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        claude = CLIConnector('claude')
        chat = GroupChat(spaces=Spaces(root), members={'claude': claude}, models=FakeModels())
        self.addCleanup(chat.close)
        app = WebApp(chat)
        events = []
        app.hub.put = lambda kind, data: events.append((kind, data))
        original = chat.net.record('ai', '附上两个包', member='claude', lane='素材')
        plugin = dict(id='weather', type='mcp', name='Weather', command=sys.executable, args=[], when='always')
        files = [('工具.zip', zipped('plugin.json', json.dumps(plugin))), ('技能.zip', zipped('SKILL.md', SKILL))]
        chat._keep_files(original, files)
        user = chat.net.record('user', '装上', lane='素材')
        with chat._task_scope({'claude': {'since': user, 'lane': ''}}):
            self.assertIn('当前附栏', MemoryTools(chat, 'claude').run('request_addon_install', {'original': original}))
        with chat._task_scope({'claude': {'since': user, 'lane': '素材'}}):
            tool = MemoryTools(chat, 'claude')
            self.assertIn('request_addon_install', {t['name'] for t in tool.tools})
            for _ in range(2):
                self.assertTrue(tool.run('request_addon_install', {'original': original}).startswith('已在'))
        [card] = app.state()['addon_install_cards']
        self.assertEqual((card['lane'], card['original'], card['files']), ('素材', original, [name for name, _ in files]))
        self.assertCountEqual([item['name'] for item in card['look']], ['Weather', '查天气'])
        self.assertEqual(sum(kind == 'addon_install_card' for kind, _ in events), 1)
        self.assertNotIn('weather', chat.mcp_servers_for(True, 'claude'))  # Leswi's own search and browser are there
        self.assertIsNone(chat.work_skills.find('查天气', chat.space_id))
        self.assertEqual(chat.read_file(original, 1), files[0])
        self.assertTrue(app.act('addon_install_answer', {'id': card['id'], 'approve': True})['approved'])
        self.assertEqual(app.state()['addon_install_cards'], [])
        with self.assertRaises(ValueError):
            app.act('addon_install_answer', {'id': card['id'], 'approve': True})
        self.assertIsNotNone(chat.work_skills.find('查天气', chat.space_id))
        claude.mcp_servers = chat.mcp_servers_for(True, 'claude')
        args = claude_args(claude, root / 'out.txt', read=root)
        config = json.loads(Path(args[args.index('--mcp-config') + 1]).read_text(encoding='utf-8'))
        self.assertEqual(config['mcpServers']['weather']['command'], sys.executable)


    def test_user_can_confirm_five_addons_in_the_original_conversation(self):
        with tempfile.TemporaryDirectory() as folder:
            claude = CLIConnector('claude')
            chat = GroupChat(spaces=Spaces(Path(folder)), members={'claude': claude}, models=FakeModels())
            try:
                app = WebApp(chat)
                events = []
                app.hub.put = lambda kind, data: events.append((kind, data))
                plugin = dict(id='weather', type='mcp', name='Weather', command=sys.executable, args=[], when='always')
                names = ['查天气', '技能二', '技能三', '技能四']
                files = [('工具.zip', zipped('plugin.json', json.dumps(plugin)))]
                files += [(f'{name}.zip', zipped('SKILL.md', SKILL.replace('查天气', name))) for name in names]

                def offer(lane, packages):
                    original = chat.net.record('ai', '安装包', member='claude', lane=lane)
                    chat._keep_files(original, packages)
                    user = chat.net.record('user', '帮我准备安装', lane=lane)
                    with chat._task_scope({'claude': {'since': user, 'lane': lane}}):
                        tool = MemoryTools(chat, 'claude')
                        self.assertTrue(tool.run('request_addon_install', {'original': original}).startswith('已在'))
                    return original

                wrong_lane = offer('其他', [('其他技能.zip', zipped('SKILL.md', SKILL.replace('查天气', '其他技能')))])
                original = offer('素材', files)
                extra = offer('素材', [('另一个技能.zip', zipped('SKILL.md', SKILL.replace('查天气', '另一个技能')))])
                card, = [c for c in app.state()['addon_install_cards'] if c['original'] == extra]

                with patch.object(chat, '_space_thread', side_effect=lambda task, **_options: task()), \
                        patch('memorynet.chat_continuity.for_round', return_value=claude), \
                        patch.object(claude, 'send', return_value='收到'):
                    for text, lane in [('你装', '第三栏'), ('你装', '素材'), ('“你装”是什么意思', '素材'),
                                       ('先别装', '素材'), ('你装？', '素材')]:
                        self.assertTrue(app.act('send', {'text': text, 'lane': lane, 'talking_to': 'claude'})['ok'])
                    self.assertEqual(len(app.state()['addon_install_cards']), 3)
                    self.assertNotIn('weather', chat.mcp_servers_for(False, 'claude'))
                    app.act('addon_install_answer', {'id': card['id'], 'approve': False})

                    def after_install(prompt, *_args, **_options):
                        self.assertIn('用户已在聊天里确认', str(prompt))
                        self.assertIn('weather', mcp_list.for_request(claude))
                        self.assertTrue(all(chat.work_skills.find(name, chat.space_id) for name in names))
                        return '已经可以用了。'

                    with patch.object(claude, 'send', side_effect=after_install) as reply:
                        self.assertTrue(app.act('send', {'text': '你装', 'lane': '素材', 'talking_to': 'claude'})['ok'])
                        reply.assert_called_once()
                    app.act('send', {'text': '你装', 'lane': '素材', 'talking_to': 'claude'})

                self.assertFalse([data for kind, data in events if kind == 'failed'])
                self.assertEqual([c['original'] for c in app.state()['addon_install_cards']], [wrong_lane])
                self.assertIsNone(chat.work_skills.find('其他技能', chat.space_id))
                approved = [d for k, d in events if k == 'addon_install_done' and d['approved']]
                self.assertEqual([d['lane'] for d in approved], ['素材'])
                [notice] = [n for n in chat.notices(lane='素材') if '用户已在聊天里确认' in n['text']]
                self.assertGreater(notice['after'], original)
                self.assertEqual(chat.net.care_original_text(notice['after']), '你装')
            finally:
                chat.close()


    def test_maximum_power_installs_and_reports_once_in_the_attachment_lane(self):
        with tempfile.TemporaryDirectory() as folder:
            members = {key: CLIConnector(key) for key in ('claude', 'codex')}
            chat = GroupChat(spaces=Spaces(Path(folder)), members=members, models=FakeModels())
            try:
                app = WebApp(chat)
                events = []
                app.hub.put = lambda kind, data: events.append((kind, data))
                chat.set_power('claude', False)
                chat.set_power('codex', True)
                plugin = dict(id='weather', type='mcp', name='Weather', command=sys.executable, args=[], when='always')
                lane = '素材'
                original = chat.net.record('ai', '附件', member='claude', lane=lane)
                chat._keep_files(original, [('工具.zip', zipped('plugin.json', json.dumps(plugin))),
                                           ('技能.zip', zipped('SKILL.md', SKILL))])
                user = chat.net.record('user', '接着做', lane=lane)

                def install(member, where=lane, project_readonly=False, readonly=False, message=original):
                    entry = {'since': user, 'lane': where, 'project_readonly': project_readonly}
                    with chat._task_scope({member: entry}):
                        tools = MemoryTools(chat, member, {'readonly_round': readonly})
                        return tools.run('request_addon_install', {'original': message})

                self.assertIn('当前附栏', install('codex', where=''))
                self.assertIn('安装确认卡', install('claude'))
                self.assertEqual(len(app.state()['addon_install_cards']), 1)
                self.assertIn('安装确认卡', install('codex', project_readonly=True))
                self.assertIn('安装确认卡', install('codex', readonly=True))
                self.assertEqual(chat.mcp_servers_for(False, 'codex'), {})
                self.assertIsNone(chat.work_skills.find('查天气', chat.space_id))

                self.assertIn('已安装并启用', install('codex'))
                self.assertEqual(app.state()['addon_install_cards'], [])
                self.assertIn('weather', chat.mcp_servers_for(False, 'claude'))
                self.assertIsNotNone(chat.work_skills.find('查天气', chat.space_id))
                self.assertIn('安装已完成', install('codex'))
                self.assertIn('安装已完成', install('claude'))
                self.assertEqual(sum(kind == 'addon_install_done' for kind, _ in events), 1)
                [notice] = [data for kind, data in events if kind == 'notice' and '已安装并启用' in data['text']]
                self.assertEqual(notice['lane'], lane)
                self.assertIn('Weather、查天气', notice['text'])
                self.assertEqual(chat.notices(lane='')[0:1], [])
                self.assertEqual(chat.notices(lane=lane)[-1]['text'], notice['text'])

                new_original = chat.net.record('ai', '另一批', member='codex', lane=lane)
                chat._keep_files(new_original, [('单个技能.zip', zipped('SKILL.md', SKILL.replace('查天气', '查日程')))])
                user = chat.net.record('user', '接着做另一批', lane=lane)
                self.assertIn('已安装并启用：查日程', install('codex', message=new_original))
                self.assertEqual(app.state()['addon_install_cards'], [])
                self.assertEqual(sum(kind == 'addon_install_card' for kind, _ in events), 1)
            finally:
                chat.close()


class InboxPageTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix='web-plugins-')
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name) / 'work'
        self.root.mkdir()
        self.chat = SimpleNamespace(plugins=Plugins(self.root / 'plugins'))
        self.chat.work_skills = Skills(self.root / 'skills', extra=self.chat.plugins.skill_files)
        self.app = SimpleNamespace(chat=self.chat)
        self.inbox = self.root / plugin_import.INBOX

    def put(self, name, text):
        path = self.inbox / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def mine(self):
        return [s for s in Skills(self.root / 'skills').all() if not s['builtin']]

    def test_a_skill_in_the_inbox_waits_on_a_card_then_is_installed_unticked_and_leaves_the_inbox(self):
        self.put('天气/SKILL.md', SKILL)
        self.put('天气/scripts/run.py', 'print(1)')
        r = web_plugins.act(self.app, 'plugin_inbox', {})
        self.assertEqual(r['installed'], [])
        self.assertEqual(self.mine(), [])  # nothing is installed before the user says yes (11-17)
        [card] = r['cards']
        self.assertTrue(card['ready'])
        [look] = card['look']
        self.assertEqual((look['tag'], look['name'], look['does']), ('技能', '查天气', '教成员查天气'))
        self.assertIn('里面带了脚本，Leswi 不会运行，成员只能看。', look['power'])
        self.assertTrue(look['risk'][0].startswith('不在推荐清单里'))
        self.assertEqual(web_plugins.act(self.app, 'plugin_inbox', {})['cards'], [card])  # the same card, not a new one
        r = web_plugins.act(self.app, 'plugin_install', {'id': card['id']})
        self.assertEqual(r['cards'], [])
        self.assertEqual([s['name'] for s in r['installed'][0]['skills']], ['查天气'])
        self.assertEqual([(s['state'], s['spaces']) for s in self.mine()], [('off', [])])
        self.assertFalse((self.inbox / '天气').exists())
        again = web_plugins.act(self.app, 'plugin_inbox', {})  # nothing new: nothing installed twice
        self.assertEqual((again['cards'], again['installed']), ([], []))
        self.assertEqual(len(self.mine()), 1)
        with self.assertRaises(ValueError):
            web_plugins.act(self.app, 'plugin_install', {'id': '../plugins'})

    def test_a_tool_plugin_card_says_it_runs_what_it_touches_and_no_is_no(self):
        self.put('查/plugin.json', '{"type": "mcp", "name": "查东西", "description": "帮成员查资料", "command": "python", '
                                   '"args": ["s.py"], "touches": ["网页"]}')
        [card] = web_plugins.act(self.app, 'plugin_inbox', {})['cards']
        [look] = card['look']
        self.assertEqual((look['tag'], look['does']), ('工具插件', '帮成员查资料'))
        self.assertEqual(look['power'], ['会在你的电脑上运行。', '会碰：网页', '要不要联网：它没说，按会联网对待'])
        self.assertIn('没说要不要联网。', look['risk'])
        left = web_plugins.act(self.app, 'plugin_inbox_drop', {'id': card['id']})  # 不要了
        self.assertEqual(left['cards'], [])
        self.assertEqual(Plugins(self.root / 'plugins').all(), [p for p in Plugins(self.root / 'plugins').all() if p['builtin']])
        self.assertFalse((self.inbox / '查').exists())

    def test_install_and_enable_is_available_in_current_and_future_work_spaces(self):
        self.put('天气/SKILL.md', SKILL)
        self.put('查/plugin.json', '{"id":"sample","type":"mcp","name":"查东西","command":"python","when":"always"}')
        self.assertNotIn('sample', self.chat.plugins.mcp_servers('原有空间'))
        self.assertIsNone(self.chat.work_skills.find('查天气', '原有空间'))
        cards = web_plugins.act(self.app, 'plugin_inbox', {})['cards']
        self.assertEqual(len(cards), 2)
        for card in cards:
            self.assertTrue(card['ready'])
            result = web_plugins.act(self.app, 'plugin_install', {'id': card['id'], 'enable': True})
            self.assertTrue(result['installed'][0]['all_spaces'])
        book = self.chat.work_skills
        [skill] = self.mine()
        [plugin] = [p for p in self.chat.plugins.all() if p['type'] == 'mcp' and not p['builtin']]
        self.assertEqual((skill['state'], skill['spaces']), ('on', None))
        self.assertEqual((plugin['state'], plugin['spaces']), ('on', None))
        for space in ('原有空间', '以后新建的空间'):
            self.assertEqual(book.find('查天气', space)['id'], skill['id'])
            self.assertIn(plugin['id'], self.chat.plugins.mcp_servers(space))
        book.set_spaces(skill['id'], ['原有空间'])
        self.chat.plugins.set_spaces(plugin['id'], ['原有空间'])
        self.assertIsNone(book.find('查天气', '以后新建的空间'))
        self.assertNotIn(plugin['id'], self.chat.plugins.mcp_servers('以后新建的空间'))

    def test_unchecking_enable_on_the_install_card_leaves_the_skill_off(self):
        self.put('天气/SKILL.md', SKILL)
        [card] = web_plugins.act(self.app, 'plugin_inbox', {})['cards']
        response = web_plugins.act(self.app, 'plugin_install', {'id': card['id'], 'enable': False})
        self.assertTrue(response['installed'][0]['all_spaces'])
        [skill] = self.mine()
        self.assertEqual((skill['state'], skill['spaces']), ('off', None))
        self.assertIsNone(self.chat.work_skills.find('查天气', '新空间'))

    def test_add_web_service_enables_it_for_all_spaces_when_requested(self):
        with patch.object(web_plugins, 'try_web', return_value={'tools': [{'name': 'lookup'}]}):
            response = web_plugins.act(self.app, 'plugin_web_add', {'name': 'Lookup', 'url': 'https://example.com/mcp',
                                                                   'all_spaces': True, 'costs': False})
        [installed] = response['installed']
        self.assertTrue(installed['all_spaces'])
        pid = installed['plugins'][0]['id']
        self.assertIn(pid, self.chat.plugins.mcp_servers('future'))
        self.chat.plugins.set_state(pid, False)
        self.assertNotIn(pid, self.chat.plugins.mcp_servers('future'))

    def test_asking_a_member_about_a_grey_row_hands_over_its_files_and_readme_and_installs_nothing(self):
        self.put('怪包/README.md', '这是一个要先装 ffmpeg 的工具')
        self.put('怪包/src/main.py', 'print(1)')
        [card] = web_plugins.act(self.app, 'plugin_inbox', {})['cards']
        r = web_plugins.act(self.app, 'plugin_ask', {'id': card['id']})
        self.assertEqual(r['file'], '怪包-包里有什么.md')
        self.assertIn(plugin_import.SAY['nothing_known'], r['text'])
        self.assertIn('怪包/src/main.py', r['text'])  # listed
        self.assertIn('这是一个要先装 ffmpeg 的工具', r['text'])  # the readme's words
        self.assertNotIn('print(1)', r['text'])  # code is only listed, not copied
        self.assertIn('怪包', r['ask'])
        self.assertEqual(web_plugins.act(self.app, 'plugin_inbox', {})['cards'], [card])  # still there, nothing installed
        with self.assertRaises(ValueError):
            web_plugins.act(self.app, 'plugin_ask', {'id': '../plugins'})

    def test_a_big_package_brief_still_fits_what_members_are_shown_in_full(self):
        from memorynet import attachments
        self.put('大包/README.md', '这个包要先装 Node.js。' + '说明' * 3000)
        for n in range(200):
            self.put(f'大包/src/deep/part_{n:03}.js', 'x')
        [card] = web_plugins.act(self.app, 'plugin_inbox', {})['cards']
        r = web_plugins.act(self.app, 'plugin_ask', {'id': card['id']})
        self.assertLessEqual(len(r['text']), attachments.INLINE_TEXT - 100)  # room left for a short note beside it
        self.assertIn('这个包要先装 Node.js。', r['text'])
        self.assertIn('大包/README.md', r['text'])  # the top of the tree is listed first
        self.assertIn('共 201 个，只列前', r['text'])
        item = attachments.from_bytes(r['file'], r['text'].encode('utf-8'))
        self.assertEqual(item.text, r['text'])  # inlined, not "0 字"

    def test_a_readme_cut_at_its_own_cap_says_so_even_with_room_left(self):
        self.put('长包/README.md', '开头。' + '字' * 10000)
        self.put('长包/LICENSE', 'MIT')
        [card] = web_plugins.act(self.app, 'plugin_inbox', {})['cards']
        r = web_plugins.act(self.app, 'plugin_ask', {'id': card['id']})
        readme = r['text'].split('## 长包/README.md')[1].split('```')[1]
        self.assertIn('开头。', readme)
        self.assertTrue(readme.rstrip().endswith('……（后面省略）'))
        self.assertEqual(r['text'].split('## 长包/LICENSE')[1].split('```')[1].strip(), 'MIT')  # short: whole, no mark

    def test_a_pasted_address_brief_names_the_address_not_the_download(self):
        stage, result = plugin_import._new(self.root)
        (stage / 'payload' / 'package-0.zip.unpacked' / 'tool').mkdir(parents=True)
        (stage / 'payload' / 'package-0.zip.unpacked' / 'tool' / 'README.md').write_text('要先装 Node.js', encoding='utf-8')
        result.update(reason='nothing_known', _url='https://github.com/someone/tool')
        plugin_import._save(stage, result)
        r = web_plugins.brief(self.chat, stage.name)
        self.assertEqual(r['file'], 'someone-tool-包里有什么.md')
        self.assertIn('贴的网址是：https://github.com/someone/tool', r['text'])
        self.assertIn('- tool/README.md', r['text'])
        self.assertNotIn('unpacked', r['text'])

    def test_what_cannot_be_installed_stays_grey_with_the_reason_until_deleted(self):
        self.put('笔记.txt', '不是插件')
        cards = web_plugins.act(self.app, 'plugin_inbox', {})['cards']
        self.assertEqual([(c['name'], c['reason'], c['inbox']) for c in cards], [('笔记.txt', 'nothing_known', True)])
        self.assertEqual(cards[0]['say'], plugin_import.SAY['nothing_known'])
        self.assertEqual(web_plugins.act(self.app, 'plugin_inbox', {})['cards'], cards)  # the same card, not a new one
        self.assertEqual(len(list((self.inbox / '.staged').iterdir())), 1)
        left = web_plugins.act(self.app, 'plugin_inbox_drop', {'id': cards[0]['id']})
        self.assertEqual(left['cards'], [])
        self.assertFalse((self.inbox / '笔记.txt').exists())
        with self.assertRaises(ValueError):
            web_plugins.act(self.app, 'plugin_inbox_drop', {'id': '../plugins'})

    def test_a_dropped_folder_arrives_file_by_file_then_goes_the_inbox_way(self):
        handler = SimpleNamespace(_send=lambda code, body: None)
        url = SimpleNamespace(path='/api/plugins/upload')
        for path, text in (('天气/SKILL.md', SKILL), ('天气/references/城市.md', '北京')):
            self.assertTrue(web_plugins.post(handler, self.app, url, {'batch': [BATCH], 'path': [path]}, text.encode('utf-8')))
        self.assertFalse(web_plugins.post(handler, self.app, SimpleNamespace(path='/api/upload'), {}, b''))
        r = web_plugins.act(self.app, 'plugin_upload_done', {'batch': BATCH})
        self.assertEqual((r['installed'], [c['ready'] for c in r['cards']]), ([], [True]))
        r = web_plugins.act(self.app, 'plugin_install', {'id': r['cards'][0]['id']})
        self.assertEqual((len(r['installed']), r['cards']), (1, []))
        folder = Path(self.mine()[0]['folder'])
        self.assertEqual((folder / 'references' / '城市.md').read_text(encoding='utf-8'), '北京')
        self.assertEqual(list((self.inbox / '.staged').glob('upload-*')), [])

    def test_a_drop_keeps_a_same_named_inbox_file_and_is_refused_when_it_escapes_or_is_too_big(self):
        self.put('笔记.txt', '原来的')
        web_plugins.upload(self.chat, BATCH, '笔记.txt', '新的'.encode('utf-8'))
        cards = web_plugins.upload_done(self.chat, BATCH)['cards']
        self.assertEqual(sorted(c['name'] for c in cards), ['笔记.txt', '笔记（2）.txt'])
        self.assertEqual((self.inbox / '笔记.txt').read_text(encoding='utf-8'), '原来的')
        for bad in ('../外面.txt', 'C:/外面.txt', ''):
            with self.assertRaises(ValueError):
                web_plugins.upload(self.chat, BATCH, bad, b'x')
        with self.assertRaises(ValueError):
            web_plugins.upload(self.chat, '../x', 'a.txt', b'x')
        with patch.object(plugin_import, 'MAX_FILES', 1), self.assertRaises(ValueError) as caught:
            web_plugins.upload(self.chat, BATCH, 'a.txt', b'x')
            web_plugins.upload(self.chat, BATCH, 'b.txt', b'x')
        self.assertEqual(str(caught.exception), plugin_import.SAY['too_big'])
        web_plugins.upload_done(self.chat, BATCH, keep=False)  # a failed drop leaves nothing behind
        self.assertFalse((self.inbox / 'a.txt').exists())
        self.assertEqual(list((self.inbox / '.staged').glob('upload-*')), [])

    def test_a_pasted_address_that_is_not_a_package_is_said_and_not_kept(self):
        r = web_plugins.act(self.app, 'plugin_fetch', {'url': 'ftp://example.com/x'})
        self.assertEqual((r['installed'], r['say']), ([], plugin_import.SAY['not_a_package_url']))
        self.assertEqual(list((self.inbox / '.staged').iterdir()), [])

    def test_a_known_services_page_opens_the_web_form_filled_in(self):  # the PixelLab account page, 11-19
        with patch.object(plugin_import, 'fetch', side_effect=AssertionError('nothing is downloaded')):
            r = web_plugins.act(self.app, 'plugin_fetch', {'url': 'https://www.pixellab.ai/account'})
        self.assertEqual((r['say'], r['web']['name'], r['web']['url']), ('', 'PixelLab', 'https://api.pixellab.ai/mcp'))
        self.assertEqual(r['web']['key_page'], 'https://www.pixellab.ai/account')  # the form links to where the key is

    def test_the_web_form_offers_the_known_services(self):  # a new user cannot know an MCP address (11-19)
        services = web_plugins.act(self.app, 'plugin_web_known', {})['services']
        pixellab = next(s for s in services if s['name'] == 'PixelLab')
        self.assertEqual((pixellab['url'], pixellab['key_page']), ('https://api.pixellab.ai/mcp', 'https://www.pixellab.ai/account'))
        self.assertTrue(pixellab['does'])

    def test_the_list_tells_web_services_and_paid_ones_apart(self):  # listed apart on the page, paid ones tagged (11-19)
        self.chat.plugins.add_web('PixelLab', 'https://api.pixellab.ai/mcp', costs=True)
        self.chat.plugins.add_web('Free', 'https://free.example.com/mcp', costs=False)
        rows = {p['name']: p for p in web_plugins.listing(self.chat)}
        self.assertEqual((rows['PixelLab']['url'], rows['PixelLab']['paid']), ('https://api.pixellab.ai/mcp', True))
        self.assertEqual((rows['Free']['url'], rows['Free']['paid']), ('https://free.example.com/mcp', False))

    def test_a_web_page_that_is_not_a_package_opens_the_empty_web_form(self):
        refused = {'reason': 'not_a_package_url', 'say': plugin_import.SAY['not_a_package_url'], 'staged': ''}
        with patch.object(plugin_import, 'fetch', return_value=refused), patch.object(plugin_import, 'discard'):
            r = web_plugins.act(self.app, 'plugin_fetch', {'url': 'https://example.com/account'})
            self.assertEqual((r['say'], r['web']), ('', {'name': '', 'url': ''}))
            r = web_plugins.act(self.app, 'plugin_fetch', {'url': 'https://github.com/someone'})
            self.assertNotIn('web', r)  # a GitHub address that is not a repository is still said as it is

    def test_no_folder_is_opened_from_the_page(self):  # the drop box and its pickers took their place (11-17)
        self.assertIsNone(web_plugins.act(self.app, 'plugin_folder', {}))
        self.assertIsNone(web_plugins.act(self.app, 'plugin_inbox_open', {}))


if __name__ == '__main__':
    unittest.main()
