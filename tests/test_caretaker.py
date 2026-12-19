"""The caretaker in the new architecture (2026-10-31): it places chapters, has bookmarks written, gives the words their
vectors and files what a member wrote about herself. It writes no memory of its own; the card net is gone.
The tests of the old card caretaker are in tests/retired/test_caretaker_cards.py."""
import hashlib
import pathlib
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from memorynet import MemoryNet, build, chapters
from memorynet.caretaker import Caretaker
from memorynet.local_model import DIM
from memorynet.notes import hide_internals, split_notes, strip_leftover_tags
from memorynet.textindex import tokens
from memorynet.vendor import np


class FakeModels:
    """Deterministic stand-in: texts sharing words get similar vectors; chat answers are scripted."""
    def __init__(self):
        self.down = False
        self.answers = []  # (substring in prompt, json answer)
        self.calls = 0

    def embed(self, texts, query=False):
        if self.down:
            raise ConnectionError('model down')
        out = np.zeros((len(texts), DIM), dtype=np.float32)
        for i, t in enumerate(texts):
            for tok in tokens(t):
                out[i, int(hashlib.md5(tok.encode()).hexdigest(), 16) % DIM] += 1
        return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-9)

    def chat_json(self, prompt, max_tokens=200):
        if self.down:
            raise ConnectionError('model down')
        self.calls += 1
        for key, answer in self.answers:
            if key in prompt:
                return answer
        return {'种类': '无', '矛盾': False}

    def stop(self):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.net = MemoryNet(pathlib.Path(t.name) / 'c')
        self.net.new_turn()
        self.models = FakeModels()
        self.care = Caretaker(self.net, self.models, autosave_seconds=3600, lit_score=0.35)
        self.care.start()
        self.addCleanup(lambda: (self.care.stop(save=False), self.net.db.close()))

    def settle(self):
        self.assertTrue(self.care.wait_idle(30))


class NotesTests(unittest.TestCase):
    def test_only_what_she_writes_about_herself_is_an_item(self):
        reply = ('改好了。\n<记忆>[{"种类":"自己","标题":"这次查得太快","内容":"我没看完日志就下了结论"},'
                 '{"种类":"教训","标题":"大网别用 rowid IN","内容":"实测很慢"}]</记忆>')
        shown, items, problems = split_notes(reply)
        self.assertNotIn('<记忆>', shown)
        self.assertEqual([(i['kind'], i['title']) for i in items], [('self', '这次查得太快')])
        self.assertEqual(len(problems), 1)  # a card kind is reported, never kept

    def test_malformed_blocks_are_reported_not_guessed(self):
        _, items, problems = split_notes('好的<记忆>不是JSON</记忆><记忆>[{"种类":"随便","标题":"x"}]</记忆>')
        self.assertEqual(items, [])
        self.assertEqual(len(problems), 2)

    def test_retired_tags_are_never_shown(self):
        shown, _, _ = split_notes('好。<纸条>给醒来的自己</纸条><我是谁>我</我是谁>')
        self.assertEqual(shown, '好。')


class LeftoverTagTests(unittest.TestCase):
    """2026-11-03: a member's request to change files went unrecognised and "</要动手>" showed in the chat."""

    def test_dsml_calls_are_hidden_but_the_answer_and_code_examples_stay(self):
        from memorynet.notes import visible_part
        for bar in ('｜', '|'):
            block = (f'<{bar}DSML{bar}function_calls>\n<{bar}DSML{bar}invoke name="read_file">'
                     f'<{bar}DSML{bar}parameter name="path">x.py</{bar}DSML{bar}parameter>'
                     f'</{bar}DSML{bar}invoke>\n</{bar}DSML{bar}function_calls>')
            self.assertEqual(hide_internals('完成。' + block + '还有说明。'), '完成。还有说明。')
            for end in range(3, len(block) + 1):
                self.assertEqual(hide_internals(visible_part('完成。' + block[:end])), '完成。')
            example = '示例：`' + block.replace('\n', '') + '`'
            self.assertEqual(hide_internals(example), example)
            self.assertEqual(hide_internals(f'完成。<{bar}DSML{bar}invoke name="read'), '完成。')
        self.assertEqual(hide_internals('比较 a<b；DSML 是格式名称。'), '比较 a<b；DSML 是格式名称。')

    def test_a_spaced_tag_arriving_in_pieces_never_shows_while_written(self):
        # Review 67: "</ 要动手 " is longer than the few characters held back, and has no ">" yet to be cleaned.
        from memorynet.notes import visible_part
        whole = '你好</ 要动手 >'
        for end in range(len(whole) + 1):
            shown = hide_internals(visible_part(whole[:end]))
            self.assertNotIn('要动', shown, whole[:end])
            self.assertNotIn('<', shown, whole[:end])
        self.assertEqual(visible_part('if a < b 就交换'), 'if a < b 就交换')
        self.assertEqual(visible_part('比较 a <   b 的大小'), '比较 a <   b 的大小')  # a long "<" that names no tag

    def test_spaced_opening_tags_hide_every_prefix_of_the_payload(self):
        from memorynet.notes import visible_part
        for tag in ('< 要动手 >', '<\t记忆\t>', '< 路线图 >'):
            name = tag.strip('<> \t')
            whole = '你好' + tag + '{"做什么":"不能露出"}< / ' + name + ' >'
            for end in range(2, len(whole) + 1):
                self.assertEqual(hide_internals(visible_part(whole[:end])), '你好', whole[:end])
            self.assertEqual(hide_internals(whole + '完成'), '你好完成')
            example = '示例：`' + tag + '{}`'
            self.assertEqual(visible_part(example), example)

    def test_a_lone_closing_tag_is_cleaned_and_never_asks_to_change_files(self):
        for reply in ('我先看一下代码。\n</要动手>', '我先看一下代码。</ 要动手 >', '我先看一下代码。< /要动手>'):
            self.assertIsNone(build.take_request(reply)[1])  # not a request before the cleaning
            shown = hide_internals(build.take_request(reply)[0])
            self.assertEqual(shown, '我先看一下代码。')
            self.assertIsNone(build.take_request(shown)[1])  # nor after it

    def test_an_opening_tag_left_with_its_json_goes_with_it(self):
        self.assertEqual(hide_internals('我先看一下代码。\n<要动手>{"做什么":"改 notes.py"}'), '我先看一下代码。')
        self.assertEqual(hide_internals('改好了。<路线图>{"动作":"提交","条目":3}\n'), '改好了。')

    def test_a_whole_block_nothing_took_is_not_shown(self):
        self.assertEqual(hide_internals('好。<心情>{"心情":"开心"}</心情>'), '好。')

    def test_a_lone_tag_mid_sentence_goes_and_the_words_stay(self):
        self.assertEqual(hide_internals('我写了<要动手>这个标签'), '我写了这个标签')
        self.assertEqual(hide_internals('I wrote </记忆> here'), 'I wrote here')

    def test_a_removal_cannot_join_two_halves_into_a_new_tag(self):
        self.assertEqual(strip_leftover_tags('好<要</要动手>动手>'), '好')

    def test_tags_in_code_are_examples_and_stay(self):
        for text in ('写法：`</要动手>`', '写法：``<要动手>{"做什么":"x"}``',
                     '例子：\n```\n<要动手>{"做什么":"x"}</要动手>\n</记忆>\n```'):
            self.assertEqual(hide_internals(text), text)

    def test_ordinary_angle_brackets_stay(self):
        text = '比较 a<b 和 c>d，还有 <div> 和 <记忆网>'
        self.assertEqual(hide_internals(text), text)


class OwnNotesTests(Base):
    def test_her_own_notes_are_kept_as_she_wrote_them_and_nothing_else(self):
        user = self.net.record('user', '为什么这么慢')
        reply = self.net.record('ai', '查到了', member='claude')
        self.care.observe_reply('claude', reply, [
            {'kind': 'self', 'title': '这次查得太快', 'body': '我没看完日志就下了结论'},
            {'kind': 'lesson', 'title': '别用 rowid IN', 'body': '慢'}], user)
        self.care.observe_reply('claude', reply, [{'kind': 'self', 'title': '这次查得太快', 'body': '我没看完日志就下了结论'}], user)
        self.settle()
        rows = [tuple(r) for r in self.net.db.execute('SELECT member, title, body, source FROM self_notes')]
        self.assertEqual(rows, [('claude', '这次查得太快', '我没看完日志就下了结论', reply)])  # once, and only hers
        self.assertEqual(chapters.search_notes(self.net, 'claude', '日志'), ['我记下的 · 这次查得太快：我没看完日志就下了结论'])
        self.assertEqual(chapters.search_notes(self.net, 'codex', '日志'), [])  # hers alone

    def test_no_card_tables_are_left(self):
        tables = {r[0] for r in self.net.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertFalse(tables & set(chapters.CARD_TABLES))


class SlowQueryModels(FakeModels):
    """A pre-lighting query holding '慢' hangs until released: a member whose lane is stuck."""
    def __init__(self):
        super().__init__()
        self.release = threading.Event()

    def embed(self, texts, query=False):
        if query and any('慢' in t for t in texts):
            self.release.wait(30)
        return super().embed(texts, query)


class PrelightLaneTests(Base):
    """2026-11-03: two members starting at once queued on one lane and kept showing "没赶上，等待 500 毫秒"."""

    def setUp(self):
        super().setUp()
        self.models = SlowQueryModels()
        self.care.models = self.models
        self.addCleanup(self.models.release.set)  # runs before the caretaker is stopped

    def test_one_members_slow_prelighting_never_holds_up_another(self):
        slow = self.net.record('user', '慢的问题')
        quick = self.net.record('user', '快的问题')
        self.care.observe_user(slow, '慢的问题', member='claude')
        started = time.perf_counter()
        self.care.observe_user(quick, '快的问题', member='gpt')
        self.assertTrue(self.care.wait_prelit('gpt', 2))
        self.assertLess(time.perf_counter() - started, 2)
        self.assertIn(int(quick), self.care.turn_originals)
        self.assertFalse(self.care.wait_prelit('claude', 0.05))  # hers is still stuck, and only hers
        self.models.release.set()
        self.assertTrue(self.care.wait_prelit('claude', 5))
        self.assertIn(int(slow), self.care.turn_originals)
        names = {lane['thread'].name for lane in self.care.lanes.values() if lane['thread']}
        self.assertTrue({'memorynet-prelight-claude', 'memorynet-prelight-gpt'} <= names)

    def test_one_message_for_several_members_is_worked_out_once(self):
        # 2026-11-05: all four invited to one message each ran the same query on the one model and all missed the wait
        user = self.net.record('user', '慢的一起商量')
        queries = []
        embed = self.models.embed
        self.models.embed = lambda texts, query=False: (queries.append(texts) if query else None) or embed(texts, query)
        self.care.observe_user(user, '慢的一起商量', member='codex')
        for member in ('claude', 'gpt', 'deepseek'):
            self.care.prelight('慢的一起商量', user, member)
        self.assertFalse(self.care.wait_prelit('gpt', 0.05))
        self.models.release.set()
        for member in ('codex', 'claude', 'gpt', 'deepseek'):
            self.assertTrue(self.care.wait_prelit(member, 5))
        self.assertTrue(self.care.wait_idle(10))
        self.assertEqual(len(queries), 1)
        self.assertIn(int(user), self.care.turn_originals)
        later = self.net.record('user', '下一句')
        self.assertTrue(self.care.prelight('下一句', later, 'gpt').wait(5))  # a new message is worked out again
        self.assertEqual(len(queries), 2)

    def test_a_member_nothing_was_asked_for_is_not_waited_on(self):
        self.assertTrue(self.care.wait_prelit('deepseek', 0))

    def test_repeated_prelight_text_reuses_its_vector_but_searches_for_each_message(self):
        queries = []
        embed = self.models.embed
        self.models.embed = lambda texts, query=False: (queries.append(texts) if query else None) or embed(texts, query)
        for member in ('codex', 'gpt'):
            original = self.net.record('user', '验收同一份接口')
            done = self.care.prelight('验收同一份接口', original, member)
            self.assertTrue(done.wait(5))
            self.assertTrue(done.prelight_result['completed'])
            self.assertIn(original, self.care.turn_originals)
        self.assertEqual([q for q in queries if q != ['预热']], [['验收同一份接口']])

    def test_the_shared_lane_still_works_without_a_member(self):
        user = self.net.record('user', '存档又坏了')
        done = self.care.observe_user(user, '存档又坏了')
        self.assertTrue(self.care.wait_prelit(None, 5))
        self.assertTrue(done.is_set())
        trial = threading.Event()
        self.care.fast.put(('存档', trial, None))  # the old way in (groupchat, an isolated trial) still runs
        self.assertTrue(trial.wait(5))
        self.assertTrue(self.care.prelight('存档', None, 'codex').wait(5))  # pre-lighting alone, on her lane

    def test_stopping_ends_every_lane(self):
        for member in ('claude', 'gpt', None):
            self.care.prelight('问题', None, member).wait(5)
        threads = [lane['thread'] for lane in self.care.lanes.values() if lane['thread']]
        self.assertGreaterEqual(len(threads), 3)
        self.care.stop(save=False, timeout=5, stop_models=False)
        self.assertFalse(any(t.is_alive() for t in threads))


class FailureTests(Base):
    def test_model_down_never_blocks_the_fast_path(self):
        self.models.down = True
        user = self.net.record('user', '存档又坏了')
        done = self.care.observe_user(user, '存档又坏了')
        self.assertTrue(done.wait(5))  # pre-lighting gives up at once, it does not hang the round
        started = time.perf_counter()
        chapters.memory(self.net, 'gpt', '存档', lambda m: m)
        self.assertLess(time.perf_counter() - started, 0.5)
        self.settle()
        self.assertEqual(self.care.status['state'], 'running')


class SaveTests(unittest.TestCase):
    def test_saving_a_big_container_is_quick_because_it_is_already_on_disk(self):
        with tempfile.TemporaryDirectory() as t:
            net = MemoryNet(pathlib.Path(t) / 'c')
            net.new_turn()
            for i in range(2000):
                net.record('user', f'原话{i}')
            started = time.perf_counter()
            net.save()
            save_ms = (time.perf_counter() - started) * 1000
            net.db.close()
            reopened = MemoryNet(pathlib.Path(t) / 'c')
            self.assertEqual(reopened.db.execute('SELECT count(*) FROM originals').fetchone()[0], 2000)
            reopened.db.close()
        self.assertLess(save_ms, 2000)


if __name__ == '__main__':
    unittest.main()
