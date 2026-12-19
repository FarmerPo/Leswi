import json
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest

from memorynet import chapters, portable, worklog, worklog_receipts
from memorynet.net import MemoryNet


class ToolReceiptsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='leswi-tool-receipts-')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.net = MemoryNet(self.root / 'space')
        self.addCleanup(self.net.close)
        chapters.ensure(self.net.db)
        self.journal = worklog.Journal(self.net, 'author', self.root, 1)

    def rows(self):
        return self.net.db.execute('SELECT * FROM work_steps WHERE chapter=? ORDER BY id',
                                   (self.journal.id,)).fetchall()

    def test_exact_text_is_shared_across_protocols_without_touching_gpt_cipher(self):
        content = ('中文🙂引用\"\\\n' * 60) + '末尾'
        events = (('new_api', {'role': 'tool', 'content': content}),
                  ('other_sdk', {'type': 'tool_response', 'output': {'text': content}}),
                  ('gpt-stream', {'type': 'response.output_item.done',
                                  'item': {'type': 'function_call_output', 'output': content}}))
        for source, event in events:
            self.journal.event(source, event)
        # A one-character difference must get its own content and restore separately.
        changed = {'type': 'tool_response', 'output': {'text': content + '!'}}
        self.journal.event('other_sdk', changed)
        cipher = 'unmodified-opaque-cipher' * 30
        reasoning = {'type': 'response.output_item.done',
                     'item': {'type': 'reasoning', 'encrypted_content': cipher}}
        self.journal.event('gpt-stream', reasoning)
        rows = self.rows()
        self.assertEqual(self.net.db.execute('SELECT count(*) FROM work_tool_text').fetchone()[0], 2)
        self.assertEqual(self.net.db.execute('SELECT count(*) FROM work_tool_refs').fetchone()[0], 4)
        for row, expected in zip(rows, [event for _, event in events] + [changed]):
            self.assertIn(worklog_receipts.PREVIEW, row['public'])
            self.assertEqual(worklog.step_value(self.net, row, False), json.dumps(expected, ensure_ascii=False))
        self.assertEqual(rows[-1]['private'], json.dumps(reasoning, ensure_ascii=False))
        self.assertEqual(worklog.step_value(self.net, rows[-1], True), rows[-1]['private'])
        self.assertNotIn(cipher, worklog.step_value(self.net, rows[-1], False))

    def test_private_references_and_old_bookmarks_survive_export_and_reopen(self):
        long = '旧内容' * worklog.PAGE_SIZE
        self.net.db.execute('INSERT INTO work_steps(chapter,created,kind,public) VALUES(?,?,?,?)',
                            (self.journal.id, worklog.now(), '工具结果', json.dumps({'output': long}, ensure_ascii=False)))
        first = worklog.open_chapter(self.net, 'author', f'工{self.journal.id}:0', str)
        cursor = re.findall(r'接着翻：(工[\d:]+)。', first)[-1]
        expected = worklog.open_chapter(self.net, 'author', cursor, str)
        secret = '只有作者能看到的工具退出原因' * 60
        self.journal.tool_result('get_result', secret, arguments={'id': 'a'})
        self.journal.tool_result('get_result', secret, arguments={'id': 'b'})
        last = self.rows()[-1]
        self.assertIn(worklog_receipts.PREVIEW, last['private'])
        self.assertNotIn(secret, worklog.step_value(self.net, last, False))
        self.assertIn(secret, worklog.step_value(self.net, last, True))
        files, _ = portable._space_files(self.net)
        folder = self.root / 'imported'
        portable._install_space(files, folder, self.net.protector)
        imported = MemoryNet(folder, read_only=True)
        self.addCleanup(imported.close)
        self.assertEqual(worklog.open_chapter(imported, 'author', cursor, str), expected)
        copied = imported.db.execute('SELECT * FROM work_steps WHERE id=?', (last['id'],)).fetchone()
        self.assertEqual(worklog.step_value(imported, copied, True), worklog.step_value(self.net, last, True))
        self.assertEqual(worklog.step_value(imported, copied, False), last['public'])
        other = MemoryNet(self.root / 'another-space')
        self.addCleanup(other.close)
        self.assertEqual(other.db.execute('SELECT count(*) FROM work_tool_text').fetchone()[0], 0)

    def test_reference_failure_rolls_back_the_step_and_new_content(self):
        self.net.db.execute('CREATE TEMP TRIGGER test_failure BEFORE INSERT ON worklog.work_tool_refs '
                            "BEGIN SELECT RAISE(ABORT, 'test receipt write failure'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'test receipt write failure'):
            self.journal.append('工具结果', {'output': '未提交' * 200})
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.net.db.execute('SELECT count(*) FROM work_tool_text').fetchone()[0], 0)
        self.net.db.execute('DROP TRIGGER temp.test_failure')
        self.journal.append('工具结果', {'output': '已保存' * 200})
        self.assertIn('已保存' * 200, worklog.step_value(self.net, self.rows()[0], True))
        with self.assertRaises(sqlite3.IntegrityError):
            self.net.db.execute('DELETE FROM work_tool_text')
