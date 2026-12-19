"""Companion pacing runs on a simulated clock and public network fixtures."""
import datetime
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from memorynet import companion, companion_rhythm as rhythm, life_material, original_profile


class RhythmTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.pulse = companion.Pulse(Path(directory.name) / 'companion.json')

    def test_relationship_rises_and_falls_slowly_and_is_private(self):
        self.pulse.relationship('other', '家人')
        start = datetime.datetime(2026, 10, 1, 10).timestamp()
        for day in range(30):
            now = start + day * 86400
            rhythm.update(self.pulse, 'one', 'friend', now, user=True)
            for _ in range(15):
                rhythm.update(self.pulse, 'one', 'friend', now, '更熟' if day < 15 else '不舒服')
            data = rhythm.state(self.pulse, 'one', 'friend')
            self.assertLessEqual(data['rise'], 3)
            self.assertLessEqual(data['fall'], 4)
            self.assertLess(data['score'], 100)
        before = data['score']
        now += 4 * 86400
        rhythm.update(self.pulse, 'one', 'friend', now, '闹别扭', '对话里有原因')
        self.assertLess(data['score'], before)
        self.assertEqual(data['sulk']['reason'], '对话里有原因')
        self.assertEqual(self.pulse.state['upset'], [])
        self.assertEqual(rhythm.state(self.pulse, 'two', 'friend')['score'], 24)
        self.assertEqual(rhythm.state(self.pulse, 'one', 'other')['score'], 58)
        rhythm.update(self.pulse, 'one', 'friend', now + 1, '被哄好')
        self.assertNotIn('sulk', data)
        self.assertNotRegex(rhythm.profile(self.pulse, 'one', 'friend'), r'\d')
        for day in range(30):
            tick = now + day * 86400
            rhythm.update(self.pulse, 'one', 'other', tick, user=True)
            for _ in range(4):
                rhythm.update(self.pulse, 'one', 'other', tick, '更熟')
        close = rhythm.state(self.pulse, 'one', 'other')
        self.assertLess(close['score'], 95)
        before = close['score']
        rhythm.update(self.pulse, 'one', 'other', tick + 10 * 86400, user=True)
        self.assertLessEqual(close['score'], before - 7)

    def test_backoff_uses_jitter_daily_caps_and_stops_after_three(self):
        pulse = self.pulse
        now = datetime.datetime(2026, 10, 1, 12).timestamp()
        data = rhythm.state(pulse, 'one', 'friend')
        data.update(score=83)
        pulse.chat('one')['since'] = now - 4 * 3600
        with patch('memorynet.companion.random.uniform', return_value=1):
            for gap in (3, 6, 12):
                self.assertIsNotNone(pulse.due(now, 12, chat='one', member='friend'))
                pulse.sent('idle', now, kind='话', chat='one', member='friend')
                self.assertEqual(data['next_ping'] - now, gap * 3600)
                self.assertIsNone(pulse.due(now + gap * 3600 - 1, 12, chat='one', member='friend'))
                now += gap * 3600
        self.assertIsNone(pulse.due(now + 2 * 86400, 12, chat='one', member='friend'))
        rhythm.update(pulse, 'one', 'friend', now, user=True)
        self.assertNotIn('unanswered', data)
        self.assertGreater(rhythm.outreach({'score': 83}, 'normal', now)[1], rhythm.outreach({'score': 24}, 'normal', now)[1])
        self.assertLess(rhythm.outreach({'score': 83}, 'normal', now)[0], rhythm.outreach({'score': 24}, 'normal', now)[0])

    def test_silence_after_an_unanswered_message_backs_off_without_sending_again(self):
        pulse = self.pulse
        now = datetime.datetime(2026, 10, 1, 12).timestamp()
        data = rhythm.state(pulse, 'one', 'friend')
        with patch('memorynet.companion.random.uniform', return_value=1):
            pulse.sent('idle', now, kind='话', chat='one', member='friend')
            self.assertEqual(data['next_ping'] - now, 3 * 3600)
            for gap in (6, 12):
                now = data['next_ping']
                pulse.silent('friend', '等你空了再聊', now, chat='one')
                self.assertEqual(data['next_ping'] - now, gap * 3600)
        self.assertEqual(data['unanswered'], 1)
        self.assertEqual(len(pulse.chat('one')['pings']), 1)
        self.assertIsNone(pulse.due(now + 2 * 86400, 12, chat='one', member='friend'))
        rhythm.update(pulse, 'one', 'friend', now, user=True)
        self.assertNotIn('quiet_checks', data)

    def test_default_pacing_keeps_the_actual_sentence_without_a_repeated_correction(self):
        text = '剩下的话，等菜炒好了再慢慢说。'
        with patch('memorynet.companion_rhythm.random.random', return_value=0):
            self.assertEqual(rhythm.parts(text, typo=self.pulse.allows('typing_typos')), [text])
            self.pulse.features('typing_typos', True)
            self.assertEqual(rhythm.parts(text, typo=self.pulse.allows('typing_typos')),
                             ['剩下得话，等菜炒好了再慢慢说。', '*' + text])

    def test_wait_bounds_and_offline_fallback(self):
        self.assertEqual((rhythm.QUIET_SECONDS, rhythm.BURST_LIMIT), (3, 8))
        self.assertEqual(rhythm.gap('a' * 2000, 24, False), 4)
        self.assertEqual(rhythm.first_wait(), 0)
        for _ in range(30):
            self.assertTrue(0 < rhythm.first_wait(1.7) <= 6)
        self.assertEqual(len(rhythm.parts('\n'.join(map(str, range(10))))), 6)
        with patch('memorynet.life_material._read', side_effect=OSError):
            self.assertEqual(life_material.topics('woodworking'), [])
            self.assertIsNone(life_material.sticker('开心'))
            self.assertIsNone(life_material.reaction_image('cat clapping'))
        with patch('memorynet.life_material._read', return_value=b'<rss><channel><item><title>Today</title></item></channel></rss>'):
            self.assertEqual(life_material.topics('woodworking'), [{'标题': 'Today', '摘要': '', '链接': ''}])

    def test_public_search_does_not_send_urls_email_or_phone_numbers(self):
        with patch.object(life_material, '_read') as read:
            for value in ('https://example.org/', 'private@example.org', '212-555-1234'):
                self.assertEqual(life_material.topics(value), [])
                self.assertIsNone(life_material.reaction_image(value))
        read.assert_not_called()

    def test_public_web_search_default_off_and_quota_persists(self):
        endpoint = life_material.search_endpoint('https://search.example.org/')
        self.pulse.web_search({'endpoint': endpoint, 'limit': 1})
        self.assertIsNone(self.pulse.reserve_web_search())
        self.pulse.features('online_material', True)
        self.assertEqual(self.pulse.reserve_web_search(), endpoint)
        self.assertIsNone(companion.Pulse(self.pulse.file).reserve_web_search())
        payload = b'{"results":[{"title":"Title","url":"https://result.example.org","content":"Snippet"}]}'
        with patch.object(life_material, '_read', return_value=payload) as read:
            self.assertEqual(life_material.web_results('public news', endpoint)[0]['摘要'], 'Snippet')
            self.assertIn('format=json', read.call_args.args[0])
        with patch.object(life_material, '_read', side_effect=TimeoutError):
            self.assertIsNone(life_material.web_results('public news', endpoint))
        with self.assertRaises(ValueError):
            life_material.search_endpoint('http://example.org')

    def test_sticker_content_deduplication_names_tags_and_legacy_fallback(self):
        from memorynet import companion_stickers as stickers
        book = stickers.StickerBook(self.pulse.file.parent / 'sticker-book')
        first = book.add('猫咪', b'one', suffix='gif')
        self.assertEqual(book.add('不同名字', b'one', suffix='gif'), first)
        self.assertEqual(book.add('猫咪', b'two', suffix='gif'), '猫咪2')
        self.assertEqual(book.tag('猫咪2', '得意、咧嘴', manual=True), '猫咪2')
        book.tag('猫咪2', '害羞、低头')
        self.assertEqual(stickers.take_stickers('好。[表情:有点得意]', book), ('好。', ('猫咪2.gif', b'two')))
        self.assertEqual(stickers.take_stickers('好。[表情:不存在]', book), ('好。[表情:不存在]', None))
        name = book.add('a12b34c56d78', b'three', suffix='png')
        self.assertEqual(book.tag(name, '雨衣、笑脸'), '雨衣')
        self.assertEqual(book.file('雨衣'), ('雨衣.png', b'three'))

    @staticmethod
    def _say(book, text):
        """One kept reply, the way life.py keeps it: pick, then count."""
        from memorynet import companion_stickers as stickers
        shown, file = stickers.take_stickers(text, book)
        book.note_reply(file)
        return shown, file

    def test_stickers_skip_back_to_back_turns_and_rotate_recent_ones(self):
        from memorynet import companion_stickers as stickers
        book = stickers.StickerBook(self.pulse.file.parent / 'rotating-stickers')
        for i in range(3):
            book.add(f'笑{i}', bytes([i]), '开心')
        lone = book.add('脸红', b'shy', '害羞')
        first = self._say(book, '哈哈<表情>开心</表情>')[1]
        self.assertIsNotNone(first)
        self.assertEqual(self._say(book, '还笑<表情>开心</表情>'), ('还笑', None))
        self.assertIn('你刚发过表情', stickers.sticker_text(book))
        self._say(book, '嗯')
        sent = [first]
        for _ in range(2):
            sent.append(self._say(book, '<表情>开心</表情>')[1])
            self._say(book, '嗯')
            self._say(book, '嗯')
        self.assertEqual(len({name for name, _ in sent}), 3)  # never the same one twice in a row of four
        self.assertIn('最近发过', stickers.sticker_text(book))
        self.assertNotIn('你刚发过表情', stickers.sticker_text(book))
        self.assertEqual(self._say(book, '<表情>害羞</表情>')[1][0], f'{lone}.png')
        self._say(book, '嗯')
        self._say(book, '嗯')
        self.assertIsNone(self._say(book, '<表情>害羞</表情>')[1])  # only one, used just now

    def test_a_small_sticker_book_opens_again_after_some_chat(self):
        # GPT review 2026-12-07: three starter stickers each sent once stayed blocked forever.
        from memorynet import companion_stickers as stickers
        book = stickers.StickerBook(self.pulse.file.parent / 'small-book')
        for name, mood in (('开心', '开心'), ('害羞', '害羞'), ('疑惑', '疑惑')):
            book.add(name, name.encode(), mood)
        for mood in ('开心', '害羞', '疑惑'):
            self.assertIsNotNone(self._say(book, f'<表情>{mood}</表情>')[1])
            self._say(book, '嗯')
            self._say(book, '嗯')
        self.assertIsNone(self._say(book, '<表情>开心</表情>')[1])  # still recent: no unrelated mood instead
        for _ in range(20):
            self._say(book, '普通聊天')
        self.assertEqual(book.recent(), ([], 23))
        for mood in ('开心', '害羞', '疑惑'):
            self.assertEqual(self._say(book, f'<表情>{mood}</表情>')[1], (f'{mood}.png', mood.encode()))
            self._say(book, '嗯')
            self._say(book, '嗯')

    def test_renamed_sticker_keeps_its_recent_mark_and_a_reused_old_name_is_the_new_file(self):
        # GPT review 2026-12-07: auto tagging renamed a sent sticker and it went out again under the new name.
        from memorynet import companion_stickers as stickers
        book = stickers.StickerBook(self.pulse.file.parent / 'renamed-book')
        old = book.add('a12b34c56d78', b'old picture', '开心')
        self.assertEqual(self._say(book, f'<表情>{old}</表情>')[1], (f'{old}.png', b'old picture'))
        self.assertEqual(book.tag(old, '笑脸、开心'), '笑脸')
        self.assertEqual(book.recent()[0], ['笑脸'])
        self._say(book, '嗯')
        self._say(book, '嗯')
        self.assertIsNone(self._say(book, '<表情>笑脸</表情>')[1])
        self.assertIsNone(self._say(book, f'<表情>{old}</表情>')[1])  # the old name still means the same picture
        self.assertEqual(book.add(old, b'new picture', '难过'), old)
        self.assertEqual(book.file(old), (f'{old}.png', b'new picture'))
        self.assertEqual(book.pick(old), (f'{old}.png', b'new picture'))
        self.assertEqual(book.pick('a-name-that-is-gone'), None)

    def test_sticker_visual_backfill_is_off_by_default_and_keeps_old_name(self):
        from threading import Event
        from unittest.mock import Mock
        from memorynet import companion_stickers as stickers
        book = stickers.StickerBook(self.pulse.file.parent / 'visual-stickers')
        image = bytes.fromhex('ffd8ff010203')
        name = book.add('IMG_0091', image, suffix='jpg')
        model, account = object(), Mock()
        account.send.return_value = '得意、摊手'
        stickers.tag_pending(book, model, account, self.pulse, 'clerk', Event())
        account.send.assert_not_called()
        self.pulse.features('sticker_auto_tags', True)
        stickers.tag_pending(book, model, account, self.pulse, 'clerk', Event())
        self.assertEqual(account.send.call_args.kwargs['images'], [('IMG_0091.jpg', image, 'jpg')])
        self.assertEqual(book.file(name), ('得意.jpg', image))
        self.assertEqual(book.pick('有点得意'), ('得意.jpg', image))
        stickers.tag_pending(book, model, account, self.pulse, 'clerk', Event())
        account.send.assert_called_once()

    def test_private_original_profile_changes_outreach_and_keeps_quiet_hours(self):
        rows = []
        for day in range(1, 6):
            start = datetime.datetime(2026, 11, day, 9, tzinfo=datetime.timezone.utc)
            rows.extend([('你', 'user', '早', start.isoformat()),
                         ('她', 'self', '给你看看', (start + datetime.timedelta(hours=7)).isoformat())])
        media = {2: ['图'], 4: ['图', '表情'], 6: ['图']}
        entries = {entry['id']: entry for entry in original_profile.habits(rows, media)}
        baseline = entries['outreach_habit']['baseline']
        self.assertEqual(baseline, {'idle_hours': 7, 'daily_starts': 1})
        self.assertEqual(entries['photo_habit']['photo_ratio'], 3 / 5)
        self.assertIsNone(entries['sticker_habit']['sticker_ratio'])
        held = list(rows)
        held[1] = (None, None, '', None)
        self.assertIsNone(original_profile.habits(held, media)[1]['photo_ratio'])
        self.assertIsNone(original_profile.habits(rows[:4], media)[0]['baseline'])

        now = datetime.datetime(2026, 11, 29, 12).timestamp()
        self.pulse.chat('one')['since'] = now - 5 * 3600
        self.assertIsNotNone(self.pulse.due(now, 12, chat='one', member='friend'))
        self.assertIsNone(self.pulse.due(now, 12, chat='one', member='friend', baseline=lambda: baseline))
        self.assertIsNotNone(self.pulse.due(now + 4 * 3600, 16, chat='one', member='friend', baseline=lambda: baseline))
        self.pulse.reach({'quiet': True})
        self.assertIsNone(self.pulse.due(now + 4 * 3600, 2, chat='one', member='friend', baseline=lambda: baseline))
