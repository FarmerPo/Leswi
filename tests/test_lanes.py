"""Side threads (附栏, user decision 2026-11-19): each original keeps the lane it was said in; a round runs from a user
message to that lane's next one, so a late reply in one lane is never counted into a round another lane opened. A
chapter belongs to the lane of its first round and only grows there. Older messages are all the main lane ('')."""
import json
import pathlib
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import chapters, lane_background
from memorynet.net import MemoryNet
from memorynet.vectors import VectorIndex
from test_caretaker import FakeModels
from test_chapters import label


class LaneBase(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.folder = pathlib.Path(t.name) / 'c'
        self.net = MemoryNet(self.folder)
        self.addCleanup(self.net.close)
        self.builder = chapters.Builder(self.net, FakeModels(), VectorIndex(self.net.db, self.net.lock, 'chapter_vectors'), label)

    def say(self, lane, text, member=''):
        return self.net.record('ai' if member else 'user', text, member=member, lane=lane)

    def ids(self, rows):
        return [r['id'] for r in rows]


class Lanes(LaneBase):
    def test_interleaved_lanes_keep_their_own_rounds(self):
        fight = self.say('', '这关怎么打')
        dungeon = self.say('b', '副本掉什么')
        late = self.say('', '先躲技能', member='claude')  # the main lane's reply, after the other lane's message
        drop = self.say('b', '掉一把剑', member='gpt')
        self.assertEqual(chapters.round_of(self.net, late), fight)
        self.assertEqual(chapters.round_of(self.net, drop), dungeon)
        self.assertEqual(self.ids(chapters.round_originals(self.net, fight)), [fight, late])
        self.assertEqual(self.ids(chapters.round_originals(self.net, dungeon)), [dungeon, drop])
        self.assertIn('先躲技能', chapters.round_text(self.net, fight, label))
        self.assertNotIn('掉一把剑', chapters.round_text(self.net, fight, label))

    def test_a_round_is_finished_by_its_own_lane(self):
        first = self.say('', '第一句')
        side = self.say('b', '附栏一句')
        self.say('', '慢慢回', member='claude')
        self.say('b', '附栏第二句')
        self.assertEqual(chapters.finished_rounds(self.net), [side])  # the main lane has not moved on yet
        self.say('', '第二句')
        self.assertEqual(chapters.finished_rounds(self.net), [first, side])

    def test_chapters_grow_only_in_their_lane(self):
        a1 = self.say('', '打怪 boss 技能')
        b1 = self.say('b', '副本 掉落 装备')
        a2 = self.say('', '打怪 boss 技能')
        b2 = self.say('b', '副本 掉落 装备')
        self.say('', '打怪 boss 技能')
        self.say('b', '副本 掉落 装备')
        self.builder.place_pending()
        main, side = chapters.chapter_of_round(self.net, a1), chapters.chapter_of_round(self.net, b1)
        self.assertNotEqual(main, side)
        self.assertEqual(chapters.chapter_of_round(self.net, a2), main)
        self.assertEqual(chapters.chapter_of_round(self.net, b2), side)
        with self.net.lock:
            row = self.net.db.execute('SELECT first_round, last_round FROM chapters WHERE id=?', (main,)).fetchone()
        self.assertEqual(self.ids(chapters.span_originals(self.net, row[0], row[1])), [a1, a2])

    def test_hidden_round_hides_only_its_lane(self):
        fight = self.say('', '这关怎么打')
        self.say('b', '副本掉什么')
        late = self.say('', '先躲技能', member='claude')
        drop = self.say('b', '掉一把剑', member='gpt')
        self.net.db.execute('INSERT INTO hidden_rounds(round) VALUES(?)', (fight,))
        rows = self.net.db.execute('SELECT id, speaker, member, session FROM originals ORDER BY id').fetchall()
        shown = self.ids(chapters.visible_rows(self.net, rows))
        self.assertNotIn(late, shown)
        self.assertIn(drop, shown)

    def test_lane_survives_recovery_and_old_containers_are_main(self):
        old = self.say('', '旧话')
        side = self.say('b', '附栏的话')
        self.net.db.execute('DELETE FROM originals WHERE id=?', (side,))  # as if the index was not saved yet
        self.assertEqual(self.net._recover_originals(), 1)
        self.assertEqual(chapters.lane_of(self.net, side), 'b')
        self.assertEqual(chapters.lane_of(self.net, old), '')
        segment = json.loads(self.net.originals.raw(0))
        self.assertNotIn('lane', segment[0])  # main-lane records keep their old shape


class WhatALaneRemembers(LaneBase):
    """Step 2: what a member wakes up to is her lane's (recent chat, recent chapters, what is lit and in use, the
    caretaker's skip list); search still crosses lanes and says where each hit was said."""

    def two_lanes(self):
        a1 = self.say('', '打怪 boss 技能')
        b1 = self.say('b', '副本 掉落 装备')
        self.say('', '先躲 boss 技能', member='claude')
        self.say('b', '副本掉一把剑', member='gpt')
        self.say('', '打怪 boss 技能')
        self.say('b', '副本 掉落 装备')
        self.builder.place_pending()
        main, side = chapters.chapter_of_round(self.net, a1), chapters.chapter_of_round(self.net, b1)
        with self.net.lock:
            self.net.db.execute("UPDATE chapters SET title='打 boss' WHERE id=?", (main,))
            self.net.db.execute("UPDATE chapters SET title='副本掉落' WHERE id=?", (side,))
        return main, side

    def test_recent_chat_is_the_lanes_own(self):
        from memorynet.groupchat import GroupChat
        from test_bookmark_writer import Writer
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        chat = GroupChat(pathlib.Path(t.name) / 'c', members={'claude': Writer('claude')}, models=FakeModels(), autosave_seconds=3600)
        self.addCleanup(chat.net.db.close)
        chat.net.record('user', '这关怎么打')
        chat.net.record('user', '副本掉什么', lane='b')
        chat.net.record('ai', '先躲技能', member='claude')
        main, side = '\n'.join(chat.history()[0]), '\n'.join(chat.history('b')[0])
        self.assertIn('这关怎么打', main)
        self.assertIn('先躲技能', main)
        self.assertNotIn('副本掉什么', main)
        self.assertIn('副本掉什么', side)
        self.assertNotIn('这关怎么打', side)
        self.assertNotIn('先躲技能', side)

    def test_the_caretaker_skips_only_the_lanes_recent_chat(self):
        fight = self.say('', '这关怎么打')
        dungeon = self.say('b', '副本掉什么')
        late = self.say('', '先躲技能', member='claude')
        self.assertEqual(self.net.care_recent_rounds(), [late, fight])
        self.assertEqual(self.net.care_recent_rounds('b'), [dungeon])  # the main lane's talk can come back as old there

    def test_recently_talked_about_is_the_lanes_own(self):
        main, side = self.two_lanes()
        text, _, _ = chapters.context(self.net, 'claude', '', label)
        self.assertIn('打 boss', text)
        self.assertNotIn('副本掉落', text)
        text, _, _ = chapters.context(self.net, 'claude', '', label, lane='b')
        self.assertIn('副本掉落', text)
        # the main lane's chapter comes only as the background it had when the side thread began: it had no bookmark then
        self.assertNotIn(lane_background.INTRO, text)
        self.assertNotIn('打 boss', text)
        self.assertEqual(chapters.recent_rounds(self.net, 5, 'b'),
                         [r[0] for r in self.net.db.execute("SELECT id FROM originals WHERE speaker='user' AND lane='b' ORDER BY id DESC")])

    def test_lighting_is_kept_per_lane(self):
        main, side = self.two_lanes()
        chapters.open_chapters(self.net, 'claude', [main], label, lane='b')  # opened from the side thread
        with self.net.lock:
            self.assertEqual([r['chapter'] for r in chapters.lit_chapters(self.net, 'b')], [main])
            self.assertEqual(chapters.lit_chapters(self.net, ''), [])  # the main lane did not use it
        chapters.light(self.net, [side])
        with self.net.lock:
            self.assertEqual([r['chapter'] for r in chapters.lit_chapters(self.net, '')], [side])
            self.assertEqual([r['chapter'] for r in chapters.lit_chapters(self.net, 'b')], [main])

    def test_search_crosses_lanes_and_says_where(self):
        self.say('', '主栏说过 存档')
        self.say('b', '附栏说过 存档')
        chapters.index_originals(self.net)
        found = '\n'.join(chapters.search_originals(self.net, '存档', label, 'claude', 5))
        self.assertIn('主栏说过', found)
        self.assertIn('附栏说过', found)
        side = next(line for line in found.splitlines() if '附栏说过' in line)
        main = next(line for line in found.splitlines() if '主栏说过' in line)
        self.assertIn('附栏「b」', side)
        self.assertNotIn('附栏「', main)


class AnswersStayInTheirLane(unittest.TestCase):
    """Step 3: a member's answer, her hidden draft and her look back after work go into the lane she answers;
    the look back only reviews what was said in that lane."""

    def make(self, answer):
        from memorynet.groupchat import GroupChat
        from test_bookmark_writer import Writer
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        chat = GroupChat(pathlib.Path(t.name) / 'c', members={'claude': Writer('claude', answer=answer)}, models=FakeModels(),
                         autosave_seconds=3600)
        self.addCleanup(chat.net.db.close)
        return chat

    def test_a_reply_goes_into_the_lane_it_answers(self):
        chat = self.make('无')
        chat.net.record('user', '主栏的话')
        side = chat.net.record('user', '附栏的话', lane='b')
        reply = chat._finish('claude', {'reply': '回附栏'}, side)
        self.assertEqual(chapters.lane_of(chat.net, reply['id']), 'b')
        self.assertEqual(chapters.round_of(chat.net, reply['id']), side)

class TheRestOfARoundStaysInItsLane(LaneBase):
    """Step 3, the rest: "总结一下", what lights up, a busy member's lane and the window's list keep to one lane."""

    def test_sum_up_takes_the_previous_round_of_its_own_lane(self):
        from memorynet.groupchat import GroupChat
        from test_bookmark_writer import Writer
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        chat = GroupChat(pathlib.Path(t.name) / 'c', members={'claude': Writer('claude')}, models=FakeModels(), autosave_seconds=3600)
        self.addCleanup(chat.net.db.close)
        chat.net.record('user', '主栏问题')
        chat.net.record('ai', '主栏回答一', member='claude', lane='')
        chat.net.record('user', '附栏问题', lane='b')
        chat.net.record('ai', '附栏回答', member='claude', lane='b')
        chat.net.record('ai', '主栏回答二', member='claude', lane='')  # late, after the other lane's message
        self.assertEqual([r['text'] for r in chat.last_round()], ['主栏回答一', '主栏回答二'])
        self.assertEqual([r['text'] for r in chat.last_round('b')], ['附栏回答'])

    def test_another_lanes_turn_meanwhile_does_not_age_what_this_turn_lit(self):
        # 4 lit by meaning go in as this turn's (NEW_SLOTS); taken as older ones they compete for USED_SLOTS (3)
        from unittest.mock import patch
        made = []
        for i in range(8):
            rnd = self.say('b', f'话题{i}')
            with self.net.lock:
                made.append(self.net.db.execute("INSERT INTO chapters(title, first_round, last_round, created, updated) "
                                                "VALUES(?,?,?,'2026-11-19','2026-11-19')", (f'话题{i}', rnd, rnd)).lastrowid)
                self.net.db.execute('INSERT INTO chapter_rounds(chapter, round) VALUES(?,?)', (made[-1], rnd))
        for i in range(self.net.setting('recent_rounds') + 2):  # the recent chat moves on: none is "being talked about"
            self.say('b', f'闲聊{i}')
        real = chapters.standing

        def meanwhile(net, member=None):  # the main lane's message starts the next turn while hers is being made
            net.new_turn()
            return real(net, member)
        with patch.object(chapters, 'standing', meanwhile):
            shown = chapters.memory(self.net, 'claude', '', label, extra=made[:4], lane='b').lit
        self.assertTrue(set(made[:4]) <= set(shown), shown)

    def test_a_busy_member_answers_in_her_messages_lane_or_the_one_her_call_names(self):
        side = self.say('b', '附栏的话')
        self.assertEqual(chapters.entry_lane(self.net, {'since': side}), 'b')
        self.assertEqual(chapters.entry_lane(self.net, {'lane': '', 'since': side}), '')  # the call's own wins
        self.assertEqual(chapters.entry_lane(self.net, {'lane': 'c'}), 'c')
        self.assertEqual(chapters.entry_lane(self.net, None), '')

    def test_side_threads_are_listed_and_names_are_checked(self):
        from memorynet import lanes
        self.say('', '主栏')
        self.say('界面', '一')
        self.say('b', '二')
        self.say('界面', '三')
        self.assertEqual(lanes.all_lanes(self.net), ['界面', 'b'])
        self.assertEqual(lanes.clean('  新  附栏 '), '新 附栏')
        self.assertEqual(lanes.clean(None), '')
        with self.assertRaises(ValueError):
            lanes.clean('长' * (lanes.NAME_CHARS + 1))

    def test_closing_a_side_thread_only_hides_its_tab(self):
        """User 2026-11-19: a side thread can be closed, and closing deletes no memory."""
        from memorynet import lanes
        first = self.say('界面', '一')
        self.say('b', '二')
        count = self.net.db.execute('SELECT count(*) FROM originals').fetchone()[0]
        lanes.close(self.net, '界面')
        self.assertEqual(lanes.all_lanes(self.net), ['b'])
        self.assertEqual(self.net.db.execute('SELECT count(*) FROM originals').fetchone()[0], count)
        self.assertEqual(lanes.lane_of(self.net, first), '界面')  # still said there, still found there
        self.say('界面', '又聊起来')  # a new word in it (a late reply, or the tab opened again) brings it back
        self.assertEqual(lanes.all_lanes(self.net), ['界面', 'b'])
        with self.assertRaises(ValueError):
            lanes.close(self.net, '')

    def test_renaming_a_side_thread_only_changes_the_name_shown(self):
        """User 2026-11-19: tabs can be renamed. Originals keep the name they were said under; the new one is shown."""
        from memorynet import lanes
        first = self.say('界面', '一')
        self.say('b', '二')
        lanes.rename(self.net, '界面', '按钮')
        self.assertEqual(lanes.titles(self.net), {'界面': '按钮'})
        self.assertEqual(lanes.lane_of(self.net, first), '界面')  # nothing written into the originals
        self.assertEqual(lanes.all_lanes(self.net), ['界面', 'b'])
        self.assertEqual(lanes.where('界面', self.net), '（在附栏「按钮」聊的）')
        self.assertEqual(lanes.where('b', self.net), '（在附栏「b」聊的）')
        for tab, taken in (('界面', 'b'), ('b', '按钮')):  # another tab's name, or the one it shows, is not given twice
            with self.assertRaises(ValueError):
                lanes.rename(self.net, tab, taken)
        with self.assertRaises(ValueError):
            lanes.rename(self.net, '', '主')
        with self.assertRaises(ValueError):
            lanes.rename(self.net, 'b', ' ')
        lanes.rename(self.net, '界面', '界面')  # its first name again: nothing shown over it
        self.assertEqual(lanes.titles(self.net), {})


class HandOnInTheLane(unittest.TestCase):
    """A call is written in a side thread: the one called answers there, sees only what was said there since, and her
    result goes back unless the user spoke in that lane (another lane's words are not her taking over)."""

    def chat(self, **replies):
        from tests import test_calls as fixtures
        from tests.test_calls import Talking
        chat, events = fixtures.AtTests.make(self, {m: Talking(m, reply=replies.get(m, '好。')) for m in ('codex', 'claude')})
        chat._stop_calls()
        chat.call_stop.clear()
        return chat

    def written(self, chat):
        """Codex, on a message in lane b, calls Claude; the call waits in the queue."""
        from unittest.mock import patch
        side = chat.net.record('user', '附栏：修按钮', lane='b')
        chat.busy['codex'] = {'since': side, 'task': '修按钮', 'started': 0}
        with patch.object(chat, '_call_worker_start'):
            chat._take_call('codex', 'claude', '复核按钮', context={'handoff': True})
            chat._deliver_calls('codex')
        chat.busy.pop('codex')
        return side

    def answer(self, chat):
        from unittest.mock import patch
        with patch.object(chat, '_call_worker_start'):
            chat._call_round(*chat.call_queue.get_nowait())
        return chat.call_queue.get_nowait() if not chat.call_queue.empty() else None

    def test_the_one_called_answers_in_the_lane_and_reads_only_it(self):
        chat = self.chat(claude='复核过了。')
        self.written(chat)
        chat.net.record('user', '主栏：今天吃什么')
        chat.net.record('user', '附栏：按钮改红色', lane='b')
        self.answer(chat)
        prompt = chat.members['claude'].prompts[-1]
        self.assertIn('按钮改红色', prompt)
        self.assertNotIn('今天吃什么', prompt)
        with chat.net.lock:
            row = chat.net.db.execute("SELECT lane FROM originals WHERE speaker='ai' AND member='claude' ORDER BY id DESC").fetchone()
        self.assertEqual(row[0], 'b')

    def test_talk_in_another_lane_does_not_stop_the_hand_back(self):
        chat = self.chat(claude='复核过了。')
        self.written(chat)
        chat.net.record('user', '主栏：今天吃什么')
        self.assertEqual((self.answer(chat) or ())[:2], ('claude', 'codex'))
        chat = self.chat(claude='复核过了。')
        self.written(chat)
        chat.net.record('user', '附栏：我来接着安排', lane='b')  # in her lane: the user took over
        self.assertIsNone(self.answer(chat))

    def test_words_for_a_busy_member_go_into_her_lane(self):
        from memorynet.progress_control import Inbox
        chat = self.chat()
        side = chat.net.record('user', '附栏：修按钮', lane='b')
        entry = {'since': side}
        with chat.net.lock:
            chat.net.db.execute("INSERT INTO progress_inbox(id,member,execution,project,text,created) VALUES('r1','codex','e1','',?,0)",
                                ('顺便改颜色',))
            chat.net.db.execute("UPDATE progress_inbox SET status='排队中' WHERE id='r1'")
        Inbox(chat, chat.net, 'codex', 'e1', entry).delivered(['r1'])
        self.assertEqual(chapters.lane_of(chat.net, entry['heard'][0]), 'b')


class ReviewFindings(unittest.TestCase):
    """Codex's review of step 3 (2026-11-19): a message for a member busy in another lane waits for her; a build card acts on its own original;
    a card's 补派 answers in the round's lane; earlier pictures come from the same lane."""

    def make(self, members=None):
        from memorynet.groupchat import GroupChat
        from test_groupchat import FakeMember
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        chat = GroupChat(pathlib.Path(t.name) / 'c', members=members or {'codex': FakeMember('codex', reply='收到')},
                         models=FakeModels(), autosave_seconds=3600)
        chat.start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        return chat

    def replies(self, chat, lane):
        with chat.net.lock:
            return [r[0] for r in chat.net.db.execute("SELECT id FROM originals WHERE speaker='ai' AND lane=? AND session!='catchup'",
                                                      (lane,))]

    def test_live_read_tasks_in_three_lanes_and_same_lane_waits(self):
        import concurrent.futures
        import threading
        import time
        chat = self.make()
        ready = {key: threading.Event() for key in ('SIDE-A', 'SIDE-B', 'SIDE-C', 'SIDE-D')}
        release = {key: threading.Event() for key in ready}
        prompts, tool_options = {}, {}
        cancels = {}
        project = chat.net.folder.parent / 'project'
        project.mkdir()
        chat.set_project(project)
        connector = chat.members['codex']
        connector.can_read_project = connector.can_change_files = connector.supports_project_routing = connector.max_power = True

        def send(prompt, cancelled=None, **options):
            user = getattr(prompt, 'user', str(prompt))
            key = next(k for k in ready if k in user)
            prompts[key], tool_options[key] = str(prompt), options
            cancels[key] = cancelled
            ready[key].set()
            end = time.monotonic() + 20
            while not release[key].wait(.01):
                if cancelled.is_set():
                    raise RuntimeError('已停止')
                if time.monotonic() >= end:
                    raise RuntimeError('test never released the call')
            return f'{key} 完成<我是谁>{key} 的身份页</我是谁>'

        from memorynet.attachments import Attachment
        chat.members['codex'].send = send
        chapters.take_identity(chat.net, 'codex', '<我是谁>原身份页</我是谁>')
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=3)
        self.addCleanup(pool.shutdown)
        self.addCleanup(lambda: [event.set() for event in release.values()])
        a = pool.submit(chat.send, '@codex SIDE-A', lane='甲',
                        attachments=(Attachment('alpha.txt', b'alpha', 'text'),))
        self.assertTrue(ready['SIDE-A'].wait(5))
        b = pool.submit(chat.send, '@codex SIDE-B', lane='乙',
                        attachments=(Attachment('beta.txt', b'beta', 'text'),))
        self.assertTrue(ready['SIDE-B'].wait(5))
        self.assertNotEqual(cancels['SIDE-A'], cancels['SIDE-B'])
        self.assertEqual(tool_options['SIDE-B'].get('read'), str(project))
        self.assertIsNone(tool_options['SIDE-B'].get('project'))
        self.assertIsNone(tool_options['SIDE-B'].get('project_gate'))
        files = lambda key: prompts[key].split('[本轮附件原件]', 1)[1].split('[取附件]', 1)[0]
        self.assertIn('alpha.txt', files('SIDE-A'))
        self.assertNotIn('beta.txt', files('SIDE-A'))
        self.assertIn('beta.txt', files('SIDE-B'))
        self.assertNotIn('alpha.txt', files('SIDE-B'))
        c = pool.submit(chat.send, '@codex SIDE-C', lane='丙')
        self.assertTrue(ready['SIDE-C'].wait(5))
        self.assertEqual(chat.send('@codex SIDE-D', lane='甲'), {})
        self.assertFalse(ready['SIDE-D'].is_set())
        state = chat.progress_state()
        second, third = state['parallel']
        self.assertEqual((second['lane'], third['lane']), ('乙', '丙'))
        self.assertIn('SIDE-B', second['execution']['title'])
        self.assertIn('SIDE-C', third['execution']['title'])
        [primary] = state['members']
        [queued] = primary['next']
        self.assertEqual((primary['lane'], queued['lane']), ('甲', '甲'))
        release['SIDE-B'].set()
        self.assertIn('SIDE-B 完成', b.result(5)['codex']['text'])
        self.assertFalse(ready['SIDE-D'].is_set())
        self.assertFalse(cancels['SIDE-A'].is_set())
        release['SIDE-A'].set()
        self.assertIn('SIDE-A 完成', a.result(5)['codex']['text'])
        self.assertEqual(chapters.identity(chat.net, 'codex'), 'SIDE-B 的身份页')
        self.assertTrue(ready['SIDE-D'].wait(5))
        self.assertFalse(cancels['SIDE-C'].is_set())
        release['SIDE-D'].set()
        release['SIDE-C'].set()
        self.assertIn('SIDE-C 完成', c.result(5)['codex']['text'])
        end = time.monotonic() + 5
        while (chat.busy_members() or chat.space_holds) and time.monotonic() < end:
            time.sleep(.02)
        self.assertFalse(chat.busy_members())
        for lane, words in [('甲', ('SIDE-A', 'SIDE-D')), ('乙', ('SIDE-B',)), ('丙', ('SIDE-C',))]:
            replies = self.replies(chat, lane)
            self.assertEqual(len(replies), len(words))
            for reply, word in zip(replies, words):
                self.assertIn(word + ' 完成', chat.net.care_original_text(reply))

    def test_waiting_read_tasks_start_in_each_free_lane_after_exclusive_task(self):
        from unittest.mock import patch

        chat = self.make()
        member = 'codex'
        chat._register_task(member, {'lane': '', 'task': '独占任务', 'exclusive': True})
        for lane in ('甲', '乙', '丙', '甲'):
            self.assertEqual(chat.send('@codex 请回复收到', lane=lane), {})
        with patch.object(chat, '_space_thread') as start:
            chat._free(member)
        self.assertEqual(start.call_count, 3)
        self.assertEqual([entry['lane'] for entry in chat._live_tasks(member)], ['甲', '乙', '丙'])
        self.assertEqual([item['lane'] for item in chat.lane_waiting(member)], ['甲'])

    def test_cancel_one_queued_message_keeps_the_running_round_and_other_messages(self):
        from unittest.mock import patch
        from memorynet import web_progress

        chat = self.make()
        member = 'codex'
        active = chat._register_task(member, {'lane': '', 'task': '先做的任务', 'exclusive': True})
        chat.send('@codex 发错人了')
        chat.send('@codex 下一条照常')
        card, = chat.progress_state()['members']
        wrong, keep = card['next']
        self.assertNotEqual(wrong['user_id'], keep['user_id'])

        def cancel(item):
            return web_progress.act(chat, 'progress_queue_cancel', {'member': member, 'user_id': item['user_id']})

        self.assertTrue(cancel(wrong)['ok'])
        self.assertIs(chat.busy[member], active)
        self.assertFalse(chat._cancel(member, active).is_set())
        self.assertEqual(chat.net.care_original_text(wrong['user_id']), '@codex 发错人了')
        self.assertIn('已按要求停止', chat.dispatch_history(wrong['user_id']))
        self.assertEqual(chat.progress_state()['members'][0]['next'], [keep])

        with patch.object(chat, '_space_thread') as start:
            chat._free(member, active)
        start.assert_called_once()
        next_round = chat.busy[member]
        self.assertEqual(next_round['since'], keep['user_id'])
        with self.assertRaisesRegex(ValueError, '不在队列里'):
            cancel(keep)
        self.assertFalse(chat._cancel(member, next_round).is_set())

    def test_a_member_busy_in_another_lane_answers_when_free(self):
        import time
        chat = self.make()
        first = chat.net.record('user', '甲栏：做事', lane='甲')
        entry = chat.busy['codex'] = {'since': first, 'task': '做事', 'started': 0}
        self.assertEqual(chat.send('@codex 乙栏这边也看一下', lane='乙'), {})
        self.assertEqual(len(chat.lane_waiting('codex')), 1)
        self.assertEqual(self.replies(chat, '乙'), [])
        chat._free('codex', entry)
        deadline = time.time() + 10
        while not self.replies(chat, '乙') and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(self.replies(chat, '乙')), 1)
        self.assertEqual(chat.lane_waiting('codex'), [])
        self.assertIn('乙栏这边也看一下', chat.members['codex'].prompts[-1])
        # in her own lane it waits too: there is no look back after work any more (user 2026-11-22)
        while 'codex' in chat.busy:
            time.sleep(0.05)
        entry = chat.busy['codex'] = {'since': first, 'task': '做事', 'started': 0}
        chat.send('@codex 甲栏补一句', lane='甲')
        self.assertEqual(len(chat.lane_waiting('codex')), 1)
        self.assertEqual(self.replies(chat, '甲'), [])
        chat._free('codex', entry)
        deadline = time.time() + 10
        while not self.replies(chat, '甲') and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(self.replies(chat, '甲')), 1)
        self.assertIn('甲栏补一句', chat.members['codex'].prompts[-1])
        while 'codex' in chat.busy:
            time.sleep(0.05)

    def make_two(self):
        from memorynet.groupchat import GroupChat
        from test_groupchat import FakeMember
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        chat = GroupChat(pathlib.Path(t.name) / 'c', models=FakeModels(), autosave_seconds=3600,
                         members={'codex': FakeMember('codex', reply='收到'), 'gpt': FakeMember('gpt', reply='好')})
        chat.start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        return chat

    def test_a_name_in_talk_to_everyone_does_not_queue_her(self):
        """Codex review 2026-11-22: the queue follows who the message was for, not every name in it."""
        chat = self.make_two()
        first = chat.net.record('user', '做事', lane='')
        chat.busy['codex'] = {'since': first, 'task': '做事', 'started': 0}
        chat.send('大家觉得 Codex 刚才说得对吗')
        self.assertEqual(chat.lane_waiting('codex'), [])
        chat.busy.pop('codex')

    def test_each_say_to_everyone_in_auto_does_not_queue_a_name_in_it(self):
        """Codex's second review 2026-11-22: in 自动, "大家各自说说" came back as 各自回答, so the name in it still queued her."""
        from memorynet import modes
        why = []
        modes.plan('大家各自说说，要不要请 Codex 改？', 'auto', ['codex', 'gpt'], [], ['codex'], why=why)
        self.assertEqual(why, ['everyone'])
        chat = self.make_two()
        chat.set_mode('auto')
        first = chat.net.record('user', '做事', lane='')
        chat.busy['codex'] = {'since': first, 'task': '做事', 'started': 0}
        chat.send('大家各自说说，要不要请 Codex 改？')
        self.assertEqual(chat.lane_waiting('codex'), [])
        chat.busy.pop('codex')

    def test_a_stop_right_after_her_handoffs_are_taken_is_not_shown_as_kept(self):
        """Codex's second review 2026-11-22: the stop flag was read, then she was freed; a stop pressed in between marked
        the round 已停止 while its handoff still went out. Now what is shown and what is sent agree."""
        from memorynet import progress
        chat = self.make_two()
        first = chat.net.record('user', '做事', lane='')
        eid = progress.create(chat.net, 'codex', '', '做事')
        entry = chat.busy['codex'] = {'since': first, 'task': '做事', 'started': 0, 'execution_id': eid,
                                      'progress_status': '完成'}
        chat.pending_calls['codex'] = [('gpt', '接着做', 1, chat.space_id, 0, {})]
        queued = []
        chat.call_queue.put = queued.append
        self.addCleanup(lambda: delattr(chat.call_queue, 'put'))
        chat._call_worker_start = lambda: None
        chat._call_at = lambda *args, **kwargs: False
        taking = chat._take_pending_calls

        def then_stop(member):  # the user presses stop the moment they are taken
            out = taking(member)
            chat.stop_round(member)
            return out
        chat._take_pending_calls = then_stop
        chat._wind_down('codex', '做事', {'text': '做完了'}, first)
        status = progress.get(chat.net, eid)['status']
        self.assertEqual((status == '已停止', bool(queued)), (False, True))

    def test_each_say_to_everyone_in_another_lane_does_not_queue_her(self):
        """Codex's third review 2026-11-22: said in another side thread, 各自回答 still queued a busy one."""
        chat = self.make_two()
        chat.set_mode('auto')
        first = chat.net.record('user', '做事', lane='甲')
        chat.busy['codex'] = {'since': first, 'task': '做事', 'started': 0}
        chat.send('大家各自说说，要不要请 Codex 改？', lane='乙')
        self.assertEqual(chat.lane_waiting('codex'), [])
        chat.busy.pop('codex')

    def test_a_stop_holds_the_lock_until_her_stop_flag_is_set(self):
        """Codex's third review 2026-11-22: '正在停止' was written, the lock let go, then the flag set; a round ending in
        between read no stop and handed on."""
        import threading
        from unittest.mock import patch
        from memorynet.rounds import RoundsMixin
        chat = self.make_two()
        first = chat.net.record('user', '做事', lane='')
        chat.busy['codex'] = {'since': first, 'task': '做事', 'started': 0}
        free_between = []
        flags_stop = RoundsMixin.stop_round

        def probe(self_, *args, **kwargs):  # what a round ending now would get: the lock, before the flag is set
            other = threading.Thread(target=lambda: free_between.append(chat.busy_lock.acquire(timeout=0.3)
                                                                        and (chat.busy_lock.release() or True)))
            other.start()
            other.join()
            return flags_stop(self_, *args, **kwargs)
        with patch.object(RoundsMixin, 'stop_round', probe):
            chat.stop_round('codex')
        self.assertEqual(free_between, [False])
        chat.busy.pop('codex', None)

    def space_chat(self):
        from memorynet.groupchat import GroupChat
        from memorynet.spaces import Spaces
        from test_groupchat import FakeMember
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        chat = GroupChat(spaces=Spaces(pathlib.Path(t.name)), members={'codex': FakeMember('codex', reply='收到')},
                         models=FakeModels(), autosave_seconds=3600).start()
        self.addCleanup(chat.close)
        return chat, chat.spaces.create('另一空间')['id']

    def try_switch(self, chat, other, tried):
        try:
            chat.switch_space(other)
            tried.append('switched')
        except RuntimeError:
            tried.append('refused')

    def test_no_space_switch_while_her_release_still_writes_the_inbox(self):
        """Codex's third review 2026-11-22: what follows her release writes this space's inbox."""
        chat, other = self.space_chat()
        first = chat.net.record('user', '做事', lane='')
        entry = chat.busy['codex'] = {'since': first, 'task': '做事', 'started': 0}
        tried = []
        chat._deliver_lane_waiting = lambda member: self.try_switch(chat, other, tried)
        chat._free('codex', entry)
        self.assertEqual(tried, ['refused'])

    def test_no_space_switch_before_an_interjection_is_marked_delivered(self):
        """Codex's third review 2026-11-22: her round frees her before the inbox row says 已送达; a switch in between
        left it 已安排 in its own space though she had answered."""
        import time
        from memorynet import progress
        chat, other = self.space_chat()
        eid = progress.create(chat.net, 'codex', '', '做事')
        progress.finish(chat.net, eid, '完成')
        with chat.net.lock:
            chat.net.db.execute('INSERT INTO progress_inbox(id,member,execution,project,text,created) VALUES(?,?,?,?,?,?)',
                                ('i1', 'codex', eid, '', '补一句', time.time()))
            chat.net.db.execute("UPDATE progress_inbox SET status='重新送出' WHERE id='i1'")
        tried, keep = [], chat._guest_keep
        chat._guest_keep = lambda *args, **kwargs: (self.try_switch(chat, other, tried), keep(*args, **kwargs))
        chat._deliver_interjection('codex')
        deadline = time.time() + 10
        while (not tried or chat.space_holds) and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(tried, ['refused'])
        with chat.net.lock:
            self.assertEqual(chat.net.db.execute("SELECT status FROM progress_inbox WHERE id='i1'").fetchone()[0], '已送达')

    def test_no_space_switch_between_her_release_and_the_build_card(self):
        """Codex's fourth review 2026-11-22: with no companion present, she was freed before the round asked about a
        build; a switch then put the card, and the line it points to, into the other space."""
        chat, other = self.space_chat()
        self.assertFalse(chat.joins_work())
        tried, shown = [], chat.on_event

        def watch(kind, data):  # 'done' comes after every member of the round is freed, before the build card
            if kind == 'done':
                self.try_switch(chat, other, tried)
            return shown(kind, data)
        chat.on_event = watch
        chat.send('@codex 做事')
        self.assertEqual(tried, ['refused'])
        self.assertEqual(chat.space_holds, 0)

    def test_no_space_switch_at_any_step_of_a_round(self):
        """Not one gap at a time (Codex reviews 2026-11-22, four rounds): a switch is tried at every event the round
        shows, from the user's line to its end, and none goes through."""
        chat, other = self.space_chat()
        tried, shown = [], chat.on_event

        def watch(kind, data):
            before = len(tried)
            self.try_switch(chat, other, tried)
            tried[before] = (kind, tried[before])
            return shown(kind, data)
        chat.on_event = watch
        chat.send('@codex 做事')
        self.assertIn('done', [k for k, _ in tried])
        self.assertEqual([t for t in tried if t[1] != 'refused'], [])
        self.assertEqual(chat.space_holds, 0)

    def held_build(self, chat, other, start):
        """start() sends a build off; until it ends the space stays, whether or not she was taken yet."""
        import threading
        import time
        go, ran = threading.Event(), []
        chat.continue_build = lambda *args, **kwargs: (go.wait(10), ran.append(chat.space_id))
        tried = []
        start()
        self.try_switch(chat, other, tried)  # the thread may not even run yet: nothing is busy
        go.set()
        deadline = time.time() + 10
        while chat.space_holds and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(tried, ['refused'])
        self.assertEqual(len(ran), 1)
        self.assertEqual(chat.space_holds, 0)
        self.try_switch(chat, other, tried)
        self.assertEqual(tried, ['refused', 'switched'])

    def test_no_space_switch_between_approving_a_build_and_its_end(self):
        """Codex's fifth review 2026-11-22: after 同意动手 the thread held only the project; a switch before she was taken
        let it read attachments and write records in the other space."""
        chat, other = self.space_chat()
        home = chat.space_id
        chat.build_requests['r1'] = {'id': 'r1', 'member': 'codex', 'label': 'Codex', 'what': '改', 'text': '改一下',
                                     'user_id': None, 'files': None, 'project': chat.project()}
        self.held_build(chat, other, lambda: chat.answer_build('r1', True))
        self.assertNotEqual(home, other)

    def test_no_space_switch_between_a_direct_start_and_its_end(self):
        """A build started at once with maximum permissions holds its space during the worker."""
        chat, other = self.space_chat()
        chat.starts_directly = lambda member: True
        self.held_build(chat, other, lambda: chat._offer_build('codex', '改', '改一下', None))

    def two_action_spaces(self):
        from memorynet.web import WebApp
        chat, other = self.space_chat()
        chat.release_home = chat.root / 'app'
        chat.members['codex'].can_change_files = True
        chat.starts_directly = lambda member: True
        home = chat.space_id
        folder = chat.root / 'project'
        folder.mkdir()
        chat.switch_space(other)
        chat.set_project(folder)
        other_id = chat.net.record('user', '乙空间的原话')
        chat.switch_space(home)
        chat.set_project(folder)
        home_id = chat.net.record('user', '甲空间的原话')
        self.assertEqual(home_id, other_id)
        return WebApp(chat), chat, home, other, home_id

    def check_action_build(self, chat, home, other, start, when=None):
        import time
        tried, calls = [], []
        emit = chat.on_event

        def watch(kind, data):
            if when and when(kind, data):
                self.try_switch(chat, other, tried)
            emit(kind, data)

        def build(member, text, what, user_id, files=None, job=None):
            line = chat.net.read_original(member, [user_id], track=False)[0]['text']
            calls.append((chat.space_id, line))

        chat.on_event = watch
        chat._continue_build = build
        start(tried)
        deadline = time.monotonic() + 10
        while chat.space_holds and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(chat.space_holds, 0)
        self.assertEqual((tried, calls), (['refused'], [(home, '甲空间的原话')]))
        self.assertTrue(any('要动手' in n['text'] for n in chat.notices()))
        chat.switch_space(other)
        self.assertFalse(any('要动手' in n['text'] for n in chat.notices()))

    def test_project_switch_answer_holds_space_before_dispatch(self):
        from unittest.mock import patch
        app, chat, home, other, user_id = self.two_action_spaces()
        folder = chat.root / 'target'
        folder.mkdir()
        project = chat.add_project(folder)
        rid = chat._offer_switch('codex', {'project': project, 'what': '改一下'}, '改项目', user_id)
        choose = chat.choose_project

        def start(tried):
            def choose_then_switch(which):
                result = choose(which)
                self.try_switch(chat, other, tried)
                return result

            with patch.object(chat, 'choose_project', side_effect=choose_then_switch):
                result = app.act('switch_answer', {'id': rid, 'accept': True})
                self.assertEqual(result['project'], project['folder'])

        self.check_action_build(chat, home, other, start)

    def test_unfinished_resume_holds_space_before_dispatch(self):
        from memorynet import release
        app, chat, home, other, _ = self.two_action_spaces()
        release.note_unfinished(chat.release_home, files=['a.py'], source=chat.project(), member='codex',
                                build_id=1, space_id=home)
        self.check_action_build(chat, home, other,
                                lambda _: app.act('unfinished_resume', {'build_id': 1}),
                                lambda kind, data: kind == 'notice' and '要动手' in data['text'])

    def test_life_slip_answer_holds_the_work_space_before_dispatch(self):
        app, chat, home, other, _ = self.two_action_spaces()
        life = chat.room(chat.spaces.ensure_single('companion', '陪伴')['id'])
        app._watch_room(life)
        app.view = life
        entry = life.meetings.ask('companion', {'需求': '做个表情', '找谁': 'codex', '完成标准': '交一张图'})
        emit = life.on_event

        def start(tried):
            def watch(kind, data):
                if kind == 'notice' and '单子送到工作群了' in data['text']:
                    self.try_switch(chat, other, tried)
                emit(kind, data)

            life.on_event = watch
            app.act('slip_answer', {'id': entry['id'], 'accept': True})

        self.check_action_build(chat, home, other, start)
        self.assertEqual(life.space_holds, 0)

    def test_slip_thanks_stays_in_the_work_space_until_she_goes_home(self):
        import threading
        from memorynet.prompt import VISIT
        from test_groupchat import FakeMember

        for at_start in (False, True):
            with self.subTest(at_start=at_start):
                _, chat, home, other, _ = self.two_action_spaces()
                chat.spaces.ensure_single('dafeiyu', '大肥鱼')
                chat.companions['dafeiyu'] = FakeMember('dafeiyu', reply='')
                sid = chat.meetings.ask('dafeiyu', {'需求': '做个表情', '找谁': 'codex', '完成标准': '交一张图'})['id']
                chat._start_slip = lambda *args: None
                chat.answer_slip(sid, True)
                chat._visit_change(sid, lambda v: v.update(lines=[{'who': 'dafeiyu', 'text': '你好', 'work': 1, 'life': 1}]))
                delivery = {'交了什么': '一张图', '怎么用': '贴上'}
                chat._slip_mark(sid, passed=at_start, goods={'folder': 'staged', 'delivery': delivery})
                thinking, reply, telling, finish = (threading.Event() for _ in range(4))
                tried, shown = [], []

                def guest_say(*args, **kwargs):
                    thinking.set()
                    reply.wait(10)
                    return '谢谢你，拍水真好看。', [], {'model': '', 'effort': ''}

                def companion_say(*args, **kwargs):
                    telling.set()
                    finish.wait(10)
                    return ''

                def watch(kind, data):
                    if kind == 'reply' and data.get('session') == VISIT:
                        shown.append((chat.space_id, data['text']))

                chat._guest_say, chat.companion_say, chat.on_event = guest_say, companion_say, watch
                try:
                    if at_start:
                        chat.resume_slips(at_start=True)
                    else:
                        with chat._holding_space():  # the build worker still holds the space when it delivers
                            chat._slip_done({'slip': sid, 'ok': True})
                    self.assertTrue(thinking.wait(10))
                    self.try_switch(chat, other, tried)
                    reply.set()
                    self.assertTrue(telling.wait(10))
                    self.try_switch(chat, other, tried)
                    self.assertEqual(chat.space_id, other)
                    other_rows = chat.net.db.execute('SELECT id FROM originals WHERE session=?', (VISIT,)).fetchall()
                    chat.switch_space(home)
                    home_rows = chat.net.db.execute('SELECT id FROM originals WHERE session=?', (VISIT,)).fetchall()
                    self.assertEqual((tried, shown, len(home_rows), len(other_rows)),
                                     (['refused', 'switched'], [(home, '谢谢你，拍水真好看。')], 1, 0))
                    self.assertTrue(chat.meetings.get(sid)['visit']['thanked'])
                finally:
                    reply.set()
                    finish.set()

    def test_resume_slips_waits_for_the_work_space_that_accepted_the_slip(self):
        _, chat, home, other, _ = self.two_action_spaces()
        sid = chat.meetings.ask('dafeiyu', {'需求': '做个表情', '找谁': 'codex', '完成标准': '交一张图'})['id']
        chat._start_slip = lambda *args: None
        chat.answer_slip(sid, True)
        delivery = {'交了什么': '一张图', '怎么用': '贴上'}
        chat._slip_mark(sid, passed=True, goods={'folder': 'staged', 'delivery': delivery})
        chat.switch_space(other)  # switching to a work space also checks for deliveries
        chat.resume_slips(at_start=True)
        self.assertEqual(chat.meetings.get(sid)['state'], 'working')
        chat.switch_space(home)
        self.assertEqual(chat.meetings.get(sid)['state'], 'delivered')

    def test_drawing_rejection_notice_stays_in_its_space(self):
        app, chat, _, other, _ = self.two_action_spaces()
        chat.skill_requests['r1'] = {'id': 'r1', 'label': 'Codex', 'space': chat.space_id}
        tried, emit = [], chat.on_event

        def watch(kind, data):
            if kind == 'notice' and '画图申请已取消' in data['text']:
                self.try_switch(chat, other, tried)
            emit(kind, data)

        chat.on_event = watch
        self.assertEqual(app.act('skill_answer', {'id': 'r1', 'accept': False}), {'ok': True})
        self.assertEqual(tried, ['refused'])
        self.assertNotIn('r1', chat.skill_requests)
        self.assertTrue(any('画图申请已取消' in n['text'] for n in chat.notices()))
        chat.switch_space(other)
        self.assertFalse(any('画图申请已取消' in n['text'] for n in chat.notices()))

    def test_every_build_thread_holds_its_space(self):
        """The relay start too, and any added later: no build is started on a bare thread."""
        import ast
        import inspect
        from memorynet import jobs
        bare = [node.lineno for node in ast.walk(ast.parse(inspect.getsource(jobs)))
                if isinstance(node, ast.Call) and ast.unparse(node.func) == 'threading.Thread']
        self.assertEqual(bare, [])

    def test_a_stop_during_wind_down_keeps_her_handoff_even_with_a_message_waiting(self):
        """Codex review 2026-11-22: freeing her starts the message queued for her, which clears her stop flag; the
        stopped round's handoff must not go out after that."""
        chat = self.make_two()
        first = chat.net.record('user', '做事', lane='')
        entry = chat.busy['codex'] = {'since': first, 'task': '做事', 'started': 0}
        chat.lane_waiting('codex').append({'user_id': first, 'text': '补一句', 'lane': '', 'images': [], 'shared': 0,
                                           'attached': '', 'project': chat.project()})
        chat.pending_calls['codex'] = [('gpt', '接着做', 1, chat.space_id, 0, {})]
        queued = []
        chat.call_queue.put = queued.append  # whatever is handed to the call worker
        self.addCleanup(lambda: delattr(chat.call_queue, 'put'))
        chat._call_worker_start = lambda: None
        def stopped_meanwhile(*args, **kwargs):  # the user presses stop while her round is being written down
            chat._cancel('codex').set()
            return False
        chat._call_at = stopped_meanwhile
        chat._wind_down('codex', '做事', {'text': '做完了'}, first)
        import time
        deadline = time.time() + 10
        while ('codex' in chat.busy or chat.lane_waiting('codex')) and time.time() < deadline:
            time.sleep(0.05)
        self.assertNotIn('codex', chat.busy)  # the waiting message itself was still answered
        self.assertEqual(queued, [])

    def test_a_waiting_message_stays_with_its_space(self):
        """GPT's review (2026-11-19): its id is that space's original, so a space switched to never takes it."""
        import time
        from memorynet.groupchat import GroupChat
        from memorynet.spaces import Spaces
        from test_groupchat import FakeMember
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        chat = GroupChat(spaces=Spaces(pathlib.Path(t.name)), members={'codex': FakeMember('codex', reply='收到')},
                         models=FakeModels(), autosave_seconds=3600).start()
        self.addCleanup(chat.close)
        home, other = chat.space_id, chat.spaces.create('另一空间')['id']
        first = chat.net.record('user', '甲栏：做事', lane='甲')
        chat.busy['codex'] = {'since': first, 'task': '做事', 'started': 0}
        chat.call_stop.set()  # stopped while she was busy: what waits stays queued (progress_control._deliver_lane_waiting)
        chat.send('@codex 乙栏这边也看一下', lane='乙')
        chat.busy.pop('codex')
        chat.call_stop.clear()
        chat.switch_space(other)
        self.assertEqual(chat.lane_waiting('codex'), [])
        chat._deliver_lane_waiting('codex')
        self.assertNotIn('codex', chat.busy)
        self.assertEqual(self.replies(chat, '乙'), [])
        chat.switch_space(home)  # back home: it is answered there, in its own lane
        deadline = time.time() + 10
        while not self.replies(chat, '乙') and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(self.replies(chat, '乙')), 1)
        self.assertEqual(chat.lane_waiting('codex'), [])

    def test_a_second_room_has_its_own_waiting_messages(self):
        from memorynet.groupchat import GroupChat
        from memorynet.spaces import Spaces
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        chat = GroupChat(spaces=Spaces(pathlib.Path(t.name)), members={}, models=FakeModels(), autosave_seconds=3600).start()
        self.addCleanup(chat.close)
        chat.lane_waiting('codex').append({'lane': '乙'})
        other = chat.room(chat.spaces.create('另一空间')['id'])
        self.assertIsNot(chat._lane_waiting, other._lane_waiting)
        self.assertEqual(other.lane_waiting('codex'), [])

    def test_chat_in_either_lane_leaves_the_card_for_the_users_click(self):
        import threading
        from unittest.mock import patch
        chat = self.make()
        for rid, lane in (('r1', '甲'), ('r2', '乙')):
            asked = chat.net.record('user', f'{lane}栏：改个按钮', lane=lane)
            chat.build_requests[rid] = {'id': rid, 'member': 'codex', 'label': 'codex', 'what': '改按钮',
                                        'text': '改个按钮', 'user_id': asked, 'files': None, 'project': None}
        first = chat.build_requests['r1']['user_id']
        started = threading.Event()
        with patch.object(chat, 'continue_build', side_effect=lambda *_: started.set()) as run:
            for lane in ('乙', '甲'):
                chat.send('同意', lane=lane)
                self.assertEqual(set(chat.build_requests), {'r1', 'r2'})
                run.assert_not_called()
            chat.answer_build('r1', True)
            self.assertTrue(started.wait(5))
            self.assertEqual(run.call_args.args[3], first)
        self.assertEqual(set(chat.build_requests), {'r2'})

    def test_earlier_pictures_come_from_the_same_lane(self):
        from unittest.mock import patch
        chat = self.make()
        jpg = b'\xff\xd8\xff' + b'\0' * 32
        with_picture = chat.net.record('user', '甲栏：看这张图', lane='甲')
        kept = lambda oid: [(('kept', oid, 0), 'a.jpg', jpg)] if oid == with_picture else []
        with patch.object(chat, '_kept_pictures', side_effect=kept):
            self.assertEqual([p[0] for p in chat.recent_pictures('甲')], ['a.jpg'])
            self.assertEqual(chat.recent_pictures('乙'), [])
            later = chat.net.record('user', '乙栏：画一张', lane='乙')
            with patch.object(chat, 'files_for', side_effect=lambda oid: [{'image': True}] if oid == with_picture else []):
                self.assertEqual(chat._recent_pictures(later), (None, []))
                self.assertEqual(chat._recent_pictures(with_picture)[0], with_picture)


class CardDispatchKeepsTheLane(unittest.TestCase):
    def test_a_missing_handoff_card_dispatches_into_the_rounds_lane(self):
        from unittest.mock import patch
        from memorynet import progress
        chat = HandOnInTheLane.chat(self, claude='复核过了。')
        side = chat.net.record('user', '附栏：修按钮', lane='b')
        eid = progress.create(chat.net, 'codex', '', '修按钮', side)
        progress.finish(chat.net, eid, '完成')
        progress.metadata(chat.net, eid, missing_handoff=True, reply='改好了', call_authors=['codex'])
        main = chat.net.record('user', '主栏：别的事')
        chat.busy['codex'] = {'since': main, 'task': '别的事', 'started': 0}  # busy elsewhere by now
        with patch.object(chat, '_call_worker_start'):
            chat.assign_missing_handoff(eid, 'claude')
        chat.busy.pop('codex')
        item = chat.call_queue.get_nowait()
        self.assertEqual(item[6]['lane'], 'b')
        with patch.object(chat, '_call_worker_start'):
            chat._call_round(*item)
        with chat.net.lock:
            row = chat.net.db.execute("SELECT lane FROM originals WHERE speaker='ai' AND member='claude' ORDER BY id DESC").fetchone()
        self.assertEqual(row[0], 'b')


class TheWindowsTabs(unittest.TestCase):
    """The window: a message is sent in the tab shown; each tab lists only its lane; the side history lists every lane,
    each item saying its own; events say their lane so the window can light the tab instead of showing them."""

    def setUp(self):
        from unittest.mock import patch
        from memorynet import web
        from memorynet.groupchat import GroupChat
        from memorynet.spaces import Spaces
        from test_groupchat import FakeMember
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        (pathlib.Path(t.name) / 'window').mkdir()
        self.enterContext(patch.object(web, 'data_dir', return_value=pathlib.Path(t.name) / 'window'))
        self.chat = GroupChat(members={'codex': FakeMember('codex', reply='收到')}, models=FakeModels(),
                              spaces=Spaces(pathlib.Path(t.name)), autosave_seconds=3600)
        self.events = []
        self.app = web.WebApp(self.chat)
        self.app.hub.put = lambda kind, data: self.events.append((kind, dict(data)))
        self.chat.start()
        self.addCleanup(lambda: (self.chat.caretaker.stop(save=False), self.chat.net.db.close()))

    def test_tabs(self):
        self.chat.send('主栏的话')
        self.chat.send('附栏的话', lane='界面')
        self.assertEqual(self.app.state()['lanes'], ['界面'])
        side = [m['text'] for m in self.app.messages(lane='界面')]
        self.assertEqual(side, ['附栏的话', '收到'])
        self.assertEqual([m['text'] for m in self.app.messages(lane='')], ['主栏的话', '收到'])
        everything = self.app.messages()
        self.assertEqual(len(everything), 4)
        self.assertEqual([m['lane'] for m in everything], ['', '', '界面', '界面'])
        found = self.chat.search_history('附栏')
        self.assertEqual(found[0]['lane'], '界面')
        lanes_said = [(k, d.get('lane')) for k, d in self.events if k in ('user', 'reply')]
        self.assertEqual(lanes_said, [('user', ''), ('reply', ''), ('user', '界面'), ('reply', '界面')])


class OldContainer(unittest.TestCase):
    def test_a_container_without_lanes_opens_with_everything_in_the_main_lane(self):
        with tempfile.TemporaryDirectory() as t:
            folder = pathlib.Path(t) / 'c'
            net = MemoryNet(folder)
            first = net.record('user', '旧的一句')
            net.close()
            db = sqlite3.connect(net.file)
            db.execute('DROP INDEX originals_lane')
            db.execute('ALTER TABLE originals DROP COLUMN lane')
            db.commit()
            db.close()
            net = MemoryNet(folder)
            try:
                self.assertEqual(chapters.lane_of(net, first), '')
                self.assertEqual(chapters.round_of(net, first), first)
            finally:
                net.close()


class ASideThreadStartsFromTheMain(LaneBase):
    """User 2026-12-14 (#11002, #11007, #11009): a new side thread borrows the main lane's background once, when it
    begins; its own chapters come first for the four slots and the length, and the borrowed ones step aside."""

    def book(self, lane, title, member='claude'):
        """One round in a lane, already a written chapter."""
        asked = self.say(lane, f'{title} 怎么办')
        self.say(lane, f'{title} 这样办', member=member)
        with self.net.lock:
            cur = self.net.db.execute("INSERT INTO chapters(title, outcome, first_round, last_round, rounds, written, created, updated) "
                                      "VALUES(?, '', ?, ?, 1, 1, '2026-12-14T10:00:00', '2026-12-14T10:00:00')", (title, asked, asked))
            self.net.db.execute('INSERT INTO chapter_rounds(chapter, round) VALUES(?, ?)', (cur.lastrowid, asked))
        return cur.lastrowid

    def side(self, lane='b', budget=3000):
        return chapters.context(self.net, 'claude', '', label, lane=lane, budget=budget)[0]

    def test_a_new_side_thread_gets_the_main_lanes_last_four_and_its_unwritten_words(self):
        for n in range(1, 6):
            self.book('', f'主栏事{n}')
        self.say('', '主栏刚定：先发安装包')
        self.say('', '好，我去打包', member='gpt')
        self.say('b', '附栏第一句')
        text = self.side()
        self.assertIn(lane_background.INTRO, text)
        self.assertNotIn('主栏事1', text)  # four slots: the newest four
        for n in range(2, 6):
            self.assertIn(f'主栏事{n}', text)
        self.assertLess(text.index(lane_background.INTRO), text.index(lane_background.SAID_INTRO))
        said = text.split(lane_background.SAID_INTRO)[1]
        self.assertIn('用户：主栏刚定：先发安装包', said)
        self.assertIn('GPT：好，我去打包', said)
        self.assertNotIn('附栏第一句', said)
        self.assertNotIn('主栏事5 这样办', said)  # already in a written chapter

    def test_its_own_chapters_take_the_slots_first_and_four_end_the_borrowing(self):
        for n in range(1, 5):
            self.book('', f'主栏事{n}')
        self.say('', '主栏没成章的话')
        for n in range(1, 5):
            self.book('b', f'附栏事{n}')
            text = self.side()
            borrowed = [m for m in range(1, 5) if f'主栏事{m}' in text]
            self.assertEqual(borrowed, list(range(n + 1, 5)))  # 4 - n left, the newest
            if borrowed:  # the main lane above, her own below
                self.assertLess(text.index(lane_background.INTRO), text.index(chapters.RECENT_INTRO))
        self.assertNotIn(lane_background.INTRO, text)
        self.assertNotIn(lane_background.SAID_INTRO, text)
        self.assertNotIn('主栏没成章的话', text)

    def test_the_main_lane_moving_on_does_not_change_a_side_thread_already_begun(self):
        self.book('', '发布新版')
        self.say('b', '测安装器')
        before = self.side()
        self.book('', '换个话题：做宣传片')
        self.say('', '宣传片先写脚本')
        self.assertEqual(self.side(), before)
        self.assertNotIn('宣传片', before)
        from memorynet import lanes
        lanes.close(self.net, 'b')  # closed and opened again: still what it had when it began
        self.say('b', '重开附栏')
        self.assertEqual(self.side(), before)

    def test_side_threads_side_by_side_each_keep_their_own_beginning(self):
        self.book('', '主栏甲')
        self.say('b', '附栏 b')
        self.side('b')
        self.book('', '主栏乙')
        self.say('c', '附栏 c')
        b, c = self.side('b'), self.side('c')
        self.assertNotIn('主栏乙', b)
        self.assertIn('主栏乙', c)
        self.book('b', '附栏 b 的事')  # one side thread's chapters are never another's background
        self.say('d', '附栏 d')
        self.assertNotIn('附栏 b 的事', self.side('d'))

    def test_the_main_lane_itself_is_as_before(self):
        self.book('', '主栏事')
        self.say('b', '附栏一句')
        text = chapters.context(self.net, 'claude', '', label)[0]
        self.assertTrue(text.startswith(chapters.RECENT_INTRO))
        self.assertNotIn(lane_background.INTRO, text)
        self.assertIsNone(self.net._meta('lane_background:'))  # nothing taken for the main lane

    def test_a_short_budget_keeps_her_own_and_drops_the_borrowed_oldest_first(self):
        for n in range(1, 4):
            self.book('', f'主栏事{n}' + '很长' * 30)
        self.say('b', '附栏一句')
        self.book('b', '附栏自己的事' + '很长' * 30)
        own = self.side().split(chapters.RECENT_INTRO)[1].strip()
        room = len(own) + 1 + len(chapters.line(self.net, 3, 'claude', label)) + 1  # her own and one borrowed
        text, _shown, left = chapters.context(self.net, 'claude', '', label, lane='b', budget=room)
        self.assertIn('附栏自己的事', text)
        self.assertIn('主栏事3', text)
        self.assertNotIn('主栏事1', text)
        self.assertEqual(left, 2)  # counted, never dropped in silence

    def test_what_she_may_not_see_is_not_borrowed(self):
        shut = self.say('', '这轮被收起来了')
        self.net.db.execute('INSERT INTO hidden_rounds(round) VALUES(?)', (shut,))
        later = self.say('', '用户说的话')
        self.net.record('ai', 'GPT 心里想的', member='gpt', session=chapters.PRIVATE)
        self.say('', '大家都看得到的回答', member='gpt')
        self.say('b', '附栏一句')
        text = self.side()
        self.assertIn('大家都看得到的回答', text)
        self.assertNotIn('GPT 心里想的', text)
        self.assertNotIn('这轮被收起来了', text)
        self.net.db.execute('INSERT INTO hidden_rounds(round) VALUES(?)', (later,))  # hidden since
        self.assertNotIn('用户说的话', self.side())

    def test_a_chapter_gone_since_is_left_out(self):
        gone = self.book('', '后来合并掉的')
        self.book('', '还在的')
        self.say('b', '附栏一句')
        self.side()
        with self.net.lock:
            self.net.db.execute('DELETE FROM chapters WHERE id=?', (gone,))
        text = self.side()
        self.assertNotIn('后来合并掉的', text)
        self.assertIn('还在的', text)

    def test_another_space_borrows_nothing_from_this_one(self):
        self.book('', '这个空间的事')
        self.say('b', '附栏一句')
        self.assertIn('这个空间的事', self.side())
        with tempfile.TemporaryDirectory() as t:
            other = MemoryNet(pathlib.Path(t) / 'c')
            try:
                other.record('user', '另一个空间的附栏', lane='b')
                self.assertEqual(chapters.context(other, 'claude', '', label, lane='b')[0], '')
            finally:
                other.close()

    def test_borrowed_chapters_are_not_listed_twice_and_the_groups_hold_chapters_only(self):
        main = self.book('', 'release plan')
        self.say('', 'unwritten words')
        self.say('b', 'side')
        chapters.open_chapters(self.net, 'claude', [main], label, lane='b')  # deliberate open, not an automatic search hit
        text = chapters.context(self.net, 'claude', 'release', label, lane='b', english=True)[0]
        self.assertEqual(text.count('release plan'), 1)  # lit by the side thread itself: its own, not borrowed
        self.assertNotIn('What the main thread was on', text)
        layout = {}
        chapters.context(self.net, 'claude', '', label, lane='b', draw_layout=layout)
        self.assertEqual([list(g) for _h, g in layout['chapter_groups']], [[main]])

    def rewrite(self, chapter, line):
        with self.net.lock:
            self.net.db.execute('UPDATE chapters SET title=?, line=? WHERE id=?', (line, line, chapter))

    def test_the_bookmark_as_it_read_when_the_side_thread_began(self):
        """GPT 12-14 ①: the main lane rewriting the same chapter's bookmark afterwards does not reach the side thread,
        nor does a rewrite between its first words and its first turn."""
        plan = self.book('', '主栏定案')
        self.rewrite(plan, 'PLAN_A')
        self.say('b', '附栏按方案 A 测')
        self.rewrite(plan, 'POST_FORK')  # before the side thread first asks for its memories
        text = self.side()
        self.assertIn('PLAN_A', text)
        self.assertNotIn('POST_FORK', text)
        self.rewrite(plan, 'PLAN_B')
        self.assertEqual(self.side(), text)

    def test_a_side_thread_from_before_borrows_nothing_but_still_finds(self):
        main = self.book('', '主栏旧事')
        self.say('b', '旧附栏')
        with self.net.lock:  # as if it began before there was a record of beginnings
            self.net.db.execute("DELETE FROM meta WHERE key='lane_background:b'")
        self.assertNotIn(lane_background.INTRO, self.side())
        self.say('b', '旧附栏又一句')
        self.assertIsNone(self.net._meta('lane_background:b'))  # never taken after the fact
        chapters.light(self.net, [main], lane='b')
        self.assertIn('主栏旧事', self.side())  # what it finds itself is still its own

    def test_a_borrowed_chapter_with_a_round_hidden_since_is_left_out_whole(self):
        one = self.book('', '单轮的事')
        two = self.book('', '两轮的事')
        later = self.say('', '两轮的事 第二轮')
        with self.net.lock:
            self.net.db.execute('UPDATE chapters SET rounds=2, written=2, last_round=? WHERE id=?', (later, two))
            self.net.db.execute('INSERT INTO chapter_rounds(chapter, round) VALUES(?, ?)', (two, later))
        self.say('b', '附栏一句')
        self.assertIn('单轮的事', self.side())
        self.assertIn('两轮的事', self.side())
        with self.net.lock:
            self.net.db.execute('INSERT INTO hidden_rounds(round) VALUES(?)', (one,))
            self.net.db.execute('INSERT INTO hidden_rounds(round) VALUES(?)', (later,))  # one of its two rounds
        text = self.side()
        self.assertNotIn('单轮的事', text)
        self.assertNotIn('两轮的事', text)

    def test_words_in_a_chapter_its_bookmark_did_not_take_yet_are_kept(self):
        """GPT 12-14 ③: rounds=2, written=1: the second round's decision is in no bookmark yet."""
        first = self.say('', '先讨论方案')
        self.say('', '方案讨论中', member='gpt')
        second = self.say('', 'DECISION_X 就这么定')
        self.say('', '好的 DECISION_X', member='gpt')
        with self.net.lock:
            cur = self.net.db.execute("INSERT INTO chapters(title, outcome, first_round, last_round, rounds, written, created, updated) "
                                      "VALUES('方案', '', ?, ?, 2, 1, '2026-12-14T10:00:00', '2026-12-14T10:00:00')", (first, second))
            self.net.db.executemany('INSERT INTO chapter_rounds(chapter, round) VALUES(?, ?)', [(cur.lastrowid, first), (cur.lastrowid, second)])
        self.say('', 'NEXT 下一步')
        self.say('b', '附栏一句')
        said = self.side().split(lane_background.SAID_INTRO)[1]
        self.assertIn('DECISION_X 就这么定', said)
        self.assertIn('好的 DECISION_X', said)
        self.assertIn('NEXT 下一步', said)
        self.assertNotIn('先讨论方案', said)  # in the bookmark already

    def test_a_late_reply_that_opened_the_chapter_again_is_kept(self):
        asked = self.say('', '这轮怎么做')
        self.say('', '这样做', member='claude')
        with self.net.lock:
            cur = self.net.db.execute("INSERT INTO chapters(title, outcome, first_round, last_round, rounds, written, created, updated) "
                                      "VALUES('做法', '', ?, ?, 1, 1, '2026-12-14T10:00:00', '2026-12-14T10:00:00')", (asked, asked))
            self.net.db.execute('INSERT INTO chapter_rounds(chapter, round) VALUES(?, ?)', (cur.lastrowid, asked))
        late = self.say('', 'LATE 我晚到的补充', member='gpt')
        self.assertEqual(self.builder.reopen(late), cur.lastrowid)
        self.say('b', '附栏一句')
        said = self.side().split(lane_background.SAID_INTRO)[1]
        self.assertIn('LATE 我晚到的补充', said)

    def test_what_the_side_thread_lit_itself_comes_before_the_borrowed(self):
        """GPT 12-14 ④: budget 400, the side thread lit chapter 1, the main lane has 2-5: 0.1.295 gave [1]."""
        for n in range(1, 6):
            self.book('', f'主栏事{n}' + '长' * 120)
        self.say('b', '附栏一句')
        chapters.light(self.net, [1], lane='b')
        text, shown, left = chapters.context(self.net, 'claude', '', label, lane='b', budget=400)
        self.assertIn(1, shown)
        self.assertEqual(text.count('主栏事1'), 1)
        self.assertLess(len(text), 400 + 200)
        self.assertGreater(left, 0)


if __name__ == '__main__':
    unittest.main()
