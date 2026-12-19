"""Local chat exports, ownership and media round-trip through the import plugin."""
import base64
import datetime
import io
import json
import pathlib
import tempfile
import unittest
from unittest.mock import Mock
import zipfile

from memorynet import attachments, chat_sources, deliveries, memory_tools, web
from memorynet.groupchat import GroupChat
from tests.test_caretaker import FakeModels
from tests.test_groupchat import FakeMember


def encoded(value):
    return json.dumps(value, ensure_ascii=False).encode('utf-8')


def zipped(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as pack:
        for name, data in files.items():
            pack.writestr(name, data)
    return out.getvalue()


def payload(*files):
    return [{'name': name, 'data': base64.b64encode(raw).decode('ascii')} for name, raw in files]


def claude_code(session, token):
    return b'\n'.join(encoded(dict(type=role, sessionId=session, uuid=session + str(i),
                                   parentUuid=session + str(i - 1) if i else None,
                                   timestamp='2026-11-22T03:04:05Z',
                                   message={'content': [{'type': 'text', 'text': text}]}))
                      for i, (role, text) in enumerate((('user', 'check this'), ('assistant', token))))


def chatgpt():
    return ('conversations.json', encoded([{'title': '石桥验收', 'current_node': 'assistant',
            'mapping': {'assistant': {'parent': None, 'message': {
                'author': {'role': 'assistant'}, 'content': {'content_type': 'text', 'parts': ['记录苍鹭暗号。']},
                'create_time': 1760000000}}}}]))


def whatsapp():
    return ('我的 WhatsApp.zip', zipped({
        'chat/_chat.txt': '[11/26/26, 23:31:15] 林: <attached: picture.jpg>\n'
                          '[11/26/26, 23:31:16] 梅: <attached: voice.opus>\n'
                          '[11/26/26, 23:31:17] 林: clip.mp4 (file attached)\n'
                          '[11/26/26, 23:31:18] 梅: absent.jpg (file attached)',
        'chat/picture.jpg': b'original-image',
        'chat/voice.opus': b'original-audio',
        'chat/clip.mp4': b'original-video'}))


class FormatTests(unittest.TestCase):
    def test_visible_sessions_from_ai_exports_stay_separate_and_map_by_member(self):
        claude = ('二份 Claude.jsonl', claude_code('one', '第一扇门') + b'\n' + claude_code('two', '第二盏灯'))
        codex = ('rollout.jsonl', encoded({'type': 'response_item', 'timestamp': '2026-11-28T08:00:00Z',
                 'payload': {'type': 'message', 'role': 'assistant',
                             'content': [{'type': 'output_text', 'text': '罗盘'}]}}))
        web_claude = ('claude.json', encoded([{'name': '独立网聊', 'chat_messages': [
            {'sender': 'assistant', 'text': '网页交付', 'uuid': 'original-1', 'created_at': '2026-11-28T08:00:00Z'}]}]))
        found, warnings = chat_sources.inspect([claude, claude, codex, chatgpt(), web_claude],
                                               {'claude': 'Claude', 'codex': 'Codex', 'gpt': 'GPT'})
        self.assertEqual(warnings, [])
        records = list(found.values())
        self.assertEqual([(item['source'], item['owner']) for item in records],
                         [('claude-code', 'claude'), ('claude-code', 'claude'), ('codex', 'codex'),
                          ('chatgpt', 'gpt'), ('claude', 'claude')])
        self.assertEqual([item['messages'][-1]['text'] for item in records[:2]], ['第一扇门', '第二盏灯'])
        self.assertEqual(records[0]['messages'][-1]['timestamp'], '2026-11-22T03:04:05+00:00')
        self.assertEqual(records[-1]['messages'][0]['original_id'], 'original-1')
        ambiguous, _ = chat_sources.inspect([claude], {'claude': 'Claude', 'claude2': 'Claude'})
        self.assertTrue(all(item['owner'] is None for item in ambiguous.values()))
        companion, _ = chat_sources.inspect([claude], {'claude': 'Claude'}, companion='personal')
        self.assertTrue(all(item['owner'] == 'personal' for item in companion.values()))

    def test_wechat_dump_jsonl_splits_by_chat_and_marks_own_lines(self):
        lines = [dict(c='wxid_he', n='何宇', g=0, t=1767231000, i='2026-01-01 09:30:00', me=0, k=1, x='在吗'),
                 dict(c='wxid_he', n='何宇', g=0, t=1767231060, i='2026-01-01 09:31:00', me=1, k=1, x='在的'),
                 dict(c='123@chatroom', n='家', g=1, t=1767231120, i='2026-01-01 09:32:00', me=0, k=1, x='吃饭', s='妈')]
        found, warnings = chat_sources.inspect([('messages.jsonl', b'\n'.join(map(encoded, lines)))], {})
        self.assertEqual(warnings, [])
        records = list(found.values())
        self.assertEqual([item['source'] for item in records], ['wechat', 'wechat'])
        self.assertEqual([[(m['speaker'], m['role'], m['text']) for m in item['messages']] for item in records],
                         [[('何宇', '', '在吗'), ('用户', 'user', '在的')], [('妈', '', '吃饭')]])
        self.assertEqual(records[0]['messages'][0]['timestamp'], '2026-01-01T01:30:00+00:00')

    def test_telegram_desktop_json_export_keeps_speakers_text_parts_and_media(self):
        export = ('result.json', encoded({'name': '小林', 'type': 'personal_chat', 'id': 42, 'messages': [
            {'id': 1, 'type': 'service', 'date': '2026-01-01T09:30:00', 'date_unixtime': '1767231000',
             'action': 'create_channel'},
            {'id': 2, 'type': 'message', 'date': '2026-01-01T09:31:00', 'date_unixtime': '1767231060',
             'from': '小林', 'from_id': 'user111', 'text': '在吗'},
            {'id': 3, 'type': 'message', 'date': '2026-01-01T09:32:00', 'date_unixtime': '1767231120',
             'from': '我', 'from_id': 'user222', 'text': ['看', {'type': 'link', 'text': '这个'}, '吧']},
            {'id': 4, 'type': 'message', 'date': '2026-01-01T09:33:00', 'date_unixtime': '1767231180',
             'from': '小林', 'from_id': 'user111', 'media_type': 'voice_message', 'file': 'voice_messages/a.ogg',
             'text': ''},
            {'id': 5, 'type': 'message', 'date': '2026-01-01T09:34:00', 'date_unixtime': '1767231240',
             'from': '小林', 'from_id': 'user111', 'photo': '(File not included. Change data exporting settings to download.)',
             'text': ''}]}))
        found, warnings = chat_sources.inspect([export], {})
        self.assertEqual(warnings, [])
        record = next(iter(found.values()))
        self.assertEqual(record['source'], 'telegram')
        self.assertEqual(record['title'], '小林')
        self.assertEqual([(m['speaker'], m['text']) for m in record['messages']],
                         [('小林', '在吗'), ('我', '看这个吧'), ('小林', '')])
        self.assertEqual(record['messages'][2]['media'], [{'name': 'voice_messages/a.ogg'}])
        # the export's zone-less clock is this computer's clock, not UTC (12-11), also in a pack made before then
        stamp = datetime.datetime.fromisoformat(record['messages'][2]['timestamp'])
        self.assertEqual((stamp.replace(tzinfo=None).isoformat(), stamp.utcoffset()),
                         ('2026-01-01T09:33:00', datetime.datetime(2026, 1, 1, 9, 33).astimezone().utcoffset()))
        bundled = ('import.json', encoded({'source': 'telegram', 'title': '小林', 'messages': [
            {'speaker': '小林', 'text': '在吗', 'timestamp': '2026-01-01T09:31:00'}]}))
        old = next(iter(chat_sources.inspect([bundled], {})[0].values()))['messages'][0]['timestamp']
        self.assertEqual(old, datetime.datetime(2026, 1, 1, 9, 31).astimezone().isoformat())

    def test_whatsapp_times_follow_the_phone_date_order_of_the_whole_chat(self):
        def times(text):
            found, warnings = chat_sources.inspect([('_chat.txt', text.encode())], {})
            self.assertEqual(warnings, [])
            return [row['timestamp'][:19] for row in next(iter(found.values()))['messages']]
        self.assertEqual(times('[05/11/2026, 09:18:04] Nora: hi\n[16/11/2026, 21:02:00] Me: yo'),
                         ['2026-11-05T09:18:04', '2026-11-16T21:02:00'])
        self.assertEqual(times('05.11.26, 09:18 - Nora: hi\n06.11.26, 09:19 - Me: yo'),
                         ['2026-11-05T09:18:00', '2026-11-06T09:19:00'])
        self.assertEqual(times('[11/5/26, 9:18:04 PM] Nora: hi\n[11/6/26, 12:01:00 AM] Me: yo'),
                         ['2026-11-05T21:18:04', '2026-11-06T00:01:00'])
        self.assertEqual(times('[2026/11/05 09:18:04] Nora: hi'), ['2026-11-05T09:18:04'])
        self.assertEqual(times('[31/02/2026, 09:18] Nora: hi'), ['31/02/2026, 09:18'])
        self.assertEqual(times('[05/11/2026, 9:18 PM] Nora: hi\n[07/11/2026, 8:02 AM] Me: yo'),
                         ['2026-11-05T21:18:00', '2026-11-07T08:02:00'])
        old = {'format': chat_sources.BUNDLE, 'conversations': [{'source': 'whatsapp', 'title': 'Nora', 'messages': [
            {'speaker': 'Nora', 'text': 'hi', 'timestamp': '16/11/2026, 09:18:04', 'media': []}]}]}
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, 'w') as package:
            package.writestr('import.json', json.dumps(old))
        found, _ = chat_sources.inspect([('旧包.zip', packed.getvalue())], {})
        self.assertEqual(next(iter(found.values()))['messages'][0]['timestamp'][:19], '2026-11-16T09:18:04')

    def test_media_preview_reports_each_original_on_its_message(self):
        found, warnings = chat_sources.inspect([whatsapp()], {})
        self.assertFalse(warnings)
        sample = chat_sources.sample(next(iter(found.values())))
        self.assertEqual([(row['speaker'], row['media_status'][0]['name'],
                           row['media_status'][0]['available']) for row in sample],
                         [('林', 'picture.jpg', True), ('梅', 'voice.opus', True),
                          ('林', 'clip.mp4', True), ('梅', 'absent.jpg', False)])

    def test_media_keep_original_bytes_and_source_when_prepared_then_reimported(self):
        files = [whatsapp()]
        found, warnings = chat_sources.inspect(files, {})
        shown = chat_sources.preview(found, warnings)['conversations'][0]
        self.assertEqual((shown['source'], shown['media'], shown['missing_media'], shown['owner']), ('whatsapp', 4, 1, None))
        packed = chat_sources.prepare(files, found, list(found))
        with zipfile.ZipFile(io.BytesIO(packed)) as package:
            record = json.loads(package.read('import.json'))['conversations'][0]
            self.assertEqual(record['messages'][0]['speaker'], '林')
            self.assertTrue(record['messages'][0]['timestamp'].startswith('2026-11-26T23:31:15'))
            for row, value in zip(record['messages'], (b'original-image', b'original-audio', b'original-video')):
                self.assertEqual(package.read(row['media'][0]['path']), value)
            self.assertEqual(record['messages'][3]['media'], [{'name': 'absent.jpg', 'missing': True}])
        restored, warnings = chat_sources.inspect([('合并包.zip', packed)], {}, companion='灯塔')
        record = next(iter(restored.values()))
        self.assertFalse(warnings)
        self.assertEqual((record['owner'], record['file'], record['entry']), ('灯塔', files[0][0], 'chat/_chat.txt'))
        self.assertEqual(chat_sources.preview(restored, [])['conversations'][0]['missing_media'], 1)

    def test_manual_import_keeps_an_original_above_the_old_batch_limit(self):
        original = b'x' * (21 << 20)
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('_chat.txt', '[11/26/26, 23:31:15] Lin: <attached: picture.jpg>')
            archive.writestr('picture.jpg', original)
        files = [('chat.zip', output.getvalue())]
        found, warnings = chat_sources.inspect(files, {})
        self.assertEqual(warnings, [])
        packed = chat_sources.prepare(files, found, list(found))
        with zipfile.ZipFile(io.BytesIO(packed)) as archive:
            record, = json.loads(archive.read('import.json'))['conversations']
            ref, = record['messages'][0]['media']
            self.assertEqual(archive.read(ref['path']), original)

    def test_instagram_pages_discord_and_neutral_messaging_exports(self):
        path = 'your_instagram_activity/messages/inbox/thread_123'
        instagram = ('instagram.zip', zipped({
            path + '/message_1.json': encoded({'title': '群甲', 'messages': [
                {'sender_name': '小鱼', 'timestamp_ms': 1760000000010, 'photos': [{'uri': path + '/photos/x.png'}]}]}),
            path + '/message_2.json': encoded({'title': '群甲', 'messages': [
                {'sender_name': '本人', 'timestamp_ms': 1760000000000, 'content': '早一条'}]}),
            path + '/photos/x.png': b'photo'}))
        discord = ('discord.zip', zipped({'messages/c42/messages.csv':
                    'ID,Timestamp,Contents,Attachments\n7,2026-11-28T12:08:00Z,星图,https://example.test/a.png?secret=gone\n'}))
        qq = ('qq.json', encoded({'source': 'qq', 'title': '群乙', 'messages': [
            {'speaker': '甲', 'text': 'QQ 原话', 'timestamp': '2026-11-28T12:08:00Z'}]}))
        wechat = ('微信.zip', zipped({'records.json': encoded({'source': 'wechat', 'title': '群丙', 'messages': [
            {'speaker': '乙', 'text': '微信原话', 'media': ['image.png']}]}), 'image.png': b'photo'}))
        bad = ('bad.zip', zipped({'../outside.txt': '甲：内容\n乙：原话'}))
        found, warnings = chat_sources.inspect([instagram, discord, qq, wechat, bad], {})
        records = list(found.values())
        self.assertEqual([item['source'] for item in records], ['instagram', 'discord', 'qq', 'wechat'])
        self.assertEqual([r['speaker'] for r in records[0]['messages']], ['本人', '小鱼'])
        self.assertIn('path', records[0]['messages'][1]['media'][0])
        self.assertEqual(records[1]['messages'][0]['media'], [{'name': 'https://example.test/a.png'}])
        self.assertEqual(records[1]['messages'][0]['original_id'], '7')
        self.assertEqual(warnings[0]['file'], 'bad.zip')
        self.assertIn('不安全', warnings[0]['reason'])


class PluginFlowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-import-plugin-')
        self.addCleanup(temp.cleanup)
        self.chat = GroupChat(pathlib.Path(temp.name) / 'work',
                              members={'gpt': FakeMember('GPT'), 'claude': FakeMember('Claude')},
                              models=FakeModels(), autosave_seconds=3600).start()
        self.addCleanup(lambda: (self.chat.caretaker.stop(save=False), self.chat.net.db.close()))
        self.app = web.WebApp(self.chat)

    def act(self, suffix, **body):
        return self.app.act('chat_import_work_' + suffix, body)

    def test_workspace_confirmation_batch_and_shared_attributed_recall(self):
        for member in self.chat.members.values():
            member.send = Mock(side_effect=AssertionError('no model call during import'))
        files = payload(chatgpt(), whatsapp())
        preview = self.act('preview', files=files)
        records = preview['conversations']
        self.assertEqual([r['owner'] for r in records], ['gpt', None])
        identifiers = [row['id'] for row in records]
        claude = memory_tools.MemoryTools(self.chat, 'claude')
        self.assertNotIn('记录苍鹭暗号', claude.run('memory_search', {'query': '苍鹭'}))
        with self.assertRaisesRegex(ValueError, '预览已失效'):
            self.act('confirm', id='incorrect', conversations=identifiers)
        with self.assertRaisesRegex(ValueError, '归属'):
            self.act('confirm', id=preview['id'], conversations=identifiers)
        self.assertNotIn('记录苍鹭暗号', claude.run('memory_search', {'query': '苍鹭'}))
        confirmed = self.act('confirm', id=preview['id'], conversations=identifiers, owners={identifiers[1]: 'claude'})
        self.assertEqual(len(confirmed['saved']), 2)
        self.assertEqual(self.chat.net.care_recent_originals(10), [])
        result = claude.run('memory_search', {'query': '苍鹭'})
        line = json.loads(next(line for line in result.splitlines() if line.startswith('[导入的旧聊天原话')).split('] ', 1)[1])
        self.assertEqual((line['source'], line['owner'], line['speaker'], line['filename']),
                         ('chatgpt', 'GPT', '助手', 'conversations.json'))
        self.assertIn('记录苍鹭暗号', claude.run('memory_open', {'chapter': line['reference']}))
        original = self.act('media', media=2)
        self.assertEqual((original['name'], base64.b64decode(original['data'])), ('voice.opus', b'original-audio'))
        self.assertEqual(self.chat.net.db.execute('SELECT count(*) FROM work_import_media').fetchone()[0], 3)
        preview = self.act('preview', files=files)
        again = self.act('confirm', id=preview['id'], conversations=identifiers, owners={identifiers[1]: 'claude'})
        self.assertEqual(again, {'saved': [], 'existing': confirmed['saved']})
        for member in self.chat.members.values():
            member.send.assert_not_called()

    def test_assistant_tool_uses_only_current_visible_attachments_and_delivers_a_batch(self):
        file = ('history.jsonl', claude_code('one', '竹林'))
        original = self.chat.net.record('user', '请整理导出文件')
        self.chat._keep_attachments(original, [attachments.from_bytes(*file)])
        stats = {}
        with self.chat._task_scope({'claude': {'since': original}}), deliveries.round_delivery(stats):
            tool = memory_tools.MemoryTools(self.chat, 'claude', stats)
            self.assertIn('只能填写', tool.run('chat_import_files', {'path': '../private.txt'}))
            found = json.loads(tool.run('chat_import_files', {}))['conversations']
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]['owner'], 'claude')
            self.assertEqual(json.loads(tool.run('chat_import_files', {'query': '竹林'}))['conversations'], found)
            self.assertEqual(json.loads(tool.run('chat_import_files', {'query': '沙滩'}))['conversations'], [])
            readonly = memory_tools.MemoryTools(self.chat, 'claude', {'readonly_round': True})
            selection = {'conversations': [found[0]['id']]}
            self.assertIn('只读轮', readonly.run('chat_import_files', selection))
            self.assertIn('已写入交付文件', tool.run('chat_import_files', selection))
        name, data = stats['delivery_files'][0]
        self.assertTrue(name.endswith('.zip'))
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            record = json.loads(package.read('import.json'))['conversations'][0]
            self.assertEqual(record['messages'][-1]['text'], '竹林')
        self.assertIn('本轮选择', memory_tools.MemoryTools(self.chat, 'claude').run('chat_import_files', {}))
        self.chat.plugins.set_state('chat-import', False)
        self.assertIn('未启用', memory_tools.MemoryTools(self.chat, 'claude').run('chat_import_files', {}))

    def test_ai_search_and_sample_only_lead_to_a_pending_card(self):
        original = self.chat.net.record('user', '把两段旧聊天导入', lane='导入测试')
        self.chat._keep_attachments(original, [attachments.from_bytes(*item) for item in (chatgpt(), whatsapp())])
        with self.chat._task_scope({'claude': {'since': original}}):
            tool = memory_tools.MemoryTools(self.chat, 'claude', {'readonly_round': True})
            search = tool.run('search_chat_sources', {'platform': 'chatgpt', 'query': '苍鹭'})
            self.assertNotIn('记录苍鹭暗号', search)
            row, = json.loads(search)['conversations']
            self.assertTrue(row['time_span'])
            self.assertIn('记录苍鹭暗号', tool.run('preview_chat_sample', {'session_id': row['id']}))
            found = json.loads(tool.run('search_chat_sources', {}))['conversations']
            ids = [row['id'] for row in found]
            self.assertIn('已在当前聊天', tool.run('request_chat_import', {'conversations': ids}))
            self.assertIn('已在当前聊天', tool.run('request_chat_import', {'conversations': ids}))
        card, = self.app.state()['chat_import_cards']
        self.assertEqual((card['after'], card['lane']), (original, '导入测试'))
        self.assertNotIn('记录苍鹭暗号', tool.run('memory_search', {'query': '苍鹭'}))
        sample = self.app.act('chat_import_card_sample', {'id': card['id'], 'session_id': ids[0]})['sample']
        self.assertEqual(sample[0]['text'], '记录苍鹭暗号。')
        with self.assertRaisesRegex(ValueError, '归属'):
            self.app.act('chat_import_card_confirm', {'id': card['id'], 'conversations': ids})
        result = self.app.act('chat_import_card_confirm', {'id': card['id'], 'conversations': ids,
                                                          'owners': {ids[1]: 'claude'}})
        self.assertEqual(result, {'count': 2, 'existing': 0})
        self.assertIn('"owner": "GPT"', tool.run('memory_search', {'query': '苍鹭'}))
        self.assertEqual(self.app.state()['chat_import_cards'], [])
        with self.assertRaisesRegex(ValueError, '已失效'):
            self.app.act('chat_import_card_confirm', {'id': card['id'], 'conversations': ids})
