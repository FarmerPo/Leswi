import json
import pathlib
import tempfile
import unittest
from unittest import mock

from memorynet import chapters, worklog
from memorynet.net import MemoryNet
from tools import compress_worklog

# Every character a reader must not lose is unique in the chapter, so finding it proves it was read.
MARKS = ['甲乙丙丁戊', '子丑寅卯辰', '天地人', '日月星', '秘密', '东西', 'length', '4321', '"a": 1', '"a": 2']


def deepseek(content=None, reasoning=None, **more):
    chunk = {'id': 'msg1', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'deepseek-chat',
             'choices': [{'index': 0, 'delta': {'content': content, 'reasoning_content': reasoning},
                          'logprobs': None, 'finish_reason': None}]}
    chunk['choices'][0].update(more.pop('choice', {}))
    chunk.update(more)
    return chunk


def read_all(net, member, key):
    pages = []
    while key:
        page = worklog.open_chapter(net, member, key, str)
        pages.append(page)
        key = page.rsplit('接着翻：', 1)[1].rstrip('。') if '接着翻：' in page else None
    return '\n'.join(pages)


class CompressWorklogTests(unittest.TestCase):
    """起点/工作记录瘦身.md step 2: a work.db as 0.1.278 wrote it is compacted without changing what anyone reads."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-compress-test-')
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.old = MemoryNet(self.root / 'old')
        self.addCleanup(self.old.close)
        db = self.old.db
        self.chapter = db.execute("INSERT INTO work_chapters(member,project,turn,created) "
                                  "VALUES('deepseek','p',1,'t')").lastrowid
        self.steps = {}

        # As 0.1.278 stored them: public without nulls or private keys, private the raw event when different.
        def step(name, kind, value, raw=None, fragments=(), public=None):
            public = json.dumps(public or compress_worklog.released_public(value), ensure_ascii=False)
            raw = raw or json.dumps(value, ensure_ascii=False)
            self.steps[name] = db.execute(
                'INSERT INTO work_steps(chapter,created,kind,public,private) VALUES(?,?,?,?,?)',
                (self.chapter, '2026-12-01T00:00:00.000+00:00', kind, public, '' if public == raw else raw)).lastrowid
            for piece in fragments:
                piece_public = json.dumps(compress_worklog.released_public(piece), ensure_ascii=False)
                piece_raw = json.dumps(piece, ensure_ascii=False)
                db.execute('INSERT INTO work_fragments(step,created,public,private) VALUES(?,?,?,?)',
                           (self.steps[name], 't', piece_public, '' if piece_public == piece_raw else piece_raw))

        step('开始', '开始', {'请求': '查一下'})
        for i, text in enumerate('甲乙丙丁戊'):
            step(f'想{i}', 'deepseek-stream', deepseek(reasoning=text))
        for i, text in enumerate('子丑寅卯辰'):
            step(f'说{i}', 'deepseek-stream', deepseek(content=text))
        step('收尾', 'deepseek-stream', deepseek(content='', choice={'finish_reason': 'length'},
                                                  usage={'total_tokens': 4321}))
        # Two identical tool-argument pieces stay two steps.
        call = deepseek(choice={'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': '{'}}]}})
        step('参数1', 'deepseek-stream', call)
        step('参数2', 'deepseek-stream', call)
        # A run whose chunks differ in more than their text cannot be joined; the check keeps it as it was.
        step('换1', 'deepseek-stream', deepseek(content='东', system_fingerprint='fp1'))
        step('换2', 'deepseek-stream', deepseek(content='西', system_fingerprint='fp2'))
        claude = lambda text: {'type': 'stream_event', 'uuid': 'u', 'session_id': 's', 'parent_tool_use_id': None,
                               'event': {'type': 'content_block_delta', 'index': 0,
                                         'delta': {'type': 'text_delta', 'text': text}}}
        step('claude', 'claude', claude('天'), fragments=[claude('地'), claude('人')])
        # Claude's CLI line kept as it came: compact, so the public copy was longer (Codex 13:44).
        message = {'type': 'assistant', 'parent_tool_use_id': None, 'message': {
            'content': [{'type': 'text', 'text': 'x' * 300 + '日月星'}], 'stop_reason': None}}
        step('整条', 'claude', message, raw=json.dumps(message, ensure_ascii=False, separators=(',', ':')))
        step('工具1', '工具结果', {'工具': 'Read', '状态': '已返回', 'id': None, '详情': {'a': 1}})
        step('工具2', '工具结果', {'工具': 'Read', '状态': '已返回', 'id': None, '详情': {'a': 2}})
        # Journal.event shows others only that an error happened.
        step('报错', 'claude', {'type': 'user', 'is_error': True, 'detail': '秘密'},
             public={'type': 'user', 'is_error': True})
        step('结束', '结束', {'总结': '完成', '状态': '完成', '错误': ''})
        db.commit()
        (self.root / 'new').mkdir()
        self.result = compress_worklog.compress(self.root / 'old' / 'work.db', self.root / 'new' / 'work.db')
        self.new = MemoryNet(self.root / 'new')
        self.addCleanup(self.new.close)

    def test_every_reader_sees_the_same_text_in_fewer_rows(self):
        self.assertEqual(self.result['mismatch'], [])
        self.assertEqual(self.result['kept_as_was'], 2)  # 东, 西
        rows = self.new.db.execute('SELECT * FROM work_steps ORDER BY id').fetchall()
        # 开始, 甲…, 子…, the closing chunk, 2 tool pieces, 东, 西, claude, 整条, 2 tools, the error, 结束
        self.assertEqual(len(rows), 14)
        self.assertEqual(self.result['steps_in'], 22)
        start = f'工{self.chapter}:0'
        for who in ('deepseek', 'claude'):
            with self.subTest(who=who):
                text = read_all(self.new, who, start)
                for mark in ('"子丑寅卯辰"', '"天地人"', '日月星', '"finish_reason": "length"', '"total_tokens": 4321'):
                    self.assertIn(mark, text)
                self.assertEqual(text.count('"arguments": "{"'), 2)
                self.assertEqual('"甲乙丙丁戊"' in text, who == 'deepseek')
                self.assertEqual('秘密' in text, who == 'deepseek')
                self.assertEqual('"reasoning_content": "甲"' in read_all(self.old, who, start), who == 'deepseek')
        for row in rows:  # nothing is stored twice any more, except what was kept as it was
            if row['private'] and row['id'] not in (self.steps['报错'], self.steps['换1'], self.steps['换2']):
                self.assertNotEqual(worklog.public_payload(json.loads(row['private'])), json.loads(row['private']))

    def test_an_old_resume_point_inside_a_merged_run_skips_nothing(self):
        # Codex 13:08: a "接着翻：工C:X" saved before the compaction may point at a step that was merged away.
        for name in ('说0', '说2', '说3'):
            with self.subTest(name=name):
                text = read_all(self.new, 'claude', f'工{self.chapter}:{self.steps[name]}')
                self.assertIn('"子丑寅卯辰"', text)
                self.assertIn('"finish_reason": "length"', text)
        text = read_all(self.new, 'claude', f'工{self.chapter}:{self.steps["说4"]}')
        self.assertNotIn('子丑', text)  # the run's last id: continuing after it is exactly what followed

    def assert_old_links_skip_nothing(self, new, links):
        for who, key in sorted(links):
            with mock.patch.object(worklog, 'PAGE_SIZE', 8000):  # whole lines: no mark is cut by a page end
                before, after = read_all(self.old, who, key), read_all(new, who, key)
            for mark in MARKS:
                for part in ([mark] if mark.isascii() else mark):
                    if part in before:
                        self.assertIn(part, after, (who, key, part))

    def test_every_old_link_with_a_character_offset_skips_nothing(self):
        # Codex 13:44 / 16:31: 0.1.278 slices a joined line at an offset counted in one short line. Page the old file
        # (open_chapter reads exactly as 0.1.278 does) at many page sizes, keep every "接着翻：工C:X:o" it hands out, and
        # follow each in a file compressed for that page size. What the old file still had to show must all be there.
        links, kept = 0, 0
        for size in range(60, 900, 7):
            with self.subTest(size=size), mock.patch.object(worklog, 'PAGE_SIZE', size):
                found = set()
                for who in ('deepseek', 'claude'):
                    for start in (f'工{self.chapter}', f'工{self.chapter}:0'):
                        key = start
                        while key:
                            page = worklog.open_chapter(self.old, who, key, str)
                            key = page.rsplit('接着翻：', 1)[1].rstrip('。') if '接着翻：' in page else None
                            if key and key.count(':') == 2:
                                found.add((who, key))
                (self.root / f'new{size}').mkdir()
                result = compress_worklog.compress(self.root / 'old' / 'work.db', self.root / f'new{size}' / 'work.db')
                self.assertEqual(result['mismatch'], [])
                new = MemoryNet(self.root / f'new{size}')
                self.addCleanup(new.close)
                self.assert_old_links_skip_nothing(new, found)
                self.assertEqual(result['kept_for_old_links'], 0)  # split beforehand, nothing left to refuse
                # a piece left alone before a linked one is stored as a single step, so the check accepts it
                self.assertLessEqual(result['kept_as_was'], 2)  # at most 东, 西
                links, kept = links + len(found), kept + result['own_step_for_old_links']
        self.assertGreater(links, 500)
        self.assertGreater(kept, 100)  # pieces old links start in stay steps of their own

    def test_a_link_written_down_in_the_work_file_keeps_its_run(self):
        # No page of 8000 characters cuts this small chapter, but a link saved in another record still points into 子.
        line = compress_worklog.shown(self.old, self.chapter, 'deepseek')[self.steps['说0']]
        key = f'工{self.chapter}:{self.steps["想4"]}:{len(line) - 3}'
        other = self.old.db.execute("INSERT INTO work_chapters(member,project,turn,created) VALUES('codex','p',2,'t')").lastrowid
        self.old.db.execute("INSERT INTO work_steps(chapter,created,kind,public,private) VALUES(?,?,?,?,'')",
                            (other, 't', '工具结果', json.dumps({'详情': f'本步还有内容，接着翻：{key}。'}, ensure_ascii=False)))
        self.old.db.commit()
        (self.root / 'saved').mkdir()
        result = compress_worklog.compress(self.root / 'old' / 'work.db', self.root / 'saved' / 'work.db')
        self.assertEqual((result['mismatch'], result['own_step_for_old_links'], result['kept_for_old_links']), ([], 1, 0))
        new = MemoryNet(self.root / 'saved')
        self.addCleanup(new.close)
        self.assert_old_links_skip_nothing(new, {('deepseek', key), ('claude', key)})
        text = read_all(new, 'claude', f'工{self.chapter}:0')
        self.assertIn('"content": "子"', text)  # 子 stays its own step, the rest of the run is still joined
        self.assertIn('"丑寅卯辰"', text)
        self.assertEqual(self.result['own_step_for_old_links'], 0)  # without the saved link 子… was joined whole
        self.assertIn('"子丑寅卯辰"', read_all(self.new, 'claude', f'工{self.chapter}:0'))

    def test_lines_come_back_whole_even_with_blank_lines_inside(self):
        # 12-08: splitting pages at every newline lost blank lines, so old links were worked out from wrong lengths.
        self.old.db.execute('INSERT INTO work_steps(chapter,created,kind,public,private) VALUES(?,?,?,?,?)',
                            (self.chapter, 't', '说明', '第一段\n\n\n步骤 x（不是标题）\n\n末尾', ''))
        self.old.db.commit()
        rows = self.old.db.execute('SELECT id,created,kind,public,private,length(image) AS image_size FROM work_steps '
                                   'WHERE chapter=? ORDER BY id', (self.chapter,)).fetchall()
        for size in (50, 97, 8000):
            for who in ('deepseek', 'claude'):
                with self.subTest(size=size, who=who), mock.patch.object(worklog, 'PAGE_SIZE', size), \
                        mock.patch.object(compress_worklog, 'CHECK_PAGE', None):
                    expected = {r['id']: line for r in rows
                                if (line := worklog.step_line(self.old, r, who == 'deepseek', self.chapter))}
                    self.assertEqual(compress_worklog.shown(self.old, self.chapter, who), expected)

    def test_links_saved_only_in_chat_and_notes_keep_their_target_steps(self):
        lines = compress_worklog.shown(self.old, self.chapter, 'deepseek')
        def bookmark(after, target):
            return f'工{self.chapter}:{self.steps[after]}:{len(lines[self.steps[target]]) - 3}'

        chat = bookmark('想4', '说0')
        note = bookmark('说1', '说2')
        self.old.record('user', chat)
        self.old.originals.flush()
        chapters.ensure(self.old.db)
        self.old.db.execute('INSERT INTO self_notes(member,title,body,created) VALUES(?,?,?,?)',
                            ('deepseek', '旧翻页位置', note, 't'))
        self.old.db.commit()
        (self.root / 'external').mkdir()
        result = compress_worklog.compress(self.root / 'old' / 'work.db', self.root / 'external' / 'work.db')
        self.assertEqual((result['mismatch'], result['own_step_for_old_links']), ([], 2))
        new = MemoryNet(self.root / 'external')
        self.addCleanup(new.close)
        self.assert_old_links_skip_nothing(new, {(who, key) for who in ('deepseek', 'claude') for key in (chat, note)})

    def test_the_check_pages_like_a_reader_even_when_pages_cut_lines_short(self):
        # A page may end two characters into a line; the check still puts every line together again.
        for size in (97, 300, 900, 1300):
            with self.subTest(size=size), mock.patch.object(worklog, 'PAGE_SIZE', size), \
                    mock.patch.object(compress_worklog, 'CHECK_PAGE', None):
                result = compress_worklog.compress(self.root / 'old' / 'work.db', self.root / f'new{size}.db')
                self.assertEqual((result['mismatch'], result['kept_for_old_links']), ([], 0))

    def test_the_check_notices_a_lost_character_or_step(self):
        def lines(*values, kind='deepseek-stream'):
            return {i: f'步骤 {i}（t，{kind}）：{json.dumps(v, ensure_ascii=False)}' for i, v in enumerate(values, 1)}
        def check(old, new):  # the same lines for the author and for others
            return compress_worklog.check(sorted(old), sorted(new), (old, old), (new, new))
        typed = lines(*(deepseek(content=c) for c in '看代码'))
        joined = {3: typed[3].replace('"码"', '"看代码"').replace(', "reasoning_content": null', '')}
        self.assertEqual(check(typed, joined), [])
        self.assertEqual(check(typed, {3: joined[3].replace('看代码', '看码')}), [3])
        call = deepseek(choice={'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': '{'}}]}})
        self.assertEqual(check(lines(call, call), {2: lines(call, call)[2]}), [2])
        tools = lines({'a': 1}, {'a': 1}, kind='工具结果')
        self.assertEqual(check(tools, {2: tools[2]}), [2])
        closing = lines(deepseek(content='看'), deepseek(content='', choice={'finish_reason': 'stop'}))
        self.assertEqual(check(closing, {2: lines(deepseek(content='看'))[1].replace('步骤 1', '步骤 2')}), [2])
        # A line others could read from an old offset must keep every old character in order.
        self.assertEqual(check(lines({'a': 1, 'b': None}), lines({'a': 1, 'b': None})), [])
        compact = {1: '步骤 1（t，claude）：{"a":1}'}
        self.assertEqual(check(compact, {1: '步骤 1（t，claude）：{"a": 1}'}), [])
        self.assertEqual(check({1: '步骤 1（t，claude）：{"a": 1}'}, compact), [1])


if __name__ == '__main__':
    unittest.main()
