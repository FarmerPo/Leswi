"""The motions said in words (yardmotions.py; user 2026-11-09: no names in the instructions, so she has to be able to
ask, and a wrong name must come back with a few candidates, never with the whole list and never with one picked for her)."""
import json
import pathlib
import tempfile
import unittest

from memorynet import homecall, yardmotions

ROOT = pathlib.Path(__file__).resolve().parent.parent
LIBRARY = ROOT / 'memorynet' / 'webui' / 'yard' / 'motions_lib.js'


class TableTests(unittest.TestCase):
    def test_the_table_is_the_yard_library_except_what_she_does_underneath(self):
        self.assertEqual(yardmotions.names(), homecall.actions(LIBRARY))
        self.assertGreater(len(yardmotions.names()), 10)
        text = LIBRARY.read_text(encoding='utf-8')
        for underneath in ('待机', '蹲着', '女走', '女走B', '普通走', '旧版走路', '原样走'):
            self.assertIn(underneath, text)  # the library still has them
            self.assertNotIn(underneath, yardmotions.names())  # but they are not actions she picks

    def test_every_entry_has_one_line_one_category_and_its_other_names(self):
        for name in yardmotions.names():
            entry = yardmotions.MOTIONS[name]
            with self.subTest(name=name):
                self.assertTrue(entry['about'].endswith('。'))
                self.assertNotIn('\n', entry['about'])
                self.assertIn(entry['kind'], yardmotions.KINDS)
                self.assertIsInstance(entry['also'], tuple)
                self.assertNotIn(name, entry['also'])
                self.assertTrue(all(alias.strip() for alias in entry['also']))
                self.assertEqual((yardmotions.about(name), yardmotions.kind(name)), (entry['about'], entry['kind']))

    def test_no_name_is_twice_and_no_other_name_is_another_action(self):
        aliases = [(alias, name) for name in yardmotions.names() for alias in yardmotions.MOTIONS[name]['also']]
        self.assertEqual(len({alias for alias, _ in aliases}), len(aliases), 'one alias, one action')
        for alias, owner in aliases:
            self.assertNotIn(alias, yardmotions.names(), f'{alias} ({owner}) is another action\'s name')
        self.assertEqual(yardmotions.about('没有这个动作'), '')  # an unknown name is never made up
        self.assertEqual(yardmotions.kind('飞走'), '')


class FindTests(unittest.TestCase):
    def test_a_name_comes_back_first(self):
        self.assertEqual(yardmotions.find('挥手')[0]['name'], '挥手')
        for name in ('坐下', '坐垫正坐', '害羞', '拥抱', '插花'):
            self.assertEqual(yardmotions.find(name)[0]['name'], name)

    def test_a_name_it_goes_by_finds_it(self):
        self.assertEqual(yardmotions.find('鼓掌')[0]['name'], '拍手')
        self.assertEqual(yardmotions.find('不好意思')[0]['name'], '害羞')
        self.assertEqual(yardmotions.find('脸红')[0]['name'], '害羞')
        self.assertEqual(yardmotions.find('搂腰转')[0]['name'], '抱腰转')
        self.assertEqual(yardmotions.find('正坐')[0]['name'], '坐垫正坐')

    def test_what_she_wants_to_do_finds_the_ones_that_look_like_it(self):
        sitting = [item['name'] for item in yardmotions.find('坐')]
        self.assertEqual(sitting[:4], ['坐下', '坐垫正坐', '坐沙发', '坐着看书'])
        greeting = [item['name'] for item in yardmotions.find('跟人打招呼')]
        self.assertIn('打招呼', greeting)
        self.assertIn('挥手', greeting)
        self.assertIn('拥抱', [item['name'] for item in yardmotions.find('抱一下')])

    def test_a_category_lists_its_own(self):
        kinds = [item['name'] for item in yardmotions.find('休息')]
        self.assertTrue({'坐下', '躺下', '坐沙发'} <= set(kinds))
        self.assertTrue(all(item['kind'] == '休息' for item in yardmotions.find('休息')))
        self.assertLessEqual(len(yardmotions.find('亲近')), yardmotions.MOST)

    def test_never_more_than_five_and_never_something_else_entirely(self):
        for query in ('抱', '看', '手', '心情', '跟她抱一下'):
            with self.subTest(query=query):
                self.assertLessEqual(len(yardmotions.find(query)), 5)
        self.assertEqual(yardmotions.find('飞走'), [])  # no stray look-alike for a word that names nothing
        self.assertEqual(yardmotions.find('跑起来'), [])
        self.assertEqual(yardmotions.find(''), [])

    def test_only_the_ones_she_can_do_come_back(self):
        only = ['挥手', '点头']
        self.assertEqual([item['name'] for item in yardmotions.find('挥手', only=only)], ['挥手'])
        self.assertEqual(yardmotions.find('坐', only=only), [])
        self.assertEqual(yardmotions.suggest('坐一下', only=only), [])
        self.assertEqual(yardmotions.suggest('挥挥', only=only), ['挥手'])


class WrongNameTests(unittest.TestCase):
    def test_a_near_miss_comes_back_with_a_few_candidates(self):
        self.assertEqual(yardmotions.suggest('挥挥'), ['挥手'])
        for wrong, wanted in (('做下', '坐下'), ('摇摇头', '摇头'), ('亲亲', '亲吻'), ('坐一下', '坐下')):
            picked = yardmotions.suggest(wrong)
            with self.subTest(wrong=wrong):
                self.assertTrue(1 <= len(picked) <= 5)
                self.assertIn(wanted, picked)
        self.assertEqual(yardmotions.suggest('飞走'), [])  # nothing near it: no guessing at all
        self.assertEqual(yardmotions.suggest(''), [])

    def test_the_refusal_offers_candidates_but_never_the_whole_list(self):
        near = yardmotions.refusal('做下')
        self.assertIn('没有这个动作', near)
        self.assertIn('坐下', near)
        self.assertLessEqual(sum(name in near for name in yardmotions.names()), 5)
        self.assertLess(len(near), 200)
        far = yardmotions.refusal('飞走')
        self.assertIn('没有这个动作', far)
        self.assertIn('home_find', far)  # told how to ask instead
        for name in yardmotions.names():
            self.assertNotIn(name, far)  # nothing to pick from, and nothing picked for her

    def test_the_answer_lists_names_one_line_each_and_says_how_to_ask_again(self):
        answer = yardmotions.answer('坐', yardmotions.find('坐'))
        self.assertIn('最多回 5 个', answer)
        lines = answer.splitlines()
        self.assertTrue(all(name in answer for name in ('坐下', '坐沙发')))
        self.assertTrue(any(line.startswith('- 坐下：') and '（休息）' in line for line in lines))
        self.assertLessEqual(len([line for line in lines if line.startswith('- ')]), 5)
        nothing = yardmotions.answer('飞上天', [])
        self.assertIn('没找到', nothing)
        for kind in yardmotions.KINDS:
            self.assertIn(kind, nothing)


class MissLogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-motion-miss-')
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name)

    def test_each_wrong_name_is_one_line(self):
        yardmotions.record_miss(self.folder, '飞走', 'claude')
        yardmotions.record_miss(self.folder, '挥挥', 'gpt')
        lines = [json.loads(line) for line in
                 (self.folder / 'yard_motion_misses.jsonl').read_text(encoding='utf-8').splitlines()]
        self.assertEqual([line['name'] for line in lines], ['飞走', '挥挥'])
        self.assertEqual([line['member'] for line in lines], ['claude', 'gpt'])
        self.assertTrue(all('at' in line for line in lines))

    def test_an_empty_name_or_no_folder_is_left_alone_and_a_bad_folder_never_raises(self):
        yardmotions.record_miss(self.folder, ' ' * 3, 'claude')
        yardmotions.record_miss(None, '飞走', 'claude')
        self.assertEqual(list(self.folder.iterdir()), [])
        blocker = self.folder / 'file-not-a-folder'
        blocker.write_text('x', encoding='utf-8')
        yardmotions.record_miss(blocker, '飞走', 'claude')  # a log line is never worth losing her answer


if __name__ == '__main__':
    unittest.main()
