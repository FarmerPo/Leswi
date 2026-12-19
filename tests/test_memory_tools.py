"""The memory net as tools and as a plugin (memory_tools.py, memory_mcp.py; prepared 2026-11-07, not wired in yet)."""
import json
import io
import os
import pathlib
import sys
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from memorynet import chapters, chat_archive, memory_tools
from memorynet.groupchat import GroupChat
from memorynet.paths import runtime_dir
from memorynet.vectors import backfill_documents
from tests.test_caretaker import FakeModels
from tests.test_groupchat import FakeMember

VENDOR = runtime_dir() / 'vendor-mcp'
PLUGIN = pathlib.Path(memory_tools.__file__).with_name('memory_mcp.py')


class RequestTests(unittest.TestCase):
    def test_each_tool_becomes_the_request_fulfil_knows(self):
        self.assertEqual(memory_tools.request_for('memory_search', '{"query": " 存档 备份 "}')[0]['search'], ['存档 备份'])
        self.assertEqual(memory_tools.request_for('memory_open', {'chapter': '第 12 章'})[0]['chapters'], [12])
        self.assertEqual(memory_tools.request_for('memory_open', {'chapter': '工88:3'})[0]['chapters'], ['工88:3'])
        self.assertEqual(memory_tools.request_for('memory_open', {'chapter': '工88:结束'})[0]['chapters'], ['工88:结束'])
        self.assertEqual(memory_tools.request_for('memory_open', {'chapter': '工88:结束:8000'})[0]['chapters'], ['工88:结束:8000'])
        self.assertEqual(memory_tools.request_for('memory_originals', {'ids': [3, '#5', 3]})[0]['originals'], [3, 5])
        self.assertIn('看不懂', memory_tools.request_for('memory_open', {'chapter': '../x'})[1][0])
        self.assertIsNone(memory_tools.request_for('memory_delete', {})[0])


class ChatTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-memtools-')
        self.addCleanup(temp.cleanup)
        root = pathlib.Path(temp.name)
        self.chat = GroupChat(root / 'c', members={'claude': FakeMember('Claude')}, models=FakeModels(),
                              autosave_seconds=3600).start()
        self.addCleanup(lambda: (self.chat.caretaker.stop(save=False), self.chat.net.db.close()))
        self.said = self.chat.net.record('user', '存档前一定要先备份，上次丢了三天进度')
        chapters.index_originals(self.chat.net)

    def test_a_search_goes_through_fulfil_with_its_numbering_and_count(self):
        stats = {}
        tools = memory_tools.MemoryTools(self.chat, 'claude', stats)
        found = tools.run('memory_search', {'query': '备份'})
        self.assertIn('[翻到的 · 第 1 次]', found)
        self.assertIn('三天进度', found)
        self.assertIn('[翻到的 · 第 2 次]', tools.run('memory_originals', {'ids': [self.said]}))
        self.assertEqual(stats['fetches'], 2)

    def test_semantic_lookup_merges_all_sources_and_respects_the_reader(self):
        net, care = self.chat.net, self.chat.caretaker
        user = net.record('user', '旧版的确认卡在合作讨论里消失')
        chapter = self.add_search_chapter(net, '合作讨论中的确认卡', user)
        private = net.record('ai', '旁人自己的私下想法', member='gpt', session=chapters.PRIVATE)
        hidden = net.record('user', '藏起来的旧话')
        chapters.index_originals(net)
        net.db.execute('INSERT INTO hidden_rounds(round) VALUES(?)', (hidden,))
        chapters.add_note(net, 'claude', '待核查内容', '先明确点击卡片是哪一张')
        chapters.add_note(net, 'gpt', '另一个人的便签', '这条只能自己看见')
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as package:
            package.writestr('import.json', json.dumps({'conversations': [dict(source='generic', owner='claude',
                title='导入测试', file='old.txt', entry='', messages=[dict(speaker='甲', text='旧会话里也有开工卡消失的问题', media=[])])]}))
        chat_archive.save(net, archive.getvalue(), organize=True)
        with net.lock:
            chat_archive.save_bookmarks(net.db, 1, {1: 1}, [(1, 1, '旧对话的申请记录', '核对卡片', '', '')])
        query = 'Why did the approval card disappear?'
        self.assertIn('没有找到', memory_tools.MemoryTools(self.chat, 'claude').run('memory_search', {'query': query}))
        vector = care.models.embed([query], query=True)[0]
        care.chapter_vectors.put(chapter, vector)
        for original in (user, private, hidden):
            care.original_vectors.put(original, vector)
        with patch.object(care.models, 'embed', side_effect=lambda texts, **_: [vector] * len(texts)):
            backfill_documents(net, 'self_notes', care.models)
            backfill_documents(net, 'work_import_lines', care.models)
            backfill_documents(net, 'work_import_chapters', care.models)
        result = memory_tools.MemoryTools(self.chat, 'claude').run('memory_search', {'query': query})
        for text in ('合作讨论中的确认卡', '旧版的确认卡在合作讨论里消失', '先明确点击卡片是哪一张', '旧会话里也有开工卡消失的问题', '旧对话的申请记录'):
            self.assertIn(text, result)
        for text in ('旁人自己的私下想法', '藏起来的旧话', '另一个人的便签'):
            self.assertNotIn(text, result)
        self.assertEqual(result.count(f'原话 #{user}（'), 1)

    def test_exact_filenames_versions_and_original_numbers_are_first(self):
        net = self.chat.net
        other = net.record('user', 'chapters py 0 1 269 这些散词相邻，但不是实际文件名和版本号。')
        said = net.record('user', '项目从 chapters.py 读到版本 0.1.269。')
        chapters.index_originals(net)
        for query in ('chapters.py', '0.1.269', '哪里提过 chapters.py 这个文件？', f'#{said}'):
            with self.subTest(query=query):
                result = memory_tools.MemoryTools(self.chat, 'claude').run('memory_search', {'query': query})
                first = next(line for line in result.splitlines() if '原话 #' in line)
                self.assertIn(f'原话 #{said}（', first)
                self.assertNotIn(f'原话 #{other}（', first)

    def test_all_keywords_rank_before_semantic_matches_in_every_source(self):
        net, care = self.chat.net, self.chat.caretaker
        query = '开工卡 只读'
        vector = care.models.embed([query], query=True)[0]
        distractors = [f'语义干扰 {i}' for i in range(6)]
        for title in distractors:
            original = net.record('user', title)
            chapter = self.add_search_chapter(net, title, original)
            care.chapter_vectors.put(chapter, vector)
            care.original_vectors.put(original, vector)
            chapters.add_note(net, 'claude', title, '无关笔记')
        chapter_title = '只读讨论里的开工卡'
        original_text = '只读的时候还会弹出开工卡'
        self.add_search_chapter(net, chapter_title, net.record('user', '接着验收'))
        net.record('user', original_text)
        net.record('user', '只读这项单独讨论')
        chapters.index_originals(net)
        chapters.add_note(net, 'claude', '只读注意事项', '记得核对开工卡')

        imported_title = '只读设置和开工卡的旧讨论'
        imported_text = '只读期间的开工卡提示'
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as package:
            package.writestr('import.json', json.dumps({'conversations': [dict(
                source='generic', owner='claude', title='旧测试', file='old.txt', entry='',
                messages=[dict(speaker='甲', text=line, media=[]) for line in [*distractors, imported_text]])]}))
        chat_archive.save(net, archive.getvalue(), organize=True)
        with net.lock:
            titles = [*distractors, imported_title]
            chat_archive.save_bookmarks(net.db, 1, {i: i for i in range(1, len(titles) + 1)},
                                        [(i, i, title, '', '', '') for i, title in enumerate(titles, 1)])
        with patch.object(care.models, 'embed',
                          side_effect=lambda texts, **_: [vector * ('语义干扰' in text) for text in texts]):
            for source in ('self_notes', 'work_import_lines', 'work_import_chapters'):
                backfill_documents(net, source, care.models)

        result = memory_tools.MemoryTools(self.chat, 'claude').run('memory_search', {'query': query})
        full_matches = (chapter_title, original_text, '记得核对开工卡', imported_title, imported_text)
        self.assertIn('语义干扰', result)
        first_semantic = result.index('语义干扰')
        for expected in full_matches:
            with self.subTest(expected=expected):
                self.assertIn(expected, result)
                self.assertLess(result.index(expected), first_semantic)
        self.assertNotIn('只读这项单独讨论', result)
        with patch.object(care, 'search_vector', return_value=None):
            lexical = memory_tools.MemoryTools(self.chat, 'claude').run('memory_search', {'query': query})
        self.assertIn('只读这项单独讨论', lexical)

    def add_search_chapter(self, net, title, original):
        chapter = net.db.execute('INSERT INTO chapters(title, first_round, last_round, created, updated) '
                                 "VALUES(?, ?, ?, '', '')", (title, original, original)).lastrowid
        net.db.execute('INSERT INTO chapter_rounds VALUES(?,?)', (chapter, original))
        net.db.execute('INSERT INTO chapter_index(rowid, words) VALUES(?,?)', (chapter, chapters.index_text(title)))
        return chapter

    def test_search_keeps_an_own_note_when_chapters_and_originals_fill_the_result(self):
        net = self.chat.net
        title, body = '新版工具自测', '纸船停在三号桥下'
        for i in range(5):
            # Chapter and original hits use separate records so ten distinct result positions can still be filled.
            self.add_search_chapter(net, f'{title} {body} · {i}', net.record('user', f'只写进章节的消息 {i}'))
            net.record('user', f'{title} {body} · {i}')
        chapters.index_originals(net)
        chapters.add_note(net, 'claude', title, body, None)
        chapters.add_note(net, 'gpt', title, '别人的私有笔记', None)
        tools = memory_tools.MemoryTools(self.chat, 'claude')

        for query in (title, body):
            with self.subTest(query=query):
                result = tools.run('memory_search', {'query': query})
                self.assertIn(f'我记下的 · {title}：{body}', result)
                self.assertNotIn('别人的私有笔记', result)
                self.assertEqual(result.count('（可以打开）'), 5)
                self.assertEqual(result.count('原话 #'), 4)
                self.assertIn('另有1条未送', result)

    def test_search_groups_a_matching_bookmark_and_originals_and_reaches_other_chapters(self):
        net = self.chat.net
        query = '星轨校验'
        first = net.record('user', query)
        chapter = self.add_search_chapter(net, query, first)
        related = [net.record('ai', f'{query} · 片段{i}', member='claude') for i in range(5)]
        side = net.record('user', f'{query} ' + '没有用的填充字 ' * 25, lane='另一个附栏')
        side_chapter = self.add_search_chapter(net, '另一个标题', side)
        unplaced = [net.record('user', f'{query} 未分章 {i}') for i in range(2)]
        chapters.index_originals(net)

        tools = memory_tools.MemoryTools(self.chat, 'claude')
        result = tools.run('memory_search', {'query': query})
        blocks = result.split('\n\n')
        matching = [block for block in blocks if f'第 {chapter} 章' in block]
        self.assertEqual(len(matching), 1)
        self.assertIn('（可以打开）', matching[0])
        self.assertIn(f'原话 #{first}（', matching[0])
        self.assertIn(f'原话 #{related[0]}（', matching[0])
        self.assertIn('片段0', matching[0])
        for original in related:
            self.assertRegex(matching[0], rf'#{original}\b')
        self.assertTrue(any(f'第 {side_chapter} 章（在附栏「另一个附栏」聊的） · 原话 #{side}（' in block
                            for block in blocks if block != matching[0]))
        self.assertEqual(sum(any(f'还没分章 · 原话 #{i}（' in block for i in unplaced) for block in blocks), 2)

    def test_only_an_open_round_may_look(self):
        rounds = memory_tools.Rounds()
        token = rounds.open(self.chat, 'claude')
        self.assertIn('三天进度', rounds.answer({'token': token, 'name': 'memory_search', 'arguments': {'query': '备份'}})['text'])
        rounds.close(token)
        self.assertIn('已经结束', rounds.answer({'token': token, 'name': 'memory_search', 'arguments': {'query': '备份'}})['text'])
        self.assertIn('已经结束', rounds.answer({'token': 'guess', 'name': 'memory_search'})['text'])


class StandaloneTests(unittest.TestCase):
    def test_english_tool_catalog_keeps_names_and_schema_values(self):
        import subprocess
        env = {k: v for k, v in os.environ.items() if not k.startswith('LESWI_MEMORY_')}
        env['LESWI_MEMORY_ENGLISH'] = '1'
        env['LESWI_MEMORY_SCOPE'] = 'review'
        done = subprocess.run([sys.executable, '-I', '-B', str(PLUGIN)], env=env, timeout=30,
                              capture_output=True, check=True,
                              input=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n')
        listed = {tool['name']: tool for tool in json.loads(done.stdout)['result']['tools']}
        native = {tool['name']: tool for tool in memory_tools.offered_tools(review=True, english=True)}
        chinese = {tool['name']: tool for tool in memory_tools.offered_tools(review=True)}
        self.assertEqual(listed.keys(), chinese.keys())
        for name, tool in listed.items():
            self.assertEqual(tool['description'], native[name]['description'])
            self.assertEqual(tool['inputSchema'], native[name]['parameters'])
            self.assertNotEqual(tool['description'], chinese[name]['description'])
        handoff = listed['handoff']['inputSchema']['properties']
        self.assertEqual(handoff['review']['enum'], ['单独审', '不用审'])
        self.assertEqual(handoff['reason']['description'], 'Reason for review')

    def test_the_plugin_needs_only_the_standard_library(self):
        """-I keeps the project, vendor folders and user site out (2026-11-19: the SDK import was 0.7 s a round)."""
        import subprocess
        messages = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
                     'params': {'protocolVersion': '2099-01-01', 'capabilities': {}, 'clientInfo': {'name': 't', 'version': '1'}}},
                    {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                    {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
                    {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'memory_delete', 'arguments': {}}},
                    {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call', 'params': {'name': 'memory_search', 'arguments': {'query': 'x'}}},
                    {'jsonrpc': '2.0', 'id': 5, 'method': 'resources/list'}]
        env = {k: v for k, v in os.environ.items() if not k.startswith('LESWI_MEMORY_')}
        done = subprocess.run([sys.executable, '-I', '-B', str(PLUGIN)], env=env, timeout=30, capture_output=True,
                              input=''.join(json.dumps(m) + '\n' for m in messages).encode('utf-8'))
        replies = {r['id']: r for r in map(json.loads, done.stdout.decode('utf-8').splitlines())}
        self.assertEqual(done.stderr, b'')
        self.assertEqual(sorted(replies), [1, 2, 3, 4, 5])
        self.assertEqual(replies[1]['result']['protocolVersion'], '2025-11-25')  # unknown asked: our newest
        self.assertEqual(replies[1]['result']['capabilities'], {'tools': {}})
        self.assertEqual([t['name'] for t in replies[2]['result']['tools']], [t['name'] for t in memory_tools.TOOLS])
        self.assertEqual(replies[2]['result']['tools'][0]['inputSchema'], memory_tools.TOOLS[0]['parameters'])
        self.assertIn('没有这个记忆工具', replies[3]['result']['content'][0]['text'])
        self.assertIn('没有接上', replies[4]['result']['content'][0]['text'])
        self.assertEqual(replies[5]['error']['code'], -32601)


@unittest.skipUnless(VENDOR.is_dir(), 'runtime/vendor-mcp is not installed here')
class PluginTests(unittest.TestCase):
    def test_claude_and_codex_reach_the_same_fulfil_through_the_plugin(self):
        from memorynet.mcp_client import Bridge
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])).decode('utf-8'))
                seen.append(body)
                data = json.dumps({'text': f"{body['name']}:{json.dumps(body['arguments'], ensure_ascii=False)}"},
                                  ensure_ascii=False).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        entry = {'command': sys.executable, 'args': ['-B', str(PLUGIN), str(VENDOR)], 'approve': True, 'when': 'always',
                 'tools': [], 'note': '', 'env': {'LESWI_MEMORY_URL': f'http://127.0.0.1:{server.server_port}/api/memory_tool',
                                                   'LESWI_MEMORY_TOKEN': 'round-token'}}
        bridge = Bridge({'memory': entry}).start()
        try:
            self.assertEqual(sorted(t['name'] for t in bridge.tools),
                             ['mcp__memory__handoff', 'mcp__memory__memory_open', 'mcp__memory__memory_originals',
                              'mcp__memory__memory_search', 'mcp__memory__note_self', 'mcp__memory__open_item',
                              'mcp__memory__preview_chat_sample', 'mcp__memory__request_addon_install',
                              'mcp__memory__request_chat_import',
                              'mcp__memory__search_chat_sources', 'mcp__memory__skill_read',
                              'mcp__memory__write_delivery_file'])
            for tool in bridge.tools:
                registered = next(t for t in memory_tools.TOOLS if tool['name'].endswith('__' + t['name']))
                self.assertEqual(tool['parameters'], registered['parameters'])
                self.assertEqual(tool['description'], registered['description'])
            self.assertEqual(bridge.call('mcp__memory__memory_search', '{"query": "备份"}'), 'memory_search:{"query": "备份"}')
            self.assertEqual(bridge.call('mcp__memory__memory_originals', '{"ids": [3, 5]}'), 'memory_originals:{"ids": [3, 5]}')
            for name, arguments in (
                ('search_chat_sources', {'platform': 'claude-code', 'query': '样本'}),
                ('preview_chat_sample', {'session_id': 'sample-1'}),
                ('request_chat_import', {'conversations': ['sample-1', 'sample-2']}),
                ('request_addon_install', {'original': 202}),
            ):
                encoded = json.dumps(arguments, ensure_ascii=False)
                self.assertEqual(bridge.call('mcp__memory__' + name, encoded), f'{name}:{encoded}')
            self.assertNotIn('chat_import_files', memory_tools.NAMES)
        finally:
            bridge.close()
        self.assertEqual({b['token'] for b in seen}, {'round-token'})


if __name__ == '__main__':
    unittest.main()
