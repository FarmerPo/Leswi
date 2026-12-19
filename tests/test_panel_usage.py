"""Panel usage from synthetic ledgers and quota snapshots, without account requests."""
import datetime
import json
import sqlite3
import threading
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

from memorynet import panel_usage, quota, usage_ledger


class PanelUsageTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.datetime(2026, 11, 25, 12, 50).astimezone()
        self.db = sqlite3.connect(':memory:', check_same_thread=False)
        self.addCleanup(self.db.close)
        self.chat = SimpleNamespace(net=SimpleNamespace(db=self.db, lock=threading.RLock()), closed=False,
                                    space_id='private-space', space=lambda: {'name': '测试空间', 'folder': 'private-path'},
                                    members={}, label=str.title)
        self.digest = 'current-digest'
        self.requested = ['usage', 'quota']
        self.grant = {'digest': self.digest, 'data': ['usage', 'quota'], 'at': 'first-grant'}

    def authorize(self):
        return self.digest, self.requested, self.grant

    def read(self, **options):
        return panel_usage.read(self.chat, **({'instance': 'panel', 'space': self.chat.space_id,
                                              'authorize': self.authorize, 'now': self.now} | options))

    def record(self, member, billing, parts, *, seconds=0, model='sample', currency=None, retry=False, kind=''):
        at = (self.now - datetime.timedelta(seconds=seconds)).isoformat()
        receipt = {key: value for key, value in zip(('prompt_cache_hit_tokens', 'prompt_cache_miss_tokens',
                                                      'completion_tokens'), parts) if value is not None}
        receipt['private'] = 'raw-receipt'
        prices = {model: {'currency': currency, 'hit': 1, 'miss': 2, 'output': 3, 'source': 'private-url',
                          'checked': '2026-11-25'}} if currency else {}
        usage_ledger.record(self.db, member, billing, receipt, model=model, kind=kind, at=at, retry=retry,
                            prices=prices, served='private-served-model', turn=731)

    def test_field_counts_billing_and_buckets(self):
        usage_ledger.ensure(self.db)
        self.record('claude', 'api', (80, 10, 0), currency='USD')
        self.record('claude', 'subscription', (200, 30, 10), model='other', seconds=86400, kind='build')
        self.record('deepseek', 'api', (None, 20, 5), seconds=60)
        self.record('deepseek', 'api', (10, 15, 0), model='old', currency='CNY', seconds=10 * 86400)
        self.record('gemini', 'api', (0, 0, 0), currency='CNY')
        self.record('gemini', 'api', (None, None, None), retry=True)
        result = self.read(span='7d')
        self.assertEqual(result['schema'], 'leswi.usage/2')
        self.assertEqual(result['scope'], ['usage', 'quota'])
        self.assertEqual(result['space'], {'label': '测试空间'})
        self.assertEqual(datetime.datetime.fromisoformat(result['generated_at']), self.now)
        self.assertEqual(result['since'], '2026-11-15')
        self.assertEqual(result['today']['calls'], 4)
        self.assertEqual(result['total']['calls'], 5)
        self.assertEqual(result['total']['tokens'], {'hit': 280, 'miss': 60, 'output': 15})
        self.assertEqual(result['total']['unknown'], {'hit': 2, 'miss': 1, 'output': 1})
        self.assertEqual(result['total']['unknown_calls'], 2)
        self.assertEqual((result['total']['retries'], result['total']['work']), (1, 1))
        api, subscription = (result['total']['by_billing'][b] for b in ('api', 'subscription'))
        self.assertEqual((api['money'], api['unpriced_calls']), ({'USD': 0.0001, 'CNY': 0.0}, 2))
        self.assertEqual((subscription['money'], subscription['unpriced_calls']), ({}, 1))
        self.assertNotIn('money', result['total'])
        claude, deepseek, gemini = result['members']
        self.assertEqual([m['member'] for m in result['members']], ['claude', 'deepseek', 'gemini'])
        self.assertEqual(claude['models'], ['sample', 'other'])
        self.assertEqual([p['calls'] for p in claude['by_billing'].values()], [1, 1])
        self.assertEqual(deepseek['tokens'], {'hit': None, 'miss': 20, 'output': 5})
        self.assertEqual(gemini['tokens'], {'hit': 0, 'miss': 0, 'output': 0})
        self.assertEqual(gemini['unknown'], {'hit': 1, 'miss': 1, 'output': 1})
        self.assertIsNone(deepseek['by_billing']['subscription'])
        self.assertEqual(len(result['buckets']), 7)
        self.assertEqual(result['buckets'][0]['members'], {})
        self.assertEqual(result['buckets'][-1]['members']['deepseek'],
                         {k: deepseek[k] for k in ('calls', 'tokens', 'unknown')})
        self.assertEqual(len(result['buckets'][-1]['members']), 3)
        self.assertEqual(self.read(span='30d')['total']['calls'], 6)
        self.assertNotIn('private', json.dumps(result))

    def test_empty_space_and_legacy_ledger(self):
        result = self.read()
        self.assertEqual((result['since'], result['members'], result['buckets'], result['quota']), (None, [], [], []))
        self.assertEqual(result['recent'], [])
        self.assertEqual(result['span'], 'all')
        for part in (result['today'], result['total']):
            self.assertEqual((part['calls'], part['tokens'], part['unknown']), (0, dict.fromkeys(usage_ledger.PARTS, 0),
                                                                             dict.fromkeys(usage_ledger.PARTS, 0)))
            self.assertEqual(part['by_billing'], {'api': None, 'subscription': None})
        self.assertIsNone(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='usage_ledger'").fetchone())
        usage_ledger.ensure(self.db)
        self.record('gemini', 'api', (None, None, None))
        self.db.execute('ALTER TABLE usage_ledger DROP COLUMN served')
        result = self.read(span='6h')
        self.assertEqual(result['total']['tokens'], dict.fromkeys(usage_ledger.PARTS))
        self.assertEqual(result['total']['unknown_calls'], 1)
        self.assertEqual(result['buckets'][-1]['members']['gemini']['unknown'], dict.fromkeys(usage_ledger.PARTS, 1))
        self.assertEqual(result['recent'][0]['member'], 'Gemini')
        self.assertNotIn('served', [r[1] for r in self.db.execute('PRAGMA table_info(usage_ledger)')])

    def test_call_types_and_recent_rows_are_read_from_the_same_space(self):
        usage_ledger.ensure(self.db)
        for i in range(21):
            self.record('claude', 'api', (1, 2, 3), model=f'old-{i}', seconds=8 * 86400, kind='build')
        self.record('claude', 'api', (3, 4, 5), kind='build', currency='CNY')
        self.record('claude', 'subscription', (None, 7, 0), kind='chat', retry=True)
        self.record('claude', 'api', (None, None, None), kind='draw')
        self.record('gpt', 'subscription', (0, 0, 0), model=None)

        result = self.read(span='7d')
        work, chat, draw = (result['members'][0]['by_kind'][key] for key in ('build', 'chat', 'draw'))
        self.assertEqual((work['calls'], work['tokens']), (1, {'hit': 3, 'miss': 4, 'output': 5}))
        self.assertEqual((chat['calls'], chat['tokens']), (1, {'hit': None, 'miss': 7, 'output': 0}))
        self.assertEqual((draw['calls'], draw['tokens']), (1, dict.fromkeys(usage_ledger.PARTS)))
        self.assertEqual(result['total']['by_kind']['chat']['calls'], 1)
        self.assertEqual(result['total']['calls'], 4)
        self.assertEqual(result['members'][1]['by_kind'], {})

        recent = result['recent']
        self.assertEqual(recent, self.read(span='30d')['recent'])
        self.assertEqual(len(recent), 20)
        self.assertEqual([row['kind'] for row in recent[:4]], ['', 'draw', 'chat', 'build'])
        self.assertEqual([row['model'] for row in recent[4:]], [f'old-{i}' for i in range(20, 4, -1)])
        self.assertEqual(recent[0], {'at': self.now.isoformat(), 'member': 'Gpt', 'kind': '', 'model': None,
                                     'hit': 0, 'miss': 0, 'output': 0, 'cost': None, 'retry': False})
        self.assertIs(recent[2]['retry'], True)
        self.assertEqual(recent[3]['cost'], {'currency': 'CNY', 'amount': 0.000026, 'estimated': False})
        self.assertNotIn('private', json.dumps(recent))

    def test_only_authorized_sources_are_read(self):
        common = {'schema', 'scope', 'space', 'span', 'generated_at'}
        self.grant['data'] = ['usage']
        with patch.object(quota, 'peek', side_effect=AssertionError('read quota')):
            self.assertEqual(set(self.read()), common | {'since', 'today', 'total', 'members', 'buckets', 'recent'})
        self.requested = ['quota', 'other']
        self.grant['data'] = ['usage', 'quota', 'other']
        with patch.object(usage_ledger, 'summary_rows', side_effect=AssertionError('read ledger')):
            result = self.read()
        self.assertEqual(set(result), common | {'quota'})
        self.assertEqual(result['scope'], ['quota'])

    def test_invalid_authorization_space_and_span(self):
        with patch.object(panel_usage, '_response', side_effect=AssertionError('read data')):
            for options in ({'space': 'other-space'}, {'instance': ''}, {'authorize': lambda: None},
                            {'authorize': lambda: ('changed-digest', self.requested, self.grant)},
                            {'authorize': lambda: (self.digest, ['other'], self.grant)}):
                with self.subTest(options=options), self.assertRaises(panel_usage.UsageError) as caught:
                    self.read(**options)
                self.assertEqual(caught.exception.error, {'code': -32000, 'message': '未授权', 'data': {'state': 'need_grant'}})
            for span in ('3d', [], None):
                with self.subTest(span=span), self.assertRaises(panel_usage.UsageError) as caught:
                    self.read(span=span)
                self.assertEqual(caught.exception.error, {'code': -32602, 'message': '不认识的时间范围', 'data': {'span': span}})

    def test_quota_snapshots_only_and_status_precedence(self):
        stamp = self.now.timestamp()
        fresh = {'updated': stamp - 60, 'main': 'claude', 'windows': [{'bucket': 'claude', 'minutes': 300, 'used_percent': 0,
                                                     'resets_at': stamp + 600, 'private': 'private-window'}]}
        old = {'updated': stamp - 901, 'windows': []}
        failed = {'failed': True, 'updated': stamp - 1800, 'message': 'private-error', 'available': False,
                  'balances': [{'currency': 'CNY', 'total': '0.00', 'private': 'private-balance'}]}
        def connector(billing, snapshot, **options):
            cache = quota.Quota()
            cache.snapshot = snapshot
            return SimpleNamespace(billing=billing, quota=cache, **options)
        private = 'https://example.invalid/private-endpoint'
        claude = connector('subscription', fresh, provider='claude')
        self.chat.work_members = {'codex': connector('subscription', old, provider='codex')}
        self.chat.members = {'claude': claude, 'gpt': SimpleNamespace(billing='subscription'),
                             'deepseek': connector('api', failed, base_url='https://api.deepseek.com/v1'),
                             'gemini': connector('api', fresh, base_url=private)}
        self.requested = ['quota']
        with patch.object(quota.Quota, 'balance', side_effect=AssertionError('balance query')), \
                patch.object(quota.Quota, 'subscription', side_effect=AssertionError('subscription query')):
            result = self.read()
            self.assertEqual(self.read(), result)
            rows = {r['member']: r for r in result['quota']}
            self.assertEqual({m: r['status'] for m, r in rows.items()},
                             {'codex': 'stale', 'claude': 'ok', 'gpt': 'stale', 'deepseek': 'failed', 'gemini': 'unsupported'})
            self.assertEqual(rows['gpt']['shared_from'], 'codex')
            self.assertEqual(rows['gpt']['updated_at'], rows['codex']['updated_at'])
            self.assertEqual(rows['deepseek']['balances'], [{'currency': 'CNY', 'total': '0.00'}])
            self.assertIs(rows['deepseek']['available'], False)
            window, = rows['claude']['windows']
            self.assertEqual(set(window), {'bucket', 'minutes', 'used_percent', 'resets_at'})
            self.assertEqual((window['bucket'], window['minutes'], window['used_percent']), ('5h', 300, 0))
            self.assertEqual(datetime.datetime.fromisoformat(window['resets_at']).timestamp(), stamp + 600)
            self.assertNotIn('private', json.dumps(result))
            claude.quota.snapshot = dict(fresh, windows=[dict(fresh['windows'][0], resets_at=stamp)])
            self.assertEqual(next(r for r in self.read()['quota'] if r['member'] == 'claude')['status'], 'stale')
            claude.quota.snapshot = {'failed': True, 'message': 'private-first-failure'}
            missing = next(r for r in self.read()['quota'] if r['member'] == 'claude')
            self.assertEqual((missing['status'], missing['updated_at']), ('missing', None))

    def test_concurrent_reads_merge_and_recheck_grant(self):
        for updated in (None, 'renewed-grant', 'same-grant'):
            with self.subTest(updated=updated):
                self.grant = {'digest': self.digest, 'data': ['usage'], 'at': 'same-grant'}
                started, waiting, finish = (threading.Event() for _ in range(3))
                class ObservedFuture(Future):
                    def result(self):
                        waiting.set()
                        return super().result()

                def response(*args):
                    started.set()
                    self.assertTrue(finish.wait(3))
                    return {'scope': ['usage']}

                with ThreadPoolExecutor(2) as pool, patch.object(panel_usage, 'Future', ObservedFuture), \
                        patch.object(panel_usage, '_response', side_effect=response) as compute:
                    first = pool.submit(self.read)
                    try:
                        self.assertTrue(started.wait(3))
                        second = pool.submit(self.read)
                        self.assertTrue(waiting.wait(3))
                        self.grant = dict(self.grant, at=updated) if updated else None
                    finally:
                        finish.set()
                    for reply in (first, second):
                        if updated == 'same-grant':
                            self.assertEqual(reply.result(3), {'scope': ['usage']})
                        else:
                            with self.assertRaises(panel_usage.UsageError) as caught:
                                reply.result(3)
                            self.assertEqual(caught.exception.error['data'], {'state': 'need_grant'})
                    compute.assert_called_once()

    def test_in_flight_result_is_rejected_after_space_changes(self):
        original = panel_usage._response

        def response(*args):
            result = original(*args)
            self.chat.space_id = 'another-space'
            return result

        with patch.object(panel_usage, '_response', side_effect=response), self.assertRaises(panel_usage.UsageError) as caught:
            self.read()
        self.assertEqual(caught.exception.error['data'], {'state': 'need_grant'})

    def test_other_spaces_need_usage_all_and_isolated_stays_out_of_all(self):
        import pathlib
        import tempfile
        from memorynet.spaces import Spaces
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(__import__('shutil').rmtree, root, True)
        spaces = Spaces(root, protector=SimpleNamespace(seal=lambda b: b, open=lambda b: b))
        game = spaces.create('游戏区')
        test = spaces.create('测试区')
        spaces.set_isolated(test['id'])
        her = spaces.create('瑶', 'life', life='single', members=['yao'])
        trial = spaces.create('试陪伴', 'life', life='single', members=['mei'])
        spaces.set_isolated(trial['id'])
        unread = spaces.create('旧空间')
        (root / unread['folder']).mkdir(parents=True)
        (root / unread['folder'] / 'net.mnc').write_bytes(b'sealed')
        spaces.create('没用过')
        self.chat.spaces, self.chat.space_id, self.chat.companions = spaces, 'default', {'yao': None}
        self.chat.space = lambda: {'name': '默认空间'}
        usage_ledger.ensure(self.db)
        self.record('claude', 'api', (1, 0, 0), seconds=30)
        for space, member, seconds in ((game, 'codex', 10), (test, 'gpt', 20), (her, 'yao', 5), (trial, 'mei', 1)):
            (root / space['folder']).mkdir(parents=True)
            db = sqlite3.connect(root / space['folder'] / 'net.db')
            db.execute('PRAGMA journal_mode=WAL')  # as net.py keeps them; closed, it leaves only net.db
            usage_ledger.ensure(db)
            usage_ledger.record(db, member, 'api', {'prompt_cache_miss_tokens': 1}, model='m', served='private-served',
                                at=(self.now - datetime.timedelta(seconds=seconds)).isoformat())
            db.commit()
            db.close()

        here = self.read()  # no target: the space it was opened in, as before
        self.assertEqual((here['space'], here['total']['calls']), ({'label': '默认空间'}, 1))
        self.assertNotIn('spaces', here)
        self.assertNotIn('target', here)
        self.assertNotIn('space', here['recent'][0])
        with self.assertRaises(panel_usage.UsageError) as caught:
            self.read(target='all')
        self.assertEqual(caught.exception.error['message'], '没授权看其他空间')

        self.requested = self.grant['data'] = ['usage_all']
        here = self.read()
        listed = here['spaces']
        key = {s['label']: s['key'] for s in listed}
        self.assertEqual(here['target'], key['默认空间'])
        self.assertNotEqual(self.read(instance='other-panel')['target'], here['target'])  # each panel its own names
        self.assertNotIn(game['id'], json.dumps(here))
        self.assertEqual([(s['label'], s['group'], s['isolated']) for s in listed],
                         [('默认空间', 'work', False), ('游戏区', 'work', False), ('测试区', 'work', True),
                          ('旧空间', 'work', False), ('没用过', 'work', False), ('Yao', 'life', False),
                          ('试陪伴', 'life', True)])
        every = self.read(target='all')
        self.assertEqual((every['space']['label'], every['total']['calls']), ('全部空间', 3))  # not the test space
        self.assertEqual(every['unread'], ['旧空间'])
        self.assertEqual([(r['space'], r['member']) for r in every['recent']],
                         [('Yao', 'Yao'), ('游戏区', 'Codex'), ('默认空间', 'Claude')])  # newest first across spaces
        self.assertEqual(self.read(target=key['测试区'])['total']['calls'], 1)  # picked on its own, it is shown
        life = self.read(target='life')
        self.assertEqual((life['space']['label'], [m['member'] for m in life['members']]), ('陪伴区', ['yao']))
        self.assertEqual(self.read(target=key['试陪伴'])['members'][0]['member'], 'mei')  # isolated: on its own only
        self.assertEqual(self.read(target=key['游戏区'])['members'][0]['member'], 'codex')
        self.assertNotIn('private', json.dumps(every))
        for target in ('nowhere', 5, game['id']):
            with self.subTest(target=target), self.assertRaises(panel_usage.UsageError):
                self.read(target=target)
        for space in (game, test, her, trial):  # read only: nothing written there, no -wal/-shm left behind
            self.assertEqual(sorted(p.name for p in (root / space['folder']).iterdir()), ['net.db'])
        self.check_rooms_opening_and_closing(root / game['folder'], key['游戏区'])
        self.check_crash_leftover(root / her['folder'], key['Yao'])

    def check_rooms_opening_and_closing(self, folder, key):
        """Another room of the window holds the space: its connection is read, never the file beside it."""
        class Net:  # as net.py keeps a space open: WAL, what it committed may still be only in its -wal
            def __init__(net):
                net.folder, net.lock = folder, threading.RLock()
                net.db = sqlite3.connect(folder / 'net.db', check_same_thread=False)
                net.db.execute('PRAGMA journal_mode=WAL')
                net.db.execute('PRAGMA wal_autocheckpoint=0')

            closed = property(lambda net: net.__dict__.get('shut', False))

            def add(net):
                usage_ledger.record(net.db, 'codex', 'api', {'prompt_cache_miss_tokens': 1}, model='m',
                                    at=(self.now - datetime.timedelta(seconds=2)).isoformat())
                net.db.commit()

            def close(net):
                with net.lock:
                    net.shut = True
                    net.db.close()  # the last connection: checkpointed into net.db, -wal and -shm removed

        rooms = []
        self.chat.open_rooms = lambda: (self.chat, *rooms)
        self.chat.net.folder = folder.parent / 'current'
        calls = lambda: self.read(target=key)['total']['calls']
        # Open in a room: its commit still only in the -wal is counted.
        room = SimpleNamespace(net=Net())
        rooms.append(room)
        room.net.add()
        self.assertTrue((folder / 'net.db-wal').exists())
        self.assertEqual(calls(), 2)
        # Closing interleaved: the room has closed but its -wal is still there when the panel looks; the panel
        # waits rather than opening the file (mode=ro would make a -shm there), then reads what was checkpointed.
        room.net.add()
        room.net.shut = True
        real_sleep = panel_usage.time.sleep
        def closing(seconds):
            room.net.db.close()
            rooms.clear()
            real_sleep(0)
        with patch.object(panel_usage.time, 'sleep', side_effect=closing) as waited:
            self.assertEqual(calls(), 3)  # nothing it committed is lost
        waited.assert_called()
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ['net.db'])
        # Opening interleaved: a room opens it and writes into net.db while the panel reads the closed file.
        real_rows = usage_ledger.summary_rows
        def opened_meanwhile(db):
            rows = real_rows(db)
            if not rooms:
                room.net = Net()
                rooms.append(room)
                room.net.add()
                room.net.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')  # net.db itself changes under the read
            return rows
        with patch.object(usage_ledger, 'summary_rows', side_effect=opened_meanwhile):
            self.assertEqual(calls(), 4)  # read again from the room, not the stale or torn file read
        room.net.close()
        rooms.clear()
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ['net.db'])
        self.assertEqual(calls(), 4)

    def check_crash_leftover(self, folder, key):
        """A -wal no room holds (a crash): not read through, nothing made beside it, said to be unread."""
        (folder / 'net.db-wal').write_bytes(b'')
        with patch.object(panel_usage.time, 'sleep'):
            self.assertEqual(self.read(target='all')['unread'], ['旧空间', 'Yao'])
            self.assertEqual(self.read(target=key)['unread'], ['Yao'])
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ['net.db', 'net.db-wal'])

    def test_different_request_keys_and_later_refresh_compute_separately(self):
        started, finish = threading.Event(), threading.Event()
        original = panel_usage._response
        def response(*args):
            if not started.is_set():
                started.set()
                self.assertTrue(finish.wait(3))
            return original(*args)
        with ThreadPoolExecutor(2) as pool, patch.object(panel_usage, '_response', side_effect=response) as compute:
            first = pool.submit(self.read, span='7d')
            try:
                self.assertTrue(started.wait(3))
                for options in ({'span': '30d'}, {'span': '7d', 'instance': 'other-panel'},
                                {'span': '7d', 'authorize': lambda: (self.digest, self.requested,
                                                                    dict(self.grant, at='other-grant'))}):
                    reply = pool.submit(self.read, **options).result(3)
                    self.assertEqual(reply['span'], options['span'])
                other = SimpleNamespace(**(vars(self.chat) | {'space_id': 'other', 'space': lambda: {'name': '另一空间'}}))
                reply = pool.submit(panel_usage.read, other, instance='panel', space='other', authorize=self.authorize,
                                    span='7d', now=self.now).result(3)
                self.assertEqual(reply['space']['label'], '另一空间')
            finally:
                finish.set()
            self.assertEqual(first.result(3)['span'], '7d')
            self.read(span='7d')
            self.assertEqual(compute.call_count, 6)
