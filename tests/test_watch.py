"""Watching for AI updates and repairing Leswi when one breaks it (user decision 2026-10-27)."""
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet.watch import Watcher


class Member:
    can_change_files = True

    def __init__(self, provider, broken=False, fix=None):
        self.provider, self.broken, self.fix, self.prompts = provider, broken, fix, []
        self.label = provider

    def send(self, prompt, cancelled=None, project=None, images=()):
        self.prompts.append((prompt, project, bool(images)))
        if project and self.fix:
            self.fix(pathlib.Path(project))
            return '改好了，测试全部通过'
        if self.broken:
            raise RuntimeError('Claude 调用失败（退出码 1）：Error: unknown option --tools=')
        return '橙色' if images else '在的'


class Chat:
    net = None

    def __init__(self, members):
        self.members, self.events = members, []

    def label(self, m):
        return {'codex': 'Codex', 'claude': 'Claude'}[m]

    def on_event(self, kind, data):
        self.events.append(data['text'])


class WatchTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        self.source = self.root / 'src'
        (self.source / 'memorynet').mkdir(parents=True)
        (self.source / 'memorynet' / 'connectors.py').write_text("ARGS = ['--tools=']\n", encoding='utf-8')
        self.versions = {'codex': '0.164.0', 'claude': '2.1.310'}
        self.published = []

    def watcher(self, chat, source=True, ok=True):
        def publish(source, note):
            self.published.append(note)
            return {'ok': True, 'version': '0.1.99'} if ok else {'ok': False, 'stage': 'tests'}
        return Watcher(chat, state_file=self.root / 'watch.json', source=lambda: self.source if source else None,
                       publish=publish, versions=lambda p: self.versions[p])

    def test_first_look_only_records_and_nothing_is_spent(self):
        claude = Member('claude')
        w = self.watcher(Chat({'claude': claude}))
        self.assertEqual(w.check()['changes'], {})
        self.assertEqual(claude.prompts, [])
        self.assertEqual(w.check()['changes'], {})  # nothing changed: still nothing spent
        self.assertEqual(claude.prompts, [])

    def test_an_update_that_works_is_only_reported(self):
        chat = Chat({'claude': Member('claude')})
        w = self.watcher(chat)
        w.check()
        self.versions['claude'] = '2.2.0'
        result = w.check()
        self.assertEqual(result['changes'], {'claude': [('tool', '2.1.310', '2.2.0')]})
        self.assertEqual(result['broken'], {})
        self.assertIn('Claude 有更新（工具 2.1.310 → 2.2.0），体检正常。', chat.events)
        self.assertEqual(len(chat.members['claude'].prompts), 2)  # a short message and a picture
        self.assertEqual(self.published, [])

    def test_an_update_that_breaks_is_fixed_by_another_member_and_published(self):
        def fix(project):
            (project / 'memorynet' / 'connectors.py').write_text("ARGS = ['--tools', '']\n", encoding='utf-8')
        codex, claude = Member('codex', fix=fix), Member('claude')
        chat = Chat({'codex': codex, 'claude': claude})
        w = self.watcher(chat)
        w.check()
        self.versions['claude'] = '3.0.0'
        claude.broken = True
        result = w.check()
        self.assertEqual(result['fixed']['fixer'], 'codex')  # never the broken one
        prompt, project, _ = codex.prompts[-1]
        self.assertEqual(project, str(self.source))
        for words in ('命令行工具从 2.1.310 变成了 3.0.0', 'unknown option --tools=', 'python -m unittest discover -s tests', '不要加新功能'):
            self.assertIn(words, prompt)
        self.assertEqual(len(self.published), 1)
        self.assertTrue(any('修好了' in e and '0.1.99' in e for e in chat.events))
        self.assertEqual(w._load()['claude']['tool'], '3.0.0')

    def test_health_and_repair_without_a_library_still_send_and_publish(self):
        def fix(project):
            (project / 'memorynet' / 'connectors.py').write_text('# fixed\n', encoding='utf-8')
        for attrs in ({}, {'net': None}):
            with self.subTest(attrs=attrs):
                (self.source / 'memorynet' / 'connectors.py').write_text('# before\n', encoding='utf-8')
                codex, claude = Member('codex', fix=fix), Member('claude')
                chat = SimpleNamespace(members={'codex': codex, 'claude': claude},
                                       label=lambda m: m, on_event=lambda *args: None, **attrs)
                watcher = self.watcher(chat)
                self.assertEqual(watcher.health('claude'), [])
                result = watcher.repair({}, {'claude': ['离线测试']})
                self.assertTrue(result['ok'])
                self.assertEqual(len(claude.prompts), 2)
                self.assertEqual(len(codex.prompts), 1)
                self.assertEqual((self.source / 'memorynet' / 'connectors.py').read_text(encoding='utf-8'), '# fixed\n')
        self.assertEqual(len(self.published), 2)

    def test_a_fix_that_fails_the_tests_is_not_published_and_the_source_goes_back(self):
        def fix(project):
            (project / 'memorynet' / 'connectors.py').write_text('broken = (\n', encoding='utf-8')
        codex, claude = Member('codex', fix=fix), Member('claude')
        chat = Chat({'codex': codex, 'claude': claude})
        w = self.watcher(chat, ok=False)
        w.check()
        self.versions['claude'] = '3.0.0'
        claude.broken = True
        w.check()
        self.assertTrue(any('没有通过测试，没有发布' in e for e in chat.events))
        from memorynet.checkpoint import find_git
        if find_git():  # with a checkpoint the half change is undone
            self.assertEqual((self.source / 'memorynet' / 'connectors.py').read_text(encoding='utf-8'), "ARGS = ['--tools=']\n")

    def test_without_the_source_only_a_notice(self):
        claude = Member('claude')
        chat = Chat({'codex': Member('codex'), 'claude': claude})
        w = self.watcher(chat, source=False)
        w.check()
        self.versions['claude'] = '3.0.0'
        claude.broken = True
        result = w.check()
        self.assertEqual(result['fixed']['stage'], 'no_source')
        self.assertTrue(any('请等 Leswi 的新版本' in e for e in chat.events))
        self.assertEqual(self.published, [])

    def test_ordinary_edition_reports_a_broken_connection_without_repair(self):
        codex, claude = Member('codex'), Member('claude')
        chat = Chat({'codex': codex, 'claude': claude})
        w = self.watcher(chat)
        w.check()
        self.versions['claude'] = '3.0.0'
        claude.broken = True
        with patch('memorynet.watch.ORDINARY', True), patch.object(w, 'source', wraps=w.source) as source:
            result = w.check()
        self.assertIn('claude', result['broken'])
        self.assertEqual(result['fixed']['stage'], 'disabled')
        self.assertTrue(any('请等 Leswi 的新版本' in event for event in chat.events))
        source.assert_not_called()
        self.assertEqual(codex.prompts, [])
        self.assertEqual(self.published, [])


if __name__ == '__main__':
    unittest.main()
