"""Cross-net reads through real tools; all records and scripted rounds are temporary, not live acceptance."""
from contextlib import nullcontext
from unittest.mock import patch

from memorynet import attachments, chapters, fetch, homecall, homenet, memory_tools, web
from tests.test_home_one_call import Base
from tests.test_home_do_and_wait import tool


class CrossMemoryTests(Base):
    def setUp(self):
        super().setUp()
        self.work = self.chat.net
        self.mine = self.home.net('claude')
        self.other = self.home.net('gpt')
        self.work_id = self.seed(self.work, '工作存档先备份，免得丢三天进度。')
        self.home_id = self.seed(self.mine, '家里桂花树下看到第三页。')
        self.other_id = self.seed(self.other, '别人家网专属的银杏暗号。')

    def seed(self, net, text):
        oid = net.record('user', text)
        chapters.index_originals(net)
        with net.lock:
            net.db.execute("INSERT INTO chapters(id,first_round,last_round,title,created,updated) VALUES(1,?,?,?,'2026-11-14','2026-11-14')", (oid, oid, text))
            net.db.execute('INSERT INTO chapter_rounds(chapter,round) VALUES(1,?)', (oid,))
            net.db.execute('INSERT INTO chapter_index(rowid,words) VALUES(1,?)', (chapters.index_text(text),))
        return oid

    def test_work_can_search_open_and_read_own_home_without_changing_either_net(self):
        tools = memory_tools.MemoryTools(self.chat, 'claude')
        before = [n.db.total_changes for n in (self.work, self.mine, self.other)]
        self.assertIn('桂花树', tools.run('memory_search', {'query': '桂花树', 'scope': 'home'}))
        self.assertIn('桂花树', tools.run('memory_open', {'chapter': '1', 'scope': 'home'}))
        self.assertIn('桂花树', tools.run('memory_originals', {'ids': [self.home_id], 'scope': 'home'}))
        self.assertEqual(before, [n.db.total_changes for n in (self.work, self.mine, self.other)])
        self.assertIn('没有找到', tools.run('memory_search', {'query': '桂花树'}))

    def test_attachment_names_follow_the_selected_net_even_when_original_ids_collide(self):
        self.assertEqual(self.work_id, self.home_id)
        self.chat._keep_files(self.work_id, [('工作笔记.md', b'work')])
        self.chat._keep_files(self.home_id, [('家园笔记.md', b'home')], net=self.mine)
        key = f'附件{self.work_id}-1'
        for name, args in [('memory_open', {'chapter': '1'}), ('memory_originals', {'ids': [self.work_id]})]:
            with self.subTest(tool=name):
                tools = memory_tools.MemoryTools(self.chat, 'claude')
                work = tools.run(name, args)
                self.assertIn(f'{key} 工作笔记.md', work)
                self.assertIn(attachments.FILE_HOW, work)
                self.assertNotIn('家园笔记.md', work)
                home = tools.run(name, dict(args, scope='home'))
                self.assertIn('家园笔记.md', home)
                self.assertNotIn('工作笔记.md', home)
                self.assertNotIn(key, home)
                self.assertNotIn(attachments.FILE_HOW, home)

    def test_work_prepares_own_home_after_restart_without_opening_a_window(self):
        data = self.folder / 'restarted'
        previous = homenet.Home(data / 'home')
        try:
            oid = self.seed(previous.net('claude'), '重启前在树下读完一页。')
            self.seed(previous.net('gpt'), '别人家的紫藤暗号。')
        finally:
            previous.close()
        self.chat.home_backend = None
        with patch.object(web, 'data_dir', return_value=data), \
                patch.object(web, 'yard_root', return_value=web.STATIC):
            app = web.WebApp(self.chat)
        self.enterContext(patch.object(app, 'home_data_dir', return_value=data))
        self.addCleanup(lambda: app._homenet.close() if app._homenet is not None else None)
        tools = memory_tools.MemoryTools(self.chat, 'claude')
        with patch.object(app, 'launch') as launch, patch.object(self.chat, 'home_wake') as wake:
            self.assertIsNone(app._homenet)
            self.assertIn('没有找到', tools.run('memory_search', {'query': '树下'}))
            self.assertIsNone(app._homenet)
            tools = memory_tools.MemoryTools(self.chat, 'claude')
            for name, args in [('memory_search', {'query': '树下'}), ('memory_open', {'chapter': '1'}),
                               ('memory_originals', {'ids': [oid]})]:
                with self.subTest(tool=name):
                    self.assertIn('重启前在树下', tools.run(name, dict(args, scope='home')))
            backend = self.chat.home_backend
            self.assertIsNotNone(backend)
            self.assertIs(backend, app._homenet)
            self.assertFalse(backend.is_open())
            self.assertIn('没有找到', tools.run('memory_search', {'query': '紫藤暗号', 'scope': 'home'}))
            self.assertIs(self.chat.home_backend, backend)
            launch.assert_not_called()
            wake.assert_not_called()

    def test_home_can_read_work_and_own_home_without_moving_records_or_replacing_wait(self):
        wait = homecall.HomeRound(self.home, 'claude', self.chat.home_actions)
        wait.run('home_wait', {'minutes': 30, 'intent': '等书送到', 'then': '接着读'})
        before = self.home.suspension('claude')
        self.member.answers.extend([
            tool('memory_search', query='存档', scope='work'),
            tool('memory_open', chapter='1', scope='work'),
            tool('home_say', text='我先看工作里的事。'),
            tool('memory_originals', ids=[self.work_id], scope='work'),
            tool('memory_originals', ids=[self.home_id]),
            tool('home_say', text='我记起来了。', to='user')])
        changes = self.work.db.total_changes
        clocks = []
        with patch.object(self.home, 'note_timing', clocks.append):
            self.chat._home_round('claude', '有人问起旧事')
            self.chat._home_round('claude', '又问起家里的事')
        self.assertEqual(len(self.member.prompts), 6)
        self.assertIn('先备份', self.member.prompts[1])
        self.assertIn('先备份', self.member.prompts[2])
        self.assertIn('先备份', self.member.prompts[4])
        self.assertIn('桂花树', self.member.prompts[5])
        self.assertEqual(before, self.home.suspension('claude'))
        self.assertEqual(changes, self.work.db.total_changes)
        self.assertEqual(clocks[0]['rejected'], [])
        self.assertEqual(clocks[1]['rejected'], [])
        self.assertFalse(any('先备份' in text for text in self.originals()))

    def test_other_home_cannot_be_selected_by_search_open_or_original_number(self):
        self.chat.fetch_rounds = 30
        tools = memory_tools.MemoryTools(self.chat, 'claude')
        requests = [('memory_search', {'query': '银杏暗号'}),
                    ('memory_open', {'chapter': '1'}),
                    ('memory_originals', {'ids': [self.other_id]})]
        for name, args in requests:
            with self.subTest(tool=name):
                self.assertNotIn('别人家网专属', tools.run(name, dict(args, scope='home')))
                claimed = tools.run(name, dict(args, scope='home', member='gpt'))
                self.assertNotIn('别人家网专属', claimed)
                if name != 'memory_search':
                    self.assertIn('桂花树', claimed)
                for attack in ({'scope': 'gpt'}, {'path': '../gpt'}, {'owner': 'gpt'}):
                    result = tools.run(name, dict(args, scope='home') | attack)
                    self.assertTrue(result.startswith('错误'), result)
                    self.assertNotIn('银杏暗号', result)

    def test_private_work_thoughts_and_hidden_rounds_stay_hidden_in_all_three_reads(self):
        self.chat.fetch_rounds = 8
        oid = self.work.record('ai', '不属于我的秘密指令', member='gpt', session=chapters.PRIVATE)
        self.chat._keep_files(oid, [('私下附件.md', b'private')])
        self.chat._keep_files(self.work_id, [('隐藏附件.md', b'hidden')])
        chapters.index_originals(self.work)
        with self.work.lock:
            self.work.db.execute('UPDATE chapters SET last_round=? WHERE id=1', (oid,))
        tools = memory_tools.MemoryTools(self.chat, 'claude', home=True)
        self.assertIn('没有找到', tools.run('memory_search', {'query': '秘密指令', 'scope': 'work'}))
        opened = tools.run('memory_open', {'chapter': '1', 'scope': 'work'})
        self.assertNotIn('秘密指令', opened)
        self.assertNotIn('私下附件.md', opened)
        tools = memory_tools.MemoryTools(self.chat, 'claude', home=True)
        original = tools.run('memory_originals', {'ids': [oid], 'scope': 'work'})
        self.assertIn('不在你能看的', original)
        self.assertNotIn('私下附件.md', original)
        with self.work.lock:
            self.work.db.execute('INSERT INTO hidden_rounds(round) VALUES(?)', (self.work_id,))
        tools = memory_tools.MemoryTools(self.chat, 'claude', home=True)
        self.assertNotIn('先备份', tools.run('memory_search', {'query': '存档', 'scope': 'work'}))
        opened = tools.run('memory_open', {'chapter': '1', 'scope': 'work'})
        self.assertNotIn('先备份', opened)
        self.assertNotIn('隐藏附件.md', opened)
        tools = memory_tools.MemoryTools(self.chat, 'claude', home=True)
        original = tools.run('memory_originals', {'ids': [self.work_id], 'scope': 'work'})
        self.assertIn('不在你能看的', original)
        self.assertNotIn('隐藏附件.md', original)

    def test_source_read_budget_is_round_local_and_never_resets_the_source_turn(self):
        self.mine.set_setting('fetch_originals', 1)
        before = (self.mine.turn, dict(self.mine.reads), self.mine.db.total_changes)
        first = memory_tools.MemoryTools(self.chat, 'claude')
        self.assertIn('桂花树', first.run('memory_originals', {'ids': [self.home_id], 'scope': 'home'}))
        self.assertIn('额度已用完', first.run('memory_originals', {'ids': [self.home_id], 'scope': 'home'}))
        second = memory_tools.MemoryTools(self.chat, 'claude')
        self.assertIn('桂花树', second.run('memory_originals', {'ids': [self.home_id], 'scope': 'home'}))
        self.assertEqual(before, (self.mine.turn, dict(self.mine.reads), self.mine.db.total_changes))

    def test_read_only_originals_still_check_hashes(self):
        with self.mine.lock:
            self.mine.db.execute("UPDATE originals SET hash='damaged' WHERE id=?", (self.home_id,))
        tools = memory_tools.MemoryTools(self.chat, 'claude')
        self.assertIn('无法核对', tools.run('memory_originals', {'ids': [self.home_id], 'scope': 'home'}))

    def test_native_home_session_is_read_only_and_expires_on_close_and_after_round(self):
        self.member.native_memory = True
        sessions = []
        def send(prompt, cancelled=None, tool_session=None):
            sessions.append(tool_session)
            self.assertEqual({t['name'] for t in tool_session.tools}, set(memory_tools.LOOKUPS))
            self.assertIn('先备份', tool_session.run('memory_search', {'query': '存档', 'scope': 'work'}))
            self.home.close_page(self.page, destroyed=True)
            self.assertIn('失效', tool_session.run('memory_open', {'chapter': '1', 'scope': 'work'}))
            return ''
        with patch.object(self.member, 'send', send):
            self.chat._home_round('claude', '查查旧事')
        self.assertIn('已经结束', sessions[0].run('memory_originals', {'ids': [self.work_id]}))
        self.assertTrue(memory_tools.MemoryTools(self.chat, 'claude', home=True).run(
            'write_delivery_file', {'name': 'no.txt', 'content': 'no'}).startswith('错误'))

    def test_cli_home_text_calls_use_two_lookups_independently_of_work_budgets(self):
        self.member.native_memory = self.member.memory_per_call = True
        self.chat.fetch_rounds = 0
        self.work.set_setting('fetch_cli_calls', 12)
        self.member.answers.extend([tool('memory_search', query='存档', scope='work')] * 3
                                   + [tool('home_say', text='翻到了')])
        original_send = self.member.send
        def send(prompt, cancelled=None, tool_session=None):
            return original_send(prompt, cancelled)
        with patch.object(self.member, 'send', send), \
                patch('memorynet.memory_cli.available', return_value=True), \
                patch('memorynet.memory_cli.plugin', return_value=nullcontext({})):
            self.chat._home_round('claude', '查查旧事')
        self.assertEqual(len(self.member.prompts), 4)
        self.assertIn('先备份', self.member.prompts[2])
        self.assertIn('次数用完', self.member.prompts[3])
        self.assertIn('每轮最多 2 次', self.member.prompts[0])
        self.assertEqual(self.said(), ['翻到了'])

    def test_lookup_quota_errors_keep_exact_rejected_arguments_but_success_is_not_a_rejection(self):
        self.chat.fetch_rounds = 1
        self.member.answers.extend([tool('memory_search', query='存档', scope='work')] * 2 + [
                                    tool('memory_search', query='桂花树'), tool('home_say', text='先停在这里')])
        clocks = []
        with patch.object(self.home, 'note_timing', clocks.append):
            self.chat._home_round('claude', '回忆一下')
        self.assertEqual(len(clocks[0]['rejected']), 1)
        self.assertEqual(len(clocks[0]['refusals']), 1)
        self.assertEqual(clocks[0]['rejected'][0]['arguments'], {'query': '桂花树'})
        self.assertIn('次数用完', clocks[0]['rejected'][0]['result'])
        self.assertEqual(clocks[0]['instruction_chars'], len(homecall.instruction()))

    def test_native_home_batches_and_text_share_two_calls_even_with_zero_work_budget(self):
        self.chat.fetch_rounds = 0
        tools = memory_tools.MemoryTools(self.chat, 'claude', home=True)
        tools.begin_reply()
        self.assertIn('先备份', tools.run('memory_search', {'query': '存档', 'scope': 'work'}))
        self.assertIn('桂花树', tools.run('memory_open', {'chapter': '1'}))
        self.assertIn('次数用完', tools.run('memory_originals', {'ids': [self.home_id]}))
        tools.begin_reply()
        self.assertIn('次数用完', tools.run('memory_search', {'query': '桂花树'}))
        self.assertEqual(tools.number, 2)

    def test_home_stops_at_five_model_calls_without_changing_a_pending_wait(self):
        self.chat.fetch_rounds = 100
        homecall.HomeRound(self.home, 'claude', self.chat.home_actions).run(
            'home_wait', {'minutes': 30, 'intent': '等书', 'then': '读书'})
        before, brakes = self.home.suspension('claude'), []
        self.home.on_brake = brakes.append
        self.member.answers.extend([tool('memory_search', query='存档', scope='work')] * 6)
        self.chat._home_round('claude', '查旧事')
        self.assertEqual(len(self.member.prompts), 5)
        self.assertEqual(len(brakes), 1)
        self.assertEqual(before, self.home.suspension('claude'))
        self.assertEqual(self.commands(), [])

    def test_legacy_work_fetch_selects_only_own_home_and_refuses_invalid_scope(self):
        request, problems = fetch.parse('<取记忆>{"范围":"home","搜索":["桂花树"]}</取记忆>')
        self.assertIn('桂花树', self.chat.fulfil('claude', request, problems, 1))
        request, problems = fetch.parse('<取记忆>{"范围":"gpt","原话":[1]}</取记忆>')
        self.assertTrue(self.chat.fulfil('claude', request, problems, 1).startswith('错误'))
