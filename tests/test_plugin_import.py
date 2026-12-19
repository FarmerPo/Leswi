"""Import packages using fake files and a local HTTP server; never use the user's libraries."""
import io
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
import zipfile

from memorynet import plugin_import as imp
from memorynet.plugins import Plugins
from memorynet.skills import Skills

SKILL = '---\nname: 技能\ndescription: 测试\n---\n使用说明\n'


def zipped(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, body in files.items():
            archive.writestr(name, body)
    return data.getvalue()


class ImportTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix='plugin-import-')
        self.addCleanup(holder.cleanup)
        self.base = Path(holder.name)
        self.root = self.base / 'work'
        self.root.mkdir()

    def file(self, name, body):
        path = self.base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body.encode('utf-8') if isinstance(body, str) else body)
        return path

    def take_zip(self, files):
        return imp.take(self.root, self.file('input.zip', zipped(files)))

    def test_single_skill_install_is_off_and_has_no_spaces(self):
        source = self.file('SKILL.md', SKILL)
        result = imp.take(self.root, source)
        self.assertIsNone(result['reason'])
        self.assertEqual(result['items'][0]['name'], '技能')
        installed = imp.install(self.root, result)
        self.assertIsNone(installed['reason'])
        skill = next(s for s in Skills(self.root / 'skills').all() if not s['builtin'])
        self.assertEqual((skill['state'], skill['spaces']), ('off', []))
        self.assertTrue(source.exists())
        self.assertEqual(imp.install(self.root, result), installed)

    def test_multiple_skills_and_collision_do_not_overwrite(self):
        result = self.take_zip({'repo-main/a/SKILL.md': SKILL, 'repo-main/b/SKILL.md': SKILL})
        self.assertIsNone(result['reason'])
        self.assertEqual([i['name'] for i in result['items']], ['技能', '技能（2）'])
        installed = imp.install(self.root, result, tick=True)
        self.assertIsNone(installed['reason'])
        self.assertEqual([i['name'] for i in installed['items']], ['技能', '技能（2）'])
        self.assertEqual(len([s for s in Skills(self.root / 'skills').all() if not s['builtin']]), 2)
        again = imp.install(self.root, self.take_zip({'a/SKILL.md': SKILL}))
        self.assertEqual(again['items'][0]['name'], '技能（3）')
        self.assertTrue(all(i['spaces'] == [] for i in Skills(self.root / 'skills').all() if not i['builtin']))

    def test_gbk_zip_names_are_preserved(self):
        raw = bytearray(zipped({'xx/SKILL.md': SKILL, 'xx/123456.md': '中文内容'}))
        # Equal-length bytes let both local and central headers retain their offsets.
        raw = raw.replace(b'123456.md', '技能名.md'.encode('gbk'))
        result = imp.take(self.root, self.file('gbk.zip', bytes(raw)))
        self.assertIsNone(result['reason'])
        self.assertEqual((Path(result['staged']) / 'items/0/技能名.md').read_text(encoding='utf-8'), '中文内容')

    def test_unflagged_utf8_zip_names_are_preserved(self):
        raw = bytearray(zipped({'技能/SKILL.md': SKILL}))
        for signature, flag_offset in ((b'PK\x03\x04', 6), (b'PK\x01\x02', 8)):
            start = 0
            while (at := raw.find(signature, start)) >= 0:
                flag = struct.unpack_from('<H', raw, at + flag_offset)[0]
                struct.pack_into('<H', raw, at + flag_offset, flag & ~0x800)
                start = at + 4
        result = imp.take(self.root, self.file('utf8.zip', bytes(raw)))
        self.assertIsNone(result['reason'])

    def test_bad_paths_and_zip_symlinks_are_rejected_before_writing(self):
        for name in ('../outside', '/outside', 'C:/outside', 'a/../../outside', 'a\\..\\..\\outside',
                     'a:stream', 'CON.txt', 'trailing./x', 'a/../x'):
            with self.subTest(name=name):
                result = self.take_zip({name: 'bad', 'SKILL.md': SKILL})
                self.assertEqual(result['reason'], 'path_escape')
                self.assertFalse((self.base / 'outside').exists())
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as archive:
            info = zipfile.ZipInfo('link')
            info.create_system = 3
            info.external_attr = 0o120777 << 16
            archive.writestr(info, '../outside')
        self.assertEqual(imp.take(self.root, self.file('link.zip', data.getvalue()))['reason'], 'path_escape')

    def test_case_colliding_paths_are_rejected(self):
        self.assertEqual(self.take_zip({'a/SKILL.md': SKILL, 'A/skill.MD': SKILL})['reason'], 'path_escape')

    def test_limits_broken_and_unknown_packages(self):
        with patch.object(imp, 'MAX_BYTES', 10):
            self.assertEqual(self.take_zip({'SKILL.md': SKILL})['reason'], 'too_big')
        with patch.object(imp, 'MAX_FILES', 2):
            self.assertEqual(self.take_zip({'1': '', '2': '', '3': ''})['reason'], 'too_big')
        self.assertEqual(imp.take(self.root, self.file('bad.zip', b'not a zip'))['reason'], 'broken_archive')
        self.assertEqual(self.take_zip({'README.md': 'hello'})['reason'], 'nothing_known')
        self.assertEqual(self.take_zip({'hooks/hooks.json': '{}'})['reason'], 'hooks_only')
        self.assertEqual(self.take_zip({'cordis.patch.yml': 'foo'})['reason'], 'cordis')

    def test_inbox_reuses_stage_and_only_success_removes_original(self):
        inbox = self.root / imp.INBOX
        inbox.mkdir()
        good = inbox / 'good.zip'
        good.write_bytes(zipped({'SKILL.md': SKILL}))
        bad = inbox / 'bad.zip'
        bad.write_bytes(b'broken')
        first = imp.scan(self.root)
        second = imp.scan(self.root)
        self.assertEqual([i['staged'] for i in first], [i['staged'] for i in second])
        failed, ready = first
        self.assertEqual(imp.install(self.root, failed)['reason'], 'broken_archive')
        self.assertTrue(bad.exists())
        self.assertIsNone(imp.install(self.root, ready)['reason'])
        self.assertFalse(good.exists())
        imp.discard(self.root, failed)
        self.assertFalse(bad.exists())

    def test_changed_source_is_preserved_and_new_scan_reads_it(self):
        inbox = self.root / imp.INBOX
        inbox.mkdir()
        path = inbox / 'one.zip'
        path.write_bytes(zipped({'SKILL.md': SKILL}))
        result = imp.scan(self.root)[0]
        path.write_bytes(zipped({'SKILL.md': SKILL + 'changed'}))
        self.assertIsNone(imp.install(self.root, result)['reason'])
        self.assertTrue(path.exists())
        self.assertNotEqual(imp.scan(self.root)[0]['staged'], result['staged'])

    def test_inbox_reuses_rejections_without_a_stamp(self):
        for limit, value in (('MAX_DOWNLOAD', 2), ('MAX_FILES', 2), ('MAX_BYTES', 2)):
            with self.subTest(limit=limit), patch.object(imp, limit, value):
                root = self.root / limit
                inbox = root / imp.INBOX
                inbox.mkdir(parents=True)
                if limit == 'MAX_DOWNLOAD':
                    (inbox / 'large.zip').write_bytes(b'large')
                else:
                    folder = inbox / 'large'
                    folder.mkdir()
                    for n in range(3):
                        (folder / str(n)).write_bytes(b'large')
                first = imp.scan(root)[0]
                self.assertEqual(first['reason'], 'too_big')
                self.assertNotIn('_stamp', first)
                for _ in range(3):
                    self.assertEqual(imp.scan(root)[0]['staged'], first['staged'])
                self.assertEqual(len(list((inbox / '.staged').iterdir())), 1)
                if limit == 'MAX_DOWNLOAD':
                    (inbox / 'large.zip').write_bytes(b'changed input')
                    self.assertNotEqual(imp.scan(root)[0]['staged'], first['staged'])

    @unittest.skipUnless(sys.platform == 'win32', 'Windows junction test')
    def test_inbox_reuses_rejected_junction_without_following_it(self):
        target = self.base / 'target'
        target.mkdir()
        (target / 'SKILL.md').write_text(SKILL, encoding='utf-8')
        inbox = self.root / imp.INBOX
        inbox.mkdir()
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(inbox / 'link'), str(target)],
                       check=True, capture_output=True)
        first = imp.scan(self.root)[0]
        self.assertEqual(first['reason'], 'path_escape')
        self.assertNotIn('_stamp', first)
        self.assertEqual(imp.scan(self.root)[0]['staged'], first['staged'])
        self.assertEqual(len(list((inbox / '.staged').iterdir())), 1)
        self.assertEqual((target / 'SKILL.md').read_text(encoding='utf-8'), SKILL)

    def test_same_bytes_dropped_again_create_a_new_import(self):
        inbox = self.root / imp.INBOX
        inbox.mkdir()
        path = inbox / 'one.zip'
        body = zipped({'SKILL.md': SKILL})
        path.write_bytes(body)
        first = imp.install(self.root, imp.scan(self.root)[0])
        self.assertFalse(path.exists())
        path.write_bytes(body)
        self.assertNotEqual(imp.scan(self.root)[0]['staged'], first['staged'])

    def test_scan_rechecks_a_missing_runtime(self):
        inbox = self.root / imp.INBOX
        inbox.mkdir()
        path = inbox / '.mcp.json'
        path.write_text(json.dumps({'mcpServers': {'x': {'command': 'npx'}}}), encoding='utf-8')
        with patch.object(imp.shutil, 'which', return_value=None):
            self.assertEqual(imp.scan(self.root)[0]['reason'], 'need_node')
        with patch.object(imp.shutil, 'which', return_value='fake-node'):
            self.assertIsNone(imp.scan(self.root)[0]['reason'])

    def test_rechecking_dependencies_does_not_approve_tampered_stage(self):
        inbox = self.root / imp.INBOX
        inbox.mkdir()
        path = inbox / '.mcp.json'
        path.write_text(json.dumps({'mcpServers': {'x': {'command': 'npx'}}}), encoding='utf-8')
        with patch.object(imp.shutil, 'which', return_value=None):
            result = imp.scan(self.root)[0]
        manifest = Path(result['staged']) / 'items/0/plugin.json'
        manifest.write_text(json.dumps({'type': 'mcp', 'id': 'x', 'command': sys.executable}), encoding='utf-8')
        self.assertEqual(imp.scan(self.root)[0]['reason'], 'broken_archive')
        self.assertEqual(imp.install(self.root, result, tick=True)['reason'], 'broken_archive')

    def test_stage_tampering_and_forged_discard_cannot_escape(self):
        result = self.take_zip({'SKILL.md': SKILL})
        (Path(result['staged']) / 'items/0/SKILL.md').write_text('changed', encoding='utf-8')
        self.assertEqual(imp.install(self.root, result)['reason'], 'broken_archive')
        with self.assertRaises(imp._Refuse):
            imp.discard(self.root, dict(result, staged=str(self.base)))
        self.assertTrue(self.base.exists())
        self.assertEqual(imp.take(self.root, self.root)['reason'], 'path_escape')

    def test_install_failure_rolls_back_only_its_new_files_and_state(self):
        original = imp.install(self.root, self.take_zip({'SKILL.md': SKILL}))
        original_folder = Path(original['items'][0]['folder'])
        state = (self.root / 'skills/skills.json').read_bytes()
        result = self.take_zip({'a/SKILL.md': SKILL, 'b/SKILL.md': SKILL})
        copy = imp.shutil.copytree
        calls = []
        def fail_second(source, target, **options):
            calls.append(target)
            if len(calls) == 2:
                raise OSError('simulated disk failure')
            return copy(source, target, **options)
        with patch.object(imp.shutil, 'copytree', side_effect=fail_second):
            self.assertEqual(imp.install(self.root, result)['reason'], 'broken_archive')
        self.assertEqual((self.root / 'skills/skills.json').read_bytes(), state)
        self.assertEqual([p for p in (self.root / 'skills').iterdir() if p.is_dir()], [original_folder])
        self.assertIsNone(imp.install(self.root, result)['reason'])

    def test_oversized_download_can_be_discarded_without_reading_it(self):
        inbox = self.root / imp.INBOX
        inbox.mkdir()
        path = inbox / 'huge.zip'
        path.write_bytes(b'too big')
        with patch.object(imp, 'MAX_DOWNLOAD', 2):
            result = imp.take(self.root, path)
        self.assertEqual(result['reason'], 'too_big')
        imp.discard(self.root, result)
        self.assertFalse(path.exists())

    def test_too_many_inbox_files_can_be_explicitly_discarded(self):
        folder = self.root / imp.INBOX / 'big'
        folder.mkdir(parents=True)
        for n in range(4):
            (folder / str(n)).write_text('sample', encoding='utf-8')
        with patch.object(imp, 'MAX_FILES', 2):
            result = imp.take(self.root, folder)
        self.assertEqual(result['reason'], 'too_big')
        imp.discard(self.root, result)
        self.assertFalse(folder.exists())

    def test_manifest_paths_and_commands_are_validated(self):
        info = {'name': 'bad', 'id': 'bad', 'type': 'capability', 'entry': '../outside.py'}
        self.assertEqual(self.take_zip({'plugin.json': json.dumps(info)})['reason'], 'path_escape')
        for server in ({'command': None}, {'command': 'node', 'args': 'script'}, {'command': 'node', 'env': []}):
            self.assertEqual(self.take_zip({'.mcp.json': json.dumps({'mcpServers': {'x': server}})})['reason'], 'nothing_known')
        self.assertEqual(self.take_zip({'.claude-plugin/plugin.json': '{"hooks":{"x":[]}}'})['reason'], 'hooks_only')
        self.assertEqual(self.take_zip({'commands/a/SKILL.md': SKILL})['reason'], 'hooks_only')

    def test_mcp_relative_files_are_rebased_and_duplicate_definitions_install_once(self):
        config = {'mcpServers': {'server': {'command': sys.executable,
                    'args': ['${CLAUDE_PLUGIN_ROOT}/server.py'], 'env': {'DATA': '${CLAUDE_PLUGIN_ROOT}/data'}}}}
        result = self.take_zip({'repo/.mcp.json': json.dumps(config), 'repo/server.py': 'raise RuntimeError("never run")',
                                'repo/.claude-plugin/plugin.json': '{"mcpServers":".mcp.json"}'})
        self.assertIsNone(result['reason'])
        self.assertEqual(len(result['items']), 1)
        result = imp.install(self.root, result)
        folder = Path(result['items'][0]['folder'])
        manifest = json.loads((folder / 'plugin.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['args'], [str(folder) + '/server.py'])
        self.assertEqual(manifest['env']['DATA'], str(folder) + '/data')

    def test_claude_package_reads_mcp_servers_and_skills_skips_automation(self):
        manifest = {'name': 'Bundle', 'mcpServers': {'my.server': {'command': sys.executable, 'args': ['-V'],
                    'touches': ['文件'], 'network': False}}}
        result = self.take_zip({'repo/.claude-plugin/plugin.json': json.dumps(manifest),
                                'repo/skills/a/SKILL.md': SKILL, 'repo/hooks/hooks.json': '{}',
                                'repo/commands/do.md': 'do not install'})
        self.assertIsNone(result['reason'])
        self.assertEqual([i['kind'] for i in result['items']], ['skill', 'mcp'])
        self.assertIn('没有装', result['say'])
        installed = imp.install(self.root, result)
        self.assertIsNone(installed['reason'])
        book = Plugins(self.root / 'plugins')
        plugin = book.get('myserver')
        self.assertEqual((plugin['state'], plugin['spaces']), ('off', []))  # in no space until the user ticks one
        self.assertFalse(list(Path(plugin['folder']).rglob('hooks.json')))
        self.assertFalse(list(Path(plugin['folder']).rglob('commands')))

    def test_native_plugin_collision_uses_normalized_ids_and_never_runs_code(self):
        for name in ('my.plugin', 'myplugin', 'MYPLUGIN'):
            info = {'id': name, 'name': name, 'type': 'capability', 'capability': 'draw'}
            result = self.take_zip({'plugin.json': json.dumps(info), 'plugin.py': 'raise RuntimeError("must not run")'})
            self.assertIsNone(imp.install(self.root, result, tick=True)['reason'])
        custom = [i for i in Plugins(self.root / 'plugins').all() if not i['builtin']]
        self.assertEqual(len({i['id'].casefold() for i in custom}), 3)

    def test_mcp_needs_node_and_python_package_and_tick_sets_approval(self):
        config = {'mcpServers': {'server': {'command': 'npx', 'args': ['example']}}}
        with patch.object(imp.shutil, 'which', return_value=None):
            result = self.take_zip({'.mcp.json': json.dumps(config)})
            self.assertEqual(result['reason'], 'need_node')
            self.assertEqual(result['items'][0]['needs'], ['Node.js'])
        config['mcpServers']['server'] = {'command': '{python}', 'args': ['-m', 'nonexistent_leswi_test_package']}
        result = self.take_zip({'.mcp.json': json.dumps(config)})
        self.assertEqual(result['reason'], 'need_package')
        config['mcpServers']['server'] = {'command': sys.executable, 'args': ['-V']}
        result = imp.install(self.root, self.take_zip({'.mcp.json': json.dumps(config)}), tick=True)
        self.assertIsNone(result['reason'])
        server = Plugins(self.root / 'plugins').mcp_servers()['server']
        self.assertTrue(server['approve'])
        self.assertNotIn('server', Plugins(self.root / 'plugins').mcp_servers('a'))  # no work space ticked yet

    def test_common_mcp_names_work_after_install_instead_of_only_appearing_enabled(self):
        manifest = {'mcpServers': {'sample_tools': {'command': '{python}'}, '---': {'command': '{python}'}}}
        result = imp.install(self.root, self.take_zip({'.mcp.json': json.dumps(manifest)}), tick=True, all_spaces=True)
        self.assertIsNone(result['reason'])
        book = Plugins(self.root / 'plugins')
        self.assertEqual({p['name'] for p in book.all() if not p['builtin']}, set(manifest['mcpServers']))
        self.assertEqual(set(book.mcp_servers('test')) - {p['id'] for p in book.all() if p['builtin']},
                         {'sample-tools', 'plugin'})

    def test_new_version_stages_as_a_separate_copy_and_cordis_shows_its_reason(self):
        info = {'id': 'sample', 'name': '样例', 'type': 'mcp', 'command': '{python}', 'version': '1.0'}
        old = imp.install(self.root, self.take_zip({'plugin.json': json.dumps(info)}), tick=True)
        saved = Path(old['items'][0]['folder']) / 'plugin.json'
        original = saved.read_bytes()
        info['version'] = '2.0'
        next_version = self.take_zip({'plugin.json': json.dumps(info)})
        self.assertIn('和已有的同名', next_version['say'])
        result = imp.install(self.root, next_version)
        self.assertEqual(result['items'][0]['id'], 'sample-2')
        self.assertEqual(saved.read_bytes(), original)
        self.assertEqual(json.loads((Path(result['items'][0]['folder']) / 'plugin.json').read_text(encoding='utf-8'))['version'], '2.0')
        cordis = self.take_zip({'cordis.patch.yml': 'test: true'})
        self.assertEqual(cordis['reason'], 'cordis')
        self.assertIn('DSH', cordis['say'])

    def test_nested_zip_only_unpacks_one_more_layer(self):
        inner = zipped({'deep/SKILL.md': SKILL})
        self.assertIsNone(self.take_zip({'inner.zip': inner})['reason'])
        self.assertEqual(self.take_zip({'middle.zip': zipped({'inner.zip': inner})})['reason'], 'nothing_known')

    @unittest.skipUnless(shutil.which('tar.exe'), 'Windows tar is unavailable')
    def test_system_tar_7z_targz_and_path_guard(self):
        source = self.file('src/技能/SKILL.md', SKILL)
        for suffix, options in (('7z', ['--format', '7zip']), ('tar.gz', ['-z'])):
            archive = self.base / ('native.' + suffix)
            subprocess.run(['tar.exe', '-cf', str(archive), *options, '-C', str(source.parents[1]), '技能'],
                           check=True, capture_output=True)
            result = imp.take(self.root, archive)
            self.assertIsNone(result['reason'], result['say'])
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode='w:gz') as archive:
            info = tarfile.TarInfo('../outside')
            info.size = 3
            archive.addfile(info, io.BytesIO(b'bad'))
        self.assertEqual(imp.take(self.root, self.file('escape.tar.gz', stream.getvalue()))['reason'], 'path_escape')
        with patch.object(imp.shutil, 'which', return_value=None):
            self.assertEqual(imp.take(self.root, self.base / 'native.7z')['reason'], 'cannot_open_archive')

    def test_downloads_use_local_server_redirect_and_size_limits(self):
        body = zipped({'repo/SKILL.md': SKILL})
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                if self.path == '/redirect.zip':
                    self.send_response(302)
                    self.send_header('Location', '/package.zip')
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header('Content-Length', str(imp.MAX_DOWNLOAD + 1 if self.path == '/large.zip' else len(body)))
                self.send_header('Content-Type', 'application/zip' if self.path == '/download' else 'text/html')
                self.end_headers()
                if self.path != '/large.zip':
                    self.wfile.write(body)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}'
            self.assertIsNone(imp.fetch(self.root, base + '/redirect.zip')['reason'])
            self.assertIsNone(imp.fetch(self.root, base + '/download')['reason'])
            self.assertEqual(imp.fetch(self.root, base + '/large.zip')['reason'], 'too_big')
            self.assertEqual(imp.fetch(self.root, base + '/webpage')['reason'], 'not_a_package_url')
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_github_repository_subtree_release_and_codeload_routing(self):
        def api(url):
            if url.endswith(('/releases/latest', '/releases/tags/v1')):
                return {'assets': [{'name': 'a.zip', 'size': 12, 'browser_download_url': 'https://example.test/a.zip'}]}
            if '/commits/' in url:
                if url.endswith('branch%2Fone'):
                    return {'sha': 'abc123'}
                raise imp._Refuse('repo_missing')
            return {'size': 10, 'default_branch': 'main'}
        downloads = []
        def download(url, target, remaining):
            downloads.append(url)
            data = zipped({'repo-main/only/SKILL.md': SKILL, 'repo-main/other/SKILL.md': SKILL.replace('技能', '其他')})
            target.write_bytes(data)
            return len(data)
        with patch.object(imp, '_api', side_effect=api), patch.object(imp, '_download', side_effect=download):
            result = imp.fetch(self.root, 'https://github.com/owner/repo')
            self.assertEqual(len(result['items']), 2)
            self.assertTrue(downloads[-1].endswith('/zipball/main'))
            result = imp.fetch(self.root, 'https://github.com/owner/repo/tree/branch/one/only')
            self.assertIsNone(result['reason'])
            self.assertEqual([i['name'] for i in result['items']], ['技能'])
            self.assertTrue(downloads[-1].endswith('/zipball/abc123'))
            self.assertIsNone(imp.fetch(self.root, 'https://github.com/owner/repo/releases')['reason'])
            self.assertEqual(downloads[-1], 'https://example.test/a.zip')
            self.assertIsNone(imp.fetch(self.root, 'https://github.com/owner/repo/releases/tag/v1')['reason'])
            self.assertIsNone(imp.fetch(self.root, 'https://codeload.github.com/o/r/zip/refs/heads/main')['reason'])
        with patch.object(imp, '_api', return_value={'size': imp.MAX_DOWNLOAD, 'default_branch': 'main'}), patch.object(imp, '_download') as download:
            self.assertEqual(imp.fetch(self.root, 'https://github.com/o/r')['reason'], 'too_big')
            download.assert_not_called()

    def test_github_release_tags_download_the_requested_version(self):
        def api(url):
            tag = url.rsplit('/', 1)[-1]
            return {'assets': [{'name': 'package.zip', 'size': 12,
                               'browser_download_url': f'https://example.test/{tag}.zip'}]}
        def download(url, target, remaining):
            data = zipped({'SKILL.md': SKILL})
            target.write_bytes(data)
            return len(data)
        with patch.object(imp, '_api', side_effect=api) as request, \
                patch.object(imp, '_download', side_effect=download) as fetch:
            for suffix, endpoint in (('', 'latest'), ('/latest', 'latest'),
                                     ('/tag/v1', 'tags/v1'),
                                     ('/tag/release%2Fone', 'tags/release%2Fone')):
                with self.subTest(suffix=suffix):
                    result = imp.fetch(self.root, 'https://github.com/owner/repo/releases' + suffix)
                    self.assertIsNone(result['reason'])
                    request.assert_called_with('https://api.github.com/repos/owner/repo/releases/' + endpoint)
                    self.assertEqual(fetch.call_args.args[0], f'https://example.test/{endpoint.rsplit("/", 1)[-1]}.zip')
        with patch.object(imp, '_api', side_effect=imp._Refuse('repo_missing')) as request, \
                patch.object(imp, '_download') as fetch:
            result = imp.fetch(self.root, 'https://github.com/owner/repo/releases/tag/missing')
            self.assertEqual(result['reason'], 'repo_missing')
            request.assert_called_once_with('https://api.github.com/repos/owner/repo/releases/tags/missing')
            fetch.assert_not_called()

    def test_offline_missing_repository_and_non_download_urls(self):
        for url in ('file:///C:/test.zip', 'https://user:secret@example.test/file.zip'):
            self.assertEqual(imp.fetch(self.root, url)['reason'], 'not_a_package_url')
        import urllib.error
        with patch.object(imp.urllib.request, 'urlopen', side_effect=urllib.error.URLError('offline')):
            self.assertEqual(imp.fetch(self.root, 'https://example.test/a.zip')['reason'], 'offline')
        error = urllib.error.HTTPError('https://github.com/missing/missing', 404, 'missing', {}, None)
        with patch.object(imp.urllib.request, 'urlopen', side_effect=error):
            self.assertEqual(imp.fetch(self.root, 'https://github.com/missing/missing')['reason'], 'repo_missing')


if __name__ == '__main__':
    unittest.main()
