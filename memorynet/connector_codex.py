"""Codex CLI arguments, receipts and pictures; moved unchanged from connectors (D)."""
import json
import os
import pathlib
import re
import shutil
import subprocess
import queue
import threading
import time
import uuid
from typing import NamedTuple

from .codex_guard import project_read_approval
from . import task_clock

CODEX_SYSTEM_MAX = 28000
CODEX_LINE_MAX = 32000
SHIMS = ('.cmd', '.bat', '.ps1')

def key_home():
    """Codex by API key (user 2026-11-19): her own Codex home in Leswi's accounts folder, so `codex login --with-api-key`
    never replaces the user's ChatGPT login in ~/.codex, and her other Codex use stays as it was."""
    from .paths import data_dir
    return data_dir() / 'accounts' / 'codex-key'

def by_key():
    return (key_home() / 'auth.json').is_file()

def home():
    """Where Codex keeps its login and pictures for Leswi's calls."""
    return key_home() if by_key() else pathlib.Path(os.environ.get('CODEX_HOME') or pathlib.Path.home() / '.codex')

def native_codex(exe):
    """The Codex program itself behind an npm .cmd shim (node_modules/@openai/codex/vendor/…/codex.exe), or None.
    Through a shim, arguments pass PowerShell and cmd.exe, which break quotes and <> inside them; the program itself
    takes them as they are."""
    p = pathlib.Path(exe)
    if p.suffix.lower() not in SHIMS:
        return exe
    found = sorted((p.parent / 'node_modules' / '@openai' / 'codex' / 'vendor').glob('*/codex/codex.exe'))
    return str(found[0]) if found else None

def codex_parts(prompt, limit=None, line=None):
    """(system part, message) for Codex's command line: all of what she knows and where we are when it fits; if not,
    the recent chat moves into the message before the user's line; if even that does not fit, one text as before.
    line: system part -> the whole command line with it, measured against CODEX_LINE_MAX."""
    if line is not None and limit is None:
        fits = lambda text: len(line(text)) <= CODEX_LINE_MAX
    else:
        fits = lambda text: len(json.dumps(text, ensure_ascii=False)) <= (limit or CODEX_SYSTEM_MAX)
    if fits(prompt.system()):
        return prompt.system(), prompt.message()
    if fits(prompt.system(with_recent=False)):
        return prompt.system(with_recent=False), prompt.message(with_recent=True)
    return '', str(prompt)

def codex_args(self, output, write=False, image_paths=(), draw=False, read=None, stream=False, system=None, app_server=False):
    """system: what she knows and where we are (layers.py). Codex: the text, as its developer instructions.
    Claude: a file with it, added after Claude Code's own system prompt (not in place of it)."""
    from .model_choices import effort as asked
    model = ['--model', self.model] if self.model else []
    effort = asked(self)
    if effort:
        model += (['-c', 'model_reasoning_effort=' + json.dumps(effort)] if self.provider == 'codex'
                  else ['--effort', effort])
    if system and self.provider == 'codex' and not app_server:
        model += ['-c', 'developer_instructions=' + json.dumps(system, ensure_ascii=False)]
    elif system and not app_server:
        model += ['--append-system-prompt-file', str(system)]
    images = [a for p in image_paths for a in ('--image', str(p))]
    # Drawing: read-only, image generation on. Codex only draws; Leswi takes the picture from Codex's own
    # picture folder (measured 2026-10-27: 40% fewer tokens and 5 s faster than having Codex copy it).
    sandbox = ['danger-full-access'] if write else (['read-only', '-c', 'features.image_generation=true'] if draw else ['read-only'])
    # The shared MCP plugins the user listed (mcp_list.py): -c settings, approved ones run without asking
    # (with -a never an asked call fails; measured 2026-11-06).
    from . import mcp_list
    # Her own official web search, as in the Codex app (2026-11-06: it was off, so she only had Leswi's
    # Bing snippets; measured: searches, opens the page and finds in it, read-only sandbox included).
    if getattr(self, 'text_only', False):
        plugins = ['--ignore-user-config', '--ignore-rules', '--disable', 'shell_tool', '--disable', 'unified_exec',
                   '--disable', 'plugins', '--disable', 'apps', '--disable', 'image_generation', '--disable', 'hooks',
                   '--disable', 'skill_search', '-c', "web_search='disabled'"]
    else:
        plugins = [] if draw else ['-c', "web_search='live'"] + mcp_list.codex_args(mcp_list.for_request(self))
    if draw and getattr(self, 'subscription_draw', False):
        plugins += [] if app_server else ['--ignore-user-config', '--ignore-rules']
        plugins += ['--disable', 'shell_tool', '--disable', 'unified_exec', '--disable', 'plugins', '--disable', 'apps',
                    '--disable', 'hooks', '-c', "web_search='disabled'", '-c', 'model_provider="openai"',
                    '-c', 'features.memories=false', '-c', 'notify=[]']
    if getattr(self, 'managed_memory', False):
        plugins += ['-c', 'features.memories=false', '-c', 'memories.use_memories=false',
                    '-c', 'memories.generate_memories=false']
    if app_server:
        # A worker runs with her own flags: a different tool list would miss the cache (user 2026-12-15).
        return model + ['-a', 'never'] + plugins + (['-c', 'features.image_generation=true'] if draw else []) + ['app-server']
    # End image arguments before '-' so Codex reads stdin instead of treating it as another image.
    return model + ['-a', 'never', 'exec', '--ephemeral', '--skip-git-repo-check', '--sandbox'] + sandbox \
        + plugins + ['--json'] + ['--output-last-message', str(output)] + images + ['--', '-']


class CodexTools:
    @staticmethod
    def codex_usage(out):
        """The usage receipt in codex exec --json output: the last turn.completed event's usage, or None.
        `exec --ephemeral` runs one turn, so one such event covers the whole call (several model calls inside it)."""
        found = None
        for line in out.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get('type') == 'turn.completed' and isinstance(event.get('usage'), dict):
                found = event['usage']
        return found

    @staticmethod
    def forget_codex_copies(since, root=None):
        """Codex keeps every picture it draws in its own folder forever (found 2026-10-27, about 1.6 MB each).
        Leswi keeps its one copy in the gallery, so the folders Codex made during this call are removed.
        Folders from before the call, i.e. the user's own Codex pictures, are never touched."""
        root = pathlib.Path(root) if root else home() / 'generated_images'
        removed = []
        for folder in (root.iterdir() if root.is_dir() else []):
            if folder.is_dir() and folder.stat().st_ctime >= since - 1:
                shutil.rmtree(folder, ignore_errors=True)
                removed.append(folder.name)
        return removed

    @classmethod
    def take_drawn(cls, since, drawn, root=None, sessions=None, *, saved=()):
        """Pictures from the explicitly named CLI threads (legacy callers may use `since`); then that copy is removed,
        so each picture exists once (in Leswi's gallery)."""
        from .attachments import image_kind
        root = pathlib.Path(root) if root else home() / 'generated_images'
        folders = ([root / name for name in dict.fromkeys(sessions)
                    if re.fullmatch(r'[a-zA-Z0-9_-]+', name) and (root / name).is_dir()] if sessions is not None else
                   [f for f in (root.iterdir() if root.is_dir() else []) if f.is_dir() and f.stat().st_ctime >= since - 1])
        files = sorted((p for f in folders for p in f.iterdir() if p.suffix.lower() in ('.png', '.jpg', '.jpeg')), key=lambda p: p.stat().st_mtime)
        for p in files:
            if p in saved:
                continue
            try:
                raw = p.read_bytes()
                drawn.append((f'image-{len(drawn) + 1}.{image_kind(raw)}', raw, image_kind(raw)))
            except (OSError, ValueError):
                continue
        for f in folders:
            shutil.rmtree(f, ignore_errors=True)
        return drawn

    @staticmethod
    def completed_picture(thread_id, saved_path, *, root=None):
        """Read only an image owned by this app-server thread."""
        from .attachments import image_kind
        if not isinstance(saved_path, str) or not re.fullmatch(r'[a-zA-Z0-9_-]+', thread_id or ''):
            return None
        path = pathlib.Path(saved_path)
        try:
            folder = (pathlib.Path(root) if root else home()).resolve() / 'generated_images' / thread_id
            path = path.resolve(strict=True)
            if path.parent != folder or path.suffix.lower() not in ('.png', '.jpg', '.jpeg'):
                return None
            raw = path.read_bytes()
            kind = image_kind(raw)
        except (OSError, ValueError):
            return None
        return path, (path.name, raw, kind)

    @staticmethod
    def collect_drawn(folder, drawn):
        from .attachments import image_kind
        unreadable = []
        for f in sorted(folder.iterdir()):
            if f.suffix.lower() not in ('.png', '.jpg', '.jpeg'):
                continue
            try:
                raw = f.read_bytes()
                drawn.append((f.name, raw, image_kind(raw)))
            except (OSError, ValueError):
                unreadable.append(f.name)
        if unreadable and not drawn:
            raise RuntimeError('图画好了，但软件读不到（Codex 没有开放读取权限）：' + '、'.join(unreadable))



def native_environment(exe, env):
    native = native_codex(exe)
    if native and native != exe:  # what npm's own launcher adds: its search tool on the PATH
        tools = pathlib.Path(native).parents[1] / 'path'
        env['PATH'] = os.pathsep.join([str(tools), env.get('PATH', '')])
        env['CODEX_MANAGED_BY_NPM'] = '1'
    return native


def prepare(self, prompt, layered, system, message, exe, tmp, output, paths, images, project, read, draw, native_stream, env):
    if layered:
        if native := native_environment(exe, env):
            exe = native
        else:  # no program found behind the shim: one text, as before
            system, message = '', prompt
        # App-server takes both parts over JSON-RPC, so neither is limited by Windows' command line.
    return exe, system, message


def answer(self, out, err, output, cwd, draw, drawn, collected, since):
    # Codex prints a header with "model: gpt-…" on stderr (measured with codex-cli 0.164.0)
    found = re.search(r'^model:\s*(\S+)', err, re.M)
    self.last_model = found.group(1) if found else getattr(self, 'last_model', None)
    if not output.is_file():
        raise RuntimeError('Codex 没有生成最终回复。')
    text = output.read_text(encoding='utf-8')
    pictures = drawn if drawn is not None else collected if collected is not None else []
    if draw:
        self.collect_drawn(cwd, pictures)
    sessions = []
    for line in out.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get('type') == 'thread.started':
            session = event.get('thread_id')
            if isinstance(session, str) and re.fullmatch(r'[a-zA-Z0-9_-]+', session):
                sessions.append(session)
    # A time window overlaps other rooms and calls. Only take this CLI thread's folders.
    if drawn is not None or collected is not None:
        self.take_drawn(since, pictures, sessions=sessions)
    return text


def receipt(self, out, err):
    found = re.search(r'^model:\s*(\S+)', err, re.M)
    return self.codex_usage(out), found.group(1) if found else self.model


def app_event(event):
    """Adapt official app-server notifications to the existing worklog and progress envelopes."""
    method, params = event.get('method', ''), event.get('params') or {}
    if method in ('item/started', 'item/completed'):
        item = dict(params.get('item') or {})
        item['type'] = {'agentMessage': 'agent_message', 'commandExecution': 'command_execution',
                        'fileChange': 'file_change', 'mcpToolCall': 'mcp_tool_call',
                        'webSearch': 'web_search'}.get(item.get('type'), item.get('type'))
        for old, new in (('aggregatedOutput', 'aggregated_output'), ('exitCode', 'exit_code')):
            if old in item:
                item[new] = item.pop(old)
        return {'type': method.replace('/', '.'), 'item': item}
    if method == 'thread/started':
        return {'type': 'thread.started', 'thread_id': (params.get('thread') or {}).get('id')}
    return event


class ResumeUnavailable(Exception):
    """The old thread did not accept the new turn."""


class AppServer:
    def __init__(self, argv, cwd, env, kill):
        from .local_model import _bind_to_us
        flags = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
        from .process_tree import spawn
        self.process = spawn(argv, bind=_bind_to_us, cwd=cwd, env=env, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, **flags)
        self.kill = kill
        self.image_home = (os.environ if env is None else env).get('CODEX_HOME')
        self.events, self.errors = queue.Queue(), []
        self.serial = 0
        self.thread_id = self.turn_id = self.model = None
        self.receipt = {}
        self.closed = self.compacted = self.steered = False
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.stderr = threading.Thread(target=self._read_errors, daemon=True)
        self.reader.start()
        self.stderr.start()

    def discover_hook(self, cwd, shell_gate):
        def send(payload):
            self.process.stdin.write((json.dumps(payload) + '\n').encode())
            self.process.stdin.flush()

        def request(ident, method, params):
            send({'id': ident, 'method': method, 'params': params})
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                try:
                    event = self.events.get(timeout=.2)
                except queue.Empty:
                    continue
                if event is None:
                    break
                if event.get('id') == ident:
                    if 'result' in event:
                        return event['result']
                    break
            raise RuntimeError('Codex 版本无法核对执行检查，本轮已停止。')

        request(1, 'initialize', {'clientInfo': {'name': 'leswi', 'version': '1'}})
        send({'method': 'initialized'})
        return shell_gate.declaration(request(2, 'hooks/list', {'cwds': [str(cwd)]}))

    def _read(self):
        try:
            with self.process.stdout:
                for line in self.process.stdout:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    item = (event.get('params') or {}).get('item') or {}
                    if event.get('method') == 'thread/compacted' or item.get('type') == 'contextCompaction':
                        self.compacted = True
                    self.events.put(event)
        finally:
            self.events.put(None)

    def _read_errors(self):
        with self.process.stderr:
            self.errors.append(self.process.stderr.read())

    def close(self):
        """True when the process is confirmed gone (kill_tree), or it was closed before."""
        if self.closed:
            return True
        self.closed = True
        gone = self.kill(self.process)
        self.reader.join(2)
        self.stderr.join(2)
        try:
            self.process.stdin.close()
        except OSError:
            pass
        return gone is not False


# Only this native layout has been checked against both the normal CLI and an isolated loopback server.
_PREFIX_VERSION = '0.177.4'
_PREFIX_PROVIDER = 'openai'


class CachePrefix(NamedTuple):
    session: str
    cwd: str
    requested: str | None
    served: str


def _prefix_identity(result, cwd, model):
    thread = result.get('thread') or {}
    key = thread.get('sessionId')
    served = result.get('model')
    if (not isinstance(served, str) or not served or (model and served != model)
            or thread.get('cliVersion') != _PREFIX_VERSION
            or thread.get('modelProvider') != _PREFIX_PROVIDER or thread.get('historyMode') != 'paginated'
            or thread.get('ephemeral') is not True or thread.get('path') is not None or thread.get('forkedFromId')
            or thread.get('cwd') != str(cwd) or thread.get('id') != key or not _session_id(key)):
        return None
    return CachePrefix(key, str(cwd), model, served)


def _session_id(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', value) is not None


def _prefix_seed(connector, sample, cwd, directory):
    # A blank, disposable fork source in the existing private request directory. Never inspect ~/.codex
    # sessions, copy a rollout, or put prompts, tools, project paths or credentials in this file.
    prompt = sample[0] if sample else None
    prefix = getattr(prompt, 'codex_prefix', None)
    if (not isinstance(prefix, CachePrefix) or not prompt.forked or not prompt.guarded_prefix
            or not getattr(connector, 'forked', False) or connector.by_key or prefix.cwd != str(cwd)
            or prefix.requested != connector.model or not _session_id(prefix.session)):
        return None
    root = str(uuid.uuid4())
    stamp = time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime())
    path = directory / ('rollout-' + stamp[:19].replace(':', '-') + '-' + root + '.jsonl')
    meta = dict(id=root, session_id=prefix.session, originator='leswi', cli_version=_PREFIX_VERSION, timestamp=stamp,
                cwd='.', source='vscode', model_provider=_PREFIX_PROVIDER, memory_mode='disabled')
    try:
        with path.open('x', encoding='utf-8') as f:
            print(json.dumps(dict(timestamp=stamp, type='session_meta', payload=meta)), file=f)
    except OSError:
        return None
    return root, str(path), prefix


def _valid_read_fork(result, seed, cwd):
    thread = result.get('thread') or {}
    return (thread.get('cliVersion') == _PREFIX_VERSION and thread.get('modelProvider') == _PREFIX_PROVIDER
            and thread.get('ephemeral') is True and thread.get('path') is None and thread.get('turns') == []
            and _session_id(thread.get('id')) and thread['id'] not in (seed[0], seed[2].session)
            and thread.get('forkedFromId') == seed[0] and thread.get('cwd') == str(cwd)
            and result.get('model') == seed[2].served
            and result.get('approvalPolicy') == 'on-request' and result.get('approvalsReviewer') == 'user'
            and result.get('sandbox') == {'type': 'readOnly', 'networkAccess': False})


def app_send(self, exe, system, message, output, cwd, paths, draw, drawn, collected, write, env,
             cancelled, activity, on_text, usage, journal, cli_args, kill, partial_text, on_drawn=None, sample=None):
    seed = _prefix_seed(self, sample, cwd, output.parent) if not write and not draw else None
    args = self.args(output, write=write, draw=draw, app_server=True)
    server = AppServer(cli_args(exe, args, stdin=False), cwd, env, kill)
    return app_turn(self, server, system, message, cwd, cancelled, activity, on_text, usage, journal, partial_text,
                    paths=paths, draw=draw, drawn=drawn, collected=collected, write=write, one_shot=True, on_drawn=on_drawn, sample=sample, seed=seed)


def plain_samples(images):
    from . import media_image_format
    if sum(len(data) for _, data, _ in images) > 1024 * 1024:
        return False
    for _, data, kind in images:
        if kind != 'png' or not data.startswith(b'\x89PNG\r\n\x1a\n') or max(
                int.from_bytes(data[i:i+4], 'big') for i in (16, 20)) > 1024:
            return False
        try:
            media_image_format.check(data)
        except media_image_format.StructureError:
            return False
        pos = 8
        while pos < len(data):
            if data[pos+4:pos+8] not in (b'IHDR', b'PLTE', b'tRNS', b'IDAT', b'IEND'):
                return False
            pos += 12 + int.from_bytes(data[pos:pos+4], 'big')
    return True


def _inline_samples(sample, message, paths, environment):
    # localImage prepends a different absolute name to every copy. Inline only small, plain PNGs;
    # leave resizing, metadata-bearing files, unsupported formats and bad images to the native loader.
    import base64
    prompt, images = sample
    before, after = prompt.sample_parts(message)
    if not after or len(images) != len(paths) or not plain_samples(images):
        return None
    blocks = [{'type': 'text', 'text': before}]
    for _, data, _ in images:
        blocks.append({'type': 'image', 'url': 'data:image/png;base64,' + base64.b64encode(data).decode('ascii')})
    if not paths:
        return blocks + [{'type': 'text', 'text': after + environment}]
    files = '\n'.join(f'[Image #{i}] {p}' for i, p in enumerate(paths, 1))
    return blocks + [{'type': 'text', 'text': after + environment + '\n' + files}]


def _shared_user_item(blocks):
    # Keep material at user priority. Only the host-split text and validated inline PNGs enter history.
    content = [{'type': 'input_text', 'text': blocks[0]['text']}]
    content.extend({'type': 'input_image', 'image_url': block['url']} for block in blocks[1:-1])
    return {'type': 'message', 'role': 'user', 'content': content}


def _token_counts(total, previous):
    current = {new: total.get(old, 0) for old, new in (
        ('inputTokens', 'input_tokens'), ('cachedInputTokens', 'cached_input_tokens'),
        ('outputTokens', 'output_tokens'))}
    delta = {key: count - previous.get(key, 0) for key, count in current.items()}
    # Optional cumulative counter. An older server (or a preceding turn without a
    # baseline) must not look like a measured zero, nor spoil the other counters.
    written = total.get('cacheWriteInputTokens')
    key = 'cache_write_input_tokens'
    if type(written) is int and 0 <= written < 2**63 and written <= current['input_tokens'] - current['cached_input_tokens']:
        current[key] = written
        if not previous or key in previous:
            count = written - previous.get(key, 0)
            if 0 <= count <= delta['input_tokens'] - delta['cached_input_tokens']:
                delta[key] = count
    return current, delta if min(delta.values()) >= 0 else None


def _fork_environment(connector, cwd, message, *, write, one_shot, draw, gate, resumed):
    # Only isolated writers: the host already put the real private project path in the task tail.
    # Do not suppress the native context on the foreground, a read, or a reused server.
    if (not write or not one_shot or draw or gate is not None or resumed or not getattr(connector, 'forked', False)
            or not cwd or str(cwd) not in message or os.name != 'nt'):
        return ''
    return time.strftime('\n\n[Windows · PowerShell · %Y-%m-%d UTC%z]')


def _computer_app(params, calls):
    """Only the native app permission prompt from a live local Computer Use call."""
    meta = params.get('_meta')
    if (params.get('mode') != 'form' or params.get('requestedSchema') != {'type': 'object', 'properties': {}}
            or not isinstance(meta, dict) or meta.get('connector_id') != 'computer-use'
            or meta.get('codex_approval_kind') != 'mcp_tool_call' or not isinstance(meta.get('callId'), str)):
        return None
    server = params.get('serverName')
    if calls.get(meta['callId']) != (server, params.get('environmentId')):
        return None
    tool, display = meta.get('tool_params'), meta.get('tool_params_display')
    if (not isinstance(tool, dict) or set(tool) != {'app'} or not isinstance(display, list) or len(display) != 1
            or not isinstance(display[0], dict) or display[0].get('name') != 'app'):
        return None
    name, exe = display[0].get('value'), tool['app']
    if all(isinstance(s, str) and s.strip() and s.isprintable() and len(s) <= 200 for s in (name, exe)):
        return server, name, exe


def app_turn(self, server, system, message, cwd, cancelled, activity, on_text, usage, journal, partial_text,
             *, paths=(), draw=False, drawn=None, collected=None, write=False, one_shot=False, gate=None, shell_gate=None,
             on_drawn=None, sample=None, seed=None):
    """Run a turn, starting an ephemeral thread when the server is new."""
    from .progress import INBOX, INTERJECTION, WakeTurnInterrupted, image_url, interjections
    inbox = INBOX.get() if not draw else None
    proc, incoming, lines = server.process, server.events, []
    pending, offered, replies = {}, set(), {}
    computer_calls, computer_decisions = {}, {}
    saved_pictures = set()
    thread_id, turn_id = server.thread_id, None
    resumed = bool(thread_id)
    if not one_shot or resumed or gate or write or draw:
        seed = None
    environment = _fork_environment(self, cwd, message, write=write, one_shot=one_shot, draw=draw, gate=gate, resumed=resumed)
    done, accepted, success = False, False, False
    receipt, model, failure = None, server.model or self.model, None
    wire_lock, stop_feed, feed_errors = threading.RLock(), threading.Event(), []
    started, ended = task_clock.awake_now(), None
    before_sleep = task_clock.sleep_seconds()
    limit = max(self.timeout, self.build_timeout) if write else self.timeout
    if (write or gate) and self.max_power:
        limit = float('inf')
    from .gpt_tools import silence_only
    if silence_only():
        limit = float('inf')  # an import read is ended by silence alone, not while she still writes
    def send(method, params, ids=()):
        with wire_lock:
            server.serial += 1
            pending[server.serial] = (method, ids)
            write_packet({'id': server.serial, 'method': method, 'params': params})
    def write_packet(value):
        with wire_lock:
            proc.stdin.write((json.dumps(value, ensure_ascii=False) + '\n').encode('utf-8'))
            proc.stdin.flush()
    def notify(method):
        write_packet({'method': method})
    def turn_failure(reason):
        if task_clock.sleep_seconds() - before_sleep > task_clock.MIN_SLEEP:
            return WakeTurnInterrupted(reason)
        return RuntimeError(reason)
    def start_turn(*, injected=False):
        if cancelled.is_set():
            raise RuntimeError('已停止。')
        inputs = split[-1:] if injected else split
        if not inputs:
            inputs = [{'type': 'text', 'text': str(message) + environment}] + [{'type': 'localImage', 'path': str(p)} for p in paths]
        send('turn/start', {'threadId': thread_id, 'input': inputs})
    def start_thread(disabled_mcp=None):
        options = {'cwd': str(cwd), 'approvalPolicy': 'on-request' if gate else 'never', 'ephemeral': True,
                   'sandbox': 'danger-full-access' if write else 'read-only'}
        if disabled_mcp:
            options['config'] = {'mcp_servers': disabled_mcp}
        if environment:
            # Drop only the duplicate model-visible preamble, never the actual cwd, rules or sandbox.
            options.setdefault('config', {})['include_environment_context'] = False
        if self.model:
            options['model'] = self.model
        if system or gate:
            # A worker keeps the planner's instructions whole, hint included.
            readonly = ("\n\n项目内只读搜索用 rg --no-config -n '关键词' '文件或目录'。"
                        if gate or getattr(self, 'forked', False) else '')
            options['developerInstructions'] = (system or '') + readonly
        if seed:
            # Legacy fork headers otherwise silently select the old tool set, unlike the paginated parent.
            # Manual review only: this server has no gate and rejects every request for elevated access.
            options.update(threadId=seed[0], path=seed[1], approvalPolicy='on-request', approvalsReviewer='user',
                           model=seed[2].served, config={'features': {'multi_agent_v2': True}})
            send('thread/fork', options)
        else:
            send('thread/start', options)

    def offer():
        # Like Claude's live input: saving a work record must not hold up the user's words.
        try:
            while not stop_feed.wait(.1):
                with wire_lock:
                    if not turn_id or done:
                        continue
                    for rid, text, pictures in interjections(inbox, offered, gate):
                        offered.add(rid)
                        inputs = [{'type': 'text', 'text': INTERJECTION + text}]
                        inputs.extend({'type': 'image', 'url': image_url(raw, kind)} for _, raw, kind in pictures)
                        send('turn/steer', {'threadId': thread_id, 'expectedTurnId': turn_id, 'input': inputs}, [rid])
        except Exception as exc:
            feed_errors.append(exc)
    feeder = threading.Thread(target=offer, daemon=True) if inbox is not None else None
    if feeder:
        feeder.start()
    from .gpt_tools import beat, on_hang_up
    # a stuck import read kills the process, also when the turn is blocked writing to it (review 12-04)
    release = on_hang_up(cancelled, lambda: server.kill(proc))
    try:
        split = _inline_samples(sample, str(message), paths, environment) if sample and environment else None
        if resumed:
            if cancelled.is_set():
                raise RuntimeError('已停止。')
            if server.compacted or proc.poll() is not None:
                raise ResumeUnavailable()
            try:
                start_turn()
            except BrokenPipeError as exc:
                raise ResumeUnavailable() from exc
        else:
            capabilities = {'experimentalApi': True} if seed else {}
            send('initialize', {'clientInfo': {'name': 'leswi', 'version': '1'}, 'capabilities': capabilities})
        while not done or pending:
            if cancelled.is_set():
                raise RuntimeError('已停止。')
            if feed_errors:
                raise RuntimeError('Codex 插话发送失败：' + str(feed_errors[0]))
            if task_clock.awake_now() - started > limit:
                partial = partial_text(lines)
                raise RuntimeError(f'{self.label} 超时（{limit // 60} 分钟）。' + (f'超时前她写到：\n{partial[-2000:]}' if partial else ''))
            try:
                event = incoming.get(timeout=.1)
            except queue.Empty:
                if proc.poll() is not None:
                    from .gpt_tools import STALL_AFTER_EXIT
                    ended = ended or task_clock.awake_now()
                    if task_clock.awake_now() - ended >= STALL_AFTER_EXIT:
                        raise turn_failure('Codex 程序已结束，没有收到本轮完成确认。')
                continue
            if event is None:
                raise turn_failure('Codex 连接已关闭，没有收到本轮完成确认。')
            beat(cancelled)  # an import read counts silence from the last event, not from the start
            params = event.get('params') or {}
            method = event.get('method')
            if method == 'mcpServer/elicitation/request' and 'id' in event:
                allowed = False
                if (gate and not done and thread_id and params.get('threadId') == thread_id
                        and turn_id and params.get('turnId') == turn_id and not cancelled.is_set()
                        and (app := _computer_app(params, computer_calls))):
                    if app not in computer_decisions:
                        computer_decisions[app] = gate.confirm_computer_use(*app[1:])
                    # App control can change files. Recheck the gate even for a repeat in this turn.
                    allowed = computer_decisions[app] and not gate() and not cancelled.is_set()
                write_packet({'id': event['id'], 'result': {'action': 'accept' if allowed else 'decline',
                                                             'content': {} if allowed else None, '_meta': None}})
                continue
            if params.get('threadId') and thread_id and params['threadId'] != thread_id:
                continue
            event_turn = params.get('turnId') or (params.get('turn') or {}).get('id')
            if server.turn_id and event_turn == server.turn_id:
                continue
            if 'method' not in event and pending.get(event.get('id'), ('',))[0] == 'account/read':
                pending.pop(event['id'])
                if ((event.get('result') or {}).get('account') or {}).get('type') != 'chatgpt':
                    raise RuntimeError('后台生图需要 Codex 的 ChatGPT 订阅连接。')
                send('config/read', {'cwd': str(cwd), 'includeLayers': False})
                continue  # Only use the mode, never retain the account response.
            if 'method' not in event and pending.get(event.get('id'), ('',))[0] == 'config/read':
                pending.pop(event['id'])
                config = (event.get('result') or {}).get('config')
                if seed:
                    features = config.get('features', {}) if isinstance(config, dict) else None
                    if (not isinstance(features, dict) or features.get('multi_agent_v2') is False
                            or features.get('multi_agent') is False):
                        seed = None  # Respect explicit opt-outs; use the ordinary, independent read path.
                    start_thread()
                    continue
                if not isinstance(config, dict) or not isinstance(config.get('mcp_servers', {}), dict):
                    raise RuntimeError('无法确认 Codex 工具配置，后台生图已停止。')
                # App Server merges overrides into the user configuration. Disable each server explicitly.
                start_thread({name: {'enabled': False} for name in config.get('mcp_servers', {})})
                continue  # The effective configuration can contain secrets.
            adapted = app_event(event)
            if (adapted.get('item') or {}).get('type') == 'userMessage':
                # Do not duplicate inline pictures in the journal when the CLI echoes our input.
                item = adapted['item']
                item['content'] = [dict(b, url='[图片]') if b.get('type') == 'image' else b
                                   for b in item.get('content', [])]
            lines.append(json.dumps(adapted, ensure_ascii=False).encode('utf-8'))
            if activity:
                observed = self.activity(adapted)
                if observed:
                    activity(observed)
            if journal and (adapted.get('type') in ('item.started', 'item.completed') or
                            event.get('method') in ('turn/completed', 'thread/tokenUsage/updated')):
                try:
                    journal.event('codex', lines[-1].decode('utf-8'))
                except Exception as exc:
                    raise RuntimeError('工作过程没有存好，已停止本轮：' + str(exc)) from exc
            if 'id' in event and 'method' not in event:
                with wire_lock:
                    method, ids = pending.pop(event['id'], ('', ()))
                if event.get('error'):
                    if method == 'thread/fork' and seed and not accepted and not thread_id:
                        seed = None  # Explicit setup rejection, no turn has been sent. Never retry a live turn.
                        start_thread()
                        continue
                    if method == 'thread/inject_items' and event['error'].get('code') == -32601:
                        start_turn()  # Unknown method: no history was accepted, use the original single input.
                        continue
                    if method == 'turn/steer':
                        continue  # Not accepted: Inbox keeps it for the existing after-round delivery.
                    if method == 'turn/start' and resumed and not accepted:
                        raise ResumeUnavailable()
                    raise RuntimeError('Codex 连接请求失败：' + str(event['error'].get('message', '未知错误')))
                result = event.get('result') or {}
                if method == 'initialize':
                    notify('initialized')
                    if shell_gate:
                        send('hooks/list', {'cwds': [str(cwd)]})
                    elif seed:
                        send('config/read', {'cwd': str(cwd), 'includeLayers': False})
                    elif getattr(self, 'subscription_draw', False):
                        send('account/read', {'refreshToken': False})
                    else:
                        start_thread()
                elif method == 'hooks/list':
                    shell_gate.declaration(result, trusted=True)
                    start_thread()
                elif method in ('thread/start', 'thread/fork'):
                    if method == 'thread/fork' and not _valid_read_fork(result, seed, cwd):
                        raise RuntimeError('无法确认 Codex 临时分身来源或只读权限，未发送任务。')
                    if not one_shot and gate:
                        server.codex_prefix = _prefix_identity(result, cwd, self.model)
                    thread_id = server.thread_id = result['thread']['id']
                    model = self.last_model = server.model = result.get('model') or model
                    if split:
                        send('thread/inject_items', {'threadId': thread_id, 'items': [_shared_user_item(split)]})
                    else:
                        start_turn()
                elif method == 'thread/inject_items':
                    start_turn(injected=True)
                elif method == 'turn/start':
                    turn_id = result['turn']['id']
                    accepted = True
                elif method == 'turn/steer' and result.get('turnId') == turn_id:
                    inbox.delivered(ids)
                continue
            if gate and method in ('item/started', 'item/completed') and event_turn == turn_id:
                item = params.get('item') or {}
                if item.get('type') == 'mcpToolCall' and item.get('tool') == 'js':
                    origin = item.get('server'), item.get('environmentId'), item.get('pluginId')
                    if (method == 'item/started' and params.get('threadId') == thread_id and origin in (
                            ('cua_repl', 'local', 'unified-computer-use@openai-bundled'), ('node_repl', None, None))):
                        computer_calls[item['id']] = origin[:2]
                    else:
                        computer_calls.pop(item['id'], None)
            if method == 'error' and turn_id and event_turn == turn_id and params.get('willRetry') is False:
                if task_clock.sleep_seconds() - before_sleep > task_clock.MIN_SLEEP:
                    problem = (params.get('error') or {}).get('message') or '连接未恢复，本轮没有完成。'
                    raise WakeTurnInterrupted('Codex 调用失败：' + problem)
            if method == 'account/rateLimits/updated':
                self.quota.codex(params)
            if 'id' in event:  # Unsupported server request must fail explicitly instead of hanging forever.
                if seed and method in ('item/fileChange/requestApproval', 'item/commandExecution/requestApproval'):
                    write_packet({'id': event['id'], 'result': {'decision': 'decline'}})
                elif gate and method in ('item/fileChange/requestApproval', 'item/commandExecution/requestApproval'):
                    read = method == 'item/commandExecution/requestApproval' and project_read_approval(
                        params, gate.project, cwd=cwd, attachments=gate.attachment_paths)
                    allowed = bool(turn_id and event_turn == turn_id and (read or not gate()))
                    write_packet({'id': event['id'], 'result': {'decision': 'accept' if allowed else 'decline'}})
                else:
                    write_packet({'id': event['id'], 'error': {'code': -32601, 'message': 'Leswi 不支持这个交互请求。'}})
            elif method == 'turn/started':
                turn_id = params['turn']['id']
                accepted = True
            elif method == 'item/agentMessage/delta' and on_text and turn_id and event_turn == turn_id:
                on_text(params.get('delta', ''))
            elif method == 'item/completed' and (params.get('item') or {}).get('type') == 'agentMessage':
                item = params['item']
                replies[item['id']] = item.get('text', '')
            elif (on_drawn and method == 'item/completed' and params.get('threadId') == thread_id
                  and event_turn in (None, turn_id) and (item := params.get('item') or {}).get('type') == 'imageGeneration'
                  and item.get('status') == 'completed'):
                picture = self.completed_picture(thread_id, item.get('savedPath'), root=server.image_home)
                if picture and picture[0] not in saved_pictures:
                    on_drawn(picture[1])
                    saved_pictures.add(picture[0])
            elif method == 'thread/tokenUsage/updated':
                total = params['tokenUsage']['total']
                current, receipt = _token_counts(total, server.receipt)
            elif method == 'turn/completed':
                with wire_lock:
                    done = True
                turn = params['turn']
                if turn.get('status') != 'completed':
                    failure = (turn.get('error') or {}).get('message') or '本轮没有正常完成。'
        if failure:
            raise turn_failure('Codex 调用失败：' + failure)
        text = next(reversed(replies.values()), '')
        if not text.strip() and saved_pictures:
            text = '图片已放进画廊。'
        if not text.strip():
            raise RuntimeError('Codex 返回了空回复。')
        pictures = drawn if drawn is not None else collected if collected is not None else []
        if draw:
            self.collect_drawn(cwd, pictures)
        if drawn is not None or collected is not None:
            root = pathlib.Path(server.image_home) / 'generated_images' if server.image_home else None
            self.take_drawn(time.time(), pictures, root=root, sessions=[thread_id], saved=saved_pictures)
        server.turn_id = turn_id
        server.steered = bool(offered)
        server.receipt = current if receipt is not None else {}
        self.last_model = model
        success = True
        return text
    except (BrokenPipeError, ConnectionResetError) as exc:
        if task_clock.sleep_seconds() - before_sleep > task_clock.MIN_SLEEP:
            raise WakeTurnInterrupted('Codex 连接已断开，没有收到本轮完成确认。') from exc
        raise
    finally:
        release()
        stop_feed.set()
        if feeder:
            feeder.join(2)
        if (one_shot or not success) and not server.close():
            from .gpt_tools import left_running
            left_running(cancelled)  # a retry of an import read must not start beside it
        if usage is not None and (not resumed or accepted or receipt is not None):
            usage(receipt, model)
        if journal and server.errors and server.errors[0].strip():
            journal.append('官方程序错误输出', private=server.errors.pop(0).decode('utf-8', 'replace'))
