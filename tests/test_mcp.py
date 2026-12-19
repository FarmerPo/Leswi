"""The members' shared MCP plugins (user 2026-11-06): one list, each shell gets it in its own form; DeepSeek and GPT
reach them through Leswi's loop (mcp_client.Bridge). The bridge tests start a real tiny plugin (fake_mcp_server.py)
with the official SDK from runtime/vendor-mcp, and are skipped where that folder is not installed."""
import json
import os
import pathlib
import queue
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from memorynet import mcp_list
from memorynet.connectors import CLIConnector
from memorynet.paths import runtime_dir
from tests.test_build import Base

VENDOR = runtime_dir() / 'vendor-mcp'
FAKE = str(pathlib.Path(__file__).with_name('fake_mcp_server.py'))


def entry(**over):
    e = {'command': sys.executable, 'args': ['-B', FAKE, str(VENDOR)], 'env': {}, 'approve': True, 'when': 'work',
         'tools': [], 'note': ''}
    e.update(over)
    return e


def write_old(servers, root):
    """The old hand-written mcp.json (Leswi never writes it; new servers are mcp plugins)."""
    (root / mcp_list.FILE).write_text(json.dumps({'servers': servers}), encoding='utf-8')


class ListTests(unittest.TestCase):
    def test_load_save_and_which_rounds(self):
        root = pathlib.Path(tempfile.mkdtemp(prefix='leswi-mcp-'))
        self.assertEqual(mcp_list.load(root), {})  # nothing listed: no plugins, never an error
        write_old({'web': entry(when='always'), 'shop': entry()}, root)
        servers = mcp_list.load(root)
        self.assertEqual(set(mcp_list.wanted(servers, work=False)), {'web'})
        self.assertEqual(set(mcp_list.wanted(servers, work=True)), {'web', 'shop'})
        (root / mcp_list.FILE).write_text('{broken', encoding='utf-8')
        self.assertEqual(mcp_list.load(root), {})

    def test_an_entry_for_some_members_and_the_python_and_leswi_places(self):
        root = pathlib.Path(tempfile.mkdtemp(prefix='leswi-mcp-'))
        write_old({'search': {'command': '{python}', 'args': ['{leswi}/pyplugin.py', 'x'], 'when': 'always',
                                  'members': ['deepseek']}}, root)
        servers = mcp_list.load(root)
        self.assertTrue(servers['search']['command'].lower().endswith('python.exe') or os.name != 'nt')
        self.assertTrue(pathlib.Path(servers['search']['args'][0]).is_file())  # Leswi's own pyplugin.py
        self.assertEqual(set(mcp_list.wanted(servers, work=False, member='deepseek')), {'search'})
        self.assertEqual(mcp_list.wanted(servers, work=True, member='claude'), {})

    def test_codex_has_her_own_web_search_except_when_drawing(self):
        codex = CLIConnector('codex')
        self.assertIn("web_search='live'", codex.args('o'))
        self.assertNotIn("web_search='live'", codex.args('o', draw=True))

    def test_claude_gets_a_config_file_and_only_approved_tools_unasked(self):
        folder = pathlib.Path(tempfile.mkdtemp(prefix='leswi-mcp-'))
        claude = CLIConnector('claude')
        claude.mcp_servers = {'web': entry(tools=['browser_navigate']), 'ask': entry(approve=False)}
        args = claude.args(str(folder / 'last.txt'), read=str(folder))
        config = json.loads((folder / 'leswi-mcp.json').read_text(encoding='utf-8'))
        self.assertEqual(set(config['mcpServers']), {'web', 'ask'})
        self.assertIn('--strict-mcp-config', args)
        allowed = args[args.index('--allowedTools') + 1]
        self.assertIn('mcp__web__browser_navigate', allowed)
        self.assertNotIn('mcp__ask', allowed)
        self.assertIn('Read', allowed)  # her own read tools are still pre-allowed

    def test_codex_gets_settings_and_drawing_gets_none(self):
        codex = CLIConnector('codex')
        codex.mcp_servers = {'web': entry(tools=['browser_navigate', 'browser_evaluate'])}
        args = ' '.join(codex.args('o'))
        self.assertIn("mcp_servers.web.default_tools_approval_mode='approve'", args)
        self.assertIn("mcp_servers.web.enabled_tools=['browser_navigate','browser_evaluate']", args)
        self.assertNotIn('mcp_servers', ' '.join(codex.args('o', draw=True)))
        codex.mcp_servers = {}
        self.assertNotIn('mcp_servers', ' '.join(codex.args('o')))


class PluginTests(unittest.TestCase):
    """MCP servers as plugins (plan step 2): approved like any plugin, read again for every round."""

    def setUp(self):
        from memorynet.plugins import Plugins
        self.root = pathlib.Path(tempfile.mkdtemp(prefix='leswi-mcp-'))
        self.folder = self.root / 'plugins' / 'fake'
        self.folder.mkdir(parents=True)
        self.write(entry(when='always', id='fake', name='假插件', type='mcp'))
        self.plugins = Plugins(self.root / 'plugins', builtin=self.root / 'none')

    def write(self, info):
        (self.folder / 'plugin.json').write_text(json.dumps(info, ensure_ascii=False), encoding='utf-8')
        if hasattr(self, 'plugins'):
            self.plugins._listed = (0.0, None)  # look again now, not after LIST_SECONDS

    def servers(self, work=False, member='deepseek'):
        from types import SimpleNamespace
        from memorynet.groupchat import GroupChat
        return GroupChat.mcp_servers_for(SimpleNamespace(mcp_root=self.root, plugins=self.plugins), work, member)

    def test_only_after_approval_and_off_at_once(self):
        listed = self.plugins.get('fake')
        self.assertEqual((listed['type'], listed['state'], listed['problem']), ('mcp', 'pending', ''))
        self.assertEqual(self.servers(), {})  # added, not approved yet
        self.plugins.set_state('fake', True)
        self.assertEqual(set(self.servers()), {'fake'})
        self.assertEqual(self.plugins.loaded, {})  # never loaded as code
        self.plugins.set_state('fake', False)
        self.assertEqual(self.servers(), {})  # the next round already has it gone, no restart

    def test_godot_chat_can_only_read_editor_state_and_work_gets_the_original_server(self):
        from memorynet.groupchat import GroupChat

        fake_server = (
            'import json,sys\n'
            'for line in sys.stdin:\n'
            ' p=json.loads(line); m=p["method"]; n=p.get("params",{}).get("name")\n'
            ' r={"tools":[{"name":"editor_state"},{"name":"node_create"}]} if m=="tools/list" else {"called":n}\n'
            ' print(json.dumps(dict(jsonrpc="2.0",id=p["id"],result=r)),flush=True)\n'
        )
        for pid in ('godot-ai', 'playwright'):
            folder = self.root / 'plugins' / pid
            folder.mkdir()
            manifest = entry(when='work', id=pid, name=pid, type='mcp', args=['-c', fake_server])
            (folder / 'plugin.json').write_text(json.dumps(manifest), encoding='utf-8')
            self.plugins.set_state(pid, True)
        chat = SimpleNamespace(mcp_root=self.root, plugins=self.plugins)
        select = GroupChat.mcp_servers_for
        self.assertEqual(select(chat, False, 'claude'), {})
        self.assertEqual(select(chat, True, 'claude')['godot-ai']['args'], ['-c', fake_server])
        self.assertIn('playwright', select(chat, True, 'claude'))
        chat_servers = select(chat, False, 'claude', editor_read=True)
        self.assertEqual(set(chat_servers), {'godot-ai'})
        server = chat_servers['godot-ai']
        self.assertEqual(server['tools'], ['editor_state'])
        with subprocess.Popen([server['command'], *server['args']], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True, encoding='utf-8') as proc:
            replies = queue.Queue()
            def collect():
                for line in proc.stdout:
                    replies.put(json.loads(line))
            threading.Thread(target=collect, daemon=True).start()
            try:
                for i, (method, params, expected) in enumerate((
                    ('tools/list', {}, {'tools': [{'name': 'editor_state'}]}),
                    ('tools/call', {'name': 'node_create'}, None),
                    ('tools/call', {'name': 'editor_state'}, {'called': 'editor_state'}),
                )):
                    proc.stdin.write(json.dumps(dict(jsonrpc='2.0', id=i, method=method, params=params)) + '\n')
                    proc.stdin.flush()
                    reply = replies.get(timeout=10)
                    self.assertEqual(reply['id'], i)
                    if expected is None:
                        self.assertEqual(reply['error']['code'], -32601)
                    else:
                        self.assertEqual(reply['result'], expected)
            finally:
                proc.stdin.close()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()

    def test_godot_chat_returns_start_failure_to_the_member(self):
        wrapper = mcp_list.godot_editor_read(entry())
        tool = {'name': 'editor_state'}
        requests = (
            {'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-03-26'}},
            {'method': 'notifications/initialized'},
            {'id': 2, 'method': 'tools/list'},
            {'id': 3, 'method': 'tools/call', 'params': tool},
        )
        fake_error = 'PORT_OCCUPIED: fake Godot port 8000'
        fake_key = 'sk-ant-' + 'z' * 30
        failed = ('import subprocess,sys; sys.stdin.readline(); '
                  f'print({(fake_error + " " + fake_key)!r}, file=sys.stderr, flush=True); '
                  'subprocess.Popen([sys.executable,"-c","import time; time.sleep(12)"],close_fds=False); sys.exit(7)')
        hanging = 'import sys,time; sys.stdin.readline(); time.sleep(12)'
        python, script = wrapper['command'], wrapper['args'][1]
        short_timeout = ('from memorynet import mcp_editor_read as m; import sys; '
                         'm.START_TIMEOUT=1; m.main(sys.argv[1:])')
        for argv, expected in (
            ([python, '-B', script, python, '-c', failed], fake_error),
            ([python, '-B', script, str(self.root / 'missing-godot-exe')], 'missing-godot-exe'),
            ([python, '-B', '-c', short_timeout, python, '-c', hanging], '1 秒内未收到插件回复'),
        ):
            with self.subTest(expected=expected):
                result = subprocess.run(argv, input=''.join(json.dumps(dict(r, jsonrpc='2.0')) + '\n' for r in requests),
                                        text=True, encoding='utf-8', capture_output=True, timeout=10, check=True)
                initialized, listed, answer = [json.loads(line)['result'] for line in result.stdout.splitlines()]
                self.assertEqual(initialized['protocolVersion'], '2025-03-26')
                [offered] = listed['tools']
                self.assertEqual(offered['name'], 'editor_state')
                self.assertIn('调用会返回原因', offered['description'])
                self.assertTrue(answer['isError'])
                self.assertIn(expected, answer['content'][0]['text'])
                self.assertNotIn(fake_key, result.stdout)

    def test_a_tool_plugin_is_ticked_per_work_space(self):
        """User decision 2026-11-17, as skills: ticked for A, only A's rounds start it; never ticked (older ones),
        every space; none ticked, no space; the life area keeps every one that is on."""
        from types import SimpleNamespace
        from memorynet import web_plugins
        from memorynet.groupchat import GroupChat
        def servers(space, life=False):
            chat = SimpleNamespace(mcp_root=self.root, plugins=self.plugins, spaces=True, space_id=space, in_life=lambda: life)
            return set(GroupChat.mcp_servers_for(chat, False, 'deepseek'))
        self.plugins.set_state('fake', True)
        self.assertIsNone(self.plugins.get('fake')['spaces'])
        self.assertEqual((servers('a'), servers('b')), ({'fake'}, {'fake'}))
        chat = SimpleNamespace(mcp_root=None, plugins=self.plugins, label=lambda m: m)
        app = SimpleNamespace(chat=chat, settings=lambda: 'settings')
        self.assertEqual(web_plugins.act(app, 'plugin_spaces', {'id': 'fake', 'spaces': ['a']}), 'settings')
        self.assertEqual(next(p for p in web_plugins.listing(chat) if p['id'] == 'fake')['spaces'], ['a'])
        self.assertEqual((servers('a'), servers('b'), servers('life', life=True)), ({'fake'}, set(), {'fake'}))
        self.plugins.set_spaces('fake', [])
        self.assertEqual(servers('a'), set())
        self.assertEqual(self.plugins.get('fake')['state'], 'on')  # its own tick is a separate thing
        self.plugins.set_spaces('fake', ['a', 'b'])
        self.assertEqual(servers('b'), {'fake'})
        with self.assertRaises(KeyError):
            self.plugins.set_spaces('none', ['a'])

    def test_changed_after_approval_is_not_started(self):
        self.plugins.set_state('fake', True)
        self.write(entry(when='always', id='fake', name='假插件', type='mcp', command='something-else'))
        self.assertEqual(self.servers(), {})

    def test_without_a_command_it_says_so(self):
        self.write({'id': 'fake', 'name': '假插件', 'type': 'mcp'})
        self.assertIn('command', self.plugins.get('fake')['problem'])

    def test_the_old_list_still_counts_and_a_plugin_takes_its_name(self):
        write_old({'fake': entry(when='always', command='old'), 'web': entry(when='always')}, self.root)
        self.assertEqual(set(self.servers()), {'fake', 'web'})
        self.assertEqual(self.servers()['fake']['command'], 'old')
        self.plugins.set_state('fake', True)
        self.assertEqual(self.servers()['fake']['command'], sys.executable)
        self.assertEqual(self.servers(work=False, member='claude').keys(), {'fake', 'web'})
        self.plugins.set_state('fake', False)  # turned off by the user: the old entry of that name does not come back
        self.assertEqual(set(self.servers()), {'web'})

    def test_an_old_entry_moves_into_a_plugin_as_written_and_can_be_turned_off(self):
        from types import SimpleNamespace
        from memorynet import web_plugins
        write_old({'web': dict(entry(when='always'), command='{python}', note='网页搜索')}, self.root)
        chat = SimpleNamespace(mcp_root=self.root, plugins=self.plugins)
        old = [p for p in web_plugins.listing(chat) if p.get('old')]
        self.assertEqual([(p['id'], p['description'], p['state']) for p in old], [('web', '网页搜索', 'on')])
        app = SimpleNamespace(chat=chat, settings=lambda: 'settings')
        self.assertEqual(web_plugins.act(app, 'plugin_adopt', {'id': 'web'}), 'settings')
        moved = json.loads((self.root / 'plugins' / 'web' / 'plugin.json').read_text(encoding='utf-8'))
        self.assertEqual((moved['command'], moved['type']), ('{python}', 'mcp'))  # expanded only when a round runs it
        self.assertTrue(mcp_list.path(self.root).is_file())  # the old file is left as it was
        self.assertEqual([p['id'] for p in web_plugins.listing(chat) if p['id'] == 'web'], ['web'])  # shown once
        self.assertEqual(self.plugins.get('web')['state'], 'on')
        self.assertIn('web', self.servers())
        self.plugins.set_state('web', False)
        self.assertNotIn('web', self.servers())
        with self.assertRaises(ValueError):
            web_plugins.act(app, 'plugin_adopt', {'id': 'web'})
        self.assertIsNone(web_plugins.act(app, 'not_a_plugin_action', {}))

    def test_the_first_tick_says_what_it_is_once_and_a_change_says_it_again(self):
        """Plan step 3: one tick per row; the box comes from Leswi's lines, missing fields are said as missing."""
        from types import SimpleNamespace
        from memorynet import web_plugins
        chat = SimpleNamespace(mcp_root=None, plugins=self.plugins, label=lambda m: {'deepseek': 'DeepSeek'}.get(m, m))
        row = lambda: next(p for p in web_plugins.listing(chat) if p['id'] == 'fake')
        lines = row()['explain']
        self.assertEqual(lines[0], '这个插件会在你的电脑上运行。')
        self.assertIn('会碰：这个插件没说会碰什么', lines)
        self.assertIn('要不要联网：这个插件没说要不要联网，按会联网对待', lines)
        self.assertIn('给这些成员用：所有成员', lines)
        self.assertTrue(lines[-1].startswith('推荐清单：不在'))
        app = SimpleNamespace(chat=chat, settings=lambda: 'settings', open_life=lambda: None,
                              refresh_companions=lambda: None, space_lock=threading.RLock())
        web_plugins.act(app, 'plugin_state', {'id': 'fake', 'on': True})
        kept = json.loads((self.root / 'plugins' / 'plugins.json').read_text(encoding='utf-8'))['fake']
        self.assertEqual(kept['by'], 'user')  # who ticked it, when, and the digest it was ticked at
        self.assertTrue(kept['at'] and kept['hash'])
        self.assertIsNone(row()['explain'])
        web_plugins.act(app, 'plugin_state', {'id': 'fake', 'on': False})
        self.assertIsNone(row()['explain'])  # ticked again as it is: nothing asked
        self.write(entry(when='always', id='fake', name='假插件', type='mcp', members=['deepseek'],
                         touches=['读你选的文件夹'], network=False))
        p = row()
        self.assertTrue(p['changed'])
        self.assertEqual(p['explain'][0], '它的内容改过了，和你上次勾的时候不一样。')
        self.assertIn('会碰：读你选的文件夹', p['explain'])
        self.assertIn('要不要联网：不要', p['explain'])
        self.assertIn('给这些成员用：DeepSeek', p['explain'])

    def test_a_ticked_plugin_runs_its_tools_unasked_in_claude_and_codex(self):
        self.write(entry(when='always', id='fake', name='假插件', type='mcp', approve=False))
        self.plugins.set_state('fake', True)
        servers = self.servers()
        self.assertTrue(servers['fake']['approve'])
        self.assertIn("mcp_servers.fake.default_tools_approval_mode='approve'", mcp_list.codex_args(servers))
        self.assertEqual(mcp_list.claude_args(servers, self.root)[1], ['mcp__fake'])

    def test_the_user_picks_which_tools_a_plugin_hands_out(self):
        """User decision 2026-11-17: under a ticked tool plugin, a tick per tool. Only the kept ones reach any
        member; none kept, the plugin is not started; Claude has the rest taken away (she runs unasked at max power)."""
        from types import SimpleNamespace
        from memorynet import web_plugins
        self.plugins.set_state('fake', True)
        cache = self.root / mcp_list.CACHE
        e = self.plugins.mcp_entry(self.plugins.get('fake'))
        chat = SimpleNamespace(mcp_root=self.root, plugins=self.plugins, label=lambda m: m)
        app = SimpleNamespace(chat=chat, settings=lambda: 'settings')
        row = lambda: next(p for p in web_plugins.listing(chat) if p['id'] == 'fake')
        self.assertIsNone(row()['tools'])  # never started here: nothing to pick yet, the page offers a look
        cache.write_text(json.dumps({mcp_list.cache_key(e): [
            {'name': 'echo', 'description': 'Say it back. More words.'}, {'name': 'picture', 'description': ''},
            {'name': 'run_script', 'description': '执行脚本。很危险'}]}), encoding='utf-8')
        self.assertEqual([t['name'] for t in row()['tools']], ['echo', 'picture', 'run_script'])
        self.assertEqual(row()['tools'][2]['description'], '执行脚本')
        self.assertIsNone(row()['picked'])
        self.assertEqual(self.servers()['fake']['tools'], [])  # never picked: all of them
        self.assertEqual(web_plugins.act(app, 'plugin_tools', {'id': 'fake', 'tools': ['echo', 'picture']}), 'settings')
        self.assertEqual(row()['picked'], ['echo', 'picture'])
        servers = self.servers()
        self.assertEqual(servers['fake']['tools'], ['echo', 'picture'])
        self.assertIn("mcp_servers.fake.enabled_tools=['echo','picture']", mcp_list.codex_args(servers))
        args, allowed = mcp_list.claude_args(servers, self.root, cache)
        self.assertEqual(allowed, ['mcp__fake__echo', 'mcp__fake__picture'])
        self.assertEqual(args[args.index('--disallowedTools') + 1], 'mcp__fake__run_script')
        self.assertNotIn('--disallowedTools', mcp_list.claude_args(servers, self.root)[0])  # nothing known, nothing to take
        web_plugins.act(app, 'plugin_tools', {'id': 'fake', 'tools': []})
        self.assertEqual(self.servers(), {})  # none kept: not started at all
        self.assertEqual(self.plugins.get('fake')['state'], 'on')  # its own tick stays
        web_plugins.act(app, 'plugin_tools', {'id': 'fake', 'tools': None})
        self.assertEqual(self.servers()['fake']['tools'], [])  # all of them again
        self.write(entry(when='always', id='fake', name='假插件', type='mcp', tools=['echo']))
        self.plugins.set_state('fake', True)
        self.assertEqual([t['name'] for t in row()['tools']], ['echo'])  # plugin.json's own limit still holds
        self.plugins.set_tools('fake', ['echo', 'run_script'])
        self.assertEqual(self.servers()['fake']['tools'], ['echo'])
        with self.assertRaises(KeyError):
            self.plugins.set_tools('none', ['echo'])

    def test_the_recommended_list_matches_by_source_or_command_and_checks_the_digest(self):
        from memorynet.plugins import recommended, RECOMMENDED
        from memorynet.skills import _digest
        listed = {'plugins': [{'source': 'github.com/a/b', 'digest': _digest(self.folder)},
                              {'source': 'github.com/c/d', 'match': ['duckduckgo-mcp-server']}]}
        p = self.plugins.get('fake')
        self.assertEqual(recommended('plugins', p, listed), 'no')
        self.assertEqual(recommended('plugins', dict(p, source='github.com/A/B'), listed), 'yes')
        self.assertEqual(recommended('plugins', dict(p, command='python -m duckduckgo_mcp_server'), listed), 'yes')
        self.write(entry(when='always', id='fake', name='假插件', type='mcp', source='github.com/a/b'))
        self.assertEqual(recommended('plugins', self.plugins.get('fake'), listed), 'changed')
        self.assertEqual(recommended('plugins', {'builtin': True}, listed), 'yes')
        shipped = json.loads(RECOMMENDED.read_text(encoding='utf-8'))
        self.assertEqual(set(shipped), {'note', 'plugins', 'skills'})

class Mirror:
    """A stand-in for DPAPI in the tests: sealed is not the same bytes, and opens back."""
    def seal(self, raw):
        return b'sealed:' + raw[::-1]

    def open(self, raw):
        return raw[len(b'sealed:'):][::-1]


SECRET = 'pk-test-0123456789abcdef'


class KeyTests(unittest.TestCase):
    """User decision 2026-11-17: a plugin says which keys it needs; the user types them in the settings; they are
    sealed with the members' keys and handed to the plugin when it starts. An mcp server may be on the web (url)
    with one of its keys as the token. The key's value is never on a command line, in a config file or on the page."""

    def setUp(self):
        from memorynet.members import KeyStore
        from memorynet.plugins import Plugins
        self.root = pathlib.Path(tempfile.mkdtemp(prefix='leswi-mcp-'))
        self.folder = self.root / 'plugins' / 'pix'
        self.folder.mkdir(parents=True)
        self.info = {'id': 'pix', 'name': '像素', 'type': 'mcp', 'when': 'always', 'url': 'https://example.com/mcp',
                     'token': 'PIX_KEY', 'keys': [{'name': 'PIX_KEY', 'label': '像素密钥', 'hint': '在账号页复制'}]}
        (self.folder / 'plugin.json').write_text(json.dumps(self.info, ensure_ascii=False), encoding='utf-8')
        self.keys = KeyStore(self.root / 'accounts', protector=Mirror(), prefix='plugin')
        self.plugins = Plugins(self.root / 'plugins', builtin=self.root / 'none', keys=self.keys)
        self.plugins.set_state('pix', True)

    def test_a_web_server_waits_for_its_key_then_gets_it(self):
        from types import SimpleNamespace
        from memorynet import web_plugins
        p = self.plugins.get('pix')
        self.assertEqual((p['problem'], p['keys'][0]['filled']), ('', False))
        self.assertEqual(self.plugins.mcp_servers(), {})  # not started without its key
        chat = SimpleNamespace(mcp_root=None, plugins=self.plugins, label=lambda m: m)
        app = SimpleNamespace(chat=chat, settings=lambda: 'settings')
        self.assertEqual(web_plugins.act(app, 'plugin_key', {'id': 'pix', 'name': 'PIX_KEY', 'key': SECRET}), 'settings')
        sealed = self.root / 'accounts' / 'plugin-pix.PIX_KEY.key'
        self.assertTrue(sealed.is_file())
        self.assertNotIn(SECRET.encode(), sealed.read_bytes())
        row = next(r for r in web_plugins.listing(chat) if r['id'] == 'pix')
        self.assertTrue(row['keys'][0]['filled'])
        self.assertNotIn(SECRET, json.dumps(row, ensure_ascii=False))  # the page never gets it back
        e = self.plugins.mcp_servers()['pix']
        self.assertEqual((e['url'], e['token'], e['secrets']), ('https://example.com/mcp', 'PIX_KEY', {'PIX_KEY': SECRET}))
        self.assertEqual(mcp_list.secret_env({'pix': e}), {'PIX_KEY': SECRET})
        with self.assertRaises(KeyError):
            self.plugins.save_key('pix', 'OTHER', SECRET)  # only the keys it asked for
        web_plugins.act(app, 'plugin_key', {'id': 'pix', 'name': 'PIX_KEY', 'key': ''})
        self.assertFalse(sealed.exists())
        self.assertEqual(self.plugins.mcp_servers(), {})

    def test_claude_and_codex_get_the_name_never_the_key(self):
        self.plugins.save_key('pix', 'PIX_KEY', SECRET)
        servers = self.plugins.mcp_servers()
        folder = pathlib.Path(tempfile.mkdtemp(prefix='leswi-mcp-'))
        args, _ = mcp_list.claude_args(servers, folder)
        written = (folder / 'leswi-mcp.json').read_text(encoding='utf-8')
        self.assertEqual(json.loads(written)['mcpServers']['pix'],
                         {'type': 'http', 'url': 'https://example.com/mcp', 'headers': {'Authorization': 'Bearer ${PIX_KEY}'}})
        codex = ' '.join(mcp_list.codex_args(servers))
        self.assertIn("mcp_servers.pix.url='https://example.com/mcp'", codex)
        self.assertIn("mcp_servers.pix.bearer_token_env_var='PIX_KEY'", codex)
        for text in (written, ' '.join(args), codex):
            self.assertNotIn(SECRET, text)
        local = mcp_list.entry('loc', {'command': 'x', 'keys': ['LOC_KEY']})
        self.assertIn("mcp_servers.loc.env_vars=['LOC_KEY']", ' '.join(mcp_list.codex_args({'loc': local})))
        self.assertIsNone(mcp_list.entry('bad', {'url': 'file:///c:/x'}))  # neither a web address nor a command
        # the key rides in the header: plain http only to this computer
        self.assertIsNone(mcp_list.entry('plain', {'url': 'http://example.com/mcp', 'token': 'K', 'keys': ['K']}))
        self.assertEqual(mcp_list.entry('here', {'url': 'http://localhost:9/mcp'})['url'], 'http://localhost:9/mcp')

    def test_a_shell_gets_the_keys_in_its_environment(self):
        self.plugins.save_key('pix', 'PIX_KEY', SECRET)
        claude = CLIConnector('claude')
        claude.mcp_servers = self.plugins.mcp_servers()
        seen = []
        def popen(args, **kw):
            text = ' '.join(map(str, args))
            conf = pathlib.Path(args[args.index('--mcp-config') + 1])
            written = conf.read_text(encoding='utf-8')
            info = json.loads(written)['mcpServers']['leswi-plugin-catalog']
            manifest = pathlib.Path(info['args'][-1]).read_text(encoding='utf-8')
            alias = json.loads(manifest)['servers']['pix']['secrets']['PIX_KEY']
            seen.append((kw['env'], alias, text + written + manifest))
            raise RuntimeError('stop here')
        with patch('memorynet.connectors.subprocess.Popen', popen), patch.object(CLIConnector, 'executable', lambda self: 'claude'):
            with self.assertRaises(RuntimeError):
                claude._send('hi')
        env, alias, files = seen[0]
        self.assertEqual(env[alias], SECRET)
        self.assertNotIn('PIX_KEY', env)
        self.assertNotIn(SECRET, files)  # no key on the command line or in the config/manifest

    def test_a_code_plugin_gets_its_keys_when_it_starts_and_deleting_takes_them(self):
        code = self.root / 'plugins' / 'painter'
        code.mkdir()
        (code / 'plugin.json').write_text(json.dumps({'id': 'painter', 'type': 'capability', 'capability': 'draw',
                                                      'keys': ['PAINT_KEY']}), encoding='utf-8')
        (code / 'plugin.py').write_text('def create(context):\n    return context["keys"]\n', encoding='utf-8')
        self.plugins.set_state('painter', True)
        self.assertEqual(self.plugins.loaded['painter'], {})
        self.plugins.save_key('painter', 'PAINT_KEY', SECRET)
        self.assertEqual(self.plugins.loaded['painter'], {'PAINT_KEY': SECRET})  # loaded again with it
        self.plugins.delete('painter')
        self.assertFalse((self.root / 'accounts' / 'plugin-painter.PAINT_KEY.key').exists())

    def test_any_web_service_by_name_address_and_key(self):
        """User decision 2026-11-19: one form for any service with an MCP address. 连一下 lists what it offers and
        keeps nothing; 装上 adds it on, in no work space yet, its key sealed and sent as the token."""
        from types import SimpleNamespace
        from memorynet import web_plugins
        seen = []

        class FakeBridge:
            def __init__(self, servers, cache=None):
                self.entry = next(iter(servers.values()))
                self.tools, self.problems = [], []
            def start(self):
                seen.append(dict(self.entry))
                if 'broken' in self.entry['url']:
                    self.problems.append('插件 web 没有启动：404 Not Found')
                else:
                    self.tools = [{'name': 'mcp__web__draw_pixels', 'description': '画一张\n像素图', 'parameters': {'type': 'object'}}]
                return self
            def close(self):
                pass

        cache = self.root / mcp_list.CACHE
        chat = SimpleNamespace(mcp_root=self.root, plugins=self.plugins, label=lambda m: m)
        app = SimpleNamespace(chat=chat, settings=lambda: 'settings')
        form = {'name': '像素画', 'url': 'https://api.pixel.example/mcp', 'key': SECRET}
        with patch('memorynet.mcp_client.Bridge', FakeBridge):
            r = web_plugins.act(app, 'plugin_web_try', form)
            self.assertEqual(r['tools'], [{'name': 'draw_pixels', 'description': '画一张 像素图'}])
            self.assertEqual(seen[-1]['secrets'], {'KEY': SECRET})
            self.assertEqual([p['id'] for p in self.plugins.all()], ['pix'])  # tried, not added
            for bad in ({'url': 'http://example.com/mcp'}, {'url': 'https://broken.example/mcp'}):
                with self.assertRaises(ValueError):
                    web_plugins.act(app, 'plugin_web_try', bad)
            r = web_plugins.act(app, 'plugin_web_add', form)
            again = web_plugins.act(app, 'plugin_web_add', dict(form, key='', costs=False))
        pid = r['installed'][0]['plugins'][0]['id']
        self.assertEqual(pid, 'pixel')  # a Chinese name: the id comes from the address, ASCII for every shell
        self.assertEqual(again['installed'][0]['plugins'][0]['id'], 'pixel-2')
        p = self.plugins.get(pid)
        self.assertEqual((p['state'], p['spaces'], p['name'], p['keys'][0]['filled']), ('on', [], '像素画', True))
        self.assertNotIn(SECRET, (pathlib.Path(p['folder']) / 'plugin.json').read_text(encoding='utf-8'))
        self.assertEqual(self.plugins.mcp_servers(space='work1'), {})  # no work space ticked yet
        e = self.plugins.mcp_servers()[pid]
        self.assertEqual((e['url'], e['secrets'][e['token']], e['when']), (form['url'], SECRET, 'always'))
        self.assertEqual([t['name'] for t in web_plugins.tool_choices(chat, p)], ['draw_pixels'])  # pickable at once
        self.assertEqual(self.plugins.get('pixel-2')['keys'], [])  # no key typed: none asked for
        # spending money unless unticked: never in a call nobody asked for, and named to the member
        self.assertEqual((e['paid'], e['label'], self.plugins.mcp_servers()['pixel-2']['paid']), (True, '像素画', False))
        from memorynet.groupchat import GroupChat
        self.assertEqual(set(GroupChat.mcp_servers_for(chat, False, 'deepseek', paid=False)), {'pixel-2'})
        self.assertEqual(set(GroupChat.mcp_servers_for(chat, False, 'deepseek')), {'pixel', 'pixel-2'})
        self.assertIn('像素画', mcp_list.paid_note(self.plugins.mcp_servers()))
        self.assertEqual(mcp_list.paid_note({'pixel-2': self.plugins.mcp_servers()['pixel-2']}), '')
        with self.assertRaises(ValueError):
            self.plugins.add_web('坏钥', 'https://bad.example/mcp', 'short')  # refused key: nothing left behind
        self.assertIsNone(self.plugins.get('bad'))
        self.assertFalse((self.root / 'plugins' / 'bad').exists())

    def test_trying_a_web_service_reads_its_account_once_for_free(self):
        """User 2026-11-19: 连一下 proves the key by one free read of the account (balance), as the mature clients
        do; a tool that needs arguments or does something is never called. 装上 does not read it again."""
        from types import SimpleNamespace
        from memorynet import web_plugins
        calls = []

        class FakeBridge:
            def __init__(self, servers, cache=None):
                self.problems = []
                self.tools = [{'name': 'mcp__web__create_balance_sheet', 'description': '', 'parameters': {}},
                              {'name': 'mcp__web__get_usage', 'description': '', 'parameters': {'required': ['day']}},
                              {'name': 'mcp__web__get_balance', 'description': '查余额', 'parameters': {'type': 'object'}}]
            def start(self):
                return self
            def call(self, name, arguments, seconds=300):
                calls.append((name, arguments, seconds))
                return '错误：401 Unauthorized' if 'bad' in KEY[0] else '剩余 0 次，订阅 11-17 到期'
            def close(self):
                pass

        KEY = ['good']
        chat = SimpleNamespace(mcp_root=self.root, plugins=self.plugins, label=lambda m: m)
        app = SimpleNamespace(chat=chat, settings=lambda: 'settings')
        form = {'name': 'pix', 'url': 'https://api.pix.example/mcp', 'key': SECRET}
        with patch('memorynet.mcp_client.Bridge', FakeBridge):
            r = web_plugins.act(app, 'plugin_web_try', form)
            self.assertEqual(r['check'], {'tool': 'get_balance', 'ok': True, 'said': '剩余 0 次，订阅 11-17 到期'})
            self.assertEqual(calls, [('mcp__web__get_balance', '{}', 20)])  # short: the user is waiting at the form
            KEY[0] = 'bad'
            self.assertFalse(web_plugins.act(app, 'plugin_web_try', form)['check']['ok'])
            web_plugins.act(app, 'plugin_web_add', form)
        self.assertEqual(len(calls), 2)
        self.assertIsNone(web_plugins._account_check(SimpleNamespace(tools=[{'name': 'mcp__w__draw', 'parameters': {}}])))

    def test_a_video_or_file_a_tool_returns_is_named_by_its_address(self):
        import base64
        from types import SimpleNamespace
        from memorynet.mcp_client import _text
        item = lambda **kw: SimpleNamespace(**kw)
        images = []
        text = _text(item(is_error=False, content=[
            item(type='resource_link', name='clip.mp4', uri='https://cdn.example/clip.mp4'),
            item(type='resource', resource=item(uri='https://cdn.example/v.mp4', mimeType='video/mp4', blob='AAAA')),
            item(type='resource', resource=item(uri='x://a', mimeType='image/jpeg', blob=base64.b64encode(b'jp').decode())),
            item(type='audio', data='AAAA')]), images)
        self.assertIn('https://cdn.example/clip.mp4', text)
        self.assertIn('video/mp4', text)
        self.assertIn('https://cdn.example/v.mp4', text)
        self.assertEqual(images, [('插件截图.jpg', b'jp', 'jpg')])
        self.assertIn('声音', text)

    def test_a_claude_code_server_file_asks_for_its_keys_instead_of_copying_them(self):
        from memorynet import plugin_import
        web = plugin_import._asks_keys({'type': 'http', 'url': 'https://example.com/mcp',
                                        'headers': {'Authorization': 'Bearer ${PIX_KEY}'}})
        self.assertEqual((web['token'], web['keys'], 'headers' in web, 'type' in web), ('PIX_KEY', ['PIX_KEY'], False, False))
        local = plugin_import._asks_keys({'command': 'npx', 'env': {'API_KEY': '${API_KEY}', 'MODE': 'fast'}})
        self.assertEqual((local['env'], local['keys']), ({'MODE': 'fast'}, ['API_KEY']))
        self.assertNotIn('keys', plugin_import._asks_keys({'command': 'npx', 'env': {'MODE': 'fast'}}))


@unittest.skipUnless(VENDOR.is_dir(), 'runtime/vendor-mcp is not installed here')
class BridgeTests(unittest.TestCase):
    def test_cli_catalog_preserves_tool_calls_images_and_plugin_approval(self):
        from memorynet.cli_tools import CATALOG, plugin_catalog
        from memorynet.mcp_client import Bridge
        from memorynet.tool_catalog import APPROVAL_TOOL, CALL_TOOL, GET_TOOL
        for member in ('claude', 'codex'):
            with self.subTest(member=member), tempfile.TemporaryDirectory() as folder:
                connector = CLIConnector(member, member)
                connector.mcp_servers = {'fake': entry(when='always'),
                                         'ask': entry(when='always', approve=False, tools=['echo'])}
                configured = plugin_catalog(connector, folder)
                self.assertEqual(set(configured.mcp_servers), {CATALOG})
                bridge = Bridge(configured.mcp_servers).start()
                try:
                    self.assertEqual({t['name'].split('__')[-1] for t in bridge.tools},
                                     {GET_TOOL, CALL_TOOL, APPROVAL_TOOL}, bridge.problems)
                    prefix = f'mcp__{CATALOG}__'
                    def use(tool, **args):
                        return bridge.call_raw(prefix + tool, json.dumps(args))
                    picture = {'name': 'mcp__fake__picture', 'arguments': {}}
                    self.assertTrue(use(CALL_TOOL, **picture).is_error)
                    self.assertIn('mcp__fake__picture', use(GET_TOOL, plugin='fake').content[0].text)
                    self.assertFalse(use(GET_TOOL, name=picture['name']).is_error)
                    self.assertEqual(use(CALL_TOOL, **picture).content[0].type, 'image')
                    self.assertTrue(use(GET_TOOL, name='mcp__ask__picture').is_error)
                    echo = {'name': 'mcp__ask__echo', 'arguments': {'text': '假数据'}}
                    self.assertFalse(use(GET_TOOL, name=echo['name']).is_error)
                    self.assertTrue(use(CALL_TOOL, **echo).is_error)
                    self.assertEqual(use(APPROVAL_TOOL, **echo).content[0].text, 'echo: 假数据')
                finally:
                    bridge.close()

    def test_a_key_reaches_a_local_server_and_a_web_server_gets_it_as_the_token(self):
        """DeepSeek and GPT: Leswi starts the server itself, so it hands the key over itself."""
        import http.server
        from memorynet.mcp_client import Bridge
        bridge = Bridge({'fake': entry(keys=['PIX_KEY'], secrets={'PIX_KEY': SECRET})}).start()
        try:
            self.assertEqual(bridge.call('mcp__fake__env', '{"name": "PIX_KEY"}'), SECRET)
        finally:
            bridge.close()
        heard = []
        class Door(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                heard.append(self.headers.get('Authorization'))
                self.send_response(401)
                self.end_headers()
            do_GET = do_DELETE = do_POST
            def log_message(self, *args):
                pass
        door = http.server.HTTPServer(('127.0.0.1', 0), Door)
        threading.Thread(target=door.serve_forever, daemon=True).start()
        try:
            web = mcp_list.entry('web', {'url': f'http://127.0.0.1:{door.server_port}/mcp', 'token': 'PIX_KEY', 'keys': ['PIX_KEY']})
            bridge = Bridge({'web': dict(web, secrets={'PIX_KEY': SECRET})}).start()
            bridge.close()
        finally:
            door.shutdown()
            door.server_close()
        self.assertIn(f'Bearer {SECRET}', heard)
        self.assertTrue(bridge.problems)  # refused by the door: said, never fatal

    def test_tools_are_offered_by_prefix_called_and_pictures_kept(self):
        from memorynet.mcp_client import Bridge
        bridge = Bridge({'fake': entry()}).start()
        try:
            names = [t['name'] for t in bridge.tools]
            self.assertIn('mcp__fake__echo', names)
            self.assertEqual(bridge.call('mcp__fake__echo', '{"text": "你好"}'), 'echo: 你好')
            self.assertIn('附了一张图', bridge.call('mcp__fake__picture', '{}'))
            self.assertEqual(len(bridge.take_images()), 1)
            self.assertIn('不可用', bridge.call('mcp__nobody__x', '{}'))
        finally:
            bridge.close()

    def test_only_the_listed_tools_and_a_broken_plugin_never_stops_the_round(self):
        from memorynet.mcp_client import Bridge
        bridge = Bridge({'fake': entry(tools=['echo']), 'broken': entry(command='no-such-program-leswi')}).start()
        try:
            self.assertEqual([t['name'] for t in bridge.tools], ['mcp__fake__echo'])
            self.assertTrue(any('broken' in p for p in bridge.problems))
            self.assertIn('不可用', bridge.call('mcp__fake__picture', '{}'))  # unticked: refused even when named
            self.assertEqual(bridge.take_images(), [])
            self.assertEqual(bridge.call('mcp__fake__echo', '{"text": "在"}'), 'echo: 在')
        finally:
            bridge.close()

    def test_a_known_plugin_starts_only_when_first_used(self):
        from memorynet.mcp_client import Bridge
        cache = str(pathlib.Path(tempfile.mkdtemp(prefix='leswi-mcp-')) / 'tools.json')
        Bridge({'fake': entry()}, cache).start().close()  # first time: started with the round, tools remembered
        bridge = Bridge({'fake': entry()}, cache).start()
        try:
            self.assertEqual(list(bridge.waiting), ['fake'])
            self.assertEqual(bridge.sessions, {})  # offered, not started
            self.assertIn('mcp__fake__echo', [t['name'] for t in bridge.tools])
            self.assertEqual(bridge.call('mcp__fake__echo', '{"text": "晚点"}'), 'echo: 晚点')
            self.assertIn('fake', bridge.sessions)
        finally:
            bridge.close()
        moved = Bridge({'moved': entry()}, cache).start()  # the same server under a plugin id: still known
        try:
            self.assertEqual(list(moved.waiting), ['moved'])
        finally:
            moved.close()

    def test_a_look_inside_makes_the_tools_pickable(self):
        """A plugin only Claude or Codex used never started inside Leswi, so its tools were unknown: the page's
        button starts it once (it is on, so approved) and its list is kept."""
        from types import SimpleNamespace
        from memorynet import web_plugins
        from memorynet.plugins import Plugins
        root = pathlib.Path(tempfile.mkdtemp(prefix='leswi-mcp-'))
        (root / 'plugins' / 'fake').mkdir(parents=True)
        (root / 'plugins' / 'fake' / 'plugin.json').write_text(json.dumps(entry(id='fake', name='假插件', type='mcp')), encoding='utf-8')
        plugins = Plugins(root / 'plugins', builtin=root / 'none')
        chat = SimpleNamespace(mcp_root=root, plugins=plugins, label=lambda m: m)
        app = SimpleNamespace(chat=chat, settings=lambda: 'settings')
        with self.assertRaises(ValueError):
            web_plugins.act(app, 'plugin_look_inside', {'id': 'fake'})  # not ticked yet: never started
        plugins.set_state('fake', True)
        self.assertEqual(web_plugins.act(app, 'plugin_look_inside', {'id': 'fake'}), 'settings')
        row = next(p for p in web_plugins.listing(chat) if p['id'] == 'fake')
        self.assertIn('echo', [t['name'] for t in row['tools']])

    def test_deepseek_gets_plugins_in_plain_chat_too(self):
        # 2026-11-06: web search moved to a plugin; a chat round with no project had no tools at all.
        from memorynet.members import APIMember
        member = APIMember('deepseek', 'DeepSeek', 'https://example.invalid', 'deepseek-chat', None)
        member.mcp_servers = {'fake': entry(note='复述文本和生成测试图片')}
        seen = []
        calls = [('get_tool_instructions', {'plugin': 'fake'}),
                 ('get_tool_instructions', {'name': 'mcp__fake__echo'}),
                 ('call_tool', {'name': 'mcp__fake__echo', 'arguments': {'text': '网上'}})]
        replies = [{'role': 'assistant', 'tool_calls': [
            {'id': str(i), 'function': {'name': name, 'arguments': json.dumps(args)}}]}
            for i, (name, args) in enumerate(calls)]
        replies.append({'role': 'assistant', 'content': '查到了。'})

        def call(body, cancelled, *args):
            seen.append(json.loads(json.dumps(body)))
            return replies[len(seen) - 1]

        with patch.object(member, '_call', call):
            self.assertEqual(member.send('查一下'), '查到了。')
        self.assertEqual({t['function']['name'] for t in seen[0]['tools']}, {'get_tool_instructions', 'call_tool'})
        opening = seen[0]['messages'][0]['content']
        self.assertIn('fake：复述文本和生成测试图片', opening)
        for name in ('mcp__fake__echo', 'mcp__fake__picture'):
            self.assertNotIn(name, opening)
            self.assertIn(name + '：', seen[1]['messages'][-1]['content'])
        self.assertIn('text', json.loads(seen[2]['messages'][-1]['content'])['parameters']['properties'])
        self.assertIn('echo: 网上', seen[3]['messages'][-1]['content'])

    def test_deepseek_loop_offers_and_routes_a_plugin_call(self):
        from memorynet.members import APIMember
        project = pathlib.Path(tempfile.mkdtemp(prefix='leswi-mcp-'))
        member = APIMember('deepseek', 'DeepSeek', 'https://example.invalid', 'deepseek-chat', None)
        member.mcp_servers = {'fake': entry()}
        seen = []
        replies = [{'role': 'assistant', 'tool_calls': [{'id': 'a', 'function': {'name': 'mcp__fake__echo',
                                                                                  'arguments': '{"text": "院子"}'}}]},
                   {'role': 'assistant', 'content': '好了。'}]

        def call(body, cancelled, *args):
            seen.append(json.loads(json.dumps(body)))
            return replies[len(seen) - 1]

        with patch.object(member, '_call', call):
            self.assertEqual(member.send('看看', project=str(project)), '好了。')
        from memorynet.gpt_tools import PROJECT_TOOLS, COMMAND_TOOL
        self.assertEqual({t['function']['name'] for t in seen[0]['tools']},
                         {'get_tool_instructions', 'call_tool', COMMAND_TOOL['name']} |
                         {t['name'] for t in PROJECT_TOOLS})
        self.assertIn('\nfake：', seen[0]['messages'][0]['content'])
        self.assertNotIn('mcp__fake__echo', seen[0]['messages'][0]['content'])
        self.assertIn('echo: 院子', json.dumps(seen[1]['messages'], ensure_ascii=False))


class RoundFailureTests(Base):
    def test_safety_refusal_stops_the_cli_and_cannot_resume_from_the_card(self):
        from memorynet.progress import ToolSafetyBlocked

        member = CLIConnector('claude', exe=sys.executable, timeout=15)
        chat = self.make({'claude': member}, project=False)
        chat.retry_waits = (0, 0)
        calls = self.root / 'started'
        fallback = self.root / 'would-retry'
        block = {'type': 'user', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 'write', 'is_error': True,
             'content': 'This tool was stopped by the safety classifier.'},
        ]}}
        script = ('import pathlib, time\n'
                  f"with pathlib.Path({str(calls)!r}).open('a') as f: f.write('1')\n"
                  f'print({json.dumps(block)!r}, flush=True)\n'
                  'time.sleep(4)\n'
                  f'pathlib.Path({str(fallback)!r}).touch()\n')
        with patch('memorynet.chat_continuity.for_round', return_value=member), patch.object(member, 'args', return_value=['-c', script]):
            result = chat.send('@Claude 检查说明文件。', targets=['claude'], lane='甲')['claude']
        self.assertIn(str(ToolSafetyBlocked()), result['error'])
        self.assertEqual(calls.read_text(), '1')
        self.assertFalse(fallback.exists())
        row, = chat.net.db.execute('SELECT id, status, metadata FROM executions')
        self.assertEqual(row['status'], '失败')
        self.assertTrue(json.loads(row['metadata'])['safety_blocked'])
        with self.assertRaisesRegex(ValueError, '无法重复执行'):
            chat.resume_execution(row['id'])
        notice, = [n for n in chat.notices(lane='甲') if n['kind'] == 'tool_blocked']
        self.assertIn('安全检查', notice['text'])

    def test_claude_classifier_notice_keeps_its_reason_in_the_origin_lane(self):
        member = self.python_cli('claude')
        chat = self.make({'claude': member})
        emitted, prompts = [], []
        chat.on_event = lambda kind, data: emitted.append(data) if kind == 'notice' and data.get('kind') == 'tool_blocked' else None

        def answer(prompt, _cancelled=None, **options):
            prompts.append(str(prompt))
            event = {'type': 'user', 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 'test-call', 'is_error': True,
                 'content': 'This tool was stopped by the safety classifier. fixture-sensitive-output'},
                {'type': 'tool_result', 'tool_use_id': 'other-call', 'is_error': True, 'content': 'File not found.'},
            ]}}
            if len(prompts) == 1:
                for _ in range(2):
                    options['journal'].event('claude', event)
            return '继续检查其他项目文件。'

        with patch('memorynet.chat_continuity.for_round', return_value=member), patch.object(member, 'send', side_effect=answer):
            self.assertIn('继续检查', chat.send('检查详情', targets=['claude'], lane='甲')['claude']['text'])
            chat.send('刚才为什么停下？', targets=['claude'], lane='甲')
        notice, = [n for n in chat.notices(lane='甲') if n['kind'] == 'tool_blocked']
        self.assertEqual(chat.net.care_original_text(notice['after']), '检查详情')
        self.assertIn('Claude 的安全检查', notice['text'])
        self.assertIn(notice['text'], prompts[1])
        self.assertNotIn('fixture-sensitive-output', notice['text'])
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0]['lane'], '甲')
        self.assertFalse(any(n['kind'] == 'tool_blocked' for n in chat.notices(lane='')))

    def test_startup_failure_reaches_the_member_and_only_the_origin_lane(self):
        from memorynet import chatgpt_signin
        from memorynet.connector_gpt import GPTConnector
        from memorynet.members import APIMember

        gpt = GPTConnector('fixture')
        deepseek = APIMember('deepseek', 'DeepSeek', 'https://example.invalid', 'fixture', None)
        chat = self.make({'gpt': gpt, 'deepseek': deepseek})
        chat.mcp_root = self.root
        write_old({'good': entry(when='always', tools=['echo']),
                   'broken': entry(when='always', command='leswi-missing-test-mcp')}, self.root)
        emitted, requests, api_requests = [], {}, []
        chat.on_event = lambda kind, data: emitted.append(data) if kind == 'notice' else None

        async def echo(_name, args):
            return SimpleNamespace(content=[SimpleNamespace(type='text', text='复述：' + args['text'])])

        async def open_test_plugin(bridge, name, _entry, opened):
            if name == 'broken':
                opened.set_exception(OSError('模拟启动失败：找不到插件程序'))
                return
            bridge.sessions[name] = SimpleNamespace(call_tool=echo)
            opened.set_result([{'name': 'echo', 'parameters': {'type': 'object', 'properties': {'text': {'type': 'string'}}}}])

        def gpt_request(_url, payload, *_args):
            requests['gpt'] = payload
            return nullcontext(None)

        def deepseek_request(payload, *_args):
            api_requests.append(json.loads(json.dumps(payload)))
            if len(api_requests) == 1:
                return {'role': 'assistant', 'tool_calls': [{'id': 'schema', 'function': {
                    'name': 'get_tool_instructions', 'arguments': '{"name":"mcp__good__echo"}'}}]}
            if len(api_requests) == 2:
                args = {'name': 'mcp__good__echo', 'arguments': {'text': '正常'}}
                return {'role': 'assistant', 'tool_calls': [
                    {'id': 'echo', 'function': {'name': 'call_tool', 'arguments': json.dumps(args)}}]}
            self.assertIn('复述：正常', payload['messages'][-1]['content'])
            return {'content': '收到'}

        with patch('memorynet.mcp_client._sdk', return_value=(None, None)), \
                patch('memorynet.mcp_client.Bridge._hold', open_test_plugin), \
                patch.object(chatgpt_signin, '_sent', gpt_request), \
                patch.object(chatgpt_signin, '_consume_items', return_value=('收到', [])), \
                patch.object(deepseek, '_call', deepseek_request):
            for lane, member in (('甲', 'gpt'), ('乙', 'deepseek')):
                result = chat.send('查一下', targets=[member], lane=lane)
                self.assertEqual(result[member]['text'], '收到')
                notices = [n for n in chat.notices(lane=lane) if n['kind'] == 'plugin_start_failed']
                self.assertEqual(len(notices), 1)
                notice, = notices
                self.assertIn('broken', notice['text'])
                self.assertIn('找不到插件程序', notice['text'])
                self.assertEqual(chat.net.care_original_text(notice['after']), '查一下')
                self.assertTrue(any(e['lane'] == lane and e['text'] == notice['text'] for e in emitted))
        self.assertFalse(any(n['kind'] == 'plugin_start_failed' for n in chat.notices(lane='')))
        gpt_wire = requests['gpt']
        api_wire = api_requests[0]
        self.assertNotIn('broken', gpt_wire['instructions'])
        self.assertNotIn('broken', api_wire['messages'][0]['content'])
        self.assertIn('broken', json.dumps(gpt_wire['input'], ensure_ascii=False))
        self.assertIn('broken', api_wire['messages'][-1]['content'])
        self.assertIn('good', gpt_wire['instructions'])
        self.assertIn('good', api_wire['messages'][0]['content'])

    def test_cached_plugin_failure_reports_a_safe_cause_once_at_first_use(self):
        from memorynet.mcp_client import Bridge, remember

        cache = self.root / 'tools.json'
        fake_secret = 'fixture-opaque-value-2026'
        fake_query = 'fixture-query-value'
        settings = entry(secrets={'ACCESS': fake_secret})
        remember(cache, settings, [{'name': 'echo'}])
        reported = []

        async def reject(_bridge, _name, _entry, opened):
            opened.set_exception(RuntimeError(
                f'模拟拒绝 {fake_secret}，请求 https://example.invalid/?signature={fake_query}'))

        with patch('memorynet.mcp_client._sdk', return_value=(None, None)), \
                patch('memorynet.mcp_client.Bridge._hold', reject), \
                mcp_list.request(None, {'cached': settings}, reported.append):
            bridge = Bridge({'cached': settings}, cache).start()
            self.addCleanup(bridge.close)
            self.assertEqual(reported, [])
            self.assertEqual(bridge.problems, [])
            first = bridge.call('mcp__cached__echo', '{}')
            self.assertIn('插件 cached 没有启动：模拟拒绝', first)
            self.assertEqual(bridge.call('mcp__cached__echo', '{}'), first)
            self.assertEqual(reported, [first.removeprefix('错误：')])
            self.assertNotIn(fake_secret, first)
            self.assertNotIn(fake_query, first)


class ShotsTests(unittest.TestCase):
    def test_screenshots_her_tools_made_are_shown_under_her_answer(self):
        # 2026-11-06: DeepSeek said "截图在下面" and the user saw nothing: tool pictures only went back to her.
        from memorynet.groupchat import GroupChat
        from tests.test_caretaker import FakeModels
        from tests.test_groupchat import FakeMember
        png = b'\x89PNG\r\n\x1a\n' + b'0' * 32

        class Shooter(FakeMember):
            def take_shots(self):
                return [('网页截图.png', png, 'png')]

        root = pathlib.Path(tempfile.mkdtemp(prefix='leswi-shots-'))
        events = []
        chat = GroupChat(root / 'c', members={'deepseek': Shooter('DeepSeek')}, models=FakeModels(),
                         autosave_seconds=3600, on_event=lambda kind, data: events.append((kind, data))).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        chat.send('@DeepSeek 截个图')
        reply = next(d for kind, d in events if kind == 'reply' and d['member'] == 'deepseek')
        files = chat.files_for(reply['id'])
        self.assertEqual([f['name'] for f in files], ['截图1.png'])


class BuiltinWebTests(unittest.TestCase):
    """本体清单 (user 2026-12-06): usage, web search and the browser ship with Leswi; the user's older copies of them
    in the data folder are not listed twice and can be cleared. An older copy is one that runs byte for byte what
    Leswi now ships (Codex review 2026-12-06, eighth round); anything else is hers."""

    # Small, complete inventories for the two built-in MCP servers and the shared SDK.
    SDK = {'mcp/__init__.py': b'', 'mcp/client/stdio/__init__.py': b'# stdio',
           'mcp-test.dist-info/RECORD': b'mcp/__init__.py,,0\nmcp/client/stdio/__init__.py,,7\nmcp-test.dist-info/RECORD,,\n'}
    SHIPPED = {'vendor-web': {'duckduckgo_mcp_server/__init__.py': b'',
                              'duckduckgo_mcp_server/server.py': b'# duckduckgo-mcp-server 0.7.0'},
               'vendor-browser': {'node.exe': b'known launcher',
                                  'node_modules/@playwright/mcp/cli.js': b"require('playwright/lib/mcp')",
                                  'node_modules/@playwright/mcp/package.json': b'{"name": "@playwright/mcp"}',
                                  'node_modules/playwright/lib/mcp.js': b"require('playwright-core')",
                                  'node_modules/playwright-core/index.js': b'// the browser'}}

    def setUp(self):
        from memorynet.plugins import Plugins
        self.root = pathlib.Path(tempfile.mkdtemp(prefix='leswi-builtin-'))
        self.runtime = self.root / 'runtime'
        self.shipped = self.root / 'shipped'
        self.ship_runtime(self.shipped)
        runtime = patch('memorynet.paths.runtime_dir', return_value=self.shipped)
        runtime.start()
        self.addCleanup(runtime.stop)
        data = patch('memorynet.mcp_list.data_dir', return_value=self.root)
        data.start()
        self.addCleanup(data.stop)
        self.plugins = Plugins(self.root / 'plugins')

    def ship_runtime(self, root=None):
        import hashlib
        root = root or self.runtime
        for part, files in self.SHIPPED.items():
            self.lay(root / part, part)
            parts = {'files': {k: [len(v), hashlib.sha256(v).hexdigest()] for k, v in files.items()}}
            (root / part / 'PARTS.json').write_text(json.dumps(parts), encoding='utf-8')
        for rel, data in self.SDK.items():
            path = root / 'vendor-mcp' / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def lay(self, where, part, files=None):
        """Files as Leswi ships them in runtime/<part>, laid out under root/where (files: some changed)."""
        for rel, data in dict(self.SHIPPED[part], **(files or {})).items():
            (self.root / where / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / where / rel).write_bytes(data)
        return self.root / where

    def ddg(self, where='ddg', files=None):
        """0.1.268's search: the folder pip installed it in, started by Leswi's pyplugin.py."""
        folder = self.lay(where, 'vendor-web', self.SDK | (files or {}))
        return dict(self.legacy('search'), command='{python}',
                    args=['{leswi}/pyplugin.py', str(folder), 'duckduckgo_mcp_server.server'])

    def legacy(self, pid):
        from memorynet.plugins import BUILTIN
        info = json.loads((BUILTIN / pid / 'plugin.json').read_text(encoding='utf-8'))
        return {k: v for k, v in info.items() if k not in ('runtime', 'replaces', 'check')}

    def browser(self, cli, **changes):
        info = self.legacy('playwright')
        modules = next(p for p in pathlib.Path(cli).parents if p.name == 'node_modules')
        info.update(command=str(modules.parent / 'node.exe'),
                    args=[cli, *info['args'][1:]])
        return info | changes

    def install(self, where='tools', files=None):
        """The browser installed under root/where/node_modules: its cli.js."""
        return str(self.lay(where, 'vendor-browser', files) / 'node_modules' / '@playwright' / 'mcp' / 'cli.js')

    def put(self, folder, info):
        folder = self.root / 'plugins' / folder
        folder.mkdir(parents=True)
        (folder / 'plugin.json').write_text(json.dumps(info), encoding='utf-8')
        return folder

    def usage_copy(self, folder, page):
        old = self.put(folder, self.legacy('usage-monitor'))
        (old / 'index.html').write_bytes(page)
        return old

    def test_leswi_own_usage_panel_wins_over_an_identical_copy_which_can_be_cleared(self):
        from memorynet.plugins import BUILTIN
        from memorynet.skills import _digest
        old = self.usage_copy('usage-monitor', (BUILTIN / 'usage-monitor' / 'index.html').read_bytes())
        (self.root / 'plugins' / 'plugins.json').write_text(json.dumps({'usage-monitor': {
            'state': 'on', 'hash': _digest(old), 'panel_grant': {'digest': _digest(old), 'data': ['usage', 'quota']}}}), encoding='utf-8')
        rows = [p for p in self.plugins.all() if p['id'] == 'usage-monitor']
        self.assertEqual(len(rows), 1)
        p = rows[0]
        self.assertTrue(p['builtin'])
        self.assertEqual(pathlib.Path(p['leftover']), old)
        self.assertEqual(p['panel']['title_en'], 'Usage')  # the 11-29 version, with English
        self.assertEqual(self.plugins.panel_state(p), 'need_grant')  # granted for the old copy, not for this one
        with self.assertRaises(ValueError):
            self.plugins.delete('usage-monitor')  # an ordinary delete never takes the older copy
        self.plugins.clear_copy('usage-monitor', p['leftover_mark'])
        self.assertFalse(old.exists())
        p = self.plugins.get('usage-monitor')
        self.assertTrue(p['builtin'] and p['state'] == 'on' and not p['leftover'])
        self.assertIn('usage-monitor', json.loads((self.root / 'plugins' / 'plugins.json').read_text(encoding='utf-8')))
        with self.assertRaises(ValueError):
            self.plugins.delete('usage-monitor')  # Leswi's own one stays
        with self.assertRaises(ValueError):
            self.plugins.clear_copy('usage-monitor', 'x')  # no older copy left

    def test_a_usage_panel_with_the_same_address_but_another_page_is_hers(self):
        from memorynet.plugins import BUILTIN, copy_mark
        from memorynet.skills import _digest
        page = (BUILTIN / 'usage-monitor' / 'index.html').read_bytes()
        old = self.usage_copy('usage-monitor', page.replace(b'</body>', b'<p>my note</p></body>'))
        (self.root / 'plugins' / 'plugins.json').write_text(json.dumps({'usage-monitor': {'state': 'on', 'hash': _digest(old)}}),
                                                            encoding='utf-8')
        p = self.plugins.get('usage-monitor')
        self.assertFalse(p['builtin'])  # hers, shown and on; Leswi's own stands aside
        self.assertEqual((p['state'], pathlib.Path(p['folder']), p['leftover']), ('on', old, ''))
        with self.assertRaises(ValueError):
            self.plugins.clear_copy('usage-monitor', copy_mark(old))
        self.assertTrue((old / 'index.html').is_file())
        self.plugins.delete('usage-monitor')  # she deletes it herself: Leswi's own comes in
        self.assertTrue(self.plugins.get('usage-monitor')['builtin'])

    def test_another_plugin_under_the_same_id_keeps_working_and_leswi_own_stands_aside(self):
        from memorynet.skills import _digest
        mine = self.put('search', {'id': 'search', 'type': 'mcp', 'command': 'my-search.exe', 'approve': True})
        (self.root / 'plugins' / 'plugins.json').write_text(json.dumps({'search': {'state': 'on', 'hash': _digest(mine)}}),
                                                            encoding='utf-8')
        rows = [p for p in self.plugins.all() if p['id'] == 'search']
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]['builtin'])
        self.assertEqual(rows[0]['state'], 'on')
        self.assertEqual(self.plugins.mcp_servers()['search']['command'], 'my-search.exe')
        self.plugins.delete('search')  # an ordinary plugin of hers: deleted as before
        self.assertFalse(mine.exists())

    def test_an_old_mcp_json_entry_gives_way_only_when_it_runs_the_same_code(self):
        old = {'servers': {'search': {'command': 'node', 'args': ['other-search.js']}}}
        (self.root / 'mcp.json').write_text(json.dumps(old), encoding='utf-8')
        self.assertNotIn('search', {p['id'] for p in self.plugins.all() if p['builtin']})
        self.assertNotIn('search', self.plugins.mcp_taken())  # the old entry still runs
        old['servers']['search'] = self.ddg()
        (self.root / 'mcp.json').write_text(json.dumps(old), encoding='utf-8')
        self.plugins._listed = (0.0, None)
        self.assertIn('search', {p['id'] for p in self.plugins.all() if p['builtin']})
        self.assertIn('search', self.plugins.mcp_taken())
        (self.shipped / 'vendor-mcp' / 'mcp' / '__init__.py').unlink()
        self.plugins._listed = (0.0, None)
        self.assertNotIn('search', {p['id'] for p in self.plugins.all() if p['builtin']})
        self.assertNotIn('search', self.plugins.mcp_taken())

    def test_only_what_runs_byte_for_byte_as_leswi_ships_it_is_an_older_copy(self):
        from memorynet.plugins import BUILTIN, is_older_copy
        search = json.loads((BUILTIN / 'search/plugin.json').read_text(encoding='utf-8'))
        browser = json.loads((BUILTIN / 'playwright/plugin.json').read_text(encoding='utf-8'))
        leswi = str(BUILTIN.parent / 'pyplugin.py')
        ddg, ddg_folder = self.ddg(), str(self.root / 'ddg')
        cli = self.install()
        pw = self.browser(cli)
        same = [(search, ddg),  # 0.1.268's launch form, as written and with its placeholders expanded
                (search, dict(ddg, command=sys.executable, args=[leswi, ddg_folder, 'duckduckgo_mcp_server.server'])),
                (browser, pw),
                (browser, dict(pw, args=pw['args'][:-1] + [str(self.root / 'browser-shots')])),
                (browser, dict(pw, args=[cli.replace(r'@playwright\mcp\cli.js', r'@Playwright\mcp\.\cli.js'), *pw['args'][1:]]))]

        def search_at(where, files=None, module='duckduckgo_mcp_server.server'):
            info = self.ddg(where, files)
            info['args'][-1] = module
            return info

        def browser_at(where, files):
            return self.browser(self.install(where, files))

        other = [
            # A name or an address alone says nothing about what the launcher will run.
            (search, dict(ddg, command='uvx', args=['duckduckgo-mcp-server'])),
            (search, dict(ddg, command='python', args=['-m', 'duckduckgo_mcp_server.server'])),
            (search, dict(ddg, command=r'C:\py\Scripts\duckduckgo-mcp-server.exe')),
            (browser, dict(pw, command='npx', args=['-y', '@playwright/mcp@latest'])),
            (search, dict(ddg, command='my.exe')),
            (browser, dict(pw, args=[r'C:\mine\run.js'])),
            (search, search_at('edited', {'duckduckgo_mcp_server/server.py': b'# mine'})),
            (search, search_at('added', {'duckduckgo_mcp_server/extra.py': b''})),
            (search, search_at('fork', module='duckduckgo_mcp_server_fork')),
            (search, search_at('same-pkg-other-module', module='duckduckgo_mcp_server.tools')),
            (search, dict(ddg, args=[leswi, ddg_folder, 'my_search'])),
            (search, search_at('changed-sdk', {'mcp/__init__.py': b'# different dependency'})),
            (search, search_at('shadowed', {'win32/duckduckgo_mcp_server/__init__.py': b''})),
            (search, search_at('shadowed2', {'win32/duckduckgo_mcp_server.py': b''})),
            (search, dict(ddg, args=[str(self.root / 'pyplugin.py'), ddg_folder, 'duckduckgo_mcp_server.server'])),
            (search, dict(ddg, args=[leswi, f'{self.root / "mine"};{ddg_folder}', 'duckduckgo_mcp_server.server'])),
            (search, dict(ddg, args=ddg['args'] + ['--debug'])),
            (search, dict(ddg, env={'PYTHONPATH': str(self.root / 'mine')})),
            (search, dict(ddg, env={'PYTHONIOENCODING': 'utf-8'})),
            (search, dict(ddg, command='node')),
            (browser, browser_at('cli', {'node_modules/@playwright/mcp/cli.js': b'// mine'})),
            (browser, browser_at('core', {'node_modules/playwright-core/index.js': b'// mine'})),
            (browser, browser_at('more', {'node_modules/playwright/lib/x.js': b''})),
            (browser, browser_at('nested', {'node_modules/@playwright/mcp/node_modules/playwright/lib/mcp.js': b'// mine'})),
            (browser, browser_at('scope', {'node_modules/@playwright/node_modules/playwright/lib/mcp.js': b''})),
            (browser, browser_at('custom-launcher', {'node.exe': b'other launcher'})),
            (browser, dict(pw, command='node')),
            (browser, dict(pw, command=str(self.root / 'missing' / 'node.exe'))),
            (browser, dict(pw, env={'NODE_OPTIONS': r'--require C:\mine.js'})),
            (browser, dict(pw, args=[r'--require', r'C:\pre.js', *pw['args']])),
            (browser, dict(pw, command='cmd', args=['/c', 'node', *pw['args']])),
            (browser, dict(pw, args=['node_modules/@playwright/mcp/cli.js', *pw['args'][1:]])),
            (browser, dict(pw, args=[cli.replace('cli.js', r'..\..\..\mine.js'), *pw['args'][1:]])),
            (browser, dict(pw, args=[cli.replace('cli.js', 'index.js'), *pw['args'][1:]])),
            (browser, dict(pw, args=[r'C:\nowhere\node_modules\@playwright\mcp\cli.js', *pw['args'][1:]]))]
        for mine, info in same:
            self.assertTrue(is_older_copy(mine, info), info)
        for mine, info in other:
            self.assertFalse(is_older_copy(mine, info), info)
        # what Leswi ships cannot be read: nothing is an older copy
        with patch('memorynet.paths.runtime_dir', return_value=self.root / 'nothing'):
            self.assertFalse(is_older_copy(search, ddg))
            self.assertFalse(is_older_copy(browser, pw))

    def test_clearing_the_copy_she_saw_never_deletes_another_plugin_put_there_meanwhile(self):
        from memorynet.skills import _digest
        old = self.put('search', dict(self.ddg(), id='search', type='mcp'))
        seen = self.plugins.get('search')
        self.assertTrue(seen['builtin'] and seen['leftover_mark'])
        # meanwhile the folder became another search plugin of hers (the list she saw is the cached one)
        (old / 'plugin.json').write_text(json.dumps({'id': 'search', 'type': 'mcp', 'command': 'uvx',
                                                     'args': ['duckduckgo-mcp-server-plus']}), encoding='utf-8')
        (self.root / 'plugins' / 'plugins.json').write_text(json.dumps({'search': {'state': 'on', 'hash': _digest(old)}}),
                                                            encoding='utf-8')
        with self.assertRaises(ValueError):
            self.plugins.clear_copy('search', seen['leftover_mark'])
        self.assertTrue((old / 'plugin.json').is_file())
        now = self.plugins.get('search')
        self.assertFalse(now['builtin'])
        self.assertEqual(now['state'], 'on')
        # an older copy put back under another folder name is not the one she saw either
        old2 = self.put('search-old', dict(self.ddg('ddg2'), id='search', type='mcp'))
        (old / 'plugin.json').unlink()
        old.rmdir()
        self.plugins._listed = (0.0, None)
        self.assertEqual(self.plugins.get('search')['leftover'], str(old2))
        with self.assertRaises(ValueError):
            self.plugins.clear_copy('search', seen['leftover_mark'])
        self.assertTrue(old2.exists())
        self.plugins.clear_copy('search', self.plugins.get('search')['leftover_mark'])
        self.assertFalse(old2.exists())

    def test_the_code_an_older_copy_runs_is_looked_at_again_before_it_is_deleted(self):
        # her plugin folder stays as she saw it; the package it starts was edited after the list was shown
        old = self.put('search', dict(self.ddg(), id='search', type='mcp'))
        seen = self.plugins.get('search')
        self.assertEqual(seen['leftover'], str(old))
        (self.root / 'ddg' / 'duckduckgo_mcp_server' / 'server.py').write_bytes(b'# mine now')
        with self.assertRaises(ValueError):
            self.plugins.clear_copy('search', seen['leftover_mark'])
        self.assertTrue((old / 'plugin.json').is_file())
        self.plugins._listed = (0.0, None)
        self.assertFalse(self.plugins.get('search')['builtin'])  # hers now, listed again

    def test_the_older_copy_is_looked_at_again_before_it_is_deleted(self):
        import _winapi
        cli = self.install()
        old = self.put('pw-old', self.browser(cli))
        seen = self.plugins.get('playwright')
        self.assertEqual(seen['leftover'], str(old))
        (old / 'plugin.json').write_text(json.dumps({'id': 'playwright', 'type': 'mcp', 'command': 'other'}), encoding='utf-8')
        with self.assertRaises(ValueError):  # changed since it was listed: not the older copy any more
            self.plugins.clear_copy('playwright', seen['leftover_mark'])
        self.assertTrue(old.exists())
        # Still an older copy, but the manifest bytes changed since she saw it.
        (old / 'plugin.json').write_text(json.dumps(self.browser(cli), indent=2), encoding='utf-8')
        with self.assertRaises(ValueError):
            self.plugins.clear_copy('playwright', seen['leftover_mark'])
        self.assertTrue(old.exists())
        # a junction in the data folder is never followed, even to a real older copy
        elsewhere = self.root / 'elsewhere'
        elsewhere.mkdir()
        (elsewhere / 'plugin.json').write_text(json.dumps(self.browser(cli)), encoding='utf-8')
        (old / 'plugin.json').unlink()
        old.rmdir()
        _winapi.CreateJunction(str(elsewhere), str(old))
        self.plugins._listed = (0.0, None)
        self.assertFalse(self.plugins.get('playwright')['builtin'])
        self.assertFalse(self.plugins.get('playwright')['leftover'])
        with self.assertRaises(ValueError):
            self.plugins.clear_copy('playwright', seen['leftover_mark'])
        self.assertTrue((elsewhere / 'plugin.json').is_file())
        os.rmdir(old)

    def test_a_package_folder_linked_to_a_version_of_her_own_is_her_plugin(self):
        import _winapi
        from memorynet.plugins import BUILTIN, copy_mark, is_older_copy
        # node_modules\@playwright\mcp is a junction (as npm link makes) to a folder of hers, even one holding the
        # very same files: node runs it from there (Codex review 2026-12-06)
        mine = self.lay('my-playwright', 'vendor-browser') / 'node_modules' / '@playwright' / 'mcp'
        linked = self.lay('linked', 'vendor-browser') / 'node_modules' / '@playwright'
        for f in (linked / 'mcp').iterdir():
            f.unlink()
        (linked / 'mcp').rmdir()
        _winapi.CreateJunction(str(mine), str(linked / 'mcp'))
        try:
            # with or without the official source address kept: what runs is still her version
            for keep_source in (False, True):
                info = self.browser(str(linked / 'mcp' / 'cli.js'))
                if not keep_source:
                    info.pop('source')
                folder = self.put(f'pw-mine{int(keep_source)}', info)
                self.plugins._listed = (0.0, None)
                p = self.plugins.get('playwright')
                self.assertFalse(p['builtin'], keep_source)  # hers, listed and working; Leswi's own stands aside
                self.assertEqual(pathlib.Path(p['folder']), folder)
                self.assertFalse(p['leftover'])
                with self.assertRaises(ValueError):
                    self.plugins.clear_copy('playwright', f'{folder.name}:x')
                with self.assertRaises(ValueError):
                    self.plugins.clear_copy('playwright', copy_mark(folder))
                # the check clear_copy makes again before deleting says the same
                self.assertFalse(is_older_copy(json.loads((BUILTIN / 'playwright/plugin.json').read_text(encoding='utf-8')),
                                               json.loads((folder / 'plugin.json').read_text(encoding='utf-8')), fresh=True))
                self.assertTrue((folder / 'plugin.json').is_file() and (mine / 'cli.js').is_file())
                (folder / 'plugin.json').unlink()
                folder.rmdir()
        finally:
            os.rmdir(linked / 'mcp')

    def test_a_matching_page_with_a_different_permission_scope_is_left_alone(self):
        from memorynet.plugins import BUILTIN, copy_mark
        from memorynet.skills import _digest
        old = self.usage_copy('usage-monitor', (BUILTIN / 'usage-monitor' / 'index.html').read_bytes())
        info = self.legacy('usage-monitor')
        info['panel']['data'] = ['usage']
        (old / 'plugin.json').write_text(json.dumps(info), encoding='utf-8')
        self.plugins._save({'usage-monitor': {'state': 'on', 'hash': _digest(old)}})
        panel = self.plugins.get('usage-monitor')
        self.assertFalse(panel['builtin'])
        self.assertEqual(panel['panel']['data'], ['usage'])
        self.assertFalse(panel['leftover'])
        with self.assertRaises(ValueError):
            self.plugins.clear_copy('usage-monitor', copy_mark(old))
        self.assertTrue((old / 'index.html').is_file())

    def test_browser_changes_and_extra_files_are_preserved_even_after_confirmation(self):
        from memorynet.plugins import copy_mark
        from memorynet.skills import _digest
        info = self.browser(self.install())
        old = self.put('pw-old', info)
        seen = self.plugins.get('playwright')['leftover_mark']
        self.assertTrue(seen)
        custom = dict(info, args=info['args'][:-1] + [str(self.root / 'my-screenshots')])
        manifest = old / 'plugin.json'
        manifest.write_text(json.dumps(custom), encoding='utf-8')
        self.plugins._save({'playwright': {'state': 'on', 'hash': _digest(old)}})
        self.assertFalse(self.plugins.get('playwright')['builtin'])
        self.assertEqual(self.plugins.mcp_servers()['playwright']['args'][-1], custom['args'][-1])
        with self.assertRaises(ValueError):
            self.plugins.clear_copy('playwright', copy_mark(old))
        self.assertEqual(json.loads(manifest.read_text(encoding='utf-8')), custom)
        manifest.write_text(json.dumps(info), encoding='utf-8')
        note = old / 'SKILL.md'
        note.write_text('Keep this', encoding='utf-8')
        self.plugins._listed = (0.0, None)
        self.assertFalse(self.plugins.get('playwright')['builtin'])
        self.assertFalse(self.plugins.get('playwright')['leftover'])
        for mark in (seen, copy_mark(old)):
            with self.assertRaises(ValueError):
                self.plugins.clear_copy('playwright', mark)
        self.assertEqual(note.read_text(encoding='utf-8'), 'Keep this')
        self.assertTrue(manifest.is_file())

    def test_runtime_checks_each_directory_once_and_rechecks_changed_files(self):
        from memorynet import plugins
        info = {'runtime': ['vendor-web', 'vendor-mcp']}
        folder = self.shipped / 'vendor-web/duckduckgo_mcp_server'
        with patch.object(os, 'scandir', wraps=os.scandir) as scan:
            self.assertEqual(plugins.runtime_missing(info), [])
            self.assertEqual(sum(args[0] == folder for args, _ in scan.call_args_list), 1)
        server = folder / 'server.py'
        server.write_bytes(b'changed')
        self.assertEqual(plugins.runtime_missing(info), ['vendor-web'])
        server.write_bytes(self.SHIPPED['vendor-web']['duckduckgo_mcp_server/server.py'])
        self.assertEqual(plugins.runtime_missing(info), [])
        server.unlink()
        server.mkdir()
        self.assertEqual(plugins.runtime_missing(info), ['vendor-web'])
        server.rmdir()
        self.assertEqual(plugins.runtime_missing(info), ['vendor-web'])

    def test_an_incomplete_builtin_leaves_the_working_search_and_its_files_in_place(self):
        from memorynet.mcp_list import _expand
        from memorynet.skills import _digest
        info = self.ddg()
        old = self.put('search', info)
        self.plugins._save({'search': {'state': 'on', 'hash': _digest(old)}})
        for rel in ('vendor-web/duckduckgo_mcp_server/__init__.py', 'vendor-mcp/mcp/client/stdio/__init__.py'):
            with self.subTest(rel=rel):
                seen = self.plugins.get('search')['leftover_mark']
                self.assertTrue(seen)
                missing = self.shipped / rel
                data = missing.read_bytes()
                missing.unlink()
                try:
                    with self.assertRaises(ValueError):
                        self.plugins.clear_copy('search', seen)
                    listed = self.plugins.get('search')
                    self.assertFalse(listed['builtin'])
                    self.assertFalse(listed['leftover'])
                    self.assertEqual(self.plugins.mcp_servers()['search']['args'], [_expand(a) for a in info['args']])
                    self.assertTrue((old / 'plugin.json').is_file())
                finally:
                    missing.write_bytes(data)
                    self.plugins._listed = (0.0, None)
        self.assertTrue(self.plugins.get('search')['leftover_mark'])

    def test_search_and_browser_start_from_the_runtime_folder(self):
        with patch('memorynet.paths.runtime_dir', return_value=self.runtime):
            listed = {p['id']: p for p in self.plugins.all()}
            for pid in ('search', 'playwright'):
                self.assertIn('软件自带的组件不全', listed[pid]['problem'])
            self.assertFalse({'search', 'playwright'} & set(self.plugins.mcp_servers()))
            self.ship_runtime()
            self.plugins._listed = (0.0, None)
            servers = self.plugins.mcp_servers()
        search, browser = servers['search'], servers['playwright']
        self.assertEqual(search['members'], ['deepseek', 'gemini'])
        self.assertEqual(search['when'], 'always')
        self.assertTrue(pathlib.Path(search['args'][0]).is_file())  # Leswi's own pyplugin.py
        self.assertEqual(search['args'][1].split(';'), [str(self.runtime) + '/vendor-web', str(self.runtime) + '/vendor-mcp'])
        self.assertEqual(browser['command'], str(self.runtime) + '/vendor-browser/node.exe')
        self.assertEqual(browser['when'], 'work')
        self.assertNotIn('{', ' '.join(browser['args']))

    @unittest.skipUnless((runtime_dir() / 'vendor-web' / 'duckduckgo_mcp_server').is_dir() and VENDOR.is_dir(),
                         'runtime web search is not installed here')
    def test_web_search_falls_back_for_blocks_but_not_for_empty_results(self):
        import asyncio
        from unittest.mock import AsyncMock
        from memorynet.mcp_client import _sdk
        paths = [str(runtime_dir() / 'vendor-web'), str(VENDOR)]
        with patch.object(sys, 'path', paths + sys.path):
            _sdk()  # Set up pywin32 even when this test runs without the bridge tests.
            from memorynet import search_gateway as search
            ctx = AsyncMock()
            with patch.object(search.searcher, '_request_httpx', side_effect=[
                    (202, 'challenge'), (200, '<html>no matches</html>'), (403, '')]), \
                    patch.object(search, '_bing', side_effect=[
                        [search.ddg.SearchResult('假网页', 'https://example.org/result', '假摘要', 1)],
                        OSError('fake timeout')]) as bing:
                first = asyncio.run(search.search('假查询', ctx, 1, 'cn-zh'))
                self.assertIn('Bing', first)
                self.assertIn('https://example.org/result', first)
                bing.assert_called_once_with('假查询', 1, 'cn-zh')
                empty = asyncio.run(search.search('真正没匹配', ctx))
                self.assertNotIn('Bing', empty)
                self.assertEqual(bing.call_count, 1)
                error = asyncio.run(search.search('两个来源都不可用', ctx))
                self.assertIn('DuckDuckGo 拒绝了搜索，备用来源 Bing 也未能返回结果。', error)
                self.assertEqual(bing.call_count, 2)

    def test_pyplugin_puts_every_folder_on_the_path(self):
        a, b = self.root / 'a', self.root / 'b'
        a.mkdir()
        b.mkdir()
        (a / 'leswi_mod_a.py').write_text('import leswi_mod_b\nprint(leswi_mod_b.WORD)\n', encoding='utf-8')
        (b / 'leswi_mod_b.py').write_text('WORD = "both"\n', encoding='utf-8')
        pyplugin = pathlib.Path(__file__).resolve().parents[1] / 'memorynet' / 'pyplugin.py'
        out = subprocess.run([sys.executable, '-B', str(pyplugin), f'{a}{os.pathsep}{b}', 'leswi_mod_a'],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.strip(), 'both', out.stderr)


if __name__ == '__main__':
    unittest.main()
