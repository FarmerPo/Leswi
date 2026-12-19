"""Subscription priority and model-specific thinking reach bookmark transports; no real accounts or services."""
import io
import threading
import types
import unittest
from unittest.mock import Mock, PropertyMock, patch

from memorynet import bookmark_writer, chatgpt_signin, connector_codex, model_choices
from memorynet.connectors import CLIConnector, GPTConnector
from memorynet.members import APIMember
from tests import test_bookmark_writer as fixtures


class BookmarkSubscriptionTests(unittest.TestCase):
    def chat(self, members):
        return fixtures.WriterTests.make(self, members)

    def writer(self, name, billing='subscription', **options):
        conn = fixtures.Writer(name, **options)
        conn.billing = billing
        return conn

    def test_subscription_priority_is_stable_and_uses_channel_not_name(self):
        members = {m: self.writer(m, b) for m, b in
                   [('codex', 'api'), ('claude', 'subscription'), ('gpt', 'api'), ('deepseek', 'subscription')]}
        chat = self.chat(members)
        self.assertEqual(chat._writers(), ['deepseek', 'claude', 'gpt', 'codex'])
        members['deepseek'].billing = 'api'
        self.assertEqual(chat._writers(), ['claude', 'deepseek', 'gpt', 'codex'])
        chat._online_writer('书签')
        self.assertEqual(members['claude'].calls, [{'effort': 'low', 'plain': True}])
        self.assertFalse(members['deepseek'].calls)

    def test_real_channel_metadata_including_codex_api_mode(self):
        gpt = GPTConnector('m')
        api = APIMember('gpt', 'GPT', 'https://example.invalid', 'm', None)
        self.assertTrue(bookmark_writer.subscription(gpt))
        self.assertFalse(bookmark_writer.subscription(api))
        for provider in ('codex', 'claude'):
            conn = CLIConnector(provider, model='m')
            for by_key in (False, True):
                with patch.object(connector_codex, 'by_key', return_value=by_key):
                    self.assertEqual(bookmark_writer.subscription(conn), provider == 'claude' or not by_key)
        with patch.object(CLIConnector, 'billing', new_callable=PropertyMock, side_effect=OSError('unreadable')):
            self.assertFalse(bookmark_writer.subscription(CLIConnector('codex')))

    def test_busy_disconnected_disabled_and_opted_out_members_stay_excluded(self):
        members = {m: self.writer(m) for m in ('deepseek', 'gpt', 'claude', 'codex')}
        chat = self.chat(members)
        chat.busy['gpt'] = '回答中'
        members['claude'].ready = False
        chat.enabled.discard('codex')
        members['deepseek'].billing = 'api'
        self.assertEqual(chat._online_writer('书签')[1], 'deepseek')
        members['deepseek'].writes_bookmarks = False
        self.assertEqual(chat._writers(), ['gpt'])
        with self.assertRaises(fixtures.chapters.Busy):
            chat._online_writer('书签')

    def test_subscription_failure_retains_existing_api_fallback(self):
        gpt = self.writer('gpt', fail=RuntimeError('额度不足'))
        deepseek = self.writer('deepseek', 'api')
        chat = self.chat({'deepseek': deepseek, 'gpt': gpt})
        self.assertEqual(chat._online_writer('书签')[1], 'deepseek')
        self.assertEqual(len(gpt.calls), 1)
        self.assertEqual(len(deepseek.calls), 1)

    def test_model_is_unchanged_and_uses_that_models_minimum_not_a_fixed_low(self):
        conn = self.writer('codex')
        conn.model = 'astra-test'
        chat = self.chat({'codex': conn})
        for efforts, expected in [(('none', 'minimal', 'low'), 'minimal'), (('medium', 'high'), 'medium'),
                                  (('high',), 'high')]:
            with self.subTest(efforts=efforts):
                chat.home_efforts.clear()
                chat.model_options['codex'] = [model_choices.option(conn.model, efforts)]
                prepared = bookmark_writer.prepare(chat, 'codex')
                self.assertEqual((prepared.model, prepared.effort), ('astra-test', expected))
                self.assertEqual((conn.model, conn.effort), ('astra-test', 'high'))

    def test_unknown_capabilities_are_skipped_not_defaulted_or_disabled(self):
        gpt, ds = self.writer('gpt'), self.writer('deepseek', 'api')
        chat = self.chat({'gpt': gpt, 'deepseek': ds})
        for efforts in ([], ['none'], ['unrecognized-level']):
            with self.subTest(efforts=efforts):
                chat.home_efforts.clear()
                chat.model_options['gpt'] = [dict(model='test-writer', efforts=efforts)]
                self.assertEqual(chat._online_writer('书签')[1], 'deepseek')
                self.assertFalse(gpt.calls)
        chat.home_efforts.clear()
        chat.model_options['deepseek'] = [model_choices.option('test-writer', ('none',))]
        with self.assertRaisesRegex(RuntimeError, '非关闭思考档'):
            chat._online_writer('书签')

    def test_catalog_failure_retries_later_without_sending_a_guess(self):
        conn = self.writer('gpt')
        chat = self.chat({'gpt': conn})
        chat.model_options.clear()
        with patch.object(model_choices, 'available', side_effect=OSError('offline')):
            with self.assertRaises(RuntimeError):
                chat._online_writer('书签')
        self.assertFalse(conn.calls)
        with patch.object(model_choices, 'available', return_value=[model_choices.option(conn.model, ('low',))]):
            self.assertEqual(chat._online_writer('书签')[1], 'gpt')

    def test_empty_capability_cache_recovers_when_room_catalog_is_refreshed(self):
        gpt, ds = self.writer('gpt'), self.writer('deepseek', 'api')
        chat = self.chat({'gpt': gpt, 'deepseek': ds})
        chat.model_options['gpt'] = [model_choices.option(gpt.model)]
        self.assertEqual(chat._online_writer('未知档位')[1], 'deepseek')
        self.assertFalse(gpt.calls)
        # Include an empty entry left by the older implementation; no restart or manual clearing.
        chat.home_efforts[('gpt', gpt.model)] = []
        chat.model_options['gpt'] = [model_choices.option(gpt.model, ('minimal', 'high'))]
        self.assertEqual(chat._online_writer('刷新后')[1], 'gpt')
        self.assertEqual(gpt.calls, [{'effort': 'minimal', 'plain': True}])
        self.assertEqual(len(ds.calls), 1)  # refreshing does not send another paid fallback

    def test_missing_model_catalog_retries_after_empty_result_without_manual_clearing(self):
        conn = self.writer('gpt')
        chat = self.chat({'gpt': conn})
        chat.model_options.clear()
        with patch.object(model_choices, 'available', return_value=[]) as available:
            with self.assertRaises(RuntimeError):
                chat._online_writer('暂时没有能力')
        available.assert_called_once()
        self.assertNotIn(('gpt', conn.model), chat.home_efforts)
        with patch.object(model_choices, 'available', return_value=[model_choices.option(conn.model, ('low',))]):
            self.assertEqual(chat._online_writer('下次重试')[1], 'gpt')
        self.assertEqual(len(conn.calls), 1)

    def test_refreshed_catalog_overrides_positive_cache_and_can_remove_thinking(self):
        conn = self.writer('gpt')
        chat = self.chat({'gpt': conn})
        self.assertEqual(bookmark_writer.prepare(chat, 'gpt').effort, 'low')
        chat.model_options['gpt'] = [model_choices.option(conn.model, ('medium', 'high'))]
        self.assertEqual(bookmark_writer.prepare(chat, 'gpt').effort, 'medium')
        chat.model_options['gpt'] = [model_choices.option(conn.model, ('none',))]
        with self.assertRaisesRegex(ValueError, '非关闭思考档'):
            bookmark_writer.prepare(chat, 'gpt')
        self.assertFalse(conn.calls)

    def test_becoming_busy_during_capability_lookup_skips_send_and_uses_next_writer(self):
        gpt, ds = self.writer('gpt'), self.writer('deepseek', 'api')
        chat = self.chat({'gpt': gpt, 'deepseek': ds})
        chat.model_options.pop('gpt')
        def catalog(conn):
            chat.busy['gpt'] = '查询能力期间开始回答'
            return [model_choices.option(conn.model, ('low',))]
        with patch.object(model_choices, 'available', side_effect=catalog):
            self.assertEqual(chat._online_writer('书签')[1], 'deepseek')
        self.assertFalse(gpt.calls)
        self.assertEqual(len(ds.calls), 1)

    def test_becoming_busy_in_other_room_during_lookup_waits_without_sending(self):
        conn = self.writer('gpt')
        chat = self.chat({'gpt': conn})
        chat.model_options.clear()
        other_busy = {}
        other = types.SimpleNamespace(busy_members=lambda: other_busy, companions={
            'her': types.SimpleNamespace(persona=types.SimpleNamespace(model_member='gpt'))})
        chat.open_rooms = lambda: [chat, other]
        def catalog(conn):
            other_busy['her'] = '陪伴开始回答'
            return [model_choices.option(conn.model, ('low',))]
        with patch.object(model_choices, 'available', side_effect=catalog), \
                patch.object(bookmark_writer.Accounting, 'send') as send:
            with self.assertRaises(fixtures.chapters.Busy):
                chat._online_writer('书签')
        send.assert_not_called()
        self.assertFalse(conn.calls)

    def test_later_candidate_is_rechecked_after_previous_writer_fails(self):
        gpt, ds = self.writer('gpt'), self.writer('deepseek', 'api')
        chat = self.chat({'gpt': gpt, 'deepseek': ds})
        def failed_send(account, conn, prompt, cancelled=None):
            chat.busy['deepseek'] = '前一位失败期间开始回答'
            raise RuntimeError('订阅暂时不可用')
        with patch.object(bookmark_writer.Accounting, 'send', failed_send):
            with self.assertRaises(fixtures.chapters.Busy):
                chat._online_writer('书签')
        self.assertFalse(ds.calls)

    def test_default_gpt_model_is_resolved_and_frozen_on_the_copy_only(self):
        conn = GPTConnector()
        conn.effort = 'max'
        conn._module = types.SimpleNamespace(default_model=Mock(return_value='actual'),
                                            model_options=lambda: [model_choices.option('actual', ('minimal', 'high'))])
        chat = self.chat({'gpt': conn})
        prepared = bookmark_writer.prepare(chat, 'gpt')
        self.assertEqual((prepared.model, prepared.effort), ('actual', 'minimal'))
        self.assertEqual((conn.model, conn.effort), (None, 'max'))
        conn._module.default_model.assert_called_once_with()

    def test_default_codex_model_uses_config_not_catalog_recommendation(self):
        conn = CLIConnector('codex')
        chat = self.chat({'codex': conn})
        catalog = [dict(model_choices.option('recommended', ('low',)), default=True),
                   model_choices.option('actual', ('medium', 'high'))]
        with patch.object(model_choices, 'codex_configured_model', return_value='actual'), \
                patch.object(model_choices, 'available', return_value=catalog):
            prepared = bookmark_writer.prepare(chat, 'codex')
        self.assertEqual((prepared.model, prepared.effort), ('actual', 'medium'))
        self.assertIsNone(conn.model)
        chat.home_efforts.clear()
        with patch.object(model_choices, 'codex_configured_model', side_effect=OSError('offline')):
            with self.assertRaises(OSError):
                bookmark_writer.prepare(chat, 'codex')

    def test_refreshed_codex_default_replaces_cached_model_even_when_old_model_remains(self):
        conn = CLIConnector('codex')
        chat = self.chat({'codex': conn})
        a = model_choices.option('default-a', ('low', 'high'))
        b = model_choices.option('default-b', ('medium', 'high'))
        chat.model_options['codex'] = [dict(a, default=True), b]
        with patch.object(model_choices, 'codex_configured_model', return_value=''), \
                patch.object(model_choices, 'available', side_effect=AssertionError('use refreshed catalog')):
            first = bookmark_writer.prepare(chat, 'codex')
            self.assertEqual((first.model, first.effort), ('default-a', 'low'))
            chat.model_options['codex'] = [a, dict(b, default=True)]
            refreshed = bookmark_writer.prepare(chat, 'codex')
        self.assertEqual((refreshed.model, refreshed.effort), ('default-b', 'medium'))
        self.assertIsNone(conn.model)

    def test_refreshed_codex_catalog_without_default_does_not_reuse_cached_default(self):
        conn = CLIConnector('codex')
        chat = self.chat({'codex': conn})
        a = model_choices.option('default-a', ('low',))
        with patch.object(model_choices, 'codex_configured_model', return_value=''), \
                patch.object(model_choices, 'available', side_effect=AssertionError('use refreshed catalog')):
            for catalog in ([a], []):
                with self.subTest(catalog=catalog):
                    chat.model_options['codex'] = [dict(a, default=True)]
                    self.assertEqual(bookmark_writer.prepare(chat, 'codex').model, 'default-a')
                    chat.model_options['codex'] = catalog
                    with self.assertRaisesRegex(ValueError, '无法确认当前模型'):
                        bookmark_writer.prepare(chat, 'codex')
                    self.assertNotIn(('codex', None), chat.home_efforts)

    def test_refreshed_codex_default_still_defers_to_explicit_channel_config(self):
        conn = CLIConnector('codex')
        chat = self.chat({'codex': conn})
        chat.home_efforts[('codex', None)] = 'old-default'
        chat.model_options['codex'] = [dict(model_choices.option('new-default', ('low',)), default=True),
                                        model_choices.option('configured', ('high',))]
        with patch.object(model_choices, 'codex_configured_model', return_value='configured'):
            prepared = bookmark_writer.prepare(chat, 'codex')
        self.assertEqual((prepared.model, prepared.effort), ('configured', 'high'))

    def test_refreshed_codex_default_still_defers_to_pinned_chat_model(self):
        conn = CLIConnector('codex', model='pinned')
        chat = self.chat({'codex': conn})
        chat.home_efforts[('codex', None)] = 'old-default'
        chat.model_options['codex'] = [dict(model_choices.option('new-default', ('low',)), default=True),
                                        model_choices.option('pinned', ('minimal', 'high'))]
        with patch.object(model_choices, 'codex_configured_model', side_effect=AssertionError('pinned model')):
            prepared = bookmark_writer.prepare(chat, 'codex')
        self.assertEqual((prepared.model, prepared.effort), ('pinned', 'minimal'))
        self.assertEqual(conn.model, 'pinned')

    def test_busy_candidate_and_failed_candidate_retry_is_independent_of_order(self):
        for failure in ('capability', 'send'):
            for order in (['gpt', 'deepseek'], ['deepseek', 'gpt']):
                with self.subTest(failure=failure, order=order):
                    gpt, ds = self.writer('gpt'), self.writer('deepseek', 'api', fail=RuntimeError('offline'))
                    chat = self.chat({'gpt': gpt, 'deepseek': ds})
                    chat._writers = lambda life, order=order: order
                    chat.model_options.pop('gpt')
                    if failure == 'capability':
                        chat.model_options['deepseek'] = [model_choices.option(ds.model, ('none',))]
                    def catalog(conn):
                        chat.busy['gpt'] = '查档期间开始回答'
                        return [model_choices.option(conn.model, ('low',))]
                    with patch.object(model_choices, 'available', side_effect=catalog):
                        with self.assertRaises(fixtures.chapters.Busy):
                            chat._online_writer('书签')
                    self.assertFalse(gpt.calls)
                    self.assertEqual(len(ds.calls), int(failure == 'send'))
                    # Once the member is free, the very next attempt succeeds (no cached failure).
                    chat.busy.clear()
                    self.assertEqual(chat._online_writer('重新尝试')[1], 'gpt')

    def test_initially_busy_candidate_is_not_lost_when_free_candidate_fails(self):
        gpt, ds = self.writer('gpt'), self.writer('deepseek', 'api', fail=RuntimeError('offline'))
        chat = self.chat({'gpt': gpt, 'deepseek': ds})
        chat.busy['gpt'] = '回答中'
        with self.assertRaises(fixtures.chapters.Busy):
            chat._online_writer('书签')
        self.assertFalse(gpt.calls)
        self.assertEqual(len(ds.calls), 1)

    def test_all_failed_candidates_keep_offline_failure_not_busy(self):
        chat = self.chat({'gpt': self.writer('gpt', fail=RuntimeError('offline')),
                          'deepseek': self.writer('deepseek', 'api')})
        chat.model_options['deepseek'] = [model_choices.option('test-writer', ('none',))]
        with self.assertRaises(RuntimeError) as raised:
            chat._online_writer('书签')
        self.assertNotIsInstance(raised.exception, fixtures.chapters.Busy)
        self.assertIn('非关闭思考档', str(raised.exception))

    def test_cancellation_takes_precedence_over_busy_retry(self):
        gpt, ds = self.writer('gpt'), self.writer('deepseek', 'api')
        chat = self.chat({'gpt': gpt, 'deepseek': ds})
        chat.busy['gpt'] = '回答中'
        stop = threading.Event()
        def cancel(account, conn, prompt, cancelled=None):
            stop.set()
            raise RuntimeError('已停止')
        with patch.object(bookmark_writer.Accounting, 'send', cancel):
            with self.assertRaisesRegex(RuntimeError, '停止') as raised:
                chat._online_writer('书签', stop)
        self.assertNotIsInstance(raised.exception, fixtures.chapters.Busy)
        self.assertFalse(gpt.calls)
        self.assertFalse(ds.calls)

    def test_unresolved_default_is_not_silently_replaced(self):
        conn = CLIConnector('claude')
        chat = self.chat({'claude': conn})
        with self.assertRaisesRegex(ValueError, '无法确认当前模型'):
            bookmark_writer.prepare(chat, 'claude')
        self.assertIsNone(conn.model)

    def test_life_privacy_filter_applies_before_subscription_priority(self):
        chat = self.chat({'gpt': self.writer('gpt'), 'deepseek': self.writer('deepseek', 'api')})
        chat.companions = {'her': types.SimpleNamespace(persona=types.SimpleNamespace(model_member='deepseek'))}
        self.assertEqual(chat._writers(life=True), ['deepseek'])
        self.assertEqual(chat._online_writer('书签', life=True)[1], 'deepseek')
        self.assertFalse(chat.work_members['gpt'].calls)

    def test_companion_answering_in_another_room_blocks_its_borrowed_member(self):
        gpt, ds = self.writer('gpt'), self.writer('deepseek', 'api')
        chat = self.chat({'gpt': gpt, 'deepseek': ds})
        other = types.SimpleNamespace(busy_members=lambda: {'her': {}}, companions={
            'her': types.SimpleNamespace(persona=types.SimpleNamespace(model_member='gpt'))})
        chat.open_rooms = lambda: [chat, other]
        self.assertEqual(chat._online_writer('书签')[1], 'deepseek')
        self.assertFalse(gpt.calls)

    def test_leftover_request_keeps_its_explicit_net_and_life_boundary(self):
        from memorynet.accounting import Accounting
        from memorynet.net import MemoryNet
        chat = self.chat({'gpt': self.writer('gpt'), 'deepseek': self.writer('deepseek', 'api')})
        chat.companions = {'her': types.SimpleNamespace(persona=types.SimpleNamespace(model_member='deepseek'))}
        old = MemoryNet(chat.net.folder.parent / 'old-chat')
        self.addCleanup(old.close)
        seen = []
        original = Accounting.send
        def send(account, conn, prompt, cancelled=None, **options):
            seen.append((account.net, account.member))
            return original(account, conn, prompt, cancelled, **options)
        with patch.object(Accounting, 'send', send):
            self.assertEqual(chat._online_writer('旧对话材料', net=old, life=True)[1], 'deepseek')
        self.assertEqual(seen, [(old, 'deepseek')])
        self.assertFalse(chat.work_members['gpt'].calls)

    def test_cancellation_prevents_requests_and_fallback(self):
        stop = threading.Event()
        chat = self.chat({'gpt': self.writer('gpt'), 'deepseek': self.writer('deepseek', 'api')})
        stop.set()
        with self.assertRaisesRegex(RuntimeError, '停止'):
            chat._online_writer('书签', stop)
        self.assertFalse(any(c.calls for c in chat.work_members.values()))
        stop.clear()
        def cancel(conn, prompt, cancelled=None, **options):
            stop.set()
            raise RuntimeError('已停止')
        with patch('memorynet.bookmark_writer.Accounting.send', cancel):
            with self.assertRaises(RuntimeError):
                chat._online_writer('书签', stop)
        self.assertFalse(chat.work_members['deepseek'].calls)

    def test_nested_effort_is_overridden_and_restored_and_no_shared_settings_change(self):
        conn = self.writer('gpt')
        conn.mcp_servers = {'leftover': {}}
        chat = self.chat({'gpt': conn})
        seen = []
        def send(account, prepared, prompt, cancelled=None, **options):
            seen.append((prepared.model, model_choices.effort(prepared), prepared.text_only, prepared.mcp_servers))
            return fixtures.BOOKMARK
        with model_choices.asked_effort('max'):
            with patch('memorynet.bookmark_writer.Accounting.send', send):
                chat._online_writer('书签')
            self.assertEqual(model_choices.effort(conn), 'max')
        self.assertEqual(seen, [('test-writer', 'low', True, {})])
        self.assertEqual(conn.effort, 'high')
        self.assertEqual(conn.mcp_servers, {'leftover': {}})
        self.assertFalse(hasattr(conn, 'text_only'))

    def test_cli_request_builders_keep_model_effort_and_disable_native_tools(self):
        for provider in ('codex', 'claude'):
            with self.subTest(provider=provider):
                conn = CLIConnector(provider, model='selected')
                conn.effort = 'max'
                conn.mcp_servers = {'old': {}}
                chat = self.chat({provider: conn})
                chat.model_options[provider] = [model_choices.option('selected', ('low', 'high'))]
                prepared = bookmark_writer.prepare(chat, provider)
                args = prepared.args('out')
                self.assertEqual(args[args.index('--model') + 1], 'selected')
                if provider == 'codex':
                    self.assertIn('model_reasoning_effort="low"', args)
                    self.assertIn("web_search='disabled'", args)
                    self.assertIn('--ignore-user-config', args)
                else:
                    self.assertEqual(args[args.index('--effort') + 1], 'low')
                    self.assertEqual(args[args.index('--tools') + 1], '')
                    self.assertEqual(args[args.index('--mcp-config') + 1], '{"mcpServers":{}}')
                self.assertEqual(conn.effort, 'max')
                self.assertEqual(conn.mcp_servers, {'old': {}})

    def test_gpt_bookmark_transmits_effort_to_actual_plain_payload(self):
        conn = GPTConnector('selected')
        conn.effort = 'max'
        chat = self.chat({'gpt': conn})
        chat.model_options['gpt'] = [model_choices.option('selected', ('none', 'minimal', 'high'))]
        sent = []
        with patch.object(conn, 'status', return_value=(True, '离线替身')), \
                patch.object(chatgpt_signin, '_access', return_value='fake'), \
                patch.object(chatgpt_signin, '_request', side_effect=lambda *a, **kw: sent.append(kw['data'].copy()) or io.BytesIO()), \
                patch.object(chatgpt_signin, '_consume', return_value='书签'):
            self.assertEqual(chat._online_writer('材料'), ('书签', 'gpt'))
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]['model'], 'selected')
        self.assertEqual(sent[0]['reasoning'], {'effort': 'minimal'})
        self.assertNotIn('tools', sent[0])
        self.assertEqual(conn.effort, 'max')

    def test_deepseek_bookmark_enables_minimum_thinking_in_actual_request(self):
        conn = APIMember('deepseek', 'DeepSeek', 'https://api.deepseek.com', 'deepseek-flash', None)
        chat = self.chat({'deepseek': conn})
        prepared = bookmark_writer.prepare(chat, 'deepseek')
        body = prepared.request('材料')
        self.assertEqual(body['model'], conn.model)
        self.assertEqual(body['thinking'], {'type': 'enabled'})
        self.assertEqual(body['reasoning_effort'], 'low')
        self.assertNotIn('tools', body)
        self.assertEqual(conn.effort, '')


if __name__ == '__main__':
    unittest.main()
