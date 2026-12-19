"""合作讨论: one speaking turn per selected member, on the existing handover path. Fake members only."""
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from tests import test_calls as fixtures
from tests.test_calls import Talking
from memorynet import chapters, memory_tools, modes, relay

ALL = ['codex', 'claude', 'gpt']


class DiscussPlanTests(unittest.TestCase):
    def plan(self, text, named=(), at=(), mode='discuss'):
        why = []
        return modes.plan(text, mode, ALL, list(named), [], why=why, at=list(at)) + (why[0],)

    def test_a_discuss_window_uses_the_selected_or_explicit_members(self):
        self.assertEqual(modes.MODES['discuss'], '合作讨论')
        self.assertNotIn('joint', modes.MODES)
        self.assertEqual(self.plan('存档用什么格式'), ('discuss', ALL, 'discuss'))
        self.assertEqual(self.plan('大家说说存档'), ('discuss', ALL, 'everyone'))
        self.assertEqual(self.plan('大家好'), ('discuss', ALL, 'everyone'))
        self.assertEqual(self.plan('GPT 和 Claude 商量一下', named=['gpt', 'claude']), ('discuss', ['gpt', 'claude'], 'named'))
        self.assertEqual(self.plan('@GPT 你看看', named=['gpt'], at=['gpt']), ('single', ['gpt'], 'named'))
        # talking to one member goes on here too (user decision 2026-11-19), until "大家"; words never pick it in another window
        self.assertEqual(modes.plan('嗯', 'discuss', ALL, [], [], talking_to='codex'), ('single', ['codex']))
        self.assertEqual(modes.plan('大家说说', 'discuss', ALL, [], [], talking_to='codex')[0], 'discuss')
        self.assertEqual(modes.plan('存档用什么格式', 'free', ALL, [], [])[0], 'separate')
        self.assertEqual(modes.plan('存档', 'discuss', ['codex'], [], []), ('discuss', ['codex']))

    def test_decision_requires_one_complete_card_outside_code(self):
        block = '<决定卡>{"定了什么":"用 SQLite","还没定什么":"","谁去做":[]}</决定卡>'
        rest, card = relay.take_decision('说明\n' + block)
        self.assertEqual((rest, card), ('说明', {'agreed': '用 SQLite', 'open': '', 'steps': []}))
        for reply in (block + block, '```\n' + block + '\n```', block.replace('[]', '{}'),
                      block.replace('[]', '[{"成员":"codex","做什么":true}]'), block.removesuffix('</决定卡>')):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                relay.take_decision(reply)

    def test_decision_items_keeps_legacy_prose_and_splits_only_bullet_lines(self):
        self.assertEqual(relay.decision_items(' - 同一种石材\r\n\r\n- 将边缘磨圆\n- <原话> '),
                         ['同一种石材', '将边缘磨圆', '<原话>'])
        for text in ('', '旧卡第一句。旧卡第二句。', '- 开头有条目\n下一行是散文', '-未分隔', '- '):
            with self.subTest(text=text):
                self.assertEqual(relay.decision_items(text), [])


class DiscussTests(unittest.TestCase):
    make = fixtures.AtTests.make

    def start(self, replies=None, busy=(), selected=ALL, lane=''):
        members = {m: Talking(m, reply=(replies or {}).get(m, f'{m} 说了一段')) for m in ALL}
        chat, events = self.make(members)
        held = threading.Event()
        chat.on_event = lambda kind, data: (events.append((kind, data)), held.set() if kind == 'call_held' else None)
        chat.set_mode('discuss')
        if selected:
            chat.select_discussion(lane, selected)
        for m in busy:
            chat.busy[m] = {'task': '正在忙'}
        return chat, events, held

    @staticmethod
    def spoke(events):
        return [d['member'] for k, d in events if k == 'reply']

    def test_each_selected_member_speaks_once_then_a_card_with_three_choices(self):
        chat, events, held = self.start(selected=['gpt', 'claude'])
        self.assertEqual(list(chat.send('存档用什么格式')), ['gpt'])
        self.assertTrue(held.wait(8))
        self.assertEqual(self.spoke(events), ['gpt', 'claude'])
        second = chat.members['claude'].prompts[0]
        self.assertIn('[讨论第 2 棒]', second)
        self.assertIn('存档用什么格式', second)
        self.assertIn('<讨论结束/>', second)
        self.assertIn('[讨论]', chat.members['gpt'].prompts[0])
        self.assertNotIn('叫你来接手', second)
        card = chat.held_call_cards()[0]
        self.assertEqual(card['reason'], '讨论停下')
        self.assertEqual([m['id'] for m in card['discuss']], ['gpt', 'claude'])
        self.assertIn('已经讨论了 2 棒', card['text'])
        held.clear()
        chat.resume_call(card['id'])
        self.assertTrue(held.wait(8))
        self.assertEqual(self.spoke(events)[2:], ['gpt', 'claude'])
        self.assertIn('[讨论第 1 棒]', chat.members['gpt'].prompts[1])
        self.assertEqual(chat.mode(), 'discuss')

    def test_no_one_speaks_twice_in_a_row_and_a_busy_one_is_skipped(self):
        chat, events, held = self.start(busy=['claude'])
        second = threading.Event()
        event = chat.on_event
        chat.on_event = lambda k, d: (event(k, d), second.set() if k == 'reply' and d['member'] == 'gpt' else None)
        chat.send('存档用什么格式')
        self.assertTrue(second.wait(5))
        self.assertEqual(self.spoke(events), ['codex', 'gpt'])
        with chat.busy_lock:
            del chat.busy['claude']
        self.assertTrue(held.wait(8))
        self.assertEqual(self.spoke(events), ['codex', 'gpt', 'claude'])

    def test_interjection_and_participant_edit_during_a_turn(self):
        chat, events, held = self.start(selected=['codex', 'claude'], lane='甲')
        chat.net.set_setting('recent_rounds', 0)
        opener = chat.members['codex']
        entered, release = threading.Event(), threading.Event()
        send = opener.send

        def blocked(*args, **kwargs):
            entered.set()
            if not release.wait(8):
                raise TimeoutError('等待测试放行')
            return send(*args, **kwargs)

        with patch.object(opener, 'send', side_effect=blocked), ThreadPoolExecutor() as pool:
            turn = pool.submit(chat.send, '议题：存档格式', lane='甲')
            try:
                self.assertTrue(entered.wait(5))
                self.assertTrue(chat.preview('新议题', lane='乙')['pick_discussion'])
                with self.assertRaisesRegex(ValueError, '请先选择'):
                    chat.send('新议题', lane='乙')
                chat.net.record('user', '乙栏里说的事', lane='乙')
                since = chat.discussion_state()['甲']['since']
                chat.select_discussion('甲', ['codex', 'gpt'], since)
                self.assertEqual(chat.send('插话：请保留原始时间戳。', lane='甲'), {})
                self.assertEqual([(d['way'], d['invited']) for k, d in events if k == 'user'],
                                 [('discuss', ['codex']), ('discussion_interjection', [])])
                self.assertIn('下一位接棒时会看到', [d['route'] for k, d in events if k == 'user'][-1])
            finally:
                release.set()
            self.assertEqual(list(turn.result(8)), ['codex'])
        self.assertTrue(held.wait(8))
        self.assertEqual(self.spoke(events), ['codex', 'gpt'])
        self.assertFalse(chat.members['claude'].prompts)
        prompt = chat.members['gpt'].prompts[0]
        self.assertIn('插话：请保留原始时间戳。', prompt)
        self.assertNotIn('乙栏里说的事', prompt)
        self.assertEqual(chat.held_call_cards()[0]['lane'], '甲')
        self.assertEqual([n['kind'] for n in chat.notices(lane='甲') if n['kind'] == 'discussion_held'], ['discussion_held'])
        self.assertFalse(any(n['kind'] == 'discussion_held' for n in chat.notices(lane='乙')))

    def test_sending_at_a_paused_card_closes_it_and_starts_a_new_discussion(self):
        chat, events, held = self.start(selected=['gpt', 'claude'], lane='甲')
        chat.send('存档用什么格式', lane='甲')
        self.assertTrue(held.wait(8))
        old = chat.held_call_cards()[0]
        text = '那就用 SQLite 吧，大家觉得呢'
        self.assertEqual(chat.preview(text, lane='甲')['parts']['names'], [chat.label('gpt'), chat.label('claude')])
        held.clear()
        self.assertEqual(list(chat.send(text, lane='甲')), ['gpt'])
        self.assertTrue(held.wait(8))
        self.assertEqual(self.spoke(events), ['gpt', 'claude', 'gpt', 'claude'])
        self.assertIn(text, chat.members['claude'].prompts[-1])
        new, = chat.held_call_cards()
        self.assertNotEqual(new['discussion_since'], old['discussion_since'])
        self.assertIn(('call_resumed', {'id': old['id'], 'to': None, 'ended': True}), events)

    def test_single_at_is_dispatched_during_a_turn_and_at_a_paused_card(self):
        chat, events, held = self.start(selected=['gpt', 'claude'], lane='甲')
        opener = chat.members['gpt']
        entered, release = threading.Event(), threading.Event()
        send = opener.send

        def blocked(*args, **kwargs):
            entered.set()
            if not release.wait(8):
                raise TimeoutError('等待测试放行')
            return send(*args, **kwargs)

        with patch.object(opener, 'send', side_effect=blocked), ThreadPoolExecutor() as pool:
            turn = pool.submit(chat.send, '存档用什么格式', lane='甲')
            try:
                self.assertTrue(entered.wait(5))
                since = chat.discussion_state()['甲']['since']
                text = '@Codex 你单独看看'
                self.assertEqual(chat.preview(text, lane='甲')['parts']['names'], [chat.label('codex')])
                self.assertEqual(list(chat.send(text, lane='甲')), ['codex'])
                self.assertEqual(chat.discussion_state()['甲']['since'], since)
            finally:
                release.set()
            self.assertEqual(list(turn.result(8)), ['gpt'])
        self.assertTrue(held.wait(8))
        self.assertEqual(list(chat.send('@Codex 再单独看一下', lane='甲')), ['codex'])
        self.assertEqual(self.spoke(events), ['codex', 'gpt', 'claude', 'codex'])
        self.assertEqual(chat.held_call_cards(), [])
        self.assertNotIn('甲', chat.discussion_state())
        self.assertTrue(chat.preview('大家谈新议题', lane='甲')['pick_discussion'])

    def test_each_legacy_setting_keeps_the_previous_picker_defaults(self):
        chat, events, held = self.start(selected=[])
        for old in ('joint', 'discuss'):
            with self.subTest(mode=old):
                chat.net._set_meta('mode', old)
                chat.net._set_meta('joint_members', '["gpt", "claude"]')
                self.assertEqual(chat.mode(), 'discuss')
                self.assertEqual(chat.net._meta('mode'), 'discuss')
                self.assertEqual(chat.joint_members(), ['gpt', 'claude'])
                self.assertTrue(chat.preview('没有点名')['pick_discussion'])
        with self.assertRaisesRegex(ValueError, '至少选择一位'):
            chat.select_discussion('', [])
        self.assertEqual(list(chat.send('GPT 和 Codex 商量一下')), ['gpt'])
        self.assertTrue(held.wait(8))
        self.assertEqual(self.spoke(events), ['gpt', 'codex'])
        self.assertEqual(chat.joint_members(), ['gpt', 'claude'])

    def test_only_the_mark_ends_it_early(self):
        chat, events, held = self.start({'claude': '就这么定。<讨论结束/>'})
        chat.send('存档用什么格式')
        self.assertTrue(held.wait(8))
        self.assertEqual(self.spoke(events), ['codex', 'claude'])
        said = [d['text'] for k, d in events if k == 'reply']
        self.assertNotIn('讨论结束', said[1])  # the mark is taken out of what the user sees
        self.assertIn('claude 说可以结束了', chat.held_call_cards()[0]['text'])
        # words alone never end it
        chat2, events2, held2 = self.start({'codex': '我觉得可以结束了。'})
        chat2.send('存档用什么格式')
        self.assertTrue(held2.wait(8))
        self.assertEqual(len(self.spoke(events2)), len(ALL))

    def test_end_and_conclusion_from_the_card(self):
        chat, events, held = self.start()
        chat.send('存档用什么格式')
        self.assertTrue(held.wait(8))
        card = chat.held_call_cards()[0]
        with self.assertRaises(ValueError):
            chat.resume_call(card['id'], 'conclude', 'nobody')
        chat.members['gpt'].reply = (
            '<决定卡>{"定了什么":"- 用 SQLite","还没定什么":"- codex 仍想先用 JSON","谁去做":[]}</决定卡>')
        done = threading.Event()
        chat.on_event = lambda kind, data: (events.append((kind, data)),
                                            done.set() if kind == 'reply' and data['member'] == 'gpt' else None)
        chat.resume_call(card['id'], 'conclude', 'gpt')
        self.assertTrue(done.wait(8))
        conclusion = chat.members['gpt'].prompts[-1]
        self.assertIn('[讨论结论]', conclusion)
        self.assertIn('分歧照原样列出', conclusion)
        self.assertIn('每件事单独一行，每行以「- 」开头', conclusion)
        self.assertIn(r'\n- 第二件已定的事', conclusion)
        self.assertNotIn('[讨论第', conclusion)
        self.assertEqual(chat.held_call_cards(), [])
        with chat.busy_lock:
            workers = list(chat.call_workers)
        for worker in workers:
            worker.join(5)
        self.assertEqual(chat.mode(), 'auto')
        self.assertFalse(chat.preview('新消息').get('pick_discussion'))
        self.assertTrue(any(k == 'discussion' and d['state'] is None and d.get('mode') == 'auto' for k, d in events))
        # 结束: nothing more is sent
        chat2, events2, held2 = self.start()
        chat2.send('存档用什么格式')
        self.assertTrue(held2.wait(8))
        card = chat2.held_call_cards()[0]
        asked = sum(len(m.prompts) for m in chat2.members.values())
        chat2.resume_call(card['id'], 'end')
        self.assertEqual(chat2.held_call_cards(), [])
        self.assertIn(('call_resumed', True), [(k, d.get('ended')) for k, d in events2])
        self.assertEqual(sum(len(m.prompts) for m in chat2.members.values()), asked)
        self.assertEqual(chat2.mode(), 'auto')
        self.assertFalse(chat2.preview('新消息').get('pick_discussion'))

    def test_invalid_decision_can_be_rewritten_by_another_member_in_the_same_discussion(self):
        chat, events, held = self.start(selected=['gpt', 'claude'], lane='甲')
        chat.send('石阶用什么材料', lane='甲')
        self.assertTrue(held.wait(8))
        paused, = chat.held_call_cards()
        chat.members['gpt'].reply = '<决定卡>写错格式了</决定卡>'
        held.clear()
        chat.resume_call(paused['id'], 'conclude', 'gpt')
        self.assertTrue(held.wait(8), events)
        retry, = chat.held_call_cards()
        self.assertEqual(retry['reason'], '这次没生成决定卡')
        self.assertTrue(retry['retry_decision'])
        self.assertEqual((retry['lane'], retry['discussion_since']), ('甲', paused['discussion_since']))
        self.assertNotIn('甲', chat.discussion_state())
        self.assertEqual(chat.mode(), 'auto')
        self.assertEqual(chat.history_page('joint', lane='甲'), [])
        with self.assertRaises(ValueError):
            chat.resume_call(retry['id'], 'continue')
        with self.assertRaises(ValueError):
            chat.resume_call(retry['id'], 'conclude', 'codex')
        self.assertEqual(chat.held_call_cards(), [retry])

        chat.net.record('user', '下一场才讨论花架', lane='甲')
        chat.set_mode('discuss')
        chat.select_discussion('甲', ['codex'])
        pending = chat.discussion_state()['甲']
        chat.members['claude'].reply = (
            r'<决定卡>{"定了什么":"- 石材\n- 磨圆","还没定什么":"- 颜色\n- 坐高","谁去做":[]}</决定卡>')
        done = threading.Event()
        chat.on_event = lambda kind, data: (events.append((kind, data)),
                                           done.set() if kind == 'reply' and 'decision' in data else None)
        chat.resume_call(retry['id'], 'conclude', 'claude')
        with self.assertRaises(ValueError):
            chat.resume_call(retry['id'], 'conclude', 'gpt')
        self.assertTrue(done.wait(8), events)
        for worker in list(chat.call_workers):
            worker.join(5)
        self.assertEqual(chat.held_call_cards(), [])
        self.assertEqual(chat.discussion_state()['甲'], pending)
        original, = chat.history_page('joint', lane='甲')
        self.assertEqual(original['decision']['agreed_items'], ['石材', '磨圆'])
        self.assertEqual(original['decision']['open_items'], ['颜色', '坐高'])
        self.assertIn('- 颜色\n- 坐高', original['text'])
        prompt = chat.members['claude'].prompts[-1]
        self.assertIn('石阶用什么材料', prompt)
        self.assertIn('gpt 说了一段', prompt)
        self.assertNotIn('下一场才讨论花架', prompt)
        self.assertNotIn('写错格式了', prompt)

    def test_decision_call_error_also_leaves_a_retry_card(self):
        chat, events, held = self.start(selected=['gpt', 'claude'])
        chat.send('石阶用什么材料')
        self.assertTrue(held.wait(8))
        paused, = chat.held_call_cards()
        held.clear()
        with patch.object(chat, '_timed', return_value={'error': '模拟连接失败'}):
            chat.resume_call(paused['id'], 'conclude', 'gpt')
            self.assertTrue(held.wait(8), events)
        retry, = chat.held_call_cards()
        self.assertTrue(retry['retry_decision'])
        self.assertEqual(retry['discussion_since'], paused['discussion_since'])
        self.assertFalse(chat.history_page('joint'))

    def test_decision_uses_history_memory_and_the_existing_relay_approval(self):
        chat, events, held = self.start(selected=['gpt', 'claude'], lane='甲')
        chat.send('存档用什么格式', lane='甲')
        self.assertTrue(held.wait(8))
        paused = chat.held_call_cards()[0]
        card = {'定了什么': '保留蓝鹊快照', '还没定什么': 'Claude 想用 JSON，GPT 想用 SQLite',
                '谁去做': [{'编号': '核对', '成员': 'gpt', '做什么': '核对清单，两条都能打开',
                           '验收人': 'claude', '只读': True}]}
        chat.members['gpt'].reply = '<决定卡>' + json.dumps(card, ensure_ascii=False) + '</决定卡>' + (
            '<交给>{"成员":"codex","做什么":"不等确认就做"}</交给>')
        done = threading.Event()
        chat.on_event = lambda kind, data: (events.append((kind, data)),
                                           done.set() if kind == 'reply' and 'decision' in data else None)
        chat.resume_call(paused['id'], 'conclude', 'gpt')
        self.assertTrue(done.wait(8), events)
        for worker in list(chat.call_workers):
            worker.join(5)
        decision = next(data for kind, data in events if kind == 'reply' and 'decision' in data)
        original = decision['id']
        self.assertEqual(decision['session'], 'decision')
        self.assertEqual(decision['decision']['agreed'], '保留蓝鹊快照')
        self.assertEqual(decision['decision']['agreed_items'], [])
        self.assertEqual(decision['decision']['open_items'], [])
        self.assertNotIn('<决定卡>', decision['text'])
        self.assertFalse(chat.build_request_cards())
        self.assertFalse(chat.members['codex'].prompts)
        self.assertFalse(any(step for run in chat.relay.state['runs'].values() for step in run['steps']))

        old = chat.net.record('ai', '另一份蓝鹊快照', member='claude', session='joint')
        chat.net.record('ai', '普通蓝鹊快照', member='claude')
        self.assertEqual([i['id'] for i in chat.history_page('joint')], [old, original])
        self.assertEqual([i['id'] for i in chat.history_page('joint', lane='甲')], [original])
        self.assertEqual([i['id'] for i in chat.search_history('蓝鹊快照', 'joint')], [old, original])
        chapters.index_originals(chat.net)
        request, problems = memory_tools.request_for('memory_search', {'query': '蓝鹊快照'})
        self.assertIn(f'原话 #{original}（gpt（决定卡））', chat.fulfil('claude', request, problems, 1))
        chapter_words = chat.caretaker.chapters.compact([paused['discussion_since']])
        self.assertIn('Claude 想用 JSON，GPT 想用 SQLite', chapter_words)
        self.assertIn('核对清单，两条都能打开', chapter_words)

        self.assertTrue(chat.answer_decision(original, 'confirm')['confirmed'])
        self.assertFalse(chat.build_request_cards())
        with self.assertRaises(ValueError):
            chat.answer_decision(old, 'convert')
        self.assertTrue(chat.answer_decision(original, 'convert')['converted'])
        [plan] = chat.build_request_cards()
        self.assertEqual((plan['team_plan'], plan['reply_id'], plan['lane']), (True, original, '甲'))
        chat.answer_decision(original, 'convert')
        self.assertEqual(chat.build_request_cards(), [plan])
        self.assertFalse(chat.relay.state['runs'])
        self.assertTrue(chat.search_history('蓝鹊快照', 'joint')[-1]['decision']['confirmed'])
        chat.answer_build(plan['id'], False)
        self.assertFalse(chat.relay.state['runs'])

    def test_exiting_one_lane_keeps_the_paused_discussion_in_the_other(self):
        chat, events, held = self.start(selected=['gpt'], lane='甲')
        chat.select_discussion('乙', ['claude'])
        chat.send('甲的议题', lane='甲')
        self.assertTrue(held.wait(8))
        held.clear()
        chat.send('乙的议题', lane='乙')
        self.assertTrue(held.wait(8))
        since = chat.discussion_state()['甲']['since']
        self.assertEqual(chat.leave_discussion('甲', since), 'auto')
        self.assertEqual(chat.mode('甲'), 'auto')
        self.assertEqual(chat.mode('乙'), 'discuss')
        self.assertNotIn('甲', chat.discussion_state())
        self.assertEqual([card['lane'] for card in chat.held_call_cards()], ['乙'])
        held.clear()
        chat.send('补充乙的议题', lane='乙')
        self.assertTrue(held.wait(8))
        self.assertEqual(self.spoke(events), ['gpt', 'claude', 'claude'])

    def test_an_ordinary_held_call_has_only_its_one_choice(self):
        chat, events, held = self.start()
        chat._hold_call('codex', 'claude', '复核', chat.CALL_CHAIN + 1)
        card = chat.held_call_cards()[0]
        self.assertNotIn('discuss', card)
        with self.assertRaises(ValueError):
            chat.resume_call(card['id'], 'end')


if __name__ == '__main__':
    unittest.main()
