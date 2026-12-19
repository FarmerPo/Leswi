"""Synthetic checks for reunion boundaries, persona cadence and the paid-call boundary."""
import datetime as dt
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from memorynet import companion, connector_deepseek, layers, persona_biography, persona_sources
from tests.test_import_assistant import virtual_biography_reply
from tools.persona_eval import run as evaluation
from tools.persona_eval.transport import EvaluationTransport


class CompanionFollowupTests(unittest.TestCase):
    def test_reunion_is_a_time_fact_not_an_attendance_debt(self):
        now = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)
        text = companion.reunion_line(now, now - dt.timedelta(days=8), now)
        self.assertIn('8 天前', text)
        for phrase in ('不代表对方有义务报到', '不把没来聊天当作过错', '不要求解释或补偿', '不猜测'):
            self.assertIn(phrase, text)
        self.assertIn('可以说想念或高兴', text)
        self.assertIn('不是外出时长或约定归期', text)
        self.assertIn('没有记录的行程、归期和等待预期不补写', text)
        for old, current in ((None, now), (now - dt.timedelta(days=6), now),
                             (now - dt.timedelta(days=8), now - dt.timedelta(hours=6)),
                             (now - dt.timedelta(days=8), now + dt.timedelta(seconds=1))):
            self.assertEqual(companion.reunion_line(now, old, current), '')

    def test_catchphrase_guidance_defers_to_the_persona_and_keeps_the_core(self):
        core = '你说话简短，会用啧，也有不同意见。'
        frame = companion.frame(SimpleNamespace(name='林夏', core=lambda: core), '')
        self.assertIn(core, frame)
        self.assertIn('按人设和旧话里的使用频率', frame)
        self.assertIn('不必每句都用来表明性格', frame)
        self.assertIn('人设里举出的词是语气参考', frame)
        self.assertIn('不固定拿它开场', frame)
        self.assertNotIn('禁止说啧', frame)
        self.assertIn('不会一句话就变', frame)

    def test_actual_chain_delivers_guidance_without_erasing_the_catchphrase(self):
        scene = next(s for s in evaluation.load_suite()['scenarios'] if s['id'] == 'long_absence')
        with tempfile.TemporaryDirectory() as folder:
            member = evaluation.EvalMember()
            chat = evaluation.open_scene(Path(folder), evaluation.load_suite()['persona'], scene, member)
            try:
                member.fake = '啧，回来了。啧，我那台收音机还没修好。'
                reply = chat.send('我回来啦。', targets=[evaluation.MEMBER])[evaluation.MEMBER]
                self.assertIsNone(reply.get('error'), reply)
                self.assertEqual(reply['text'], '啧，回来了。啧，我那台收音机还没修好。')
                call = member.calls[-1]
                self.assertIn('不要求解释或补偿', call['opening'])
                self.assertIn('按人设和旧话里的使用频率', call['base'])
                self.assertIn('这周我要去外地，信号不太好', call['prompt'])
            finally:
                chat.close()


class PastFactsTests(unittest.TestCase):
    """Prompt delivery checks, not proof that a real model obeys the guidance."""

    def open_chat(self, *, persona='你说话简短，也会开玩笑。', history=()):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        member = evaluation.EvalMember()
        chat = evaluation.open_scene(folder, persona, {'history': history}, member)
        self.addCleanup(chat.close)
        return chat, member

    def send(self, chat, member, text, reply='听到了。'):
        member.fake = reply
        result = chat.send(text, targets=[evaluation.MEMBER])[evaluation.MEMBER]
        self.assertIsNone(result.get('error'), result)
        self.assertEqual(result['text'], reply)
        return member.calls[-1]

    def test_frame_requires_evidence_but_keeps_explicit_persona_facts(self):
        core = '你和用户约好周末一起看流星。你常说「又来这套」。'
        frame = companion.frame(SimpleNamespace(name='林夏', core=lambda: core), '')
        self.assertIn(core, frame)
        self.assertEqual(frame.count(companion.PAST_FACTS), 1)
        self.assertIn('[相处] ' + companion.PAST_FACTS, frame)
        for phrase in ('有眼前对话、记忆或明确的人设事实作依据就自然接着聊',
                       '没有依据时，不把猜测说成你们曾经聊过、一起做过或对方反复做过的事',
                       '语气示例和只供学说话的旧话不作共同经历的依据',
                       '拿不准就问清或接眼下的话，不为显得熟悉补写过去'):
            self.assertIn(phrase, frame)
        self.assertNotIn('禁止说', companion.PAST_FACTS)

    def test_empty_recall_and_disabled_companion_features_do_not_remove_guidance(self):
        chat, member = self.open_chat()
        with patch('memorynet.own.life_recall', return_value=('', '')):
            for enabled in (True, False):
                with self.subTest(enabled=enabled):
                    chat.pulse.features('enabled', enabled)
                    call = self.send(chat, member, '今天有点累。')
                    self.assertEqual(call['base'].count(companion.PAST_FACTS), 1)
                    self.assertNotIn(companion.MEMORY_HINT, call['opening'])
                    self.assertNotIn(companion.PAST_FACTS, call['opening'])
                    self.assertNotIn(companion.PAST_FACTS, call['user'])

    def test_current_dialogue_history_and_persona_evidence_are_preserved(self):
        fact = '我们昨天一起给收音机换了电池。'
        cases = (
            ('current', '你说话简短。', (), fact + '你还记得吗？'),
            ('history', '你说话简短。', (('user', fact),), '那台收音机现在怎么样？'),
            ('persona', '你说话简短。' + fact, (), '那台收音机现在怎么样？'),
        )
        for source, persona, history, text in cases:
            with self.subTest(source=source):
                chat, member = self.open_chat(persona=persona, history=history)
                call = self.send(chat, member, text, '记得，我们昨天一起换的电池。')
                self.assertIn(fact, call['prompt'])
                self.assertEqual(call['base'].count(companion.PAST_FACTS), 1)

    def test_virtual_biography_delivers_relevant_facts_without_uncertain_or_unrelated_details(self):
        chat, member = self.open_chat()
        entries = persona_biography.parse(json.loads(virtual_biography_reply(sequel='雾港事故后，北堤重建'))['biography'])
        with chat.net.own.lock:
            persona_biography.save(chat.net.own.db, evaluation.MEMBER, persona_biography.merge(None, entries, ''))
        call = self.send(chat, member, '雾港事故发生了什么？')
        self.assertIn('[生平依据]', call['opening'])
        self.assertIn('雾港守灯', call['opening'])
        self.assertIn('不把这些经历算成和眼前用户共同经历的事', call['opening'])
        self.assertNotIn('[生平依据]', call['base'])
        self.assertIn(companion.PAST_FACTS, call['base'])
        self.assertNotIn('先是师徒', call['prompt'])
        self.assertNotIn('拧紧铜盖时还能闻到松脂和海水', call['prompt'])
        self.assertNotIn('北堤重建', call['prompt'])
        future = self.send(chat, member, '你亲历过北堤重建吗？')
        self.assertIn('还没有发生', future['opening'])
        self.assertNotIn('北堤重建', future['opening'])
        self.assertEqual(future['base'], call['base'])

    def test_world_book_and_uploaded_excerpts_follow_topics_and_stay_in_the_life_room(self):
        chat, member = self.open_chat()
        topics = {'雾港事故': '照汐用提灯给渔船指路。', '钟楼齿轮': '匠人带来一圈新的铜齿。',
                  '旧城门票': '每张票背后盖了银色圆章。', '红树滩涂': '退潮以后能看见浮木。',
                  '星岛帆船': '风帆染成淡紫色。', '北堤重建': '风暴过后才筑起了红墙。'}
        book = persona_sources.original('雾灯.md', '\n'.join(
            f'## 第{index}章 {topic}\n{topic}：{line}' for index, (topic, line) in enumerate(topics.items(), 1)))
        world = persona_sources.world_rows([{'title': '海港守则', 'keys': '雾港事故', 'text': '救援时蓝旗优先。'},
                                          {'title': '城门通行', 'keys': '旧城门票', 'text': '不认铜币。'}])
        fiction = {'world': world, 'original': book}
        evidence = persona_sources.draft(fiction, '照汐')
        later = next(row for row in evidence['passages'] if '北堤重建' in row['text'])
        reply = json.loads(virtual_biography_reply())['biography']
        reply['events'][0].update(passage=1, quote=topics['雾港事故'])
        reply['events'][1].update(source='canon', passage=later['id'], quote=topics['北堤重建'])
        entries = persona_biography.parse(reply, evidence)
        profile = persona_biography.update_material(persona_biography.merge(None, entries, ''), fiction)
        with chat.net.own.lock:
            persona_biography.save(chat.net.own.db, evaluation.MEMBER, profile)

        baseline = self.send(chat, member, '今天吃什么？')
        self.assertNotIn('[相关世界设定与原文]', baseline['prompt'])
        for topic, excerpt in list(topics.items())[:-1]:
            with self.subTest(topic=topic):
                call = self.send(chat, member, f'说说{topic}的情况。')
                self.assertEqual(call['base'], baseline['base'])
                self.assertIn(excerpt, call['opening'])
                context = call['opening'].split('[相关世界设定与原文]', 1)[1].split('\n\n', 1)[0]
                self.assertLess(len(context), 2048)
                for unrelated in set(topics.values()) - {excerpt}:
                    self.assertNotIn(unrelated, context)
                if topic == '雾港事故':
                    self.assertIn('救援时蓝旗优先', context)
                    self.assertIn('[生平依据]', call['opening'])
        after = self.send(chat, member, '北堤重建的事情呢？')
        self.assertNotIn(topics['北堤重建'], after['prompt'])
        chat.set_joins_work(evaluation.MEMBER, True)
        chat.switch_space('default')
        work = self.send(chat, member, '雾港事故发生了什么？')['base']
        self.assertIn('[生平依据]', work)
        self.assertNotIn('[相关世界设定与原文]', work)

    def test_world_book_scans_full_originals_and_keeps_proactive_topic_separate(self):
        chat, member = self.open_chat()
        world = persona_sources.world_rows([
            {'title': '只看当前条', 'keys': '旧触发词', 'text': '短窗口规则', 'scanDepth': 1},
            {'title': '上一条原话', 'keys': '旧触发词', 'text': '上一条规则', 'scanDepth': 2},
            {'title': '长原话尾部', 'keys': '尾部触发词', 'text': '长原话规则', 'scanDepth': 1},
            {'title': '主动话题', 'keys': '主动主题', 'text': '主动规则', 'scanDepth': 1},
            {'title': '内部动作', 'keys': '内部指令', 'text': '不应带入', 'scanDepth': 1},
        ])
        profile = persona_biography.update_material(None, {'world': world})
        with chat.net.own.lock:
            persona_biography.save(chat.net.own.db, evaluation.MEMBER, profile)
        chat.net.record('user', '旧触发词')
        call = self.send(chat, member, '甲' * 400 + '尾部触发词')
        self.assertIn('长原话规则', call['opening'])
        self.assertIn('上一条规则', call['opening'])
        self.assertNotIn('短窗口规则', call['prompt'])
        invite = chat.life_prompt(evaluation.MEMBER, [evaluation.MEMBER], '', '', [],
                                  ping='内部指令', topic='主动主题')
        self.assertIn('主动规则', invite.opening)
        self.assertNotIn('主动规则', invite.base)
        self.assertNotIn('不应带入', invite)

    def test_learning_a_phrase_requires_two_originals_in_one_lane(self):
        from memorynet import companion_slang
        chat, member = self.open_chat()
        words = {}
        for day in (1, 2):
            ref = chat.net.record('user', '今天继续摸鱼值灯')
            words[ref] = ('今天继续摸鱼值灯', '')
            with chat.net.own.lock:
                companion_slang.learn(chat.net.own.db, evaluation.MEMBER, chat.net.own_space, '',
                                      f'2026-12-0{day}', [{'触发词': '摸鱼值灯', '意思': '轻松开玩笑',
                                      '怎么接': '接一句俏皮话', '原话编号': ref}], words)
        matched = self.send(chat, member, '今晚摸鱼值灯。')
        self.assertIn('接一句俏皮话', matched['opening'])
        self.assertNotIn('接一句俏皮话', matched['base'])
        self.assertNotIn('接一句俏皮话', self.send(chat, member, '今天几点下班？')['prompt'])
        self.assertEqual(companion.room_slang(chat.net, evaluation.MEMBER, 'another-lane', '摸鱼值灯'), '')

    def test_recalled_and_imported_memories_remain_available_as_evidence(self):
        chat, member = self.open_chat()
        recalled = '[最近的记忆] 昨天你和用户一起修好了收音机。'
        imported = '[导入的旧聊天记忆 · 仅供回忆] 用户说过周末一起去看流星。'
        with patch('memorynet.own.life_recall', return_value=(recalled, imported)):
            call = self.send(chat, member, '那台收音机修好了吧？')
        self.assertIn(recalled, call['opening'])
        self.assertIn(imported, call['opening'])
        self.assertEqual(call['opening'].count(companion.MEMORY_HINT), 1)
        self.assertEqual(call['base'].count(companion.PAST_FACTS), 1)

    def test_voice_examples_keep_their_content_but_are_not_shared_history(self):
        chat, member = self.open_chat()
        sample = '之前提过一嘴的旧车站，我们一起去过。'
        for reaction in (None, [('你今天去了哪？', sample)]):
            with self.subTest(reaction=bool(reaction)), \
                    patch('memorynet.own.reaction_matches', return_value=reaction), \
                    patch('memorynet.own.speech_matches', return_value=[sample]), \
                    patch('memorynet.own.life_recall', return_value=('', '')):
                call = self.send(chat, member, '你今天去了哪？')
                self.assertIn(sample, call['opening'])
                self.assertNotIn(sample, call['base'])
                self.assertIn('语气示例和只供学说话的旧话不作共同经历的依据', call['base'])
                self.assertEqual(call['base'].count(companion.PAST_FACTS), 1)
                self.assertNotIn(companion.MEMORY_HINT, call['opening'])

    def test_life_group_peer_and_proactive_prompts_also_keep_the_boundary(self):
        chat, member = self.open_chat()
        peer = chat.spaces.root / 'plugins' / 'eval_peer'
        peer.mkdir()
        evaluation.write_json(peer / 'plugin.json', {'id': 'eval_peer', 'name': '测试伙伴', 'type': 'persona', 'model': 'deepseek'})
        (peer / 'persona.md').write_text('你是另一位聊天伙伴。', encoding='utf-8')
        chat.plugins.set_state('eval_peer', True)
        chat.refresh_companions()
        group = chat.spaces.create('测试生活群', kind='life', life='group', members=[evaluation.MEMBER, 'eval_peer'])
        chat.switch_space(group['id'])
        call = self.send(chat, member, '大家今天怎么样？')
        self.assertEqual(call['base'].count(companion.PAST_FACTS), 1)
        for occasion in ({'peer': '另一位伙伴问你今天怎么样。'}, {'ping': '想和用户聊聊。'}):
            with self.subTest(occasion=occasion):
                sent = chat.life_prompt(evaluation.MEMBER, [evaluation.MEMBER], '', '', [], **occasion)
                self.assertEqual(sent.base.count(companion.PAST_FACTS), 1)

    def test_work_guest_receives_the_same_boundary_and_keeps_life_evidence(self):
        fact = '昨天我们一起给收音机换了电池。'
        chat, member = self.open_chat(history=(('user', fact),))
        chat.set_joins_work(evaluation.MEMBER, True)
        chat.switch_space('default')
        call = self.send(chat, member, '一起看看这个方案？')
        self.assertIn('[你在工作群]', call['base'])
        self.assertEqual(call['base'].count(companion.PAST_FACTS), 1)
        self.assertIn(fact, call['prompt'])
        self.assertNotIn(companion.LIFE_RULES, call['base'])
        self.assertNotIn('[相处]', call['base'])

    def test_work_guest_reads_the_biography_from_the_life_store(self):
        chat, member = self.open_chat()
        entries = persona_biography.parse(json.loads(virtual_biography_reply(sequel='雾港事故后，北堤重建'))['biography'])
        for item in entries:
            del item['timing']
        with chat.net.own.lock:
            persona_biography.save(chat.net.own.db, evaluation.MEMBER, persona_biography.merge(None, entries, ''))
        chat.set_joins_work(evaluation.MEMBER, True)
        chat.switch_space('default')
        with chat.net.own.lock:
            self.assertIsNone(persona_biography.load(chat.net.own.db, evaluation.MEMBER))
        call = self.send(chat, member, '雾港事故后来怎么样？')
        self.assertIn('[你在工作群]', call['base'])
        self.assertIn('[生平依据]', call['base'])
        self.assertIn('雾港守灯', call['base'])
        self.assertIn('北堤重建', call['base'])
        self.assertNotIn('先是师徒', call['base'])

    def test_guidance_does_not_filter_or_rewrite_model_output(self):
        chat, member = self.open_chat()
        chat.pulse.features('typing_typos', False)
        for raw in ('又来这套。', '之前提过一嘴那个吗？'):
            with self.subTest(raw=raw):
                call = self.send(chat, member, '今天有点累。', raw)
                self.assertEqual(call['raw'], raw)
                self.assertIn(companion.PAST_FACTS, call['base'])


class EvaluationTransportTests(unittest.TestCase):
    def connection(self, failure=None):
        connection = Mock()
        connection.request.return_value = {'model': '合成模型', 'stream': True, 'messages': [],
                                            'tools': ['not allowed'], 'tool_choice': 'auto',
                                            'parallel_tool_calls': True}

        def call(payload, cancelled):
            if failure:
                raise failure
            connector_deepseek._receipts.sink({'prompt_tokens': 2, 'completion_tokens': 3, 'total_tokens': 5,
                                              'authorization': 'not for archive'}, '合成模型')
            return {'content': '听到了。'}

        connection._call.side_effect = call
        return connection

    def test_one_call_has_json_mode_only_for_judge_and_no_tools(self):
        connection = self.connection()
        adapter = EvaluationTransport(connection)
        self.assertEqual(adapter(purpose='judge', prompt='只评合成资料'), '听到了。')
        self.assertEqual(adapter(purpose='reply', prompt=layers.Layered(base='合成人设', user='你好')), '听到了。')
        self.assertEqual(connection._call.call_count, 2)
        connection.send.assert_not_called()
        first, second = [call.args[0] for call in connection._call.call_args_list]
        self.assertEqual(first['response_format'], {'type': 'json_object'})
        # A connector may reuse a request dict; the adapter must not leak judge settings to replies.
        self.assertNotIn('response_format', second)
        self.assertFalse(first['stream'])
        for payload in (first, second):
            self.assertNotIn('tools', payload)
            self.assertNotIn('tool_choice', payload)
            self.assertNotIn('parallel_tool_calls', payload)
        self.assertEqual(adapter.events[0]['usage']['total_tokens'], 5)
        self.assertNotIn('authorization', json.dumps(adapter.events))

    def test_failure_has_no_retry_or_sensitive_message_and_restores_receipt_sink(self):
        connection = self.connection(RuntimeError('secret-like provider detail'))
        adapter = EvaluationTransport(connection)
        old_sink = getattr(connector_deepseek._receipts, 'sink', None)
        old_journal = getattr(connector_deepseek._receipts, 'journal', None)
        sink, journal = object(), object()
        connector_deepseek._receipts.sink, connector_deepseek._receipts.journal = sink, journal
        try:
            with self.assertRaises(RuntimeError):
                adapter(purpose='judge', prompt='合成评分')
            connection._call.assert_called_once()
            self.assertIs(connector_deepseek._receipts.sink, sink)
            self.assertIs(connector_deepseek._receipts.journal, journal)
            self.assertEqual(adapter.events[0]['error_type'], 'RuntimeError')
            self.assertNotIn('secret-like', json.dumps(adapter.events))
        finally:
            connector_deepseek._receipts.sink, connector_deepseek._receipts.journal = old_sink, old_journal

    def test_invalid_input_rejected_before_request_or_loading_accounts(self):
        connection = self.connection()
        adapter = EvaluationTransport(connection)
        connection.assert_not_called()
        for purpose, prompt in (('background', 'no'), ('reply', 'plain string'), ('judge', {})):
            with self.assertRaises(ValueError):
                adapter(purpose=purpose, prompt=prompt)
        connection.request.assert_not_called()
        connection._call.assert_not_called()
        self.assertEqual(adapter.events, [])

    def test_budget_stops_before_an_extra_transport_request(self):
        connection = self.connection()
        adapter, budget = EvaluationTransport(connection), evaluation.Budget(1)
        budget.call(adapter, 'judge', '合成评分')
        with self.assertRaises(RuntimeError):
            budget.call(adapter, 'judge', '不会发出的请求')
        self.assertEqual(connection._call.call_count, 1)
        self.assertEqual(len(adapter.events), 1)

    def test_tool_reply_is_rejected_without_executing_it(self):
        connection = self.connection()
        connection._call.side_effect = None
        connection._call.return_value = {'content': '不执行', 'tool_calls': [{'name': 'anything'}]}
        with self.assertRaises(ValueError):
            EvaluationTransport(connection)(purpose='judge', prompt='合成评分')
        connection._call.assert_called_once()
        connection.send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
