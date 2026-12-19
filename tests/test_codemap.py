"""The code map is read from the code itself: right lines, right descriptions, and only the places that match the task."""
import pathlib
import tempfile
import unittest

from memorynet import codemap


class CodeMapTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        root = pathlib.Path(self.folder.name)
        (root / 'homenet.py').write_text(
            '"""Her home: where she is and what happened."""\n'
            '\n'
            'class Home:\n'
            '    """The home net."""\n'
            '\n'
            '    def waking(self, member):\n'
            '        """What she is given when she wakes at home."""\n'
            '        return member\n'
            '\n'
            'def unrelated():\n'
            '    return 1\n', encoding='utf-8')
        (root / 'yard').mkdir()
        (root / 'yard' / 'yard_nav.js').write_text(
            '// Walking: paths around furniture.\n'
            '\n'
            '// Find a path from a to b around what blocks the way.\n'
            'export function findPath(a, b) { return [a, b]; }\n'
            'const nearestFree = (p) => p;\n', encoding='utf-8')
        (root / 'yard' / 'yard_nav.test.js').write_text('function testOnly() {}\n', encoding='utf-8')
        (root / 'retired').mkdir()
        (root / 'retired' / 'old.py').write_text('def gone():\n    pass\n', encoding='utf-8')
        self.root = root

    def tearDown(self):
        self.folder.cleanup()

    def test_lines_and_descriptions_come_from_the_code(self):
        found = codemap.scan(self.root)
        self.assertEqual(set(found), {'homenet.py', 'yard/yard_nav.js'})  # no tests, nothing retired
        head, entries = found['homenet.py']
        self.assertEqual(head, 'Her home: where she is and what happened.')
        by_name = {e.name: e for e in entries}
        self.assertEqual(by_name['Home.waking'].line, 6)
        self.assertEqual(by_name['Home.waking'].doc, 'What she is given when she wakes at home.')
        head, entries = found['yard/yard_nav.js']
        by_name = {e.name: e for e in entries}
        self.assertEqual(by_name['findPath'].line, 4)
        self.assertEqual(by_name['findPath'].doc, 'Find a path from a to b around what blocks the way.')
        self.assertIn('nearestFree', by_name)

    def test_a_change_in_the_code_is_in_the_next_map(self):
        (self.root / 'homenet.py').write_text('def waking():\n    """Changed."""\n', encoding='utf-8')
        entries = codemap.scan(self.root)['homenet.py'][1]
        self.assertEqual([(e.name, e.line, e.doc) for e in entries], [('waking', 1, 'Changed.')])

    def test_relevant_keeps_only_what_matches_and_stays_in_budget(self):
        text = codemap.relevant('waking at home', self.root)
        self.assertIn('Home.waking', text)
        self.assertNotIn('unrelated', text)
        self.assertNotIn('findPath', text)
        self.assertIn('findPath', codemap.relevant('path blocked', self.root))
        # the file's name alone brings nothing back: only places that match by themselves
        self.assertNotIn('unrelated', codemap.relevant('homenet', self.root))
        self.assertLessEqual(len(codemap.relevant('home waking path find nearest free', self.root, budget=60)), 60)
        self.assertEqual(codemap.relevant('', self.root), '')

    def test_the_real_code_maps_without_errors(self):
        found = codemap.scan()
        self.assertIn('codemap.py', found)
        self.assertTrue(codemap.overview())


if __name__ == '__main__':
    unittest.main()
