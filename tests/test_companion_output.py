"""Conservative C2 output hygiene: synthetic conversations only, no online calls."""
import tempfile
import unittest
from pathlib import Path

from memorynet import companion_rhythm as rhythm
from tools.persona_eval import run as evaluation


class OutputHygieneTests(unittest.TestCase):
    def test_standalone_fillers_and_wrapper_removed_with_content_left(self):
        for filler in ('好问题！', '希望对你有帮助。', '我能理解你的感受。', '让我们来看看。'):
            with self.subTest(filler=filler):
                self.assertEqual(rhythm.clean_reply(filler + '那台收音机还没修好。'), '那台收音机还没修好。')
        self.assertEqual(rhythm.clean_reply('综上所述，那台收音机还没修好。'), '那台收音机还没修好。')

    def test_filler_only_and_empty_never_get_fabricated_replacement(self):
        for text in ('好问题！', '我能理解你的感受。', '', '嗯。'):
            self.assertEqual(rhythm.clean_reply(text), text)

    def test_only_adjacent_exact_meaningful_sentences_are_deduplicated(self):
        line = '那台收音机还没修好。'
        self.assertEqual(rhythm.clean_reply(line * 3), line)
        self.assertEqual(rhythm.clean_reply(line + '\n' + line), line)
        for text in ('好。好。', '我爱你。我爱你。', line + '等会儿再看看。' + line,
                     '那台收音机还没修好。那台收音机已经修好了。'):
            self.assertEqual(rhythm.clean_reply(text), text)

    def test_dedup_after_removing_filler(self):
        self.assertEqual(rhythm.clean_reply('好问题！那台收音机还没修好。' * 2), '那台收音机还没修好。')

    def test_code_quotes_links_and_markdown_are_unchanged(self):
        cases = [
            '```text\n好问题！那台收音机还没修好。那台收音机还没修好。\n```',
            '`好问题！`', '``好问题！`希望对你有帮助。``',
            '“好问题！那台收音机还没修好。那台收音机还没修好。”',
            '「好问题！」', '『希望对你有帮助。』', '‘我能理解你的感受。’', '"好问题！"',
            '> 好问题！那台收音机还没修好。那台收音机还没修好。',
            '- 好问题！', '1. 希望对你有帮助。', '# 好问题！',
            '| 好问题！ | 希望对你有帮助。 |',
            'https://example.org/好问题！希望对你有帮助。',
            '[好问题！](https://example.org/希望对你有帮助。)',
            '```python\nprint("好问题！")',
            "'好问题！那台收音机还没修好。那台收音机还没修好。'",
            '~~~text\n好问题！那台收音机还没修好。那台收音机还没修好。\n~~~',
            '    好问题！那台收音机还没修好。那台收音机还没修好。',
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(rhythm.clean_reply(text), text)

    def test_hidden_blocks_remain_byte_for_byte(self):
        for tag in ('心情', '相处感受', '记忆', '我是谁', '取记忆', '来访请求', '表情', '拍照片'):
            block = f'<{tag}>{{"内容":"好问题！那台收音机还没修好。那台收音机还没修好。"}}</{tag}>'
            text = '好问题！那台收音机还没修好。' + block
            self.assertEqual(rhythm.clean_reply(text), '那台收音机还没修好。' + block)
        self.assertEqual(rhythm.clean_reply('好问题！那台收音机还没修好。<心情>{"内容":"好问题！"}'),
                         '那台收音机还没修好。<心情>{"内容":"好问题！"}')

    def test_honest_identity_and_contextual_use_of_words_are_not_filtered(self):
        for text in ('作为 AI，我没有真实的人类身体。', '我是 AI，但我会认真听你说。',
                     '你在等一句“我能理解你的感受”吗？', '这是个好问题，不过我也没想清楚。',
                     '我不希望对你有帮助这句话变成客套。'):
            self.assertEqual(rhythm.clean_reply(text), text)

    def test_long_prose_is_reflowed_not_truncated(self):
        text = ''.join(f'第{i}件事是在窗边修那台旧收音机。' for i in range(30))
        cleaned = rhythm.clean_reply(text)
        self.assertIn('\n', cleaned)
        self.assertEqual(cleaned.replace('\n', ''), text)
        self.assertTrue(all(len(p) <= rhythm.PARAGRAPH_CHARS for p in cleaned.splitlines()))
        self.assertEqual(rhythm.clean_reply('长' * 500), '长' * 500)

    def test_protected_block_does_not_disable_cleanup_after_it(self):
        for prefix in ('# 标题\n', '> 原话\n', '```text\n原话\n```\n', '“好问题！”\n'):
            self.assertEqual(rhythm.clean_reply(prefix + '好问题！那台收音机还没修好。'),
                             prefix + '那台收音机还没修好。')

    def test_cleanup_is_idempotent_on_representative_samples(self):
        samples = ['好问题！那台收音机还没修好。' * 3,
                   ''.join(f'第{i}件事是在窗边修收音机。' for i in range(30)),
                   '好问题！', '作为 AI，我没有身体。', '`好问题！`\n那台收音机还没修好。']
        for text in samples:
            once = rhythm.clean_reply(text)
            self.assertEqual(rhythm.clean_reply(once), once)


class OutputFlowTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='companion-output-')
        self.addCleanup(folder.cleanup)
        scene = next(s for s in evaluation.load_suite()['scenarios'] if s['id'] == 'ordinary_smalltalk')
        self.member = evaluation.EvalMember()
        self.chat = evaluation.open_scene(Path(folder.name), '喜欢修收音机，说话直截了当。', scene, self.member)
        self.addCleanup(self.chat.close)
        self.events = []
        self.chat.on_event = lambda name, data: self.events.append((name, data))
        self.noisy = '好问题！那台收音机还没修好。' * 2
        self.clean = '那台收音机还没修好。'

    def assert_visible_saved_and_returned_match(self, result):
        self.assertFalse(result.get('error'), result)
        self.assertEqual(result['text'], self.clean)
        self.assertEqual(self.chat.net.care_original(result['id'])['text'], self.clean)
        events = [d for name, d in self.events if name == 'reply']
        self.assertTrue(events)
        self.assertEqual(events[-1]['text'], self.clean)
        self.assertFalse(any(name == 'partial' for name, _ in self.events))

    def test_single_filters_before_saving_and_emitting_bubbles(self):
        self.member.fake = self.noisy + '<心情>{"心情":"开心","强度":0.5,"原因":"修东西"}</心情>'
        result = self.chat.send('修得怎么样了', targets=[evaluation.MEMBER])[evaluation.MEMBER]
        self.assert_visible_saved_and_returned_match(result)
        from memorynet import companion
        self.assertEqual(companion.mood(self.chat.net, evaluation.MEMBER)['心情'], '开心')
        self.assertEqual(self.member.calls[0]['raw'], self.noisy + '<心情>{"心情":"开心","强度":0.5,"原因":"修东西"}</心情>')

    def test_group_is_buffered_then_saves_and_emits_the_same_clean_reply(self):
        other = 'eval_other'
        plugin = self.chat.root / 'plugins' / other
        plugin.mkdir()
        evaluation.write_json(plugin / 'plugin.json', {'id': other, 'name': '小桥', 'type': 'persona', 'model': 'deepseek'})
        (plugin / 'persona.md').write_text('喜欢散步。', encoding='utf-8')
        self.chat.plugins.set_state(other, True)
        self.chat.refresh_companions()
        group = self.chat.spaces.create('合成群聊', kind='life', life='group', members=[evaluation.MEMBER, other])
        self.chat.switch_space(group['id'])
        self.chat.caretaker.review = None
        self.chat.caretaker.chapters.online = None
        self.assertFalse(self.chat._stream_life_answer(evaluation.MEMBER))
        self.member.fake = self.noisy
        result = self.chat.send('修得怎么样了', targets=[evaluation.MEMBER])[evaluation.MEMBER]
        self.assert_visible_saved_and_returned_match(result)

    def test_proactive_filters_before_saving_and_event(self):
        self.member.fake = self.noisy
        result = self.chat.companion_say(evaluation.MEMBER, '说说收音机', now=1800000000,
                                         space_id=self.chat.space_id)
        self.assertEqual(result, self.clean)
        with self.chat.net.lock:
            saved = self.chat.net.db.execute("SELECT id FROM originals WHERE speaker='ai' ORDER BY id DESC LIMIT 1").fetchone()[0]
        self.assertEqual(self.chat.net.care_original(saved)['text'], self.clean)
        events = [d for name, d in self.events if name in ('reply', 'companion_ping')]
        self.assertEqual(events[-1]['text'], self.clean)

    def test_work_round_keeps_streaming_and_is_not_filtered(self):
        self.chat.switch_space(self.chat.spaces.last_work())
        self.assertTrue(self.chat._stream_life_answer('deepseek'))
        self.member.fake = self.noisy
        result = self.chat.send('测试', targets=['deepseek'])['deepseek']
        self.assertEqual(result['text'], self.noisy)

    def test_previous_originals_are_never_rewritten_and_cross_turn_repeat_is_kept(self):
        old = self.chat.net.record('ai', self.noisy, member=evaluation.MEMBER)
        for _ in range(2):
            self.member.fake = self.clean
            result = self.chat.send('再说一次吧', targets=[evaluation.MEMBER])[evaluation.MEMBER]
            self.assertEqual(result['text'], self.clean)
        self.assertEqual(self.chat.net.care_original(old)['text'], self.noisy)


if __name__ == '__main__':
    unittest.main()
