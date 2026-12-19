"""The first-use launcher must never fall back to the daily profile."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'tools' / 'start_blank_leswi.py'
spec = importlib.util.spec_from_file_location('blank_leswi_launcher', SCRIPT)
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class BlankLauncherTests(unittest.TestCase):
    def setUp(self):
        # The host owns and removes the round experiment folder after this turn.
        self.root = Path(tempfile.mkdtemp(prefix='blank-launch-', dir=os.environ['TEMP']))
        self.local = self.root / '本地 data'
        self.home = self.local / 'AIWorkbench' / 'MemoryNet-new' / 'app'
        self.source = self.home / 'versions' / '0.1.211'
        self.package = self.source / 'memorynet'
        self.package.mkdir(parents=True)
        (self.package / '__init__.py').write_text('', encoding='utf-8')
        (self.package / 'web.py').write_text('', encoding='utf-8')
        (self.home / 'current.json').write_text('{"current": "0.1.211", "pending": "0.1.212"}', encoding='utf-8')
        self.runtime = self.source.parents[1] / 'runtime'
        (self.runtime / 'vendor').mkdir(parents=True)
        self.env = dict(os.environ, LOCALAPPDATA=str(self.local),
                        MEMORYNET_HEALTH=str(self.root / 'daily-health.flag'), LESWI_TK='1')

    def plan(self):
        return launcher.make_plan(self.local, self.env)

    def test_windows_entrypoint_has_crlf_and_companion_script(self):
        batch = SCRIPT.with_name('Start_Blank_Leswi.cmd').read_bytes()
        self.assertNotIn(b'\n', batch.replace(b'\r\n', b''))
        self.assertIn(b'%~dp0start_blank_leswi.py', batch)
        self.assertIn(b'-I -B', batch)

    def test_plan_is_read_only_and_follows_the_current_installed_version(self):
        plan = self.plan()
        self.assertEqual(plan['source'], self.source)
        self.assertEqual(plan['runtime'], self.runtime)
        self.assertFalse(plan['profile'].exists())
        self.assertNotIn('current.json', ' '.join(plan['command']))
        self.assertIn('-I', plan['command'])
        self.assertIn('-B', plan['command'])
        next_source = self.home / 'versions' / '0.1.212'
        (next_source / 'memorynet').mkdir(parents=True)
        (next_source / 'memorynet' / 'web.py').touch()
        self.assertEqual(self.plan()['source'], self.source)
        (self.home / 'current.json').write_text('{"current": "0.1.212"}', encoding='utf-8')
        self.assertEqual(self.plan()['source'], next_source)

    def test_source_preview_uses_a_different_profile(self):
        plan = launcher.make_plan(self.local, self.env, SCRIPT.parents[1])
        self.assertEqual(plan['source'], SCRIPT.parents[1])
        self.assertNotEqual(plan['profile'], self.plan()['profile'])

    def test_companion_reset_reopens_the_same_copy_and_leaves_daily_and_blank_data_alone(self):
        plan = launcher.make_plan(self.local, self.env, companion_test=True)
        daily = self.home.parent
        blank = self.plan()['data']
        test = plan['data']
        for folder in (daily, blank, test / 'plugins', test / 'life-chats' / 'reference-photos',
                       test / 'backups', test / 'accounts', test / 'window'):
            folder.mkdir(parents=True, exist_ok=True)
            (folder / 'sample').touch()
        (test / 'own-life.db').touch()
        with patch.dict(os.environ, self.env, clear=True), \
             patch.object(subprocess, 'call', side_effect=[launcher.RESET_COMPANION_TEST, 0]) as call, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(launcher.main(['--companion-test']), 0)
        self.assertEqual(call.call_count, 2)
        self.assertEqual(call.call_args_list[0], call.call_args_list[1])
        self.assertEqual(call.call_args.args[0][-1], '--companion-test')
        self.assertEqual(set(p.name for p in test.iterdir()), {'accounts', 'window'})
        for folder in (daily, blank, test / 'accounts', test / 'window'):
            self.assertTrue((folder / 'sample').exists())
        with self.assertRaisesRegex(ValueError, '独立的陪伴测试副本'):
            launcher._reset_companion_test(self.local, {'data': daily})

    def test_companion_reset_refuses_a_link_before_deleting_anything(self):
        plan = launcher.make_plan(self.local, self.env, companion_test=True)
        plan['data'].mkdir(parents=True)
        first, link = (plan['data'] / name for name in ('chat', 'link'))
        first.touch()
        link.mkdir()
        with patch.object(Path, 'is_junction', lambda path: path == link):
            with self.assertRaisesRegex(ValueError, '含有链接'):
                launcher._reset_companion_test(self.local, plan)
        self.assertTrue(first.exists())

    def test_companion_reset_resumes_before_opening_if_cleanup_was_interrupted(self):
        plan = launcher.make_plan(self.local, self.env, companion_test=True)
        plan['data'].mkdir(parents=True)
        sample = plan['data'] / 'own-life.db'
        sample.touch()
        with patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(io.StringIO()), \
             contextlib.redirect_stderr(io.StringIO()):
            with patch.object(subprocess, 'call', return_value=launcher.RESET_COMPANION_TEST) as call, \
                 patch.object(launcher, '_reset_companion_test', side_effect=OSError('暂时无法删除')):
                self.assertEqual(launcher.main(['--companion-test']), 1)
                call.assert_called_once()
            self.assertTrue(sample.exists())
            with patch.object(subprocess, 'call', side_effect=lambda *a, **kw: int(sample.exists())) as call:
                self.assertEqual(launcher.main(['--companion-test']), 0)
                call.assert_called_once()
        self.assertFalse(sample.exists())

    def test_first_screen_entry_uses_source_and_its_own_profile(self):
        batch = SCRIPT.with_name('Start_Blank_Leswi_First_Screen.cmd').read_bytes()
        self.assertNotIn(b'\n', batch.replace(b'\r\n', b''))
        self.assertIn(b'Start_Blank_Leswi.cmd" --first-screen', batch)
        with patch.dict(os.environ, self.env, clear=True), patch.object(subprocess, 'call', return_value=0) as call:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(launcher.main(['--first-screen']), 0)
        command = call.call_args.args[0]
        self.assertEqual(Path(command[-4]), SCRIPT.parents[1])
        self.assertEqual(command[-1], '--first-screen')
        preview = call.call_args.kwargs['cwd']
        source = launcher.make_plan(self.local, self.env, SCRIPT.parents[1])
        self.assertNotIn(preview, (source['profile'], self.plan()['profile']))
        self.assertEqual(Path(call.call_args.kwargs['env']['CODEX_HOME']).parent, preview)
        self.assertFalse(source['profile'].exists())
        self.assertFalse(self.plan()['profile'].exists())

    def test_daily_data_and_health_are_not_inherited(self):
        plan = self.plan()
        child = plan['env']
        self.assertNotEqual(child['LOCALAPPDATA'], self.env['LOCALAPPDATA'])
        self.assertEqual(plan['data'], Path(child['LOCALAPPDATA']) / 'AIWorkbench' / 'MemoryNet-new')
        self.assertNotIn('MEMORYNET_HEALTH', child)
        self.assertNotIn('LESWI_TK', child)
        self.assertIn('MEMORYNET_HEALTH', self.env)
        self.assertEqual(self.env['LOCALAPPDATA'], str(self.local))

    def test_temp_and_cli_paths_are_separate_and_persistent(self):
        first, second = self.plan(), self.plan()
        self.assertEqual(first['data'], second['data'])
        for name in ('TEMP', 'TMP', 'TMPDIR'):
            self.assertTrue(Path(first['env'][name]).is_relative_to(first['profile']))
        self.assertEqual(first['env']['MEMORYNET_RUNTIME'], str(self.runtime))
        self.assertIn(str(self.local / 'Programs' / 'OpenAI' / 'Codex' / 'bin'), first['env']['PATH'])
        self.assertEqual(first['env'].get('USERPROFILE'), self.env.get('USERPROFILE'))

    def test_cli_login_paths_and_auth_environment_are_isolated(self):
        inherited = dict(self.env, CODEX_HOME='daily', CLAUDE_CONFIG_DIR='daily', ANTHROPIC_CONFIG_DIR='daily',
                         CLAUDE_CODE_OAUTH_TOKEN='fixture', ANTHROPIC_AUTH_TOKEN='fixture',
                         ANTHROPIC_PROFILE='fixture', OPENAI_API_KEY='fixture')
        plan = launcher.make_plan(self.local, inherited)
        for key, folder in (('CODEX_HOME', 'codex'), ('CLAUDE_CONFIG_DIR', 'claude'), ('ANTHROPIC_CONFIG_DIR', 'anthropic')):
            self.assertEqual(Path(plan['env'][key]), plan['profile'] / folder)
            self.assertEqual(inherited[key], 'daily')
        for key in ('CLAUDE_CODE_OAUTH_TOKEN', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_PROFILE', 'OPENAI_API_KEY'):
            self.assertNotIn(key, plan['env'])

    def test_linked_cli_directory_fails_closed(self):
        plan = self.plan()
        for name in ('CODEX_HOME', 'CLAUDE_CONFIG_DIR', 'ANTHROPIC_CONFIG_DIR'):
            with self.subTest(name=name), patch.object(Path, 'is_junction', lambda p: p == Path(plan['env'][name])):
                with self.assertRaisesRegex(ValueError, '含有链接'):
                    self.plan()

    def test_missing_version_fails_closed(self):
        with self.assertRaisesRegex(ValueError, '不会改用'):
            launcher.make_plan(self.root / 'missing', self.env)

    def test_missing_runtime_fails_closed(self):
        with patch.object(Path, 'is_dir', return_value=False):
            with self.assertRaisesRegex(ValueError, '运行依赖'):
                self.plan()

    def test_linked_profile_fails_closed(self):
        target = self.local / 'AIWorkbench' / launcher.PROFILE_FOLDER
        with patch.object(Path, 'is_symlink', lambda p: p == target):
            with self.assertRaisesRegex(ValueError, '含有链接'):
                self.plan()

    def test_linked_nested_data_directory_fails_closed(self):
        target = self.local / 'AIWorkbench' / launcher.PROFILE_FOLDER / 'local'
        with patch.object(Path, 'is_junction', lambda p: p == target):
            with self.assertRaisesRegex(ValueError, '含有链接'):
                self.plan()

    def test_missing_localappdata_fails_without_launching(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(subprocess, 'call') as call:
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(launcher.main([]), 1)
        call.assert_not_called()

    def test_already_open_is_success_but_failure_is_preserved(self):
        for child_code, expected in ((3, 0), (7, 7)):
            with self.subTest(code=child_code):
                with patch.dict(os.environ, self.env, clear=True), patch.object(subprocess, 'call', return_value=child_code):
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(launcher.main([]), expected)

    def test_check_does_not_create_or_launch(self):
        with patch.dict(os.environ, self.env, clear=True), patch.object(subprocess, 'call') as call:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(launcher.main(['--check']), 0)
        call.assert_not_called()
        self.assertFalse(self.plan()['profile'].exists())

    def test_launch_uses_separate_cwd_env_and_preserves_existing_content(self):
        plan = self.plan()
        plan['data'].mkdir(parents=True)
        kept = plan['data'] / 'experience.txt'
        kept.write_text('保留体验进度', encoding='utf-8')
        with patch.dict(os.environ, self.env, clear=True), patch.object(subprocess, 'call', return_value=0) as call:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(launcher.main([]), 0)
        self.assertEqual(kept.read_text(encoding='utf-8'), '保留体验进度')
        self.assertEqual(call.call_args.kwargs['cwd'], plan['profile'])
        self.assertEqual(call.call_args.kwargs['env']['LOCALAPPDATA'], plan['env']['LOCALAPPDATA'])
        self.assertTrue((plan['profile'] / 'temp').is_dir())
        self.assertFalse((self.root / 'daily-health.flag').exists())

    def test_launch_prepares_cli_homes_without_creating_member_settings(self):
        plan = self.plan()
        codex_config = Path(plan['env']['CODEX_HOME']) / 'config.toml'
        with patch.dict(os.environ, self.env, clear=True), patch.object(subprocess, 'call', return_value=0):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(launcher.main([]), 0)
                self.assertEqual(codex_config.read_text(encoding='utf-8'), 'cli_auth_credentials_store = "file"\n')
                codex_config.write_text('# fixture\n', encoding='utf-8')
                self.assertEqual(launcher.main([]), 0)
        self.assertEqual(codex_config.read_text(encoding='utf-8'), '# fixture\n')
        self.assertTrue(Path(plan['env']['CLAUDE_CONFIG_DIR']).is_dir())
        self.assertFalse((plan['data'] / 'members-hidden.json').exists())

    def test_check_does_not_hide_members(self):
        with patch.dict(os.environ, self.env, clear=True), patch.object(subprocess, 'call'):
            with contextlib.redirect_stdout(io.StringIO()):
                launcher.main(['--check'])
        self.assertFalse((self.plan()['data'] / 'members-hidden.json').exists())

    def run_reset(self, *options, answer=None):
        output = io.StringIO()
        with (patch.dict(os.environ, self.env, clear=True),
              patch.object(subprocess, 'call', side_effect=AssertionError('reset launched the app')),
              patch('builtins.input', side_effect=answer or AssertionError('unexpected confirmation')),
              contextlib.redirect_stdout(output), contextlib.redirect_stderr(output)):
            result = launcher.main(['--reset', *options])
        return result, output.getvalue()

    def test_reset_clears_only_the_selected_profile(self):
        home = self.local / 'AIWorkbench'
        variants = (('Leswi-Blank-A', ()), ('Leswi-Blank-A-Source', ('--source',)),
                    ('Leswi-Blank-A-FirstScreen', ('--first-screen',)))
        profiles = [home / name for name, _ in variants]
        preserved = (home / 'Leswi-Blank-A-1126', self.home.parent)
        for path in (*profiles, *preserved):
            path.mkdir(exist_ok=True)
            (path / 'experience.txt').write_bytes(b'abc')

        for (name, options), profile in zip(variants, profiles):
            with self.subTest(profile=name):
                result, output = self.run_reset(*options, '--yes')
                self.assertEqual(result, 0, output)
                self.assertIn(f'{profile}（3 字节）', output)
                self.assertIn('已清空，下次打开就是全新体验', output)
                self.assertFalse(profile.exists())
                for other in (*profiles, *preserved):
                    if other != profile:
                        self.assertEqual((other / 'experience.txt').read_bytes(), b'abc')
                profile.mkdir()
                (profile / 'experience.txt').write_bytes(b'abc')

    def test_reset_missing_profile_does_not_need_an_installation(self):
        (self.home / 'current.json').unlink()
        result, output = self.run_reset('--yes')
        self.assertEqual(result, 0, output)
        self.assertIn('没有可清的体验数据', output)
        self.assertFalse((self.local / 'AIWorkbench' / 'Leswi-Blank-A').exists())

    def test_reset_rejects_linked_path(self):
        profile = self.plan()['profile']
        profile.mkdir()
        for target in (profile, profile.parent):
            with self.subTest(target=target), patch.object(Path, 'is_junction', lambda p: p == target):
                result, output = self.run_reset('--yes')
                self.assertEqual(result, 1, output)
                self.assertIn('含有链接', output)
                self.assertTrue(profile.is_dir())

    def test_reset_rejects_any_other_profile_path(self):
        plan = self.plan()
        backup = plan['profile'].with_name('Leswi-Blank-A-1126')
        backup.mkdir()
        with patch.object(launcher, 'make_plan', return_value=dict(plan, profile=backup)):
            result, output = self.run_reset('--yes')
        self.assertEqual(result, 1, output)
        self.assertIn('路径不是空白体验目录', output)
        self.assertTrue(backup.is_dir())

    def test_reset_refuses_a_reachable_instance_even_after_confirmation(self):
        plan = self.plan()
        plan['data'].mkdir(parents=True)
        instance = plan['data'] / 'window.json'
        for already_open in (True, False):
            with self.subTest(already_open=already_open), socket.socket() as server:
                server.bind(('127.0.0.1', 0))

                def open_instance(*_):
                    server.listen()
                    instance.write_text(json.dumps({'port': server.getsockname()[1]}), encoding='utf-8')
                    return 'yes'

                if already_open:
                    open_instance()
                    result, output = self.run_reset('--yes')
                else:
                    result, output = self.run_reset(answer=open_instance)
                self.assertEqual(result, 1, output)
                self.assertIn('请先关掉空白体验窗口', output)
                self.assertTrue(instance.is_file())
                instance.unlink()

    def test_reset_accepts_yes_with_a_stale_instance_port(self):
        plan = self.plan()
        plan['data'].mkdir(parents=True)
        (plan['data'] / 'window.json').write_text('{"port": 12345}', encoding='utf-8')
        with patch.object(socket, 'create_connection', side_effect=ConnectionRefusedError):
            result, output = self.run_reset(answer=['yes'])
        self.assertEqual(result, 0, output)
        self.assertFalse(plan['profile'].exists())

    def test_reset_check_only_lists_path_and_size_even_with_yes(self):
        profile = self.plan()['profile']
        profile.mkdir()
        kept = profile / 'experience.txt'
        kept.write_bytes(b'abc')
        result, output = self.run_reset('--check', '--yes')
        self.assertEqual(result, 0, output)
        self.assertIn(f'{profile}（3 字节）', output)
        self.assertEqual(kept.read_bytes(), b'abc')

    def test_reset_other_confirmation_leaves_data_untouched(self):
        profile = self.plan()['profile']
        profile.mkdir()
        result, output = self.run_reset(answer=['no'])
        self.assertEqual(result, 0, output)
        self.assertIn('已取消清空', output)
        self.assertTrue(profile.is_dir())

    def fake_modules(self, wrong=False):
        paths = (f'SOURCE = Path({str(self.source)!r})\n'
                 f'APP_DATA = Path({str(self.root / "wrong")!r})\n' if wrong else
                 f'SOURCE = Path({str(self.source)!r})\n'
                 'APP_DATA = Path(os.environ["LOCALAPPDATA"]) / "AIWorkbench" / "MemoryNet-new"\n')
        (self.package / 'paths.py').write_text(
            'import os\nfrom pathlib import Path\n' + paths +
            'def runtime_dir(): return Path(os.environ["MEMORYNET_RUNTIME"])\n', encoding='utf-8')
        (self.package / 'web.py').write_text('''
from . import paths
class Hub:
    def put(self, kind, data):
        assert '不会更新共用工具' in data['text']
class WebApp:
    def __init__(self): self.hub = Hub()
    def watch_once(self, *args, **kwargs): raise AssertionError('shared update reached')
def focus_window(*args, **kwargs): raise AssertionError('daily focus reached')
def main():
    assert focus_window() is False
    assert WebApp().watch_once() is None
    assert WebApp().watch_once(manual=True) is None
    paths.APP_DATA.mkdir(parents=True, exist_ok=True)
    (paths.APP_DATA / 'started.txt').write_text('独立实例启动成功', encoding='utf-8')
    return 0
''', encoding='utf-8')

    def test_real_subprocess_bootstrap_with_unicode_paths(self):
        self.fake_modules()
        plan = self.plan()
        plan['profile'].mkdir(parents=True)
        run = subprocess.run(plan['command'], cwd=plan['profile'], env=plan['env'],
                             capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual((plan['data'] / 'started.txt').read_text(encoding='utf-8'), '独立实例启动成功')
        self.assertFalse((self.local / 'AIWorkbench' / 'MemoryNet-new' / 'container').exists())
        self.assertFalse((self.root / 'daily-health.flag').exists())

    def test_subprocess_path_mismatch_aborts_before_web_import(self):
        self.fake_modules(wrong=True)
        plan = self.plan()
        plan['profile'].mkdir(parents=True)
        run = subprocess.run(plan['command'], cwd=plan['profile'], env=plan['env'],
                             capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('路径校验失败', run.stderr)
        self.assertFalse(plan['data'].exists())


if __name__ == '__main__':
    unittest.main()
