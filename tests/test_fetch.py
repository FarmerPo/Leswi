"""A member looking further in the record herself: chapters, the words, and her own notes. "展开" (a card by number)
went with the card net on 2026-10-31 and is refused out loud."""
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import chapters, fetch
from memorynet.groupchat import GroupChat
from test_caretaker import FakeModels


class ParseTests(unittest.TestCase):
    def test_answers_are_not_requests(self):
        self.assertIsNone(fetch.parse('存档先备份。'))

    def test_chinese_and_english_keys_numbers_in_any_form(self):
        request, problems = fetch.parse('<取记忆>{"章节":["第12章"], "search":"存档 备份", "原话":["#3"]}</取记忆>')
        self.assertEqual(request, {'chapters': [12], 'search': ['存档 备份'], 'originals': [3], 'skills': []})
        self.assertEqual(problems, [])

    def test_broken_requests_are_reported_and_the_old_expand_is_named(self):
        request, problems = fetch.parse('<取记忆>不是JSON</取记忆><取记忆>{"随便":1, "展开":[12]}</取记忆>')
        self.assertEqual(request, {'search': [], 'originals': [], 'skills': []})
        self.assertEqual(len(problems), 3)
        self.assertIn('"展开"已经没有了', ''.join(problems))

    def test_a_request_left_unclosed_at_the_end_still_counts(self):
        # Found 2026-11-25: Codex sent <取附件>{…} with no closing tag three times; each was shown as her answer.
        from memorynet.attachments import FILE_TAKE, take_request
        from memorynet.rounds import FETCH_BLOCKS
        request, problems = fetch.parse('<取记忆>{"搜索":["存档"]}\n')
        self.assertEqual((request['search'], problems), (['存档'], []))
        self.assertEqual(FILE_TAKE.findall('<取附件>{"文件":"附件6486-1","起点":12000}'),
                         ['{"文件":"附件6486-1","起点":12000}'])
        self.assertIsNotNone(take_request('<取图>{"图":["图12-1"]}'))
        self.assertEqual(FETCH_BLOCKS.sub('', '报告写完了。\n<取附件>{"文件":"附件1-1"}').strip(), '报告写完了。')
        # closed ones still stop at their own closing tag
        self.assertEqual(FILE_TAKE.findall('<取附件>{"文件":"附件1-1"}</取附件>\n<取附件>{"文件":"附件2-1"}</取附件>'),
                         ['{"文件":"附件1-1"}', '{"文件":"附件2-1"}'])
        # prose naming the tag, or one shown in backticks, is not a request
        self.assertIsNone(fetch.parse('想翻记录就写 <取记忆>'))
        self.assertIsNone(fetch.parse('写法是 `<取记忆>{"搜索":["存档"]}`'))
        self.assertEqual(FILE_TAKE.findall('用 <取附件> 取回原件就行。'), [])


class Scripted:
    """A member that answers from a script and remembers every prompt it was given."""
    label = 'Claude'

    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    def send(self, prompt, cancelled=None):
        self.prompts.append(prompt)
        return self.replies.pop(0)

    def status(self):
        return True, '可用'


class FetchLoopTests(unittest.TestCase):
    def make(self, member, rounds=2):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.events = []
        chat = GroupChat(pathlib.Path(t.name) / 'c', members={'claude': member}, models=FakeModels(), fetch_rounds=rounds,
                         on_event=lambda k, d: self.events.append((k, d)), autosave_seconds=3600, lit_score=0.35).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        self.src = chat.net.record('user', '存档前一定要先备份，上次丢了三天进度')
        chapters.add_note(chat.net, 'claude', '那次没先备份', '我改存档前没备份，丢了用户三天进度', self.src)
        chapters.index_originals(chat.net)
        return chat

    def test_a_member_searches_and_reads_then_answers_with_what_it_really_got(self):
        member = Scripted('<取记忆>{"搜索":["备份"], "原话":[1]}</取记忆>', '查到了：存档前先备份。')
        chat = self.make(member)
        result = chat.send('存档怎么处理？')['claude']
        self.assertEqual(result['text'], '查到了：存档前先备份。')
        second = member.prompts[1]
        self.assertIn('[翻到的 · 第 1 次]', second)
        self.assertIn('原话 #1（用户）', second)  # the words themselves, with where they are
        self.assertIn('我记下的 · 那次没先备份', second)  # and her own note
        self.assertIn('本轮还可以再取 1 次记忆', second)
        self.assertIn(('fetch', 'claude'), [(k, d.get('member')) for k, d in self.events])
        self.assertNotIn('<取记忆>', chat.net.care_original_text(result['id']))
        self.assertIn(('claude', 'read'), {(r['actor'], r['action']) for r in chat.net.access_log(50)})

    def test_a_chapter_found_by_search_says_its_days(self):
        """User 2026-11-03: the searched chapter line carries its days too, like the board (chapters.days)."""
        member = Scripted('<取记忆>{"搜索":["备份"]}</取记忆>', '好。')
        chat = self.make(member)
        with patch.object(chapters, 'search_hits', return_value={7: 1}), patch.object(chapters, 'title', return_value='存档'), \
                patch.object(chapters, 'days', return_value='（10/31）'):
            chat.send('存档怎么处理？')
        self.assertIn('第 7 章（10/31）：存档（可以打开）', member.prompts[1])

    def test_the_users_limits_apply_and_every_limit_hit_is_counted(self):
        member = Scripted('<取记忆>{"搜索":["存档", "备份"]}</取记忆>', '<取记忆>{"搜索":["存档"]}</取记忆>')
        chat = self.make(member, rounds=None)
        for key, value in (('fetch_rounds', 1), ('fetch_search', 1)):
            chat.net.set_setting(key, value)
        result = chat.send('存档怎么处理？')['claude']
        self.assertIn('每次最多搜索 1 次', member.prompts[0])
        second = member.prompts[1]
        self.assertIn('超出每次搜索上限，未搜索：备份', second)
        self.assertIn('本轮不能再取记忆了', second)
        self.assertIn('取记忆次数用完', result['error'])  # asked again with no rounds left: also a limit hit
        hits = chat.net.db.execute('SELECT limit_hits FROM round_stats').fetchone()[0]
        self.assertEqual(hits, 2)
        self.assertEqual(chat.stats_summary()[0]['limit_rate'], 1.0)

    def test_the_original_quota_is_enforced_and_stated(self):
        ids = list(range(1, 8))
        member = Scripted('<取记忆>{"原话":%s}</取记忆>' % ids, '好的，按已读的回答。')
        chat = self.make(member)
        chat.net.set_setting('fetch_originals', 4)  # the user's setting; the default was widened 2026-10-31
        for i in range(6):
            chat.net.record('user', f'补充原话 {i}')
        chat.send('看看原话')
        second = member.prompts[1]
        for i in range(1, 5):
            self.assertIn(f'原话 #{i}（', second)  # the first four are read …
        self.assertNotIn('原话 #5（', second)
        self.assertIn('本轮原话额度已用完，未读取：#5 #6 #7', second)  # … and the rest refused out loud

    def test_running_out_of_fetches_without_answering_is_a_failure_not_a_reply(self):
        ask = '<取记忆>{"搜索":["存档"]}</取记忆>'
        member = Scripted(ask, ask, ask)
        chat = self.make(member)
        result = chat.send('存档？')['claude']
        self.assertIn('取记忆次数用完', result['error'])
        self.assertIn('本轮不能再取记忆了', member.prompts[2])
        self.assertEqual(chat.net.db.execute("SELECT count(*) FROM originals WHERE speaker='ai'").fetchone()[0], 0)

    def test_the_old_expand_and_missing_words_are_said_out_loud(self):
        member = Scripted('<取记忆>{"展开":[2], "原话":[999]}</取记忆>', '好。')
        chat = self.make(member)
        chat.send('看看')
        self.assertIn('"展开"已经没有了', member.prompts[1])
        self.assertIn('原话 #999：不存在。', member.prompts[1])

    def test_the_prompt_offers_fetching_only_as_the_engine_supports_it(self):
        member = Scripted('好。')
        chat = self.make(member)
        chat.send('你好')
        self.assertIn('<取记忆>', member.prompts[0])
        self.assertNotIn('"展开"', member.prompts[0])


if __name__ == '__main__':
    unittest.main()
