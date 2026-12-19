"""Offline checks for family budgets, batched folding, immutable tools and content-free traces."""
from copy import deepcopy
from contextlib import nullcontext
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

from memorynet import chapters, chatgpt_signin, gpt_tools, mcp_list, request_trace, usage_ledger
from memorynet.accounting import Accounting
from memorynet.connector_deepseek import APIMember
from memorynet.connector_gpt import GPTConnector
from memorynet.tool_catalog import Catalog, GET_TOOL, CALL_TOOL, DEFINITION_LIMIT, DIRECTORY_LIMIT
from tests.test_build import Base
from tests.test_gpt_memory_tools import function, response
from tests.test_tool_foundation import call


class Journal:
    def __init__(self):
        self.records = []

    def append(self, kind, value):
        self.records.append((kind, deepcopy(value)))

    def event(self, kind, value):
        pass


class BudgetTests(unittest.TestCase):
    def test_suffixes_use_the_published_family_window_and_subscription_window(self):
        self.assertEqual(gpt_tools.window_for('gpt-6.1-sol'), 1_050_000)
        self.assertEqual(gpt_tools.swell_at('gpt-6.1-sol'), 945_000)
        self.assertEqual(gpt_tools.window_for('gpt-6.1-sol', subscription=True), 500_000)
        self.assertIsNone(gpt_tools.window_for('gpt-60-other'))
        self.assertGreaterEqual(gpt_tools.swell_at('an-unlisted-model'), 400_000)
        self.assertEqual(gpt_tools.swell_at('deepseek-flash-extra'), gpt_tools.swell_at('deepseek-flash'))

    def run_history(self, opening, steps, result_size, **options):
        history, sent = [{'role': 'user', 'content': opening}], []
        def ask(no_tools):
            sent.append(deepcopy(history))
            if len(sent) > steps:
                return {'content': '完成'}
            call = {'id': str(len(sent)), 'type': 'function', 'function': {
                'name': 'read_file', 'arguments': json.dumps({'path': str(len(sent))})}}
            return {'content': '', 'tool_calls': [call]}
        text = gpt_tools.tool_loop(history, ask, threading.Event(), lambda *_: 'x' * result_size,
                                   max_steps=steps + 2, **options)
        self.assertEqual(text, '完成')
        return sent

    def test_the_old_120k_boundary_does_not_rewrite_this_family(self):
        sent = self.run_history('任务' * 61_000, 15, 4000, model='gpt-6.1-sol')
        for before, after in zip(sent, sent[1:]):
            self.assertEqual(before, after[:len(before)])

    def test_pressure_folds_batches_and_keeps_the_task_and_recent_results(self):
        sent = self.run_history('任务' * 10_000, 42, 8000, model='gpt-6.1-sol', context_window=200_000)
        changed = 0
        for before, after in zip(sent, sent[1:]):
            self.assertEqual(before[0], after[0])
            if before != after[:len(before)]:
                changed += 1
                old = [item for item in before if item.get('role') == 'tool']
                new = [item for item in after[:len(before)] if item.get('role') == 'tool']
                self.assertEqual(old[-3:], new[-3:])
                current = [item for item in after if item.get('role') == 'tool']
                self.assertTrue(all(len(x['content']) == 8000 for x in current[-4:]))
                self.assertGreaterEqual(sum(len(x['content']) for x in old) - sum(len(x['content']) for x in new), 36_000)
        self.assertGreaterEqual(changed, 1)
        self.assertLessEqual(changed, 3)


class DirectoryTests(unittest.TestCase):
    def test_large_directory_keeps_both_budgets_and_hidden_plugins_stay_discoverable(self):
        base = gpt_tools.READ_TOOLS[0]
        tools = [dict(base, name=f'mcp__fake{i:03}__inspect', plugin_purpose='普通插件介绍' * 30,
                      plugin_work_only=i % 2 != 0) for i in range(100)]
        target = dict(base, name='mcp__zz_fixture__rare_tool', plugin_purpose='月球采样', plugin_work_only=True)
        catalog = Catalog([*tools, target], None)
        self.assertLessEqual(len(catalog.directory) + len(catalog.round_directory), DIRECTORY_LIMIT)
        self.assertEqual(catalog.directory, Catalog(tools[::2], None).directory)
        self.assertIn('还有插件未列出', catalog.directory)
        self.assertIn('还有插件未列出', catalog.round_directory)
        self.assertNotIn('zz_fixture', catalog.round_directory)
        self.assertIn(target['name'], catalog.run(GET_TOOL, {'query': '月球采样'}))
        self.assertIn(target['name'], catalog.run(GET_TOOL, {'plugin': 'zz_fixture'}))
        self.assertIn('zz_fixture', catalog.run(GET_TOOL, {'offset': 96}))

    def test_large_definition_can_be_read_in_bounded_pages_or_by_parameter(self):
        name = 'mcp__fake__large'
        properties = {'a/~b': {'type': 'string', 'description': '汉字' + '\\"' * 7000}, 'count': {'type': 'integer'}}
        original = {'type': 'object', 'properties': properties}
        calls = []
        catalog = Catalog([dict(gpt_tools.READ_TOOLS[0], name=name, parameters=original)],
                          lambda n, a: calls.append((n, json.loads(a))) or '完成')
        self.assertIn('错误', catalog.run(GET_TOOL, {'name': name, 'path': '/missing'}))
        args = {'name': name, 'arguments': {'count': 2}}
        self.assertIn('先用', catalog.resolve(CALL_TOOL, args)[2])
        parts, offset = [], 0
        while offset is not None:
            page = catalog.run(GET_TOOL, {'name': name, 'offset': offset})
            self.assertLessEqual(len(page), DEFINITION_LIMIT)
            fragment = json.loads(page)
            self.assertEqual(fragment['offset'], offset)
            parts.append(fragment['json_fragment'])
            self.assertTrue(fragment['next_offset'] is None or fragment['next_offset'] > offset)
            offset = fragment['next_offset']
        self.assertEqual(json.loads(''.join(parts))['parameters'], original)
        self.assertEqual(json.loads(catalog.run(GET_TOOL, {'name': name, 'path': '/parameters/properties',
                                                          'keys': True})), list(properties))
        self.assertEqual(catalog.run(GET_TOOL, {'name': name, 'path': '/parameters/properties/a~1~0b/type'}), '"string"')
        resolved, arguments, error = catalog.resolve(CALL_TOOL, args)
        self.assertIsNone(error)
        self.assertEqual(catalog.run(resolved, arguments), '完成')
        self.assertEqual(calls, [(name, {'count': 2})])

    def test_write_round_appends_schemas_and_separates_its_plugin_directory(self):
        read = gpt_tools.READ_TOOLS
        write = gpt_tools.project_tools('.') + [gpt_tools.COMMAND_TOOL]
        always = dict(read[0], name='mcp__shared__lookup', plugin_purpose='查询')
        work_only = dict(read[0], name='mcp__work__inspect', plugin_purpose='工作检查', plugin_work_only=True)
        basic = Catalog([*read, always], None)
        working = Catalog([*write, always, work_only], None)
        self.assertEqual(working.tools[:len(basic.tools)], basic.tools)
        self.assertEqual({t['name'] for t in working.tools[len(basic.tools):]}, gpt_tools.PROJECT_WRITE_TOOLS)
        self.assertEqual(basic.directory, working.directory)
        self.assertIn('work：工作检查', working.round_directory)
        self.assertNotIn('plugin_work_only', working.functions['mcp__work__inspect'])

    def test_directory_is_sorted_frozen_and_schemas_are_only_returned_on_demand(self):
        source = deepcopy(gpt_tools.READ_TOOLS)
        for tool in source:
            tool['name'] = 'mcp__fake__' + tool['name']
        source[0]['description'] = '说明' * 400
        called = []
        catalog = Catalog(reversed(source), lambda n, a: called.append((n, a)) or '好')
        wire = request_trace.fingerprint(catalog.tools)
        self.assertEqual({t['name'] for t in catalog.tools}, {GET_TOOL, CALL_TOOL})
        self.assertEqual(list(catalog.functions), sorted(catalog.functions))
        source[0]['parameters']['properties']['EXTERNAL_MUTATION'] = {'type': 'string'}
        name = source[0]['name']
        packed = json.dumps({'name': name, 'arguments': {}})
        self.assertIsNotNone(catalog.resolve(CALL_TOOL, packed)[2])
        definition = json.loads(catalog.run(GET_TOOL, json.dumps({'name': name})))
        self.assertEqual(definition['description'], source[0]['description'])
        self.assertNotIn('EXTERNAL_MUTATION', definition['parameters']['properties'])
        real_name, args, error = catalog.resolve(CALL_TOOL, packed)
        self.assertIsNone(error)
        self.assertEqual(catalog.run(real_name, args), '好')
        catalog.tools[0]['description'] = 'another mutation'
        self.assertEqual(wire, request_trace.fingerprint(catalog.tools))
        self.assertEqual(called, [(name, '{}')])

    def test_call_tool_may_wait_before_looking_at_a_job_again(self):
        """User 2026-11-19: a service hands back a job id and finishes minutes later. call_tool waits first when
        asked, within a round budget; a stop ends the wait without running the (maybe paid) tool; looking again
        after a wait is not a stuck repeat."""
        from memorynet import tool_catalog
        plugin = dict(gpt_tools.READ_TOOLS[0], name='mcp__pix__get_job')
        called, slept = [], []

        class Stop:
            set_now = False
            def wait(self, seconds):
                slept.append(seconds)
                return self.set_now
        stop = Stop()
        catalog = Catalog([plugin], lambda n, a: called.append(n) or '还在画', stop)
        catalog.run(GET_TOOL, json.dumps({'name': plugin['name']}))
        packed = lambda wait: json.dumps({'name': plugin['name'], 'arguments': {'id': 'j1'}, 'wait_seconds': wait})
        catalog.run(*catalog.resolve(CALL_TOOL, packed(0))[:2])
        self.assertEqual((slept, catalog.made_progress), ([], False))
        catalog.run(*catalog.resolve(CALL_TOOL, packed(9999))[:2])
        self.assertEqual(slept, [tool_catalog.WAIT_EACH])  # one wait is capped
        self.assertTrue(catalog.made_progress)
        catalog.waited = tool_catalog.WAIT_ROUND  # the round's budget spent: no more waiting, and she is told
        self.assertIn('已用完', catalog.run(*catalog.resolve(CALL_TOOL, packed(30))[:2]))
        self.assertEqual(len(slept), 1)
        catalog.waited, stop.set_now = 0, True
        with self.assertRaises(RuntimeError):
            catalog.run(*catalog.resolve(CALL_TOOL, packed(30))[:2])
        self.assertEqual(len(called), 3)  # the stopped one never ran

    def test_basic_tools_are_native_complete_sorted_and_frozen_without_a_directory(self):
        from memorynet import memory_tools
        source = deepcopy(gpt_tools.PROJECT_TOOLS + [gpt_tools.COMMAND_TOOL] + memory_tools.REGISTRY.definitions())
        source[0]['description'] = '完整基本说明' * 200
        catalog = Catalog(reversed(source), lambda name, args: (name, args))
        writes = {'replace_in_file', 'run_command', 'write_file'}
        expected = json.loads(json.dumps(sorted(source, key=lambda t: (t['name'] in writes, t['name'])),
                                         ensure_ascii=False, sort_keys=True))
        self.assertEqual(catalog.tools, expected)
        self.assertEqual(catalog.directory, '')
        self.assertEqual(catalog.functions, {})
        before = deepcopy(catalog.tools)
        source[0]['parameters']['properties'].clear()
        catalog.tools[0]['description'] = 'mutated'
        self.assertEqual(catalog.tools, before)
        self.assertEqual(catalog.run('read_file', '{}'), ('read_file', '{}'))
        self.assertIsNotNone(catalog.resolve(CALL_TOOL, '{"name":"read_file","arguments":{}}')[2])

    def test_mixed_catalog_keeps_common_tools_and_plugin_entries_ahead_of_write_tools(self):
        from memorynet import memory_tools, homecall
        basic = gpt_tools.PROJECT_TOOLS + [gpt_tools.COMMAND_TOOL] + memory_tools.REGISTRY.definitions() + homecall.tools()
        plugin = dict(gpt_tools.READ_TOOLS[0], name='mcp__fake__echo')
        catalog = Catalog([plugin] + basic + [gpt_tools.WEB_SEARCH], None)
        names = [t.get('name', t['type']) for t in catalog.tools]
        writes = {'replace_in_file', 'run_command', 'write_file'}
        common = sorted(t['name'] for t in basic if t['name'] not in writes)
        self.assertEqual(names, ['web_search'] + common + [GET_TOOL, CALL_TOOL] + sorted(writes))
        self.assertEqual(set(catalog.functions), {'mcp__fake__echo'})
        self.assertIn('\nfake：', catalog.directory)
        self.assertNotIn('mcp__fake__echo', catalog.directory)
        for name in ('read_file', 'memory_search', 'write_delivery_file', 'home_do'):
            self.assertNotIn(name + '：', catalog.directory)
        self.assertEqual(catalog.tools, Catalog(reversed(basic + [plugin, gpt_tools.WEB_SEARCH]), None).tools)

    def test_large_plugin_adds_no_opening_text_and_the_target_is_discoverable(self):
        tools = [dict(gpt_tools.READ_TOOLS[0], name=f'mcp__video__item_{i:03}',
                      description='查询素材或导出状态', plugin_purpose='视频编辑与导出') for i in range(150)]
        tools[-1]['description'] = '裁剪视频片头，保留音轨'
        before = Catalog(tools[:1], None)
        after = Catalog(tools, None)
        self.assertEqual((after.directory, after.tools), (before.directory, before.tools))
        self.assertIn('video：视频编辑与导出', after.directory)
        self.assertNotIn('item_149', after.directory)
        self.assertIn('另有 142 个', after.run(GET_TOOL, {'plugin': 'video'}))
        self.assertEqual(after.run(GET_TOOL, {'plugin': 'video', 'query': '裁剪片头'}),
                         'mcp__video__item_149：裁剪视频片头，保留音轨')
        self.assertIn('本轮没有这个插件', after.run(GET_TOOL, {'plugin': 'disabled', 'query': '裁剪片头'}))
        self.assertFalse(after.fetched)  # discovery doesn't authorize execution without the schema

    def test_exact_plugin_queries_return_the_schema_in_the_same_call(self):
        name = 'mcp__pxilab__get_balance'
        target = dict(gpt_tools.READ_TOOLS[0], name=name, description='Check your account balance')
        other = dict(target, name='mcp__another__get_balance')
        for query in ('pxilab get_balance', 'PxiLab.get_balance', name):
            with self.subTest(query=query):
                catalog = Catalog([target, other], None)
                self.assertEqual(json.loads(catalog.run(GET_TOOL, {'query': query}))['name'], name)
                self.assertEqual(catalog.resolve(CALL_TOOL, {'name': name, 'arguments': {}}), (name, '{}', None))
                self.assertEqual(catalog.fetched, {name})

        catalog = Catalog([target, other], None)
        listing = catalog.run(GET_TOOL, {'query': 'get_balance'})
        self.assertIn(name + '：', listing)
        self.assertIn(other['name'] + '：', listing)
        self.assertFalse(catalog.fetched)
        self.assertEqual(json.loads(catalog.run(GET_TOOL, {'plugin': 'pxilab', 'query': 'get_balance'}))['name'], name)
        self.assertIn('本轮没有这个插件', catalog.run(GET_TOOL, {'plugin': 'disabled', 'query': name}))

    def test_native_profiles_keep_complete_schemas_identical_across_rounds(self):
        from memorynet import memory_tools
        from memorynet.connector_gpt import GPTConnector

        class Session:
            tools = memory_tools.REGISTRY.definitions()
            made_progress = False
            def begin_reply(self):
                pass
            def bind(self, fallback):
                def unexpected(*_):
                    raise AssertionError('No tool should execute while measuring schemas')
                return unexpected

        self.profile_payloads = {}
        with tempfile.TemporaryDirectory(prefix='native-tool-profiles-') as folder:
            profiles = {'chat': {}, 'bound_chat': {'read': folder},
                        'work': {'project': folder}, 'review': {'project': folder}, 'home_yard': {}}
            for provider in ('gpt', 'deepseek'):
                for kind, options in profiles.items():
                    sent = []
                    def transmit(url, payload, *args):
                        sent.append(deepcopy(payload))
                        return nullcontext(None)
                    def request(url, body, *args):
                        sent.append(deepcopy(body))
                        return {'content': '完成'}
                    member = GPTConnector('gpt-6.1-sol') if provider == 'gpt' else APIMember('deepseek', 'DeepSeek', 'https://api.deepseek.com', 'deepseek-flash', None)
                    with patch.object(chatgpt_signin, '_sent', transmit), \
                         patch.object(chatgpt_signin, '_consume_items', return_value=('完成', [])), \
                         patch.object(member, '_call', side_effect=lambda body, *_: request(None, body), create=True):
                        for message in ('第一条消息', '不同的第二条消息'):
                            member.send(message, threading.Event(), tool_session=None if kind == 'home_yard' else Session(), **options)
                    with self.subTest(provider=provider, kind=kind):
                        tools = sent[0].get('tools', [])
                        self.assertEqual(json.dumps(tools, ensure_ascii=False),
                                         json.dumps(sent[1].get('tools', []), ensure_ascii=False))
                        flat = [t.get('function', t) for t in tools if t['type'] == 'function']
                        basic = ([] if kind == 'home_yard' else memory_tools.REGISTRY.definitions())
                        if kind == 'bound_chat':
                            basic = basic + gpt_tools.READ_TOOLS
                        if kind in ('work', 'review'):
                            basic = basic + gpt_tools.project_tools(folder) + [gpt_tools.COMMAND_TOOL]
                        self.assertEqual({t['name'] for t in flat}, {t['name'] for t in basic})
                        for original in basic:
                            actual = next(t for t in flat if t['name'] == original['name'])
                            self.assertEqual(actual['description'], original['description'])
                            self.assertEqual(actual['parameters'], original['parameters'])
                        self.profile_payloads[provider, kind] = tools

    def test_unknown_names_cannot_be_introduced_by_the_generic_dispatcher(self):
        catalog = Catalog(gpt_tools.READ_TOOLS, lambda *_: self.fail('must not execute'))
        self.assertIsNotNone(catalog.resolve(CALL_TOOL, '{"name":"delete_everything","arguments":{}}')[2])
        self.assertIn('错误', catalog.run(GET_TOOL, '[]'))
        self.assertIn('错误', catalog.run(GET_TOOL, '{"name":"unknown"}'))

    def test_gpt_fetches_plugin_and_executes_with_identical_prefixes(self):
        sent, calls = [], []
        outputs = [
            [{'type': 'function_call', 'call_id': '0', 'name': GET_TOOL,
              'arguments': '{"plugin":"fake","query":"read file"}'}],
            [{'type': 'function_call', 'call_id': '1', 'name': GET_TOOL, 'arguments': '{"name":"mcp__fake__read_file"}'}],
            [{'type': 'function_call', 'call_id': '2', 'name': CALL_TOOL,
              'arguments': '{"name":"mcp__fake__read_file","arguments":{"path":"demo.txt"}}'}],
            [{'type': 'message', 'content': [{'type': 'output_text', 'text': '完成'}]}],
        ]
        def transmit(url, payload, *args):
            sent.append(deepcopy(payload))
            return nullcontext(None)
        with patch.object(chatgpt_signin, '_sent', transmit), \
             patch.object(chatgpt_signin, '_consume_items', side_effect=lambda *_a, **_k: ('完成' if len(sent) == 4 else '', outputs[len(sent) - 1])):
            answer = chatgpt_signin.respond_with_tools('完整任务', 'gpt-6.1-sol', threading.Event(),
                       tools=gpt_tools.READ_TOOLS + [dict(gpt_tools.READ_TOOLS[0], name='mcp__fake__read_file', plugin_purpose='文件管理')],
                       run_tool=lambda n, a: calls.append((n, json.loads(a))) or '文件内容', max_steps=3)
        self.assertEqual(answer, '（工具已用满 3 轮，停在这里，下面是收尾说明。）\n\n完成')
        self.assertEqual(calls, [('mcp__fake__read_file', {'path': 'demo.txt'})])
        self.assertEqual(len(sent), 4)
        self.assertIn('fake：文件管理', sent[0]['instructions'])
        self.assertNotIn('mcp__fake__read_file', sent[0]['instructions'])
        self.assertIn('mcp__fake__read_file', sent[1]['input'][-1]['output'])
        self.assertNotIn('plugin_purpose', json.loads(sent[2]['input'][-1]['output']))
        self.assertEqual(sent[-1]['tool_choice'], 'none')
        self.assertEqual(len({request_trace.fingerprint(x['tools'])['sha256'] for x in sent}), 1)
        self.assertEqual(len({request_trace.fingerprint(x['instructions'])['sha256'] for x in sent}), 1)
        for before, after in zip(sent, sent[1:]):
            self.assertEqual(before['input'], after['input'][:len(before['input'])])
        self.assertEqual({x['prompt_cache_key'] for x in sent}, {chatgpt_signin.CACHE_KEY})

    def test_gpt_rounds_that_differ_keep_identical_instructions_and_carry_the_rest_as_the_opening(self):
        # The service places the instructions before the tools; anything per round there cuts the tools from the cache.
        from memorynet import layers
        sent = []
        def transmit(url, payload, *args):
            sent.append(deepcopy(payload))
            return nullcontext(None)
        rounds = [layers.Layered('我是 GPT。翻到的记忆：蓝盒子', '本轮可以改文件', ['用户（16:10）：早', '我：早'], '画头像', said='16:11'),
                  layers.Layered('我是 GPT。翻到的记忆：院子石阶', '本轮只读', ['我：在呢'], '再试一次', said='16:16')]
        with patch.object(chatgpt_signin, '_sent', transmit), \
             patch.object(chatgpt_signin, '_consume_items', return_value=('好', [])):
            for prompt in rounds:
                chatgpt_signin.respond_with_tools(prompt, 'gpt-6.1-sol', threading.Event(), tools=gpt_tools.READ_TOOLS,
                                                  run_tool=lambda n, a: '')
        self.assertEqual(len({request_trace.fingerprint([x['instructions'], x['tools']])['sha256'] for x in sent}), 1)
        for body, prompt, own in zip(sent, rounds, ('蓝盒子', '院子石阶')):
            self.assertNotIn(own, body['instructions'])
            first = body['input'][0]
            self.assertEqual(first['role'], 'developer')
            self.assertTrue(first['content'].startswith(prompt.base + '\n\n' + prompt.opening))
            self.assertEqual(body['input'][-1]['role'], 'user')
        self.assertIn('我：在呢', sent[1]['input'][0]['content'])  # her own line cannot open, so it stays in the opening
        self.assertEqual([i['role'] for i in sent[0]['input']], ['developer', 'user', 'assistant', 'user'])

    def test_gpt_asks_for_the_default_model_once_until_the_login_changes(self):
        sent, asked = [], []
        def transmit(url, payload, *args):
            sent.append(payload)
            return nullcontext(None)
        def models():
            asked.append(1)
            return ['first', 'second']
        chatgpt_signin.forget_default()
        try:
            with patch.object(chatgpt_signin, '_sent', transmit), patch.object(chatgpt_signin, 'models', models), \
                 patch.object(chatgpt_signin, '_consume_items', return_value=('好', [])), \
                 patch.object(chatgpt_signin, '_consume', return_value='好'):
                chatgpt_signin.respond_with_tools('一', '', threading.Event())
                chatgpt_signin.respond_with_tools('二', None, threading.Event())
                chatgpt_signin.respond('三', None, threading.Event())
                self.assertEqual(len(asked), 1)
                chatgpt_signin.forget_default()
                chatgpt_signin.respond_with_tools('四', None, threading.Event())
                self.assertEqual(len(asked), 2)
                chatgpt_signin.respond_with_tools('五', 'pinned', threading.Event())
        finally:
            chatgpt_signin.forget_default()
        self.assertEqual([p['model'] for p in sent], ['first'] * 4 + ['pinned'])
        self.assertEqual({p['prompt_cache_key'] for p in sent}, {chatgpt_signin.CACHE_KEY})

    def test_gpt_requests_share_one_session_header(self):
        # Without it the service cached nothing for identical requests (measured 2026-11-19); with it, ~98%.
        seen = []

        class Opener:
            def open(self, request, timeout=None):
                seen.append({k.lower(): v for k, v in request.header_items()})
                return nullcontext(None)

        with patch.object(chatgpt_signin, '_access', return_value='t'), \
             patch.object(chatgpt_signin, 'build_opener', lambda *_: Opener()):
            for _ in range(2):
                chatgpt_signin._sent(chatgpt_signin.RESOURCE + '/responses', {'model': 'm'}, None, 'm')
        self.assertEqual([h.get('session_id') for h in seen], [chatgpt_signin.SESSION] * 2)
        self.assertTrue(chatgpt_signin.SESSION)

    def test_plugin_descriptions_and_parameter_schemas_are_kept_for_on_demand_lookup(self):
        from memorynet.mcp_client import Bridge
        bridge = object.__new__(Bridge)
        bridge.tools = []
        schema = {'type': 'object', 'properties': {'content': {'type': 'string', 'description': '参数细节' * 100}}}
        description = '工具说明' * 500
        bridge._offer('fake', {'tools': []}, [{'name': 'echo', 'description': description, 'parameters': schema}])
        catalog = Catalog(bridge.tools, None)
        self.assertNotIn(description, catalog.directory)
        self.assertNotIn(description, json.dumps(catalog.tools, ensure_ascii=False))
        fetched = json.loads(catalog.run(GET_TOOL, '{"name":"mcp__fake__echo"}'))
        self.assertEqual(fetched['parameters'], schema)
        self.assertEqual(fetched['description'], description)

    def test_native_commands_keep_the_command_watcher_and_progress_resets(self):
        class Runner:
            commands, made_progress = True, False
            cancelled = threading.Event()
            def __init__(self):
                self.calls = []
            def run(self, name, args):
                self.calls.append(name)
                self.made_progress = True
                return '退出码 0，检查通过'
        runner = Runner()
        catalog = Catalog([gpt_tools.COMMAND_TOOL], runner.run)
        sent, history = [], [{'role': 'user', 'content': '逐步检查'}]
        def ask(no_tools):
            sent.append(no_tools)
            if len(sent) == 7:
                return {'content': '完成'}
            name, args = 'run_command', {'command': 'check'}
            return {'tool_calls': [{'id': str(len(sent)), 'type': 'function', 'function': {
                'name': name, 'arguments': json.dumps(args)}}]}
        with patch.object(gpt_tools, '_waited', wraps=gpt_tools._waited) as waited:
            self.assertEqual(gpt_tools.tool_loop(history, ask, threading.Event(), catalog.run,
                             catalog=catalog, max_steps=10), '完成')
        self.assertEqual(runner.calls, ['run_command'] * 6)
        self.assertFalse(any(sent))
        self.assertGreaterEqual(waited.call_count, 6)

    def test_deepseek_calls_native_file_tool_without_fetching_and_keeps_prefixes(self):
        sent = []
        member = APIMember('deepseek', 'DeepSeek', 'https://api.deepseek.com', 'deepseek-flash', None)
        def transmit(body, *args):
            sent.append(deepcopy(body))
            if len(sent) == 2:
                return {'content': '完成'}
            name, arguments = 'read_file', {'path': 'demo.txt'}
            return {'content': '', 'tool_calls': [
                {'id': str(len(sent)), 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(arguments)}}]}
        bridge = types.SimpleNamespace(ready=False, close=lambda: None)
        with tempfile.TemporaryDirectory(prefix='leswi-cache-test-') as tmp:
            Path(tmp, 'demo.txt').write_text('文件内容', encoding='utf-8')
            with patch('memorynet.mcp_client.Bridge', return_value=bridge), patch.object(member, '_call', transmit):
                self.assertEqual(member.send('完整任务', threading.Event(), read=tmp), '完成')
        self.assertIn('文件内容', sent[-1]['messages'][-1]['content'])
        self.assertEqual(len({request_trace.fingerprint(x['tools'])['sha256'] for x in sent}), 1)
        self.assertEqual(len({request_trace.parts(x)['instructions']['sha256'] for x in sent}), 1)
        self.assertEqual({t['function']['name'] for t in sent[0]['tools']}, {t['name'] for t in gpt_tools.READ_TOOLS})
        for before, after in zip(sent, sent[1:]):
            self.assertEqual(before['messages'], after['messages'][:len(before['messages'])])


class ChatOpeningTests(Base):
    def test_solo_chat_keeps_the_opening_and_reads_the_new_bookmark_and_original(self):
        members = {'gpt': GPTConnector('test'), 'deepseek': APIMember('deepseek', 'DeepSeek', 'https://example.invalid', 'test', None),
                   'custom': APIMember('custom', '自选成员', 'https://example.invalid', 'test', None)}
        chat = self.make(members, project=False)
        chat.caretaker.chapters.online = None
        user = chat.net.record('user', '红册放在七号架。')
        for name, member in members.items():
            with self.subTest(name=name):
                own = chat.net.record('ai', '我把蓝册放在三号架。', member=name)
                chapters.index_originals(chat.net)
                ids = [own, user]
                sent = []

                def answer(body, *_args):
                    sent.append(deepcopy(body))
                    if len(sent) == 2:
                        if name == 'gpt':
                            return response(function('memory_originals', {'ids': ids}, 'recall'))
                        if member.native_memory:
                            return call('memory_originals', {'ids': ids})
                        return {'content': f'<取记忆>{{"原话":{json.dumps(ids)}}}</取记忆>'}
                    message = '收到' if len(sent) == 1 else '原话已核对'
                    return response(text=message) if name == 'gpt' else {'content': message}

                if name == 'gpt':
                    replay = patch.object(chatgpt_signin, '_request', side_effect=lambda _url, data=None, **_: answer(data))
                else:
                    replay = patch.object(member, '_call', side_effect=answer)
                mine = f'[你是谁] 你叫{member.label}。'
                books = ['[相关书签] 第一话题标识', '[相关书签] 第二话题标识']
                history = [f'{member.label}：这是我上次的补充。', '用户：先对照两个架子。',
                           f'{member.label}：我把蓝册放在三号架。']
                size = {'count': len(history), 'chars': sum(map(len, history))}
                with replay, patch.object(chatgpt_signin, '_access', return_value='test-only'), \
                     patch.object(chat, '_prepare', side_effect=[{name: chapters.join_memory(mine, b)} for b in books]), \
                     patch.object(chat, 'history', return_value=(history, size)), \
                     patch.object(chat, 'home_lately', side_effect=['家里近况甲', '家里近况乙']), \
                     patch.object(chat, 'notices_block', side_effect=['通知甲', '通知乙']), \
                     patch.object(chat, 'mcp_root', self.root), \
                     patch.object(chat, 'mcp_servers_for', return_value={'demo': {'label': '付费示例', 'paid': True}}), \
                     patch.object(mcp_list, 'for_request', return_value={}):
                    first = chat.send('只回收到。', targets=[name])
                    second = chat.send('核对蓝册和红册的两条原话。', targets=[name])
                self.assertEqual(first[name]['text'], '收到')
                self.assertEqual(second[name]['text'], '原话已核对')
                self.assertEqual(len(sent), 3)
                messages = 'input' if name == 'gpt' else 'messages'
                opening, next_opening = [body[messages][0]['content'] for body in sent[:2]]
                self.assertEqual(opening, next_opening)
                self.assertIn(mine, opening)
                self.assertIn('用户这一轮明说要用，才调用它', opening)
                self.assertNotIn('话题标识', opening)
                self.assertNotIn('本轮交付文件夹：', opening)
                self.assertEqual(sent[0].get('tools'), sent[1].get('tools'))
                self.assertEqual(sent[0].get('instructions'), sent[1].get('instructions'))
                folders = []
                for idx, current in enumerate(('甲', '乙')):
                    turns = sent[idx][messages]
                    self.assertEqual(turns[2], {'role': 'assistant', 'content': '我把蓝册放在三号架。'})
                    late = turns[-2] if name == 'gpt' else turns[-1]
                    self.assertEqual(late['role'], 'developer' if name == 'gpt' else 'user')
                    self.assertIn(books[idx], late['content'])
                    self.assertNotIn(books[1 - idx], late['content'])
                    self.assertIn('家里近况' + current, late['content'])
                    self.assertIn('通知' + current, late['content'])
                    self.assertIn('我：这是我上次的补充。', late['content'])
                    folder = re.search(r'本轮交付文件夹：([^\n]+?)（', late['content'])
                    self.assertIsNotNone(folder)
                    folders.append(folder[1])
                self.assertNotEqual(*folders)
                returned = sent[-1][messages][-1]
                originals = returned.get('output', returned.get('content', ''))
                self.assertIn(f'原话 #{own}（我，', originals)
                self.assertIn('我把蓝册放在三号架。', originals)
                self.assertIn(f'原话 #{user}（用户，', originals)
                self.assertIn('红册放在七号架。', originals)


class FingerprintTests(unittest.TestCase):
    def test_only_hashes_and_sizes_are_retained_and_each_changed_input_is_identifiable(self):
        first = {'tools': [{'description': 'PRIVATE_SCHEMA'}], 'instructions': 'PRIVATE_RULE',
                 'input': [{'role': 'user', 'content': 'PRIVATE_TASK'}, {'type': 'reasoning', 'encrypted_content': 'PRIVATE_REASON'}]}
        second = deepcopy(first)
        second['input'].append({'role': 'assistant', 'content': 'PRIVATE_RESULT'})
        a, b = request_trace.parts(first), request_trace.parts(second)
        self.assertEqual(a['inputs'], b['inputs'][:2])
        second['input'][0]['content'] = 'changed'
        self.assertNotEqual(a['inputs'][0], request_trace.parts(second)['inputs'][0])
        self.assertEqual(a['instructions'], request_trace.parts(second)['instructions'])
        self.assertNotIn('PRIVATE', json.dumps(a))
        second['tools'].reverse()
        second['tools'].append({'name': 'other'})
        self.assertNotEqual(a['tools'], request_trace.parts(second)['tools'])

    def test_attempts_and_receipts_are_linked_without_races_or_plaintext(self):
        db = sqlite3.connect(':memory:', isolation_level=None)
        self.addCleanup(db.close)
        usage_ledger.ensure(db)
        net = types.SimpleNamespace(db=db, lock=threading.RLock(), turn=12)
        target = types.SimpleNamespace(id='gpt', model='gpt-6.1-sol', billing='subscription',
                                       send=lambda prompt, cancelled=None, usage=None: usage)
        usage = Accounting(net, 'gpt', kind='work').send(target, '任务')
        trace = request_trace.Trace('responses', usage)
        payload = {'tools': [], 'instructions': 'PRIVATE_RULE', 'input': [{'role': 'user', 'content': 'PRIVATE_TASK'}]}
        first, second = trace.start(payload), trace.start(payload)
        # Deliberately report in reverse order, like a slow abandoned request finishing late.
        second({'input_tokens': 20, 'output_tokens': 2}, 'gpt-6.1-sol')
        first({'input_tokens': 10, 'output_tokens': 1}, 'gpt-6.1-sol')
        trace.start(payload)  # An uncompleted attempt must not invent a usage receipt.
        rows = db.execute('SELECT sequence, hashes, usage_id FROM usage_request_hashes ORDER BY rowid').fetchall()
        self.assertEqual([r[0] for r in rows], [1, 2, 3])
        self.assertEqual([r[2] for r in rows], [2, 1, None])
        self.assertEqual(len(usage_ledger.rows(db)), 2)
        self.assertNotIn('PRIVATE', str(rows))

    def test_retries_have_distinct_sequence_numbers_but_identical_fingerprints(self):
        journal = Journal()
        trace = request_trace.Trace('responses', journal=journal)
        payload = {'tools': [], 'input': [{'role': 'user', 'content': 'PRIVATE_TASK'}]}
        trace.start(payload)
        trace.start(payload)
        self.assertEqual([r[1]['sequence'] for r in journal.records], [1, 2])
        self.assertEqual(journal.records[0][1]['hashes'], journal.records[1][1]['hashes'])
        self.assertNotIn('PRIVATE', json.dumps(journal.records))


if __name__ == '__main__':
    unittest.main()
