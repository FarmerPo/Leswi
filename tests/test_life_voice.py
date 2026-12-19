"""Fakes for model/device behavior, with real routing and temporary memory stores."""
import base64
import http.client
import io
import json
import pathlib
import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import wave

from memorynet import attachments, backup, chapters, companion_rhythm as rhythm, life_voice as v, portable, web_files, web_voice
from memorynet.net import MemoryNet
from memorynet.protect import data_protector

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_two_rooms as rooms


def wav(rate=16000, frames=400, value=b'\x00\x01'):
    raw = io.BytesIO()
    with wave.open(raw, 'wb') as stream:
        stream.setparams((1, 2, rate, 0, 'NONE', ''))
        stream.writeframes(value * frames)
    return raw.getvalue()


class AudioTests(unittest.TestCase):
    def test_formats_and_limits(self):
        self.assertEqual(v.asr_pcm(wav(48000, 1200)), v.pcm(wav())[0])
        for raw, msg in [
            (b'not wav', '格式不支持'), (wav(frames=0), '没有录到'),
            (wav(value=b'\0\0'), '没有录到'), (wav()[:-4], '不完整'),
            (wav(rate=1000), '8–48 kHz'), (wav(frames=16000 * 30 + 1), '太长'),
            (bytes(v.MAX_BYTES + 1), '太大'),
        ]:
            with self.subTest(msg=msg), self.assertRaisesRegex(v.VoiceError, msg):
                v.pcm(raw)

    def test_process_timeout_and_cancellation(self):
        args = [sys.executable, '-I', '-B', '-c', 'import time; time.sleep(30)']
        with self.assertRaisesRegex(v.VoiceError, '超时'):
            v._child(args, b'', lambda: False, .15, '语音识别')
        cancelled = threading.Event()
        timer = threading.Timer(.1, cancelled.set)
        timer.start()
        try:
            with self.assertRaises(v.VoiceCancelled):
                v._child(args, b'', cancelled.is_set, 30, '语音识别')
        finally:
            timer.join()

    @unittest.skipUnless(attachments.find_ffmpeg(), 'FFmpeg not available')
    def test_tuning_changes_wav_and_default_preserves_the_bytes(self):
        from math import pi, sin
        from struct import iter_unpack, pack

        rate = 16000
        raw = io.BytesIO()
        with wave.open(raw, 'wb') as audio:
            audio.setparams((1, 2, rate, 0, 'NONE', ''))
            audio.writeframes(b''.join(pack('<h', int(2000 * sin(2 * pi * 440 * i / rate))) for i in range(rate)))
        raw = raw.getvalue()
        ffmpeg = attachments.find_ffmpeg()
        self.assertIs(v.tune_audio(raw, v.DEFAULT_TUNING, lambda: False, ffmpeg), raw)
        settings = {'pitch': 3, 'speed': 85, 'brightness': 3}
        adjusted = v.tune_audio(raw, settings, lambda: False, ffmpeg)
        data, sample_rate, channels = v.pcm(adjusted)
        self.assertEqual((sample_rate, channels), (rate, 1))
        self.assertAlmostEqual(len(data) / (2 * rate), 1 / .85, delta=.06)
        samples = [value for value, in iter_unpack('<h', data)]
        crossings = sum(before < 0 <= after for before, after in zip(samples, samples[1:]))
        self.assertAlmostEqual(crossings * rate / len(samples), 440 * 2 ** .25, delta=10)

    def test_speech_text(self):
        text = '你好，看看[这里](https://example.test/a)！ <表情>开心</表情> https://example.test/b。 <语音/>'
        self.assertEqual(v.split_mark(text)[0], True)
        self.assertEqual(v.speech_text(text), '你好，看看这里！ 。')

    def test_bundled_voices_have_reference_and_both_previews(self):
        # The caption is what the clip says; the 12-07 remade voices read the preview sentence instead.
        original = '我在呢。刚才在院子里转了一圈，阳光挺好的。有什么想聊的，慢慢说，我在听。'
        remade = '晚上好，我给你留了一盏灯。有什么想聊的，慢慢说，我在听。'
        captions = {'female_3': original, 'male_1': original, 'male_2': original, 'male_3': original,
                    **{f'female_{n}': remade for n in (1, 2, 4, 5, 6, 7)}}
        self.assertEqual(set(v.DEFAULT_VOICES), set(captions))
        for name in v.DEFAULT_VOICES:
            with self.subTest(name=name):
                reference = v.DefaultSpeaker(name).reference()
                self.assertEqual(v.pcm(base64.b64decode(reference['clip']))[1:], (24000, 1))
                self.assertEqual(reference['caption'], captions[name])
                for language in ('Chinese', 'English'):
                    self.assertEqual(v.pcm(v.DefaultSpeaker(name).preview(language))[1:], (24000, 1))

    def test_synthesis_sends_all_words_at_the_limit_and_skips_longer_replies(self):
        speaker = v.DefaultSpeaker('male_2')
        tail = '这是结尾四八二七。'
        reply = '甲' * (600 - len(tail)) + tail
        audio = wav()
        with patch.object(v, 'synthesize_clone', return_value=audio) as synth:
            self.assertEqual(speaker.speak(reply, lambda: False), audio)
            self.assertEqual(synth.call_args.args[0], speaker.reference())
            self.assertEqual(synth.call_args.args[1], reply)
            for extra in (1, 59):
                with self.subTest(chars=len(reply) + extra):
                    synth.reset_mock()
                    result = speaker.speak('甲' * extra + reply, lambda: False)
                    synth.assert_not_called()
                    self.assertIsNone(result)

    def test_language_preference_reaches_synthesis(self):
        speaker = v.DefaultSpeaker('female_3')
        audio = wav()
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            for pref, expected in (('en', 'English'), ('zh', 'Chinese')):
                (root / 'attention.json').write_text('{"language": "' + pref + '"}', encoding='utf-8')
                with (patch.object(v, 'data_dir', return_value=root),
                      patch.object(v, 'synthesize_clone', return_value=audio) as synth):
                    self.assertEqual(speaker.speak('嗨 Hello', lambda: False, language=v.language()), audio)
                    self.assertEqual(synth.call_args.args[2], expected)


class CompanionVoiceTests(unittest.TestCase):
    def setUp(self):
        rooms.TwoRoomsTests.setUp(self)
        self.work, self.app, self.events = rooms.TwoRoomsTests.open(self)
        self.room = self.work.sibling
        self.app.switch_to(self.room.space_id)
        self.room.pulse.features('instant_reply', True)
        self.member = 'dafeiyu'
        self.audio = wav()
        self.heard = '我的纪念日是二月二十五号。'
        self.words = '我听见了，慢慢说。'
        self.provider = self.work.work_members['deepseek']
        self.enterContext(patch.object(v, 'data_dir', return_value=self.root))

    def action(self, name, *, room=None, **body):
        return self.app.window_action('voice_' + name, {'space': (room or self.room).space_id, **body})

    def submit(self):
        ident = self.action('begin')['id']
        self.action('submit', id=ident, audio=base64.b64encode(self.audio).decode('ascii'))
        return ident

    def wait(self, ident):
        until = time.monotonic() + 12
        while time.monotonic() < until:
            state = self.action('status', id=ident)
            if state['state'] in ('done', 'cancelled', 'error'):
                return state
            threading.Event().wait(.02)
        self.fail('voice job did not finish')

    def enabled(self, *, synth=True):
        """Return the recognizer and the local synthesis stand-ins as one object."""
        self.enterContext(patch.object(v.Engines, 'asr_ready', return_value=True))
        hear = self.enterContext(patch.object(v.Engines, 'hear', return_value=self.heard))
        self.enterContext(patch.object(v, 'clone_runtime', return_value='installed'))
        speak = self.enterContext(patch.object(v, 'synthesize_clone', return_value=self.audio if synth else None))
        self.action('set', enabled=True, selection='female_1')
        return types.SimpleNamespace(hear=hear, speak=speak)

    def test_windows_without_voice_keep_using_normal_model(self):
        with patch.object(v.Engines, 'asr_ready', return_value=False), patch.object(v, 'clone_runtime', return_value=None):
            self.assertFalse(self.action('config')['enabled'])
            with self.assertRaisesRegex(v.VoiceError, '本机语音识别'):
                self.action('begin')
        with patch.object(self.provider, 'send', return_value='照常聊天。<语音/>') as normal:
            result = self.room.send('普通文字', targets=[self.member])
        self.assertEqual(result[self.member]['text'], '照常聊天。')
        self.assertNotIn('想把本轮整条', str(normal.call_args.args[0]))
        self.assertFalse(web_files.describe(self.room, result[self.member]['id'], 't'))

    def test_ordinary_voice_reports_skipped_partial_and_ready_installation(self):
        base = self.root / 'components' / 'qwen-tts-v1'
        python = base / 'python' / 'python.exe'
        weight = base / 'engine' / 'model-base-small' / 'weight.gguf'
        python.parent.mkdir(parents=True)
        weight.parent.mkdir(parents=True)
        with (patch.object(v, 'ORDINARY', True), patch.object(v, 'data_root', return_value=self.root),
              patch.object(web_voice, 'ORDINARY', True)):
            self.assertTrue(self.action('config')['tts_setup'])
            python.touch()
            (base / 'ready.txt').write_text('python/python.exe\nengine/model-base-small/weight.gguf\n', encoding='ascii')
            self.assertTrue(self.action('config')['tts_setup'])
            weight.touch()
            config = self.action('config')
            self.assertTrue(config['tts'])
            self.assertFalse(config['tts_setup'])
            self.assertEqual(v.clone_runtime(), (python, base / 'engine'))

    def test_voice_is_normal_user_message_and_memory_without_sending_wav(self):
        engine = self.enabled()
        with (patch.object(self.provider, 'send', return_value=self.words) as provider,
              patch.object(self.room.caretaker, 'observe_user', wraps=self.room.caretaker.observe_user) as observe):
            ident = self.submit()
            with self.assertRaisesRegex(v.VoiceError, '已结束'):
                self.action('submit', id=ident, audio=base64.b64encode(self.audio).decode())
            self.assertEqual(self.wait(ident), {'state': 'done', 'error': ''})
        provider.assert_called_once()
        self.assertIn(self.heard, str(provider.call_args.args[0]))
        self.assertFalse(any(self.audio in image for image in provider.call_args.kwargs.get('images', ())))
        self.assertNotIn(repr(self.audio), str(provider.call_args))
        observe.assert_called_once()
        self.assertEqual(observe.call_args.args[1], self.heard)
        engine.speak.assert_called_once()
        ids = [row['id'] for row in reversed(self.room.history_page())]
        self.assertEqual(len(ids), 2)
        self.assertEqual([self.room.net.care_original_text(i) for i in ids], [self.heard, self.words])
        for oid in ids:
            self.assertEqual(web_files.response(self.room, oid, 0, {})[:2], (self.audio, 'audio/wav'))
        self.assertEqual(self.room.files_for(ids[0]), [])
        with self.assertRaises(KeyError):
            self.room.read_file(ids[0], 0)
        with patch.object(self.provider, 'send', return_value='下一轮。') as normal:
            self.room.send('现在改用文字。', targets=[self.member])
        self.assertIn(self.heard, str(normal.call_args.args[0]))

    def test_global_voice_applies_after_switching_to_another_member(self):
        engine = self.enabled()
        self.app.switch_to(self.work.space_id)
        self.assertEqual(self.action('config', room=self.work)['selection'], 'female_1')
        other = rooms.TwoRoomsTests.add_companion(self, self.app, 'other-fish', '另一位')
        self.app.switch_to(other)
        with patch.object(self.provider, 'send', return_value='同一个声音。<语音/>'):
            answer = self.app.view.send('请念一句', targets=['other-fish'])['other-fish']
        engine.speak.assert_called_once()
        self.assertEqual(engine.speak.call_args.args[0], v.DefaultSpeaker('female_1').reference())
        self.assertEqual(web_files.response(self.app.view, answer['id'], 0, {})[0], self.audio)
        self.assertEqual(self.action('config', room=self.app.view)['selection'], 'female_1')

    def test_settings_saved_with_the_retired_voices_keep_their_gender(self):
        self.enabled()
        for retired, current in (('female', 'female_1'), ('male', 'male_1')):
            with self.subTest(retired=retired):
                with self.room.pulse.lock:
                    self.room.pulse.state['voice'] = {'enabled': True, 'selection': retired}
                config = self.action('config')
                self.assertEqual(config['selection'], current)
                self.assertEqual(list(config['voices']), list(v.DEFAULT_VOICES))
                self.assertEqual(v.speaker(self.room, self.member).selection, current)
        with self.assertRaisesRegex(v.VoiceError, '可用的音色'):
            self.action('set', enabled=True, selection='female')

    def test_saved_voices_stay_readable_after_rolling_back(self):
        # 0.1.272 and earlier only accept female/male/clone and fail text replies on anything else.
        self.enabled()
        self.action('set', enabled=True, selection='male_3')
        self.assertEqual(self.room.pulse.state['voice'], {'enabled': True, 'selection': 'male', 'voice': 'male_3'})
        self.assertEqual(self.action('config')['selection'], 'male_3')
        with self.room.pulse.lock:  # what the older version writes when it saves again
            self.room.pulse.state['voice'] = {'enabled': True, 'selection': 'female'}
        self.assertEqual(self.action('config')['selection'], 'female_1')
        v.choose_voice(self.room.net, 'female_3')
        self.assertEqual(json.loads(self.room.net._meta(v.CLONE_SETTINGS)),
                         {'enabled': True, 'selection': 'female', 'voice': 'female_3'})
        self.assertEqual(v.settings(self.room), {'enabled': True, 'selection': 'female_3'})
        self.room.net._set_meta(v.CLONE_SETTINGS, json.dumps({'enabled': True, 'selection': 'clone', 'voice': 'female_3'}))
        self.assertEqual(v.settings(self.room)['selection'], 'clone')

    def test_tuning_preview_save_reset_and_apply_to_both_kinds_of_voice(self):
        engine = self.enabled()
        adjusted = wav(frames=500)
        changes = {'pitch': 2, 'speed': 85, 'brightness': -2}
        with (patch.object(attachments, 'find_ffmpeg', return_value='ffmpeg') as ffmpeg,
              patch.object(v, 'tune_audio', return_value=adjusted) as tune,
              patch.object(self.provider, 'send', return_value='慢慢说。<语音/>')):
            first = self.action('config')
            self.assertEqual(first['tuning'], v.DEFAULT_TUNING)
            self.assertTrue(first['tuning_available'])
            # The bundled sample can be heard before the local engine is installed.
            with patch.object(v, 'clone_runtime', return_value=None):
                preview = self.action('tuning_preview', selection='male_3', tuning=changes)
            self.assertEqual(base64.b64decode(preview['audio']), adjusted)
            self.assertEqual(self.action('config')['tuning'], v.DEFAULT_TUNING)
            tune.assert_called_once()
            self.assertEqual(tune.call_args.args[:2], (v.DefaultSpeaker('male_3').preview(v.language()), changes))
            engine.speak.assert_not_called()
            with self.assertRaisesRegex(v.VoiceError, '超出范围'):
                self.action('tuning_set', tuning=dict(changes, speed=True))
            self.action('tuning_set', tuning=changes)
            for selection in ('female_1', 'clone'):
                with self.subTest(selection=selection):
                    if selection == 'clone':
                        v.store_clone(self.room.net, {'clip': 'test', 'caption': 'test'})
                    with (patch.object(v, 'clone_runtime', return_value='installed'),
                          patch.object(v, 'synthesize_clone', return_value=self.audio)):
                        self.action('set', enabled=True, selection=selection)
                        result = self.room.send('念一句', targets=[self.member])[self.member]
                    self.assertEqual(v.read(self.room, result['id'], 'wav'), adjusted)
                    self.assertEqual(tune.call_args.args[:2], (self.audio, changes))
            first_id = self.room.space_id
            self.app.switch_to(self.work.space_id)
            with self.assertRaisesRegex(v.VoiceError, '当前陪伴'):
                self.action('tuning_set', tuning=v.DEFAULT_TUNING)
            second = rooms.TwoRoomsTests.add_companion(self, self.app, 'another-fish', '另一位')
            self.app.switch_to(second)
            self.assertEqual(self.action('config', room=self.app.view)['tuning'], v.DEFAULT_TUNING)
            self.app.switch_to(first_id)
            self.assertEqual(self.action('config')['tuning'], changes)
            self.action('set', enabled=True, selection='female_1')
            self.action('tuning_set', tuning=v.DEFAULT_TUNING)
            tune.reset_mock()
            result = self.room.send('念一句', targets=[self.member])[self.member]
            tune.assert_not_called()
            self.assertEqual(v.read(self.room, result['id'], 'wav'), self.audio)
            self.action('tuning_set', tuning=changes)
            ffmpeg.return_value = None
            self.assertFalse(self.action('config')['tuning_available'])
            with self.assertRaisesRegex(v.VoiceError, '缺少 FFmpeg'):
                self.action('tuning_preview', selection='female_1', tuning=changes)
            result = self.room.send('念一句', targets=[self.member])[self.member]
            self.assertEqual(v.read(self.room, result['id'], 'wav'), self.audio)
            tune.assert_not_called()
            engine.speak.assert_called()

    def test_disabled_and_uninstalled_voice_fall_back_once(self):
        engine = self.enabled()
        for enabled, runtime in ((False, 'installed'), (True, None)):
            with self.subTest(enabled=enabled), patch.object(v, 'clone_runtime', return_value=runtime):
                config = self.action('set', enabled=enabled, selection='male_2')
                self.assertEqual(config['voices']['male_2'], bool(runtime))
                with patch.object(self.provider, 'send', return_value=self.words + '<语音/>') as send:
                    self.assertEqual(self.wait(self.submit())['state'], 'done')
                self.assertNotIn('想把本轮整条', str(send.call_args.args[0]))
                last = self.room.history_page()[0]
                self.assertEqual(last['text'], self.words)
                self.assertFalse(web_files.describe(self.room, last['id'], 't'))
        engine.speak.assert_not_called()
        self.assertEqual(len(self.room.history_page()), 4)

    def test_backup_and_exports_keep_audio_playable(self):
        self.enabled()
        with patch.object(self.provider, 'send', return_value=self.words):
            self.assertEqual(self.wait(self.submit())['state'], 'done')
        reply = self.room.history_page()[0]['id']
        path = v.media_paths(self.room, reply, ('wav',))['wav']
        saved = path.read_bytes()
        self.assertNotEqual(saved, self.audio)
        net = self.room.net
        backup_id = backup.make(self.root, 'upgrade', {net.folder: net})
        self.assertEqual((backup.folder(self.root) / backup_id / path.relative_to(self.root)).read_bytes(), saved)
        self.work.close()
        path.unlink()
        backup.restore(self.root, backup_id)
        reopened = MemoryNet(net.folder)
        try:
            with patch.object(self.room, 'net', reopened):
                self.assertEqual(web_files.response(self.room, reply, 0, {})[0], self.audio)
            for whole in (False, True):
                bundle = self.root / ('all.mnx' if whole else 'single.mnx')
                target = self.root / ('all-copy' if whole else 'single-copy')
                if whole:
                    portable.export_all(self.room.spaces, reopened, bundle, 'test-passphrase')
                    portable.install_all(bundle, 'test-passphrase', target, data_protector())
                    target = target / self.room.space()['folder']
                else:
                    portable.export(reopened, bundle, 'test-passphrase')
                    portable.install(bundle, 'test-passphrase', target, data_protector())
                restored = MemoryNet(target)
                try:
                    with patch.object(self.room, 'net', restored):
                        clip = v.media_paths(self.room, reply, ('wav',))['wav']
                        self.assertNotEqual(clip.read_bytes(), self.audio)
                        self.assertEqual(web_files.response(self.room, reply, 0, {})[0], self.audio)
                finally:
                    restored.db.close()
        finally:
            reopened.db.close()

    def test_typed_reply_requests_one_clip_and_missing_synthesis_yields_text(self):
        engine = self.enabled()
        provider = self.work.work_members['deepseek']
        with patch.object(provider, 'send', return_value='等等我。<语音/>') as send:
            first = self.room.send('念给我听', targets=[self.member])[self.member]
            self.assertIn('想把本轮整条', str(send.call_args.args[0]))
            self.assertEqual(first['text'], '等等我。')
            self.assertEqual(web_files.response(self.room, first['id'], 0, {})[0], self.audio)
            engine.speak.return_value = None
            second = self.room.send('再念一句', targets=[self.member])[self.member]
            self.assertEqual(second['text'], '等等我。')
            self.assertEqual(web_files.describe(self.room, second['id'], 't'), [])
        self.assertEqual(len(self.room.history_page()), 4)

    def test_explicit_typed_voice_request_recovers_a_missing_marker(self):
        engine = self.enabled()
        models = self.room.caretaker.models
        models.answers.extend([('用户的话：我想听你发语音', {'是': True}),
                               ('用户的话：我想听听你的想法', {'是': False})])
        with patch.object(self.provider, 'send', return_value=self.words) as provider:
            audio = self.room.send('我想听你发语音', targets=[self.member])[self.member]
            text = self.room.send('我想听听你的想法', targets=[self.member])[self.member]
        self.assertEqual(provider.call_count, 2)
        self.assertEqual(engine.speak.call_count, 1)
        self.assertEqual(web_files.response(self.room, audio['id'], 0, {})[:2], (self.audio, 'audio/wav'))
        self.assertEqual(self.room.net.care_original(audio['id'])['voice_reply'], {'source': 'explicit', 'state': 'sent'})
        self.assertNotIn('voice_reply', self.room.net.care_original(text['id']))

    def test_synthesis_failure_keeps_text_and_records_the_reason_below_the_reply(self):
        engine = self.enabled()
        engine.speak.side_effect = v.VoiceError('本地语音合成超时或已停止，请重试。')
        with patch.object(self.provider, 'send', return_value=self.words + '<语音/>'):
            answer = self.room.send('我想听你发语音', targets=[self.member])[self.member]
        oid = answer['id']
        self.assertEqual(answer['text'], self.words)
        self.assertEqual(web_files.describe(self.room, oid, 't'), [])
        self.assertEqual(self.room.net.care_original(oid)['voice_reply'], {
            'source': 'marker', 'state': 'failed', 'reason': str(engine.speak.side_effect)})
        [notice] = [n for n in self.room.notices() if n['kind'] == 'voice_reply_failed']
        self.assertEqual(notice['after'], oid)
        self.assertIn(str(engine.speak.side_effect), notice['text'])
        [reply] = [d for kind, d in self.events if kind == 'reply' and d['id'] == oid]
        self.assertEqual(reply['voice_failure'], notice['text'])
        self.assertEqual(self.app.messages()[-1]['voice_failure'], notice['text'])
        self.assertFalse(any(k == 'notice' and d.get('kind') == 'voice_reply_failed' for k, d in self.events))

    def test_synthesis_failure_waits_for_paced_reply_and_survives_next_bubble(self):
        engine = self.enabled()
        engine.speak.side_effect = v.VoiceError('本地语音合成超时。')
        room = self.room
        room.pulse.features('instant_reply', False)
        text = '我想一想。\n晚点再问你。'
        with (patch.object(self.provider, 'send', return_value=text + '<语音/>'),
              patch.object(rhythm, 'QUIET_SECONDS', 0),
              patch.object(rhythm, 'first_wait', return_value=60),
              patch.object(rhythm, 'gap', return_value=60)):
            oid = room.send('我想听你发语音', targets=[self.member])[self.member]['id']
            self.assertFalse(any(item['id'] == oid for item in self.app.messages()))
            self.assertFalse(any('voice_failure' in d for _, d in self.events))
            for count in (1, 2):
                room.life_delivery_tick(room.net.life_delivery_job()['due'])
                reply = [d for kind, d in self.events if kind == 'reply' and d['id'] == oid][-1]
                self.assertEqual(reply['bubbles'], text.splitlines()[:count])
                self.assertIn(str(engine.speak.side_effect), reply['voice_failure'])
                self.assertEqual(self.app.messages()[-1]['voice_failure'], reply['voice_failure'])

    def test_background_sticker_lookup_does_not_cancel_a_spoken_reply(self):
        engine = self.enabled()
        self.room.pulse.features('online_material', True)
        with (patch.object(self.provider, 'send', return_value=self.words + '<语音/><找表情>开心；猫猫鼓掌</找表情>') as send,
              patch.object(self.room, '_life_media_later') as later):
            result = self.room.send('等你发一段语音给我', targets=[self.member])[self.member]
        engine.speak.assert_called_once()
        self.assertEqual(v.read(self.room, result['id'], 'wav'), self.audio)
        self.assertEqual(result['text'], self.words)
        self.assertEqual(later.call_args.args[:2], (self.member, [('开心', '猫猫鼓掌')]))
        self.assertIn('用户明确想听你的声音时，请用语音回复', str(send.call_args.args[0]))

    def test_spoken_reply_keeps_relationship_feedback_and_finishes_previous_delivery(self):
        engine = self.enabled()
        room, member = self.room, self.member
        for mode in ('text', 'voice', 'file_error'):
            with self.subTest(mode=mode):
                data = rhythm.state(room.pulse, room.space_id, member)
                with room.pulse.lock:
                    data.clear()
                    data['score'] = 24
                reason = '相处记账回归' + mode
                previous = None

                def reply(*_args, **_kwargs):
                    nonlocal previous
                    pending = {'parts': ['前一条', '没显示的尾巴'], 'shown': 1, 'due': time.time() + 3600,
                               'user': 0, 'score': 24}
                    previous = room.net.record('ai', '前一条', member, life_delivery=pending)
                    room._mirror_delivery(room.net, room.space_id)
                    marker = '<语音/>' if mode != 'text' else ''
                    return '哼。' + marker + '<相处感受>{"变化":"闹别扭","原因":"' + reason + '"}</相处感受>'

                engine.speak.reset_mock()
                previous_count = len(room.history_page())
                with patch.object(self.provider, 'send', side_effect=reply):
                    if mode == 'file_error':
                        with patch.object(v, 'media_folder', side_effect=OSError('test write failure')):
                            result = room.send('听听你的想法', targets=[member])[member]
                    else:
                        result = room.send('听听你的想法', targets=[member])[member]
                self.assertEqual(data['score'], 24)
                self.assertEqual(data.get('sulk', {}).get('reason'), reason)
                self.assertEqual(len(chapters.search_notes(room.net, member, reason)), 1)
                self.assertEqual(room.net.care_original(previous)['life_delivery_state'], 'interrupted')
                self.assertNotIn('unseen_tail', data)
                self.assertNotIn('waiting_reply', room.pulse.chat(room.space_id))
                self.assertEqual(len(room.history_page()), previous_count + 3)
                self.assertEqual(result['text'], '哼。')
                self.assertEqual(engine.speak.call_count, int(mode != 'text'))
                self.assertEqual(v.read(room, result['id'], 'wav'), self.audio if mode == 'voice' else None)

    def test_spoken_reply_is_playable_only_after_pending_delivery(self):
        self.enabled()
        room = self.room
        room.pulse.features('instant_reply', False)
        text = '我想一想。\n晚点再问你。'
        with (patch.object(self.provider, 'send', return_value=text + '<语音/>'),
              patch.object(rhythm, 'QUIET_SECONDS', 0),
              patch.object(rhythm, 'first_wait', return_value=60)):
            oid = room.send('想跟你聊一下', targets=[self.member])[self.member]['id']
        job = room.net.life_delivery_job()
        self.assertIsNotNone(job)
        self.assertEqual(job['original'], oid)
        self.assertIsNone(room.net.care_original(oid))
        self.assertIsNone(v.read(room, oid, 'wav'))
        with room.life_lock:
            room._end_life_delivery(room.net, room.space_id, job['due'])
        self.assertEqual(room.net.care_original_text(oid), text)
        self.assertEqual(v.read(room, oid, 'wav'), self.audio)

    def test_overlong_voice_and_typed_replies_keep_full_text_once(self):
        reply = '甲' * 650 + '这是结尾四八二七。'
        child = self.enabled().speak
        provider = self.work.work_members['deepseek']
        with patch.object(provider, 'send', return_value=reply + '<语音/>'):
            self.assertEqual(self.wait(self.submit())['state'], 'done')
            first = self.room.history_page()[0]
            second = self.room.send('念给我听', targets=[self.member])[self.member]
        child.assert_not_called()
        self.assertEqual(first['text'], reply)
        self.assertEqual(web_files.describe(self.room, first['id'], 't'), [])
        self.assertEqual(second['text'], reply)
        self.assertEqual(web_files.describe(self.room, second['id'], 't'), [])
        self.assertEqual(len(self.room.history_page()), 4)

    def test_cancelled_asr_results_and_errors_are_not_submitted(self):
        engine = self.enabled()
        entered, release = threading.Event(), threading.Event()
        def late(_raw, _cancelled):
            entered.set()
            release.wait(8)
            return self.heard
        engine.hear.side_effect = late
        with patch.object(self.provider, 'send') as answer:
            first = self.submit()
            self.assertTrue(entered.wait(5))
            self.action('cancel', id=first)
            release.set()
            self.assertEqual(self.wait(first)['state'], 'cancelled')
            engine.hear.side_effect = v.VoiceError('没有识别到内容，请重新录制。')
            second = self.submit()
            self.assertIn('没有识别到', self.wait(second)['error'])
        answer.assert_not_called()
        self.assertEqual(self.room.history_page(), [])

    def test_switch_during_member_reply_keeps_audio_after_recording_is_sent(self):
        self.enabled()
        entered, release = threading.Event(), threading.Event()
        def late(*args, **kwargs):
            entered.set()
            release.wait(8)
            return self.words
        with patch.object(self.provider, 'send', side_effect=late):
            ident = self.submit()
            try:
                self.assertTrue(entered.wait(5))
                self.app.switch_to(self.work.space_id)
            finally:
                release.set()
            self.assertEqual(self.wait(ident)['state'], 'done')
        rows = self.room.history_page()
        self.assertEqual([r['text'] for r in rows], [self.words, self.heard])
        self.assertEqual(web_files.response(self.room, rows[0]['id'], 0, {})[0], self.audio)
        self.assertEqual(self.work.history_page(), [])

    def test_switch_during_transcription_still_cancels_an_unsent_recording(self):
        engine = self.enabled()
        entered, release = threading.Event(), threading.Event()

        def hear(_raw, cancelled):
            entered.set()
            release.wait(8)
            return self.heard

        engine.hear.side_effect = hear
        with patch.object(self.provider, 'send') as send:
            ident = self.submit()
            try:
                self.assertTrue(entered.wait(5))
                self.app.switch_to(self.work.space_id)
            finally:
                release.set()
            self.assertEqual(self.wait(ident)['state'], 'cancelled')
        send.assert_not_called()
        self.assertEqual(self.room.history_page(), [])

    def test_typed_voice_reply_keeps_synthesizing_when_switching_spaces(self):
        engine = self.enabled()
        room, first = self.room, self.room.space_id
        other = rooms.TwoRoomsTests.add_companion(self, self.app, 'voice-switch-other', '另一位')
        self.app.switch_to(first)
        entered, release = threading.Event(), threading.Event()

        def synth(_reference, _text, _language, cancelled, _seconds):
            entered.set()
            release.wait(8)
            if cancelled():
                raise v.VoiceCancelled('语音已取消。')
            return self.audio

        engine.speak.side_effect = synth
        with (patch.object(self.provider, 'send', return_value=self.words + '<语音/>'),
              ThreadPoolExecutor(max_workers=1) as pool):
            sent = pool.submit(room.send, '语音', targets=[self.member])
            try:
                self.assertTrue(entered.wait(5))
                self.app.switch_to(other)
                self.assertIsNot(self.app.view, room)
                self.assertEqual(self.app.view.history_page(), [])
                self.app.switch_to(self.work.space_id)
            finally:
                release.set()
            answer = sent.result(timeout=10)[self.member]
        self.assertEqual(self.work.history_page(), [])
        self.assertEqual(room.pulse.unread(first), 1)
        self.app.switch_to(first)
        self.assertEqual(self.app.messages()[-1]['id'], answer['id'])
        self.assertEqual(web_files.response(room, answer['id'], 0, {})[:2], (self.audio, 'audio/wav'))
        self.assertFalse(any(n['kind'] == 'voice_reply_failed' for n in room.notices()))

    def test_explicit_stop_still_cancels_synthesis(self):
        engine = self.enabled()
        entered, release, saw_stop = threading.Event(), threading.Event(), threading.Event()

        def synth(_reference, _text, _language, cancelled, _seconds):
            entered.set()
            release.wait(8)
            if cancelled():
                saw_stop.set()
                raise v.VoiceCancelled('语音已取消。')
            return self.audio

        engine.speak.side_effect = synth
        with (patch.object(self.provider, 'send', return_value=self.words + '<语音/>'),
              ThreadPoolExecutor(max_workers=1) as pool):
            sent = pool.submit(self.room.send, '语音', targets=[self.member])
            try:
                self.assertTrue(entered.wait(5))
                self.app.window_action('stop', {'space': self.room.space_id, 'member': self.member})
            finally:
                release.set()
            self.assertTrue(sent.result(timeout=10)[self.member]['stopped'])
        self.assertTrue(saw_stop.is_set())
        self.assertEqual([row['text'] for row in self.room.history_page()], ['语音'])
        self.assertEqual(list(v.media_files(self.room.net.folder)), [])

    def test_voice_http_supports_seeking(self):
        self.enabled()
        with patch.object(self.provider, 'send', return_value=self.words):
            self.assertEqual(self.wait(self.submit())['state'], 'done')
        reply = self.room.history_page()[0]['id']
        with patch('memorynet.web.data_dir', return_value=self.root):
            self.app.serve()
        self.addCleanup(self.app.server.server_close)
        self.addCleanup(self.app.server.shutdown)
        connection = http.client.HTTPConnection('127.0.0.1', self.app.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        url = web_files.describe(self.room, reply, self.app.token)[0]['url']
        for requested, code, content_range, body in [
            ('', 200, None, self.audio),
            ('bytes=0-', 206, f'bytes 0-{len(self.audio) - 1}/{len(self.audio)}', self.audio),
            ('bytes=44-63', 206, f'bytes 44-63/{len(self.audio)}', self.audio[44:64]),
            ('bytes=99999-', 416, f'bytes */{len(self.audio)}', b''),
        ]:
            with self.subTest(requested=requested):
                connection.request('GET', url, headers={'Range': requested} if requested else {})
                response = connection.getresponse()
                self.assertEqual(response.status, code)
                self.assertEqual(response.getheader('Content-Range'), content_range)
                self.assertEqual(response.read(), body)

    def test_room_role_and_file_boundary(self):
        self.enabled()
        with self.assertRaisesRegex(v.VoiceError, '陪伴单聊'):
            self.action('begin', room=self.work)
        with patch.object(self.provider, 'send', return_value=self.words):
            self.assertEqual(self.wait(self.submit())['state'], 'done')
        reply = self.room.history_page()[0]['id']
        with patch.object(v, 'role', return_value='another-companion'):
            self.assertIsNone(v.read(self.room, reply, 'wav'))
        self.assertIsNone(v.read(self.work, reply, 'wav'))
        fake_file = self.room.net.folder / 'voice-media' / f'{reply}-{"0" * 32}.wav'
        fake_file.write_bytes(self.audio)
        path = v.media_paths(self.room, reply, ('wav',)).get('wav')
        self.assertIsNotNone(path)
        self.assertNotEqual(path, fake_file)
        self.assertIsNone(v.read(self.room, reply, '../wanted'))
        with patch.object(v, 'media_folder', side_effect=v.VoiceError('语音目录指向了别处。')):
            with self.assertRaisesRegex(v.VoiceError, '指向'):
                web_files.response(self.room, reply, 0, {})
