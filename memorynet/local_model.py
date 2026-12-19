"""Local open-source models for the caretaker, served by the llama.cpp llama-server already on this machine.

Two separate processes: a small chat model (classifying, extracting, judging conflicts) and an
embedding model (semantic entry). Each runs on a free local port, is started lazily, and is
restarted if it dies. Nothing here is ever called from the fast path.
"""
from concurrent.futures import Future
import json
import os
import pathlib
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request

from . import embed_model as embed_files
from .paths import ORDINARY, data_dir, runtime_dir
from .vendor import np

LOCAL_AI = pathlib.Path(os.environ.get('LOCALAPPDATA', str(pathlib.Path.home()))) / 'AIWorkbench' / 'local-ai'
MODELS = runtime_dir() / 'models'
SERVER = (runtime_dir() if ORDINARY else LOCAL_AI) / 'llama-b10881-cpu' / 'llama-server.exe'
# Chosen by the exam on 2026-10-27 (150 questions, Chinese, English and mixed): Qwen3.5-4B Q4 on the graphics
# card scored 145, the 9B 141 and the old 2B 119, with 2.6 GB of video memory against the 9B's 4.9 GB.
CHAT_MODEL = MODELS / 'Qwen3.5-4B-Q4_K_M.gguf'
SMALL_MODEL = (MODELS if ORDINARY else LOCAL_AI) / 'Qwen3.5-2B-Q4_K_M.gguf'  # when the chosen file is missing
EMBED_MODEL = MODELS / embed_files.NAME  # what the full installer puts in the program folder


def embed_path():
    """A verified copy, or the destination for a later repair (not necessarily usable)."""
    return embed_files.choose((EMBED_MODEL,)) or embed_files.target()


def refresh_embed_model(models):
    """Refresh the managed server, including when the last verified copy has gone away."""
    server = getattr(models, 'embed_server', None)
    if server is None:
        return False
    if isinstance(server, LlamaServer):
        return server.weights_ready()
    path = embed_path()
    if not embed_files.usable(path):
        return False
    if pathlib.Path(server.model) != path:
        server.stop()
        server.model = path
    return True


# The caretaker's chat model is replaceable (user decision 2026-10-27): any .gguf put in a models folder can be
# chosen in the developer settings. The choice is per computer.
CONFIG = 'caretaker.json'
CHAT_CONTEXT = '8192'  # tokens the caretaker's chat model reads at once


def vulkan_server():
    """llama-server built for the graphics card (Vulkan works with AMD and NVIDIA), newest first."""
    found = sorted((runtime_dir() / 'vendor').glob('llama-vulkan-*/llama-server.exe'), reverse=True)
    return found[0] if found else None


def chat_models():
    """Every chat model on this computer (embedding models are not candidates)."""
    seen = {}
    for folder in (MODELS,) if ORDINARY else (MODELS, LOCAL_AI):
        for f in sorted(folder.glob('*.gguf')) if folder.is_dir() else []:
            if 'embedding' not in f.name.lower():
                seen.setdefault(f.name, f)
    return list(seen.values())


def load_config():
    try:
        return json.loads((data_dir() / CONFIG).read_text(encoding='utf-8'))
    except Exception:
        return {}


def save_config(chat_model, gpu):
    (data_dir() / CONFIG).write_text(json.dumps({'chat_model': str(chat_model), 'gpu': bool(gpu)}, ensure_ascii=False), encoding='utf-8')


def chat_setup(chat_model=None, gpu=None):
    """(model, server, extra args) for the caretaker's chat model, from the saved choice unless given."""
    config = load_config()
    model = pathlib.Path(chat_model or config.get('chat_model') or CHAT_MODEL)
    if not model.is_file():
        model = CHAT_MODEL if CHAT_MODEL.is_file() else SMALL_MODEL  # the chosen file is gone
    gpu = config.get('gpu', True) if gpu is None else gpu  # the graphics card when there is one
    vulkan = vulkan_server()
    # 8192 since 2026-10-31: a chapter's bookmark is written from its words (chapters.py), which did not fit in 4096.
    if gpu and vulkan:
        return model, vulkan, ['-c', CHAT_CONTEXT, '-ngl', '99']
    if SERVER.is_file():
        return model, SERVER, ['-c', CHAT_CONTEXT]
    return model, (vulkan or SERVER), ['-c', CHAT_CONTEXT, '-ngl', '0']


EMBED_ARGS = ['--embeddings', '--pooling', 'last', '-c', '2048', '-ub', '2048']


def embed_setup(gpu=None):
    """(server, extra args) for the embedding model: on the graphics card when the caretaker uses it.
    Measured 2026-11-08 (user: "预先找相关没赶上" on most task messages): on the CPU a message of ~240-270 tokens took
    1.2-1.4 s, past the 0.5 s the app waits, so pre-lighting fell back to keywords; on the RX 6700 XT 0.14 s. The same
    text's vector from the card and from the CPU agreed to cosine 0.9997, so the stored vectors stay valid."""
    gpu = load_config().get('gpu', True) if gpu is None else gpu
    vulkan = vulkan_server()
    if gpu and vulkan:
        return vulkan, EMBED_ARGS + ['-ngl', '99']
    if SERVER.is_file():
        return SERVER, list(EMBED_ARGS)
    return (vulkan or SERVER), EMBED_ARGS + ['-ngl', '0']


DIM = 256  # Qwen3-Embedding supports shorter outputs (MRL); 256 keeps 100k nodes at ~50 MB
QUERY_TASK = 'Given a user message in a long-running conversation, retrieve memories (decisions, lessons, facts, shared experiences) relevant to it'


_JOB = None


def _bind_to_us(proc):
    """Windows: the model server goes into a job that is closed when this process ends, however it ends (closed window,
    killed, crashed), so no llama-server is ever left behind. Found 2026-10-31: four were still running from earlier
    sessions, one holding the graphics card. Elsewhere, or if Windows refuses, nothing changes."""
    global _JOB
    if os.name != 'nt':
        return False
    try:
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        if _JOB is None:
            class Basic(ctypes.Structure):
                _fields_ = [('PerProcessUserTimeLimit', ctypes.c_int64), ('PerJobUserTimeLimit', ctypes.c_int64),
                            ('LimitFlags', wintypes.DWORD), ('MinimumWorkingSetSize', ctypes.c_size_t),
                            ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', wintypes.DWORD),
                            ('Affinity', ctypes.c_size_t), ('PriorityClass', wintypes.DWORD), ('SchedulingClass', wintypes.DWORD)]

            class Counters(ctypes.Structure):
                _fields_ = [(n, ctypes.c_uint64) for n in ('Reads', 'Writes', 'Others', 'ReadBytes', 'WriteBytes', 'OtherBytes')]

            class Extended(ctypes.Structure):
                _fields_ = [('Basic', Basic), ('Io', Counters), ('ProcessMemoryLimit', ctypes.c_size_t),
                            ('JobMemoryLimit', ctypes.c_size_t), ('PeakProcessMemoryUsed', ctypes.c_size_t),
                            ('PeakJobMemoryUsed', ctypes.c_size_t)]
            kernel.CreateJobObjectW.restype = wintypes.HANDLE
            job = kernel.CreateJobObjectW(None, None)
            info = Extended()
            info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not job or not kernel.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info)):
                return False
            _JOB = job  # kept open for the life of this process; Windows closes it when the process goes
        return bool(kernel.AssignProcessToJobObject(wintypes.HANDLE(_JOB), wintypes.HANDLE(int(proc._handle))))
    except Exception:
        return False


def _free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class LlamaServer:
    def __init__(self, model, extra, threads=4, server=SERVER, *, managed_embed=False):
        self.model, self.extra, self.threads, self.server = pathlib.Path(model), extra, threads, pathlib.Path(server)
        self.managed_embed = managed_embed or self.model in (EMBED_MODEL, embed_files.target())
        self.proc = None
        self.port = None
        self.lock = threading.RLock()

    def weights_ready(self, *, cached_only=False):
        if not self.managed_embed:  # chat and explicitly supplied custom models are not the pinned download
            return self.model.is_file()
        if cached_only:  # an inventory snapshot must never wait for warmup or start the model
            return embed_files.choose((EMBED_MODEL,), cached_only=True) is not None
        with self.lock:
            chosen = embed_files.choose((EMBED_MODEL,))
            if chosen != self.model:
                self.stop_locked()
                self.model = chosen or embed_files.target()
            return chosen is not None

    def available(self):
        return self.weights_ready() and self.server.is_file()

    def _ready(self):
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{self.port}/health', timeout=2) as r:
                return json.loads(r.read()).get('status') == 'ok'
        except (OSError, ValueError):
            return False

    def ensure(self, timeout=180):
        with self.lock:
            if self.managed_embed and not self.weights_ready():
                raise FileNotFoundError('记忆检索模型缺失或校验未通过。')
            if self.proc and self.proc.poll() is None:
                return
            if not self.server.is_file() or (not self.managed_embed and not self.weights_ready()):
                raise FileNotFoundError('本地模型或 llama-server 不存在：' + str(self.model))
            self.port = _free_port()
            flags = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
            self.proc = subprocess.Popen([str(self.server), '-m', str(self.model), '--host', '127.0.0.1', '--port', str(self.port),
                                          '-t', str(self.threads), *self.extra],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, **flags)
            self.bound = _bind_to_us(self.proc)  # it ends when Leswi ends
            end = time.monotonic() + timeout
            while not self._ready():
                if self.proc.poll() is not None or time.monotonic() > end:
                    self.stop_locked()
                    raise RuntimeError('本地模型没有启动成功：' + self.model.name)
                time.sleep(.3)

    def post(self, path, body, timeout=120):
        self.ensure()
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}{path}', json.dumps(body).encode('utf-8'),
                                     {'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            self.stop()  # next call restarts a fresh process
            raise

    def stop_locked(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def stop(self):
        with self.lock:
            self.stop_locked()


class LocalModels:
    """The caretaker's two local models."""
    def __init__(self, chat_model=None, embed_model=None, threads=4, embed_threads=6, gpu=None):
        # (the old note "~46 ms a query embedding" was for a few words; a long message is ~5 ms a token on the CPU)
        model, chat_server, extra = chat_setup(chat_model, gpu)
        self.threads, self.embed_threads = threads, embed_threads
        self.chat_server = LlamaServer(model, extra, threads, chat_server)
        embed_server, embed_extra = embed_setup(gpu)
        # Do not hash 610 MB on the application constructor's thread. Warmup and ensure verify before use.
        initial = embed_model or embed_files.choose((EMBED_MODEL,), cached_only=True) or embed_files.target()
        self.embed_server = LlamaServer(initial, embed_extra, embed_threads, embed_server, managed_embed=not embed_model)
        self._query_lock = threading.Lock()
        self._query_requests = {}

    def embed(self, texts, query=False):
        texts = [f'Instruct: {QUERY_TASK}\nQuery:{t}' for t in texts] if query else list(texts)
        server = self.embed_server
        if query and len(texts) == 1:
            data = self._embed_query(server, texts[0])
        else:
            data = server.post('/v1/embeddings', {'input': texts})['data']
        vecs = np.array([d['embedding'] for d in sorted(data, key=lambda d: d['index'])], dtype=np.float32)[:, :DIM]
        return vecs / np.maximum(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-9)

    def _embed_query(self, server, text):
        # Different lanes can ask the same question. Share only the model call, leaving each lane's search independent.
        key = (server, text)
        own = Future()
        with self._query_lock:
            pending = self._query_requests.setdefault(key, own)
        if pending is not own:
            return pending.result()
        try:
            data = server.post('/v1/embeddings', {'input': [text]})['data']
        except BaseException as exc:
            own.set_exception(exc)
            raise
        else:
            own.set_result(data)
            return data
        finally:
            with self._query_lock:
                del self._query_requests[key]

    def chat_json(self, prompt, max_tokens=200):
        r = self.chat_server.post('/v1/chat/completions', {
            'messages': [{'role': 'user', 'content': prompt}], 'max_tokens': max_tokens, 'temperature': 0,
            'chat_template_kwargs': {'enable_thinking': False}})
        text = r['choices'][0]['message']['content'].strip().removeprefix('```json').removeprefix('```').removesuffix('```').strip()
        start, end = text.find('{'), text.rfind('}')
        return json.loads(text[start:end + 1]) if start >= 0 and end > start else None

    def switch(self, chat_model, gpu):
        """Use another chat model from now on (the embedding model, and so every stored vector, is untouched; only
        where it runs follows the graphics-card choice)."""
        model, server, extra = chat_setup(chat_model, gpu)
        old, self.chat_server = self.chat_server, LlamaServer(model, extra, self.threads, server)
        old.stop()
        embed_server, embed_extra = embed_setup(gpu)
        if (pathlib.Path(embed_server), embed_extra) != (self.embed_server.server, self.embed_server.extra):
            old = self.embed_server
            self.embed_server = LlamaServer(old.model, embed_extra, self.embed_threads, embed_server,
                                            managed_embed=old.managed_embed)
            old.stop()
        save_config(model, gpu)

    def describe(self):
        s = self.chat_server
        return {'model': s.model.name, 'gpu': '-ngl' in s.extra and s.extra[s.extra.index('-ngl') + 1] != '0'}

    def stop(self):
        self.chat_server.stop()
        self.embed_server.stop()
