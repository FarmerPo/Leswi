import datetime as dt
import json
import pathlib
import tempfile
import unittest

from memorynet import companion_user_profile as profile, own


class CompanionUserProfileTests(unittest.TestCase):
    def setUp(self):
        store = own.Store(pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())) / 'profile.db')
        self.db = self.enterContext(store).db

    def test_merge_matches_the_upstream_javascript(self):
        cases = json.loads(pathlib.Path(__file__).with_name('fixtures').joinpath('companion_profile_upstream.json').read_text(encoding='utf-8'))
        for case in cases:
            with self.subTest(case=case['patch']):
                profile.merge(self.db, 'fish', case['patch'], by_user=case['by'] == 'user')
                fields = profile.public(self.db, 'fish')
                self.assertEqual({item['key']: item['value'] for item in fields if item['value']}, case['fields'])
                self.assertCountEqual([item['key'] for item in fields if item['locked']], case['locked'])

    def test_birthday_window_tracks_corrections_and_respects_leap_days(self):
        profile.merge(self.db, 'fish', {'birthday': '1月10日'}, by_user=True)
        self.assertIsNone(profile.register_birthday(self.db, 'fish', dt.date(2026, 11, 30)))
        self.assertEqual(self.db.execute('SELECT count(*) FROM companion_birthdays').fetchone()[0], 0)
        self.assertEqual(profile.register_birthday(self.db, 'fish', dt.date(2026, 12, 1)), dt.date(2027, 1, 10))
        profile.merge(self.db, 'fish', {'birthday': '1月12日'}, by_user=True)
        self.assertEqual(profile.register_birthday(self.db, 'fish', dt.date(2026, 12, 3)), dt.date(2027, 1, 12))
        self.assertEqual(list(map(tuple, self.db.execute('SELECT year,day,sent FROM companion_birthdays'))),
                         [(2027, '2027-01-12', 0)])
        profile.merge(self.db, 'fish', {'birthday': ''}, by_user=True)
        self.assertIsNone(profile.register_birthday(self.db, 'fish', dt.date(2027, 1, 12)))
        profile.merge(self.db, 'fish', {'birthday': '2/29'}, by_user=True)
        self.assertIsNone(profile.register_birthday(self.db, 'fish', dt.date(2027, 2, 28)))
        self.assertEqual(profile.register_birthday(self.db, 'fish', dt.date(2028, 2, 29)), dt.date(2028, 2, 29))
