"""Automatic updates target the launched standalone CLI; no real installer or model calls."""
import io
import json
import os
import pathlib
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from memorynet import watch, web
from memorynet.connectors import CLIConnector


class CodexUpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(self.root)))
        self.exe = self.root / 'Programs/OpenAI/Codex/bin/codex.exe'
        self.conn = CLIConnector('codex', exe=str(self.exe))
        self.open = self.enterContext(patch.object(watch.urllib.request, 'urlopen', side_effect=self.metadata))
        self.version = self.enterContext(patch.object(watch, 'tool_version', side_effect=['0.164.0', '0.170.0']))
        self.junction = self.enterContext(patch.object(pathlib.Path, 'is_junction', return_value=True))
        self.proc = Mock()
        self.proc.wait.return_value = 0
        self.launch = self.enterContext(patch.object(watch.subprocess, 'Popen', return_value=self.proc))

    @staticmethod
    def metadata(*args, **kwargs):
        return io.BytesIO(json.dumps({'tag_name': 'rust-v0.170.0'}).encode())

    def test_updates_the_exact_executable_and_verifies_it_afterwards(self):
        with patch.object(watch, 'child_env', return_value={
                'CODEX_MANAGED_BY_NPM': '1', 'CODEX_INSTALL_DIR': 'another-install',
                'CODEX_INSTALL_DAEMON_ONLY': '1'}):
            self.assertEqual(watch.update_codex(self.conn), {'state': 'updated', 'old': '0.164.0', 'new': '0.170.0'})
        args, options = self.launch.call_args
        self.assertEqual(args[0], [str(self.exe), 'update'])
        self.assertEqual(options['stdin'], subprocess.DEVNULL)
        self.assertEqual(options['env'], {'CODEX_NON_INTERACTIVE': '1', 'CODEX_RELEASE': '0.170.0',
                                          'CODEX_INSTALL_DIR': str(self.exe.parent)})
        self.assertEqual(self.version.call_args_list[0], self.version.call_args_list[1])
        self.assertEqual(self.version.call_args.args, ('codex', str(self.exe)))
        self.assertEqual(self.open.call_args.args[0].full_url,
                         'https://api.github.com/repos/openai/codex/releases/latest')

    def test_current_or_newer_versions_do_not_launch_the_installer(self):
        for old in ('0.170.0', '0.171.0'):
            with self.subTest(old=old):
                self.version.side_effect = None
                self.version.return_value = old
                self.assertEqual(watch.update_codex(self.conn), {'state': 'current'})
        self.launch.assert_not_called()

    def test_other_installations_and_unmanaged_files_are_untouched(self):
        for exe, junction in ((self.root / 'custom/codex.exe', True),
                              (self.root / 'npm/codex.cmd', True), (self.exe, False)):
            with self.subTest(exe=exe, junction=junction):
                self.conn.exe = str(exe)
                self.junction.return_value = junction
                self.assertEqual(watch.update_codex(self.conn), {'state': 'unsupported'})
        self.open.assert_not_called()
        self.launch.assert_not_called()

    def test_offline_or_unconfirmed_release_never_starts_an_update(self):
        for failure in (OSError('offline'), lambda *a, **k: io.BytesIO(b'{"tag_name":"rust-v0.171.0-alpha.1"}')):
            with self.subTest(failure=failure):
                self.version.side_effect = None
                self.version.return_value = '0.164.0'
                self.open.side_effect = failure
                with self.assertRaises((OSError, ValueError)):
                    watch.update_codex(self.conn)
        self.launch.assert_not_called()

    def test_failed_or_wrong_version_is_not_reported_as_updated(self):
        for code, new in ((1, '0.164.0'), (0, '0.164.0')):
            with self.subTest(code=code, new=new):
                self.proc.wait.return_value = code
                self.version.side_effect = ['0.164.0', new]
                with self.assertRaises(RuntimeError):
                    watch.update_codex(self.conn)

    def test_timeout_ends_the_installer_tree(self):
        self.proc.wait.side_effect = subprocess.TimeoutExpired('codex update', 600)
        with patch('memorynet.connectors._kill') as kill:
            with self.assertRaises(subprocess.TimeoutExpired):
                watch.update_codex(self.conn)
        kill.assert_called_once_with(self.proc)

    def watcher(self):
        events = []
        sibling = SimpleNamespace(busy_members=lambda: {}, model_options={'codex': ['old']},
                                  home_efforts={('codex', ''): ['low'], ('claude', ''): ['high']})
        chat = SimpleNamespace(members={'codex': self.conn}, sibling=sibling, busy_members=lambda: {},
                               model_options={'codex': ['old']}, home_efforts={('codex', ''): ['low']},
                               on_event=lambda kind, data: events.append(data['text']), label=lambda m: m)
        return watch.Watcher(chat, state_file=self.root / 'watch.json', versions=lambda p: self.version(p)), events

    def test_first_automatic_update_runs_health_and_invalidates_both_room_caches(self):
        watcher, events = self.watcher()
        self.version.side_effect = ['0.164.0', '0.170.0']
        with patch.object(watch, 'update_codex', return_value={'state': 'updated', 'old': '0.164.0', 'new': '0.170.0'}), \
                patch.object(watcher, 'health', return_value=[]) as health:
            result = watcher.check()
        self.assertEqual(result['changes'], {'codex': [('tool', '0.164.0', '0.170.0')]})
        health.assert_called_once_with('codex')
        self.assertEqual(watcher._load()['codex']['tool'], '0.170.0')
        for room in (watcher.chat, watcher.chat.sibling):
            self.assertNotIn('codex', room.model_options)
            self.assertNotIn(('codex', ''), room.home_efforts)
        self.assertIn(('claude', ''), watcher.chat.sibling.home_efforts)
        self.assertTrue(any('已自动更新' in e for e in events))

    def test_busy_room_defers_and_failure_retries_without_false_success(self):
        watcher, events = self.watcher()
        self.version.side_effect = None
        self.version.return_value = '0.164.0'
        watcher.chat.sibling.busy_members = lambda: {'friend': {}}
        with patch.object(watch, 'update_codex') as update:
            self.assertEqual(watcher.check()['updates']['codex']['state'], 'busy')
            update.assert_not_called()
        watcher.chat.sibling.busy_members = lambda: {}
        with patch.object(watch, 'update_codex', side_effect=OSError('offline')) as update:
            for _ in range(2):
                self.assertEqual(watcher.check()['updates']['codex']['state'], 'failed')
            self.assertEqual(update.call_count, 2)
        self.assertFalse(any('已自动更新' in e for e in events))
        self.assertEqual(watcher.chat.model_options['codex'], ['old'])

    def test_snapshot_reads_the_connector_path_instead_of_another_path_install(self):
        watcher, _ = self.watcher()
        watcher.versions = None
        self.version.side_effect = None
        self.version.return_value = '0.170.0'
        watcher.snapshot()
        self.version.assert_called_once_with('codex', str(self.exe))

    def test_manual_check_does_not_claim_no_updates_when_deferred_or_failed(self):
        import threading
        hub = Mock()
        fake = SimpleNamespace(watching=threading.Lock(), hub=hub,
                               watcher=SimpleNamespace(check=Mock()))
        for state in ('busy', 'failed', 'unsupported', 'current'):
            hub.reset_mock()
            fake.watcher.check.return_value = {'changes': {}, 'updates': {'codex': {'state': state}}}
            web.WebApp.watch_once(fake, manual=True)
            self.assertEqual(hub.put.call_count, int(state == 'current'))
