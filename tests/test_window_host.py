import os
import pathlib
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(os.name == 'nt', 'WebView2 permissions')
class WindowPermissionTests(unittest.TestCase):
    def test_only_clicked_local_notification_requests_are_granted(self):
        from urllib.parse import urlsplit
        from unittest.mock import patch
        from memorynet import window_host

        host = object.__new__(window_host.CaptionHost)
        host.origin = urlsplit('http://127.0.0.1:50001/')
        for kind, clicked, origin, allowed in (
            (4, True, 'http://127.0.0.1:50001/', True),
            (4, False, 'http://127.0.0.1:50001/', False),
            (3, True, 'http://127.0.0.1:50001/', False),
            (4, True, 'http://127.0.0.1:50002/', False),
        ):
            with self.subTest(kind=kind, clicked=clicked, origin=origin):
                granted = []
                folder = self.enterContext(tempfile.TemporaryDirectory())
                host.notification_consent = pathlib.Path(folder) / 'consent'

                def call(_args, name, _types, value):
                    if name == 'PermissionKind':
                        value._obj.value = kind
                    elif name == 'PermissionFromClick':
                        value._obj.value = clicked
                    else:
                        granted.append((name, value))

                with patch.object(window_host, 'call', side_effect=call), patch.object(window_host, 'get_text', return_value=origin):
                    host.permission(None, object())
                self.assertEqual(granted, [('SetPermissionState', 1)] if allowed else [])
                self.assertEqual(host.notification_consent.is_file(), allowed)


@unittest.skipUnless(os.name == 'nt', 'Windows shortcuts')
class ShortcutTagTests(unittest.TestCase):
    """A shortcut that opens this launcher carries the window's app id, so a taskbar pin and the window share a button."""
    def setUp(self):
        from memorynet import window_host
        self.host = window_host
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        self.home = self.root / 'app'
        self.links = self.root / 'links'
        self.home.mkdir()
        self.links.mkdir()
        (self.home / 'launcher.py').write_text('', encoding='utf-8')
        (self.home / 'Leswi.ico').write_bytes(pathlib.Path(window_host.__file__).with_name('webui').joinpath('icon.ico').read_bytes())
        self.host.ole.CoInitializeEx(None, 2)
        self.addCleanup(self.host.ole.CoUninitialize)

    def make(self, name, target, arguments='', folder='', icon=''):
        path = self.links / name
        path.parent.mkdir(parents=True, exist_ok=True)
        script = (f"$l = (New-Object -ComObject WScript.Shell).CreateShortcut('{path}'); $l.TargetPath = '{target}'; "
                  f"$l.Arguments = '{arguments}'; $l.WorkingDirectory = '{folder}'; "
                  + (f"$l.IconLocation = '{icon}'; " if icon else '') + "$l.Save()")
        subprocess.run(['powershell', '-NoProfile', '-Command', script], check=True, capture_output=True)
        return path

    def fields(self, path):
        script = (f"$l = (New-Object -ComObject WScript.Shell).CreateShortcut('{path}'); "
                  "$l.TargetPath; $l.Arguments; $l.WorkingDirectory; $l.IconLocation")
        return subprocess.run(['powershell', '-NoProfile', '-Command', script], check=True, capture_output=True,
                              text=True).stdout.splitlines()

    def app_id(self, path):
        script = (f"(New-Object -ComObject Shell.Application).Namespace('{path.parent}').ParseName('{path.name}')"
                  ".ExtendedProperty('System.AppUserModel.ID')")
        return subprocess.run(['powershell', '-NoProfile', '-Command', script], check=True, capture_output=True,
                              text=True).stdout.strip()

    def test_only_real_launch_forms_are_tagged_once(self):
        python = pathlib.Path(sys.executable).with_name('pythonw.exe')
        launcher = self.home / 'launcher.py'
        (self.home / 'MemoryNet.cmd').write_text('', encoding='utf-8')
        mine = [self.make('pinned.lnk', python, f'-B "{launcher}"'),
                self.make('relative.lnk', python, '-B launcher.py', self.home),
                self.make('Leswi\\menu.lnk', self.home / 'MemoryNet.cmd')]  # Start menu folders nest
        others = [self.make('backup.lnk', python, f'-B "{launcher}.bak"'),
                  self.make('editor.lnk', r'C:\Windows\System32\notepad.exe', f'"{launcher}"'),
                  self.make('as-argument.lnk', python, f'other.py "{launcher}"'),
                  self.make('version.lnk', python, f'--version "{launcher}"'),  # only prints the version
                  self.make('valued.lnk', python, f'-X utf8 "{launcher}"'),  # valued options not read yet: skipped
                  self.make('cmd.lnk', r'C:\Windows\System32\cmd.exe', f'/c "{launcher}"')]
        self.assertEqual(sorted(self.host.tag_shortcuts(self.home, [self.links])), sorted(mine))
        self.assertEqual(self.host.tag_shortcuts(self.home, [self.links]), [])  # nothing rewritten at the next start
        self.assertEqual(list(self.links.rglob('*.leswi-new')), [])
        for path in mine:
            self.assertEqual(self.app_id(path), self.host.APP_ID)
        for path in others:
            self.assertEqual(self.app_id(path), '', path.name)

    def test_a_failed_swap_keeps_the_original_link(self):
        from unittest import mock
        python = pathlib.Path(sys.executable).with_name('pythonw.exe')
        path = self.make('pinned.lnk', python, f'-B "{self.home / "launcher.py"}"')
        before = path.read_bytes()
        with mock.patch.object(self.host.os, 'replace', side_effect=OSError('cut off')):
            self.assertEqual(self.host.tag_shortcuts(self.home, [self.links]), [])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(self.links.iterdir()), [path])  # no half-written draft left behind
        self.assertEqual(self.host.tag_shortcuts(self.home, [self.links]), [path])  # the next start finishes it
        self.assertEqual(self.app_id(path), self.host.APP_ID)

    def test_the_new_link_keeps_everything_else(self):
        python = pathlib.Path(sys.executable).with_name('pythonw.exe')
        custom = self.make('custom.lnk', python, '-B launcher.py', self.home, r'C:\Windows\System32\shell32.dll,4')
        bare = self.make('bare.lnk', python, '-B launcher.py', self.home)
        before = {path: self.fields(path) for path in (custom, bare)}
        self.assertEqual(sorted(self.host.tag_shortcuts(self.home, [self.links])), sorted([custom, bare]))
        self.assertEqual(self.fields(custom), before[custom])  # a chosen icon stays
        self.assertEqual(self.fields(bare)[:3], before[bare][:3])
        self.assertEqual(self.fields(bare)[3], f'{self.home / "Leswi.ico"},0')  # an empty one gets ③

    def test_files_it_did_not_make_are_left_alone(self):
        python = pathlib.Path(sys.executable).with_name('pythonw.exe')
        mine = self.make('pinned.lnk', python, f'-B "{self.home / "launcher.py"}"')
        other = self.make('editor.lnk', r'C:\Windows\System32\notepad.exe')
        strays = [self.links / (path.name + '.leswi-new') for path in (mine, other)]
        for stray in strays:
            stray.write_text('someone else', encoding='utf-8')
        self.assertEqual(self.host.tag_shortcuts(self.home, [self.links]), [mine])
        for stray in strays:
            self.assertEqual(stray.read_text(encoding='utf-8'), 'someone else')
        self.assertEqual(len(list(self.links.iterdir())), 4)  # its own draft is gone

    def test_an_unfinished_save_is_not_swapped_in(self):
        from unittest import mock
        python = pathlib.Path(sys.executable).with_name('pythonw.exe')
        path = self.make('pinned.lnk', python, f'-B "{self.home / "launcher.py"}"')
        before = path.read_bytes()
        real = self.host.slot

        def save_false(obj, index, kinds=(), *args):
            if index == 6 and len(args) == 2 and str(args[0]).endswith('.leswi-new'):
                return 1  # S_FALSE
            return real(obj, index, kinds, *args)
        with mock.patch.object(self.host, 'slot', save_false), mock.patch.object(self.host.os, 'replace') as swap:
            self.assertEqual(self.host.tag_shortcuts(self.home, [self.links]), [])
        swap.assert_not_called()
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(self.links.iterdir()), [path])

    def test_slow_shortcuts_do_not_hold_the_window(self):
        from unittest import mock
        import threading
        import time
        release, done = threading.Event(), threading.Event()
        with mock.patch.object(self.host, 'tag_shortcuts', lambda: (release.wait(5), done.set())):
            start = time.monotonic()
            self.host.tag_shortcuts_later()
            self.assertLess(time.monotonic() - start, 1)
            release.set()
            self.assertTrue(done.wait(5))


if __name__ == '__main__':
    unittest.main()
