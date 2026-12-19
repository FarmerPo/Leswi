"""Furniture persistence: isolated data folders and real HTTP requests, no user data."""
import copy
import http.client
import json
import pathlib
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from memorynet import web, yard_bodies, yard_layout


LAYOUT = {'items': [{'id': 'chair-1', 'position': [12, 0, -24.5], 'rotation': 90}]}


def encoded(body):
    return json.dumps(body).encode('utf-8')


class YardLayoutTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name) / 'data'

    def test_saved_transforms_survive_reread_in_a_fixed_data_file(self):
        self.assertEqual(yard_layout.read(self.folder), {'items': []})
        self.assertEqual(yard_layout.save(self.folder, encoded(LAYOUT)), LAYOUT)
        self.assertEqual(yard_layout.read(self.folder), LAYOUT)
        self.assertEqual([p.name for p in self.folder.iterdir()], ['yard-layout.json'])
        self.assertEqual(json.loads((self.folder / 'yard-layout.json').read_text(encoding='utf-8')), LAYOUT)

    def test_invalid_data_never_overwrites_the_saved_layout(self):
        yard_layout.save(self.folder, encoded(LAYOUT))
        invalid = [None, [], {}, {'items': {}}, {'items': [None]},
                   {'items': [], 'path': '../source/yard'},
                   {'items': LAYOUT['items'] * 2}, {'items': [LAYOUT['items'][0]] * 257}]
        for field, values in {
            'id': ['../yard', 'a/b', 'a\\b', 'C:yard', '', 'x' * 65, 1, '椅子'],
            'position': [[1, 2], [0, 0, 10001], [True, 0, 0], ['1', 0, 0],
                         [float('nan'), 0, 0], [0, float('inf'), 0], [10 ** 400, 0, 0], {}],
            'rotation': [True, 90.0, 45, 360, -90, '90', None],
        }.items():
            for value in values:
                body = copy.deepcopy(LAYOUT)
                body['items'][0][field] = value
                invalid.append(body)
        body = copy.deepcopy(LAYOUT)
        body['items'][0]['text'] = '不应保存的聊天'
        invalid.append(body)
        before = (self.folder / yard_layout.FILENAME).read_bytes()
        for body in invalid:
            with self.subTest(body=body), self.assertRaises(ValueError):
                yard_layout.save(self.folder, encoded(body))
            self.assertEqual((self.folder / yard_layout.FILENAME).read_bytes(), before)

    def test_malformed_duplicate_and_oversized_json_are_rejected_before_creating_files(self):
        for raw in [b'{', b'\xff', b'{"items":[],"items":[]}', b'[' * 2000,
                    b' ' * (yard_layout.MAX_BYTES + 1)]:
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                yard_layout.save(self.folder, raw)
            self.assertFalse(self.folder.exists())

    def test_reset_discards_overrides_and_restores_the_initial_layout_contract(self):
        initial = {'chair-1': {'position': [0, 0, 0], 'rotation': 0}}
        def effective_layout():
            result = copy.deepcopy(initial)
            for item in yard_layout.read(self.folder)['items']:
                result[item['id']] = {k: v for k, v in item.items() if k != 'id'}
            return result
        yard_layout.save(self.folder, encoded(LAYOUT))
        self.assertNotEqual(effective_layout(), initial)
        self.assertEqual(yard_layout.reset(self.folder, b'{}'), {'items': []})
        self.assertEqual(effective_layout(), initial)
        self.assertFalse((self.folder / yard_layout.FILENAME).exists())
        self.assertEqual(yard_layout.reset(self.folder, b'{}'), {'items': []})

    def test_reset_refuses_extra_data_without_deleting_layout(self):
        yard_layout.save(self.folder, encoded(LAYOUT))
        for body in [None, [], {'items': []}, {'path': '../yard'}]:
            with self.subTest(body=body), self.assertRaises(ValueError):
                yard_layout.reset(self.folder, encoded(body))
        self.assertEqual(yard_layout.read(self.folder), LAYOUT)

    def test_a_failed_write_preserves_the_previous_layout_and_cleans_its_temporary_file(self):
        yard_layout.save(self.folder, encoded(LAYOUT))
        with patch.object(yard_layout.os, 'replace', side_effect=OSError('write failed')):
            with self.assertRaises(OSError):
                yard_layout.save(self.folder, b'{"items":[]}')
        self.assertEqual(yard_layout.read(self.folder), LAYOUT)
        self.assertEqual([p.name for p in self.folder.iterdir()], [yard_layout.FILENAME])

    def test_corrupt_saved_data_is_rejected_on_read(self):
        self.folder.mkdir()
        path = self.folder / yard_layout.FILENAME
        for raw in [b'{', b'{"items":[{"id":"../yard"}]}', b' ' * (yard_layout.MAX_BYTES + 1)]:
            path.write_bytes(raw)
            with self.assertRaises(ValueError):
                yard_layout.read(self.folder)


class YardBodiesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name) / 'data'

    def test_the_table_starts_with_the_four_defaults_and_keeps_changes(self):
        self.assertEqual(yard_bodies.read(self.folder), yard_bodies.DEFAULTS)
        self.assertEqual(set(yard_bodies.DEFAULTS), {'claude', 'codex', 'gpt', 'deepseek'})
        yard_bodies.assign(self.folder, 'gpt', 'GPT_new.vrm')
        yard_bodies.assign(self.folder, 'deepseek', None)
        table = yard_bodies.read(self.folder)
        self.assertEqual(table['gpt'], 'GPT_new.vrm')
        self.assertNotIn('deepseek', table)
        self.assertEqual(table['claude'], 'Claude_v5f.bbmodel')
        self.assertEqual([p.name for p in self.folder.iterdir()], [yard_bodies.FILENAME])

    def test_bad_names_never_reach_the_table(self):
        yard_bodies.assign(self.folder, 'claude', 'Claude_v5f.bbmodel')
        before = (self.folder / yard_bodies.FILENAME).read_bytes()
        for member, body in [('claude', '../web.py'), ('claude', 'a/b.bbmodel'), ('claude', 'x..bbmodel'),
                             ('claude', 'body.json'), ('claude', 3), ('../x', 'Claude_v5f.bbmodel'), ('', 'a.vrm')]:
            with self.subTest(member=member, body=body), self.assertRaises(ValueError):
                yard_bodies.assign(self.folder, member, body)
            self.assertEqual((self.folder / yard_bodies.FILENAME).read_bytes(), before)
        (self.folder / yard_bodies.FILENAME).write_text('{"claude":"..\\\\x.bbmodel"}', encoding='utf-8')
        with self.assertRaises(ValueError):
            yard_bodies.read(self.folder)


class YardLayoutHTTPTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name) / 'user-data'
        patcher = patch.object(web, 'data_dir', return_value=self.folder)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Only the HTTP server is needed; no chat, memory database or account is opened.
        self.app = object.__new__(web.WebApp)
        self.app.token = 'isolated-yard-test'
        self.app.serve()
        self.addCleanup(self.app.server.server_close)
        self.addCleanup(self.app.server.shutdown)

    def call(self, method, path='/api/yard/layout', raw=None, token=True, host='127.0.0.1', headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.app.server.server_port, timeout=5)
        try:
            given = {'Host': host, **(headers or {})}
            if token:
                given['X-Leswi-Token'] = self.app.token
            conn.request(method, path, body=raw, headers=given)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def test_save_read_and_reset_through_http(self):
        self.assertEqual(self.call('GET'), (200, {'items': []}))
        self.assertEqual(self.call('POST', raw=encoded(LAYOUT)), (200, LAYOUT))
        self.assertEqual(self.call('GET'), (200, LAYOUT))
        self.assertTrue((self.folder / 'yard-layout.json').is_file())
        self.assertEqual(self.call('POST', '/api/yard/layout/reset', b'{}'), (200, {'items': []}))
        self.assertEqual(self.call('GET'), (200, {'items': []}))
        self.assertFalse((self.folder / 'yard-layout.json').exists())

    def test_invalid_data_is_not_saved_and_reset_rejects_unknown_fields(self):
        self.assertEqual(self.call('POST', raw=encoded(LAYOUT))[0], 200)
        for raw in [b'{', b'null', b'{"items":[],"filename":"../yard"}']:
            self.assertEqual(self.call('POST', raw=raw)[0], 400)
            self.assertEqual(self.call('GET'), (200, LAYOUT))
        self.assertEqual(self.call('POST', '/api/yard/layout/reset', b'{"id":"chair-1"}')[0], 400)
        self.assertEqual(self.call('GET'), (200, LAYOUT))

    def test_both_write_routes_limit_size_before_reading_the_body(self):
        for path in ['/api/yard/layout', '/api/yard/layout/reset']:
            # No body is sent: a server that reads before checking the limit would hang.
            self.assertEqual(self.call('POST', path, headers={'Content-Length': str(yard_layout.MAX_BYTES + 1)})[0], 413)
        self.assertFalse(self.folder.exists())

    def test_invalid_content_lengths_are_refused(self):
        for length in ['-1', 'not-a-number']:
            self.assertEqual(self.call('POST', headers={'Content-Length': length})[0], 400)
        self.assertFalse(self.folder.exists())

    def home(self, **members):
        """The home backend the open home talks to (WebApp.yard_engine), here without a chat: wakings are only noted."""
        from memorynet import homenet
        self.app.view = SimpleNamespace(work_members=dict.fromkeys(members.get('work', ['claude'])),
                                        companions=dict.fromkeys(members.get('companions', [])), label=lambda m: m.title())
        self.app.home_lock = threading.Lock()
        engine = self.app._homenet = homenet.Home(self.folder / 'home', label=lambda m: '用户' if m == 'user' else m.title())
        self.addCleanup(engine.close)
        self.woken = []
        engine.wake = lambda member, reason, gen=0: self.woken.append((member, reason))
        self.app.yard_engine = lambda: engine
        return engine

    def pending(self, member):
        net = self.app._homenet.net(member)
        with net.lock:
            return [r[0] for r in net.db.execute('SELECT text FROM home_pending ORDER BY id')]

    def test_what_the_user_says_reaches_who_perceived_it(self):
        # User 2026-11-10: the members are connected now. Words to one member wake her; whoever perceived them is given
        # them at her next waking, in her own home net (it was the ledger only before, 11-07: tests/retired).
        self.home()
        said = {'kind': 'addressed', 'target': 'claude', 'text': '早', 'place': [1, 2],
                'perceivers': {'claude': '看见'}}
        self.assertEqual(self.call('POST', '/api/yard/happened', json.dumps(said).encode()), (200, {'ok': True}))
        self.assertEqual(self.call('POST', '/api/yard/happened', b'{"kind":"say","text":"hi"}')[0], 200)
        for bad in [b'{"kind":"addressed","target":"nobody","text":"x"}', b'{"kind":"act","text":"x"}', b'{"kind":"say"}']:
            self.assertEqual(self.call('POST', '/api/yard/happened', bad)[0], 400)
        rows = self.app._homenet.ledger.execute('SELECT kind, who, what, target, place FROM events ORDER BY id').fetchall()
        self.assertEqual(rows, [('addressed', 'user', '用户对Claude说：早', 'claude', '[1.0, 2.0]'),
                                ('say', 'user', '用户说：hi', '', 'null')])
        self.assertEqual(self.woken, [('claude', '用户在家里对你说话')])  # the one spoken to, once; "hi" to no one wakes nobody
        self.assertEqual(self.pending('claude'), ['用户对Claude说：早'])  # what she is given when she wakes
        self.assertEqual(self.call('POST', '/api/yard/happened', b'{"kind":"say","text":"x"}', token=False)[0], 403)
        self.assertEqual([r[6] for r in self.app._homenet.recent()],
                         [{}, {'claude': {'saw': True, 'heard': False, 'felt': False, 'who': None}}])
        self.app._homenet.plan('claude', '看书', after_minutes=None, focus=['codex'])  # she asked to be left alone
        self.assertEqual(self.call('POST', '/api/yard/happened', encoded(said))[0], 200)
        self.assertEqual(len(self.woken), 1)  # not woken now; still given it at her next waking
        self.assertEqual(self.pending('claude')[-1], '用户对Claude说：早')

    def test_knock_is_recorded_and_wakes_her_once(self):
        # User 2026-11-14: a knock at her door wakes her (only kept before: tests/retired/knock_only_kept_2026_11_14.py).
        # Heard and not seen, she does not know who knocked.
        self.home()
        event = {'kind': 'knock', 'target': 'claude', 'place': [1, 2],
                 'perceivers': {'claude': {'heard': True, 'clear': True}}}
        self.assertEqual(self.call('POST', '/api/yard/happened', encoded(event)), (200, {'ok': True, 'woken': True}))
        rows = self.app._homenet.ledger.execute('SELECT kind, who, what, target FROM events').fetchall()
        self.assertEqual(rows, [('knock', 'user', '用户敲了敲Claude的房门', 'claude')])
        self.assertNotIn('clear', self.app._homenet.recent()[0][6]['claude'])
        self.assertEqual(self.woken, [('claude', '有人来找你')])
        self.assertEqual(self.pending('claude'), [])  # hers is the waking's, told once when she wakes
        self.assertIn('听见：有人敲了敲Claude的房门', self.app._homenet.take_pending('claude'))
        event['target'] = 'nobody'
        self.assertEqual(self.call('POST', '/api/yard/happened', encoded(event))[0], 400)

    def test_who_perceived_it_goes_to_the_ledger_checked(self):
        # yard_sense.js views as the page will send them: a known voice names the speaker unseen (user 2026-11-07).
        self.home(work=['claude', 'codex'], companions=['gpt'])
        said = {'kind': 'say', 'text': '开饭了', 'perceivers': {
            'claude': {'kind': 'say', 'saw': True, 'heard': True, 'felt': False, 'who': 'user', 'at': [1, 2]},
            'codex': {'kind': 'say', 'saw': False, 'heard': True, 'felt': False, 'who': 'user', 'byVoice': True,
                      'extra': 'dropped'},
            'gpt': {'saw': False, 'heard': False, 'felt': False, 'who': None}}}
        self.assertEqual(self.call('POST', '/api/yard/happened', json.dumps(said).encode()), (200, {'ok': True}))
        self.assertEqual(self.app._homenet.recent()[0][6], {
            'claude': {'saw': True, 'heard': True, 'felt': False, 'who': 'user'},
            'codex': {'saw': False, 'heard': True, 'felt': False, 'who': 'user', 'byVoice': True}})
        bad = [{'nobody': '看见'}, {'user': '看见'}, {'claude': '闻到'}, {'claude': {'heard': True, 'who': 'codex'}},
               ['claude']]
        for perceivers in bad:
            raw = json.dumps({'kind': 'say', 'text': 'x', 'perceivers': perceivers}).encode()
            self.assertEqual(self.call('POST', '/api/yard/happened', raw)[0], 400, perceivers)
        self.assertEqual(len(self.app._homenet.recent()), 1)  # a refused event is not half kept
        # Words to no one wake no one; each is given what she got of them (Codex knows the voice, not the words).
        self.assertEqual(self.woken, [])
        # Claude sees and hears but is not close enough for 听清: who talks, not the words (Codex's review, 11-10)
        self.assertEqual(self.pending('claude'), ['用户在说话，听不清'])
        self.assertEqual(self.pending('codex'), ['用户在说话，听不清'])
        self.assertEqual(self.pending('gpt'), [])

    def test_seeing_someone_talk_does_not_give_the_words(self):
        # Codex's review 2026-11-10: a bystander who saw and heard but not clearly, or saw and did not hear at all, was
        # given the whole sentence. Only 听清 (or being the one spoken to) gives the words.
        self.home(work=['claude', 'codex'], companions=['gpt', 'deepseek'])
        said = {'kind': 'addressed', 'target': 'deepseek', 'text': '晚上吃火锅', 'perceivers': {
            'claude': {'kind': 'addressed', 'saw': True, 'heard': True, 'felt': False, 'who': 'user'},
            'codex': {'kind': 'addressed', 'saw': True, 'heard': False, 'felt': False, 'who': 'user'},
            'gpt': {'kind': 'addressed', 'saw': True, 'heard': True, 'felt': False, 'who': 'user', 'clear': True},
            'deepseek': {'kind': 'addressed', 'saw': True, 'heard': False, 'felt': False, 'who': 'user'}}}
        self.assertEqual(self.call('POST', '/api/yard/happened', encoded(said)), (200, {'ok': True}))
        self.assertEqual(self.pending('claude'), ['用户在说话，听不清'])
        self.assertEqual(self.pending('codex'), ['用户在说话，听不见'])
        self.assertEqual(self.pending('gpt'), ['用户对Deepseek说：晚上吃火锅'])  # within 3 m: the words
        self.assertEqual(self.pending('deepseek'), ['用户对Deepseek说：晚上吃火锅'])  # spoken to: she hears them
        self.assertEqual(self.woken, [('deepseek', '用户在家里对你说话')])
        # the same for words to no one, and the knock (not a voice) still told whole to who saw it
        self.assertEqual(self.call('POST', '/api/yard/happened', encoded(dict(said, kind='say')))[0], 200)
        self.assertEqual(self.pending('codex')[-1], '用户在说话，听不见')
        self.assertEqual(self.pending('deepseek')[-1], '用户在说话，听不见')
        self.assertEqual(self.call('POST', '/api/yard/happened', encoded(dict(said, kind='knock')))[0], 200)
        self.assertEqual(self.pending('claude')[-1], '用户敲了敲Deepseek的房门')
        self.assertTrue(all('晚上吃火锅' not in t for m in ('claude', 'codex') for t in self.pending(m)))

    def test_heard_clearly_is_kept_for_voices_heard_only(self):
        # User 2026-11-07: a voice within 3 m, no wall between, is 听清; footsteps have no such step.
        self.home(work=['claude', 'codex'], companions=['gpt'])
        said = {'kind': 'say', 'text': '开饭了', 'perceivers': {
            'claude': '听清',
            'codex': {'saw': False, 'heard': True, 'felt': False, 'who': 'user', 'byVoice': True, 'clear': True},
            'gpt': {'saw': True, 'heard': False, 'felt': False, 'who': 'user', 'clear': True}}}
        self.assertEqual(self.call('POST', '/api/yard/happened', json.dumps(said).encode()), (200, {'ok': True}))
        self.assertEqual(self.app._homenet.recent()[0][6], {
            'claude': {'saw': False, 'heard': True, 'felt': False, 'who': None, 'clear': True},
            'codex': {'saw': False, 'heard': True, 'felt': False, 'who': 'user', 'byVoice': True, 'clear': True},
            'gpt': {'saw': True, 'heard': False, 'felt': False, 'who': 'user'}})  # did not hear: no clear
        members = {'claude': None}
        step = {'claude': {'heard': True, 'clear': True}}
        self.assertEqual(web._yard_perceivers(step, members, 'user', 'act'),
                         {'claude': {'saw': False, 'heard': True, 'felt': False, 'who': None}})
        self.assertEqual(web._yard_perceivers({'claude': '听清'}, members, 'user', 'touched'),
                         {'claude': {'saw': False, 'heard': True, 'felt': False, 'who': None}})
        self.assertEqual(web._yard_perceivers({'claude': '听清'}, members, 'user', 'addressed')['claude']['clear'], True)
        self.assertEqual(web._yard_perceivers({'claude': {'heard': True, 'clear': 'yes'}}, members, 'user', 'say'),
                         {'claude': {'saw': False, 'heard': True, 'felt': False, 'who': None}})

    def test_the_roster_comes_from_the_member_body_table(self):
        # User 2026-11-07: an explicit member -> body table, never guessed from file names; the page gets it from Leswi.
        self.app.view = SimpleNamespace(work_members={'codex': None, 'claude': None, 'newcomer': None},
                                        companions={'deepseek': None}, label=lambda m: m.title())
        self.app.yard_root = web.STATIC  # the shipped yard, read only
        status, body = self.call('GET', '/api/yard/roster')
        self.assertEqual(status, 200)
        self.assertEqual(body['members'], [  # each member once, in the room's order; no body in the table: not placed
            {'member': 'codex', 'name': 'Codex', 'body': 'Codex_v4p_kf.bbmodel'},
            {'member': 'claude', 'name': 'Claude', 'body': 'Claude_v5f.bbmodel'},
            {'member': 'deepseek', 'name': 'Deepseek', 'body': 'DeepSeek_v3p_rf.bbmodel'}])
        self.assertFalse(self.folder.exists())  # reading the defaults writes nothing
        self.assertEqual(self.call('GET', '/api/yard/roster', token=False)[0], 403)
        # Changing a body changes only that row; a file that is not there leaves the member out, not in another body.
        yard_bodies.assign(self.folder, 'newcomer', 'Claude_v5f.bbmodel')
        yard_bodies.assign(self.folder, 'codex', 'Missing_body.bbmodel')
        names = [(m['member'], m['body']) for m in self.call('GET', '/api/yard/roster')[1]['members']]
        self.assertEqual(names, [('claude', 'Claude_v5f.bbmodel'), ('newcomer', 'Claude_v5f.bbmodel'),
                                 ('deepseek', 'DeepSeek_v3p_rf.bbmodel')])

    def test_read_save_and_reset_require_token_and_local_host(self):
        for method, path, raw in [('GET', '/api/yard/layout', None),
                                  ('POST', '/api/yard/layout', encoded(LAYOUT)),
                                  ('POST', '/api/yard/layout/reset', b'{}')]:
            self.assertEqual(self.call(method, path, raw, token=False)[0], 403)
            self.assertEqual(self.call(method, path, raw, host='evil.example')[0], 403)
        self.assertFalse(self.folder.exists())


if __name__ == '__main__':
    unittest.main()
