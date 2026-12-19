"""Static architecture gates for section 4.5 of the 2026-11-10 plan."""
import ast
import importlib.util
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1] / 'memorynet'

# Target layers from section 2, not the highest dependency a file has today.
# Mixed files keep their named target responsibility until the planned split.
LAYERS = {
    '__init__': 1,  # Public storage facade.
    'paths': 0, 'protect': 0, 'private_media': 0, 'secret_scrub': 0, 'tags': 0, 'task_clock': 0, 'prompt_locale': 0,
    'vendor': 0, 'version': 0, 'media_process': 0, 'media_image': 0, 'media_image_format': 0,
    'qwen_voice_worker': 0,  # Runs in the optional local voice runtime.
    'process_tree': 0,  # Starting and ending a member's process tree; imports nothing of Leswi.
    'nohome': 0,  # The home's names doing nothing, for the user build without it (12-08); imports nothing of Leswi.
    'originals': 1, 'net': 1, 'usage_ledger': 1, 'worklog': 1, 'work_archive': 1, 'worklog_receipts': 1, 'request_trace': 1,
    'startnotes': 1,  # Long-job start notes in the project folder; imports nothing of Leswi.
    'quota': 1,  # Account quota snapshots; reads connectors by attribute, never imports them.
    'progress': 1,  # Observed execution records; no feature or window dependencies.
    'chapters': 2, 'life_chapters': 2, 'life_experiences': 2, 'own': 2, 'original_profile': 2, 'original_likeness': 2,
    'persona_biography': 2, 'persona_sources': 2,
    'imported_history': 2,
    'imported_transcript': 2,  # Her window's opening history: a reference to the newest imported chat (12-03).
    'vectors': 2, 'textindex': 2, 'chat_archive': 2, 'companion_recall': 2, 'companion_digest': 2, 'companion_slang': 2, 'companion_memory_review': 2,
    'companion_user_profile': 2, 'companion_appointments': 2,
    'life_browse': 2,  # What she saw browsing, kept as her own life memory (12-03).
    'lanes': 2,  # Where a round begins and ends, per side thread (11-19).
    'lane_background': 2,  # What a new side thread takes from the main lane when it begins (12-14).
    'elsewhere': 2,  # One line on what she did last on the other side, home or work (11-19).
    'notes': 2, 'caretaker': 2,  # Tag parsing moved from notes to tags in C0.
    'embed_model': 2,  # The search weights a light install fetches later (12-13); imports only paths.
    'connectors': 3, 'members': 3, 'chatgpt_signin': 3, 'chatgpt_web': 3,
    'connector_codex': 3, 'connector_claude': 3, 'codex_guard': 3, 'connector_gpt': 3, 'connector_deepseek': 3,
    'gpt_tools': 3, 'local_model': 3, 'model_choices': 3, 'deliveries': 3, 'tool_catalog': 3,
    'search_gateway': 3, 'mcp_client': 3, 'mcp_list': 3, 'pyplugin': 3, 'cli_tools': 3, 'mcp_catalog_server': 3,
    'memory_channel': 4, 'memory_cli': 4, 'memory_tools': 4, 'memory_mcp': 4, 'mcp_editor_read': 4, 'fetch': 4, 'tool_registry': 4,
    'layers': 5, 'accounting': 5, 'chat_continuity': 5, 'claude_memory': 3, 'home_wakes': 6,
    'reply_stream': 5,  # Visible reply callbacks and opening/interjection observation.
    'prompt': 5, 'rounds': 5, 'calls': 5, 'life_voice': 5,  # B1: one round, split out of groupchat.
    'bookmark_writer': 6,  # Bookmark request preparation and fallback, kept out of the chat assembly.
    'member_tasks': 6, 'groupchat': 6,  # B1: after the split only the work group's own assembly is left.
    'progress_control': 6,  # Execution controls assemble the feature-level workflow.
    'routing': 6, 'jobs': 6, 'changes': 6, 'projects': 6, 'pictures': 6, 'background_draw': 6, 'life': 6, 'life_delivery': 6, 'life_photos': 6, 'life_leftover': 6, 'companion_rhythm': 6, 'life_material': 6, 'companion_stickers': 6, 'slips': 6,
    'attachments': 6, 'avatar_draw': 6, 'backup': 6, 'build': 6, 'office_preview': 6,
    'checkpoint': 6, 'codemap': 6, 'companion': 6, 'gallery': 6,
    'home': 6, 'homecall': 6, 'homenet': 6, 'homeuser': 6, 'homescene': 6, 'meet': 6, 'modes': 6,  # homescene: B2's home scene
    'homefocus': 6,  # the home route's tenth piece: a stretch of focus
    'homegather': 6,  # the home route's twelfth piece: doing something together
    'homedesk': 6,  # at her desk for the work group (11-15)
    'notepad': 6,  # The user's own notepad in the right column (11-26); never handed to a round.
    'names': 6, 'plugins': 6, 'plugin_import': 6, 'chat_import': 6, 'personacard': 6, 'portable': 6, 'preview': 6,
    'chat_sources': 6, 'chat_direct': 6, 'chat_qq': 6, 'chat_media': 6, 'chat_media_native': 6, 'chat_media_qq': 6, 'chat_media_wechat': 6, 'chat_media_import': 6, 'creation_import': 6, 'imported_stickers': 6, 'builtin_plugins.chat-import.plugin': 6,
    'chat_drafting': 6,  # Shared batching and draft reading for external chats.
    'relay': 6, 'relay_resume': 6, 'release': 6, 'builtin_check': 6, 'review_tests': 6, 'testimpact': 6, 'testproof': 6, 'testjobs': 6, 'skills': 6, 'spaces': 6, 'testrun': 6,
    'versions': 6, 'watch': 6, 'yard_bodies': 6, 'yard_cache': 6,
    'yard_layout': 6, 'yardmotions': 6,
    'app': 7, 'characters': 7, 'dashboard': 7, 'launcher': 7,
    'markdown_view': 7, 'settings_view': 7, 'web': 7, 'web_avatars': 7, 'web_guide': 7, 'web_inventory': 7, 'web_login': 7, 'web_progress': 7, 'web_spaces': 7, 'web_yard': 7, 'web_files': 7, 'web_plugins': 7, 'web_memory': 6, 'memory_http': 7, 'winio': 7, 'tray': 7,
    'win_drag': 7, 'desktop_window': 7, 'window_host': 7, 'sidebar_preview': 7,  # Windows-owned drag source and read-only sidebar summaries.
    'panel_usage': 7,  # Usage panel plugin data (11-25); reuses dashboard's span buckets, served only through web_plugins.
    'web_import': 7,  # The room-bound import dialog, served through web_plugins.
    'web_import_wizard': 7, 'web_import_files': 7,
    'web_voice': 7,
    'web_phone': 7, 'phone': 7, 'phone_qr': 0,
    'web_model': 7,  # The window's side of the light install's model download (12-13).
    'web_import_stage': 7,  # Encrypted draft files used by the import dialog.
    'monthly_review': 7,  # Room-bound reports for the user's window.
}

# Each exception is one directed module edge, never a whole file or layer.
KNOWN_UPWARD = {
    ('chatgpt_signin', 'layers'): 'B1：提示词拼接归一轮，连接层只收请求',
    ('chatgpt_web', 'attachments'): 'D：附件工具由功能登记，连接层不运行具体工具',
    ('connector_codex', 'attachments'): 'D：原 connectors 图片收集原样搬来；附件工具由功能登记',
    ('connectors', 'layers'): 'B1：提示词拼接归一轮，连接层只收请求',
    ('gpt_tools', 'attachments'): 'D：拆开连接与具体工具执行',
    # B1 moved groupchat's edges onto the two round files; the calls themselves are B2's debt.
    ('prompt', 'attachments'): 'B1 / D：附件功能移出一轮骨架，经登记表执行（prompt.py）',
    ('prompt', 'build'): 'B1：动手场景的权限和收尾移到功能层（prompt.py）',
    ('prompt', 'companion'): 'B1 / B2：陪伴场景保留自己的权限与收尾（prompt.py）',
    ('prompt', 'modes'): 'B1：分派移到 routing 功能（prompt.py）',
    ('prompt', 'names'): 'B1：称呼功能移出一轮骨架（prompt.py）',
    ('prompt', 'release'): 'B1：发布归功能层（prompt.py）',
    ('rounds', 'attachments'): 'B1 / D：附件功能移出一轮骨架，经登记表执行（rounds.py）',
    ('rounds', 'build'): 'B1：动手场景的权限和收尾移到功能层（rounds.py）',
    ('rounds', 'companion'): 'B1 / B2：陪伴场景保留自己的权限与收尾（rounds.py）',
    ('rounds', 'modes'): 'B1：分派移到 routing 功能（rounds.py）',
    ('rounds', 'names'): 'B1：称呼功能移出一轮骨架（rounds.py）',
    ('rounds', 'preview'): 'B1：项目预览归动手场景（rounds.py）',
    ('rounds', 'relay'): 'B1 / F：接力归功能层，一轮只交还结果（rounds.py）',
    ('rounds', 'release'): 'B1：发布归功能层（rounds.py）',
    ('rounds', 'skills'): 'B1 / D：技能功能提供已登记的工具（rounds.py）',
    ('connector_deepseek', 'layers'): 'D：原 members 提示词格式转换原样搬来；连接层只收请求',
    ('members', 'names'): 'B1：称呼由上层提供给连接配置',
    ('worklog', 'attachments'): 'D：拆出图片字节处理，记录层不依赖附件功能',
}

# D expands the same configuration cycles through the moved provider files.
# No new responsibility or upward exception is admitted here.
KNOWN_CYCLES = (
    ('connectors', 'connector_codex', 'model_choices'),
    ('connectors', 'connector_claude', 'model_choices'),
    ('connectors', 'connector_gpt', 'model_choices'),
    ('members', 'connector_deepseek', 'model_choices'),
    ('chatgpt_signin', 'model_choices', 'connectors', 'connector_gpt'),
    ('chatgpt_signin', 'model_choices', 'members', 'connectors', 'connector_gpt'),
    ('connectors', 'connector_codex', 'model_choices', 'members'),
    ('connectors', 'connector_claude', 'model_choices', 'members'),
    ('connectors', 'connector_gpt', 'model_choices', 'members'),
)

# File size gate (user 2026-11-10): non-blank lines per backend file. The limit changes only with the user's nod.
MAX_LINES = 1000
# Already over the limit before B1; each may only shrink from the size recorded here, and leaves once it fits.
OVERSIZED = {
    'web': (1613, '界面后台：所有网页接口在一个文件里，B1 不拆，以后只许变小'),
    'homenet': (1110, '家园记忆库：B1 不拆，以后只许变小'),
    'chapters': (1038,'章节与书签：B1 不拆，以后只许变小'),
}

# The user build carries no home (12-08); its files leave the tables with it.
from memorynet import nohome
if not nohome.PRESENT:
    for name in nohome.PARTS:
        LAYERS.pop(name)
        OVERSIZED.pop(name, None)


def code_lines(path):
    return sum(1 for line in path.read_text(encoding='utf-8-sig').splitlines() if line.strip())


def backend_files(root):
    files = {}
    for folder, dirs, names in root.walk():
        dirs[:] = sorted(d for d in dirs if d not in {'webui', 'vendor', 'models', '__pycache__'})
        for name in sorted(names):
            if name.endswith('.py'):
                path = folder / name
                files['.'.join(path.relative_to(root).with_suffix('').parts)] = path
    return files


def import_graph(root):
    files = backend_files(root)
    graph = {name: set() for name in files}
    for source, path in files.items():
        tree = ast.parse(path.read_text(encoding='utf-8-sig'), filename=str(path))
        package = 'memorynet' + ('.' + source.rpartition('.')[0] if '.' in source else '')
        dynamic_names = {'__import__'}
        importlib_names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == 'importlib':
                        importlib_names.add(alias.asname or alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module == 'importlib' and not node.level:
                dynamic_names.update(a.asname or a.name for a in node.names if a.name == 'import_module')

        def add(fullname):
            if fullname == 'memorynet':
                graph[source].add('__init__')
            elif fullname.startswith('memorynet.'):
                name = fullname[len('memorynet.'):]
                if name in files:
                    graph[source].add(name)
                elif name + '.__init__' in files:
                    graph[source].add(name + '.__init__')

        for node in ast.walk(tree):  # Includes function-local and conditional imports.
            if isinstance(node, ast.Import):
                for alias in node.names:
                    add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                base = importlib.util.resolve_name('.' * node.level + (node.module or ''), package) if node.level else node.module
                for alias in node.names:
                    full = (base or '') + '.' + alias.name
                    local = full.removeprefix('memorynet.')
                    add(full if local in files or local + '.__init__' in files else base or '')
            elif isinstance(node, ast.Call):
                func = node.func
                dynamic = (isinstance(func, ast.Name) and func.id in dynamic_names or
                           isinstance(func, ast.Attribute) and func.attr == 'import_module' and
                           isinstance(func.value, ast.Name) and func.value.id in importlib_names)
                if dynamic and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    name = node.args[0].value
                    add(importlib.util.resolve_name(name, package) if name.startswith('.') else name)
                # memory_mcp loads its sibling definitions by path, without importing the package.
                if isinstance(func, ast.Attribute) and func.attr == 'spec_from_file_location' and len(node.args) > 1:
                    location = node.args[1]
                    if (isinstance(location, ast.Call) and isinstance(location.func, ast.Attribute) and
                            location.func.attr == 'with_name' and location.args and
                            isinstance(location.args[0], ast.Constant) and isinstance(location.args[0].value, str)):
                        sibling = path.with_name(location.args[0].value).relative_to(root).with_suffix('')
                        add('memorynet.' + '.'.join(sibling.parts))
    return graph


def upward_edges(graph, layers):
    return {(source, target) for source, targets in graph.items() for target in targets
            if layers[source] < layers[target]}


def cyclic_edges(graph):
    # Every edge in any cycle has a return path. This also catches new long cycles.
    found = set()
    for source, targets in graph.items():
        for target in targets:
            pending, seen = [target], set()
            while pending:
                node = pending.pop()
                if node == source:
                    found.add((source, target))
                    break
                if node not in seen:
                    seen.add(node)
                    pending.extend(graph[node] - seen)
    return found


class ArchitectureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph = import_graph(ROOT)

    def test_every_backend_file_has_a_layer(self):
        self.assertEqual(set(self.graph), set(LAYERS), '后台文件与分层表不一致；新增文件须标层，删除文件须清表')
        self.assertTrue(all(type(layer) is int and 0 <= layer <= 7 for layer in LAYERS.values()))

    def test_no_new_upward_imports(self):
        self.assertEqual(set(self.graph), set(LAYERS), '请先补齐后台文件分层表')
        actual = upward_edges(self.graph, LAYERS)
        self.assertFalse(actual - KNOWN_UPWARD.keys(), f'新增下层引用上层：{sorted(actual - KNOWN_UPWARD.keys())}')
        self.assertFalse(KNOWN_UPWARD.keys() - actual, f'已消除的越界请移出待处理清单：{sorted(KNOWN_UPWARD.keys() - actual)}')

    def test_no_new_cycles(self):
        known = {(cycle[i], cycle[(i + 1) % len(cycle)]) for cycle in KNOWN_CYCLES for i in range(len(cycle))}
        actual = cyclic_edges(self.graph)
        self.assertFalse(actual - known, f'新增循环引用边：{sorted(actual - known)}')
        self.assertFalse(known - actual, f'已断开的循环请更新清单：{sorted(known - actual)}')

    def test_files_stay_under_the_size_limit(self, sizes=None):
        sizes = sizes if sizes is not None else {name: code_lines(path) for name, path in backend_files(ROOT).items()}
        over = {name: n for name, n in sizes.items() if n > OVERSIZED.get(name, (MAX_LINES,))[0]}
        self.assertFalse(over, f'文件超过 {MAX_LINES} 行（不算空行），或超过例外记下的行数：{sorted(over.items())}')
        fits = sorted(name for name in OVERSIZED if name in sizes and sizes[name] <= MAX_LINES)
        self.assertFalse(fits, f'已降到上限以内，请移出超长例外：{fits}')
        gone = sorted(OVERSIZED.keys() - sizes.keys())
        self.assertFalse(gone, f'文件已不存在，请移出超长例外：{gone}')


class ArchitectureGateChecks(unittest.TestCase):
    def test_import_scan_includes_nested_files_and_deferred_imports(self):
        cases = {
            'absolute.py': ('import memorynet.base as b', {'base'}),
            'symbol.py': ('from memorynet.feature import symbol', {'feature'}),
            'package.py': ('from memorynet import other as o', {'other'}),
            'nested/relative.py': ('def later():\n    from .. import base', {'base'}),
            'nested/symbol.py': ('def later():\n    from ..feature import symbol', {'feature'}),
            'nested/sibling.py': ('from . import helper', {'nested.helper'}),
            'conditional.py': ('if False:\n    import memorynet.base', {'base'}),
            'dynamic.py': ('__import__("memorynet.base")', {'base'}),
            'dynamic_alias.py': ('from importlib import import_module as load\n'
                                 'load("memorynet.feature")', {'feature'}),
            'dynamic_module.py': ('import importlib as il\nil.import_module("memorynet.other")', {'other'}),
            'nested/dynamic.py': ('import importlib\n'
                                  'importlib.import_module("..base", "memorynet.nested")', {'base'}),
            'bridge.py': ('import importlib.util\nfrom pathlib import Path\n'
                          'spec = importlib.util.spec_from_file_location("local", '
                          'Path(__file__).with_name("other.py"))', {'other'}),
        }
        sources = {
            '__init__.py': '', 'base.py': '', 'feature.py': '', 'other.py': '',
            'nested/__init__.py': '', 'nested/helper.py': '',
        }
        for name, (text, _) in cases.items():
            sources[name] = 'raise RuntimeError("must never execute source")\nimport json\n' + text + '\n'
        with tempfile.TemporaryDirectory(prefix='leswi-architecture-') as folder:
            root = Path(folder)
            for name, text in sources.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding='utf-8')
            graph = import_graph(root)
        self.assertEqual(set(graph), {name[:-3].replace('/', '.') for name in sources})
        for name, (_, expected) in cases.items():
            with self.subTest(name=name):
                self.assertEqual(graph[name[:-3].replace('/', '.')], expected)
        self.assertEqual(graph['base'], set())

    def test_new_unclassified_file_is_rejected(self):
        guard = ArchitectureTests()
        guard.graph = {**import_graph(ROOT), 'new_backend': set()}
        with self.assertRaisesRegex(AssertionError, 'new_backend'):
            guard.test_every_backend_file_has_a_layer()

    def test_new_upward_edge_is_rejected(self):
        for source, target in [('paths', 'web'), ('members', 'release')]:
            with self.subTest(edge=(source, target)):
                guard = ArchitectureTests()
                guard.graph = import_graph(ROOT)
                guard.graph[source].add(target)
                with self.assertRaisesRegex(AssertionError, '新增下层引用上层'):
                    guard.test_no_new_upward_imports()

    def test_new_cycle_without_an_upward_edge_is_rejected(self):
        guard = ArchitectureTests()
        guard.graph = import_graph(ROOT)
        guard.graph['mcp_list'].add('mcp_client')
        guard.graph['mcp_client'].add('local_model')
        guard.graph['local_model'].add('mcp_list')
        with self.assertRaisesRegex(AssertionError, '新增循环引用边'):
            guard.test_no_new_cycles()

    def test_self_cycle_is_rejected(self):
        guard = ArchitectureTests()
        guard.graph = import_graph(ROOT)
        guard.graph['paths'].add('paths')
        with self.assertRaisesRegex(AssertionError, '新增循环引用边'):
            guard.test_no_new_cycles()

    def test_new_cycle_among_known_cycle_members_is_rejected(self):
        guard = ArchitectureTests()
        guard.graph = import_graph(ROOT)
        edge = next(((source, target) for cycle in KNOWN_CYCLES
                     for source in cycle for target in cycle
                     if source != target and target not in guard.graph[source]), None)
        if edge is None:
            self.skipTest('现有循环成员之间已无可新增的非自身引用边')
        source, target = edge
        guard.graph[source].add(target)
        with self.assertRaisesRegex(AssertionError, '新增循环引用边'):
            guard.test_no_new_cycles()

    def test_size_gate_rejects_growth(self):
        sizes = {name: code_lines(path) for name, path in backend_files(ROOT).items()}
        guard = ArchitectureTests()
        cases = (
            ({**sizes, 'new_backend': MAX_LINES + 1}, '超过'),
            ({**sizes, 'web': OVERSIZED['web'][0] + 1}, '超过'),
            ({**sizes, 'web': MAX_LINES}, '移出超长例外'),
        )
        for changed, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(AssertionError, message):
                    guard.test_files_stay_under_the_size_limit(changed)

    def test_removed_exceptions_must_be_cleared(self):
        cases = (
            (next(iter(KNOWN_UPWARD), None), 'test_no_new_upward_imports', '已消除的越界'),
            (next(((cycle[0], cycle[1]) for cycle in KNOWN_CYCLES), None),
             'test_no_new_cycles', '已断开的循环'),
        )
        for edge, check, message in cases:
            with self.subTest(check=check):
                if edge is None:
                    self.skipTest('已无对应的待处理清单项')
                guard = ArchitectureTests()
                guard.graph = import_graph(ROOT)
                source, target = edge
                guard.graph[source].remove(target)
                with self.assertRaisesRegex(AssertionError, message):
                    getattr(guard, check)()


if __name__ == '__main__':
    unittest.main()
