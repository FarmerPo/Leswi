"""Local voice adapters and the voice attachments of one companion conversation."""
import atexit
import base64
import io
import json
import locale
import os
from pathlib import Path
import queue
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import wave

from . import process_tree
from .notes import take_question_card
from .paths import ORDINARY, data_dir, data_root
from .protect import data_protector, default_protector
from .secret_scrub import scrub

MAX_SECONDS = 30
MAX_BYTES = 6 * 1024 * 1024
MAX_TTS_CHARS = 600
MAX_TTS_SECONDS = 90
TTS_TIMEOUT = 120
_MARK = re.compile(r'<\s*/?\s*语音\s*/?\s*>')
_TOKEN = re.compile('[0-9a-f]{32}')
_MEDIA_NAME = re.compile(r'[1-9][0-9]*-[0-9a-f]{32}\.(?:wav|txt)')
# Ten bundled reference voices made with Qwen3-TTS VoiceDesign (Apache-2.0); replies speak through the local clone engine.
DEFAULT_VOICES = (*(f'female_{n}' for n in range(1, 8)), *(f'male_{n}' for n in range(1, 4)))
VOICE_FOLDER = Path(__file__).with_name('voices')
_RETIRED_VOICES = {'female': 'female_1', 'male': 'male_1'}
_SPEECH = threading.BoundedSemaphore(1)
CLONE_META = 'companion_voice_clone'
CLONE_SETTINGS = 'companion_voice_settings'
TUNING_META = 'companion_voice_tuning'
DEFAULT_TUNING = {'pitch': 0, 'speed': 100, 'brightness': 0}
TUNING_BOUNDS = {'pitch': (-3, 3), 'speed': (85, 115), 'brightness': (-3, 3)}
CLONE_SAMPLE = '晚上好，我给你留了一盏灯。'
_CLONE_LOCK = threading.Lock()
_clone_worker = None

ASR_CODE = """
import pathlib, struct, sys
base = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(base / 'lib'))
import sherpa_onnx
r = sherpa_onnx.OfflineRecognizer.from_sense_voice(
    model=sys.argv[2], tokens=sys.argv[3], use_itn=True, num_threads=4, language='auto')
source = r.create_stream()
source.accept_waveform(16000, [x[0] / 32768 for x in struct.iter_unpack('<h', sys.stdin.buffer.read())])
r.decode_stream(source)
sys.stdout.buffer.write(source.result.text.encode('utf-8'))
"""


class VoiceError(ValueError):
    pass


class VoiceCancelled(VoiceError):
    pass


def pcm(raw, *, limit=MAX_SECONDS):
    if len(raw) > MAX_BYTES:
        raise VoiceError('语音文件太大，最多 6 MiB。')
    try:
        with wave.open(io.BytesIO(raw)) as audio:
            rate, channels, frames = audio.getframerate(), audio.getnchannels(), audio.getnframes()
            if (audio.getsampwidth() != 2 or channels not in (1, 2)
                    or not 8000 <= rate <= 48000):
                raise VoiceError('请选择 8–48 kHz、单声道或双声道的 PCM 16 位 WAV。')
            if frames > rate * limit:
                raise VoiceError(f'语音太长，最多 {limit} 秒。')
            data = audio.readframes(frames)
            if len(data) != frames * channels * 2:
                raise VoiceError('这段 WAV 不完整，请重新录制。')
            if not frames or not any(data):
                raise VoiceError('没有录到声音，请重新录制。')
    except (wave.Error, EOFError, OverflowError) as exc:
        raise VoiceError('音频格式不支持，请使用 PCM 16 位 WAV。') from exc
    return data, rate, channels


def asr_pcm(raw):
    data, rate, channels = pcm(raw)
    if rate == 16000 and channels == 1:
        return data
    import struct
    frames = list(struct.iter_unpack('<h' if channels == 1 else '<hh', data))
    # Averaging the original samples avoids aliasing on downsampling microphone recordings.
    output = bytearray()
    for i in range(len(frames) * 16000 // rate):
        first = i * rate // 16000
        last = max(first + 1, (i + 1) * rate // 16000)
        output.extend(struct.pack('<h', int(sum(sum(f) for f in frames[first:last]) / ((last - first) * channels))))
    return bytes(output)


def _child(command, source, cancelled, seconds, name, *, cwd=None, env=None):
    if cancelled():
        raise VoiceCancelled('语音已取消。')
    flags = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
    try:
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                cwd=cwd, env=env, **flags)
    except OSError as exc:
        raise VoiceError(f'{name}无法启动，请检查本地组件。') from exc
    until = time.monotonic() + seconds
    try:
        while not cancelled():
            remaining = until - time.monotonic()
            if remaining <= 0:
                raise VoiceError(f'{name}超时，请稍后重试。')
            try:
                out, _ = proc.communicate(source, timeout=min(.2, remaining))
            except subprocess.TimeoutExpired:
                source = None
                continue
            if cancelled():
                break
            if proc.returncode:
                raise VoiceError(f'{name}失败，请检查本地引擎和模型。')
            return out
        raise VoiceCancelled('语音已取消。')
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()


class Engines:
    def __init__(self):
        local = Path(os.environ.get('LOCALAPPDATA', ''))
        self.base = local / 'AIWorkbench' / 'voice-test'
        models = self.base / 'models' / 'sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17'
        self.asr_model, self.tokens = models / 'model.int8.onnx', models / 'tokens.txt'
        # Sherpa's existing native extension targets Python 3.15. It runs outside the main program.
        self.python = local / 'Python' / 'pythoncore-3.15-64' / 'python.exe'

    def asr_ready(self):
        return (all(p.is_file() for p in (self.python, self.asr_model, self.tokens))
                and (self.base / 'lib' / 'sherpa_onnx').is_dir())

    def hear(self, raw, cancelled):
        if not self.asr_ready():
            raise VoiceError('还未找到本地 SenseVoice 语音识别组件。')
        samples = asr_pcm(raw)
        if not samples:
            raise VoiceError('没有录到足够的声音，请重新录制。')
        if not _SPEECH.acquire(blocking=False):
            raise VoiceError('本地语音正在处理，请稍后重试。')
        try:
            result = _child([str(self.python), '-I', '-B', '-c', ASR_CODE, str(self.base),
                             str(self.asr_model), str(self.tokens)], samples, cancelled, 45, '语音识别')
            text = result.decode('utf-8', errors='replace').strip()
            if not text or text == '\ufffd':
                raise VoiceError('没有识别到内容，请重新录制。')
            return scrub(text[:4000])
        finally:
            _SPEECH.release()


def clone_runtime():
    if ORDINARY:
        base = data_root() / 'components' / 'qwen-tts-v1'
        try:
            files = (base / 'ready.txt').read_text(encoding='ascii').splitlines()
            if files and all((base / name).is_file() for name in files):
                return base / 'python' / 'python.exe', base / 'engine'
        except (OSError, UnicodeError):
            pass
        return None
    base = Path(os.environ.get('LOCALAPPDATA', '')) / 'AIWorkbench' / 'voice-test' / 'qwen-gguf'
    python = base / 'venv' / 'Scripts' / 'python.exe'
    source = base / 'dl' / 'repo' / 'Qwen3-TTS-GGUF-main'
    if python.is_file() and (source / 'qwen3_tts_gguf' / 'inference').is_dir() and (source / 'model-base-small').is_dir():
        return python, source
    return None


@atexit.register
def close_clone_worker():
    global _clone_worker
    if _clone_worker is not None:
        process, _, folder = _clone_worker
        _clone_worker = None
        try:
            process_tree.kill_tree(process, wait=5)
            process.stdin.close()
        finally:
            folder.cleanup()


def synthesize_clone(value, text, language, cancelled, seconds):
    global _clone_worker
    installed = clone_runtime()
    if installed is None:
        raise VoiceError('这台电脑还没有安装本地 Qwen3-TTS，暂时无法克隆声音。')
    if not _CLONE_LOCK.acquire(blocking=False):
        raise VoiceError('本地语音正在合成，请稍后重试。')
    try:
        if cancelled():
            raise VoiceCancelled('语音已取消。')
        if _clone_worker is None or _clone_worker[0].poll() is not None:
            close_clone_worker()
            python, source = installed
            folder = tempfile.TemporaryDirectory(prefix='leswi-clone-')
            try:
                process = process_tree.spawn(
                    [str(python), '-I', '-B', '-X', 'utf8', '-u', str(Path(__file__).with_name('qwen_voice_worker.py')),
                     str(source)], cwd=folder.name, env=dict(os.environ, HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1'),
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, encoding='utf-8', creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            except OSError:
                folder.cleanup()
                raise
            messages = queue.Queue()

            def receive():
                with process.stdout:
                    for line in process.stdout:
                        messages.put(line)
                messages.put(None)

            _clone_worker = process, messages, folder
            threading.Thread(target=receive, daemon=True).start()
        process, messages, _ = _clone_worker
        payload = json.dumps(dict(value, text=text, language=language)) + '\n'

        def send():
            try:
                process.stdin.write(payload)
                process.stdin.flush()
            except (OSError, ValueError):
                messages.put(None)

        threading.Thread(target=send, daemon=True).start()
        deadline = time.monotonic() + seconds
        while not cancelled() and time.monotonic() < deadline:
            try:
                line = messages.get(timeout=.15)
            except queue.Empty:
                continue
            if line is None:
                break
            result = json.loads(line)
            if result.get('error'):
                raise VoiceError('本地 Qwen3-TTS 没能合成语音，请换一组清晰录音或重试。')
            raw = base64.b64decode(result['audio'], validate=True)
            pcm(raw, limit=MAX_TTS_SECONDS)
            return raw
        if cancelled():
            raise VoiceCancelled('语音已取消。')
        raise VoiceError('本地语音合成超时或已停止，请重试。')
    except VoiceError:
        close_clone_worker()
        raise
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        close_clone_worker()
        raise VoiceError('本地 Qwen3-TTS 没能合成语音，请检查本地组件后重试。') from exc
    finally:
        _CLONE_LOCK.release()


def has_clone(net):
    with net.lock:
        return net.db.execute('SELECT 1 FROM meta WHERE key=?', (CLONE_META,)).fetchone() is not None


def store_clone(net, value):
    net._set_meta(CLONE_META, default_protector().seal(json.dumps(value, ensure_ascii=False).encode('utf-8')))


class CloneSpeaker:
    selection = 'clone'

    def __init__(self, net):
        self.net = net

    def reference(self):
        return json.loads(self.net.protector.open(self.net._meta(CLONE_META)))

    def speak(self, text, cancelled, *, language='Chinese'):
        text = speech_text(text)
        if not text or len(text) > MAX_TTS_CHARS:
            return None
        try:
            value = self.reference()
        except (OSError, ValueError, TypeError):
            return None
        return synthesize_clone(value, text, language, cancelled, TTS_TIMEOUT)


class DefaultSpeaker(CloneSpeaker):
    def __init__(self, selection):
        self.selection = selection

    def reference(self):
        return {'clip': base64.b64encode((VOICE_FOLDER / f'{self.selection}.wav').read_bytes()).decode('ascii'),
                'caption': (VOICE_FOLDER / f'{self.selection}.txt').read_text(encoding='utf-8').strip()}

    def preview(self, language):
        """The bundled sample reads the same words as the clone preview in the interface language."""
        return (VOICE_FOLDER / f'preview_{self.selection}_{language}.wav').read_bytes()


def speech_text(text):
    text = visible_text(text)
    text = re.sub(r'!\[[^\]]*\]\([^)]*\)', '', text)
    text = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', text)
    text = re.sub(r'https?://[^\s，。！？；、）]+', '', text)
    text = re.sub(r'[\x00-\x1f*_#~\x60]', ' ', text)
    return ' '.join(text.split())


def visible_text(text):
    text = re.sub(r'<([^<>/\s]+)(?:\s[^<>]*)?>.*?</\1\s*>', '', text, flags=re.S)
    return re.sub(r'<[^<>]*>|&lt;[^&]*?&gt;', '', text).strip()


def split_mark(text):
    return bool(_MARK.search(text)), _MARK.sub('', text).strip()


def role(chat):
    if chat.in_life():
        space = chat.space()
        members = space.get('members', ())
        if space.get('life') == 'single' and len(members) == 1 and members[0] in chat.companions:
            return members[0]
    return None


def _stored(enabled, selection):
    """Older versions only know female/male/clone, so they keep reading 'selection' after a rollback."""
    data = {'enabled': enabled, 'selection': selection.split('_')[0]}
    if selection in DEFAULT_VOICES:
        data['voice'] = selection
    return data


def choose_voice(net, selection):
    """A voice picked while creating the companion belongs to that companion only."""
    if selection not in DEFAULT_VOICES:
        raise VoiceError('请选择可用的音色，并指定是否启用语音回复。')
    net._set_meta(CLONE_SETTINGS, json.dumps(_stored(True, selection)))


def settings(chat, *, enabled=None, selection=None):
    cloned = bool(role(chat) and has_clone(chat.net))
    if enabled is not None and (type(enabled) is not bool or not isinstance(selection, str)
                                or (selection not in DEFAULT_VOICES and not (cloned and selection == 'clone'))):
        raise VoiceError('请选择可用的音色，并指定是否启用语音回复。')
    if cloned or (role(chat) and chat.net._meta(CLONE_SETTINGS)):
        if enabled is not None:
            chat.net._set_meta(CLONE_SETTINGS, json.dumps(_stored(enabled, selection)))
        stored = chat.net._meta(CLONE_SETTINGS)
        data = json.loads(stored) if stored else {'enabled': True, 'selection': 'clone'}
    else:
        with chat.pulse.lock:
            data = {'enabled': False, 'selection': DEFAULT_VOICES[0]}
            data.update(chat.pulse.state.get('voice', {}))
            if enabled is not None:
                data = _stored(enabled, selection)
                chat.pulse.state['voice'] = data
                chat.pulse._save()
            data = data.copy()
    # An older version saving over these settings drops 'voice'; its female/male keep their gender with voice 1.
    voice = data.pop('voice', None)
    data['selection'] = voice if voice in DEFAULT_VOICES and data['selection'] != 'clone' else \
        _RETIRED_VOICES.get(data['selection'], data['selection'])
    return data


def parse_tuning(value):
    if (not isinstance(value, dict) or value.keys() != DEFAULT_TUNING.keys()
            or any(type(value[key]) is not int or not lo <= value[key] <= hi
                   for key, (lo, hi) in TUNING_BOUNDS.items())):
        raise VoiceError('调音数值超出范围，请重新调整。')
    return value


def tuning(net):
    if stored := net._meta(TUNING_META):
        try:
            return parse_tuning(json.loads(stored))
        except (TypeError, ValueError):
            pass
    return DEFAULT_TUNING.copy()


def tune_audio(raw, values, cancelled, ffmpeg):
    if values == DEFAULT_TUNING:
        return raw
    _, rate, channels = pcm(raw, limit=MAX_TTS_SECONDS)
    pitched_rate = round(rate * 2 ** (values['pitch'] / 12))
    tempo = values['speed'] / 100 * rate / pitched_rate
    filters = (f'asetrate={pitched_rate},aresample={rate},atempo={tempo:.8f},'
               f'treble=g={values["brightness"]},alimiter=limit=0.98:level=0:latency=1')
    samples = _child([ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-protocol_whitelist', 'pipe',
                      '-f', 'wav', '-i', 'pipe:0', '-af', filters, '-f', 's16le', 'pipe:1'],
                     raw, cancelled, 12, '调音')
    output = io.BytesIO()
    with wave.open(output, 'wb') as audio:
        audio.setparams((channels, 2, rate, 0, 'NONE', 'not compressed'))
        audio.writeframes(samples)
    result = output.getvalue()
    pcm(result, limit=106)  # A 90-second reply can stretch to 106 seconds at 85% speed.
    return result


def selected_speaker(net, selection):
    if not clone_runtime():
        return None
    if selection == 'clone':
        return CloneSpeaker(net) if has_clone(net) else None
    return DefaultSpeaker(selection) if selection in DEFAULT_VOICES else None


def speaker(chat, member):
    if member is not None and role(chat) == member and (config := settings(chat))['enabled']:
        return selected_speaker(chat.net, config['selection'])
    return None


def speak_allowed(chat, member):
    return speaker(chat, member) is not None


def language():
    try:
        configured = json.loads((data_dir() / 'attention.json').read_text(encoding='utf-8')).get('language')
    except (OSError, ValueError, AttributeError):
        configured = None
    if configured == 'auto' or configured not in ('zh', 'en'):
        configured = (locale.getlocale()[0] or 'zh').lower()
    return 'Chinese' if configured.startswith(('zh', 'chinese')) else 'English'


def media_folder(space, create=False):
    folder = space / 'voice-media'
    if folder.is_symlink() or folder.is_junction() or folder.resolve() != space.resolve() / 'voice-media':
        raise VoiceError('语音目录指向了别处。')
    if create:
        folder.mkdir(exist_ok=True)
    return folder


def media_name(name):
    return bool(_MEDIA_NAME.fullmatch(name))


def media_files(space):
    folder = media_folder(space)
    if not folder.is_dir():
        return
    for path in sorted(folder.iterdir()):
        if (media_name(path.name) and not path.is_symlink() and not path.is_junction()
                and path.is_file() and path.stat().st_size <= MAX_BYTES + 65536):
            yield path


def open_media(path):
    return data_protector().open(path.read_bytes())


def save(net, writer, speaker, text, *, raw=None, caption=None, owner=None, **options):
    """Stage media before saving the original. Orphans have no matching token and cannot be served."""
    if raw is None and caption is None:
        return writer(net, speaker, text, **options)
    protector = default_protector()
    with net.lock:
        oid = net.db.execute('SELECT COALESCE(MAX(id), 0) + 1 FROM originals').fetchone()[0]
        folder = media_folder(net.folder, create=True)
        token = secrets.token_hex(16)
        added = []
        try:
            for kind, data in (('wav', raw), ('txt', None if caption is None else scrub(caption).encode('utf-8'))):
                if data is None:
                    continue
                path = folder / f'{oid}-{token}.{kind}'
                with path.open('xb') as file:
                    added.append(path)
                    file.write(protector.seal(data))
                    file.flush()
                    os.fsync(file.fileno())
            return writer(net, speaker, text, voice_media={'token': token, 'owner': owner or options['member']}, **options)
        except BaseException:
            for path in added:
                path.unlink(missing_ok=True)
            raise


def media_paths(chat, original, kinds):
    member = role(chat)
    if not member:
        return {}
    row = chat.net.care_original(int(original)) or {}
    media = row.get('voice_media') or {}
    token = media.get('token', '') if isinstance(media, dict) else ''
    if (not isinstance(token, str) or not _TOKEN.fullmatch(token) or media.get('owner') != member
            or row.get('lane') or row.get('member') not in ('', member)):
        return {}
    folder = media_folder(chat.net.folder)
    valid = {}
    for kind in kinds:
        if kind in ('wav', 'txt'):
            path = folder / f'{int(original)}-{token}.{kind}'
            if (not path.is_symlink() and not path.is_junction() and path.is_file()
                    and path.stat().st_size <= MAX_BYTES + 65536):
                valid[kind] = path
    return valid


def read(chat, original, kind):
    path = media_paths(chat, original, (kind,)).get(kind)
    return open_media(path) if path else None


def reply_parts(raw, chat, user_id, member):
    marked, raw = split_mark(raw) if chat.in_life() else (False, raw)
    requested = 'marker' if marked else ''
    if not marked and user_id and role(chat) == member and settings(chat)['enabled']:
        user = chat.net.care_original(user_id) or {}
        if user.get('voice_media'):
            requested = 'recording'
        elif user.get('text') and chat.judge(
            '用户现在是否明确想收到一段可播放的语音，或想听对方本人开口说、念、唱？'
            '例如「我想听你发语音」「撒娇的语音」「我想听你说话」回答是。'
            '「我想听听你的想法」、谈论录音、要文字台词、拒绝语音都回答否。仅判断这条请求。',
            user['text'],
        ) is True:
            requested = 'explicit'
    text, questions = take_question_card(raw)
    return text, questions, requested

