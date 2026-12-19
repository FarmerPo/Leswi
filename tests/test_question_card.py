"""Question cards through the member reply, window action and reopened history."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time
import unittest
from unittest.mock import patch

from memorynet.notes import hide_internals, take_question_card, visible_part
from tests import test_two_rooms


QUESTIONS = [
    {'问': '第一个问题？', '选项': ['甲', '等 Claude 决定'], '多选': False},
    {'问': '第二个问题？', '选项': ['丙', '丁', '戊'], '多选': True},
]
ANSWERS = [{'choices': [1]}, {'choices': [3, 0], 'other': '我选 @Claude\n再补一句'}]


def block(questions=QUESTIONS):
    return '<答题卡>' + json.dumps({'题': questions}, ensure_ascii=False) + '</答题卡>'


class QuestionCardTests(unittest.TestCase):
    def test_only_complete_valid_cards_are_used_and_streamed_syntax_stays_hidden(self):
        raw = block()
        shown, questions = take_question_card('请选。\n' + raw + '\n后话。')
        self.assertEqual(shown, '请选。\n\n后话。')
        self.assertEqual(questions[1], {'question': '第二个问题？', 'options': ['丙', '丁', '戊'], 'multiple': True})
        for end in range(len(raw) + 1):
            self.assertEqual(visible_part('请选。\n' + raw[:end]), '请选。')
        for invalid in (
            raw + raw, block([]), block(QUESTIONS * 3), block([{'问': '甲', '选项': ['甲', 1]}]),
            block([dict(QUESTIONS[0], 多选=1)]), block([dict(QUESTIONS[0], 选项=['甲', ' 甲 '])]),
            '<答题卡>错误文字', '<答题卡 {没有右尖括号', '<答题卡>{"没写完":</答题卡>', '<答题',
            '<答题卡/>错误文字', '</答题卡/>',
        ):
            with self.subTest(invalid=invalid):
                self.assertEqual(take_question_card('正文\n' + invalid), ('正文', None))
                self.assertEqual(hide_internals('正文\n' + invalid), '正文')
                self.assertEqual(visible_part('正文\n' + invalid), '正文')
        quoted = block([dict(QUESTIONS[0], 问='原文是 </答题卡> 吗？')])
        self.assertEqual(take_question_card(quoted)[1][0]['question'], '原文是 </答题卡> 吗？')
        for code in (f'`{raw}`', f'```json\n{raw}\n```'):
            self.assertEqual(take_question_card(code), (code, None))
            self.assertEqual(hide_internals(code), code)

    def setUp(self):
        self.rooms = test_two_rooms.TwoRoomsTests()
        self.rooms.setUp()
        self.rooms.gate.set()
        self.addCleanup(self.rooms.doCleanups)

    def card(self, room, member, lane=''):
        result = room.send('给我选项', targets=[member], lane=lane)[member]
        self.assertEqual(result['text'], '请选。')
        return result['id']

    def read_card(self, room, original):
        return next(item['question_card'] for item in room.history_page() if item['id'] == original)

    def wait_for_delivery(self, room):
        deadline = time.monotonic() + 5
        while room.space_holds and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(room.space_holds, 0)

    def test_returns_exact_structured_answers_only_to_author_and_reopens_both_states(self):
        work, app, events = self.rooms.open()
        with patch.object(work.members['deepseek'], 'send', return_value='请选。' + block()) as sent:
            answered = self.card(work, 'deepseek')
            unanswered = self.card(work, 'deepseek', '另一条线')
        self.assertIn('闲聊时不用', str(sent.call_args.args[0]))
        self.assertEqual(self.read_card(work, answered)['state'], 'open')
        self.assertEqual(next(d['question_card']['state'] for k, d in events
                              if k == 'reply' and d['id'] == answered), 'open')
        def answer(answers):
            return app.window_action('question_answer', {'space': work.space_id, 'id': answered, 'answers': answers})
        for invalid in ([{'choices': [0, 1]}, ANSWERS[1]], [ANSWERS[0], {'choices': [3]}],
                        [ANSWERS[0], {'choices': [True]}], [ANSWERS[0], {'choices': [0], 'other': '漏选其他'}]):
            with self.assertRaises(ValueError):
                answer(invalid)
        with (patch.object(work.members['claude'], 'send') as other,
              patch.object(work.members['deepseek'], 'send', return_value='收到。') as author,
              ThreadPoolExecutor(max_workers=2) as pool):
            first, second = list(pool.map(answer, [ANSWERS, ANSWERS]))
            self.wait_for_delivery(work)
        self.assertEqual(first, second)
        author.assert_called_once()
        other.assert_not_called()
        payload = str(author.call_args.args[0]).split('[答题卡回传]', 1)[1].split('\n', 1)[1].splitlines()[0]
        self.assertEqual(json.loads(payload), [
            {**QUESTIONS[0], '选了': ['等 Claude 决定']},
            {**QUESTIONS[1], '选了': ['丙', '其他，我自己说'], '其他': ANSWERS[1]['other']},
        ])
        messages = [d for k, d in events if k == 'user' and d.get('card_reply')]
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]['text'], '答：第一个问题？ → 选了等 Claude 决定\n答：第二个问题？ → 选了丙、其他，我自己说（我选 @Claude\n再补一句）')
        self.assertEqual(messages[0]['invited'], ['deepseek'])
        self.assertEqual(first['answers'], [{'choices': [1], 'other': ''}, {'choices': [0, 3], 'other': ANSWERS[1]['other']}])
        work.close()
        work, _, _ = self.rooms.open()
        self.assertEqual(self.read_card(work, answered), first)
        self.assertEqual(self.read_card(work, unanswered)['state'], 'open')
        with patch.object(work.members['deepseek'], 'send', return_value='收到。'):
            self.assertEqual(work.answer_question_card(unanswered, ANSWERS)['state'], 'answered')
            self.wait_for_delivery(work)

    def test_new_user_message_expires_a_card_in_its_lane_including_a_late_reply(self):
        work, _, _ = self.rooms.open()
        member = 'deepseek'
        with patch.object(work.members[member], 'send', return_value='请选。' + block()):
            old = self.card(work, member)
            current = self.card(work, member)
        self.assertEqual(work.answer_question_card(old, ANSWERS)['state'], 'expired')
        self.assertEqual(self.read_card(work, current)['state'], 'open')
        past = work.net.care_recent_originals(1)[-1]
        work.net.record('user', '来一条新消息')
        late = work._finish(member, {'reply': '迟到的答复。' + block()}, past)['id']
        self.assertEqual(self.read_card(work, late)['state'], 'expired')

    def test_work_single_uses_the_same_card_and_user_written_tags_stay_plain(self):
        work, app, _ = self.rooms.open()
        space = work.spaces.create('一人的工作区', excluded_work_members=['claude'])
        app.switch_to(space['id'])
        room = app.view
        self.assertEqual(set(room.members), {'deepseek'})
        option = '原样保留 <取图>{"图":["图1-1"]}</取图>'
        reply = '请选。' + block([dict(QUESTIONS[0], 选项=[option, '不选'])])
        with patch.object(room.members['deepseek'], 'send', return_value=reply) as sent:
            original = self.card(room, 'deepseek')
        sent.assert_called_once()
        self.assertEqual(self.read_card(room, original)['questions'][0]['options'][0], option)
        with patch.object(room.members['deepseek'], 'send', return_value='收到。'):
            state = app.window_action('question_answer', {'space': room.space_id, 'id': original, 'answers': [{'choices': [0]}]})
            self.assertEqual(state['state'], 'answered')
            self.wait_for_delivery(room)
            room.send(block(), targets=['deepseek'])
        user = next(item for item in room.history_page() if item['member'] is None)
        self.assertEqual(user['text'], block())
        self.assertNotIn('question_card', user)

    def test_busy_author_gets_the_card_response_from_the_existing_queue(self):
        work, _, events = self.rooms.open()
        member = work.members['deepseek']
        with patch.object(member, 'send', return_value='请选。' + block()):
            original = self.card(work, 'deepseek')
        entered, release = threading.Event(), threading.Event()

        def send(prompt, *_args, **_kwargs):
            if prompt.user == '别的附栏先忙一下':
                entered.set()
                if not release.wait(5):
                    raise RuntimeError('Test did not release the fake member')
            return '收到。'

        with patch.object(member, 'send', side_effect=send) as sent, ThreadPoolExecutor(max_workers=1) as pool:
            busy = pool.submit(work.send, '别的附栏先忙一下', targets=['deepseek'], lane='并行附栏')
            try:
                self.assertTrue(entered.wait(5))
                state = work.answer_question_card(original, ANSWERS)
                self.assertEqual(state['state'], 'answered')
                sent.assert_called_once()
                self.assertTrue(any(k == 'busy' and d.get('queued') == ['deepseek'] for k, d in events))
            finally:
                release.set()
            busy.result(timeout=5)
            self.wait_for_delivery(work)
        self.assertEqual(sent.call_count, 2)
        self.assertIn('[答题卡回传]', sent.call_args.args[0].user)

    def test_companion_single_hides_cards_even_in_developer_mode(self):
        work, app, events = self.rooms.open()
        room = work.sibling
        app.switch_to(room.space_id)
        app.act('companion_features', {'name': 'instant_reply', 'on': True})
        room.net.set_setting('dev_mode', 1)
        with patch.object(work.work_members['deepseek'], 'send', return_value='请选。' + block()) as companion:
            original = self.card(room, 'dafeiyu')
        self.assertNotIn('闲聊时不用', str(companion.call_args.args[0]))
        self.assertNotIn('question_card', room.net.care_original(original))
        self.assertNotIn('question_card', room.history_page()[0])
        self.assertEqual([d['text'] for k, d in events if k == 'reply' and d['id'] == original], ['请选。'])
        with self.assertRaisesRegex(ValueError, '找不到'):
            app.window_action('question_answer', {'space': room.space_id, 'id': original, 'answers': ANSWERS})

    def test_companion_group_can_ask_and_receive_a_card(self):
        work, app, _ = self.rooms.open()
        self.rooms.add_companion(app, 'nuomi', '糯米')
        member = 'dafeiyu'
        space = work.spaces.create('陪伴群', 'life', life='group', members=[member, 'nuomi'])
        app.switch_to(space['id'])
        room = app.view
        base = work.work_members['deepseek']
        with patch.object(base, 'send', return_value='请选。' + block()) as sent:
            original = self.card(room, member)
        self.assertIn('闲聊时不用', str(sent.call_args.args[0]))
        with patch.object(base, 'send', return_value='收到。') as sent:
            state = app.window_action('question_answer', {'space': room.space_id, 'id': original, 'answers': ANSWERS})
            self.assertEqual(state['state'], 'answered')
            self.wait_for_delivery(room)
        sent.assert_called_once()
        self.assertIn('[答题卡回传]', str(sent.call_args.args[0]))
