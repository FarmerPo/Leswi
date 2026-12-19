"""Panel plugins, host side (plan 2026-11-25 step 2, interface v4), with fake plugin folders and fake data only.
The browser side (CSP, sandbox, navigation) is checked in Edge by hand; see the step's report."""
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from memorynet import panel_usage, web_plugins
from memorynet.plugins import PANEL_LEFT, Plugins

MANIFEST = {'id': 'usage-monitor', 'name': '用量监控', 'type': 'panel', 'description': '看用量', 'network': False,
            'panel': {'title': '用量监控', 'resource': 'ui://usage-monitor/panel.html', 'html': 'panel.html',
                      'data': ['usage', 'quota'], 'ui': {'csp': {}, 'permissions': {}}}}
PAGE = '<!doctype html><html><head><title>p</title></head><body><script>1</script></body></html>'
FULL = {'schema': 'leswi.usage/2', 'scope': ['usage', 'quota'], 'space': {'label': '工作'}, 'span': '7d',
        'generated_at': '2026-11-25T13:00:00+08:00', 'since': None, 'today': {}, 'total': {}, 'members': [],
        'buckets': [], 'quota': [], 'recent': [{'member': '测试成员'}]}


class PanelTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix='panel-host-')
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        (self.root / 'builtin').mkdir()
        self.plugins = Plugins(self.root / 'plugins', builtin=self.root / 'builtin')
        chat = SimpleNamespace(plugins=self.plugins, closed=False, net=object(), space_id='s1')  # what panel_usage.read checks
        self.app = SimpleNamespace(chat=chat, settings=lambda: {'ok': True},
                                   server=SimpleNamespace(server_port=40001))

    def put(self, manifest=None, page=PAGE, on=True):
        folder = self.root / 'plugins' / 'usage-monitor'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'plugin.json').write_text(json.dumps(manifest or MANIFEST, ensure_ascii=False), encoding='utf-8')
        (folder / 'panel.html').write_text(page, encoding='utf-8')
        self.plugins._listed = (0.0, None)
        if on:
            self.plugins.set_state('usage-monitor', True)
        return folder

    def get(self):
        self.plugins._listed = (0.0, None)
        return self.plugins.get('usage-monitor')

    def state(self):
        return self.plugins.panel_state(self.get(), fresh=True)

    def test_plugin_json_is_held_to_the_first_version_rules(self):
        cases = [({'network': True}, '首版面板插件必须声明 network: false'),
                 ({'command': 'python'}, '首版面板插件不能带自己的程序'),
                 ({'panel': dict(MANIFEST['panel'], resource='https://x')}, '面板地址必须以 ui:// 开头'),
                 ({'panel': dict(MANIFEST['panel'], data=['usage', 'chat'])}, '面板要了不认识的数据：chat'),
                 ({'panel': dict(MANIFEST['panel'], data=[])}, '面板没说要什么数据'),
                 ({'panel': dict(MANIFEST['panel'], ui={'csp': {'connectDomains': ['https://x']}})}, '首版面板不支持放行外部域名'),
                 ({'panel': dict(MANIFEST['panel'], ui={'permissions': {'camera': {}}})}, '首版面板不能要摄像头等权限'),
                 ({'panel': dict(MANIFEST['panel'], html='../panel.html')}, '找不到面板文件')]
        for change, said in cases:
            with self.subTest(said=said):
                self.put(dict(MANIFEST, **change), on=False)
                p = self.get()
                self.assertEqual(p['problem'], said)
                self.assertIsNone(p['panel'])
                self.assertEqual(self.plugins.panel_state(p), 'hidden')
        self.put(on=False)
        self.assertEqual(self.get()['problem'], '')

    def test_three_entry_states_and_a_changed_file_ends_the_grant(self):
        self.put(on=False)
        self.assertEqual(self.state(), 'hidden')  # installed, not ticked
        self.plugins.set_state('usage-monitor', True)
        self.assertEqual(self.state(), 'need_grant')
        self.plugins.grant_panel('usage-monitor')
        self.assertEqual(self.state(), 'granted')
        self.assertEqual(self.get()['panel']['grant']['data'], ['usage', 'quota'])
        self.plugins.revoke_panel('usage-monitor')
        self.assertEqual(self.state(), 'need_grant')  # revoked: the entry stays, the grant page comes back
        self.plugins.grant_panel('usage-monitor')
        (self.root / 'plugins' / 'usage-monitor' / 'panel.html').write_text(PAGE + '<!-- x -->', encoding='utf-8')
        self.assertEqual(self.state(), 'hidden')  # changed: back to pending, so no entry until approved again
        self.plugins.set_state('usage-monitor', True)
        self.assertEqual(self.state(), 'need_grant')  # approved again, but the old grant was for the old file

    def test_a_panel_that_navigated_is_turned_off_with_a_problem_until_ticked_again(self):
        self.put()
        self.plugins.grant_panel('usage-monitor')
        r = web_plugins.act(self.app, 'panel_left', {'id': 'usage-monitor', 'instance': 'x'})
        self.assertEqual(r, {'ok': True})
        p = self.get()
        self.assertEqual((p['state'], p['problem'], p['panel']['grant']), ('off', PANEL_LEFT, None))
        self.assertEqual(self.plugins.panel_state(p), 'hidden')
        self.plugins.set_state('usage-monitor', True)
        self.assertEqual((self.get()['problem'], self.state()), ('', 'need_grant'))

    def test_listing_and_the_words_never_promise_no_network(self):
        self.put()
        [row] = web_plugins.listing(self.app.chat)
        self.assertEqual((row['panel_state'], row['panel']['title']), ('need_grant', '用量监控'))
        self.assertEqual(row['panel']['risk'], web_plugins.PANEL_RISK)
        self.assertIn('传几次、传多久都没法保证', row['panel']['risk'])
        words = '\n'.join([web_plugins.PANEL_RISK] + web_plugins.explain_plugin(self.app.chat, dict(self.get(), asked=False)))
        for banned in ('不会离开本机', '面板不能联网', '最多带出去一次', '会在你的电脑上运行'):
            self.assertNotIn(banned, words)

    def test_the_panel_meta_comes_first(self):
        self.assertTrue(web_plugins.panel_with_meta(PAGE).startswith('<!doctype html>' + web_plugins.PANEL_META))
        self.assertTrue(web_plugins.panel_with_meta('<script>x</script>').startswith(web_plugins.PANEL_META))
        self.assertTrue(web_plugins.panel_with_meta('﻿ <!DOCTYPE html><p>').startswith(' <!DOCTYPE html>' + web_plugins.PANEL_META))
        self.assertIn("frame-src 'none'", web_plugins.PANEL_META)
        self.assertIn("connect-src 'none'", web_plugins.SANDBOX_CSP)
        self.assertNotIn("'self'", web_plugins.SANDBOX_CSP)

    def test_open_and_read_check_the_grant_every_time_and_cut_to_the_scope(self):
        self.put(dict(MANIFEST, panel=dict(MANIFEST['panel'], data=['quota'])))
        act = lambda action, **body: web_plugins.act(self.app, action, {'id': 'usage-monitor', 'space': 's1', **body})
        self.assertEqual(act('panel_open')['error']['data'], {'state': 'need_grant'})
        self.plugins.grant_panel('usage-monitor')
        opened = act('panel_open')['result']
        self.assertEqual(opened['scope'], ['quota'])
        self.assertEqual(opened['resource']['mimeType'], 'text/html;profile=mcp-app')
        self.assertTrue(opened['resource']['text'].startswith('<!doctype html>' + web_plugins.PANEL_META))
        instance = opened['instance']
        with patch.object(panel_usage, '_response', side_effect=lambda chat, net, span, scope, now, *_: dict(FULL)) as compute:
            got = act('panel_usage', instance=instance, span='7d')['result']  # through the real panel_usage.read
            self.assertEqual(compute.call_args.args[2:4], ('7d', ['quota']))
            self.assertEqual(set(got), {'schema', 'scope', 'space', 'span', 'generated_at', 'quota'})  # left out, not emptied
            self.assertEqual(got['scope'], ['quota'])
            self.assertEqual(act('panel_usage', instance=instance, span='1y')['error']['code'], -32602)
            self.assertEqual(act('panel_usage', instance=instance, span='7d', space='s2')['error']['data'], {'state': 'need_grant'})
            self.assertEqual(act('panel_usage', instance='made-up', span='7d')['error']['data'], {'state': 'need_grant'})
            self.plugins.revoke_panel('usage-monitor')
            self.assertEqual(act('panel_usage', instance=instance, span='7d')['error']['data'], {'state': 'need_grant'})
            self.plugins.grant_panel('usage-monitor')
            act('panel_close', instance=instance)
            self.assertEqual(act('panel_usage', instance=instance, span='7d')['error']['data'], {'state': 'need_grant'})

    def test_only_requests_still_being_computed_are_merged(self):
        self.put()
        self.plugins.grant_panel('usage-monitor')
        host = web_plugins.panel_host(self.app)
        instance = host.open('usage-monitor', 's1')['instance']
        with patch.object(panel_usage, '_response', side_effect=lambda chat, net, span, scope, now, *_: dict(FULL, span=span)) as compute:
            self.assertEqual(host.usage('usage-monitor', instance, 's1', '7d')['span'], '7d')
            self.assertEqual(host.usage('usage-monitor', instance, 's1', '30d')['span'], '30d')  # not the 7d answer
            host.usage('usage-monitor', instance, 's1', '7d')  # the same key again, once the first finished: computed again
            self.assertEqual(compute.call_count, 3)
        started, release, answers = threading.Event(), threading.Event(), []

        def slow(chat, net, span, scope, now, *_):
            started.set()
            release.wait(5)
            return dict(FULL, span=span)
        with patch.object(panel_usage, '_response', side_effect=slow) as compute:
            first = threading.Thread(target=lambda: answers.append(host.usage('usage-monitor', instance, 's1', '7d')))
            first.start()
            self.assertTrue(started.wait(5))
            second = threading.Thread(target=lambda: answers.append(host.usage('usage-monitor', instance, 's1', '7d')))
            second.start()
            second.join(0.3)  # waiting on the first one, not computing its own
            release.set()
            first.join(5), second.join(5)
            self.assertEqual((compute.call_count, len(answers)), (1, 2))

    def test_recent_calls_require_a_usage_grant_that_mentions_them(self):
        self.put()
        self.plugins.grant_panel('usage-monitor')
        host = web_plugins.panel_host(self.app)
        instance = host.open('usage-monitor', 's1')['instance']
        state = self.plugins._state()
        del state['usage-monitor']['panel_grant']['recent_usage']
        self.plugins._save(state)

        with patch.object(panel_usage, '_response', return_value=FULL):
            old = host.usage('usage-monitor', instance, 's1', '7d')
            self.assertIn('total', old)
            self.assertNotIn('recent', old)
            self.plugins.grant_panel('usage-monitor')
            new = host.usage('usage-monitor', instance, 's1', '7d')
            self.assertEqual(new['recent'], FULL['recent'])

    def test_an_answer_computed_while_the_panel_closed_or_the_grant_went_is_not_handed_back(self):
        self.put()
        self.plugins.grant_panel('usage-monitor')
        host = web_plugins.panel_host(self.app)
        for during in (lambda instance: host.close(instance), lambda instance: self.plugins.revoke_panel('usage-monitor')):
            self.plugins.grant_panel('usage-monitor')
            instance = host.open('usage-monitor', 's1')['instance']

            def meanwhile(chat, net, span, scope, now, *_, instance=instance, during=during):
                during(instance)
                return dict(FULL)
            with self.subTest(), patch.object(panel_usage, '_response', side_effect=meanwhile):
                with self.assertRaises(web_plugins.PanelError) as said:
                    host.usage('usage-monitor', instance, 's1', 'all')
                self.assertEqual(said.exception.error['data'], {'state': 'need_grant'})

    def test_the_data_side_refusals_and_failures_are_passed_on(self):
        self.put()
        self.plugins.grant_panel('usage-monitor')
        host = web_plugins.panel_host(self.app)
        instance = host.open('usage-monitor', 's1')['instance']
        self.app.chat.space_id = 's2'  # the window moved to another space: the data side says no
        with self.assertRaises(web_plugins.PanelError) as said:
            host.usage('usage-monitor', instance, 's1', 'all')
        self.assertEqual(said.exception.error, {'code': -32000, 'message': '未授权', 'data': {'state': 'need_grant'}})
        self.app.chat.space_id = 's1'
        with patch.object(panel_usage, '_response', side_effect=OSError('disk')), self.assertRaises(web_plugins.PanelError) as said:
            host.usage('usage-monitor', instance, 's1', 'all')
        self.assertEqual(said.exception.error['code'], -32603)

    def test_the_sandbox_listener_serves_one_page_with_its_policy_and_the_current_host_origin(self):
        host = web_plugins.PanelHost(self.app)
        origin = host.origin()
        self.addCleanup(host.server.server_close)
        self.addCleanup(host.server.shutdown)
        with urllib.request.urlopen(origin + '/sandbox.html', timeout=5) as r:
            self.assertEqual(r.headers['Content-Security-Policy'], web_plugins.SANDBOX_CSP)
            self.assertEqual(r.headers['Cache-Control'], 'no-store')
            self.assertIn('"http://127.0.0.1:40001"', r.read().decode('utf-8'))
        self.app.server.server_port = 40002  # the window moved to another port: the next page says so
        with urllib.request.urlopen(origin + '/sandbox.html', timeout=5) as r:
            self.assertIn('"http://127.0.0.1:40002"', r.read().decode('utf-8'))
        for path in ('/', '/api/settings', '/sandbox.html/../index.html'):
            with self.subTest(path=path), self.assertRaises(urllib.error.HTTPError) as said:
                urllib.request.urlopen(origin + path, timeout=5)
            self.assertEqual(said.exception.code, 404)
            said.exception.close()


if __name__ == '__main__':
    unittest.main()
