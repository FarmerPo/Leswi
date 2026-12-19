"""The home yard's things live in the software: only actions change them, a stale or impossible action changes
nothing but is still recorded, and every event keeps who was present, who saw and who heard it (HOME_SPEC 3-4)."""
import json
import http.client
import pathlib
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from memorynet import home


class HomeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)
        self.path = self.folder / 'home.sqlite'
        self.home = self.open()

    def open(self):
        h = home.Home(self.path)
        self.addCleanup(h.close)
        return h

    def obj(self, oid, h=None):
        return next(o for o in (h or self.home).state()['objects'] if o['id'] == oid)

    def member(self, name, h=None):
        return next(m for m in (h or self.home).state()['members'] if m['member'] == name)

    def v(self, *ids, h=None):
        return {i: self.obj(i, h)['version'] for i in ids}

    def test_tea_round_pick_pour_place_and_reopen(self):
        r = self.home.act('claude', 'pick', self.v('cup_1'), object='cup_1', hand='left')
        self.assertTrue(r['ok'], r)
        cup = self.obj('cup_1')
        self.assertEqual((cup['holder'], cup['hand'], cup['pos'], cup['on']), ('claude', 'left', None, None))
        r = self.home.act('claude', 'pick', self.v('teapot_1'), object='teapot_1', hand='right')
        self.assertTrue(r['ok'], r)
        r = self.home.act('claude', 'pour', self.v('teapot_1', 'cup_1'), teapot='teapot_1', cup='cup_1')
        self.assertTrue(r['ok'], r)
        self.assertEqual(self.obj('cup_1')['state']['tea'], 3)
        self.assertEqual(self.obj('teapot_1')['state']['tea'], 5)
        event = self.home.events()[-1]
        self.assertEqual({'teapot_1', 'cup_1', 'claude'}, set(event['before']) & set(event['after']))
        self.assertEqual(event['before']['cup_1']['state']['tea'], 0)
        self.assertEqual(event['after']['cup_1']['state']['tea'], 3)
        self.assertEqual(event['after']['teapot_1']['state']['tea'], 5)
        r = self.home.act('claude', 'place', self.v('cup_1', 'table_1'), object='cup_1', pos=[-2, 6, 0], on='table_1')
        self.assertTrue(r['ok'], r)
        self.home.close()
        again = self.open()
        cup, pot = self.obj('cup_1', again), self.obj('teapot_1', again)
        self.assertEqual((cup['holder'], cup['pos'], cup['on'], cup['state']), (None, [-2, 6, 0], 'table_1', {'tea': 3}))
        self.assertEqual((pot['holder'], pot['hand'], pot['state']['tea']), ('claude', 'right', 5))
        self.assertEqual([e['verb'] for e in again.events()], ['pick', 'pick', 'pour', 'place'])
        self.assertEqual(len(again.state()['objects']), len(home.SEED))  # reopening does not seed a second tea set

    def test_two_members_reach_for_the_same_cup_only_one_gets_it(self):
        read = self.v('cup_1')
        other = self.open()  # a second connection, as another thread or process would have
        first = self.home.act('codex', 'pick', read, object='cup_1', hand='right')
        second = other.act('gpt', 'pick', read, object='cup_1', hand='right')
        self.assertTrue(first['ok'])
        self.assertFalse(second['ok'])
        self.assertEqual(self.obj('cup_1')['holder'], 'codex')
        failed = self.home.events()[-1]
        self.assertEqual((failed['actor'], failed['ok']), ('gpt', False))
        self.assertEqual(failed['before'], failed['after'])

    def test_simultaneous_grabs_from_threads_exactly_one_wins(self):
        read = self.v('cup_1')
        homes = [self.open() for _ in home.MEMBERS]
        start, results = threading.Barrier(len(homes)), []

        def grab(h, name):
            start.wait()
            results.append(h.act(name, 'pick', read, object='cup_1', hand='left')['ok'])
        threads = [threading.Thread(target=grab, args=(h, m)) for h, m in zip(homes, home.MEMBERS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results), [False, False, False, True])
        self.assertIn(self.obj('cup_1')['holder'], home.MEMBERS)
        self.assertEqual(self.obj('cup_1')['version'], read['cup_1'] + 1)

    def test_failed_actions_change_nothing_but_are_recorded(self):
        before = self.home.state()
        attempts = [
            ('claude', 'pick', {}, dict(object='cup_1', hand='left')),                       # no version read
            ('claude', 'pick', self.v('table_1'), dict(object='table_1', hand='left')),     # cannot be carried
            ('claude', 'pour', self.v('teapot_1', 'cup_1'), dict(teapot='teapot_1', cup='cup_1')),  # pot not in hand
            ('claude', 'place', self.v('cup_1'), dict(object='cup_1', pos=[0, 0, 0])),      # cup not in hand
            ('claude', 'fly', {}, {}),                                                       # no such action
            ('nobody', 'pick', self.v('cup_1'), dict(object='cup_1', hand='left')),         # not in the yard
            ('claude', 'stand', {}, {}),                                                     # not sitting
            ('claude', 'pick', self.v('cup_1'), dict(object='cup_1')),                      # missing argument
        ]
        for actor, verb, versions, args in attempts:
            r = self.home.act(actor, verb, versions, **args)
            self.assertFalse(r['ok'], (verb, args))
            self.assertTrue(r['reason'])
        self.assertEqual(self.home.state(), before)
        events = self.home.events()
        self.assertEqual(len(events), len(attempts))
        self.assertTrue(all(not e['ok'] and e['before'] == e['after'] for e in events))

    def test_pour_failure_leaves_both_pot_and_cup(self):
        self.home.act('claude', 'pick', self.v('teapot_1'), object='teapot_1', hand='right')
        for _ in range(2):
            self.home.act('claude', 'pour', self.v('teapot_1', 'cup_1'), teapot='teapot_1', cup='cup_1')
        pot, cup = self.obj('teapot_1'), self.obj('cup_1')
        self.assertEqual((pot['state']['tea'], cup['state']['tea']), (5, 3))
        self.assertFalse(self.home.events()[-1]['ok'])  # the cup was full
        stale = self.v('teapot_1', 'cup_1')
        stale['cup_1'] -= 1
        self.assertFalse(self.home.act('claude', 'pour', stale, teapot='teapot_1', cup='cup_1')['ok'])
        self.assertEqual((self.obj('teapot_1'), self.obj('cup_1')), (pot, cup))

    def test_one_hand_holds_one_thing(self):
        self.assertTrue(self.home.act('claude', 'pick', self.v('cup_1'), object='cup_1', hand='left')['ok'])
        r = self.home.act('claude', 'pick', self.v('teapot_1'), object='teapot_1', hand='left')
        self.assertFalse(r['ok'])
        self.assertIsNone(self.obj('teapot_1')['holder'])

    def test_place_on_a_table_must_meet_its_top(self):
        self.home.act('claude', 'pick', self.v('cup_1'), object='cup_1', hand='left')
        r = self.home.act('claude', 'place', self.v('cup_1', 'table_1'), object='cup_1', pos=[-2, 3, 0], on='table_1')
        self.assertFalse(r['ok'])
        self.assertEqual(self.obj('cup_1')['holder'], 'claude')

    def test_sitting_takes_a_seat_once_and_survives_reopening(self):
        self.assertTrue(self.home.act('gpt', 'sit', self.v('sofa_1'), seat='sofa_1', slot='2')['ok'])
        self.assertFalse(self.home.act('codex', 'sit', self.v('sofa_1'), seat='sofa_1', slot='2')['ok'])
        self.home.close()
        again = self.open()
        gpt = self.member('gpt', again)
        self.assertEqual((gpt['posture'], gpt['seat_object'], gpt['seat_slot'], gpt['pos']), ('sit', 'sofa_1', '2', [0, 7, -12]))
        self.assertEqual(self.obj('sofa_1', again)['state']['seats'], {'2': 'gpt'})
        self.assertTrue(again.act('gpt', 'stand', self.v('sofa_1', h=again))['ok'])
        self.assertEqual(self.obj('sofa_1', again)['state']['seats'], {})
        self.assertEqual(self.member('gpt', again)['posture'], 'stand')

    def test_who_saw_and_heard_is_fixed_when_it_happens(self):
        h = home.Home(self.folder / 'far.sqlite')
        self.addCleanup(h.close)
        with h._write():  # spread the members out: 0, exactly 8 m, 10 m and 13 m from the lamp
            lamp = h._object('lamp_1')['pos']
            for name, dx in (('claude', 0), ('codex', 128), ('gpt', 160), ('deepseek', 208)):
                h.db.execute('UPDATE members SET x=?, y=?, z=? WHERE member=?', (lamp[0] + dx, lamp[1], lamp[2], name))
        version = next(o for o in h.state()['objects'] if o['id'] == 'lamp_1')['version']
        self.assertTrue(h.act('codex', 'toggle', {'lamp_1': version}, object='lamp_1')['ok'])
        e = h.events()[-1]
        self.assertEqual(sorted(e['present']), sorted(home.MEMBERS))
        self.assertEqual(sorted(e['saw']), ['claude', 'codex', 'gpt'])   # within 12 m (edge included)
        self.assertEqual(sorted(e['heard']), ['claude', 'codex'])        # within 8 m, the edge included
        self.assertEqual(e['present']['deepseek']['pos'], [lamp[0] + 208, lamp[1], lamp[2]])
        # picking something up makes no sound in the first version: only the one doing it hears it
        cup = next(o for o in h.state()['objects'] if o['id'] == 'cup_1')
        h.act('deepseek', 'pick', {'cup_1': cup['version']}, object='cup_1', hand='left')
        self.assertEqual(h.events()[-1]['heard'], ['deepseek'])
        with h._write():  # everyone walks off; what was recorded does not move with them
            h.db.execute('UPDATE members SET x = x + 1000')
        self.assertEqual(sorted(h.events()[0]['saw']), ['claude', 'codex', 'gpt'])

    def test_events_are_only_appended(self):
        self.home.act('claude', 'pick', self.v('cup_1'), object='cup_1', hand='left')
        first = self.home.events()
        self.home.act('claude', 'pick', {}, object='teapot_1', hand='right')
        self.assertEqual(self.home.events()[:len(first)], first)

    def test_placing_does_not_change_the_table_or_its_version(self):
        table = self.obj('table_1')
        self.assertTrue(self.home.act('claude', 'pick', self.v('cup_1'), object='cup_1', hand='left')['ok'])
        self.assertTrue(self.home.act('claude', 'place', self.v('cup_1', 'table_1'),
                                      object='cup_1', pos=[-2, 6, 0], on='table_1')['ok'])
        self.assertEqual(self.obj('table_1'), table)
        event = self.home.events()[-1]
        self.assertEqual(event['before']['table_1'], event['after']['table_1'])

    def test_place_rejects_fractional_coordinates_and_invalid_rotations(self):
        self.assertTrue(self.home.act('claude', 'pick', self.v('cup_1'), object='cup_1', hand='left')['ok'])
        before = self.home.state()
        for pos, rot in [([1.5, 0, 0], None), ([False, 0, 0], None), ('000', None),
                         ([0, 0, 0], 1.5), ([0, 0, 0], 4), ([0, 0, 0], True)]:
            with self.subTest(pos=pos, rot=rot):
                self.assertFalse(self.home.act('claude', 'place', self.v('cup_1'), object='cup_1', pos=pos, rot=rot)['ok'])
                self.assertEqual(self.home.state(), before)
                event = self.home.events()[-1]
                self.assertEqual(event['before'], event['after'])

    def test_state_is_one_snapshot_across_connections(self):
        other = self.open()
        original = self.home._object

        def read(oid):
            result = original(oid)
            if oid == 'sofa_1':
                self.assertTrue(other.act('gpt', 'sit', {'sofa_1': result['version']}, seat='sofa_1', slot='2')['ok'])
            return result

        with patch.object(self.home, '_object', read):
            state = self.home.state()
        sofa = next(o for o in state['objects'] if o['id'] == 'sofa_1')
        gpt = next(m for m in state['members'] if m['member'] == 'gpt')
        self.assertEqual(sofa['state']['seats'], {})
        self.assertEqual(gpt['posture'], 'stand')
        self.assertEqual(self.member('gpt')['posture'], 'sit')

    def test_busy_begin_releases_the_thread_lock(self):
        other = self.open()
        self.home.db.execute('PRAGMA busy_timeout=0')
        with other._write():
            with self.assertRaises(sqlite3.OperationalError):
                self.home.act('claude', 'say', message=1)
        acquired = self.home.lock.acquire(blocking=False)
        self.assertTrue(acquired)
        if acquired:
            self.home.lock.release()
        self.assertTrue(self.home.act('claude', 'say', message=1)['ok'])

    def test_event_insert_failure_rolls_back_the_whole_action(self):
        before = self.home.state()
        self.home.db.execute("CREATE TEMP TRIGGER fail_event BEFORE INSERT ON events BEGIN SELECT RAISE(ABORT, 'test'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.home.act('gpt', 'sit', self.v('sofa_1'), seat='sofa_1', slot='2')
        self.assertEqual(self.home.state(), before)
        self.assertEqual(self.home.events(), [])

    def test_sight_and_sound_use_3d_inclusive_boundaries(self):
        with self.home._write():
            for name, pos in [('claude', (0, 0, 0)), ('codex', (0, 128, 0)),
                              ('gpt', (192, 0, 0)), ('deepseek', (192, 0, 1))]:
                self.home.db.execute('UPDATE members SET x=?, y=?, z=? WHERE member=?', (*pos, name))
        self.assertTrue(self.home.act('claude', 'say', message=123)['ok'])
        event = self.home.events()[-1]
        self.assertEqual(event['saw'], ['claude', 'codex', 'gpt'])
        self.assertEqual(event['heard'], ['claude', 'codex'])
        self.assertEqual(event['message'], 123)

    def test_kept_apart_from_the_nets(self):
        # only its own file in the folder it is given; the module does not reach for either net or for memory
        names = {p.name for p in self.folder.iterdir()}
        self.assertTrue(names <= {'home.sqlite', 'home.sqlite-wal', 'home.sqlite-shm'}, names)
        source = pathlib.Path(home.__file__).read_text(encoding='utf-8')
        self.assertNotIn('from .', source)
        self.assertNotIn('import memorynet', source)
        db = sqlite3.connect(str(self.path))
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        db.close()
        self.assertEqual(tables - {'sqlite_sequence'}, {'objects', 'members', 'events'})


class WebHomeTests(unittest.TestCase):
    def test_home_http_is_authenticated_read_only_and_lazy(self):
        from memorynet import web
        with tempfile.TemporaryDirectory() as folder, patch.object(web, 'data_dir', lambda: pathlib.Path(folder)):
            app = web.WebApp.__new__(web.WebApp)
            app._home, app.home_lock, app.token = None, threading.Lock(), 'home-test-token'
            app.serve()
            try:
                (pathlib.Path(folder) / 'window-port.txt').unlink()
                def request(method, token=True, host='127.0.0.1'):
                    conn = http.client.HTTPConnection('127.0.0.1', app.server.server_port, timeout=5)
                    try:
                        headers = {'Host': host}
                        if token:
                            headers['X-Leswi-Token'] = app.token
                        conn.request(method, '/api/home', headers=headers)
                        response = conn.getresponse()
                        return response.status, json.loads(response.read())
                    finally:
                        conn.close()
                self.assertEqual(request('GET', token=False)[0], 403)
                self.assertEqual(request('GET', host='evil.example')[0], 403)
                self.assertIsNone(app._home)
                self.assertEqual(list(pathlib.Path(folder).iterdir()), [])
                status, state = request('GET')
                self.assertEqual(status, 200)
                self.assertEqual(len(state['objects']), 5)
                self.assertEqual(len(state['members']), 4)
                self.assertEqual(request('POST')[0], 404)
                self.assertEqual(app._home.state(), state)
                self.assertEqual(app._home.events(), [])
            finally:
                app.server.shutdown()
                app.server.server_close()
                if app._home is not None:
                    app._home.close()

    def test_page_reads_the_yard_from_the_data_folder(self):
        from memorynet import web
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        app = web.WebApp.__new__(web.WebApp)  # only the yard part; no chat, no window
        app._home, app.home_lock = None, threading.Lock()
        original = web.data_dir
        web.data_dir = lambda: pathlib.Path(folder.name)
        self.addCleanup(setattr, web, 'data_dir', original)
        state = app.home()
        self.addCleanup(app._home.close)
        self.assertEqual({o['id'] for o in state['objects']}, {s[0] for s in home.SEED})
        self.assertTrue((pathlib.Path(folder.name) / 'home.sqlite').exists())
        json.dumps(state, ensure_ascii=False)  # what /api/home sends
        opened = app._home
        app.home()
        self.assertIs(app._home, opened)  # opened once, not per request


if __name__ == '__main__':
    unittest.main()
