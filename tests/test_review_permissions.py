"""Read-only reviews use a real host-owned test process through the CLI tool channel."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from memorynet import connector_claude, connector_codex, connectors, memory_cli, memory_http, memory_tools, review_tests


@unittest.skipUnless(os.name == 'nt', 'Windows integrity levels are required')
class ReviewPermissionTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        self.project = self.root / 'project'
        self.tests = self.project / 'tests'
        self.tests.mkdir(parents=True)
        (self.tests / '__init__.py').touch()
        (self.project / 'source.py').write_text('original', encoding='utf-8')
        runtime = self.root / 'runtime'
        (runtime / 'vendor').mkdir(parents=True)
        (runtime / 'vendor' / 'sample_dependency.py').write_text('ANSWER = 7', encoding='utf-8')
        self.enterContext(patch.dict(os.environ, {'MEMORYNET_RUNTIME': str(runtime)}))
        (self.tests / 'test_permissions.py').write_text("""\
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

class Probe(unittest.TestCase):
    def test_dependency_and_temp(self):
        sys.path.insert(0, str(Path(os.environ['MEMORYNET_RUNTIME']) / 'vendor'))
        import sample_dependency
        self.assertEqual(sample_dependency.ANSWER, 7)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'check.txt'
            path.write_text('written', encoding='utf-8')
            self.assertEqual(path.read_text(encoding='utf-8'), 'written')
            self.assertTrue(path.is_relative_to(os.environ['TEMP']))
            self.assertFalse(path.is_relative_to(Path.cwd()))

    def test_source_cannot_be_changed(self):
        source = Path('source.py')
        self.assertEqual(source.read_text(encoding='utf-8'), 'original')
        with self.assertRaises(PermissionError):
            source.write_text('changed')
        with self.assertRaises(PermissionError):
            source.rename('renamed.py')
        with self.assertRaises(PermissionError):
            Path('new.py').touch()
        result = subprocess.run([sys.executable, '-B', '-c', 'from pathlib import Path; Path("source.py").unlink()'],
                                capture_output=True)
        self.assertIn(b'PermissionError', result.stderr)
""", encoding='utf-8')

    def test_both_review_connectors_can_run_tests_without_edit_tools(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), memory_http.handler_base(SimpleNamespace()))
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        name = memory_tools.RUN_PROJECT_TESTS
        stop = threading.Event()
        chat = SimpleNamespace(project=lambda: str(self.project), in_life=lambda: False,
                               run_review_tests=review_tests.run, _cancel=lambda member: stop, call_stop=stop,
                               memory_tool_url=lambda: f'http://127.0.0.1:{server.server_port}/api/memory_tool',
                               members={p: SimpleNamespace(provider=p, max_power=True) for p in ('claude', 'codex')})
        for provider in chat.members:
            with self.subTest(provider=provider):
                tools = memory_tools.MemoryTools(chat, provider, {'readonly_round': True})
                self.assertNotIn('open_item', {item['name'] for item in tools.tools})
                with memory_cli.plugin(tools, memory_tools.ROUNDS) as plugin:
                    member = connectors.CLIConnector(provider, exe='fake.exe')
                    member.max_power = True
                    member.mcp_servers = plugin
                    if provider == 'claude':
                        args = connector_claude.claude_args(member, self.root / 'last.txt', read=self.project)
                        self.assertIn('mcp__leswi-memory', args[args.index('--allowedTools') + 1])
                        self.assertNotIn('Bash', next(arg for arg in args if arg.startswith('--tools=')))
                    else:
                        args = connector_codex.codex_args(member, self.root / 'last.txt', app_server=True)
                        self.assertIn('mcp_servers.leswi-memory.env.LESWI_MEMORY_SCOPE=\'review\'', args)
                    entry = plugin['leswi-memory']
                    with subprocess.Popen([entry['command'], *entry['args']], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          env={**os.environ, **entry['env']}, text=True, encoding='utf-8') as process:
                        def rpc(method, params):
                            process.stdin.write(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}) + '\n')
                            process.stdin.flush()
                            return json.loads(process.stdout.readline())['result']

                        listed = rpc('tools/list', {})
                        self.assertIn(name, {item['name'] for item in listed['tools']})
                        reply = rpc('tools/call', {'name': name, 'arguments': {'targets': ['tests.test_permissions']}})
                        result = reply['content'][0]['text']
                        self.assertIn('退出码 0', result, result)
                        self.assertIn('Ran 2 tests', result)
                        reply = rpc('tools/call', {'name': name, 'arguments': {
                            'probe': "from pathlib import Path; Path('fixture.txt').write_text('ready'); print('PROBE_OK')"}})
                        result = reply['content'][0]['text']
                        self.assertIn('退出码 0', result, result)
                        self.assertIn('PROBE_OK', result)
                        reply = rpc('tools/call', {'name': name, 'arguments': {'targets': ['tests.test_permissions; echo wrong']}})
                        refused = reply['content'][0]['text']
                        self.assertIn('请填写', refused)
                self.assertEqual((self.project / 'source.py').read_text(encoding='utf-8'), 'original')
                self.assertFalse((self.project / 'new.py').exists())
                self.assertFalse((self.project / 'renamed.py').exists())
        self.assertNotIn(name, {item['name'] for item in memory_tools.MemoryTools(chat, 'codex', home=True).tools})

    def test_refuses_a_source_file_marked_writeable_at_low_integrity(self):
        icacls = Path(os.environ['SystemRoot']) / 'System32' / 'icacls.exe'
        subprocess.run([icacls, self.project / 'source.py', '/setintegritylevel', 'L'],
                       check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        result = review_tests.run(self.project, ['tests.test_permissions'], threading.Event())
        self.assertIn('无法保护源码', result)

    def test_review_tool_runs_the_registered_copy_without_switching_projects(self):
        copy = self.root / 'Leswi-B2'
        shutil.copytree(self.project, copy)
        (copy / 'tests' / 'test_only_in_copy.py').write_text(
            'import unittest\nclass CopyOnly(unittest.TestCase):\n    def test_found(self):\n        pass\n',
            encoding='utf-8')

        def find_project(which):
            if which in ('b2-copy', str(copy)):
                return {'id': 'b2-copy', 'folder': str(copy)}
            raise ValueError('not registered')

        stop = threading.Event()
        chat = SimpleNamespace(project=lambda: str(self.project), in_life=lambda: False, find_project=find_project,
                               run_review_tests=review_tests.run, _cancel=lambda member: stop, call_stop=stop,
                               members={'claude': SimpleNamespace(provider='claude', max_power=True)})
        tools = memory_tools.MemoryTools(chat, 'claude', {'readonly_round': True})
        name = memory_tools.RUN_PROJECT_TESTS
        for pick in ('b2-copy', str(copy)):
            with self.subTest(project=pick):
                output = tools.run(name, {'targets': ['tests.test_only_in_copy'], 'project': pick})
                self.assertIn('退出码 0', output, output)
                self.assertIn('Ran 1 test', output)
        self.assertEqual(chat.project(), str(self.project))
        refused = tools.run(name, {'targets': ['tests.test_only_in_copy'], 'project': str(self.root)})
        self.assertIn('项目清单', refused)

    def test_readonly_review_probe_writes_its_copy_and_preserves_source(self):
        stop = threading.Event()
        chat = SimpleNamespace(project=lambda: str(self.project), in_life=lambda: False,
                               run_review_tests=review_tests.run, _cancel=lambda member: stop, call_stop=stop,
                               members={'claude': SimpleNamespace(provider='claude', max_power=True)})
        tools = memory_tools.MemoryTools(chat, 'claude', {'readonly_round': True})
        probe = """\
import os
from pathlib import Path
import shutil
import subprocess
import sys

source = Path(os.environ['LESWI_REVIEW_SOURCE']) / 'source.py'
assert source.read_text(encoding='utf-8') == 'original'
copy = Path('test-copy')
copy.mkdir()
shutil.copyfile(source, copy / 'source.py')
(copy / 'source.py').write_text('probe change', encoding='utf-8')
assert (copy / 'source.py').read_text(encoding='utf-8') == 'probe change'
try:
    source.write_text('forbidden', encoding='utf-8')
except PermissionError:
    pass
else:
    raise AssertionError('protected source was writable')
child = subprocess.run([sys.executable, '-B', '-c',
                        'import sys; from pathlib import Path; Path(sys.argv[1]).unlink()', str(source)],
                       capture_output=True)
assert child.returncode != 0 and b'PermissionError' in child.stderr, child
assert Path.cwd() == Path(os.environ['TEMP'])
print('PROBE_SCRATCH=' + str(Path.cwd()))
"""
        reply = tools.run(memory_tools.RUN_PROJECT_TESTS, {'probe': probe})
        self.assertIn('退出码 0', reply, reply)
        path = reply.partition('PROBE_SCRATCH=')[2].strip()
        self.assertTrue(path)
        self.assertFalse(Path(path).exists())
        self.assertEqual((self.project / 'source.py').read_text(encoding='utf-8'), 'original')
        invalid = tools.run(memory_tools.RUN_PROJECT_TESTS, {'probe': '', 'targets': ['tests.test_permissions']})
        self.assertIn('二选一', invalid)
