"""Import through the window actions against temporary, searchable containers."""
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, UTC
import hashlib
from io import BytesIO
import json
from pathlib import Path
import random
import threading
import time
import unittest
from unittest.mock import patch
import wave
import zipfile
import zlib

from memorynet import (chat_archive, chat_drafting, imported_transcript, life_voice, memory_tools, original_profile, own,
                       persona_biography, protect, web, web_import, web_voice)
from memorynet.net import MemoryNet
from tests.test_chat_import import reading_lines, reading_note
from tests.test_chat_sources import chatgpt, encoded, payload, whatsapp
from tests import test_two_rooms


CLAUDE = ('claude.json', encoded([{'name': '旧工作聊天', 'chat_messages': [
    {'sender': 'human', 'text': '把蓝桥留在旧记录里', 'uuid': 'a', 'created_at': '2026-10-02T12:00:00Z'},
    {'sender': 'assistant', 'text': '我把蓝桥画进了草图', 'uuid': 'b', 'created_at': '2026-10-02T12:02:00Z'},
]}]))


def virtual_biography_reply(event='雾港守灯', sequel='北堤重建'):
    return json.dumps({
        'name': '照汐', 'text': '说话简短。心情和相处：高兴就会哼歌，低落时先听人说完。', 'reply': '角色卡和生平已拟好。',
        'appearance': {'style': 'anime', 'source_work': '雾灯'},
        'biography': {
            'background': [{'id': 'origin', 'title': '出身和家庭', 'text': '灯塔镇长大，父亲修钟，最在意守诺。',
                            'source': 'user', 'reference': '灯塔镇设定', 'timing': 'before'}],
            'events': [{'id': 'mist', 'title': '雾港事故', 'text': event, 'start': '第六年秋', 'people': '照汐、灯塔长',
                        'impact': '学会先救人再管灯', 'source': 'canon', 'reference': '虚构测试作品《雾灯》第一章',
                        'timing': 'before'},
                       {'id': 'pier', 'title': '北堤重建', 'text': sequel, 'start': '第七年春', 'people': '照汐、船匠',
                        'impact': '开始信任他的判断', 'source': 'ai', 'depends': ['mist'], 'timing': 'after'}],
            'relationships': [{'id': 'keeper', 'title': '灯塔长', 'text': '先是师徒，后来一起守灯。',
                               'source': 'canon', 'depends': ['mist'], 'timing': 'before'}],
            'memories': [{'id': 'lamp', 'title': '旧煤油灯', 'text': '拧紧铜盖时还能闻到松脂和海水。',
                          'source': 'ai', 'reference': '按氛围补写', 'timing': 'before'}],
        },
    }, ensure_ascii=False)


class AssistantTests(unittest.TestCase):
    def setUp(self):
        rooms = test_two_rooms.TwoRoomsTests()
        rooms.setUp()
        self.addCleanup(rooms.doCleanups)
        self.work, self.app, _ = rooms.open()
        self.life = self.work.sibling
        self.app.login_status['deepseek'] = (True, '可用')
        self.rooms = rooms

    def call(self, action, stage=None, *, room=None, kind='work', **body):
        room = room or self.work
        return self.app.window_action('import_assistant_' + action,
                                      {'space': room.space_id, 'kind': kind, 'id': stage and stage['id'], **body})

    def draft(self, stage, **body):
        estimated = self.call('draft_estimate', stage, **body)
        return self.call('draft', stage, confirmation=estimated['confirmation'], **body)

    def create(self, action, **body):
        return self.app.window_action('space', {'do': 'create_' + action, **body})

    def reply(self, stage, **context):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            result = self.call('status', stage, **context)
            if result['state'] not in ('waiting', 'running'):
                return result
            time.sleep(.01)
        self.fail('The import assistant did not reply')

    def start_voice_wizard(self, samples):
        self.work.spaces.set_guide({'done': True})
        ctx = {'kind': 'card', 'creation': True}
        self.create('start', kind='life', wizard=True)
        self.create('page', page='look', route='files', draft={'companion': 'deepseek'})
        archive = BytesIO()
        with zipfile.ZipFile(archive, 'w') as pack:
            pack.writestr('对话.json', encoded({'title': '假聊天', 'messages': [
                {'speaker': '访客', 'text': '访客录音', 'media': ['guest.wav']},
                {'speaker': '小灯', 'text': '第一条', 'media': ['first.wav']},
                {'speaker': '小灯', 'text': '第二条', 'media': ['second.wav']},
            ]}))
            for name, raw in zip(('first.wav', 'second.wav', 'guest.wav'), samples):
                pack.writestr(name, raw)
        card = ('角色.json', encoded({'spec': 'chara_card_v2',
                                   'data': {'name': '小灯', 'description': '虚构的验收角色。'}}))
        stage = self.call('files', self.call('open', **ctx), files=payload(('假聊天.zip', archive.getvalue()), card), **ctx)
        key, card_id = stage['conversations'][0]['id'], stage['cards'][0]['id']
        staged = next(value for value in web_import.chat_import._manager(self.app).assistants.values()
                      if value['id'] == stage['id'])
        staged['wizard_review'] = {'id': 'fake-review', 'card': card_id, 'more': '', 'revision': None, 'checks': []}
        done = self.call('confirm', stage, card=card_id, conversations=[key],
                         roles={key: {'speaker': '小灯', 'user': '访客'}}, **ctx)
        prepared = self.call('finish', done, voice_step=True, **ctx)
        self.create('choose', companion=prepared['companion'])
        self.assertEqual(self.app.view.spaces.creation()['page'], 'voice')
        return self.app.view, prepared['companion']

    def test_new_companion_clones_only_confirmed_recordings_and_uses_them_for_replies(self):
        def wav(sample):
            output = BytesIO()
            with wave.open(output, 'wb') as audio:
                audio.setparams((1, 2, web_voice.CLONE_RATE, 0, 'NONE', 'not compressed'))
                audio.writeframes(sample * (2 * web_voice.CLONE_RATE))
            return output.getvalue()

        first, second, guest = [wav(bytes((sample, 0))) for sample in range(1, 4)]
        prior = self.life.net.folder
        life_voice.settings(self.life, enabled=True, selection='male_2')
        room, member = self.start_voice_wizard((first, second, guest))

        def call(action, **body):
            return self.app.window_action('voice_clone_' + action, {'space': room.space_id, **body})

        def finish():
            until = time.monotonic() + 5
            while time.monotonic() < until:
                result = call('status')
                if result['state'] != 'running':
                    return result
                time.sleep(.01)
            self.fail('Voice clone did not finish')

        with patch.object(life_voice, 'clone_runtime', return_value=None):
            options = call('options')
            self.assertFalse(options['installed'])
            with self.assertRaisesRegex(ValueError, 'Qwen3-TTS'):
                call('start')
        self.assertEqual([source['label'] for source in options['sources']], ['第一条', '第二条'])
        selected = [[source['line'], source['index']] for source in options['sources']]
        imported = imported_transcript.items(room.net)['items']
        guest_line = next(row['line'] for row in imported if row['role'] == 'user')
        combined = web_voice.CLONE_PAUSE.join(life_voice.pcm(raw)[0] for raw in (first, second))
        entered, release = threading.Event(), threading.Event()

        def synthesize(value, *_):
            self.assertEqual(life_voice.pcm(base64.b64decode(value['clip']))[0], combined)
            entered.set()
            self.assertTrue(release.wait(5))
            return first

        with (patch.object(life_voice, 'clone_runtime', return_value=True),
              patch.object(life_voice.Engines, 'hear', return_value='第一条。第二条。') as hear,
              patch.object(life_voice, 'synthesize_clone', side_effect=life_voice.VoiceError('本地合成失败'))):
            with self.assertRaisesRegex(ValueError, '同意'):
                call('start', sources=selected)
            with self.assertRaisesRegex(ValueError, '属于'):
                call('start', sources=[[guest_line, 0]], consent=True)
            hear.assert_not_called()
            call('start', sources=selected, consent=True)
            self.assertEqual(finish(), {'state': 'error', 'error': '本地合成失败'})
            self.assertFalse(life_voice.has_clone(room.net))

        with (patch.object(life_voice, 'clone_runtime', return_value=True),
              patch.object(life_voice.Engines, 'hear', return_value='第一条。第二条。') as hear,
              patch.object(life_voice, 'synthesize_clone', side_effect=synthesize) as speech):
            self.assertEqual(call('start', sources=selected, consent=True)['state'], 'running')
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(call('start', sources=selected, consent=True)['state'], 'running')
            finally:
                release.set()
            self.assertEqual(finish()['state'], 'ready')
            self.assertFalse(life_voice.has_clone(room.net))
            self.assertEqual(base64.b64decode(call('preview')['audio']), first)
            self.assertEqual(call('use')['state'], 'done')
            self.assertEqual(call('start', sources=selected, consent=True)['state'], 'done')
            hear.assert_called_once()
            speech.assert_called_once()
            self.create('page', page='done')
            self.create('finish')
            self.assertFalse(room.spaces.creation())
            room.viewed = lambda: True
            long_reply = ('刚才雨停了，我把窗户打开了一点，让晚风吹进来。桌上的茶还温着，我们可以慢慢喝。'
                          '今天的事情不用急着说完，等你想开口的时候，我就在这儿听。要是累了，我们就一起安静地坐一会儿。')
            with patch.object(room.pulse, 'allows', side_effect=lambda key: key == 'instant_reply'):
                row = room._record_round_answer(member, '我在呢。', room.net.record, None, ('', ''), voice_requested=True)
                self.assertEqual(life_voice.read(room, row, 'wav'), first)
                self.assertEqual(speech.call_count, 2)
                row = room._record_round_answer(member, long_reply, room.net.record, None, ('', ''), voice_requested=True)
            self.assertEqual(life_voice.read(room, row, 'wav'), first)
            self.assertEqual(speech.call_count, 3)
            self.assertEqual(speech.call_args.args[1], long_reply)
            self.assertEqual(life_voice.settings(room), {'enabled': True, 'selection': 'clone'})
            life_voice.settings(room, enabled=False, selection='clone')
            self.assertEqual(life_voice.settings(room), {'enabled': False, 'selection': 'clone'})
            self.assertTrue(protect.sealed(room.net._meta(life_voice.CLONE_META)))
        self.app.switch_to('default')
        self.assertEqual(life_voice.settings(self.app.view), {'enabled': True, 'selection': 'male_2'})
        previous = MemoryNet(prior, read_only=True)
        try:
            self.assertFalse(life_voice.has_clone(previous))
        finally:
            previous.close()

    def test_uploaded_reference_can_be_auditioned_and_discarded(self):
        output = BytesIO()
        with wave.open(output, 'wb') as audio:
            audio.setparams((1, 2, web_voice.CLONE_RATE, 0, 'NONE', 'not compressed'))
            audio.writeframes(b'\x01\x00' * (4 * web_voice.CLONE_RATE))
        raw = output.getvalue()
        room, _ = self.start_voice_wizard(())

        def call(action, **body):
            return self.app.window_action('voice_clone_' + action, {'space': room.space_id, **body})

        file = {'name': '获准使用的录音.wav', 'data': base64.b64encode(raw).decode('ascii')}
        with (patch.object(life_voice, 'clone_runtime', return_value=True),
              patch.object(life_voice.Engines, 'hear', return_value='上传的声音。') as hear,
              patch.object(life_voice, 'synthesize_clone', return_value=raw)):
            self.assertEqual(call('options')['sources'], [])
            with self.assertRaisesRegex(ValueError, '同意'):
                call('start', file=file)
            with self.assertRaisesRegex(ValueError, '音频或视频'):
                call('start', file=dict(file, name='playlist.m3u'), consent=True)
            with patch.object(web_voice.attachments, 'find_ffmpeg', return_value=None):
                with self.assertRaisesRegex(ValueError, '缺少音频转换组件'):
                    call('start', file=dict(file, name='参考录音.mp4'), consent=True)
            call('start', file=file, consent=True)
            until = time.monotonic() + 5
            while (status := call('status'))['state'] == 'running' and time.monotonic() < until:
                time.sleep(.01)
            self.assertEqual(status['state'], 'ready', status)
            self.assertEqual(hear.call_args.args[0], raw)
            self.assertEqual(base64.b64decode(call('preview')['audio']), raw)
            call('discard')
            self.assertFalse(life_voice.has_clone(room.net))
            self.assertEqual(call('status')['state'], 'idle')

    def test_new_companion_can_pick_and_audition_one_of_the_bundled_voices(self):
        life_voice.settings(self.life, enabled=False, selection='male_2')
        room, _ = self.start_voice_wizard(())

        def call(action, **body):
            return self.app.window_action('voice_clone_' + action, {'space': room.space_id, **body})

        self.assertEqual(call('options')['selection'], 'male_2')
        sample = life_voice.DefaultSpeaker('female_3').preview(life_voice.language())
        self.assertEqual(base64.b64decode(call('sample', selection='female_3')['audio']), sample)
        with self.assertRaisesRegex(ValueError, '试听'):
            call('sample', selection='clone')
        with self.assertRaisesRegex(ValueError, '音色'):
            call('default', selection='clone')
        call('default', selection='female_3')
        self.assertEqual(life_voice.settings(room), {'enabled': True, 'selection': 'female_3'})
        life_voice.settings(room, enabled=False, selection='male_1')
        self.assertEqual(life_voice.settings(room), {'enabled': False, 'selection': 'male_1'})
        self.app.switch_to('default')
        self.assertEqual(life_voice.settings(self.app.view), {'enabled': False, 'selection': 'male_2'})

    def test_work_preview_confirm_retry_and_reimport_with_different_filename(self):
        self.work.set_name('claude', '纸鸢')
        stage = self.call('open')
        stage = self.call('files', stage, files=payload(CLAUDE, chatgpt(), whatsapp()))
        rows = stage['conversations']
        self.assertEqual([r['owner'] for r in rows], ['claude', None, None])
        self.assertEqual(rows[0]['sample'][1]['text'], '我把蓝桥画进了草图')
        self.assertEqual(len(rows[0]['time_span']), 2)
        chosen = [r['id'] for r in rows]
        with self.assertRaisesRegex(ValueError, '归属'):
            self.call('confirm', stage, conversations=chosen)
        with self.assertRaisesRegex(ValueError, '完成'):
            self.call('finish', stage)
        self.assertEqual(chat_archive.search(self.work.net, '蓝桥', self.work.label), [])
        owners = {chosen[1]: 'deepseek', chosen[2]: 'claude'}
        with patch.object(chat_archive, 'save', side_effect=OSError('模拟写入失败')):
            with self.assertRaisesRegex(ValueError, '重试'):
                self.call('confirm', stage, conversations=chosen, owners=owners)
        self.assertEqual(self.call('status', stage)['conversations'], rows)
        saved = self.call('confirm', stage, conversations=chosen, owners=owners)
        self.assertEqual(saved['result']['saved'], 3)
        self.assertEqual(self.call('confirm', stage, conversations=chosen, owners=owners), saved)
        self.assertTrue(self.call('finish', stage)['ready'])
        self.assertTrue(self.call('finish', stage)['ready'])
        quotes = chat_archive.search(self.work.net, '蓝桥', self.work.label)
        details = [json.loads(line.split('] ', 1)[1]) for line in quotes]
        self.assertEqual({(row['source'], row['speaker_role'], row['original_id']) for row in details},
                         {('claude', '用户', 'a'), ('claude', '外部助手', 'b')})
        self.assertEqual(self.work.net.care_recent_originals(5), [])
        stage = self.call('files', self.call('open'), files=payload(('另一份文件名.json', CLAUDE[1])))
        again = self.call('confirm', stage, conversations=[stage['conversations'][0]['id']])
        self.assertEqual(again['result'], {'saved': 0, 'existing': 1})

    def test_companion_owner_takes_priority_and_quotes_stay_in_single(self):
        self.rooms.add_companion(self.app, 'second', '第二位')
        stage = self.call('open', room=self.life, kind='life')
        stage = self.call('files', stage, room=self.life, kind='life', files=payload(CLAUDE))
        row, = stage['conversations']
        self.assertEqual((row['source'], row['owner']), ('claude', 'dafeiyu'))
        self.call('confirm', stage, room=self.life, kind='life', conversations=[row['id']])
        self.assertEqual(chat_archive.search(self.work.net, '蓝桥', self.work.label), [])
        tool = memory_tools.MemoryTools(self.life, 'dafeiyu')
        result = tool.run('memory_search', {'query': '蓝桥'})
        self.assertIn('"speaker_role": "外部助手"', result)
        self.assertIn('"owner": "大肥鱼"', result)
        single_id = self.life.space_id
        group = self.work.spaces.create('陪伴群', kind='life', life='group', members=['dafeiyu', 'second'])
        self.app.switch_to(group['id'])
        group_room = self.app.view
        with self.assertRaisesRegex(ValueError, '单聊'):
            self.call('open', room=group_room, kind='life')
        self.assertNotIn('蓝桥画进', memory_tools.MemoryTools(group_room, 'dafeiyu').run(
            'memory_search', {'query': '蓝桥'}))
        self.assertEqual(self.work.spaces.single_of('dafeiyu')['id'], single_id)

    def test_life_assistant_uses_confirmed_roles_and_keeps_original_archive(self):
        context = {'room': self.life, 'kind': 'life'}
        raw = '甲：累了？\n乙：嗯。\n甲：困了？\n乙：嗯嗯。\n甲：睡吗？\n乙：睡醒继续聊。'
        stage = self.call('open', **context)
        stage = self.call('files', stage, files=payload(('聊天.txt', raw.encode('utf-8'))), **context)
        row, = stage['conversations']
        self.assertEqual(row['profile_roles'], {'speaker': '', 'user': ''})
        key = row['id']
        with self.assertRaisesRegex(ValueError, '发言人'):
            self.call('confirm', stage, conversations=[key], roles={key: {'speaker': '另一位'}}, **context)
        member = self.work.work_members['deepseek']
        with patch.object(member, 'send', return_value='[]') as send:
            done = self.call('confirm', stage, conversations=[key], roles={key: {'speaker': '乙', 'user': '甲'}},
                             draft_profile=False, **context)
            send.assert_not_called()
        self.assertEqual(done['result'], {'saved': 1, 'existing': 0, 'profile': True})
        body = {'member': 'dafeiyu'}
        source, = self.app.act('chat_import_status', body)['imports']
        profile = self.app.act('chat_import_profile', dict(body, source=source['id']))
        self.assertTrue(profile['can_draft'])
        entries = {entry['id']: entry for entry in profile['entries']}
        self.assertEqual(entries['length']['evidence'], [2, 4, 6])
        self.assertEqual(self.life.net.db.execute('SELECT count(*) FROM work_import_lines').fetchone()[0], 6)
        self.assertEqual(own.speech_matches(self.life.net, 'dafeiyu', '继续聊'), [])

        imported = self.app.act('chat_import_preview', dict(body, name='聊天.txt', text=raw))
        plan = self.app.act('chat_import_plan', dict(body, id=imported['id'], ordinal=0, speaker='乙', user='甲'))
        again = self.app.act('chat_import_start', dict(body, id=imported['id'], plan=plan['id'], organize=False))
        self.assertEqual(again['id'], source['id'])
        self.assertEqual(own.speech_matches(self.life.net, 'dafeiyu', '继续聊'), ['睡醒继续聊。'])
        self.assertEqual(self.app.act('chat_import_profile', dict(body, source=source['id'])), profile)

    def test_life_import_opens_her_window_on_the_newest_hundred_lines(self):
        room = {'room': self.life, 'kind': 'life'}
        space = {'space': [self.life.space_id]}

        def confirm(name, start, count, ta='方舟', user='用户'):
            raw = b'\n'.join(encoded(dict(c='friend', n='方舟', me=i % 2, t=start + i, x=f'{name}第{i}条'))
                             for i in range(count))
            stage = self.call('files', self.call('open', **room), files=payload((name + '.jsonl', raw)), **room)
            key = stage['conversations'][0]['id']
            with patch.object(self.work.work_members['deepseek'], 'send', return_value='[]'):
                done = self.call('confirm', stage, conversations=[key], roles={key: {'speaker': ta, 'user': user}},
                                 draft_profile=False, **room)
            self.call('finish', done, **room)
            return done['result']

        self.assertEqual(self.app.window_read('/api/imported-transcript', space), ({'items': []},))
        newest = int(datetime(2026, 1, 1, 12).timestamp())  # local noon: the same day in any time zone
        confirm('新', newest, 130)
        confirm('旧', 1700000000, 30)  # imported later but older: the window keeps the newer chat
        shown, = self.app.window_read('/api/imported-transcript', space)
        items = shown['items']
        self.assertEqual(len(items), 100)
        self.assertEqual((items[0]['text'], items[-1]['text']), ('新第30条', '新第129条'))
        self.assertEqual({(i['role'], i['member']) for i in items}, {('ta', 'dafeiyu'), ('user', None)})
        self.assertTrue(items[0]['sent_at'].startswith('2026-01-01'))
        self.assertEqual(self.life.net.care_recent_originals(5), [])  # the live chat is untouched
        with self.assertRaisesRegex(ValueError, '没有这份媒体'):
            self.app.window_read(f'/api/imported-media/{items[0]["line"]}/0', space)
        with self.assertRaisesRegex(ValueError, '没有这份媒体'):
            self.app.window_read(f'/api/imported-media/{items[0]["line"] - 1}/0', space)  # older than the window
        work, = self.app.window_read('/api/imported-transcript', {'space': [self.work.space_id]})
        self.assertEqual(work, {'items': []})

        # her model reads the same window as dated reference, never the profile holdout (review 12-03)
        store = own.of(self.life.net)
        with store.lock:
            held = {text for (text,) in store.db.execute(
                "SELECT l.text FROM external_lines l JOIN external_holdout h USING(chat,line) "
                "JOIN external_chats c ON c.id=l.chat WHERE c.member='dafeiyu'")}
        window = {item['text'] for item in items}
        self.assertTrue(held & window)
        whole = str(self.life.life_prompt('dafeiyu', ['dafeiyu'], '还记得吗', '', []))
        self.assertIn('最后的原话', whole)  # the older quote path is in the same prompt and follows the same rules
        self.assertFalse({text for text in held if f'"{text}"' in whole})
        prompt = whole.partition('[窗口开头导入的旧聊天]')[2]
        self.assertTrue(prompt)
        self.assertIn('"2026-01-01', prompt)
        self.assertIn('新第129条', prompt)
        self.assertFalse({text for text in held if f'"{text}"' in prompt})
        self.assertIn('更早的部分没放进来', prompt)  # a budget, not all 100 lines every round
        self.assertNotIn('新第30条"', prompt)

        def resume(start):
            with store.lock:
                original_profile.save_creation_settings(store.db, 'dafeiyu', {'resume': {'from': start}})
                store.db.commit()
            return str(self.life.life_prompt('dafeiyu', ['dafeiyu'], '还记得吗', '', []))

        whole = resume('2025年12月')  # every window line is later than the start, nor may the older path quote one
        self.assertNotIn('[窗口开头导入的旧聊天]', whole)
        self.assertIn('"旧第29条"', whole)  # the 2023 chat is earlier and still quoted
        self.assertNotIn('"新第', whole)
        whole = resume('从刚认识的时候')  # no date to cut at: nothing is fed by either path
        self.assertNotIn('[窗口开头导入的旧聊天]', whole)
        self.assertNotIn('最后的原话', whole)
        self.assertNotIn('[相关旧事', whole)
        self.assertIn('新第129条', resume('2026-01-01'))

        # confirming the same chat again through the normal entry with the roles swapped moves who is who
        # in the window and for the model, keeps her profile's first mapping and copies no line again
        with self.life.net.lock:
            lines = self.life.net.db.execute('SELECT count(*) FROM work_import_lines').fetchone()[0]
        with store.lock:
            profiled = store.db.execute("SELECT speaker, user FROM external_chats WHERE member='dafeiyu'").fetchall()
        self.assertEqual(confirm('新', newest, 130, ta='用户', user='方舟')['profile_kept'], 'window')
        roles = {(i['speaker'], i['role']) for i in self.app.window_read('/api/imported-transcript', space)[0]['items']}
        self.assertEqual(roles, {('用户', 'ta'), ('方舟', 'user')})
        with self.life.net.lock:
            self.assertEqual(self.life.net.db.execute('SELECT count(*) FROM work_import_lines').fetchone()[0], lines)
        with store.lock:
            self.assertEqual(store.db.execute("SELECT speaker, user FROM external_chats WHERE member='dafeiyu'").fetchall(),
                             profiled)
        swapped = resume('').partition('[窗口开头导入的旧聊天]')[2]
        self.assertIn('"你", "新第129条"', swapped)  # line 129 was said by 用户, who is her now
        self.assertFalse({text for text in held if f'"{text}"' in resume('')})

        tool = memory_tools.MemoryTools(self.life, 'dafeiyu')
        marker = '新第128条'
        visible = next(item for item in items if item['text'] == marker)
        held_item = next(item for item in items if item['text'] in held)
        reference = {'chapter': f'导入{visible["line"]}'}
        self.assertIn(marker, tool.run('memory_open', reference))
        self.assertIn(f'导入{visible["line"]}"', tool.run('memory_search', {'query': marker}))
        self.assertNotIn(held_item['text'], tool.run('memory_open', {'chapter': f'导入{held_item["line"]}'}))
        self.assertNotIn(f'导入{held_item["line"]}"', tool.run('memory_search', {'query': held_item['text']}))
        resume('2025-12-01')
        self.assertNotIn(marker, tool.run('memory_open', reference))
        self.assertNotIn(f'导入{visible["line"]}"', tool.run('memory_search', {'query': marker}))
        resume('')

        # the older chat swapped again: the window keeps the newer chat, so the notice says nothing was corrected
        self.assertEqual(confirm('旧', 1700000000, 30, ta='用户', user='方舟')['profile_kept'], 'none')
        roles = {(i['speaker'], i['role']) for i in self.app.window_read('/api/imported-transcript', space)[0]['items']}
        self.assertEqual(roles, {('用户', 'ta'), ('方舟', 'user')})

        # another archived session, never profiled (as older or work-area imports are), with the same names and
        # words: none of its lines reach her model
        kept = '新第128条'
        self.assertNotIn(kept, held)
        raw = b'\n'.join(encoded(dict(c='friend', n='方舟', me=i % 2, t=1600000000 + i, x=f'新第{i}条'))
                         for i in range(120, 130)) + b'\n' + encoded(dict(c='friend', n='方舟', me=0, t=1600000200, x='抄来的'))
        stage = self.call('files', self.call('open', **room), files=payload(('抄.jsonl', raw)), **room)
        with patch.object(web_import.chat_import, 'stage_profiles', return_value=None):
            done = self.call('confirm', stage, conversations=[stage['conversations'][0]['id']], **room)
        self.call('finish', done, **room)
        self.assertEqual(done['result']['saved'], 1)
        quotes = chat_archive.companion_context(self.life.net, 'dafeiyu', '嗯')
        self.assertNotIn('抄来的', quotes)
        self.assertNotIn(kept, quotes)

        # a second session with exactly the same speakers and words as the profiled one, at other times, confirmed
        # through the normal entry: it shares the profile's words but is not its source, so its dates never reach
        # her model, while the profiled session in the window still does (review 12-04)
        def linked():
            with self.life.net.lock:
                return self.life.net.db.execute('SELECT chat FROM imported_sources WHERE profile<>0 ORDER BY chat').fetchall()
        before = linked()
        self.assertEqual(len(before), 2)  # 新 and 旧, each its own profile's source
        confirm('新', int(datetime(2025, 6, 1, 12).timestamp()), 130)
        self.assertEqual(linked(), before)
        whole = resume('')
        self.assertIn('新第129条', whole.partition('[窗口开头导入的旧聊天]')[2])
        self.assertNotIn('2025-06-01', whole)
        self.assertNotIn('2025-06-01', chat_archive.companion_context(self.life.net, 'dafeiyu', '嗯'))

    def test_imported_wechat_times_keep_the_users_own_day_across_midnight(self):
        # WeChat/QQ give Unix times, stored as UTC. Shown in the window, in her model's history and against the
        # continuation start, a line belongs to the day on the user's own clock (review 12-04).
        room = {'room': self.life, 'kind': 'life'}
        evening, small_hours = datetime(2026, 11, 16, 21), datetime(2026, 11, 17, 1)
        rows = [dict(c='friend', n='方舟', me=i % 2, t=int(start.timestamp()) + i * 60, x=f'{name}第{i}条')
                for start, name in ((evening, '晚上'), (small_hours, '凌晨')) for i in range(40)]
        stage = self.call('files', self.call('open', **room), files=payload(('夜.jsonl', b'\n'.join(map(encoded, rows)))),
                          **room)
        key = stage['conversations'][0]['id']
        with patch.object(self.work.work_members['deepseek'], 'send', return_value='[]'):
            done = self.call('confirm', stage, conversations=[key], roles={key: {'speaker': '方舟', 'user': '用户'}},
                             draft_profile=False, **room)
        self.call('finish', done, **room)
        items = self.app.window_read('/api/imported-transcript', {'space': [self.life.space_id]})[0]['items']
        self.assertEqual((items[0]['sent_at'], items[40]['sent_at']), ('2026-11-16 21:00', '2026-11-17 01:00'))

        store = own.of(self.life.net)
        with store.lock:
            original_profile.save_creation_settings(store.db, 'dafeiyu', {'resume': {'from': '2026年11月16日'}})
            store.db.commit()
        profile = imported_transcript.profile_lines(store, 'dafeiyu')  # the lines old events may rest on
        kept = {text for _, text in profile['lines'].values()}
        self.assertTrue(kept and all(text.startswith('晚上') for text in kept))
        self.assertGreater(len(kept), 30)
        window = str(self.life.life_prompt('dafeiyu', ['dafeiyu'], '还记得吗', '', [])).partition('[窗口开头导入的旧聊天]')[2]
        self.assertIn('"2026-11-16 21:', window)
        self.assertIn('晚上第39条', window)
        self.assertNotIn('凌晨', window)

    def test_millisecond_and_zoneless_times_link_and_older_archives_link_once_checked(self):
        # The archive keeps a source's own time (Instagram milliseconds, a Telegram time without a zone) and her
        # profile keeps the import's reading of it: both are read the import's way, so the session is still its
        # profile's source (review 12-04).
        room = {'room': self.life, 'kind': 'life'}
        noon = datetime(2026, 2, 3, 12, tzinfo=UTC)
        net, store = self.life.net, own.of(self.life.net)

        def confirm(name, data, profiled=True):
            stage = self.call('files', self.call('open', **room), files=payload((name, encoded(data))), **room)
            key = stage['conversations'][0]['id']
            if not profiled:
                with patch.object(web_import.chat_import, 'stage_profiles', return_value=None):
                    return self.call('finish', self.call('confirm', stage, conversations=[key], **room), **room)
            with patch.object(self.work.work_members['deepseek'], 'send', return_value='[]'):
                done = self.call('confirm', stage, conversations=[key], roles={key: {'speaker': '方舟', 'user': '用户'}},
                                 draft_profile=False, **room)
            self.call('finish', done, **room)

        def sources():
            with net.lock:
                return dict(net.db.execute('SELECT chat, profile FROM imported_sources').fetchall())

        def window():
            return str(self.life.life_prompt('dafeiyu', ['dafeiyu'], '还记得吗', '', [])).partition('[窗口开头导入的旧聊天]')[2]

        def instagram(word, start):
            return {'title': '方舟', 'messages': [
                {'sender_name': '方舟' if i % 2 else '用户', 'timestamp_ms': start + i * 60000, 'content': f'{word}第{i}条'}
                for i in reversed(range(40))]}

        def telegram(word, later=0):
            return {'name': '方舟', 'messages': [
                {'type': 'message', 'id': i, 'from': '方舟' if i % 2 else '用户', 'text': f'{word}第{i}条',
                 'date': (noon.replace(tzinfo=None) - timedelta(hours=40 - i - later)).isoformat(),
                 'date_unixtime': str(int(noon.timestamp()))}
                for i in range(41)]}

        confirm('message_1.json', instagram('照片', int(noon.timestamp()) * 1000 - 40 * 60000))
        self.assertTrue(all(sources().values()))
        items = self.app.window_read('/api/imported-transcript', {'space': [self.life.space_id]})[0]['items']
        self.assertRegex(items[-1]['sent_at'], r'^\d{4}-\d\d-\d\d \d\d:\d\d$')  # a date, not 13 digits
        self.assertIn('照片第39条', window())

        confirm('result.json', telegram('电报'))  # newer, zone-less: the export's own clock on both sides (12-11)
        self.assertEqual(len(sources()), 2)
        self.assertTrue(all(sources().values()))
        items = self.app.window_read('/api/imported-transcript', {'space': [self.life.space_id]})[0]['items']
        clock = noon.strftime('%Y-%m-%d %H:%M')
        self.assertEqual((items[-1]['text'], items[-1]['sent_at']), ('电报第40条', clock))
        self.assertIn(f'["{clock}", "用户", "电报第40条"]', window())

        # an older version kept no links: each archived session is checked once on first use and linked when it
        # is the only one that agrees with her profile import
        linked = sources()
        with net.lock:
            net.db.execute('DELETE FROM imported_sources')
            net.db.commit()
        self.assertIn('电报第39条', window())
        self.assertEqual(sources()[max(linked)], linked[max(linked)])
        # profiles saved before line times were kept: the words alone decide, still only when unique
        with net.lock:
            net.db.execute('DELETE FROM imported_sources')
            net.db.commit()
        with store.lock:
            store.db.execute('DELETE FROM external_line_times')
            store.db.commit()
        self.assertIn('电报第39条', window())
        # a second archived session with the same words and no profile of its own makes the source uncertain:
        # neither is linked and none of its lines reach her model, though the window still shows them
        confirm('result.json', telegram('电报', later=24), profiled=False)
        with net.lock:
            net.db.execute('DELETE FROM imported_sources')
            net.db.commit()
        self.assertNotIn('电报第', window())
        self.assertNotIn('电报第', chat_archive.companion_context(net, 'dafeiyu', '电报'))
        self.assertFalse(sources()[max(linked)])
        self.assertTrue(self.app.window_read('/api/imported-transcript', {'space': [self.life.space_id]})[0]['items'])

        # An undated copy cannot displace a source whose dates were saved in the profile.
        dated = telegram('校对', later=48)
        confirm('result.json', dated)
        confirmed = max(sources())
        without_dates = dict(dated, messages=[dict(line, date='', date_unixtime='') for line in dated['messages']])
        confirm('result.json', without_dates)
        self.assertTrue(sources()[confirmed])
        self.assertEqual(sources()[max(sources())], 0)
        self.assertIn('校对第', window())

    def test_manual_companion_import_saves_large_wechat_export_in_order(self):
        lines = [dict(c='friend', n='方舟', me=i % 2, t=1767231000 + i,
                      x=f'第{i}条\n换行\u2028内容' + 'x' * 4000) for i in range(1100)]
        raw = b'\n'.join(map(encoded, lines))
        limit = web_import.chat_import.MAX_BYTES
        self.assertGreater(len(raw), limit)
        room = {'room': self.life, 'kind': 'life'}
        stage = self.call('open', **room)
        stage = self.call('files', stage, files=payload(('messages.jsonl', raw)), **room)
        self.assertEqual(stage['warnings'], [])
        row, = stage['conversations']
        self.assertEqual((row['title'], row['messages'], row['owner']), ('方舟', len(lines), 'dafeiyu'))
        with patch.object(chat_archive, 'save', wraps=chat_archive.save) as save:
            confirmed = self.call('confirm', stage, conversations=[row['id']], **room)
            with zipfile.ZipFile(BytesIO(save.call_args.args[1])) as archive:
                parts = [entry for entry in archive.infolist() if entry.filename.endswith('.jsonl')]
                self.assertGreater(len(parts), 1)
                self.assertTrue(all(part.file_size <= limit for part in parts))
        self.assertEqual(confirmed['result'], {'saved': 1, 'existing': 0})
        saved = self.life.net.db.execute('SELECT speaker, timestamp, text FROM work_import_lines ORDER BY line').fetchall()
        self.assertEqual([tuple(line) for line in saved],
                         [('用户' if item['me'] else '方舟', datetime.fromtimestamp(item['t'], UTC).isoformat(), item['x'])
                          for item in lines])
        self.call('finish', confirmed, **room)
        again = self.call('files', self.call('open', **room), files=payload(('重命名.jsonl', raw)), **room)
        result = self.call('confirm', again, conversations=[again['conversations'][0]['id']], **room)
        self.assertEqual(result['result'], {'saved': 0, 'existing': 1})

    def test_companion_import_recalls_both_meetings_from_owned_originals(self):
        raw = (Path(__file__).with_name('fixtures') / 'lin_sui_chat.jsonl').read_bytes()
        room = {'room': self.life, 'kind': 'life'}
        stage = self.call('files', self.call('open', **room), files=payload(('lin_sui_chat.jsonl', raw)), **room)
        row, = stage['conversations']
        self.assertEqual(row['messages'], 1043)
        self.call('confirm', stage, conversations=[row['id']], **room)

        query = '江边那个蓝色站牌，我们头两次约见分别怎么样了？'
        context = chat_archive.companion_context(self.life.net, row['owner'], query)
        for original in ('我到了 在站牌', '在馆里 出不来', '站牌下面', '走吧 那家书店五点关'):
            with self.subTest(original=original):
                self.assertIn(original, context)
        # the last meeting, 2025-12-27 in the export's +08:00, is quoted by the user's own day (review 12-04)
        last_day = datetime.fromisoformat('2025-12-27T11:41:00+08:00').astimezone().strftime('%Y-%m-%d')
        self.assertNotIn(last_day, context)
        self.assertEqual(chat_archive.companion_context(self.life.net, 'another-role', query), '')
        fallback = chat_archive.companion_context(self.life.net, row['owner'], '嗯')
        self.assertIn('最后的原话', fallback)
        self.assertIn(last_day, fallback)

    def test_new_work_area_import_resumes_with_only_its_selected_members(self):
        self.app.record_status('claude', True, '可用')
        spaces = self.work.spaces
        spaces.set_guide({'done': True})
        origin = self.work.space_id

        def create(action, **body):
            return self.app.window_action('space', {'do': 'create_' + action, **body})

        start = create('start', kind='work')
        self.assertEqual(start['space']['id'], origin)
        with self.assertRaisesRegex(ValueError, '至少一位'):
            create('choose', name='新工作区', work=[])
        state = create('choose', name='新工作区', work=['claude'])
        target = state['space']['id']
        self.assertNotEqual(target, origin)
        self.assertEqual([m['id'] for m in state['members']], ['claude'])
        self.assertEqual(create('choose', name='新工作区', work=['claude'])['space']['id'], target)
        current = self.app.view
        stage = self.call('open', room=current, creation=True)
        stage = self.call('files', stage, room=current, creation=True, files=payload(CLAUDE))
        row, = stage['conversations']
        self.assertEqual(row['owner'], 'claude')
        with self.assertRaisesRegex(ValueError, '完成或取消'):
            create('finish')
        with self.assertRaisesRegex(ValueError, '完成新建空间'):
            self.app.window_action('send', {'space': target, 'text': '还在导入'})
        web_import.chat_import._manager(self.app).assistants.clear()
        with patch.object(current, 'spaces', type(spaces)(spaces.root)):
            restored = self.call('open', room=current, creation=True)
            self.assertEqual(restored['conversations'], [row])
        self.call('confirm', restored, room=current, creation=True, conversations=[row['id']])
        self.call('finish', restored, room=current, creation=True)
        self.assertIsNone(create('finish')['creation'])
        self.assertIn('蓝桥', '\n'.join(chat_archive.search(current.net, '蓝桥', current.label)))
        self.assertFalse(list(spaces.root.glob('welcome-*.mns')))
        self.app.switch_to(origin)
        self.assertIn('deepseek', self.app.view.members)
        self.assertEqual(chat_archive.search(self.app.view.net, '蓝桥', self.app.view.label), [])

    def test_card_draft_waits_for_confirmation_and_reuses_saved_member(self):
        stage = self.call('open', kind='card')
        self.assertTrue(self.call('cancel', stage, kind='card')['skipped'])
        stage = self.call('files', self.call('open', kind='card'), kind='card', files=payload(CLAUDE))
        self.assertEqual(set(self.work.companions), {'dafeiyu'})
        row = stage['conversations'][0]
        release = threading.Event()
        self.addCleanup(release.set)

        def answer(*args, **options):
            self.assertTrue(options['text_only'])
            release.wait(5)
            return reading_note(args[3], json.dumps({'name': '池雨', 'text': '先听完再提建议。', 'reply': '看看这张草稿。'}))

        with patch.object(web_import.chat_import.Imports, 'send', side_effect=answer) as send:
            draft = self.draft(stage, kind='card', message='帮我整理角色卡', conversations=[row['id']])
            self.assertEqual(draft['state'], 'running')
            with self.assertRaisesRegex(ValueError, '完成'):
                self.call('finish', stage, kind='card')
            self.assertEqual(set(self.work.companions), {'dafeiyu'})
            release.set()
            until = time.monotonic() + 5
            while draft['state'] == 'running' and time.monotonic() < until:
                draft = self.call('status', stage, kind='card')
                time.sleep(.01)
            self.assertIn('把蓝桥', send.call_args_list[0].args[3])
        card, = draft['cards']
        self.assertEqual(card['name'], '池雨')
        confirmed = self.call('confirm', stage, kind='card', card=card['id'])
        member = confirmed['result']['companion']
        self.assertIn(member, self.work.companions)
        self.assertIsNotNone(self.work.spaces.single_of(member))
        finished = self.call('finish', stage, kind='card')
        with self.assertRaisesRegex(ValueError, '当前单聊'):
            self.call('resume', room=self.life, kind='life', carry=finished['carry'])
        self.app.switch_to(self.work.spaces.single_of(member)['id'])
        resumed = self.call('resume', room=self.app.view, kind='life', carry=finished['carry'])
        self.assertEqual(resumed['conversations'][0]['owner'], member)
        self.assertEqual(resumed['conversations'][0]['id'], row['id'])
        path = Path(self.work.plugins.get(member)['folder']) / 'persona.md'
        self.assertEqual(path.read_text(encoding='utf-8'), card['text'] + '\n')

    def test_offline_work_creation_keeps_manual_import_available(self):
        self.work.spaces.set_guide({'done': True})
        self.app.login_status.clear()

        def create(action, **body):
            return self.app.window_action('space', {'do': 'create_' + action, **body})

        create('start', kind='work')
        create('choose', name='离线工作区', work=['claude'])
        room = self.app.view
        context = dict(room=room, creation=True)
        stage = self.call('mode', self.call('open', **context), mode='chat', **context)
        self.assertFalse(stage['helper'])
        stage = self.call('mode', stage, mode='manual', **context)
        card = ('card.json', encoded({'spec': 'chara_card_v2', 'data': {'name': '卡', 'description': '内容'}}))
        stage = self.call('files', stage, files=payload(CLAUDE, card), **context)
        self.assertEqual(stage['cards'], [])
        row, = stage['conversations']
        self.assertEqual(row['owner'], 'claude')
        with self.assertRaisesRegex(ValueError, '只导入聊天'):
            self.call('draft', stage, conversations=[row['id']], **context)
        self.call('confirm', stage, conversations=[row['id']], **context)
        self.call('finish', stage, **context)
        self.assertIsNone(create('finish')['creation'])
        self.assertIn('蓝桥', '\n'.join(chat_archive.search(room.net, '蓝桥', room.label)))

    def test_creation_can_be_deferred_or_cancelled_during_a_model_reply(self):
        spaces = self.work.spaces
        spaces.set_guide({'done': True})
        context = dict(kind='card', creation=True)
        for operation in ('ask', 'draft'):
            for choice in ('defer', 'cancel'):
                with self.subTest(operation=operation, choice=choice):
                    self.create('start', kind='life')
                    self.create('import')
                    stage = self.call('open', **context)
                    entered, release = threading.Event(), threading.Event()

                    def answer(*args, **kwargs):
                        entered.set()
                        self.assertTrue(release.wait(5))
                        return '{"reply":"我回来了。","name":"小林","text":"喜欢看海。"}'

                    with patch.object(web_import.chat_import.Imports, 'send', side_effect=answer) as send:
                        try:
                            run = self.draft if operation == 'draft' else lambda stage, **body: self.call('ask', stage, **body)
                            self.assertEqual(run(stage, message='想聊聊看海。', **context)['state'], 'running')
                            self.assertTrue(entered.wait(5))
                            cancelled = send.call_args.args[4]
                            result = self.create(choice)['creation']
                            self.assertEqual(cancelled.is_set(), choice == 'cancel')
                            if choice == 'defer':
                                self.assertTrue(result['deferred'])
                                with self.assertRaisesRegex(ValueError, '继续创建'):
                                    self.call('status', stage, **context)
                            else:
                                self.assertIsNone(result)
                        finally:
                            release.set()
                        until = time.monotonic() + 5
                        while self.app.chat_imports.active is not None and time.monotonic() < until:
                            time.sleep(.01)
                        with self.app.chat_imports.lock:
                            self.assertIsNone(self.app.chat_imports.active)
                    self.app.chat_imports.assistants.clear()
                    self.work.spaces = type(spaces)(spaces.root)
                    if choice == 'defer':
                        self.assertTrue(self.app.state()['creation']['deferred'])
                        self.create('resume')
                        restored = self.call('open', **context)
                        self.assertEqual((restored['id'], restored['reply']), (stage['id'], '我回来了。'))
                        self.create('cancel')
                    else:
                        self.assertIsNone(self.app.state()['creation'])
                        with self.assertRaisesRegex(ValueError, '当前引导步骤'):
                            self.call('open', **context)
                    self.assertEqual(list(spaces.root.glob('welcome-*.*')), [])

    def test_deferred_creation_reads_in_its_own_space_while_another_space_is_open(self):
        work, app = self.work, self.app
        spaces = work.spaces
        spaces.set_guide({'done': True})
        origin = work.space_id
        other = spaces.create('游戏')['id']
        self.create('start', kind='life')
        self.create('import')
        context = dict(kind='card', creation=True)
        stage = self.call('files', self.call('open', **context), files=payload(CLAUDE), **context)
        row, = stage['conversations']
        opened, release = threading.Event(), threading.Event()

        def answer(net, _member, _base, prompt, cancelled, **_):
            self.assertIs(net, work.net)
            opened.set()
            self.assertTrue(release.wait(7))
            self.assertFalse(cancelled.is_set())
            return reading_note(prompt, '{"name":"小林","text":"喜欢看海。","reply":"读好了。"}')

        with patch.object(web_import.chat_import.Imports, 'send', side_effect=answer):
            try:
                draft = self.draft(stage, message='整理这段聊天', conversations=[row['id']], **context)
                self.assertEqual(draft['state'], 'running')
                self.assertTrue(opened.wait(5))
                with self.assertRaisesRegex(ValueError, '最小化'):
                    app.window_action('space', {'do': 'switch', 'id': other})
                self.assertTrue(self.create('defer')['creation']['deferred'])
                local = app.window_action('space', {'do': 'switch', 'id': other, 'snapshot': False})
                self.assertEqual(local['space']['id'], other)
                self.assertEqual(work.space_id, origin)
                self.assertIs(app.open_room(origin), work)
                self.assertGreater(app.state()['creation']['progress']['reading']['total'], 0)
                self.assertEqual(self.create('resume')['space']['id'], origin)
                self.assertEqual(self.call('status', stage, **context)['state'], 'running')
                self.create('defer')
                app.window_action('space', {'do': 'switch', 'id': other, 'snapshot': False})
                game = app.view
                self.assertTrue(app.window_action('send', {'space': other, 'text': '游戏里的消息',
                                                            'targets': ['deepseek']})['ok'])
                release.set()
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if app.state()['creation']['progress']['ready'] and game.net.care_original_text(1):
                        break
                    time.sleep(.02)
                self.assertTrue(app.state()['creation']['progress']['ready'])
                self.assertEqual(game.net.care_original_text(1), '游戏里的消息')
                self.assertEqual(app.view.space_id, other)
                self.assertIsNone(work.net.care_original_text(1))
                self.assertEqual(self.create('resume')['space']['id'], origin)
                resumed = self.call('open', **context)
                self.assertEqual(resumed['id'], stage['id'])
                self.assertEqual(resumed['cards'][0]['name'], '小林')
            finally:
                release.set()

    def test_work_creation_preview_finishes_after_switching_away_from_its_target(self):
        self.work.spaces.set_guide({'done': True})
        app = self.app
        origin = app.view.space_id
        self.create('start', kind='work')
        target = self.create('choose', name='导入工作的空间', work=['deepseek'])['space']['id']
        room = app.view
        context = dict(room=room, creation=True)
        stage = self.call('open', **context)
        entered, release = threading.Event(), threading.Event()
        inspect = web_import._inspect

        def delayed(*args):
            entered.set()
            self.assertTrue(release.wait(5))
            return inspect(*args)

        with patch.object(web_import, '_inspect', side_effect=delayed), ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.call, 'files', stage, files=payload(CLAUDE), **context)
            try:
                self.assertTrue(entered.wait(5))
                self.create('defer')
                app.window_action('space', {'do': 'switch', 'id': origin, 'snapshot': False})
                self.assertIs(app.open_room(target), room)
            finally:
                release.set()
            prepared = future.result(5)
        row, = prepared['conversations']
        self.assertEqual(app.view.space_id, origin)
        self.assertEqual(self.create('resume')['space']['id'], target)
        resumed = self.call('open', **context)
        self.assertEqual(resumed['id'], stage['id'])
        self.assertEqual(resumed['conversations'], [row])

    def test_creation_can_be_cancelled_while_preparing_a_file_preview(self):
        self.work.spaces.set_guide({'done': True})
        self.create('start', kind='life')
        self.create('import')
        context = dict(kind='card', creation=True)
        stage = self.call('open', **context)
        entered, release = threading.Event(), threading.Event()
        inspect = web_import._inspect

        def delayed(*args):
            entered.set()
            self.assertTrue(release.wait(5))
            inspect(*args)

        with patch.object(web_import, '_inspect', side_effect=delayed), ThreadPoolExecutor(1) as pool:
            result = pool.submit(self.call, 'files', stage, files=payload(CLAUDE), **context)
            try:
                self.assertTrue(entered.wait(5))
                self.assertIsNone(self.create('cancel')['creation'])
                self.create('start', kind='life')
                self.create('import')
                replacement = self.call('open', **context)
            finally:
                release.set()
            with self.assertRaisesRegex(ValueError, '已取消'):
                result.result(5)
        self.assertEqual(self.call('status', replacement, **context), replacement)
        self.assertFalse(list(self.rooms.root.glob('welcome-input-*')))

    def test_cancel_creation_keeps_existing_rooms_roles_and_confirmed_import(self):
        spaces = self.work.spaces
        spaces.set_guide({'done': True})
        self.app.record_status('claude', True, '可用')
        settings_draft = self.call('files', self.call('open'), files=payload(chatgpt()))
        self.create('start', kind='work')
        self.create('choose', name='新工作区', work=['claude'])
        room = self.app.view
        context = dict(room=room, creation=True)
        stage = self.call('files', self.call('open', **context), files=payload(CLAUDE), **context)
        self.call('confirm', stage, conversations=[stage['conversations'][0]['id']], **context)
        self.assertIsNone(self.create('cancel')['creation'])
        self.assertEqual(spaces.get(room.space_id)['name'], '新工作区')
        self.assertEqual(spaces.get('default')['id'], 'default')
        self.assertIn('dafeiyu', room.companions)
        self.assertIn('蓝桥', '\n'.join(chat_archive.search(room.net, '蓝桥', room.label)))
        self.app.switch_to('default')
        self.assertEqual(self.call('status', settings_draft), settings_draft)

    def test_guide_confirms_selected_chats_with_card_and_can_retry_after_reopening(self):
        spaces = self.work.spaces
        spaces.set_guide({'step': 3, 'known_life': [self.life.space_id], 'known_work': []})
        stage = self.call('open', kind='card', welcome=True)
        card = ('card.json', encoded({'spec': 'chara_card_v2', 'data': {'name': '新成员', 'description': '先倾听'}}))
        stage = self.call('files', stage, kind='card', welcome=True, files=payload(CLAUDE, whatsapp(), card))
        selected = [row['id'] for row in stage['conversations'] if row['source'] == 'claude']
        with self.assertRaisesRegex(ValueError, '写两句'):
            self.call('confirm', stage, kind='card', welcome=True, conversations=selected)
        self.assertEqual(set(self.work.companions), {'dafeiyu'})
        with self.assertRaisesRegex(ValueError, '聊天还没导完'):
            with patch.object(chat_archive, 'save', side_effect=OSError('模拟写入中断')):
                self.call('confirm', stage, kind='card', welcome=True, card=stage['cards'][0]['id'], conversations=selected)
        self.app.chat_imports.assistants.clear()
        restored = self.call('open', kind='card', welcome=True)
        choice = {'kind': 'card', 'welcome': True, 'card': restored['cards'][0]['id'], 'conversations': selected}
        saved = self.call('confirm', restored, **choice)
        member = saved['result']['companion']
        self.assertEqual(saved['result']['new_companion'], member)
        self.assertEqual(saved['result']['saved'], 1)
        self.assertEqual(self.call('confirm', restored, **choice), saved)
        self.assertEqual(self.app.view.space_id, 'default')
        self.assertEqual(chat_archive.search(self.work.net, '蓝桥', self.work.label), [])
        finished = self.call('finish', restored, kind='card', welcome=True)
        self.assertNotIn('carry', finished)
        received = self.app.window_action('welcome', {'space': 'default', 'do': 'space', 'kind': 'life', 'companion': member})
        self.assertIsNone(received['welcome'])
        self.assertEqual(received['appearance']['members'], [member])
        self.assertEqual(self.app.view.space_id, spaces.single_of(member)['id'])
        imports = self.app.view.net.db.execute('SELECT source, owner FROM work_imports').fetchall()
        self.assertEqual([tuple(row) for row in imports], [('claude', member)])

    def test_welcome_saves_profile_for_new_member_without_a_logged_in_model(self):
        self.app.login_status.clear()
        self.work.spaces.set_guide({'step': 3})
        context = {'kind': 'card', 'welcome': True}
        card = ('card.json', encoded({'spec': 'chara_card_v2', 'data': {'name': '新成员', 'description': '先倾听'}}))
        raw = '甲：累了？\n乙：嗯。\n甲：困了？\n乙：嗯嗯。\n甲：睡吗？\n乙：睡醒继续聊。'
        stage = self.call('files', self.call('open', **context),
                          files=payload(('旧聊天.txt', raw.encode()), card), **context)
        row, = stage['conversations']
        model = self.work.work_members['claude']
        with patch.object(model, 'send') as send:
            done = self.call('confirm', stage, card=stage['cards'][0]['id'], conversations=[row['id']],
                             roles={row['id']: {'speaker': '乙', 'user': '甲'}}, draft_profile=True, **context)
            send.assert_not_called()
        self.assertTrue(done['result']['draft_deferred'])
        self.assertEqual(done['result']['saved'], 1)
        member = done['result']['companion']
        self.call('finish', stage, **context)
        self.app.window_action('welcome', {'space': 'default', 'do': 'space', 'kind': 'life', 'companion': member})
        self.assertEqual(self.app.view.space().get('members'), [member])
        source, = self.app.act('chat_import_status', {'member': member})['imports']
        profile = self.app.act('chat_import_profile', {'member': member, 'source': source['id']})
        self.assertTrue(profile['can_draft'])
        self.assertEqual(next(entry for entry in profile['entries'] if entry['id'] == 'length')['evidence'], [2, 4, 6])
        self.assertEqual(self.app.act('chat_import_status', {'member': 'dafeiyu'})['imports'], [])

    def test_import_view_keeps_written_text_after_replacing_files_and_reopening(self):
        for welcome in (False, True):
            with self.subTest(welcome=welcome):
                if welcome:
                    self.work.spaces.set_guide({'step': 3, 'importing': True})
                context = {'kind': 'card', 'welcome': welcome}
                stage = self.call('open', **context)
                self.call('view', stage, selection={}, owners={}, card='', message='找旧聊天',
                          description='先听完再提建议', **context)
                stage = self.call('files', stage, files=payload(CLAUDE), **context)
                row, = stage['conversations']
                self.call('view', stage, selection={row['id']: True}, owners={}, card='',
                          message='找旧聊天', description='先听完再提建议', draft_profile=True, **context)
                if welcome:
                    self.app.chat_imports.assistants.clear()
                restored = self.call('open', **context)
                self.assertEqual(restored['id'], stage['id'])
                self.assertEqual(restored['conversations'], [row])
                self.assertEqual(restored['view']['selection'], {row['id']: True})
                self.assertEqual(restored['view']['message'], '找旧聊天')
                self.assertEqual(restored['view']['description'], '先听完再提建议')
                self.assertTrue(restored['view']['draft_profile'])
                self.call('cancel', restored, **context)
                self.assertIsNone(self.call('open', **context)['view'])

    def test_structured_card_uses_original_speaker_evidence_and_installs_its_world_book(self):
        context = {'kind': 'card'}
        stage = self.call('files', self.call('open', **context), files=payload(CLAUDE), **context)
        source, = stage['conversations']
        response = json.dumps({'name': '小林', 'sections': {
            'anchor': {'text': '说事情先讲做了什么。', 'refs': [2]},
            'character': [{'text': '遇到草图时直接回应进展。', 'refs': [2]}],
            'perspectives': [{'text': '没有被原主说过的话', 'refs': [1]}],
            'moods': {'开心': {'text': '会多聊两句。', 'refs': [2]}, '低落': {'text': '无效编号', 'refs': [999]}},
            'examples': [{'text': '我把蓝桥画进了草图', 'refs': [2]}],
            'reminder': {'text': '按事情进展直说。', 'refs': [2]},
        }, 'world_book': [{'title': '蓝桥', 'text': '明确提过蓝桥草图。', 'keys': ['蓝桥'], 'refs': [2]}]}, ensure_ascii=False)
        with patch.object(web_import.chat_import.Imports, 'send',
                          side_effect=lambda *a, **k: reading_note(a[3], response)):
            stage = self.reply(self.draft(stage, message='照原主的方式', conversations=[source['id']], **context), **context)
        card, = stage['cards']
        for heading in persona_biography.CARD_FIELDS:
            self.assertIn('## ' + heading, card['text'])
        self.assertIn('开心：会多聊两句。〔依据 #2〕', card['text'])
        self.assertIn('低落：\n生气：\n犯懒：\n好久不见：', card['text'])
        self.assertNotIn('没有被原主说过的话', card['text'])
        self.assertNotIn('明确提过蓝桥草图', card['text'])
        installed = self.call('confirm', stage, card=card['id'], **context)['result']['companion']
        persona = self.work.companions[installed].persona
        self.assertEqual(persona_biography.persona_sources.sidecar(persona.folder), card['world_book'])
        core = persona_biography.chat_card('保留的用户设定\n\n' + persona.core() + '\n\n核对记录', '开心')
        self.assertIn('保留的用户设定', core)
        self.assertIn('核对记录', core)
        self.assertIn('会多聊两句。', core)
        self.assertIn('我把蓝桥画进了草图', core)
        self.assertNotIn('〔依据', core)
        self.assertEqual(core.count(persona_biography.CARD_HABITS), 1)
        self.assertNotIn('会多聊两句。', persona_biography.chat_card(persona.core(), '生气'))
        persona.save_core('旧卡正文。\n原来的分段。')
        self.assertEqual(persona_biography.chat_card(persona.core(), '开心'), '旧卡正文。\n原来的分段。')

    def test_english_whatsapp_wizard_drafts_and_reviews_in_english(self):
        self.app.attention_settings({'language': 'en'})
        self.work.spaces.set_guide({'done': True})
        context = {'kind': 'card', 'creation': True}
        self.create('start', kind='life', wizard=True)
        self.create('page', page='card', route='files', draft={'companion': 'deepseek'})
        archive = BytesIO()
        with zipfile.ZipFile(archive, 'w') as pack:
            pack.writestr('_chat.txt', "[16/11/2026, 09:18:04] Jamie: Your parcel is here.\n"
                          "[16/11/2026, 09:26:18] Nora: the green one?\n")
        stage = self.call('files', self.call('open', **context),
                          files=payload(('WhatsApp Chat with Nora.zip', archive.getvalue())), **context)
        source, = stage['conversations']
        key = source['id']
        choice = {'conversations': [key], 'roles': {key: {'speaker': 'Nora', 'user': 'Jamie'}}}
        self.call('view', stage, route='records', wizard_way='chats', selection={key: True}, owners={}, message='',
                  roles=choice['roles'], **context)
        card_reply = {'name': 'Nora', 'sections': {
            'anchor': {'text': 'Nora asks concise questions.', 'refs': [2]},
            'examples': [{'text': 'the green one?', 'refs': [2]}],
            'moods': {'开心': {'text': 'Asks a quick question.', 'refs': [2]},
                      '低落': {'text': 'Uses a short reply.', 'refs': [2]}},
        }}
        prompts = []
        complete = 'Nora filed the drawings. ' * 31 + 'The drawing revisions '
        reference = ('The original chat on 16 November. ' * 4).strip()
        manual = 'Nora checked the drawings again. ' * 14 + 'Then she sent them.'
        biography_reply = json.dumps({'biography': {'background': [
            {'id': 'parcel', 'title': 'A parcel', 'text': complete + 'continued.',
             'source': 'user', 'timing': 'before', 'reference': reference},
            {'id': 'drawings', 'title': 'The drawings', 'text': 'Nora checked the drawings.', 'timing': 'before'}],
            'events': [], 'relationships': [], 'memories': []}})

        def respond(net, member, base, prompt, cancel, **kwargs):
            prompts.append(prompt)
            if '起草真实人物的生平' in prompt:
                return biography_reply
            if '核对角色卡、生平和用户补充说明' in prompt:
                return json.dumps({'checks': ['The character card agrees with the biography.']})
            return reading_note(prompt, json.dumps(card_reply))

        with patch.object(web_import.chat_import.Imports, 'send', side_effect=respond):
            estimated = self.call('draft_estimate', stage, **choice, **context)
            stage = self.reply(self.call('draft', stage, confirmation=estimated['confirmation'], **choice, **context),
                               **context)
            card = stage['cards'][0]
            self.assertIn('## Who you are', card['text'])
            self.assertIn('the green one? [Evidence: #2]', card['text'])
            core, mood = persona_biography.chat_card_parts(card['text'], '失落')
            self.assertNotIn('Evidence:', core)
            self.assertIn('Uses a short reply.', mood)
            self.assertNotIn('Asks a quick question.', core + mood)
            reads = sum(prompt.startswith(chat_drafting.READ_GUIDE) for prompt in prompts)
            self.assertGreater(reads, 0)
            stage = self.reply(self.call('wizard_bio', stage, **choice, **context), **context)
            profile = stage['cards'][0]['biography']
            entry, _ = profile['entries']
            self.assertEqual(entry['title'], 'A parcel')
            self.assertEqual(entry['text'], complete.rstrip())
            self.assertEqual(entry['reference'], reference)
            self.assertEqual(profile['limits'], persona_biography.FIELDS_EN)
            self.assertEqual(sum(prompt.startswith(chat_drafting.READ_GUIDE) for prompt in prompts), reads)
            stage = self.call('biography_edit', stage, card=stage['view']['card'], entry='drawings',
                              revision=profile['revision'], text=manual, reference=reference, **context)
            locked = stage['cards'][0]['biography']['entries'][1]
            self.assertEqual((locked['text'], locked['reference']), (manual, reference))
            stage = self.reply(self.call('wizard_check', stage, **context), **context)
            self.assertEqual(stage['wizard_review']['checks'], ['The character card agrees with the biography.'])
        final_prompts = [prompt for prompt in prompts if not prompt.startswith(chat_drafting.READ_GUIDE)]
        self.assertEqual(len(final_prompts), 3)
        for prompt in final_prompts:
            self.assertIn(persona_biography.ENGLISH_DRAFT, prompt)
        self.assertIn('title 60、text 800、start 60、people 100、impact 160、reference 240', final_prompts[1])
        self.create('page', page='look', route='files', draft={'companion': 'deepseek'})
        done = self.call('confirm', stage, card=stage['view']['card'], **choice, **context)
        persona = self.work.companions[done['result']['companion']].persona
        self.assertIn('Review notes from setup (for reference only)', persona.core())
        self.assertIn('The character card agrees with the biography.', persona.core())

        member = done['result']['companion']
        with patch.object(web_import.chat_import.Imports, 'send', return_value=biography_reply) as send:
            estimate = self.app.act('persona_biography_estimate', {'id': member})
            regenerated = self.app.act('persona_biography_redraft', {'id': member, 'confirmation': estimate['confirmation']})
        prompt = send.call_args.args[3]
        self.assertTrue(prompt.startswith(persona_biography.ENGLISH_DRAFT))
        self.assertIn('起草真实人物的生平', prompt)
        self.assertIn('text 800', prompt)
        self.assertEqual(regenerated['entries'], [entry, locked])
        updated = self.app.act('persona_biography_edit', {
            'id': member, 'entry': 'parcel', 'revision': regenerated['revision'],
            'text': manual, 'reference': reference + ' Reviewed again.'})
        changed, _ = updated['entries']
        self.assertEqual(changed['text'], manual)
        self.assertEqual(changed['reference'], reference + ' Reviewed again.')
        self.assertEqual(self.app.act('persona_get', {'id': member})['biography'], updated)

        self.app.attention_settings({'language': 'zh'})
        revised_text = changed['text'].replace('checked', 'updated')
        revised_reference = changed['reference'].replace('Reviewed', 'Verified')
        updated = self.app.act('persona_biography_edit', {
            'id': member, 'entry': 'parcel', 'revision': updated['revision'],
            'text': revised_text, 'reference': revised_reference})
        self.assertEqual(updated['limits'], persona_biography.FIELDS)
        self.assertEqual((updated['entries'][0]['text'], updated['entries'][0]['reference']), (revised_text, revised_reference))
        self.assertEqual(self.app.act('persona_get', {'id': member})['biography'], updated)

    def test_virtual_card_marks_invention_and_surfaces_world_limits(self):
        sections = {'anchor': {'text': '守灯人。', 'proposed': True},
                    'moods': {'好久不见': {'text': '先问船到了没有。', 'proposed': True}}}
        draft = persona_biography.card_sections({'sections': sections})
        self.assertIn('守灯人。〔拟定〕', draft['text'])
        self.assertNotIn('先问船到了没有。', draft['text'])
        with self.assertRaisesRegex(persona_biography.CardDraftError, '世界书最多'):
            persona_biography.card_sections({'sections': sections, 'world_book': [{}] * 33})

    def test_one_card_draft_combines_notes_checked_chats_and_an_existing_card(self):
        context = {'kind': 'card'}
        original = ('card.json', encoded({'spec': 'chara_card_v2',
                                           'data': {'name': '小林', 'description': '一直保留原设定'}}))
        stage = self.call('files', self.call('open', **context), files=payload(CLAUDE, whatsapp(), original), **context)
        source = next(row for row in stage['conversations'] if row['source'] == 'claude')
        card, = stage['cards']
        self.call('view', stage, selection={}, owners={}, card=card['id'], message='', description='多留一点停顿', **context)
        response = '{"name":"小林","text":"先等一等，再温和回应。\\n心情和相处\\n开心时会多聊两句。"}'
        with patch.object(web_import.chat_import.Imports, 'send',
                          side_effect=lambda *a, **k: reading_note(a[3], response)) as send:
            drafted = self.reply(self.draft(stage, message='多留一点停顿', conversations=[source['id']],
                                           card=card['id'], **context), **context)
            payload_text, notes = send.call_args.args[3].split('\n', 1)[1].split('\n\n', 1)
            request = json.loads(payload_text)
            self.assertEqual(request['request'], '多留一点停顿')
            self.assertEqual(request['card'], {'name': '小林', 'text': card['text']})
            self.assertEqual(json.loads(notes)['记录'], [[1, 2, 'claude · 旧工作聊天']])
            self.assertIn('把蓝桥', reading_lines(send.call_args_list[0].args[3])[0][3])
            self.assertIn('好久不见时怎么说话', send.call_args_list[0].args[3])
            self.assertIn('不另提问', send.call_args.args[3])
            self.assertEqual(drafted['draft_card'], drafted['view']['card'])
            self.assertIn('开心时会多聊两句。', drafted['cards'][0]['text'])
            self.assertNotEqual(drafted['draft_card'], card['id'])
            self.call('view', drafted, selection={}, owners={}, card=card['id'], message='',
                      description='多留一点停顿', draft_card=None, **context)
            self.assertEqual(self.call('open', **context)['view']['card'], drafted['draft_card'])
            self.reply(self.draft(stage, message='只按我这次写的', **context), **context)
            payload_text, notes = send.call_args.args[3].split('\n', 1)[1].split('\n\n', 1)
            self.assertEqual(json.loads(payload_text), {'request': '只按我这次写的'})
            self.assertEqual(json.loads(notes)['记录'], [])

    def test_reference_photo_stays_in_the_draft_until_confirmed_and_becomes_the_selfie_reference(self):
        self.work.spaces.set_guide({'step': 3, 'importing': True})
        context = {'kind': 'card', 'welcome': True}
        raw = b'\xff\xd8\xff' + b'simulated portrait bytes'
        photo, = payload(('portrait.jpg', raw))
        stage = self.call('reference', self.call('open', **context), file=photo, **context)
        self.assertEqual(stage['reference_name'], 'portrait.jpg')
        invalid, = payload(('fake.png', b'not really a picture but longer than 24 bytes'))
        with self.assertRaisesRegex(ValueError, 'PNG 和 JPG'):
            self.call('reference', stage, file=invalid, **context)
        card = ('card.json', encoded({'spec': 'chara_card_v2', 'data': {'name': '小林', 'description': '先倾听'}}))
        self.call('files', stage, files=payload(card), **context)
        self.assertEqual(set(self.work.companions), {'dafeiyu'})
        self.app.chat_imports.assistants.clear()
        stage = self.call('open', **context)
        self.assertEqual(stage['reference_name'], 'portrait.jpg')
        cleared = self.call('reference', stage, file=None, **context)
        self.assertFalse(cleared['reference_name'])
        self.assertEqual(cleared['cards'], stage['cards'])
        stage = self.call('reference', cleared, file=photo, **context)
        choice = {'card': stage['cards'][0]['id'], 'conversations': []}
        confirmed = self.call('confirm', stage, **choice, **context)
        member = confirmed['result']['companion']
        self.assertTrue(confirmed['result']['reference_saved'])
        self.assertEqual(self.call('confirm', stage, **choice, **context), confirmed)
        self.assertEqual(self.work._photo_reference(member), [('original.jpg', raw, 'jpg')])
        files, primary = self.work._photo_album(member)
        self.assertEqual([file.name for file in files], ['1.jpg'])
        self.assertEqual(primary, files[0])

    def test_imported_stickers_can_be_sent_only_by_the_original_member_in_private(self):
        context = {'room': self.life, 'kind': 'life'}
        png = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
               b'\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\x0bIDAT\x78\x9c\x63\x60\x00\x02\x00\x00\x05\x00\x01\xa5\xf6\x45\x40'
               b'\x00\x00\x00\x00IEND\xaeB\x60\x82')
        gif = bytes.fromhex('47494638396101000100800000000000ffffff21f90401000000002c00000000010001000002024401003b')
        rows = [
            {'speaker': '甲', 'text': '你好', 'media': [{'kind': 'sticker', 'name': 'user.png'}]},
            {'speaker': '乙', 'text': '你好呀', 'media': [{'kind': 'sticker', 'name': 'own.gif'}, {'kind': 'image', 'name': 'photo.png'}]},
            {'speaker': '乙', 'text': '这里留作核对', 'media': [{'kind': 'sticker', 'name': 'held.png'}]},
        ]
        sample = BytesIO()
        with zipfile.ZipFile(sample, 'w') as z:
            z.writestr('chat.json', encoded({'title': '旧单聊', 'messages': rows}))
            for name in ('user.png', 'photo.png', 'held.png'):
                z.writestr(name, png)
            z.writestr('own.gif', gif)
        stage = self.call('files', self.call('open', **context), files=payload(('旧单聊.zip', sample.getvalue())), **context)
        row, = stage['conversations']
        with patch.object(web_import.chat_import.original_likeness, 'select_holdout', return_value={3}):
            self.call('confirm', stage, conversations=[row['id']], roles={row['id']: {'speaker': '乙', 'user': '甲'}}, **context)
        space = {'space': [self.life.space_id]}
        shown, = self.app.window_read('/api/imported-transcript', space)
        second = shown['items'][1]
        # a file import keeps only names: both show as pictures
        self.assertEqual([(ref['kind'], ref['stored']) for ref in second['media']], [('image', True), ('image', True)])
        self.assertEqual(self.app.window_read(f'/api/imported-media/{second["line"]}/1', space)[:2], (png, 'image/png'))
        self.assertEqual(shown['items'][2]['text'], '这里留作核对')  # the user still sees the holdout line
        member = 'dafeiyu'
        opening = str(self.life.life_prompt(member, [member], '你好', '', [])).partition('[窗口开头导入的旧聊天]')[2]
        self.assertIn('"你好呀 [图片] [图片]"', opening)
        self.assertNotIn('这里留作核对', opening)
        book = self.life.sticker_book(member, space=self.life.space_id)
        name, = book.names()
        self.assertEqual(book.file(name), (name + '.gif', gif))
        self.assertNotIn(name, self.work.sticker_book(member, space=self.work.space_id).names())
        other = self.rooms.add_companion(self.app, 'second', '另一位')
        self.assertNotIn(name, self.life.sticker_book('second', space=other).names())
        group = self.work.spaces.create('群聊', 'life', life='group', members=[member, 'second'])
        reply = '<表情>' + name + '</表情>'
        self.assertIsNone(self.life._life_media(member, reply, space=group['id'])[1])
        self.assertIn(name, self.life.life_prompt(member, [member], '', '', []))
        with patch.object(self.work.work_members['deepseek'], 'send', return_value=reply):
            self.life.send('你在吗？')
        said = next(row for row in self.life.history_page('all') if row['member'] == member)
        self.assertEqual(self.life.files_for(said['id']), [{'index': 1, 'name': name + '.gif', 'image': True}])
        self.assertEqual(self.life.read_file(said['id'], 1), (name + '.gif', gif))

    def test_wechat_media_backfill_updates_existing_lines_and_serves_old_silk_on_demand(self):
        from memorynet import chat_media
        from tests.test_chat_media import PNG, SILK, VALID_JPEG

        context = {'room': self.life, 'kind': 'life'}
        source, scope = 'wechat-1-1.jsonl', 'a' * 64
        kinds = {1: ('image', '[图片]', PNG, 'picture.png'), 2: ('voice', '[语音]', SILK, 'voice.silk'),
                 3: ('sticker', '[表情]', VALID_JPEG, 'sticker.jpg'), 4: ('image', '[图片]', PNG, 'picture.png')}
        available = (2,)

        def export(who, *, media):
            media.scope = scope
            lines, raw = [], BytesIO()
            with zipfile.ZipFile(raw, 'w') as z:
                for number in (range(1, 4) if available == (2,) else kinds):
                    kind, text, data, path = kinds[number]
                    ident = f'peer/message_0.db/Msg_table/{number}'
                    lines.append(encoded(dict(c='peer', n='小林', me=number == 3, t=1767231000 + number,
                                              x=text, id=ident)))
                    if number not in available:
                        continue
                    if path not in z.namelist():
                        z.writestr(path, data)
                    media.rows[source].append((ident, kind, '成功数', dict(
                        original_file=path, status='decoder_required' if kind == 'voice' else 'ready', kind=kind,
                        element_index=0, recent_sticker=kind == 'sticker', timestamp=1767231000 + number, sequence=number)))
            media.blobs = raw.getvalue()
            return [(source, b'\n'.join(lines))]

        def originals():
            with self.life.net.lock:
                db = self.life.net.db
                return [tuple(row) for row in db.execute('SELECT id, chat, line, text, original_id FROM work_import_lines')]

        with patch.object(web_import.chat_direct, 'export', side_effect=export):
            stage = self.call('files', self.call('open', **context), direct='wechat', **context)
            key = stage['conversations'][0]['id']
            self.assertFalse(stage['can_backfill'])
            self.call('finish', self.call('confirm', stage, conversations=[key], **context), **context)
            previous = originals()
            available = (1, 2, 3, 4)
            stage = self.call('files', self.call('open', **context), direct='wechat', **context)
            key = stage['conversations'][0]['id']
            self.assertTrue(stage['can_backfill'])
            complete = self.call('backfill_media', stage, conversations=[key], **context)
            self.assertIn('补入 1 张图片和 1 个表情', complete['reply'])
            retry = self.call('backfill_media', stage, conversations=[key], **context)
            self.assertIn('补入 0 张图片和 0 个表情', retry['reply'])
        self.assertEqual(originals(), previous)
        space = {'space': [self.life.space_id]}
        book = self.life.sticker_book('dafeiyu', space=self.life.space_id)
        self.assertEqual([book.get(name) for name in book.names()], [VALID_JPEG])
        with patch.object(chat_media, 'installed_silk_decoder', return_value=None):
            shown, = self.app.window_read('/api/imported-transcript', space)
            image, voice, _ = shown['items']
            address = f'/api/imported-media/{voice["line"]}/0'
            self.assertFalse(voice['media'][0]['playable'])
            self.assertEqual(self.app.window_read(address, space)[0], SILK)
            self.assertEqual(self.app.window_read(f'/api/imported-media/{image["line"]}/0', space)[0], PNG)
        with patch.object(chat_media, 'installed_silk_decoder', return_value=lambda raw, rate: b'\x01\x00' * 240):
            shown, = self.app.window_read('/api/imported-transcript', space)
            self.assertTrue(shown['items'][1]['media'][0]['playable'])
            data, mime, _ = self.app.window_read(address, space)
            self.assertEqual((data[:4], data[8:12], mime), (b'RIFF', b'WAVE', 'audio/wav'))

    def test_direct_qq_confirm_saves_exact_originals_only_and_reports_selected_chat(self):
        from tests import test_chat_qq as qq
        from tests.test_chat_media import PNG, SILK, VALID_JPEG, blob

        fixture = qq.QQTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        stamp = 1767231000
        month = datetime.fromtimestamp(stamp).strftime('%Y-%m')
        cache = fixture.storage.parent / 'nt_data'

        def element(name, raw, kind=2, sticker=False):
            item = {45002: kind, 45402: name.encode(), 45405: len(raw), 45406: hashlib.md5(raw).digest()}
            if sticker:
                item[45003] = 1
            return item

        def original(name, raw, *, family='Pic', slot=month, folder='Ori'):
            path = cache / family / slot / folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)

        original('image.png', PNG)
        original('voice.amr', SILK, family='Ptt')
        original('wrong.png', bytes(len(PNG)))
        original('duplicate.png', PNG)
        original('duplicate.png', PNG, slot='2026-12')
        thumb = VALID_JPEG + b'thumb'
        original(hashlib.md5(thumb).hexdigest() + '_720.jpg', PNG, folder='Thumb')
        images = [element('image.png', PNG), element('wrong.png', PNG), element('duplicate.png', PNG),
                  element('missing.png', PNG), element('thumb.jpg', thumb)]
        contents = [VALID_JPEG + bytes([i]) for i in range(12)]
        stickers = []
        for i, raw in enumerate(contents):
            name = f'sticker{i}.jpg'
            original(name, raw)
            stickers.append(element(name, raw, sticker=True))
        sticker_rows = [(stamp, qq.LIN, (qq.ME, qq.LIN)[i % 2], blob(sticker)) for i, sticker in enumerate(stickers)]
        fixture.build([(stamp, qq.LIN, qq.LIN, blob(*images, element('voice.amr', SILK, kind=4))),
                       *sticker_rows,
                       (stamp, qq.LIN, qq.ME, blob(stickers[-1])),
                       (stamp, qq.YUAN, qq.YUAN, blob(element('image.png', PNG)))])
        room = {'room': self.life, 'kind': 'life'}
        with patch.object(web_import.chat_qq, 'accounts', return_value=[fixture.storage]), \
             patch.object(web_import.chat_qq, 'find_key', return_value=(fixture.storage, qq.PASS)):
            stage = self.call('open', **room)
            stage = self.call('catalog', stage, direct='qq', **room)
            report_dir = self.life.net.folder / '导入'
            self.assertFalse(report_dir.exists())
            stage = self.call('files', stage, direct='qq', direct_selection=[qq.LIN, qq.YUAN], **room)
            self.assertFalse(report_dir.exists())
        key = next(item['id'] for item in stage['conversations'] if item['title'] == '小林')
        done = self.call('confirm', stage, conversations=[key], **room)
        path = Path(done['result']['media_report'])
        self.assertEqual(path.parent, report_dir)
        report = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(report, {'QQ': {'扫描失败': 0, '扫描未完成': 0,
                        '图片': {'检查数': 5, '成功数': 1, '只有缩略图': 1, '原件缺失': 1, '多个候选': 1, '哈希不符': 1,
                               '超出本批容量': 0, '其他失败': 0},
                        '表情': {'检查数': 13, '成功数': 13, '只有缩略图': 0, '原件缺失': 0, '多个候选': 0, '哈希不符': 0,
                               '超出本批容量': 0, '其他失败': 0},
                        '语音': {'检查数': 1, '成功数': 1, '只有缩略图': 0, '原件缺失': 0, '多个候选': 0, '哈希不符': 0,
                               '超出本批容量': 0, '其他失败': 0}}})
        self.assertNotIn('media_capacity_notice', done['result'])
        with self.life.net.lock:
            first = self.life.net.db.execute('SELECT original_id,media FROM work_import_lines WHERE line=1').fetchone()
        self.assertTrue(first['original_id'].endswith('/u_lin/nt_msg.db/c2c_msg_table/1'))
        refs = json.loads(first['media'])
        self.assertEqual([(r['kind'], r['element_index']) for r in refs], [('image', 0), ('voice', 5)])
        self.assertEqual([chat_archive.media(self.life.net, r['id'])[1] for r in refs], [PNG, SILK])
        book = self.life.sticker_book('dafeiyu', space=self.life.space_id)
        self.assertCountEqual([book.get(name) for name in book.names()], contents[-10:])
        self.assertFalse(self.work.sticker_book('dafeiyu', space=self.work.space_id).names())
        self.assertEqual(self.call('confirm', done, conversations=[key], **room)['result'], done['result'])
        self.assertEqual(list(report_dir.iterdir()), [path])

    def test_direct_qq_confirm_reports_media_over_batch_capacity(self):
        from tests import test_chat_qq as qq
        from tests.test_chat_media import PNG, VALID_JPEG, blob

        fixture = qq.QQTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        stamp = 1767231000
        month = datetime.fromtimestamp(stamp).strftime('%Y-%m')
        cache = fixture.storage.parent / 'nt_data' / 'Pic' / month / 'Ori'
        cache.mkdir(parents=True)

        def picture(name, raw):
            (cache / name).write_bytes(raw)
            return blob({45002: 2, 45402: name.encode(), 45405: len(raw), 45406: hashlib.md5(raw).digest()})

        saved = picture('saved.png', PNG)
        omitted = picture('omitted.jpg', VALID_JPEG)
        fixture.build([(stamp + 2, qq.LIN, qq.LIN, saved), (stamp + 1, qq.LIN, qq.LIN, omitted),
                       (stamp, qq.YUAN, qq.YUAN, omitted)])
        room = {'room': self.life, 'kind': 'life'}
        with patch.object(web_import.chat_qq, 'accounts', return_value=[fixture.storage]), \
             patch.object(web_import.chat_qq, 'find_key', return_value=(fixture.storage, qq.PASS)), \
             patch.object(web_import.chat_sources, 'MEDIA_BYTES', len(PNG)):
            stage = self.call('catalog', self.call('open', **room), direct='qq', **room)
            stage = self.call('files', stage, direct='qq', direct_selection=[qq.LIN, qq.YUAN], **room)
        key = next(item['id'] for item in stage['conversations'] if item['title'] == '小林')
        done = self.call('confirm', stage, conversations=[key], **room)
        result = done['result']
        report = json.loads(Path(result['media_report']).read_text(encoding='utf-8'))
        counts = report['QQ']['图片']
        self.assertEqual({field: counts[field] for field in ('检查数', '成功数', '超出本批容量', '其他失败')},
                         {'检查数': 2, '成功数': 1, '超出本批容量': 1, '其他失败': 0})
        notice = '有 1 个媒体原件因超出本批容量未保存，可以拆成小批再导。'
        self.assertEqual(result['media_capacity_notice'], notice)
        self.assertIn(notice, done['reply'])
        self.assertEqual(self.call('confirm', done, conversations=[key], **room), done)

    def test_chat_offers_direct_read_and_waits_for_the_user_to_request_files(self):
        context = dict(room=self.life, kind='life')
        stage = self.call('mode', self.call('open', **context), mode='chat', **context)
        for platform, reader in (('qq', web_import.chat_qq), ('wechat', web_import.chat_direct)):
            with self.subTest(platform=platform):
                line = dict(c='friend', n='小林', t=1767231000, me=False, x='只用于预览', src=platform)
                files = [(f'{platform}.jsonl', encoded(line))]
                answer = json.dumps(dict(direct=platform, who=' 小林 ', search=True, reply='可以直接读取。'))
                with patch.object(web_import.chat_import.Imports, 'send', return_value=answer), \
                     patch.object(reader, 'export', return_value=files) as read:
                    stage = self.reply(self.call('ask', stage, message=f'帮我导 {platform} 里和小林的聊天', **context),
                                       **context)
                    self.assertEqual(stage['direct'], {'platform': platform, 'who': '小林'})
                    self.assertIsNone(stage['search'])
                    read.assert_not_called()
                    stage = self.call('files', stage, direct=stage['direct']['platform'],
                                      who=stage['direct']['who'], **context)
                direct = read.call_args.kwargs['media']
                self.assertEqual(direct.platform, platform)
                read.assert_called_once_with('小林', media=direct)
                row, = stage['conversations']
                self.assertEqual((stage['mode'], row['source'], row['title']), ('chat', platform, '小林'))
                self.assertIsNone(stage['direct'])
                self.assertEqual(chat_archive.search(self.life.net, '只用于预览', self.life.label), [])

    def test_file_search_needs_explicit_approval_and_matches_export_content(self):
        home = self.rooms.root / 'fake-user'
        downloads = home / 'Downloads'
        (downloads / '2026').mkdir(parents=True)
        record = encoded({'source': 'wechat', 'title': '晚间消息', 'messages': [{'speaker': '小林', 'text': '说好去看海'}]})
        (downloads / '2026' / 'export-1.json').write_bytes(record)
        (downloads / 'test-login.json').write_bytes(record)
        (downloads / 'Unrelated.json').write_bytes(CLAUDE[1])
        (home / 'outside.json').write_bytes(record)
        for n in range(8):
            (downloads / f'ChatGPT Image {n}.png').write_bytes(CLAUDE[1])
        with patch.object(web_import.Path, 'home', return_value=home), \
             patch.object(web_import, '_find_exports', wraps=web_import._find_exports) as scan, \
             patch.object(web_import.chat_import.Imports, 'send',
                          return_value='{"search":true,"platform":"wechat","terms":["小林"],"reply":"我可以帮你找。"}'):
            stage = self.call('open')
            with self.assertRaisesRegex(ValueError, '同意搜索'):
                self.call('find', stage)
            stage = self.reply(self.call('ask', stage, message='找我和小林的微信聊天'))
            self.assertIn(str(downloads), stage['search']['folders'])
            with self.assertRaisesRegex(ValueError, '同意搜索'):
                self.call('find', stage, search_id='stale')
            scan.assert_not_called()
            stage = self.call('find', stage, search_id=stage['search']['id'], folders=[str(home)])
            scan.assert_called_once()
            self.assertNotIn(str(home), scan.call_args.args[0]['folders'])
            with self.assertRaisesRegex(ValueError, '同意搜索'):
                self.call('find', stage)
        row, = stage['conversations']
        self.assertEqual((row['file'], row['source']), ('export-1.json', 'wechat'))
        self.assertFalse(row['suggested'])
        self.assertEqual(chat_archive.search(self.work.net, '看海', self.work.label), [])
        self.call('confirm', stage, conversations=[row['id']], owners={row['id']: 'claude'})
        self.assertIn('说好去看海', '\n'.join(chat_archive.search(self.work.net, '看海', self.work.label)))

    def test_file_search_waits_for_review_and_only_sends_checked_catalog_rows(self):
        self.work.spaces.set_guide({'step': 4, 'kind': 'work', 'target': 'default', 'picked_work': ['claude']})
        stage = self.call('open', welcome=True)
        stage = self.call('mode', stage, welcome=True, mode='chat')
        files = [CLAUDE, chatgpt()]
        found, _ = web_import.chat_sources.inspect(files, {'claude': 'claude'})
        with patch.object(web_import, '_find_exports', return_value=(files, found)), \
             patch.object(web_import.chat_import.Imports, 'send', side_effect=[
                 '{"reply":"在哪个平台？"}', '{"reply":"可以帮你搜。","search":true,"terms":["蓝桥"]}',
                 '{"reply":"看到了。"}']) as send:
            stage = self.reply(self.call('ask', stage, welcome=True, message='想找谈过蓝桥的记录'), welcome=True)
            self.app.chat_imports.assistants.clear()
            stage = self.call('open', welcome=True)
            self.assertEqual(stage['mode'], 'chat')
            self.assertEqual([turn['text'] for turn in stage['dialogue']], ['想找谈过蓝桥的记录', '在哪个平台？'])
            stage = self.reply(self.call('ask', stage, welcome=True, message='微信里的'), welcome=True)
            second = json.loads(send.call_args.args[3].split('\n', 1)[1])
            self.assertEqual(second['dialogue'], stage['dialogue'][:2])
            self.app.chat_imports.assistants.clear()
            stage = self.call('open', welcome=True)
            stage = self.call('find', stage, welcome=True, search_id=stage['search']['id'])
            self.assertEqual(stage['state'], 'review')
            self.assertEqual(send.call_count, 2)
            self.app.chat_imports.assistants.clear()
            stage = self.call('open', welcome=True)
            checked, _ = stage['conversations']
            self.call('ask', stage, welcome=True, message='想找谈过蓝桥的记录', conversations=[checked['id']])
            until = time.monotonic() + 5
            while self.call('status', stage, welcome=True)['state'] == 'running' and time.monotonic() < until:
                time.sleep(.01)
            self.assertEqual(send.call_count, 3)
            catalog = json.loads(send.call_args.args[3].split('\n', 1)[1])['catalog']
            self.assertEqual([(row['id'], row['title'], row['speakers']) for row in catalog],
                             [(checked['id'], checked['title'], checked['speakers'])])

    def test_empty_search_keeps_dialogue_and_can_search_again_after_export(self):
        stage = self.call('open')
        with patch.object(web_import, '_find_exports', return_value=([], {})) as scan, \
             patch.object(web_import.chat_import.Imports, 'send',
                          return_value='{"search":true,"platform":"wechat","terms":["河边"],'
                                       '"reply":"我可以帮你找。"}') as send:
            stage = self.reply(self.call('ask', stage, message='找河边的微信聊天'))
            first = stage['search']['id']
            stage = self.call('decline_search', stage)
            self.assertIsNone(stage['search'])
            scan.assert_not_called()
            stage = self.reply(self.call('ask', stage, message='请重新搜索'))
            self.assertNotEqual(stage['search']['id'], first)
            stage = self.call('find', stage, search_id=stage['search']['id'])
            reply = stage['dialogue'][-1]['text']
            self.assertIn('放到下载或桌面', reply)
            self.assertLess(reply.index('读取按钮'), reply.index('留痕'))
            self.assertEqual(stage['direct'], {'platform': 'wechat', 'who': ''})
            stage = self.reply(self.call('ask', stage, message='已经导出了'))
            self.assertIn('找河边的微信聊天', send.call_args.args[3])
            self.assertIsNotNone(stage['search'])
            self.assertIsNone(stage['direct'])

    def test_creation_restores_route_and_distinguishes_empty_search_from_no_approval(self):
        self.work.spaces.set_guide({'done': True})
        self.create('start', kind='life')
        self.create('import')
        context = dict(kind='card', creation=True)
        stage = self.call('open', **context)
        self.call('view', stage, **context, route='records', message='', selection={}, owners={}, card='')
        with patch.object(web_import, '_find_exports', return_value=([], {})) as scan, \
             patch.object(web_import.chat_import.Imports, 'send',
                          return_value='{"search":true,"reply":"可以在文件夹里找我们俩的私聊。"}') as send:
            stage = self.reply(self.call('ask', stage, **context, message='只找我们俩的私聊'), **context)
            self.assertFalse(stage['search_empty'])
            self.assertIn('不要补出没出现过的人名', send.call_args.args[3])
            stage = self.call('decline_search', stage, **context)
            self.assertFalse(stage['search_empty'])
            scan.assert_not_called()
            stage = self.reply(self.call('ask', stage, **context, message='请再找一次'), **context)
            stage = self.call('find', stage, **context, search_id=stage['search']['id'])
            self.assertTrue(stage['search_empty'])
            scan.assert_called_once()
        self.create('defer')
        self.app.chat_imports.assistants.clear()
        self.create('resume')
        stage = self.call('open', **context)
        self.assertEqual(stage['view']['route'], 'records')
        self.assertTrue(stage['search_empty'])
        stage = self.call('files', stage, **context, files=payload(CLAUDE))
        self.assertFalse(stage['search_empty'])
        self.assertEqual(len(stage['conversations']), 1)

    def test_creation_fill_survives_reloading_the_draft_and_ignores_stale_view(self):
        self.work.spaces.set_guide({'done': True})
        self.create('start', kind='life')
        self.create('import')
        ctx = dict(kind='card', creation=True)
        stage = self.call('files', self.call('open', **ctx), files=payload(CLAUDE), **ctx)
        key = stage['conversations'][0]['id']
        view = dict(route='records', selection={}, roles={}, owners={}, card='', message='', fill_seq=0)
        self.call('view', stage, **ctx, **view, seq=1)
        offer = {'reply': '填好了。', 'fill': {'selection': [key], 'analysis': [key],
                 'resume': {'from': '蓝桥那天'}, 'outreach': {'exclude': '草图'}}}
        with patch.object(web_import.chat_import.Imports, 'send', return_value=json.dumps(offer)):
            stage = self.reply(self.call('ask', stage, **ctx, message='导入蓝桥这段，从那天续聊，别先提草图。'), **ctx)
        self.call('view', stage, **ctx, **view, seq=2)
        self.create('defer')
        self.app.chat_imports.assistants.clear()
        self.create('resume')
        stage = self.call('open', **ctx)
        self.assertEqual(stage['view']['selection'], {key: True})
        self.assertEqual(stage['view']['creation_settings'],
                         {'analysis': [key], 'resume': {'from': '蓝桥那天'}, 'outreach': {'exclude': '草图'}})
        self.assertEqual(chat_archive.search(self.work.net, '蓝桥', self.work.label), [])
        self.assertTrue(stage['can_undo_fill'])
        stage = self.call('undo_fill', stage, **ctx)
        self.assertFalse(stage['can_undo_fill'])
        self.assertEqual(stage['view']['selection'], {})
        self.assertNotIn('analysis', stage['view']['creation_settings'])

    def test_creation_only_offers_three_question_cards(self):
        self.work.spaces.set_guide({'done': True})
        self.create('start', kind='life')
        self.create('import')
        ctx = dict(kind='card', creation=True)
        stage = self.call('open', **ctx)
        self.call('view', stage, **ctx, route='records', message='', selection={}, owners={}, card='')
        question = {'text': '哪位发言人是你？', 'answers': ['我是小舟', '我是小雨']}
        with patch.object(web_import.chat_import.Imports, 'send', return_value=json.dumps({'question': question})):
            for i in range(4):
                stage = self.reply(self.call('ask', stage, **ctx, message='请帮我核对发言人。'), **ctx)
                self.assertEqual(stage.get('fill_question'), question if i < 3 else None)

    def test_virtual_biography_is_a_separate_durable_draft_and_keeps_locked_edits(self):
        self.work.spaces.set_guide({'done': True})
        self.create('start', kind='life')
        self.create('import')
        ctx = dict(kind='card', creation=True)
        stage = self.call('open', **ctx)
        self.call('view', stage, **ctx, route='virtual', message='', selection={}, owners={}, card='')
        source_input = dict(message='她是雾灯里的照汐，灯塔镇长大。', conversations=[])
        with patch.object(web_import.chat_import.Imports, 'send', return_value=virtual_biography_reply()) as send:
            estimate = self.call('draft_estimate', stage, **ctx, **source_input)
            self.assertEqual(estimate['requests'], 1)
            send.assert_not_called()
            stage = self.reply(self.call('draft', stage, **ctx, confirmation=estimate['confirmation'], **source_input), **ctx)
            prompt = send.call_args.args[3]
            self.assertNotIn('self 是原主', prompt)
            self.assertNotIn('阅读笔记', prompt)
            self.assertIn('心情和相处', prompt)
            self.assertIn('reply 是创建助手对用户说的话', prompt)
            self.assertIn('只在对应细节写不确定', prompt)
            self.assertIn('source_work 只填能明确对应这个虚构角色的已知原作名', prompt)
            self.assertIn('"timing":"before|after"', prompt)
            self.assertIn(source_input['message'], prompt)
            send.assert_called_once()
        key = stage['draft_card']
        card = stage['cards'][0]
        self.assertEqual(card['appearance'], {'style': 'anime', 'source_work': '雾灯'})
        self.assertNotIn('self 是原主', card['text'])
        self.assertIn('心情和相处', card['text'])
        profile = card['biography']
        self.assertEqual({item['kind'] for item in profile['entries']}, {'background', 'events', 'relationships', 'memories'})
        self.assertEqual({item['source'] for item in profile['entries']}, {'canon', 'user', 'ai'})
        entries = {item['id']: item for item in profile['entries']}
        self.assertEqual((entries['mist']['timing'], entries['pier']['timing']), ('before', 'after'))
        self.assertTrue(entries['keeper']['uncertain'])
        self.assertEqual((entries['mist']['start'], entries['mist']['people'], entries['mist']['impact']),
                         ('第六年秋', '照汐、灯塔长', '学会先救人再管灯'))
        stage = self.call('biography_edit', stage, **ctx, card=key, entry='mist', revision=profile['revision'],
                          text='暴雨里救了灯塔长')
        revised = {item['id']: item for item in stage['cards'][0]['biography']['entries']}
        self.assertTrue(revised['mist']['locked'])
        self.assertTrue(revised['pier']['review'] and revised['keeper']['review'])
        self.assertEqual(revised['pier']['text'], entries['pier']['text'])
        self.assertFalse(revised['lamp']['review'])
        self.create('defer')
        self.app.chat_imports.assistants.clear()
        self.create('resume')
        stage = self.call('open', **ctx)
        self.assertEqual(stage['cards'][0]['biography']['entries'], list(revised.values()))
        with patch.object(web_import.chat_import.Imports, 'send', return_value=virtual_biography_reply('被重写', '翻修了北堤')):
            estimate = self.call('draft_estimate', stage, **ctx, card=key, **source_input)
            stage = self.reply(self.call('draft', stage, **ctx, card=key, confirmation=estimate['confirmation'], **source_input), **ctx)
        final = {item['id']: item for item in stage['cards'][0]['biography']['entries']}
        self.assertEqual(final['mist'], revised['mist'])
        self.assertEqual(final['pier']['text'], '翻修了北堤')
        result = self.call('confirm', stage, **ctx, card=stage['draft_card'], conversations=[], owners={})['result']
        member = result['companion']
        saved_card = self.app.act('persona_get', {'id': member})
        self.assertEqual(saved_card['appearance'], card['appearance'])
        saved = saved_card['biography']
        self.assertEqual(saved['entries'], list(final.values()))
        regeneration = json.loads(virtual_biography_reply('再次被重写', '北堤再建'))
        del regeneration['biography']['events'][0]  # The model can omit a locked entry and still refer to it.
        with patch.object(web_import.chat_import.Imports, 'send', return_value=json.dumps(regeneration)) as send:
            estimate = self.app.act('persona_biography_estimate', {'id': member})
            send.assert_not_called()
            updated = self.app.act('persona_biography_redraft', {'id': member, 'confirmation': estimate['confirmation']})
            send.assert_called_once()
        current = {item['id']: item for item in updated['entries']}
        self.assertEqual(current['mist'], revised['mist'])
        self.assertEqual(current['pier']['text'], '北堤再建')
        self.assertEqual(current['pier']['timing'], 'after')
        self.assertEqual(current['pier']['depends'], ['mist'])
        self.assertEqual([item['id'] for item in updated['entries'] if item['kind'] == 'events'], ['mist', 'pier'])
        self.assertEqual(self.app.act('persona_get', {'id': member})['biography'], updated)

    def test_new_biography_requires_a_valid_timing(self):
        raw = json.loads(virtual_biography_reply())['biography']
        event = raw['events'][0]
        del event['timing']
        with self.assertRaisesRegex(ValueError, '对话起点'):
            persona_biography.parse(raw)
        event['timing'] = 'unknown'
        with self.assertRaisesRegex(ValueError, '对话起点'):
            persona_biography.parse(raw)

    def test_biography_field_limits_keep_complete_words_and_existing_long_values(self):
        def fields(text, reference='', *, english=False):
            data = json.loads(virtual_biography_reply())['biography']
            data['background'][0].update(text=text, reference=reference)
            return persona_biography.parse(data, english=english)

        chinese = '字' * 320
        self.assertEqual(fields(chinese + '文')[0]['text'], chinese)
        latin = '字' * 311 + ' '
        self.assertEqual(fields(latin + 'check-in')[0]['text'], latin + 'check-in')
        self.assertEqual(fields(latin + 'check-ins')[0]['text'], latin.rstrip())
        prefix = '字' * 229 + ' '
        entries = fields('Full biography. ' * 25, prefix + "Nora’s notes", english=True)
        self.assertEqual(entries[0]['reference'], prefix + 'Nora’s')
        profile = persona_biography.merge(None, entries, '')
        original = entries[0]['text']
        edited = persona_biography.edit(profile, {'entry': entries[0]['id'], 'revision': profile['revision'],
                                                 'title': 'New title', 'text': original})
        self.assertEqual(edited['entries'][0]['text'], original)

    def test_world_book_loss_must_be_shown_and_confirmed_before_install(self):
        self.work.spaces.set_guide({'done': True})
        self.create('start', kind='life')
        self.create('import')
        ctx = dict(kind='card', creation=True)
        stage = self.call('open', **ctx)
        self.call('view', stage, **ctx, route='virtual', message='', selection={}, owners={}, card='')
        raw = {'data': {'name': '测试角色', 'description': '只用于本地测试。', 'character_book': {'entries': [
            {'name': '正文超限', 'content': '甲' * 801},
            {'name': '禁用', 'content': '还可以重新启用', 'enabled': False},
        ]}}}
        stage = self.call('files', stage, **ctx, files=payload(('world.json', encoded(raw))))
        card = stage['cards'][0]
        self.assertIn('801', card['world_warnings'][0])
        self.assertEqual(card['world_book'][1]['enabled'], False)
        with self.assertRaisesRegex(ValueError, '确认世界书导入差异'):
            self.call('confirm', stage, **ctx, card=card['id'], conversations=[], owners={})
        saved = self.call('confirm', stage, **ctx, card=card['id'], conversations=[], owners={}, world_accepted=True)
        room = self.app.act('persona_get', {'id': saved['result']['companion']})['fiction']
        self.assertEqual(len(room['world'][0]['text']), 800)
        self.assertEqual(room['world_entries'][1]['title'], '禁用')
        self.assertFalse(room['world_entries'][1]['enabled'])

    def test_virtual_sources_survive_reopen_and_verify_quotes_at_draft_and_redraft(self):
        self.work.spaces.set_guide({'done': True})
        self.create('start', kind='life')
        self.create('import')
        ctx = dict(kind='card', creation=True)
        stage = self.call('open', **ctx)
        self.call('view', stage, **ctx, route='virtual', message='', selection={}, owners={}, card='')
        description = dict(message='雾灯里的照汐。', conversations=[])
        world = [{'title': '夜市', 'keys': '鱼灯、鱼市', 'text': '鱼灯商会不收铜币。'}]
        world_card = {'data': {'name': '照汐', 'description': '雾港的守灯人。', 'character_book': {'entries': [
            {'name': '传信', 'keys': ['信鸥'], 'content': '信鸥只认蓝色邮袋。'},
            {'name': '旧设定', 'keys': ['石匠'], 'content': '这条已停用。', 'enabled': False},
        ]}}}
        stage = self.call('files', stage, **ctx, files=payload(('照汐.json', encoded(world_card))))
        card_id = stage['cards'][0]['id']
        quote = '照汐把雾港最后一盏灯留到了天亮。'
        raw = f'第一章 雾港\r\n{quote}\r\n第二章 北堤\r\n船匠在北堤等潮汐。\r\n'
        file, = payload(('雾灯.txt', raw.encode('utf-8')))
        with patch.object(web_import.chat_import.Imports, 'send') as send:
            old = self.call('draft_estimate', stage, **ctx, card=card_id, **description)
            stage = self.call('biography_edit', stage, **ctx, material={'world': world})
            stage = self.call('biography_edit', stage, **ctx, material={'original': file})
            with self.assertRaisesRegex(ValueError, '预计用量'):
                self.call('draft', stage, **ctx, confirmation=old['confirmation'], card=card_id, **description)
            send.assert_not_called()
        self.assertEqual(stage['fiction']['original'], '雾灯.txt')
        self.assertNotIn(quote, str(stage))
        self.create('defer')
        self.app.chat_imports.assistants.clear()
        self.create('resume')
        stage = self.call('open', **ctx)
        self.assertEqual(stage['fiction']['world'][0]['keys'], ['鱼灯', '鱼市'])

        def draft(_net, _member, _base, prompt, *_args, **_kwargs):
            data = json.loads(prompt.split('\n', 1)[1])
            self.assertEqual({row['title'] for row in data['world']}, {'夜市', '传信'})
            passage = next(row for row in data['passages'] if quote in row['text'])
            reply = json.loads(virtual_biography_reply())
            reply['biography']['events'][0].update(passage=passage['id'], quote=quote, reference='编造的出处')
            reply['biography']['relationships'][0].update(passage=passage['id'], quote='这句话没有出现在上传原文。')
            return json.dumps(reply, ensure_ascii=False)

        with patch.object(web_import.chat_import.Imports, 'send', side_effect=draft) as send:
            stage = self.reply(self.draft(stage, **ctx, card=card_id, **description), **ctx)
            send.assert_called_once()
        card = next(card for card in stage['cards'] if card['id'] == stage['draft_card'])
        entries = {row['id']: row for row in card['biography']['entries']}
        self.assertEqual(entries['mist']['reference'], '雾灯.txt · 第一章 雾港')
        self.assertEqual(entries['mist']['citation']['quote'], quote)
        self.assertIn(entries['mist']['citation']['quote'], raw)
        self.assertFalse(entries['mist']['uncertain'])
        self.assertTrue(entries['keeper']['uncertain'])
        self.assertNotIn('citation', entries['keeper'])
        result = self.call('confirm', stage, **ctx, card=card['id'], conversations=[], owners={})['result']
        member = result['companion']
        got = self.app.act('persona_get', {'id': member})
        self.assertEqual(got['fiction']['original'], '雾灯.txt')
        self.assertEqual({row['title'] for row in got['fiction']['world']}, {'夜市', '传信'})
        self.assertNotIn('fiction', got['biography'])
        with patch.object(web_import.chat_import.Imports, 'send', side_effect=draft) as send:
            estimate = self.app.act('persona_biography_estimate', {'id': member})
            updated = self.app.act('persona_biography_redraft', {'id': member, 'confirmation': estimate['confirmation']})
            send.assert_called_once()
        self.assertEqual(next(row for row in updated['entries'] if row['id'] == 'mist')['citation'], entries['mist']['citation'])

        current = self.app.act('persona_get', {'id': member})
        replacement, = payload(('雾灯修订.txt', '第一章\n雾港改用夜航旗。'.encode('utf-8')))
        change = {'id': member, 'revision': current['fiction']['revision'], 'material': {'original': replacement}}
        self.app.act('persona_biography_material', change)
        with self.assertRaisesRegex(ValueError, '已有更新'):
            self.app.act('persona_biography_material', change)
        after = self.app.act('persona_get', {'id': member})
        old_canon = next(row for row in after['biography']['entries'] if row['id'] == 'mist')
        self.assertTrue(old_canon['review'])
        self.assertEqual(old_canon['citation']['quote'], quote)

    def test_virtual_role_questions_do_not_dispatch_record_search_and_are_capped(self):
        self.work.spaces.set_guide({'done': True})
        self.create('start', kind='life')
        self.create('import')
        ctx = dict(kind='card', creation=True)
        stage = self.call('open', **ctx)
        self.call('view', stage, **ctx, route='virtual', message='', selection={}, owners={}, card='')
        question = {'text': '指的是哪个作品里的照汐？', 'answers': ['雾灯', '另一部作品']}
        with patch.object(web_import.chat_import.Imports, 'send',
                          return_value=json.dumps({'question': question, 'search': True, 'direct': 'wechat'})) as send:
            for i in range(4):
                stage = self.reply(self.call('ask', stage, **ctx, message='建一个叫照汐的角色'), **ctx)
                self.assertEqual(stage.get('fill_question'), question if i < 3 else None)
                self.assertIsNone(stage['search'])
                self.assertIsNone(stage['direct'])
                self.assertEqual(json.loads(send.call_args.args[3].split('\n', 1)[1])['questions_remaining'], max(0, 3 - i))

    def test_virtual_biography_uncertainty_toggle_keeps_canon_source_and_reference(self):
        entries = persona_biography.parse(json.loads(virtual_biography_reply())['biography'])
        profile = persona_biography.merge(None, entries, '')
        original = next(item for item in entries if item['id'] == 'mist')
        for uncertain in (True, False):
            profile = persona_biography.edit(profile, {'entry': 'mist', 'revision': profile['revision'], 'uncertain': uncertain})
            item = next(item for item in profile['entries'] if item['id'] == 'mist')
            self.assertEqual((item['source'], item['reference'], item['uncertain']),
                             ('canon', original['reference'], uncertain))

    def test_confirming_virtual_role_replaces_prior_locked_value_with_the_users_draft_edit(self):
        self.work.spaces.set_guide({'done': True})
        self.create('start', kind='life')
        self.create('import')
        ctx = dict(kind='card', creation=True)
        stage = self.call('open', **ctx)
        self.call('view', stage, **ctx, route='virtual', message='', selection={}, owners={}, card='')
        source = dict(message='生成雾灯里的照汐。', conversations=[])
        with patch.object(web_import.chat_import.Imports, 'send', return_value=virtual_biography_reply()):
            estimate = self.call('draft_estimate', stage, **ctx, **source)
            stage = self.reply(self.call('draft', stage, **ctx, confirmation=estimate['confirmation'], **source), **ctx)
        card = stage['cards'][0]
        member = 'imported-persona-' + card['id']
        old = persona_biography.edit(card['biography'], {'entry': 'mist', 'revision': card['biography']['revision'],
                                                       'text': '以前用户写的版本'})
        store = own.store(self.work.root, True)
        with store.lock:
            persona_biography.save(store.db, member, old)
        stage = self.call('biography_edit', stage, **ctx, card=card['id'], entry='mist',
                          revision=card['biography']['revision'], text='新草稿里用户改的版本')
        result = self.call('confirm', stage, **ctx, card=card['id'], conversations=[], owners={})['result']
        self.assertEqual(result['companion'], member)
        saved = self.app.act('persona_get', {'id': member})['biography']
        item = next(item for item in saved['entries'] if item['id'] == 'mist')
        self.assertEqual((item['text'], item['locked']), ('新草稿里用户改的版本', True))
        self.assertGreater(saved['revision'], old['revision'])

    def test_draft_uses_original_excerpts_when_model_returns_bad_evidence(self):
        from memorynet import chat_drafting
        reading = chat_drafting.Reading([('旧聊天', [('林穗', 'self', '原话还在。', None),
                                                      ('用户', 'user', '我知道。', None)])])
        checkpoint = reading.progress('test', None)
        prompts = []

        def send(prompt):
            prompts.append(prompt)
            if len(prompts) == 1:
                return '{"记忆":[{"时间":"","内容":"这是模型猜的缺席故事。","依据":[999]}]}'
            return '{"name":"林穗","text":"读了原话","reply":"已整理"}'

        result = reading.run(checkpoint, '起草角色卡', send, lambda: None)
        self.assertEqual(json.loads(result)['name'], '林穗')
        self.assertEqual(checkpoint['notes'][0][3], [1, 2])
        self.assertIn('原话还在。', prompts[1])
        self.assertNotIn('模型猜的', prompts[1])

    def test_side_by_side_reads_keep_every_answer_and_resume_only_the_missing(self):
        # user 12-04: pieces are read three at a time. Review 12-04: when the first of three failed, the two
        # that had come back were sent again on resume.
        import threading
        import time
        from memorynet import chat_drafting
        saved, lock, running, most, sent = [], threading.Lock(), [0], [0], []

        def read(batch):
            with lock:
                sent.append(batch)
                running[0] += 1
                most[0] = max(most[0], running[0])
            time.sleep(0.05 if batch == 0 else 0.01)  # the first piece fails last, after the other two came back
            with lock:
                running[0] -= 1
            if batch == 0:
                raise RuntimeError('掉线')
            return batch

        with self.assertRaises(RuntimeError):
            chat_drafting.read_batches(list(range(3)), 0, read, lambda i, b, raw: saved.append((i, raw)), workers=3)
        self.assertEqual(sorted(saved), [(2, 1), (3, 2)])
        self.assertEqual(most[0], 3)
        sent.clear()
        chat_drafting.read_batches(list(range(3)), {i for i, _ in saved}, lambda b: b if b else 'ok',
                                   lambda i, b, raw: saved.append((i, raw)), workers=3)
        self.assertEqual(sorted(saved), [(1, 'ok'), (2, 1), (3, 2)])

        # after a failure no new piece starts; the ones already out are kept
        saved.clear()
        sent.clear()

        def fail_fifth(batch):
            with lock:
                sent.append(batch)
            if batch == 4:
                raise RuntimeError('掉线')
            time.sleep(0.03)
            return batch

        with self.assertRaises(RuntimeError):
            chat_drafting.read_batches(list(range(10)), 2, fail_fifth, lambda i, b, raw: saved.append((i, raw)),
                                       workers=3)
        self.assertEqual(sorted(sent), [2, 3, 4])
        self.assertEqual(sorted(saved), [(3, 2), (4, 3)])

    def test_card_reading_resume_keeps_answers_out_of_order(self):
        import time
        from memorynet import chat_drafting
        rows = [('林穗' if n % 2 else '用户', 'self' if n % 2 else 'user', f'第 {n} 句' + '话' * 9000, None)
                for n in range(12)]
        reading = chat_drafting.Reading([('旧聊天', rows)])
        self.assertGreater(len(reading.batches), 3)
        checkpoint = reading.progress('test', None)
        calls, dropped = [], []

        def send(prompt):
            calls.append(prompt)
            if prompt.startswith(chat_drafting.READ_GUIDE):
                first = json.loads(prompt.split('\n\n', 1)[1])['分段'][0]['原话'][0][0]
                if first == 1 and not dropped:  # the first big piece drops once
                    dropped.append(True)
                    time.sleep(0.05)
                    raise RuntimeError('掉线')
                return json.dumps({'记忆': [{'时间': '', '内容': f'读过 {first}', '依据': [first]}]}, ensure_ascii=False)
            return '{"name":"林穗"}'

        with self.assertRaises(RuntimeError):
            reading.run(checkpoint, '起草', send, lambda: None)
        kept = {note[6] for note in checkpoint['notes']}
        self.assertNotIn(1, kept)
        self.assertTrue(kept)
        usage = reading.usage(checkpoint, '起草', 100)
        self.assertEqual(usage['requests'], len(reading.batches) - len(kept) + 2)
        self.assertEqual(usage['retry_requests'], usage['requests'] * 3)
        calls.clear()
        reading.run(checkpoint, '起草', send, lambda: None)
        read_again = [c for c in calls if c.startswith(chat_drafting.READ_GUIDE)]
        self.assertEqual(len(read_again), len(reading.batches) - len(kept))
        self.assertEqual(sorted(note[6] for note in checkpoint['notes']), list(range(1, len(reading.batches) + 1)))

    def test_card_reading_estimate_counts_saved_notes_at_their_length(self):
        # review 12-04: a resumed draft was estimated at 6,150 characters and sent 8,010
        from memorynet import chat_drafting
        rows = [('林穗' if n % 2 else '用户', 'self' if n % 2 else 'user', f'第 {n} 句' + '话' * 9000, None)
                for n in range(12)]
        reading = chat_drafting.Reading([('旧聊天', rows)])
        checkpoint = reading.progress('test', None)
        prompts = []

        def send(prompt):
            prompts.append(prompt)
            if prompt.startswith(chat_drafting.READ_GUIDE):
                first = json.loads(prompt.split('\n\n', 1)[1])['分段'][0]['原话'][0][0]
                memories = [{'时间': '2025-01', '内容': '长' * 300, '依据': [first]}] * chat_drafting._limit(
                    {'分段': [], '细读': True})
                return json.dumps({'记忆': memories}, ensure_ascii=False)
            return '{"name":"林穗"}'

        expected = reading.usage(checkpoint, '起草', 100)
        reading.run(checkpoint, '起草', send, lambda: None)
        self.assertGreaterEqual(expected['chars'], sum(map(len, prompts)))
        finished = reading.usage(checkpoint, '起草', 100)
        self.assertEqual(finished['requests'], 2)  # writing, and the optional look at originals
        self.assertGreaterEqual(finished['chars'], 2 * len(prompts[-1]))

    def test_changed_reading_says_it_starts_over(self):
        from memorynet import chat_drafting
        reading = chat_drafting.Reading([('旧聊天', [('林穗', 'self', '原话。', None)])])
        old = {'key': 'old', 'total': 3, 'notes': [[1, 1, [], [1], [], False]], 'state': 'paused'}
        fresh = reading.progress('test', old)
        self.assertTrue(fresh['restarted'])
        self.assertTrue(reading.usage(fresh, '起草', 100)['restarted'])
        self.assertFalse(reading.progress('test', None)['restarted'])

    def test_import_read_retries_a_dropped_connection(self):
        # user 2026-12-04: a card reading stopped at 130/173 on one read timeout
        from types import SimpleNamespace
        from memorynet import chat_import, gpt_tools
        calls, marks = [], []

        def send(_self, _connector, prompt, _cancelled, retry=False):
            calls.append(prompt)
            marks.append(retry)
            if len(calls) == 1:
                raise gpt_tools.RequestFailure('连接中断，本次答复尚未完成。', retryable=True, retry_after=0)
            return 'ok'

        with patch.object(chat_import.Accounting, 'send', send):
            self.assertEqual(chat_import.Imports.send(None, 'gpt', SimpleNamespace(), '读这一批'), 'ok')
        self.assertEqual(calls, ['读这一批', '读这一批'])
        self.assertEqual(marks, [False, True])  # the ledger counts the second send as a retry (review 12-04)
        calls.clear()

        def refuse(_self, _connector, prompt, _cancelled, retry=False):
            calls.append(prompt)
            raise gpt_tools.RequestFailure('请求不合法', retryable=False)

        with patch.object(chat_import.Accounting, 'send', refuse), self.assertRaises(gpt_tools.RequestFailure):
            chat_import.Imports.send(None, 'gpt', SimpleNamespace(), '读这一批')
        self.assertEqual(len(calls), 1)

    def test_import_read_tries_three_times_in_all_even_when_the_connector_retries(self):
        # review 12-04: a DeepSeek batch under a lasting 429 went out 9 times (the connector's 3 inside the import's 3)
        from types import SimpleNamespace
        from memorynet import chat_import, gpt_tools
        wire = []

        def limited():
            wire.append(True)
            raise gpt_tools.RequestFailure('HTTP 429', retryable=True, retry_after=0)

        def send(_self, _connector, _prompt, cancelled, retry=False):
            return gpt_tools.request_with_retry(limited, cancelled)  # what tool_loop does inside a connector

        with patch.object(chat_import.Accounting, 'send', send), self.assertRaises(gpt_tools.RequestFailure):
            chat_import.Imports.send(None, 'deepseek', SimpleNamespace(), '读这一批')
        self.assertEqual(len(wire), 3)
        wire.clear()
        cancelled = __import__('threading').Event()
        with self.assertRaises(gpt_tools.RequestFailure):  # outside an import the connector still retries
            gpt_tools.request_with_retry(limited, cancelled)
        self.assertEqual(len(wire), 3)

    def test_gpt_plain_answer_cut_before_completion_is_retryable(self):
        # review 12-04: part of the text came, then the connection closed before response.completed
        from memorynet import chatgpt_signin, gpt_tools
        cancelled = __import__('threading').Event()
        cut = [b'data: {"type":"response.output_text.delta","delta":"\xe8\xaf\xbb\xe5\x88\xb0"}\n', b'\n']
        with self.assertRaises(gpt_tools.RequestFailure) as caught:
            chatgpt_signin._consume(iter(cut), cancelled)
        self.assertTrue(caught.exception.retryable)
        done = cut + [b'data: {"type":"response.completed","response":{"status":"completed"}}\n', b'\n']
        self.assertEqual(chatgpt_signin._consume(iter(done), cancelled), '读到')

    def test_import_read_cuts_a_hung_request_and_sends_it_again(self):
        # 12-04: one batch's stream hung 28 minutes; the others read in ~20 s
        from types import SimpleNamespace
        from memorynet import chat_import
        stops = []

        def send(_self, _connector, _prompt, attempt, retry=False):
            if not stops:
                stops.append(attempt.wait(5))  # hangs until the cut ends this attempt
                return 'too late'
            return 'ok'

        with patch.object(chat_import, 'READ_SECONDS', 0.3), patch.object(chat_import.Accounting, 'send', send):
            self.assertEqual(chat_import.Imports.send(None, 'gpt', SimpleNamespace(), '读这一批'), 'ok')
        self.assertEqual(stops, [True])

    def test_import_read_keeps_a_request_that_is_still_writing(self):
        # review 12-04: a final summary still coming in was cut three times by a total limit
        import time
        from types import SimpleNamespace
        from memorynet import chat_import, gpt_tools
        calls = []

        def send(_self, _connector, _prompt, attempt, retry=False):
            calls.append(retry)
            for _ in range(10):  # 1 s in all, well past the limit, with content every 0.1 s
                time.sleep(.1)
                gpt_tools.beat(attempt)
            return '汇总'

        with patch.object(chat_import, 'READ_SECONDS', 0.3), patch.object(chat_import.Accounting, 'send', send):
            self.assertEqual(chat_import.Imports.send(None, 'gpt', SimpleNamespace(), '汇总'), '汇总')
        self.assertEqual(calls, [False])

    def test_import_read_ends_the_old_request_before_sending_again(self):
        # review 12-04: the next try went out while the old stream still ran; three Codex processes were left alive
        import threading
        from types import SimpleNamespace
        from memorynet import chat_import, gpt_tools
        live, overlap = [], []

        def send(_self, _connector, _prompt, attempt, retry=False):
            if live:
                overlap.append(True)
            if retry:
                return 'ok'
            ended = threading.Event()
            release = gpt_tools.on_hang_up(attempt, ended.set)  # a blocked read: only hanging up ends it
            live.append(True)
            try:
                ended.wait(5)
            finally:
                release()
                live.pop()
            return 'too late'

        with patch.object(chat_import, 'READ_SECONDS', 0.3), patch.object(chat_import.Accounting, 'send', send):
            self.assertEqual(chat_import.Imports.send(None, 'gpt', SimpleNamespace(), '读这一批'), 'ok')
        self.assertEqual(overlap, [])

        sends = []

        def deaf(_self, _connector, _prompt, attempt, retry=False):
            sends.append(retry)
            threading.Event().wait(3)  # takes no hang-up at all
            return 'too late'

        with patch.object(chat_import, 'READ_SECONDS', 0.3), patch.object(chat_import, 'HANG_UP_GRACE', 0.3), \
                patch.object(chat_import.Accounting, 'send', deaf):
            with self.assertRaises(gpt_tools.RequestFailure) as caught:
                chat_import.Imports.send(None, 'gpt', SimpleNamespace(), '读这一批')
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(sends, [False])  # not sent again while the old one still runs

    def test_import_read_is_not_sent_again_beside_a_process_not_confirmed_gone(self):
        # review 12-04: the reader thread ended but the old Codex process still ran, and the retry went out
        from types import SimpleNamespace
        from memorynet import chat_import, gpt_tools
        for how in ('connector', 'hang_up'):
            sends = []

            def send(_self, _connector, _prompt, attempt, retry=False):
                sends.append(retry)
                if how == 'connector':  # the connector's own kill could not confirm it
                    gpt_tools.left_running(attempt)
                    raise gpt_tools.RequestFailure('连接中断，本次答复尚未完成。', retryable=True)
                release = gpt_tools.on_hang_up(attempt, lambda: False)  # kill_tree: not confirmed
                try:
                    attempt.wait(5)
                finally:
                    release()
                return 'too late'

            with patch.object(chat_import, 'READ_SECONDS', 0.3), patch.object(chat_import.Accounting, 'send', send):
                with self.assertRaises(gpt_tools.RequestFailure) as caught:
                    chat_import.Imports.send(None, 'gpt', SimpleNamespace(), '读这一批')
            self.assertFalse(caught.exception.retryable, how)
            self.assertEqual(sends, [False], how)

    @unittest.skipUnless(__import__('os').name == 'nt', 'Windows process tree')
    def test_import_read_ends_what_an_ended_cli_left_running(self):
        # review 12-04: Codex's main process exited, a child still held the output, and the retry went out beside it
        import subprocess
        import sys
        from memorynet import connectors, gpt_tools, process_tree
        spawn = ('import subprocess, sys; c = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]);'
                 ' print(c.pid, flush=True)')

        def orphan():
            parent = subprocess.Popen([sys.executable, '-c', spawn], stdout=subprocess.PIPE)
            pid = int(parent.stdout.readline())
            parent.stdout.close()
            parent.wait(10)
            handle = process_tree._descendants(parent.pid)
            self.assertEqual(len(handle), 1)  # the ended parent's child is still found by its parent number
            self.addCleanup(lambda: subprocess.run(['taskkill', '/PID', str(pid), '/F'], capture_output=True))
            return parent, handle[0]

        import ctypes
        k = ctypes.WinDLL('kernel32')
        parent, handle = orphan()
        self.assertTrue(connectors._kill(parent))  # a chat round leaves it alone, as before
        self.assertEqual(k.WaitForSingleObject(handle, 0), 0x102)  # still running
        k.CloseHandle(handle)
        parent, handle = orphan()
        token = gpt_tools.SINGLE_TRY.set(True)  # inside retry_quiet
        try:
            self.assertTrue(connectors._kill(parent))
        finally:
            gpt_tools.SINGLE_TRY.reset(token)
        self.assertEqual(k.WaitForSingleObject(handle, 5000), 0)  # ended
        k.CloseHandle(handle)

    @unittest.skipUnless(__import__('os').name == 'nt', 'Windows process tree')
    def test_kill_tree_ends_a_grandchild_whose_parent_already_exited(self):
        # review 12-04 (third round): main and middle process ended first, the grandchild still held the output and
        # was not found through the process list; the retry went out beside it
        import ctypes
        import subprocess
        import sys
        from memorynet import process_tree
        grandchild = 'import time; time.sleep(60)'
        middle = (f'import subprocess, sys; c = subprocess.Popen([sys.executable, "-c", {grandchild!r}]);'
                  ' print(c.pid, flush=True)')
        main = (f'import subprocess, sys; m = subprocess.Popen([sys.executable, "-c", {middle!r}], stdout=subprocess.PIPE);'
                ' print(m.stdout.readline().decode().strip(), flush=True); m.wait()')
        proc = process_tree.spawn([sys.executable, '-c', main], stdout=subprocess.PIPE)
        pid = int(proc.stdout.readline())
        proc.stdout.close()
        proc.wait(10)
        self.addCleanup(lambda: subprocess.run(['taskkill', '/PID', str(pid), '/F'], capture_output=True))
        k = ctypes.WinDLL('kernel32')
        k.OpenProcess.restype = ctypes.c_void_p
        handle = k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        self.assertTrue(handle)
        self.addCleanup(k.CloseHandle, ctypes.c_void_p(handle))
        self.assertEqual(process_tree._descendants(proc.pid), [])  # the process list no longer leads to it
        self.assertTrue(process_tree.kill_tree(proc, wait=5))
        self.assertEqual(k.WaitForSingleObject(ctypes.c_void_p(handle), 0), 0)  # ended

    @unittest.skipUnless(__import__('os').name == 'nt', 'Windows process tree')
    def test_a_child_windows_will_not_open_is_not_taken_as_gone(self):
        # review 12-04 (third round): OpenProcess refused, the child was skipped and the cleanup reported success
        import ctypes
        import subprocess
        import sys
        from memorynet import process_tree
        parent = subprocess.Popen([sys.executable, '-c', 'import subprocess, sys, time; '
                                   'subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]); time.sleep(60)'])
        self.addCleanup(parent.wait, 10)
        self.addCleanup(lambda: subprocess.run(['taskkill', '/PID', str(parent.pid), '/T', '/F'], capture_output=True))
        import time
        deadline = time.monotonic() + 10
        while not process_tree._descendants(parent.pid) and time.monotonic() < deadline:
            time.sleep(.05)
        real = ctypes.WinDLL

        class Refused:
            def __call__(self, *_args):
                return None

        class Kernel:
            def __init__(self, *args, **kw):
                self.real = real(*args, **kw)

            def __getattr__(self, name):
                return Refused() if name == 'OpenProcess' else getattr(self.real, name)

        with patch.object(ctypes, 'WinDLL', Kernel), patch.object(ctypes, 'get_last_error', lambda: 5):
            with self.assertRaises(OSError):  # ERROR_ACCESS_DENIED; kill_tree then reports it not confirmed
                process_tree._descendants(parent.pid)
            job = process_tree.spawn([sys.executable, '-c', 'import time; time.sleep(60)'])
            self.addCleanup(job.wait, 10)
            self.addCleanup(job.kill)
            self.assertFalse(process_tree.kill_tree(job, wait=1))  # the same refusal inside a job

    @unittest.skipUnless(__import__('os').name == 'nt', 'Windows process tree')
    def test_import_read_is_sent_once_when_windows_refuses_the_job(self):
        # review 12-04 (fourth round): Windows refused the request's job, main and middle process exited, cleanup said
        # done, and the second try went out while the grandchild still ran
        import ctypes
        import subprocess
        import sys
        import threading
        from memorynet import gpt_tools, process_tree
        grandchild = 'import time; time.sleep(60)'
        middle = (f'import subprocess, sys; c = subprocess.Popen([sys.executable, "-c", {grandchild!r}]);'
                  ' print(c.pid, flush=True)')
        main = (f'import subprocess, sys; m = subprocess.Popen([sys.executable, "-c", {middle!r}], stdout=subprocess.PIPE);'
                ' print(m.stdout.readline().decode().strip(), flush=True); m.wait()')
        k = ctypes.WinDLL('kernel32')
        k.OpenProcess.restype = ctypes.c_void_p
        real = process_tree._job_kernel

        def refusing():
            kernel = real()
            return type('Refusing', (), {'__getattr__': lambda _s, name: getattr(kernel, name),
                                         'AssignProcessToJobObject': staticmethod(lambda *_a: 0)})()

        waited = gpt_tools._waited
        ready = threading.Event()

        def wait_for_send(work, cancelled, stuck, left):
            ready.clear()
            return waited(work, cancelled, lambda: ready.is_set() and stuck(), left)

        for refused in (True, False):
            sends, grandchildren, alive_at_retry = [], [], []

            def send(attempt, retry):
                if retry:  # the old grandchild must be gone before a second try starts
                    alive_at_retry.append(k.WaitForSingleObject(ctypes.c_void_p(grandchildren[-1]), 0) != 0)
                sends.append(retry)
                proc = process_tree.spawn([sys.executable, '-c', main], stdout=subprocess.PIPE)
                # kept registered: attempt.set() wakes this thread before hang_up runs the closers
                gpt_tools.on_hang_up(attempt, lambda: process_tree.kill_tree(proc, wait=3))
                pid = int(proc.stdout.readline())
                proc.stdout.close()
                self.addCleanup(lambda: subprocess.run(['taskkill', '/PID', str(pid), '/F'], capture_output=True))
                proc.wait(10)  # main and middle exited; only the grandchild runs
                handle = k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
                self.assertTrue(handle)
                self.addCleanup(k.CloseHandle, ctypes.c_void_p(handle))
                grandchildren.append(handle)
                self.assertFalse(attempt.is_set())
                ready.set()  # silence can be checked once the orphan exists, even under a slow build
                attempt.wait(10)
                raise gpt_tools.RequestFailure('连接中断，本次答复尚未完成。', retryable=True)

            with (patch.object(process_tree, '_job_kernel', refusing if refused else real),
                  patch.object(gpt_tools, '_waited', side_effect=wait_for_send),
                  self.assertRaises(gpt_tools.RequestFailure) as caught):
                gpt_tools.retry_quiet(send, threading.Event(), quiet=3, grace=5)
            if refused:  # not confirmed gone: one send only (before the fix: [True, True], sent beside the old one)
                self.assertEqual(alive_at_retry, [])
                self.assertEqual(sends, [False])
                self.assertFalse(caught.exception.retryable)
            else:  # in its job: ended, and confirmed so before each retry
                self.assertEqual(sends, [False, True, True])
                self.assertEqual(alive_at_retry, [False, False])
                self.assertEqual(k.WaitForSingleObject(ctypes.c_void_p(grandchildren[-1]), 5000), 0)

    @unittest.skipUnless(__import__('os').name == 'nt', 'Windows process tree')
    def test_closing_the_app_job_ends_a_codex_started_after_others_joined_it(self):
        # review 12-04 (fourth round): the app's exit job already had a member, the new Codex in its own job could not
        # join it, and closing the exit job left the new Codex running
        import ctypes
        import subprocess
        import sys
        from memorynet import connector_codex, local_model, process_tree
        k = ctypes.WinDLL('kernel32')
        k.OpenProcess.restype = ctypes.c_void_p
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        sleeper = [sys.executable, '-c', 'import time; time.sleep(60)']
        with patch.object(local_model, '_JOB', None):
            old = subprocess.Popen(sleeper)
            self.addCleanup(old.wait, 10)
            self.addCleanup(old.kill)
            self.assertTrue(local_model._bind_to_us(old))  # the exit job now has a member
            server = connector_codex.AppServer(sleeper, None, None, process_tree.kill_tree)
            self.addCleanup(server.close)
            handles = [k.OpenProcess(0x00100000, False, p.pid) for p in (old, server.process)]  # SYNCHRONIZE
            for handle in handles:
                self.addCleanup(k.CloseHandle, ctypes.c_void_p(handle))
            k.CloseHandle(ctypes.c_void_p(local_model._JOB))  # what Windows does when Leswi ends
        self.assertEqual([k.WaitForSingleObject(ctypes.c_void_p(h), 5000) for h in handles], [0, 0])  # both ended

    def test_codex_import_read_is_not_cut_while_the_cli_still_writes(self):
        # review 12-04 (third round): codex exec hands its text over only at the end, so a long answer looked silent
        # and all three tries were cut
        import sys
        import threading
        import time
        from memorynet import connectors, gpt_tools
        codex = connectors.CLIConnector('codex', exe=sys.executable, timeout=60)
        codex.text_only = True
        # silent three times as long as the silence limit, then the answer
        codex.args = lambda output, *a, **kw: ['-c', 'import sys, time; sys.stdin.read(); time.sleep(3); '
                                               f'open({str(output)!r}, "w", encoding="utf-8").write("写完了")']
        sends = []

        def send(attempt, retry):
            sends.append(retry)
            return codex._send('读这一批', cancelled=attempt)

        spawn = connectors.spawn

        def slow_spawn(*args, **kwargs):
            time.sleep(1.4)  # Process creation can outlast the ordinary silence limit too.
            return spawn(*args, **kwargs)

        with patch.object(connectors, 'spawn', slow_spawn):
            self.assertEqual(gpt_tools.retry_quiet(send, threading.Event(), quiet=1, grace=5), '写完了')
        self.assertEqual(sends, [False])  # one try, written through

    def test_claude_import_read_hands_its_text_over_in_pieces(self):
        # review 12-04: with --output-format json Claude's text came only at the end, so a long answer looked silent
        from memorynet import connectors, gpt_tools
        seen = []

        def popen(argv, **_kw):
            seen.append(argv)
            raise OSError('stop here')

        claude = connectors.CLIConnector('claude', exe='claude.exe')
        claude.text_only = True
        with patch.object(connectors.subprocess, 'Popen', popen):
            with self.assertRaises(OSError):
                claude._send('读这一批')
            token = gpt_tools.SINGLE_TRY.set(True)
            try:
                with self.assertRaises(OSError):
                    claude._send('读这一批')
            finally:
                gpt_tools.SINGLE_TRY.reset(token)
        self.assertNotIn('--include-partial-messages', seen[0])
        self.assertIn('--include-partial-messages', seen[1])
        self.assertIn('stream-json', seen[1])

    def test_gpt_import_read_has_no_total_time_limit(self):
        # review 12-04: a summary still sending text was cut at the 30-minute total limit
        import threading
        from types import SimpleNamespace
        from memorynet import chatgpt_signin, gpt_tools
        now = [0.0]

        def stream():
            for piece in ('汇', '总'):
                now[0] += 1000  # 2000 s in all, content all the way
                yield f'data: {{"type":"response.output_text.delta","delta":"{piece}"}}\n'.encode()
                yield b'\n'
            yield b'data: {"type":"response.completed","response":{"status":"completed"}}\n'
            yield b'\n'

        clock = SimpleNamespace(monotonic=lambda: now[0])
        with patch.object(chatgpt_signin, 'time', clock):
            with self.assertRaises(RuntimeError):  # a chat round keeps its limit
                chatgpt_signin._consume(stream(), threading.Event())
            token = gpt_tools.SINGLE_TRY.set(True)  # inside retry_quiet
            try:
                now[0] = 0.0
                self.assertEqual(chatgpt_signin._consume(stream(), threading.Event()), '汇总')
                now[0] = 0.0
                text, _ = chatgpt_signin._consume_items(stream(), threading.Event())
                self.assertEqual(text, '汇总')
            finally:
                gpt_tools.SINGLE_TRY.reset(token)

    def test_gpt_and_deepseek_streams_can_be_hung_up(self):
        import socket
        from types import SimpleNamespace
        from memorynet import gpt_tools
        a, b = socket.socketpair()
        try:
            stream = SimpleNamespace(fp=SimpleNamespace(raw=SimpleNamespace(_sock=a)))
            got = []

            def read():
                try:
                    got.append(a.recv(10))
                except OSError as exc:  # Windows: the shut socket refuses the read
                    got.append(exc)
            reader = __import__('threading').Thread(target=read, daemon=True)
            reader.start()
            gpt_tools.shut(stream)
            reader.join(2)
            self.assertFalse(reader.is_alive())
            self.assertEqual(len(got), 1)
        finally:
            a.close()
            b.close()

    def test_long_dated_card_reading_reads_every_day_and_resumes(self):
        # The user asked for the whole chosen chat to be read, however long it takes (original #7852).
        chat_sources = web_import.chat_sources
        start = datetime(2025, 1, 1, 12, tzinfo=UTC)
        messages = [chat_sources._row('林穗' if n % 2 else '用户', f'第 {n} 天' + '话' * 4000,
                                      (start + timedelta(days=n)).isoformat()) for n in range(60)]
        found = {'c': {'source': 'generic', 'title': '旧聊天', 'messages': messages}}
        roles = {'c': {'speaker': '林穗', 'user': '用户'}}
        reading, checkpoint, _ = chat_sources.card_reading(found, roles, '', None, None)
        # user 12-04: every day read once in big pieces, then the last year read again in small pieces for "now"
        whole = [batch for batch in reading.batches if not batch.get('细读')]
        again = [batch for batch in reading.batches if batch.get('细读')]
        self.assertEqual([line[0] for batch in whole for part in batch['分段'] for line in part['原话']],
                         list(range(1, 61)))
        self.assertLess(len(whole), 60)
        self.assertEqual([line[0] for batch in again for part in batch['分段'] for line in part['原话']],
                         list(range(1, 61)))  # all 60 days are within the last year
        self.assertEqual(checkpoint['total'], len(whole) + len(again))
        self.assertFalse(any(part['日期'].startswith(chat_drafting.ERA_PREFIX)
                             for batch in reading.batches for part in batch['分段']))
        self.assertEqual(len(reading.originals), 60)
        checkpoint['notes'] = [[1, 1, [['2025-01', '读过', [1]]], [1], [], False, 1]]
        resumed, kept, _ = chat_sources.card_reading(found, roles, '', None, checkpoint)
        self.assertIs(kept, checkpoint)
        self.assertEqual(len(resumed.batches), len(reading.batches))

    def test_card_draft_reads_the_last_year_again_by_date(self):
        # review 12-04: 700 days of chat had only the last 12 days read again
        chat_sources = web_import.chat_sources
        start = datetime(2024, 1, 1, 12, tzinfo=UTC)
        messages = [chat_sources._row('林穗' if n % 2 else '用户', f'第 {n} 天' + '话' * 4000,
                                      (start + timedelta(days=n)).isoformat()) for n in range(700)]
        found = {'c': {'source': 'generic', 'title': '旧聊天', 'messages': messages}}
        reading, _, _ = chat_sources.card_reading(found, {'c': {'speaker': '林穗', 'user': '用户'}}, '', None, None)
        again = [line[0] for batch in reading.batches if batch.get('细读')
                 for part in batch['分段'] for line in part['原话']]
        self.assertEqual(again, list(range(336, 701)))  # days 335..699: the 365 days up to the newest
        # review 12-04: one message without a date sent the whole chat back to its last 12 pieces
        messages[0] = chat_sources._row('用户', '第 0 天' + '话' * 4000, None)
        reading, _, _ = chat_sources.card_reading(found, {'c': {'speaker': '林穗', 'user': '用户'}}, '', None, None)
        again = [line[0] for batch in reading.batches if batch.get('细读')
                 for part in batch['分段'] for line in part['原话']]
        self.assertEqual(again, list(range(336, 701)))

    def test_card_draft_reads_again_only_lines_of_the_last_year(self):
        # review 12-04: a 2023 line shared a piece with 2026 ones and was read again as recent
        chat_sources = web_import.chat_sources
        messages = [chat_sources._row(who, text, when) for who, text, when in (
            ('林穗', '还在龙门上班。', '2023-05-01T12:00:00+00:00'),
            ('用户', '我在学剪辑。', '2025-12-20T12:00:00+00:00'),
            ('林穗', '在餐饮店上班，赚得少。', '2026-11-01T12:00:00+00:00'),
            ('用户', '我在用 AI 做软件。', '2026-11-02T12:00:00+00:00'))]
        found = {'c': {'source': 'generic', 'title': '旧聊天', 'messages': messages}}
        reading, _, _ = chat_sources.card_reading(found, {'c': {'speaker': '林穗', 'user': '用户'}}, '', None, None)
        whole = [line[0] for batch in reading.batches if not batch.get('细读')
                 for part in batch['分段'] for line in part['原话']]
        again = [line[0] for batch in reading.batches if batch.get('细读')
                 for part in batch['分段'] for line in part['原话']]
        self.assertEqual((whole, again), ([1, 2, 3, 4], [2, 3, 4]))

    def test_short_card_draft_still_reads_the_recent_part_again(self):
        # review 12-04: a chat read in one piece skipped the second read for "now"
        from memorynet import chat_drafting
        reading = chat_drafting.Reading([('旧聊天', [('林穗', 'self', '在酸菜鱼上班。', None)])])
        self.assertEqual([bool(batch.get('细读')) for batch in reading.batches], [False, True])

    def test_card_reading_estimate_bounds_quoted_memories_and_replies(self):
        # review 12-04: escaped quotes made prompts longer than estimated, replies were counted at 80 a memory
        from memorynet import chat_drafting
        rows = [('林穗' if n % 2 else '用户', 'self' if n % 2 else 'user', f'第 {n} 句' + '话' * 9000, None)
                for n in range(12)]
        reading = chat_drafting.Reading([('旧聊天', rows)])

        def run(when, text):
            checkpoint = reading.progress('test', None)
            prompts, replies = [], []

            def send(prompt):
                prompts.append(prompt)
                if prompt.startswith(chat_drafting.READ_GUIDE):
                    material = json.loads(prompt.split('\n\n', 1)[1])
                    first = material['分段'][0]['原话'][0][0]
                    memories = [{'时间': when, '内容': text, '依据': [first]}] * material['最多条数']
                    replies.append(json.dumps({'记忆': memories}, ensure_ascii=False, separators=(',', ':')))
                else:
                    replies.append('{"name":"林穗"}')
                return replies[-1]

            expected = reading.usage(checkpoint, '起草', 100)
            reading.run(checkpoint, '起草', send, lambda: None)
            self.assertGreaterEqual(expected['chars'], sum(map(len, prompts)))
            return expected, replies, checkpoint

        _, _, checkpoint = run('"' * 30, '"\\' * 150)  # longer than allowed and full of escapes
        self.assertTrue(all(len(json.dumps(m[1], ensure_ascii=False)) <= chat_drafting.MEMORY_CHARS + 2
                            for note in checkpoint['notes'] for m in note[2]))
        expected, replies, _ = run('2025-01', '长' * chat_drafting.MEMORY_CHARS)  # every memory at its full length
        self.assertGreaterEqual(expected['output_chars'], sum(map(len, replies)))

    def test_card_draft_reads_the_middle_and_manual_import_works_offline(self):
        self.work.spaces.set_guide({'step': 3, 'importing': True})
        records = ('old.json', encoded({'source': 'wechat', 'title': '旧聊天', 'messages': [
            {'speaker': '朋友', 'text': '中途商量好先听完再建议' if n == 50 else f'第 {n} 条'} for n in range(101)]}))
        context = dict(welcome=True, kind='card')
        stage = self.call('files', self.call('open', **context), files=payload(records), **context)
        row, = stage['conversations']
        chosen = [row['id']]
        with patch.object(web_import.chat_import.Imports, 'send',
                          side_effect=lambda *a, **k: reading_note(a[3], '{"name":"朋友","text":"先听完。"}')) as send:
            self.reply(self.draft(stage, conversations=chosen, **context), **context)
            self.assertIn('中途商量好先听完再建议', send.call_args_list[0].args[3])
        self.app.login_status.clear()
        card = ('card.json', encoded({'spec': 'chara_card_v2', 'data': {'name': '潮汐', 'description': '先听完'}}))
        stage = self.call('files', stage, files=payload(card), **context)
        self.assertFalse(stage['helper'])
        self.assertEqual(stage['conversations'], [dict(row, suggested=False)])
        manual = next(item['id'] for item in stage['cards'] if item['name'] == '潮汐')
        result = self.call('confirm', stage, card=manual, conversations=chosen, **context)['result']
        self.assertEqual(result['saved'], 1)
        self.call('finish', stage, **context)
        final = self.app.window_action('welcome', {'space': 'default', 'do': 'space', 'kind': 'life',
                                                   'companion': result['companion']})
        self.assertIsNone(final['welcome'])
        self.assertEqual(self.app.view.space().get('members'), [result['companion']])

    def test_card_reads_every_line_and_resumes_after_reopening_a_failed_guide(self):
        self.work.spaces.set_guide({'step': 3, 'importing': True})
        context = dict(welcome=True, kind='card')
        messages = [f'第{i}条 ' + '日常问候' * 10 for i in range(3000)]
        messages[29] = '很长的消息' * 1300 + '唯一的末尾证据'
        raw = '\n'.join(f'{"朋友" if i % 2 else "我"}：{message}' for i, message in enumerate(messages))
        stage = self.call('files', self.call('open', **context),
                          files=payload(('完整记录.txt', raw.encode('utf-8'))), **context)
        body = dict(conversations=[stage['conversations'][0]['id']], **context)
        seen, attempts = {}, []
        checked = False
        fake_key = 'sk-' + '2test' * 6

        def answer(*args, **kwargs):
            nonlocal checked
            prompt = args[3]
            if prompt.startswith(chat_drafting.READ_GUIDE):
                batch = reading_lines(prompt)
                attempts.append(batch[0][0])
                if len(attempts) == 2:
                    raise RuntimeError(f'Synthetic interruption {fake_key}')
                seen.update((line[0], line[3]) for line in batch)  # the long message arrives whole, never cut
                if any(line[0] == 30 for line in batch):
                    return json.dumps({'记忆': [{'时间': '', '内容': '说过一段很长的话。', '依据': [30]}]})
                return reading_note(prompt, None)
            self.assertEqual(sorted(seen.items()), list(enumerate(messages, 1)))
            details = json.loads(prompt.split('\n\n', 1)[1])
            self.assertTrue(details['最近细读'])  # the newest pieces were read a second time
            if '核对原话' not in details:
                self.assertIn(30, [line for memory in details['记忆'] for line in memory[2]])
                return '{"核对":[30]}'
            self.assertEqual(details['核对原话'][0][3], messages[29])
            checked = True
            return '{"name":"朋友","text":"完整读完后的草稿。"}'

        # one reader, so the second read is always the second piece
        with patch.object(web_import.chat_import.Imports, 'send', side_effect=answer) as send, \
                patch.object(web, 'data_dir', return_value=self.rooms.root), \
                patch.object(chat_drafting, 'READ_WORKERS', 1):
            estimate = self.call('draft_estimate', stage, **body)
            self.assertGreater(estimate['requests'], 10)
            with self.assertRaisesRegex(ValueError, '预计用量'):
                self.call('draft', stage, confirmation=estimate['confirmation'], message='改变要求', **body)
            send.assert_not_called()
            failed = self.reply(self.call('draft', stage, confirmation=estimate['confirmation'], **body), **context)
            self.assertEqual(failed['state'], 'failed')
            self.assertEqual(failed['reply'], '这次没处理完，可以用刚才的选择重试。')
            log = (self.rooms.root / web.CRASH_LOG).read_text(encoding='utf-8')
            self.assertIn('导入助手操作失败（draft）', log)
            self.assertIn('Traceback (most recent call last):', log)
            self.assertIn('RuntimeError: Synthetic interruption', log)
            self.assertIn('in answer', log)
            self.assertIn('[已隐藏：API 密钥]', log)
            self.assertNotIn(fake_key, log)
            self.assertIsNone(failed['draft_card'])
            self.assertEqual(failed['cards'], [])
            self.assertEqual(failed['draft_progress']['done'], 1)
            self.assertGreater(failed['draft_progress']['total'], 1)
            self.assertEqual(failed['draft_progress']['state'], 'paused')
            self.app.chat_imports.assistants.clear()
            reopened = self.call('open', **context)
            self.assertEqual(reopened['draft_progress'], failed['draft_progress'])
            remaining = self.call('draft_estimate', reopened, **body)
            self.assertEqual(remaining['requests'], estimate['requests'] - 1)
            done = self.reply(self.call('draft', reopened, confirmation=remaining['confirmation'], **body), **context)
        self.assertEqual(attempts[0], 1)
        self.assertEqual(attempts[1], attempts[2])  # the failed piece is read again first
        self.assertTrue(checked)
        self.assertEqual(done['cards'][0]['text'], '完整读完后的草稿。')
        self.assertIsNone(done['draft_progress'])

    def test_guide_carries_a_confirmed_card_and_restores_the_target_import(self):
        def guide(what, **body):
            return self.app.window_action('welcome', {'space': self.app.view.space_id, 'do': what, **body})

        guide('step', step=2)
        guide('step', step=3)
        card = self.call('open', kind='card', welcome=True)
        card = self.call('files', card, kind='card', welcome=True, files=payload(CLAUDE))
        source, = self.rooms.root.glob('welcome-input-*.mns')
        source_mtime = source.stat().st_mtime_ns
        old_id = card['conversations'][0]['id']
        with patch.object(web_import.chat_import.Imports, 'send',
                          side_effect=lambda *a, **k: reading_note(a[3], '{"name":"阿滢","text":"先听用户说完。"}')):
            card = self.draft(card, kind='card', welcome=True, conversations=[old_id])
            deadline = time.monotonic() + 5
            while card['state'] == 'running' and time.monotonic() < deadline:
                card = self.call('status', card, kind='card', welcome=True)
                time.sleep(.01)
        self.assertEqual(set(self.work.companions), {'dafeiyu'})
        accepted = self.call('confirm', card, kind='card', welcome=True, card=card['cards'][0]['id'])
        member = accepted['result']['companion']
        self.call('finish', accepted, kind='card', welcome=True)
        self.app.chat_imports.assistants.clear()
        target = guide('space', kind='life', companion=member)['target']
        self.assertEqual(target, self.work.spaces.single_of(member)['id'])
        with self.assertRaisesRegex(ValueError, '完成或取消'):
            guide('done')
        life = self.app.view
        stage = self.call('open', room=life, kind='life', welcome=True)
        row, = stage['conversations']
        self.assertEqual((row['id'], row['owner']), (old_id, member))
        self.call('view', stage, room=life, kind='life', welcome=True,
                  selection={old_id: False}, card='', message='先核对蓝桥', owners={})
        guide('step', step=3)
        with self.assertRaisesRegex(ValueError, '再改选'):
            guide('space', kind='life', companion='dafeiyu')
        self.app.chat_imports.assistants.clear()
        guide('space', kind='life', companion=member)
        restored = self.call('open', room=life, kind='life', welcome=True)
        self.assertEqual(restored['id'], stage['id'])
        self.assertEqual(restored['view']['selection'], {old_id: False})
        self.assertEqual(list(self.rooms.root.glob('welcome-input-*.mns')), [source])
        self.assertEqual(source.stat().st_mtime_ns, source_mtime)
        committed = self.call('confirm', restored, room=life, kind='life', welcome=True, conversations=[old_id])
        self.assertEqual(committed['result']['saved'], 1)
        self.call('finish', committed, room=life, kind='life', welcome=True)
        self.assertEqual(list(self.rooms.root.glob('welcome-*.*')), [])
        guide('step', step=3)
        self.assertEqual(guide('space', kind='life', companion=member)['welcome']['import_results'][target]['saved'], 1)
        self.assertIsNone(guide('done')['first_chat'])
        self.assertEqual(guide('confirm_appearance')['first_chat'], {'kind': 'life'})
        self.assertEqual(life.net.db.execute('SELECT owner FROM work_imports').fetchone()[0], member)

    def test_guide_large_file_is_written_once_without_blocking_status_and_reopens(self):
        self.work.spaces.set_guide({'step': 4, 'kind': 'work', 'target': 'default', 'picked_work': ['claude']})
        stage = self.call('open', welcome=True)
        data = json.loads(CLAUDE[1])
        data[0]['chat_messages'][0]['text'] += random.Random(23).randbytes(600_000).hex()
        files = payload((CLAUDE[0], encoded(data)))
        entered, release = threading.Event(), threading.Event()
        writes = []
        write_bytes = Path.write_bytes

        def hold_disk_write(path, blob):
            if path.name.startswith('welcome-input-'):
                writes.append(path)
                entered.set()
                if not release.wait(10):
                    raise TimeoutError('Test did not release the file write')
            return write_bytes(path, blob)

        with patch.object(Path, 'write_bytes', hold_disk_write):
            with ThreadPoolExecutor(max_workers=2) as pool:
                upload = pool.submit(self.call, 'files', stage, welcome=True, files=files)
                try:
                    self.assertTrue(entered.wait(5))
                    status = pool.submit(self.call, 'status', stage, welcome=True)
                    self.assertEqual(status.result(timeout=3)['state'], 'ready')
                finally:
                    release.set()
                stage = upload.result(timeout=10)
            source, = self.rooms.root.glob('welcome-input-*.mns')
            self.assertFalse(protect.sealed(source.read_bytes()))
            self.assertGreater(source.stat().st_size, 500_000)
            row, = stage['conversations']
            key = row['id']
            with patch.object(web_import.chat_import.Imports, 'send', return_value=json.dumps({'ids': [key]})):
                stage = self.call('ask', stage, welcome=True, message='找蓝桥')
                deadline = time.monotonic() + 5
                while stage['state'] == 'running' and time.monotonic() < deadline:
                    time.sleep(.01)
                    stage = self.call('status', stage, welcome=True)
            self.assertTrue(stage['conversations'][0]['suggested'])
            self.call('view', stage, welcome=True, selection={key: True}, owners={}, card='', message='找蓝桥', seq=20)
            self.call('view', stage, welcome=True, selection={key: False}, owners={}, card='', message='找蓝桥', seq=19)
            index = self.rooms.root / 'welcome-import.mns'
            self.assertLess(len(zlib.decompress(index.read_bytes())), 4096)
            preview = stage['conversations']

            self.work.close()
            self.work, self.app, _ = self.rooms.open()
            restored = self.call('open', welcome=True)
            self.assertEqual(restored['id'], stage['id'])
            self.assertEqual(restored['conversations'], preview)
            self.assertEqual(restored['view']['selection'], {key: True})
            committed = self.call('confirm', restored, welcome=True, conversations=[key])
            self.assertEqual(committed['result']['saved'], 1)
            self.assertTrue(self.call('finish', committed, welcome=True)['ready'])
        self.assertEqual(len(writes), 1)
        self.assertEqual(list(self.rooms.root.glob('welcome-*.*')), [])

    def test_guide_cancel_cleans_up_the_replaced_export_and_its_draft(self):
        self.work.spaces.set_guide({'step': 3})
        stage = self.call('open', kind='card', welcome=True)
        stage = self.call('files', stage, kind='card', welcome=True, files=payload(CLAUDE))
        first, = self.rooms.root.glob('welcome-input-*.mns')
        replacement = dict(kind='card', welcome=True, files=payload(chatgpt()))
        with patch.object(web_import, '_store_guide_stage', side_effect=OSError('Simulated write failure')):
            with self.assertRaisesRegex(ValueError, '原来的选择还在'):
                self.call('files', stage, **replacement)
        self.assertEqual(list(self.rooms.root.glob('welcome-input-*.mns')), [first])
        self.assertEqual(self.call('status', stage, kind='card', welcome=True)['conversations'],
                         stage['conversations'])
        stage = self.call('files', stage, **replacement)
        second, = self.rooms.root.glob('welcome-input-*.mns')
        self.assertNotEqual(first, second)
        self.assertEqual(stage['conversations'][0]['title'], '石桥验收')
        self.assertTrue(self.call('cancel', stage, kind='card', welcome=True)['skipped'])
        self.assertEqual(list(self.rooms.root.glob('welcome-*.*')), [])

    def test_guide_can_reselect_or_cancel_after_a_missing_or_unreadable_payload(self):
        self.work.spaces.set_guide({'step': 4, 'kind': 'work', 'target': 'default', 'picked_work': ['claude']})
        for replacement in (None, b'not JSON', protect.MAGIC + b'unreadable'):
            with self.subTest(replacement=replacement):
                stage = self.call('files', self.call('open', welcome=True), welcome=True, files=payload(CLAUDE))
                source, = self.rooms.root.glob('welcome-input-*.mns')
                if replacement is None:
                    source.unlink()
                else:
                    source.write_bytes(replacement)
                self.app.chat_imports.assistants.clear()

                ready = self.call('open', welcome=True)
                self.assertEqual(ready['state'], 'ready')
                self.assertEqual(ready['conversations'], [])
                self.assertNotEqual(ready['id'], stage['id'])
                self.assertIn('请重新选择文件', ready['reply'])
                self.assertEqual(self.work.spaces.guide()['pending_import'], ready['id'])
                self.assertFalse(source.exists())
                if replacement is None:
                    ready = self.call('files', ready, welcome=True, files=payload(CLAUDE))
                    self.assertEqual(ready['conversations'], stage['conversations'])
                self.assertTrue(self.call('cancel', ready, welcome=True)['skipped'])
                self.assertNotIn('pending_import', self.work.spaces.guide())
                self.assertEqual(list(self.rooms.root.glob('welcome-*.*')), [])

    def test_guide_can_reselect_or_cancel_after_bad_progress_and_logs_failed_cleanup(self):
        self.work.spaces.set_guide({'step': 4, 'kind': 'work', 'target': 'default', 'picked_work': ['claude']})
        progress = self.rooms.root / 'welcome-import.mns'
        for replacement in (b'bad compression', zlib.compress(b'[]'), None):
            with self.subTest(replacement=replacement):
                stage = self.call('files', self.call('open', welcome=True), welcome=True, files=payload(CLAUDE))
                source, = self.rooms.root.glob('welcome-input-*.mns')
                self.app.chat_imports.assistants.clear()
                if replacement is None:
                    read = Path.read_bytes
                    unlink = Path.unlink

                    def denied(path):
                        if path == progress and path.exists():
                            raise PermissionError(13, '暂时无法读取')
                        return read(path)

                    def occupied(path, *args, **kwargs):
                        if path == source:
                            raise PermissionError(13, '文件被占用')
                        return unlink(path, *args, **kwargs)

                    with patch.object(Path, 'read_bytes', denied), patch.object(Path, 'unlink', occupied), \
                         self.assertLogs(web_import.__name__, level='WARNING') as logs:
                        ready = self.call('open', welcome=True)
                    self.assertIn(source.name, '\n'.join(logs.output))
                    self.assertTrue(source.exists())
                else:
                    progress.write_bytes(replacement)
                    ready = self.call('open', welcome=True)
                    self.assertFalse(source.exists())
                self.assertEqual((ready['state'], ready['conversations']), ('ready', []))
                self.assertNotEqual(ready['id'], stage['id'])
                self.assertIn('请重新选择文件', ready['reply'])
                if replacement is not None:
                    ready = self.call('files', ready, welcome=True, files=payload(CLAUDE))
                    self.assertEqual(ready['conversations'], stage['conversations'])
                self.assertTrue(self.call('cancel', ready, welcome=True)['skipped'])
                self.assertEqual(list(self.rooms.root.glob('welcome-*.*')), [])

    def test_work_guide_keeps_an_unreadable_companion_import_on_hold(self):
        spaces = self.work.spaces
        self.app.switch_to(self.life.space_id)
        spaces.set_guide({'step': 4, 'kind': 'life', 'target': self.life.space_id})
        life = {'room': self.life, 'kind': 'life', 'welcome': True}
        saved = self.call('files', self.call('open', **life), files=payload(CLAUDE), **life)
        life_guide = spaces.guide()
        progress = self.rooms.root / 'welcome-import.mns'
        original_progress = progress.read_bytes()
        source, = self.rooms.root.glob('welcome-input-*.mns')
        original_source = source.read_bytes()

        self.app.switch_to('default')
        spaces.set_guide({'step': 4, 'kind': 'work', 'target': 'default', 'picked_work': ['claude'],
                          'kept_life_guide': life_guide})
        for damaged in (b'bad compression', zlib.compress(b'[]')):
            with self.subTest(damaged=damaged):
                progress.write_bytes(damaged)
                work = self.call('files', self.call('open', welcome=True), welcome=True, files=payload(CLAUDE))
                self.assertEqual(len(work['conversations']), 1)
                self.assertTrue(self.call('cancel', work, welcome=True)['skipped'])
                self.assertEqual(progress.read_bytes(), damaged)
                self.assertEqual(source.read_bytes(), original_source)

        progress.write_bytes(original_progress)
        self.app.chat_imports.assistants.clear()
        spaces.set_guide(life_guide)
        self.app.switch_to(self.life.space_id)
        restored = self.call('open', **life)
        self.assertEqual((restored['id'], restored['conversations']), (saved['id'], saved['conversations']))

    def test_guide_can_skip_the_companion_import_when_carried_payload_is_missing(self):
        self.app.switch_to(self.life.space_id)
        stage = {'id': 'carried', 'kind': 'card', 'state': 'handed', 'cards': {}, 'payload': '0' * 32}
        web_import._store_guide_stage(self.work.spaces, stage)
        self.work.spaces.set_guide({'step': 4, 'kind': 'life', 'target': self.life.space_id,
                                    'prepared': {'companion': 'dafeiyu', 'carry': 'carried'}})

        ready = self.call('open', room=self.life, kind='life', welcome=True)
        self.assertEqual(ready['state'], 'ready')
        self.assertIn('请重新选择文件', ready['reply'])
        self.assertTrue(self.call('cancel', ready, room=self.life, kind='life', welcome=True)['skipped'])
        guide = self.work.spaces.guide()
        self.assertEqual(guide['prepared'], {'companion': 'dafeiyu'})
        self.assertNotIn('pending_import', guide)
        self.assertEqual(list(self.rooms.root.glob('welcome-*.*')), [])

    def test_guide_keeps_the_confirmation_when_its_payload_is_missing(self):
        self.work.spaces.set_guide({'step': 4, 'kind': 'work', 'target': 'default', 'picked_work': ['claude']})
        stage = self.call('files', self.call('open', welcome=True), welcome=True, files=payload(CLAUDE))
        committed = self.call('confirm', stage, welcome=True, conversations=[stage['conversations'][0]['id']])
        source, = self.rooms.root.glob('welcome-input-*.mns')
        source.unlink()
        self.app.chat_imports.assistants.clear()

        restored = self.call('open', welcome=True)
        self.assertEqual(restored['state'], 'done')
        self.assertEqual(restored['result'], committed['result'])
        self.assertEqual(self.call('finish', restored, welcome=True)['saved'], 1)
        self.assertEqual(list(self.rooms.root.glob('welcome-*.*')), [])

    def test_guide_restores_a_legacy_draft_and_keeps_identified_lines_after_restart(self):
        self.work.spaces.set_guide({'step': 4, 'kind': 'work', 'target': 'default', 'picked_work': ['claude']})
        stage = self.call('open', welcome=True)
        stage_path = self.rooms.root / 'welcome-import.mns'
        legacy = zlib.decompress(stage_path.read_bytes())
        legacy = json.loads(legacy)
        sample = '[小池] 看见蓝桥\n[小雨] 我也看见了。'.encode('utf-8')
        file = ('旧聊天.txt', sample)
        web_import._inspect(legacy, [file], {'claude': 'claude'}, None)
        stage_path.write_bytes(zlib.compress(web_import._guide_bytes(legacy)))
        self.app.chat_imports.assistants.clear()
        stage = self.call('open', welcome=True)
        self.assertTrue(stage['can_identify'])

        answer = json.dumps([[1, 5, '小池'], [2, 5, '小雨']])
        with patch.object(web_import.chat_import.Imports, 'send', return_value=answer):
            stage = self.call('identify', stage, welcome=True)
            deadline = time.monotonic() + 5
            while stage['state'] == 'running' and time.monotonic() < deadline:
                time.sleep(.01)
                stage = self.call('status', stage, welcome=True)
        self.app.chat_imports.assistants.clear()
        restored = self.call('open', welcome=True)
        self.assertFalse(restored['can_identify'])
        row, = restored['conversations']
        self.assertEqual(row['sample'][0]['text'], '看见蓝桥')
        self.assertEqual(restored['conversations'], stage['conversations'])
        self.call('cancel', restored, welcome=True)

    def test_same_provider_requires_a_human_choice(self):
        with patch.object(self.work.work_members['deepseek'], 'provider', 'claude', create=True):
            stage = self.call('files', self.call('open'), files=payload(CLAUDE))
            row, = stage['conversations']
            self.assertIsNone(row['owner'])
            with self.assertRaisesRegex(ValueError, '归属'):
                self.call('confirm', stage, conversations=[row['id']])
            self.call('confirm', stage, conversations=[row['id']], owners={row['id']: 'deepseek'})
        self.assertIn('"owner": "DeepSeek"', chat_archive.search(self.work.net, '蓝桥', self.work.label)[0])

    def test_unknown_text_ai_locates_lines_then_commit_keeps_original_words(self):
        text = '[小池] 看见蓝桥\n和水面上的灯。\n[小雨] 我也看见了。'
        stage = self.call('files', self.call('open'), files=payload(('旧聊天.txt', text.encode('utf-8'))))
        self.assertTrue(stage['can_identify'])
        self.assertFalse(stage['conversations'])
        answer = json.dumps([[1, 5, '小池'], [3, 5, '小雨']])
        with patch.object(web_import.chat_import.Imports, 'send', return_value=answer):
            stage = self.call('identify', stage)
            until = time.monotonic() + 5
            while stage['state'] == 'running' and time.monotonic() < until:
                time.sleep(.01)
                stage = self.call('status', stage)
        item, = stage['conversations']
        self.assertEqual(item['sample'][0]['text'], '看见蓝桥\n和水面上的灯。')
        self.call('confirm', stage, conversations=[item['id']], owners={item['id']: 'claude'})
        quote = chat_archive.search(self.work.net, '蓝桥', self.work.label)[0]
        self.assertIn('看见蓝桥', quote)

    def test_search_restarts_when_a_member_connects(self):
        self.app.login_status.clear()
        stage = self.call('files', self.call('open'), files=payload(CLAUDE, chatgpt()))
        stage = self.call('ask', stage, message='找谈过蓝桥的聊天')
        self.assertEqual(stage['state'], 'waiting')
        self.assertEqual(self.call('status', stage)['state'], 'waiting')
        self.app.login_status['deepseek'] = (True, '可用')
        with patch.object(web_import.chat_import.Imports, 'send', return_value='{"terms":["蓝桥"]}'):
            until = time.monotonic() + 5
            while stage['state'] in ('waiting', 'running') and time.monotonic() < until:
                stage = self.call('status', stage)
                time.sleep(.01)
        self.assertEqual(stage['state'], 'review')
        first = stage['conversations'][0]
        self.assertTrue(first['suggested'])
        self.assertEqual(first['source'], 'claude')
