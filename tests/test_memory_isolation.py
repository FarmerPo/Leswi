from contextlib import closing
import json
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from memorynet import backup, chapters, claude_memory, companion_user_profile, homenet, own, portable, web_memory
from memorynet.net import MemoryNet
from memorynet.connectors import CLIConnector


class ScopedMemoryTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix='leswi-test-memory-scope-'))
        self.root = pathlib.Path(folder)

    def net(self, space, *, life=False):
        net = MemoryNet(self.root / space)
        self.addCleanup(net.close)
        return own.bind(net, self.root, life, space)

    def test_work_titles_replace_and_export_in_only_one_space(self):
        a, b = self.net('work-a'), self.net('work-b')
        chapters.add_note(a, 'm', 'same', 'apple A')
        chapters.add_note(b, 'm', 'same', 'apple B')
        chapters.add_note(a, 'm', 'same', 'apple A revised')
        own.save_identity(a, 'm', 'identity A', None)
        self.assertEqual(own.identity_snapshot(b, 'm'), ('', None))
        self.assertEqual(own.search_notes(a, 'm', 'apple'), ['我记下的 · same：apple A revised'])
        self.assertEqual(own.search_notes(b, 'm', 'apple'), ['我记下的 · same：apple B'])
        with closing(sqlite3.connect(':memory:')) as exported:
            exported.deserialize(own.into_snapshot(a, a.snapshot()))
            self.assertEqual(exported.execute('SELECT body FROM self_notes').fetchall(), [('apple A revised',)])
            self.assertEqual(exported.execute('SELECT text FROM identity_pages').fetchall(), [('identity A',)])
        chapters.add_note(a, 'm', 'same', '')
        self.assertFalse(own.search_notes(a, 'm', 'apple'))
        self.assertTrue(own.search_notes(b, 'm', 'apple'))

    def test_shared_work_identity_seeds_existing_nets_only_once(self):
        store = own.store(self.root, False)
        with store.lock:
            store.db.execute("INSERT INTO identity_pages VALUES('m','LEGACY SEED','2026')")
        a = MemoryNet(self.root / 'dev')
        b = MemoryNet(self.root / 'game')
        future = MemoryNet(self.root / 'new')
        for net in (a, b, future):
            self.addCleanup(net.close)
        own.bind(a, self.root, False, 'dev', existing_work=('dev', 'game'))
        own.bind(b, self.root, False, 'game', existing_work=('dev', 'game'))
        own.bind(future, self.root, False, 'new', existing_work=('dev', 'game', 'new'))
        self.assertEqual(chapters.identity(a, 'm'), 'LEGACY SEED')
        self.assertEqual(chapters.identity(b, 'm'), 'LEGACY SEED')
        own.save_identity(a, 'm', 'dev only', None)
        self.assertEqual(chapters.identity(b, 'm'), 'LEGACY SEED')
        self.assertEqual(chapters.identity(future, 'm'), '')

    def test_legacy_source_receipt_and_a_misleading_copy(self):
        work_a = MemoryNet(self.root / 'work-a')
        self.addCleanup(work_a.close)
        note = '<记忆>[{"种类":"自己","标题":"真实","内容":"verified content"}]</记忆>'
        equivalent_number = work_a.record('ai', note, member='m')
        store = own.store(self.root, False)
        with store.lock:
            for title, body in (('真实', 'verified content'), ('复制', 'foreign content')):
                store.db.execute("INSERT INTO self_notes(member,title,body,source,created,space) VALUES(?,?,?,?,?,?)",
                                 ('m', title, body, equivalent_number, '2099-01-01', 'work-a'))
        sources = [('work-a', work_a.folder)]
        own.bind(work_a, self.root, False, 'work-a', sources=sources)
        own.bind(work_a, self.root, False, 'work-a', sources=sources)
        self.assertEqual(own.search_notes(work_a, 'm', 'verified'), ['我记下的 · 真实：verified content'])
        self.assertNotIn('foreign content', str(own.own_notes(work_a, 'm')))
        with store.lock:
            self.assertEqual(store.db.execute("SELECT count(*) FROM self_notes WHERE space NOT LIKE 'memory/%'").fetchone()[0], 2)

    def test_portable_scope_restores_only_the_notes_in_the_export(self):
        source, unrelated = self.net('source'), self.net('unrelated')
        chapters.add_note(source, 'm', 'abc', 'portable receipt')
        chapters.add_note(unrelated, 'm', 'xyz', 'secret other memory')
        archive = self.root / 'sample.mnmem'
        portable.export(source, archive, 'fake passphrase for test')
        portable.install(archive, 'fake passphrase for test', self.root / 'copy', source.protector)
        copy = MemoryNet(self.root / 'copy')
        self.addCleanup(copy.close)
        own.bind(copy, self.root, False, 'copy', sources=[])
        self.assertTrue(own.search_notes(copy, 'm', 'portable'))
        self.assertFalse(own.search_notes(copy, 'm', 'secret'))

    def test_companion_archive_and_chat_specific_diary_and_data(self):
        single, group = self.net('single', life=True), self.net('group', life=True)
        with single.own.lock:
            db = single.own.db
            db.execute("INSERT INTO identity_pages VALUES('m','OLD_PRIVATE_MARKER','2026')")
            db.execute("INSERT INTO daily_diary(member,day,body,topic,topic_space) "
                       "VALUES('m','2026-12-05','old diary','old topic','single')")
            companion_user_profile.merge(db, 'm', {'recent': 'old profile'})
            companion_user_profile.merge(db, 'm', {'recent': 'local profile'}, space='single')
            companion_user_profile.merge(db, 'm', {'call': 'shared nickname'}, space='*', by_user=True)
            self.assertIn('local profile', companion_user_profile.prompt(db, 'm', 'single'))
            self.assertNotIn('local profile', companion_user_profile.prompt(db, 'm', 'group'))
            self.assertIn('shared nickname', companion_user_profile.prompt(db, 'm', 'group'))
            self.assertNotIn('old profile', companion_user_profile.prompt(db, 'm', 'single'))
        self.assertEqual(own.identity_snapshot(single, 'm'), ('', None))
        self.assertEqual(own.identity_snapshot(group, 'm'), ('', None))
        for net, tag in ((single, 'single'), (group, 'group')):
            self.assertTrue(own.claim_diary(net, 'm', '2026-12-05'))
            own.save_diary(net, 'm', '2026-12-05', tag, topic=tag + ' topic')
        with single.own.lock:
            self.assertEqual(single.own.db.execute('SELECT text FROM identity_pages').fetchone()[0], 'OLD_PRIVATE_MARKER')
        self.assertEqual(own.diary_entries(single.own, 'm', space='single')[0]['body'], 'single')
        self.assertEqual(own.diary_entries(group.own, 'm', space='group')[0]['body'], 'group')

    def test_user_recognizes_one_legacy_paragraph_without_importing_the_rest(self):
        single, group = self.net('single', life=True), self.net('group', life=True)
        with single.own.lock:
            single.own.db.execute("INSERT INTO identity_pages VALUES(?,?,?)",
                                  ('m', 'Keep this line.\nPrivate legacy line.', '2026-01-01'))
        spaces = SimpleNamespace(lives=lambda: [{'id': 'single', 'name': 'Single', 'members': ['m']},
                                                 {'id': 'group', 'name': 'Group', 'members': ['m']}])
        app = SimpleNamespace(chat=SimpleNamespace(root=self.root, spaces=spaces, companions={'m': object()}))
        listing = web_memory.act(app, 'memory_ownership', {'life': True})
        self.assertIn('Private legacy line.', listing['pages'][0]['text'])
        web_memory.act(app, 'memory_ownership_claim', {'life': True, 'kind': 'paragraph', 'member': 'm', 'index': 0})
        for net in (single, group):
            self.assertEqual(chapters.identity(net, 'm'), 'Keep this line.')

    def test_home_observer_gets_action_without_report_and_keeps_scope(self):
        observed = []
        home = homenet.Home(self.root / 'yard', own_root=self.root,
                            wake=lambda member, reason, gen, *, space: observed.append(space))
        self.addCleanup(home.close)
        home.work_spaces = lambda: ('dev', 'game')
        home.connect_space('actor', 'dev', at_home=True)
        home.connect_space('watcher', 'game', at_home=True)
        home.connect_space('quiet', 'dev', at_home=True)
        page = home.open_page()
        cmd = home.submit('actor', {'go': 'bench'})
        home.command_result(page, cmd['id'], 'arrived', 'PRIVATE_RECEIPT',
                            perceivers={'watcher': '看见', 'quiet': '看见'})
        self.assertIn('bench', home.take_pending('watcher'))
        self.assertNotIn('PRIVATE_RECEIPT', str(home.net('watcher', 'game').care_original(1)))
        with home.round_space('quiet', 'game'):
            self.assertEqual(home.take_pending('quiet'), '')
        self.assertIn('bench', home.take_pending('quiet'))
        self.assertIn('PRIVATE_RECEIPT', str(home.net('actor', 'dev').care_original(1)))
        self.assertEqual(observed, ['dev'])

    def test_home_timer_uses_original_scope_and_acknowledges_once(self):
        observed = []
        home = homenet.Home(self.root / 'yard', own_root=self.root,
                            wake=lambda member, reason, gen, *, space: observed.append(space))
        self.addCleanup(home.close)
        home.work_spaces = lambda: ('dev', 'game')
        home.connect_space('actor', 'dev', at_home=True)
        home.open_page()
        home.wait('actor', 'test wait', 'ONLY_DEV_TIMER', at=20, now=10)
        home.connect_space('actor', 'game')
        home.connect_space('actor', 'game', at_home=True)
        self.assertEqual(home.due(now=21), ['actor'])
        self.assertTrue(home.dispatch_wakes('actor'))
        self.assertEqual(observed, ['dev'])
        self.assertEqual(home.take_pending('actor'), '')
        with home.round_space('actor', 'dev'):
            pending, batch = home.take_pending('actor', with_batch=True)
            self.assertIn('ONLY_DEV_TIMER', pending)
            home.record_input('actor', pending, batch)
            with self.assertRaises(ValueError):
                home.record_input('actor', pending, batch)
            self.assertEqual(home.take_pending('actor'), '')


    def test_removed_work_network_keeps_its_local_archive_outside_chat_backups(self):
        app_root = self.root
        home = homenet.Home(app_root / 'home', own_root=app_root)
        self.addCleanup(home.close)
        home.work_spaces = lambda: ('removed', 'active')
        home.connect_space('m', 'removed', at_home=True)
        home.open_page()
        home.wait('m', 'wait', 'ARCHIVED_ACTION', at=20, now=10)
        home.net('m').record('ai', 'ARCHIVED_HOME', member='m')
        native = app_root / 'work' / 'claude' / 'memory' / 'removed-scope'
        native.mkdir(parents=True)
        (native / 'MEMORY.md').write_text('ARCHIVED_NATIVE', encoding='utf-8')
        home.work_spaces = lambda: ('active',)
        home.connect_space('m', 'active', at_home=True)
        self.assertEqual(home.due(now=30), [])
        self.assertFalse(home.dispatch_wakes('m'))
        self.assertEqual(home.take_pending('m'), '')
        self.assertEqual(home.net('m', 'removed').care_original_text(1), 'ARCHIVED_HOME')
        self.assertEqual((native / 'MEMORY.md').read_text(encoding='utf-8'), 'ARCHIVED_NATIVE')
        saved = backup.folder(app_root) / backup.make(app_root, 'fixture')
        self.assertFalse((saved / 'home').exists())
        self.assertFalse((saved / 'work' / 'claude').exists())

    def test_reserved_wake_recovers_after_restart_in_its_origin_network(self):
        first = homenet.Home(self.root / 'yard', own_root=self.root)
        first.work_spaces = lambda: ('dev', 'game')
        try:
            first.connect_space('m', 'dev', at_home=True)
            first.open_page()
            first.wake_event('m', 'addressed', {}, 'ONLY_DEV_WAKE', 'test', 'fixture-1')
            first.connect_space('m', 'game', at_home=True)
        finally:
            first.close()
        observed = []
        second = homenet.Home(self.root / 'yard', own_root=self.root,
                              wake=lambda member, reason, gen, *, space: observed.append(space))
        self.addCleanup(second.close)
        second.work_spaces = lambda: ('dev', 'game')
        second.open_page()
        # Home paused the callback when the previous yard closed. The next explicit wake gets the original receipt.
        self.assertFalse(second.dispatch_wakes('m'))
        self.assertEqual(observed, [])
        with second.round_space('m', 'game'):
            self.assertEqual(second.take_pending('m'), '')
        with second.round_space('m', 'dev'):
            text, batch = second.take_pending('m', with_batch=True)
            self.assertIn('ONLY_DEV_WAKE', text)
            second.record_input('m', text, batch)
        self.assertFalse(second.dispatch_wakes('m'))


class ClaudeMemoryGateTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'win32', 'Windows console flag')
    def test_first_use_memory_check_hides_all_three_console_processes(self):
        fake_cli = SimpleNamespace(returncode=0, stdout=b'2.1.0')
        with (patch.dict(claude_memory._CHECKS, clear=True),
              patch.dict(claude_memory._RECHECK, clear=True),
              patch.object(claude_memory.subprocess, 'run', return_value=fake_cli) as launch):
            with self.assertRaisesRegex(RuntimeError, '没有发出'):
                claude_memory.prepare(SimpleNamespace(plain=True), sys.executable, lambda exe, args: args, {})
        self.assertEqual(launch.call_count, 3)
        self.assertEqual([call.kwargs.get('creationflags') for call in launch.call_args_list],
                         [subprocess.CREATE_NO_WINDOW] * 3)

    def test_unknown_or_unverifiable_version_stops_before_turn(self):
        base = SimpleNamespace(plain=True)
        with patch.dict(claude_memory._CHECKS, {claude_memory.fingerprint(sys.executable): (False, False)}):
            with self.assertRaisesRegex(RuntimeError, '没有发出'):
                claude_memory.prepare(base, sys.executable, lambda args: args, {})

    def test_unverified_claude_never_launches_the_turn_process(self):
        with tempfile.TemporaryDirectory() as folder:
            connector = CLIConnector('claude', exe=sys.executable)
            connector.managed_memory = True
            connector.workdir = lambda: pathlib.Path(folder)
            fingerprint = claude_memory.fingerprint(sys.executable)
            with patch.dict(claude_memory._CHECKS, {fingerprint: (False, False)}), \
                    patch('memorynet.connectors.spawn') as launch:
                with self.assertRaisesRegex(RuntimeError, '没有发出'):
                    connector.send('synthetic turn')
                launch.assert_not_called()

    def test_valid_disable_handles_directory_preflight_failure(self):
        with tempfile.TemporaryDirectory() as path:
            folder = pathlib.Path(path)
            (folder / 'memory').write_text('blocks directory creation', encoding='utf-8')
            base = SimpleNamespace(workdir=lambda: folder)
            token = claude_memory.SCOPE.set(('work', 'm'))
            self.addCleanup(claude_memory.SCOPE.reset, token)
            with patch.dict(claude_memory._CHECKS, {claude_memory.fingerprint(sys.executable): (True, True)}):
                env = {}
                claude_memory.prepare(base, sys.executable, lambda args: args, env)
                self.assertEqual(env['CLAUDE_CODE_DISABLE_AUTO_MEMORY'], '1')
                self.assertFalse(json.loads(base.claude_memory_settings)['autoMemoryEnabled'])

