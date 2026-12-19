"""Member settings persist independently and reach the real request builders; no accounts or network."""
import io
import json
import pathlib
import os
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import chatgpt_signin, members, model_choices, versions, web
from memorynet.connectors import CLIConnector, GPTConnector
from memorynet.groupchat import GroupChat
from memorynet.members import APIMember
from memorynet.net import MemoryNet
from test_caretaker import FakeModels
from test_versions import Member


class ChoiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)

    def chat(self, folder='chat'):
        members = {'codex': Member('Codex'), 'claude': Member('Claude')}
        for member in members.values():
            member.effort = ''
        chat = GroupChat(self.root / folder, members=members, models=FakeModels(), autosave_seconds=3600)
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        return chat

    def test_selection_validation_independence_restart_and_reply_metadata(self):
        chat = self.chat()
        app = web.WebApp(chat)
        with patch.object(model_choices, 'available', return_value=[model_choices.option('chosen', ['low', 'high'])]):
            app.act('member_models', {'member': 'codex'})
        app.act('model_choice', {'member': 'codex', 'model': 'chosen', 'effort': 'high'})
        self.assertEqual((chat.members['codex'].model, chat.members['codex'].effort), ('chosen', 'high'))
        self.assertIsNone(chat.members['claude'].model)
        self.assertEqual(app.state()['members'][0]['effort'], 'high')
        for model, effort in [('chosen', 'max'), ('unknown', ''), ('', 'max')]:  # (the default takes what chosen takes)
            with self.assertRaises(ValueError):
                app.act('model_choice', {'member': 'codex', 'model': model, 'effort': effort})
        chat.busy['codex'] = {}
        with self.assertRaises(ValueError):
            chat.pin_model('codex', '')
        chat.busy.clear()
        again = self.chat('again')
        self.assertEqual(again.members['codex'].model, 'chosen')
        self.assertEqual(again.members['codex'].effort, 'high')
        chat.start()
        chat.send('Codex 你好')
        row = chat.net.db.execute("SELECT model, effort FROM originals WHERE speaker='ai'").fetchone()
        self.assertEqual(tuple(row), ('chosen', 'high'))
        chat.pin_model('codex', '')
        self.assertIsNone(chat.members['codex'].model)
        self.assertEqual(chat.members['codex'].effort, '')

    def test_channel_default_offers_the_efforts_of_the_model_it_answers_with(self):
        # A new install pins nobody, so every member opens on "使用渠道默认模型" (user build, 2026-12-10).
        chat = self.chat()
        app = web.WebApp(chat)
        chat.members['claude'] = chat.work_members['claude'] = CLIConnector('claude')
        info = app.act('member_models', {'member': 'claude'})
        self.assertEqual([e['value'] for e in info['models'][0]['efforts']], ['low', 'medium', 'high', 'xhigh', 'max'])
        app.act('model_choice', {'member': 'claude', 'model': '', 'effort': 'high'})
        conn = chat.work_members['claude']
        args = conn.args('out')
        self.assertNotIn('--model', args)
        self.assertEqual(args[args.index('--effort') + 1], 'high')
        self.assertEqual(chat.home_effort_of('claude'), 'low')  # the same efforts before and after the settings opened
        chat.model_options.clear()
        chat.home_efforts.clear()
        self.assertEqual(chat.home_effort_of('claude'), 'low')
        gpt = GPTConnector()
        gpt.model = None
        chat.work_members['gpt'] = gpt
        listed = [model_choices.option('other', ('high',)), model_choices.option('g', ('low', 'medium'))]
        signin = type('Signin', (), {'default_model': staticmethod(lambda: 'g'),
                                     'model_options': staticmethod(lambda: [dict(c) for c in listed])})
        with patch.object(GPTConnector, 'module', return_value=signin):
            info = app.act('member_models', {'member': 'gpt'})
        self.assertEqual([e['value'] for e in info['models'][0]['efforts']], ['low', 'medium'])
        signin.default_model = staticmethod(lambda: (_ for _ in ()).throw(OSError('offline')))
        with patch.object(GPTConnector, 'module', return_value=signin):
            info = app.act('member_models', {'member': 'gpt'})
        self.assertEqual(info['models'][0]['efforts'], [])  # not known now: hidden, the channel decides
        self.assertEqual(model_choices.shared_efforts(listed), [])  # models that differ share nothing to offer

    def codex(self, chat):
        conn = CLIConnector('codex')
        chat.members['codex'] = chat.work_members['codex'] = conn
        members.configure_work_member(chat, 'codex', conn, {}, {}, {})
        return conn

    def test_codex_without_a_named_default_offers_and_sends_no_effort(self):
        # Codex review 2026-12-10: a lone listed model the channel does not mark as default is not its default.
        chat = self.chat()
        app = web.WebApp(chat)
        self.codex(chat)
        with patch.object(model_choices, 'available', return_value=[model_choices.option('only', ('high',))]), \
             patch.object(model_choices, 'codex_configured_model', return_value=''):
            info = app.act('member_models', {'member': 'codex'})
            self.assertEqual(info['models'][0]['efforts'], [])
            with self.assertRaises(ValueError):
                app.act('model_choice', {'member': 'codex', 'model': '', 'effort': 'high'})
            self.assertEqual(chat.companion_effort_of('codex'), '')
            self.assertEqual(chat.home_effort_of('codex'), '')

    def test_saved_effort_leaves_work_requests_when_the_default_model_stops_taking_it(self):
        # Codex review 2026-12-10: default A takes high, saved high; Codex's own default then moves to B (low only).
        chat = self.chat()
        app = web.WebApp(chat)
        conn = self.codex(chat)
        catalog = [dict(model_choices.option('A', ('high',)), default=True), model_choices.option('B', ('low',))]
        configured = ['']
        with patch.object(model_choices, 'available', side_effect=lambda c: [dict(x) for x in catalog]), \
             patch.object(model_choices, 'codex_configured_model', side_effect=lambda c: configured[0]):
            app.act('member_models', {'member': 'codex'})
            app.act('model_choice', {'member': 'codex', 'model': '', 'effort': 'high'})
            args = conn.args('out')
            self.assertNotIn('--model', args)
            self.assertIn('model_reasoning_effort="high"', args)
            configured[0] = 'B'
            chat.default_fits.clear()  # (a minute later: the default is looked up again)
            args = conn.args('out')
            self.assertNotIn('--model', args)
            self.assertFalse(any('model_reasoning_effort' in a for a in args))  # the channel's own effort
            self.assertEqual(conn.effort, 'high')  # the user's choice itself is kept
            with model_choices.asked_effort('low'):  # home and companion requests still send their own
                self.assertIn('model_reasoning_effort="low"', conn.args('out'))
            configured[0] = 'A'
            chat.default_fits.clear()
            self.assertIn('model_reasoning_effort="high"', conn.args('out'))

    def test_saved_effort_leaves_every_request_when_the_default_is_no_longer_named(self):
        # Codex review 2026-12-10: settings opened while Codex's settings named A (low, high), high saved; then nothing
        # names a default (no isDefault either) and the settings are not opened again.
        chat = self.chat()
        app = web.WebApp(chat)
        conn = self.codex(chat)
        catalog = [model_choices.option('A', ('low', 'high'))]
        configured = ['A']
        with patch.object(model_choices, 'available', side_effect=lambda c: [dict(x) for x in catalog]), \
             patch.object(model_choices, 'codex_configured_model', side_effect=lambda c: configured[0]):
            app.act('member_models', {'member': 'codex'})
            app.act('model_choice', {'member': 'codex', 'model': '', 'effort': 'high'})
            self.assertIn('model_reasoning_effort="high"', conn.args('out'))
            self.assertEqual(chat.home_effort_of('codex'), 'low')
            configured[0] = ''
            chat.default_fits.clear()  # (a minute later)
            self.assertFalse(any('model_reasoning_effort' in a for a in conn.args('out')))
            self.assertEqual(chat.home_effort_of('codex'), '')
            self.assertEqual(chat.companion_effort_of('codex'), '')
            self.assertEqual(conn.effort, 'high')  # the user's choice itself is kept
            configured[0] = 'A'
            chat.default_fits.clear()
            self.assertIn('model_reasoning_effort="high"', conn.args('out'))

    def test_old_pins_and_atomic_failure_preserve_saved_choice(self):
        (self.root / 'pins.json').write_text(json.dumps({'codex': 'old'}), encoding='utf-8')
        pins = versions.Pins(self.root)
        self.assertEqual(pins.all(), {'codex': 'old'})
        pins.set('claude', 'new', 'low')
        with patch.object(pathlib.Path, 'replace', side_effect=OSError('test')):
            with self.assertRaises(OSError):
                pins.set('codex', 'broken', 'high')
        self.assertEqual(pins.all(), {'codex': 'old', 'claude': 'new'})
        pins.set('codex', '')
        self.assertNotIn('codex', versions.Pins(self.root).all())

    def test_cli_arguments_for_chat_read_build_and_images(self):
        for provider in ('codex', 'claude'):
            conn = CLIConnector(provider, model='selected')
            conn.effort = 'high'
            for options in ({}, {'write': True}, {'read': self.root}, {'image_paths': ['test.png']}):
                args = conn.args('out', **options)
                self.assertEqual(args[args.index('--model') + 1], 'selected')
                if provider == 'codex':
                    self.assertIn('model_reasoning_effort="high"', args)
                else:
                    self.assertEqual(args[args.index('--effort') + 1], 'high')

    @unittest.skipUnless(os.name == 'nt', 'Windows command shim')
    def test_codex_catalog_protocol_through_windows_command_shim(self):
        script = self.root / 'catalog.py'
        script.write_text('''import json, sys
for line in sys.stdin:
    message = json.loads(line)
    if message['method'] == 'initialize':
        print(json.dumps({'id': 1, 'result': {}}), flush=True)
    elif message['method'] == 'model/list':
        second = bool(message['params'].get('cursor'))
        print(json.dumps({'id': 2, 'result': {'data': [{
            'model': 'second' if second else 'first', 'displayName': 'Test',
            'supportedReasoningEfforts': [{'reasoningEffort': 'high'}]}],
            'nextCursor': None if second else 'page-two'}}), flush=True)
    elif message['method'] == 'config/read':
        print(json.dumps({'id': 2, 'result': {'config': {'model': 'mine', 'profile': 'p', 'profiles': {
            'p': {'model': 'profiled'}}}, 'origins': {}}}), flush=True)
''', encoding='utf-8')
        shim = self.root / 'codex.cmd'
        shim.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding='utf-8')
        conn = CLIConnector('codex', exe=str(shim))
        with patch.object(conn, 'workdir', return_value=self.root):
            choices = model_choices.available(conn)
            configured = model_choices.codex_configured_model(conn)
        self.assertEqual([c['model'] for c in choices], ['first', 'second'])
        self.assertEqual(choices[0]['efforts'], [{'value': 'high', 'label': '高'}])
        self.assertEqual(configured, 'profiled')  # the profile's model over the top-level one, as Codex picks

    def test_gpt_payload_on_every_tool_step_and_connector_paths(self):
        sent = []
        call = {'type': 'function_call', 'name': 'read_file', 'call_id': 'one', 'arguments': '{}'}
        with patch.object(chatgpt_signin, '_access', return_value='fake'), \
             patch.object(chatgpt_signin, '_request', side_effect=lambda *a, **kw: sent.append(kw['data'].copy()) or io.BytesIO()), \
             patch.object(chatgpt_signin, '_consume_items', side_effect=[('', [call]), ('好', [])]):
            chatgpt_signin.respond_with_tools('你好', 'selected', threading.Event(), effort='high')
        self.assertEqual([b['reasoning'] for b in sent], [{'effort': 'high'}] * 2)
        conn = GPTConnector('selected')
        conn.effort = 'low'
        with patch.object(chatgpt_signin, 'respond_with_tools', return_value='好') as respond:
            for options in ({}, {'read': self.root}, {'project': self.root}):
                conn.send('你好', **options)
                self.assertEqual(respond.call_args.kwargs['effort'], 'low')

    def test_gpt_only_offers_catalog_models_and_confirmed_efforts(self):
        catalog = {'models': [{'slug': 'known', 'visibility': 'list', 'supported_reasoning_efforts': ['low', 'high']},
                              {'slug': 'unknown', 'visibility': 'list'}, {'slug': 'hidden', 'visibility': 'hidden'},
                              {'slug': 'gpt-6.1-sol', 'visibility': 'list'}]}
        with patch.object(chatgpt_signin, '_access', return_value='fake'), \
             patch.object(chatgpt_signin, '_get_json', return_value=catalog):
            choices = chatgpt_signin.model_options()
        self.assertEqual([c['model'] for c in choices], ['known', 'unknown', 'gpt-6.1-sol'])
        self.assertEqual(choices[1]['efforts'], [])
        self.assertEqual([e['value'] for e in choices[2]['efforts']], ['low', 'medium', 'high', 'xhigh', 'max'])

    def test_gpt_63_astra_uses_documented_efforts_only_when_the_catalog_omits_them(self):
        chat = self.chat()
        chat.work_members['gpt'] = GPTConnector()
        model = 'gpt-6.3-astra'
        entry = {'slug': model, 'visibility': 'list'}
        with patch.object(chatgpt_signin, '_access', return_value='fake'), \
             patch.object(chatgpt_signin, '_get_json', return_value={'models': [entry]}), \
             patch.object(chatgpt_signin, 'default_model', return_value=model):
            for levels in (None, ['low', 'high'], []):
                if levels is not None:
                    entry['supported_reasoning_efforts'] = levels
                choices = chat.member_models('gpt')['models']
                expected = ['low', 'medium', 'high', 'xhigh', 'max'] if levels is None else levels
                self.assertEqual({c['model']: [e['value'] for e in c['efforts']] for c in choices},
                                 {'': expected, model: expected})

    def test_deepseek_tool_continuation_keeps_effort_and_reasoning(self):
        conn = APIMember('deepseek', 'DeepSeek', 'https://api.deepseek.com', 'deepseek-flash', None)
        conn.effort = 'max'
        sent = []
        replies = [{'content': '', 'reasoning_content': 'private reasoning', 'tool_calls': [
            {'id': 'one', 'function': {'name': 'read_file', 'arguments': '{}'}}]}, {'content': '好'}]
        def call(body, cancelled):
            sent.append(json.loads(json.dumps(body)))
            return replies.pop(0)
        with patch.object(conn, '_call', side_effect=call):
            conn.send('你好')
        self.assertEqual([b['reasoning_effort'] for b in sent], ['max', 'max'])
        self.assertEqual(sent[1]['messages'][1]['reasoning_content'], 'private reasoning')
        conn.effort = 'none'
        self.assertEqual(conn.request('你好')['thinking'], {'type': 'disabled'})
        custom = APIMember('other', '其他', 'https://example.com', 'deepseek-flash', None)
        self.assertEqual(model_choices.available(custom), [])
        conn.model, conn.vision = 'deepseek-v4-pro', True
        self.assertIsInstance(conn.content('你好', [('image.png', b'fake', 'png')]), str)

    def test_effort_survives_original_recovery(self):
        folder = self.root / 'recover'
        net = MemoryNet(folder)
        net.record('ai', '好', member='codex', model='chosen', effort='high')
        net.db.close()  # emulate a lost index save: reconstruct from the append-only originals
        net = MemoryNet(folder)
        self.addCleanup(net.db.close)
        self.assertEqual(tuple(net.db.execute('SELECT model, effort FROM originals').fetchone()), ('chosen', 'high'))


if __name__ == '__main__':
    unittest.main()
