"""Window actions for user-initiated companion voice messages."""
import base64
import binascii
import io
import json
from pathlib import Path
import secrets
import sqlite3
import threading
import time
import wave

from . import attachments, chat_media, imported_transcript, life_voice as voice
from .paths import ORDINARY


CLONE_RATE = 24000
CLONE_PAUSE = bytes(CLONE_RATE * 2 // 5)
CLONE_UPLOAD_BYTES = 24 * 1024 * 1024
FORMATS = {'.wav': 'wav', '.mp3': 'mp3', '.mp4': 'mov', '.m4a': 'mov', '.aac': 'aac',
           '.ogg': 'ogg', '.webm': 'matroska'}


class Recording:
    def __init__(self, app, room, member):
        self.app, self.room, self.net, self.member = app, room, room.net, member
        self.token = secrets.token_hex(16)
        self.lock = threading.RLock()
        self.stopped = threading.Event()
        self.created = time.monotonic()
        self.state, self.problem = 'recording', ''
        self.raw, self.words = None, ''

    def cancelled(self):
        return (self.stopped.is_set() or self.room.closed or self.room.net is not self.net
                or voice.role(self.room) != self.member
                or (self.state in ('recording', 'transcribing') and self.app.view is not self.room))

    def finish(self, state, error=''):
        with self.lock:
            self.state, self.problem = state, error
            self.raw, self.words = None, ''

    def submit(self, engine, raw):
        try:
            self.words = engine.hear(raw, self.cancelled)
            if self.cancelled():
                raise voice.VoiceCancelled('语音已取消。')
            self.raw = raw
            result = self.room.send(self.words, targets=[self.member], way=('single', [self.member]), _voice=self)
            if self.cancelled() or result.get(self.member, {}).get('stopped'):
                self.finish('cancelled')
            elif error := result.get(self.member, {}).get('error'):
                self.finish('error', error)
            else:
                self.finish('done')
        except voice.VoiceCancelled:
            self.finish('cancelled')
        except (ValueError, OSError, RuntimeError) as exc:
            message = str(exc) if isinstance(exc, voice.VoiceError) else '本次语音没能保存或回复，请重试。'
            self.finish('error', message)


def cancel_room(app, room):
    job = getattr(app, 'voice_recording', None)
    if job and job.room is room:
        with job.lock:
            if job.state in ('recording', 'transcribing'):
                job.stopped.set()


def _clone_sources(net, member):
    data = imported_transcript.items(net, silk_decoder=chat_media.installed_silk_decoder() is not None)
    if not member or data.get('member') != member:
        return []
    return [{'line': row['line'], 'index': ref['index'],
             'label': (row['text'] or row['sent_at'] or '语音消息')[:80]}
            for row in data['items'] if row['role'] == 'ta'
            for ref in row['media'] if ref['stored'] and ref['playable']]


def _clone_samples(net, line, index, cancelled):
    name, data = imported_transcript.media(net, line, index)
    suffix = Path(name).suffix.lower()
    if len(data) > voice.MAX_BYTES:
        raise voice.VoiceError('这条参考录音太大，请换一条。')
    if suffix == '.silk':
        if not (decoder := chat_media.installed_silk_decoder()):
            raise voice.VoiceError('本机还不能播放这条微信录音。')
        try:
            data = chat_media.silk_to_wav(data, decoder)
        except chat_media.MediaError as exc:
            raise voice.VoiceError('这条微信录音无法解码。') from exc
        suffix = '.wav'
    return _decode_reference(data, suffix, cancelled)


def _decode_reference(data, suffix, cancelled):
    if suffix == '.wav':
        try:
            pcm, rate, channels = voice.pcm(data)
        except voice.VoiceError:
            pass  # FFmpeg can also read WAV formats that the microphone does not produce.
        else:
            if rate == CLONE_RATE and channels == 1:
                return pcm
    if suffix not in FORMATS or not (ffmpeg := attachments.find_ffmpeg()):
        raise voice.VoiceError('本机缺少转换这条录音的组件，请换一条。')
    # MP4 may put its index at the end. Cache the bounded input so the demuxer can seek.
    source = ['-read_ahead_limit', '-1', '-i', 'cache:pipe:0'] if FORMATS[suffix] == 'mov' else ['-i', 'pipe:0']
    try:
        pcm = voice._child([ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-protocol_whitelist', 'pipe,cache',
                            '-f', FORMATS[suffix], *source, '-map', '0:a:0', '-t', '31', '-ac', '1',
                            '-ar', str(CLONE_RATE), '-f', 's16le', 'pipe:1'], data, cancelled, 12, '录音解码')
    except voice.VoiceCancelled:
        raise
    except voice.VoiceError as exc:
        raise voice.VoiceError('读不出这份文件里的声音，请换一份录音或视频。') from exc
    if not any(pcm):
        raise voice.VoiceError('这条参考录音没有声音，请换一条。')
    return pcm


def _prepare_clone(net, selected, cancelled, upload=None):
    segments = []
    size = 0
    parts = (_decode_reference(*upload, cancelled),) if upload else (
        _clone_samples(net, line, index, cancelled) for line, index in selected)
    for part in parts:
        if cancelled():
            raise voice.VoiceCancelled('语音已取消。')
        size += len(part)
        if size + len(CLONE_PAUSE) * len(segments) > CLONE_RATE * 2 * voice.MAX_SECONDS:
            raise voice.VoiceError('上传的录音超过 30 秒，请截取一段再试。' if upload
                                   else '选中的录音合计超过 30 秒，请少选几条。')
        segments.append(part)
    if size < CLONE_RATE * 2 * 3:
        raise voice.VoiceError('上传的录音不足 3 秒，请换一份。' if upload
                               else '选中的录音合计不足 3 秒，请再选几条。')
    output = io.BytesIO()
    with wave.open(output, 'wb') as audio:
        audio.setparams((1, 2, CLONE_RATE, 0, 'NONE', 'not compressed'))
        audio.writeframes(CLONE_PAUSE.join(segments))
    raw = output.getvalue()
    return {'clip': base64.b64encode(raw).decode('ascii'), 'caption': voice.Engines().hear(raw, cancelled)}


def _clone_upload(file):
    if not isinstance(file, dict) or not isinstance(file.get('name'), str):
        raise voice.VoiceError('请选择支持的音频或视频文件。')
    suffix = Path(file['name']).suffix.lower()
    if suffix not in FORMATS:
        raise voice.VoiceError('请选择支持的音频或视频文件。')
    encoded = file.get('data')
    if not isinstance(encoded, str) or not 0 < len(encoded) <= (CLONE_UPLOAD_BYTES + 2) // 3 * 4:
        raise voice.VoiceError('请选择 24 MiB 以内的音频或视频。')
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise voice.VoiceError('读不到这份音频文件，请重新选择。') from exc
    if not data or len(data) > CLONE_UPLOAD_BYTES:
        raise voice.VoiceError('请选择 24 MiB 以内的音频或视频。')
    if suffix != '.wav' and not attachments.find_ffmpeg():
        raise voice.VoiceError('本机缺少音频转换组件，请改用 PCM WAV。')
    return data, suffix


def _clone_action(app, room, member, action, body):
    def current():
        guide = (room.spaces.creation() if room.spaces else None) or {}
        prepared = guide.get('prepared') or {}
        return (member and room is app.view and not room.closed and not guide.get('deferred')
                and guide.get('kind') == 'life' and guide.get('page') == 'voice' and guide.get('target') == room.space_id
                and prepared.get('companion') == member == prepared.get('new_companion'))

    if not current():
        raise voice.VoiceError('请回到新建陪伴区的音色页面。')
    net = room.net
    job = getattr(app, 'voice_clone_job', None)
    own_job = job if job and job['net'] is net else {}
    if action == 'preview':
        if not own_job.get('preview'):
            raise voice.VoiceError('试听音频暂时无法播放，请重试。')
        return {'audio': own_job['preview']}
    if action == 'use':
        if not voice.has_clone(net):
            if own_job.get('state') != 'ready':
                raise voice.VoiceError('请先完成声音克隆。')
            voice.store_clone(net, own_job['value'])
            own_job.pop('value')
            own_job['state'] = 'done'
        return {'state': 'done'}
    if action == 'discard':
        if own_job.get('state') != 'running' and own_job:
            app.voice_clone_job = None
        return {'state': 'idle'}
    if action == 'sample':
        selection = body.get('selection')
        if selection not in voice.DEFAULT_VOICES:
            raise voice.VoiceError('所选音色暂时无法试听。')
        try:
            raw = voice.DefaultSpeaker(selection).preview(voice.language())
        except OSError as exc:
            raise voice.VoiceError('试听音频暂时无法播放，请重试。') from exc
        return {'audio': base64.b64encode(raw).decode('ascii')}
    if action == 'default':
        voice.choose_voice(net, body.get('selection'))
        return {'state': 'idle'}
    if action in ('options', 'status'):
        status = {'state': own_job['state'], 'error': own_job.get('error', '')} if own_job else {
            'state': 'done' if voice.has_clone(net) else 'idle'}
        if action == 'options':
            selection = voice.settings(room)['selection']
            status.update(installed=bool(voice.clone_runtime()), recognition=voice.Engines().asr_ready(),
                          sources=_clone_sources(net, member)[:80], max_upload_bytes=CLONE_UPLOAD_BYTES,
                          selection=selection if selection in voice.DEFAULT_VOICES else voice.DEFAULT_VOICES[0],
                          tuning=voice.tuning(net), tuning_available=bool(attachments.find_ffmpeg()))
        return status
    if action != 'start':
        raise voice.VoiceError('不支持的音色操作。')
    if voice.has_clone(net):
        return {'state': 'done'}
    if job and job['state'] == 'running':
        if job['net'] is net:
            return {'state': 'running'}
        raise voice.VoiceError('另一处正在克隆声音，请稍后重试。')
    if not voice.clone_runtime():
        raise voice.VoiceError('这台电脑还没有安装本地 Qwen3-TTS，暂时无法克隆声音。')
    if body.get('consent') is not True:
        raise voice.VoiceError('请勾选参考录音，并确认已获得使用同意。')
    upload = _clone_upload(body['file']) if 'file' in body else None
    selected = []
    if not upload:
        selected = body.get('sources')
        if (not isinstance(selected, list) or not 1 <= len(selected) <= 80
                or any(not isinstance(pair, list) or len(pair) != 2 or any(type(n) is not int for n in pair)
                       for pair in selected)):
            raise voice.VoiceError('请勾选参考录音，并确认已获得使用同意。')
        selected = sorted(set(map(tuple, selected)))
        if not set(selected) <= {(item['line'], item['index']) for item in _clone_sources(net, member)[:80]}:
            raise voice.VoiceError('请勾选列表中属于这位成员的录音。')
    language = voice.language()
    words = _sample_words(language)
    job = {'net': net, 'state': 'running'}
    app.voice_clone_job = job

    def cancelled():
        return room.net is not net or not current()

    def run():
        try:
            value = _prepare_clone(net, selected, cancelled, upload)
            raw = voice.synthesize_clone(value, words, language, cancelled, 100)
            with app.space_lock:
                if cancelled():
                    raise voice.VoiceCancelled('空间已切换，请返回后重试。')
                job.update(state='ready', value=value, preview=base64.b64encode(raw).decode('ascii'))
        except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
            job.update(state='error', error=str(exc) if isinstance(exc, voice.VoiceError) else '声音克隆没能完成，请重试。')

    try:
        room._space_thread(run, space=room.space_id, name='voice-clone')
    except (OSError, ValueError, RuntimeError):
        job.update(state='error', error='声音克隆无法启动，请重试。')
    return {'state': job['state'], 'error': job.get('error', '')}


def _sample_words(language):
    return voice.CLONE_SAMPLE if language == 'Chinese' else 'Good evening. I left a light on for you.'


def tuning_preview(app, space, body):
    # Resolve the speaker under the space lock, then release it before local synthesis.
    with app.request_space(space) as room:
        member, net = voice.role(room), room.net
        if not member or app.view is not room:
            raise voice.VoiceError('请在当前陪伴单聊调音。')
        values = voice.parse_tuning(body.get('tuning'))
        ffmpeg = attachments.find_ffmpeg()
        if not ffmpeg:
            raise voice.VoiceError('本机缺少 FFmpeg，暂时无法调音。')
        selection = body.get('selection')
        if not isinstance(selection, str) or selection not in (*voice.DEFAULT_VOICES, 'clone'):
            raise voice.VoiceError('请选择可用的音色，并指定是否启用语音回复。')
        # Bundled voices have recorded samples, so they can be heard before the local engine is installed.
        engine = voice.DefaultSpeaker(selection) if selection != 'clone' else voice.selected_speaker(net, selection)
        if not engine:
            raise voice.VoiceError('所选音色暂时无法试听。')

    def cancelled():
        return room.closed or room.net is not net or app.view is not room

    language = voice.language()
    try:
        if selection == 'clone':
            raw = engine.speak(_sample_words(language), cancelled, language=language)
        else:
            raw = engine.preview(language)
        if cancelled():
            raise voice.VoiceCancelled('空间已切换，请返回后重试。')
        if raw:
            audio = voice.tune_audio(raw, values, cancelled, ffmpeg)
            return {'audio': base64.b64encode(audio).decode('ascii')}
    except voice.VoiceCancelled:
        raise
    except (OSError, voice.VoiceError, sqlite3.Error) as exc:
        raise voice.VoiceError('试听音频暂时无法播放，请重试。') from exc
    raise voice.VoiceError('试听音频暂时无法播放，请重试。')


def act(app, room, action, body):
    member = voice.role(room)
    if action.startswith('voice_clone_'):
        return _clone_action(app, room, member, action.removeprefix('voice_clone_'), body)
    if action == 'voice_tuning_set':
        if not member or app.view is not room:
            raise voice.VoiceError('请在当前陪伴单聊调音。')
        if not attachments.find_ffmpeg():
            raise voice.VoiceError('本机缺少 FFmpeg，暂时无法调音。')
        values = voice.parse_tuning(body.get('tuning'))
        room.net._set_meta(voice.TUNING_META, json.dumps(values))
        return {'tuning': values}
    engine = voice.Engines()
    if action in ('voice_config', 'voice_set'):
        if action == 'voice_set':
            if type(body.get('enabled')) is not bool or not isinstance(body.get('selection'), str):
                raise voice.VoiceError('请选择可用的音色，并指定是否启用语音回复。')
            voice.settings(room, enabled=body['enabled'], selection=body['selection'])
        installed = bool(voice.clone_runtime())
        voices = dict.fromkeys(voice.DEFAULT_VOICES, installed)
        if member and voice.has_clone(room.net):
            voices['clone'] = installed
        return {'member': member, **voice.settings(room), 'sensevoice': engine.asr_ready(),
                'voices': voices, 'tts': installed, 'tts_setup': ORDINARY and not installed,
                'tuning': voice.tuning(room.net) if member else None,
                'tuning_available': bool(member and attachments.find_ffmpeg()),
                'max_seconds': voice.MAX_SECONDS, 'max_bytes': voice.MAX_BYTES}
    if not member:
        raise voice.VoiceError('语音仅在陪伴单聊可用。')
    job = getattr(app, 'voice_recording', None)
    if action == 'voice_begin':
        if app.view is not room:
            raise voice.VoiceError('空间已切换，请在当前陪伴单聊录音。')
        if not engine.asr_ready():
            raise voice.VoiceError('本机语音识别未安装，请查看语音设置。')
        if (job and job.room is room and job.state in ('recording', 'transcribing', 'replying') and not job.cancelled()
                and (job.state != 'recording' or time.monotonic() - job.created < 90)):
            raise voice.VoiceError('还有一条语音在处理。')
        app.voice_recording = Recording(app, room, member)
        return {'id': app.voice_recording.token}
    if not job or job.room is not room or job.member != member or job.token != body.get('id'):
        raise voice.VoiceError('这次录音已结束，请重新录制。')
    if action == 'voice_cancel':
        with job.lock:
            job.stopped.set()
        return {'ok': True}
    if action == 'voice_status':
        return {'state': 'cancelled' if job.cancelled() else job.state, 'error': job.problem}
    if action != 'voice_submit':
        raise voice.VoiceError('不支持的语音操作。')
    with job.lock:
        if job.cancelled() or job.state != 'recording' or time.monotonic() - job.created >= 90:
            raise voice.VoiceError('这次录音已结束，请重新录制。')
        encoded = body.get('audio')
        if not isinstance(encoded, str) or len(encoded) > (voice.MAX_BYTES + 2) // 3 * 4:
            raise voice.VoiceError('语音文件太大或格式有误。')
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise voice.VoiceError('语音格式有误。') from exc
        voice.pcm(raw)
        job.state = 'transcribing'
        try:
            room._space_thread(job.submit, engine, raw, space=room.space_id, name='local-voice')
        except (OSError, RuntimeError, ValueError):
            job.finish('error', '语音线程无法启动，请重试。')
            raise
    return {'ok': True}
