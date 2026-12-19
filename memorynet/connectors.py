"""One connector per AI, separate from the memory net (DESIGN 7.3).

Adapted from AI_Workbench 0.12.50 (connections.py / workbench.py / chatgpt_connector.py):
- Codex and Claude: their official command-line tools and the user's own subscription login.
- GPT: "Sign in with ChatGPT" plan usage. MemoryNet keeps its OWN login file; it never reads the
  old app's credential file.
Chat rounds are read-only (Codex in its read-only sandbox, Claude with read/search and web tools); change rounds and
maximum permissions give full access (see Connector.args). Without a project they run in a neutral empty work
folder that is not the memory container. Prompts go through stdin, never through files; the one exception is
Claude's system part (layers.py), too long for a command line, written to the call's own temporary folder and
removed with it.
"""
import base64
import json
import re
import os
import pathlib
import queue
import shutil
import subprocess
import tempfile
import threading
import time

from . import layers, claude_memory, connector_codex, connector_claude
from .connector_codex import CodexTools, codex_args, codex_parts, native_codex, CODEX_SYSTEM_MAX, CODEX_LINE_MAX
from .connector_claude import ClaudeTools, claude_args, _closing_text
from .connector_gpt import GPTConnector
from .paths import candidate_dirs, data_dir
from .progress import INBOX, INTERJECTION, ToolSafetyBlocked, claude_background, claude_safety_blocked, interjections
from .cli_tools import plugin_catalog, with_tools
from .quota import Quota

# Characters of Codex's whole command line, measured as Windows gets it (subprocess.list2cmdline; Windows allows 32767,
# the rest is margin). Found 2026-10-31: only the text was measured, but quoting escapes every quote again, so a text
# full of quotes could pass the check and still be too long. Longer: the recent chat moves into the message, before
# the user's line; what she knows stays the system part.
LABELS = {'codex': 'Codex', 'claude': 'Claude', 'gpt': 'GPT'}
from .gpt_tools import CHANGE_STEPS  # one insurance cap for every member's change round (the shared tool loop)
from .process_tree import kill_tree, spawn


def resolve(name):
    found = shutil.which(name)
    if found:
        return found
    for folder in candidate_dirs():
        for suffix in ('.exe', '.cmd', ''):
            p = folder / (name + suffix)
            if p.is_file():
                return str(p)
    return None


SHIMS = ('.cmd', '.bat', '.ps1')
# The official one-line Windows installers (checked 12-09): Claude Code -> ~/.local/bin, Codex -> its own folder on PATH.
INSTALLERS = {'claude': 'https://claude.ai/install.ps1', 'codex': 'https://chatgpt.com/codex/install.ps1'}
_CODEX_KEY_LOCK = threading.Lock()
CODEX_IMPORT_EXEC_LIMIT = 60 * 60


def _partial_text(lines):
    """The answer text in the JSON lines a CLI printed before it was ended: Claude's assistant messages and text
    pieces, Codex's agent messages. Best effort; anything unreadable is skipped."""
    whole, pieces = [], []
    for raw in lines:
        try:
            event = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if not isinstance(event, dict):
            continue
        if event.get('type') == 'assistant':  # Claude stream-json: a finished message
            for block in (event.get('message') or {}).get('content') or []:
                if isinstance(block, dict) and block.get('type') == 'text' and block.get('text'):
                    whole.append(block['text'])
        item = event.get('item') if event.get('type') == 'item.completed' else None
        if isinstance(item, dict) and item.get('type') == 'agent_message':  # Codex --json
            text = item.get('text')
            if isinstance(text, str) and text:
                whole.append(text)
        inner = event.get('event') if event.get('type') == 'stream_event' else None
        delta = (inner or {}).get('delta') or {}
        if delta.get('type') == 'text_delta' and delta.get('text'):
            pieces.append(delta['text'])
    return ('\n\n'.join(whole) or ''.join(pieces)).strip()


def _image_paths(images, folder):
    paths = []
    for i, (_name, raw, kind) in enumerate(images):
        path = pathlib.Path(folder) / f'image-{i + 1}.{kind}'
        path.write_bytes(raw)
        paths.append(path)
    return paths


def ps_quote(text):
    """A PowerShell single-quoted string: inside it only a quote is special, written twice. PowerShell takes the
    curly ‘ ’ ‚ ‛ for ' too, so a name like Claude’s would end the string as well."""
    return "'" + re.sub("(['‘’‚‛])", r'\1\1', str(text)) + "'"


def child_env():
    env = os.environ.copy()
    env['PATH'] = os.pathsep.join([env.get('PATH', '')] + [str(p) for p in candidate_dirs()])
    for k in ('OPENAI_API_KEY', 'CODEX_API_KEY', 'ANTHROPIC_API_KEY'):
        env.pop(k, None)  # subscription logins only; never fall back to paid API keys
    return env


def _ps_literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def cli_args(exe, args, stdin=True):
    """npm .cmd shims go through PowerShell so cmd.exe never interprets prompt characters."""
    if os.name == 'nt' and pathlib.Path(exe).suffix.lower() in ('.cmd', '.bat', '.ps1'):
        script = ('[Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)\n'
                  '[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)\n$OutputEncoding = [Console]::OutputEncoding\n'
                  + ('[Console]::In.ReadToEnd() | & ' if stdin else '& ') + _ps_literal(exe) + ' '
                  + ' '.join(_ps_literal(s) for s in args) + '\nexit $LASTEXITCODE')
        ps = shutil.which('powershell.exe') or r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
        return [ps, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-EncodedCommand',
                base64.b64encode(script.encode('utf-16le')).decode('ascii')]
    return [exe] + list(args)


def _kill(proc):
    """True when the CLI and its children are confirmed gone (kill_tree waits for them, with a time limit). In an
    import read also after the CLI itself ended: a child of it may still run and hold the output, and the retry must
    not go out beside it (review 12-04). Elsewhere what an ended CLI left running is left alone, as before."""
    from .gpt_tools import silence_only
    if proc.poll() is None or silence_only():
        return kill_tree(proc)
    return True


class CLIConnector(CodexTools, ClaudeTools):
    """Codex or Claude through its official CLI."""
    supports_project_routing = True
    supports_chat_session_images = True
    can_change_files = True
    can_run_commands = True
    records_work = True
    writes_bookmarks = True  # a real online model (chapters.Builder.write, fresh and with no memory)
    effort = ''
    build_timeout = 3600  # seconds for one round that changes the project ("开始制作")
    UNHEARD_AFTER = 10  # seconds after her answer for an interjection written to Claude to be replayed

    def __init__(self, provider, exe=None, model=None, timeout=900):
        if provider not in ('codex', 'claude'):
            raise ValueError(provider)
        self.provider, self.model, self.timeout = provider, model, timeout
        self.exe = exe
        self.quota = Quota()  # Shared by the shallow copies used for concurrent calls and tool sessions.
        # Measured 2026-10-27: Codex can draw with the user's ChatGPT plan (features.image_generation);
        # the ChatGPT sign-in used for GPT refuses image generation.
        self.can_draw = provider == 'codex'

    @property
    def label(self):
        return getattr(self, '_label', None) or LABELS[self.provider]

    @property
    def separates_chat_context(self):
        return self.provider == 'codex'

    @label.setter
    def label(self, value):  # a name the user gave it (names.py)
        self._label = value

    def installed(self):
        return bool(self.exe or resolve(self.provider))

    def executable(self):
        exe = self.exe or resolve(self.provider)
        if not exe:
            raise RuntimeError(f'未找到 {self.label} 命令行工具，请先安装并登录。')
        return exe

    def read_quota(self, timeout=25):
        """Query the official CLI control protocol without starting a thread or sending a user message."""
        exe = self.executable()
        codex = self.provider == 'codex'
        if codex:
            exe = native_codex(exe) or exe
            args = ['app-server']
        else:
            args = ['-p', '--input-format', 'stream-json', '--output-format', 'stream-json', '--verbose',
                    '--no-session-persistence', '--tools', '', '--strict-mcp-config', '--mcp-config',
                    '{"mcpServers":{}}', '--setting-sources', '', '--settings', '{"disableAllHooks":true}']
        proc = subprocess.Popen(cli_args(exe, args, stdin=False), cwd=self.workdir(), env=self.env(),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        from .local_model import _bind_to_us
        _bind_to_us(proc)
        incoming = queue.Queue()
        def read():
            try:
                for line in proc.stdout:
                    incoming.put(line)
            finally:
                incoming.put(None)
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        deadline = time.monotonic() + timeout
        def send(packet):
            proc.stdin.write((json.dumps(packet) + '\n').encode('utf-8'))
            proc.stdin.flush()
        def request(rid, body):
            send(dict(id=rid, **body) if codex else
                 {'type': 'control_request', 'request_id': str(rid), 'request': body})
            while True:
                raw = incoming.get(timeout=max(.001, deadline - time.monotonic()))
                if raw is None or time.monotonic() >= deadline:
                    raise RuntimeError('额度查询连接已关闭或超时')
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                response = event if codex else event.get('response', {})
                if not isinstance(response, dict) or response.get('id' if codex else 'request_id') != (rid if codex else str(rid)):
                    continue
                if response.get('error') or response.get('subtype') == 'error':
                    raise RuntimeError('命令行工具未能查询额度，请检查连接或更新工具')
                return response['result' if codex else 'response']
        try:
            request(1, {'method': 'initialize', 'params': {'clientInfo': {'name': 'leswi', 'version': '1'}, 'capabilities': {}}}
                    if codex else {'subtype': 'initialize'})
            if codex:
                send({'method': 'initialized'})
            return request(2, {'method': 'account/rateLimits/read'} if codex else
                           {'subtype': 'get_usage', 'skip_behaviors': True})
        finally:
            _kill(proc)
            reader.join(2)
            proc.stdin.close()
            proc.stdout.close()

    @property
    def by_key(self):
        return self.provider == 'codex' and not getattr(self, 'subscription_draw', False) and connector_codex.by_key()

    def env(self):
        """child_env, and Codex connected by key runs on her own Codex home (connector_codex.key_home)."""
        env = child_env()
        if self.by_key:
            env['CODEX_HOME'] = str(connector_codex.key_home())
        elif getattr(self, 'subscription_draw', False):
            env.setdefault('CODEX_HOME', str(pathlib.Path.home() / '.codex'))
        return env

    def login_with_key(self, key):
        """Codex by an OpenAI API key, through her own `codex login --with-api-key`: the key goes in on stdin, Codex
        keeps it in her own home only after her default model replies. The caller checks the model list first."""
        if self.provider != 'codex':
            raise ValueError(self.provider)
        key = (key or '').strip()
        if len(key) < 8 or any(c.isspace() for c in key):
            raise ValueError('密钥格式不对。')
        with _CODEX_KEY_LOCK:
            self._login_with_key(key)

    def _login_with_key(self, key):
        exe = self.executable()
        home = connector_codex.key_home()
        # Stage the key beside the live home so a failed login or trial leaves the current connection in place.
        new, old = home.with_name(home.name + '.new'), home.with_name(home.name + '.old')
        shutil.rmtree(new, ignore_errors=True)
        new.mkdir(parents=True)
        env = child_env()
        env['CODEX_HOME'] = str(new)
        try:
            run = dict(capture_output=True, env=env, cwd=self.workdir(),
                       creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            r = subprocess.run(cli_args(exe, ['login', '--with-api-key']), input=key.encode('utf-8'), timeout=60, **run)
            if r.returncode or not (new / 'auth.json').is_file():
                said = (r.stdout + r.stderr).decode('utf-8', 'replace').replace(key, '***').strip()[-300:]
                raise RuntimeError('Codex 没有收下这个密钥，原来的登录没动' + (f'：{said}' if said else '。'))
            # The window resets model pins on a connection change, so probe the CLI's default with no chat context.
            probe = ['-a', 'never', 'exec', '--ephemeral', '--skip-git-repo-check', '--sandbox', 'read-only',
                     '--disable', 'shell_tool', '--disable', 'unified_exec', '--disable', 'plugins',
                     '-c', "web_search='disabled'", '--json', '--', '-']
            failure = 'Codex 试发一句话没有成功，原来的登录没动。请检查网络、模型权限和 API 额度后再试。'
            try:
                r = subprocess.run(cli_args(exe, probe), input=b'Reply with hi only.', timeout=30, **run)
            except (OSError, subprocess.TimeoutExpired):
                raise RuntimeError(failure) from None
            if r.returncode or not _partial_text(r.stdout.splitlines()):
                raise RuntimeError(failure)
            shutil.rmtree(old, ignore_errors=True)
            if home.exists():
                try:
                    home.rename(old)
                except OSError:
                    raise RuntimeError('原来的密钥文件正被 Codex 占用，没换成。等她忙完再试，原来的登录没动。') from None
            try:
                new.rename(home)
            except OSError:
                if old.exists():
                    old.rename(home)
                raise RuntimeError('新密钥没换上，原来的登录没动。') from None
            shutil.rmtree(old, ignore_errors=True)
        finally:
            shutil.rmtree(new, ignore_errors=True)

    def forget_key(self):
        """Back to the user's own Codex login: her key home goes, with the key in it."""
        with _CODEX_KEY_LOCK:
            shutil.rmtree(connector_codex.key_home(), ignore_errors=True)
            if connector_codex.by_key():
                raise RuntimeError('密钥文件删不掉，可能 Codex 正在用。等她忙完再试。')

    @staticmethod
    def chat_folder():
        """Where a chat round with no project reads from (user 2026-11-17: plain chat may read files too, read-only):
        empty, never the container or a project; anything else she reads by its absolute path."""
        p = data_dir() / 'work' / 'chat'
        p.mkdir(parents=True, exist_ok=True)
        return p

    def workdir(self):
        # Neutral, empty folder: never the container, never a project (phase 3 is chat only).
        p = data_dir() / 'work' / self.provider
        p.mkdir(parents=True, exist_ok=True)
        return p

    # Change mode (phase 4C), only in a round where the user said to go ahead:
    # - Codex runs with full access as the user. Measured: its Windows "workspace-write" sandbox rewrites the
    #   project folder's permissions (removes the user, disables inheritance) and the files it creates are owned
    #   by a sandbox account the user cannot read. User decision: full access while changing, read-only otherwise.
    # - Claude may read/edit/write files and run commands; with her maximum permissions on (max_power, set from
    #   power.json by the group chat) every tool, no confirmations.
    # Both run with the project as working folder; temp output stays in MemoryNet's folder.
    # That folder is a soft boundary (user decision 2026-11-02, #76 option A): commands start there and the checkpoint
    # covers it, but full access is not confined to it; a write elsewhere is not stopped and cannot be rolled back.
    CLAUDE_EDIT_TOOLS = 'Read,Edit,Write,Glob,Grep'
    CLAUDE_WEB_TOOLS = 'WebSearch,WebFetch'
    CLAUDE_READ_TOOLS = 'Read,Glob,Grep'
    max_power = False

    can_read_project = True  # in chat rounds: read-only access to the bound project, so work done by one member reaches the others

    memory_per_call = True

    @property
    def native_memory(self):
        return not getattr(self, 'plain', False)

    @property
    def streams(self):
        """Claude streams JSON and native Codex sends deltas over app-server. Text-only Codex exec has no deltas."""
        return self.provider == 'claude' or (self.provider == 'codex' and not getattr(self, 'text_only', False))


    def args(self, output, write=False, image_paths=(), draw=False, read=None, stream=False, system=None, live=False, app_server=False, guarded=False):
        if self.provider == 'codex':
            return codex_args(self, output, write, image_paths, draw, read, stream, system, app_server=app_server)
        return claude_args(self, output, write, image_paths, draw, read, stream, system, live=live, guarded=guarded)


    @property
    def billing(self):  # the user's plan pays, or her API key per call (usage_ledger.py)
        return 'api' if self.by_key else 'subscription'


    def receipt_of(self, out, err):
        family = connector_codex if self.provider == 'codex' else connector_claude
        return family.receipt(self, out, err)

    def send(self, prompt, cancelled=None, project=None, images=(), drawn=None, read=None, progress=None, on_text=None, collected=None,
             usage=None, journal=None, tool_session=None, *, chat_session=None, project_gate=None, on_drawn=None):
        if chat_session is not None:
            return chat_session.send_turn(prompt, cancelled or threading.Event(), read=read, progress=progress,
                                          on_text=on_text, collected=collected, usage=usage, journal=journal,
                                          tool_session=tool_session, images=images, project_gate=project_gate, on_drawn=on_drawn)
        if project_gate is not None:
            raise RuntimeError('此连接无法安全检查动手权限，本轮已停止。')
        local = with_tools(self, tool_session, draw=drawn is not None, forked=getattr(prompt, 'forked', False))
        try:
            return local._send(prompt, cancelled, project, images, drawn, read, progress, on_text, collected, usage, journal, on_drawn)
        finally:
            if local is not self:
                self.last_model = getattr(local, 'last_model', None)

    def _send(self, prompt, cancelled=None, project=None, images=(), drawn=None, read=None, progress=None, on_text=None, collected=None,
              usage=None, journal=None, on_drawn=None):
        """project=None: chat only, in a neutral folder. project=<folder>: change mode inside that folder.
        images: [(name, bytes, 'png'|'jpg')]; temporary copies live only for this call.
        drawn: a list to receive the pictures Codex draws ([(name, bytes, kind)]); switches drawing on.
        collected: receive chat-tool pictures without switching to drawing mode.
        on_text: answer pieces from the connector's live text events.
        usage: called (receipt, model) once when the CLI finished (usage_ledger.py)."""
        cancelled = cancelled or threading.Event()
        streaming = bool(on_text) and self.streams
        from .gpt_tools import silence_only, watch
        # Codex exec can be silent until it writes the final file. Set the backstop before spawning, and keep it
        # while the reader drains and the child job closes. Codex app-server still reports live events.
        import_exec = silence_only() and self.provider == 'codex' and getattr(self, 'text_only', False)
        if import_exec:
            watch(cancelled).silence_limit = CODEX_IMPORT_EXEC_LIMIT
        # an import read is judged by silence: Claude's text has to come in pieces, not all at the end (review 12-04)
        native_stream = streaming or journal is not None or silence_only()
        claude_idle_timeout = self.provider == 'claude' and not project and not silence_only()
        exe = self.executable()
        cwd = pathlib.Path(project) if project else self.workdir()
        if read and not project and self.provider == 'codex':
            cwd = pathlib.Path(read)  # its read-only sandbox reads the project from inside; nothing can be written
        draw = drawn is not None and self.can_draw
        with tempfile.TemporaryDirectory(prefix='mn-', dir=self.workdir(), ignore_cleanup_errors=True) as tmp:
            if draw:
                cwd = pathlib.Path(tmp) / 'draw'  # empty: only the pictures will be in it
                cwd.mkdir()
            output = pathlib.Path(tmp) / 'last.txt'
            paths = _image_paths(images, tmp)
            # Version 0.2 (user 2026-10-31: "醒来就记得"): what she knows and where we are go in as the system part;
            # the message is the user's line alone. Drawing rounds too.
            layered = isinstance(prompt, layers.Layered)
            system, message = prompt.cli_parts() if layered else ('', prompt)
            env = self.env()
            configured = self
            if not draw and not getattr(self, 'text_only', False):
                from . import mcp_list
                configured = plugin_catalog(self, tmp)
                env.update(mcp_list.secret_env(mcp_list.for_request(configured)))
            family =connector_codex if self.provider == 'codex' else connector_claude
            exe, system, message = family.prepare(self, prompt, layered, system, message, exe, tmp, output, paths,
                                                  images, project, read, draw, native_stream, env)
            # Only exec can ignore the user's MCP configuration while keeping the existing login.
            if self.provider == 'codex' and not getattr(self, 'text_only', False):
                try:
                    return connector_codex.app_send(configured, exe, system, message, output, cwd, paths, draw, drawn,
                                                    collected, bool(project), env, cancelled, progress,
                                                    on_text if streaming else None, usage, journal,
                                                    cli_args, _kill, _partial_text, on_drawn=on_drawn,
                                                    sample=(prompt, images) if layered and (prompt.sample_at is not None or prompt.codex_prefix) else None)
                finally:
                    self.last_model = getattr(configured, 'last_model', None)
            if self.provider == 'claude' and getattr(self, 'managed_memory', False):
                from copy import copy
                configured = copy(configured)
                claude_memory.prepare(configured, exe, cli_args, env, draw=draw)
            # The user's interjections reach Claude before her next step (user 2026-11-13). Not through the .cmd
            # wrapper, which reads all of stdin before the CLI starts; not while drawing.
            inbox = INBOX.get() if self.provider == 'claude' and not draw else None
            if inbox is not None and os.name == 'nt' and pathlib.Path(exe).suffix.lower() in ('.cmd', '.bat', '.ps1'):
                inbox = None
            live = inbox is not None
            if live and not images:
                message = self.claude_message(message, ())
            stdin = message
            since = time.time()
            flags = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
            # It ends when Leswi ends, however Leswi ends (found 2026-10-31: a CLI still answering, or writing a
            # bookmark, kept running after the window was closed). The same job as the local model's server, joined
            # by spawn before the CLI's own job (review 12-04: joined after, it failed once the job had members).
            from .local_model import _bind_to_us
            proc = spawn(cli_args(exe, configured.args(output, write=bool(project), image_paths=paths, draw=draw,
                                                            read=None if project else read, stream=native_stream, system=system or None,
                                                            live=live)),
                                    bind=_bind_to_us, cwd=cwd, env=env,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **flags)
            result = {}
            # live: written interjections by id -> their text, until the CLI replays them (then she has them).
            # result_at: she answered while words written to her were not replayed yet (they start one more turn).
            feed = {'lock': threading.Lock(), 'primed': threading.Event(), 'open': True, 'sent': {},
                    'result_at': None, 'background': set()}

            def close_input():
                with feed['lock']:
                    if feed['open']:
                        feed['open'] = False
                        try:
                            proc.stdin.close()
                        except OSError:
                            pass

            def heard(event):
                said = self.replayed_text(event)
                with feed['lock']:
                    job, state = claude_background(event)
                    if job and state == 'running':
                        feed['background'].add(job)
                    elif job:
                        feed['background'].discard(job)
                        if feed['result_at'] is not None:
                            feed['result_at'] = time.monotonic()
                    got = [rid for rid, text in feed['sent'].items() if said is not None and text == said][:1]
                    for rid in got:
                        feed['sent'][rid] = None
                    if got:
                        feed['result_at'] = None
                if got:
                    try:
                        inbox.delivered(got)
                    except Exception:
                        pass  # the record never stops her work
                if event.get('type') == 'result':
                    with feed['lock']:
                        waiting = feed['background'] or any(t is not None for t in feed['sent'].values())
                        feed['result_at'] = time.monotonic() if waiting else None
                    if not waiting:
                        close_input()

            def offer():
                if not feed['primed'].is_set():
                    return
                try:
                    waiting = interjections(inbox, set(feed['sent']))
                except Exception:
                    return
                with feed['lock']:
                    for rid, said, pictures in waiting:
                        if not feed['open']:
                            break  # she has finished: it goes after the round, as before
                        text = INTERJECTION + said
                        try:
                            proc.stdin.write(self.claude_message(text, pictures).encode('utf-8'))
                            proc.stdin.flush()
                        except (BrokenPipeError, OSError):
                            feed['open'] = False
                            break
                        feed['sent'][rid] = text + ''.join('图片：' + name for name, _, _ in pictures)
                        if offered := getattr(inbox, 'offered', None):
                            offered(rid)

            def communicate():
                # Always read line by line (review 11-13): a CLI that ended while a program it started holds the
                # pipe is let go after STALL_AFTER_EXIT, and only lines already read survive that.
                errors = []
                def read_errors():
                    with proc.stderr:
                        errors.append(proc.stderr.read())
                stderr = threading.Thread(target=read_errors, daemon=True)
                stderr.start()
                def write_input():
                    try:
                        proc.stdin.write(stdin.encode('utf-8'))
                        if live:
                            proc.stdin.flush()
                            feed['primed'].set()
                        else:
                            proc.stdin.close()
                    except (BrokenPipeError, OSError):
                        pass
                threading.Thread(target=write_input, daemon=True).start()
                lines = result['lines'] = []  # shared, so a timed-out round still has what she wrote so far
                from .gpt_tools import beat
                with proc.stdout:
                    for line in proc.stdout:
                        lines.append(line)
                        beat(cancelled)  # an import read counts silence from the last line, not from the start
                        try:
                            event = json.loads(line)
                            if self.provider == 'claude' and claude_safety_blocked(event):
                                result['safety_blocked'] = True
                            if claude_idle_timeout and connector_claude.progress_event(event):
                                result['last_activity'] = time.monotonic()
                            if event.get('type') == 'rate_limit_event' and isinstance(event.get('rate_limit_info'), dict):
                                self.quota.claude(event['rate_limit_info'])
                            if live:
                                heard(event)
                            if streaming:
                                piece = self.text_delta(event)
                                if piece:
                                    on_text(piece)
                            if progress:
                                activity = self.activity(event)
                                if activity:
                                    progress(activity)
                        except (ValueError, TypeError, AttributeError):
                            pass
                        # Deliver live activity before storage can wait on another database writer.
                        if journal:
                            try:
                                journal.event(self.provider, line.decode('utf-8', 'replace').rstrip('\r\n'))
                            except Exception as exc:
                                result['journal_error'] = exc
                                _kill(proc)
                                break
                        if result.get('safety_blocked'):
                            _kill(proc)
                            break
                stderr.join()
                proc.wait()
                result.update(out=b''.join(lines), err=b''.join(errors))
            reader = threading.Thread(target=communicate, daemon=True)
            reader.start()
            started = time.monotonic()
            # Changing a project may run long (user decision 2026-10-28: a real round took 12 of the 15 minutes);
            # Ordinary Claude chat extends the shorter deadline only while the model or its tools are active.
            limit = max(self.timeout, self.build_timeout) if project else self.timeout
            if project and getattr(self, 'max_power', False):
                limit = float('inf')  # maximum permissions: no clock on the work (user 2026-11-06); stop still ends it
            told = []

            def tell():
                """The CLI started, so the call went out: one receipt, whatever it printed (review of 73: stopped,
                timed-out and failed calls were missing from the ledger)."""
                if usage is not None and not told:
                    told.append(True)
                    usage(*self.receipt_of(result.get('out', b'').decode('utf-8', 'replace'),
                                           result.get('err', b'').decode('utf-8', 'replace')))
            from .gpt_tools import STALL_AFTER_EXIT, left_running
            if silence_only():
                limit = CODEX_IMPORT_EXEC_LIMIT if import_exec else float('inf')
            hard_limit = max(limit, self.build_timeout) if claude_idle_timeout else limit
            hard_deadline = started + hard_limit
            ended = None
            asked = 0.0
            try:
                while reader.is_alive():
                    reader.join(.2)
                    if cancelled.is_set():
                        raise RuntimeError('已停止。')
                    if live and time.monotonic() - asked >= 1:
                        asked = time.monotonic()
                        offer()
                        # Not replayed soon after her answer: the CLI did not take it; it goes after the round.
                        if (not feed['background'] and feed['result_at'] is not None
                                and time.monotonic() - feed['result_at'] >= self.UNHEARD_AFTER):
                            close_input()
                    now = time.monotonic()
                    if now > min(hard_deadline, result.get('last_activity', started) + limit):
                        elapsed = hard_limit if now > hard_deadline else limit
                        raise TimeoutError(f'{self.label} 超时（{elapsed // 60:g} 分钟）。')
                    # The CLI has ended but its output never closes (a program it started still holds the pipe):
                    # what it wrote is all there is, so the round goes on with it instead of waiting forever.
                    if proc.poll() is None:
                        continue
                    ended = ended or time.monotonic()
                    if reader.is_alive() and time.monotonic() - ended >= STALL_AFTER_EXIT:
                        lines = list(result.get('lines', ()))
                        result.setdefault('out', b''.join(lines))
                        result.setdefault('err', b'')
                        if journal:
                            try:
                                journal.append('卡住', {'步骤': '等命令行结果', '分钟': max(1, round((time.monotonic() - started) / 60)),
                                                       '第几次': 1, '处理': '程序已结束，按它已写出的内容接着做'})
                            except Exception:
                                pass
                        break
            except BaseException as exc:
                if not _kill(proc):
                    left_running(cancelled)  # a retry of an import read must not start beside it
                reader.join(2)  # what it printed before it was ended, if the reader gets it in time
                tell()
                if isinstance(exc, TimeoutError):
                    # 2026-11-06: everything she had written was thrown away; keep her words for the report.
                    said = _partial_text(list(result.get('lines', ())))
                    raise RuntimeError(str(exc) + (f'超时前她写到：\n{said[-2000:]}' if said else '')) from None
                raise
            finally:
                if not _kill(proc):
                    left_running(cancelled)
            out = result.get('out', b'').decode('utf-8', 'replace')
            err = result.get('err', b'').decode('utf-8', 'replace')
            tell()
            if result.get('safety_blocked'):
                raise ToolSafetyBlocked()
            if result.get('journal_error'):
                raise RuntimeError('工作过程没有存好，已停止本轮：' + str(result['journal_error']))
            if proc.returncode:
                if journal:
                    journal.append('官方程序错误输出', private=err)
                    raise RuntimeError(f'{self.label} 调用失败（退出码 {proc.returncode}），过程已留在本轮记录。')
                raise RuntimeError(f'{self.label} 调用失败（退出码 {proc.returncode}）：' + (err.strip() or out.strip())[-800:])
            text = family.answer(self, out, err, output, cwd, draw, drawn, collected, since)
        if not text.strip():
            raise RuntimeError(f'{self.label} 返回了空回复。')
        return text

    @staticmethod
    def activity(event):
        """Describe only observed tool activity, never the command or its private contents."""
        if event.get('type') == 'assistant':
            blocks = (event.get('message') or {}).get('content') or []
            names = [b.get('name', '') for b in blocks if isinstance(b, dict) and b.get('type') == 'tool_use']
            name = names[-1] if names else ''
            if name in ('Read', 'Glob', 'Grep'):
                return '查看项目文件'
            if name in ('Edit', 'Write', 'MultiEdit'):
                return '修改项目文件'
            if name in ('Bash', 'PowerShell'):
                return '运行命令'
            return '使用工具' if name else None
        if event.get('type') in ('item.started', 'item.completed'):
            item = event.get('item') or {}
            if item.get('type') == 'command_execution' and event['type'] == 'item.started':
                return '运行命令'
            if item.get('type') == 'file_change' and event['type'] == 'item.completed':
                return '修改项目文件'
        return None


    def status(self):
        exe = self.exe or resolve(self.provider)
        if not exe:
            return False, '未安装'
        args = ['login', 'status'] if self.provider == 'codex' else ['auth', 'status']
        try:
            r = subprocess.run(cli_args(exe, args, stdin=False), capture_output=True, timeout=30, env=self.env(), cwd=self.workdir(),
                               creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            text = (r.stdout + r.stderr).decode('utf-8', 'replace').strip()
            self.last_status_raw = f'退出码 {r.returncode}：{text[:300]}'  # for status.log when it says "not logged in"
            try:  # `claude auth status` answers in JSON
                info = json.loads(r.stdout)
                if isinstance(info, dict) and 'loggedIn' in info:
                    account = info.get('account') if isinstance(info.get('account'), dict) else {}
                    who = info.get('email') or account.get('email', '')
                    return bool(info['loggedIn']), ('已登录' + (' · ' + who if who else '')) if info['loggedIn'] else '未登录'
            except ValueError:
                pass
            return r.returncode == 0, self.status_text(r.returncode == 0, text)
        except Exception as exc:
            return False, str(exc)[:120]

    @staticmethod
    def status_text(ok, text):
        """The CLIs answer in English (e.g. "Logged in using ChatGPT"); the window speaks Chinese."""
        low = text.lower()
        if not ok or 'not logged in' in low:
            return '未登录'
        how = ' · ChatGPT 账号' if 'chatgpt' in low else (' · API 密钥' if 'api key' in low else '')
        return '已登录' + how

    def login(self):
        """Open a visible console with the official login command; the user completes it there. Not installed yet
        (user 12-09: install it at sign-in, no other button): the same window runs the official installer first, then
        the login. Returns that window's process when it installs, so the sign-in can follow the install."""
        args = ['login'] if self.provider == 'codex' else ['auth', 'login']
        if not self.installed() and os.name == 'nt':
            # The installers add their folder to the user PATH (and paths.candidate_dirs looks there); this window
            # has the old PATH, so it is read again before logging in. The installer runs in its own PowerShell: an
            # `exit` in it must not close this window before the login. Codex's installer ends asking "Start Codex
            # now?" (Codex 12-09: unanswered, the login never came); CODEX_NON_INTERACTIVE skips it. Not installed
            # after all (no network, a 503): no login, the window says so and closes, which is how Leswi hears it.
            # The installer's end leaves a file behind: only then is a new install safe (Codex 12-09: the command on
            # disk, or 15 minutes, let "sign in again" open a second installer beside a running one).
            quiet = "$env:CODEX_NON_INTERACTIVE = '1'; " if self.provider == 'codex' else ''
            ended = os.path.join(tempfile.gettempdir(), f'leswi-install-{self.provider}-{os.getpid()}-{time.time_ns()}.done')
            script = (f"{quiet}powershell -NoProfile -ExecutionPolicy Bypass -Command \"irm {INSTALLERS[self.provider]} | iex\"; "
                      f"New-Item -ItemType File -Force -Path {ps_quote(ended)} | Out-Null; "
                      "Remove-Item Env:CODEX_NON_INTERACTIVE -ErrorAction SilentlyContinue; "
                      "$env:Path = [Environment]::GetEnvironmentVariable('Path','User') + ';' + "
                      "[Environment]::GetEnvironmentVariable('Path','Machine') + ';' + "
                      "\"$env:USERPROFILE\\.local\\bin;$env:LOCALAPPDATA\\Programs\\OpenAI\\Codex\\bin\"; "
                      f"if (Get-Command {self.provider} -ErrorAction SilentlyContinue) {{ & {self.provider} {' '.join(args)} }} "
                      # a name the user gave may hold a ' (Codex 12-09: the whole script failed to parse)
                      f"else {{ Write-Host ''; Write-Host {ps_quote(self.label + ' 没有装好，回 Leswi 点「重新登录」再试。这个窗口 20 秒后关闭。')}; "
                      "Start-Sleep 20; exit 1 }")
            window = subprocess.Popen(['powershell.exe', '-NoExit', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', script],
                                      creationflags=subprocess.CREATE_NEW_CONSOLE, env=child_env())
            done = []

            def installing():  # the end file is read once and removed, the temp folder keeps nothing
                if not done and os.path.exists(ended):
                    done.append(True)
                    try:
                        os.remove(ended)
                    except OSError:
                        pass
                return not done
            window.installing = installing
            return window
        exe = self.executable()
        if os.name == 'nt':
            subprocess.Popen(['cmd.exe', '/k', exe, *args], creationflags=subprocess.CREATE_NEW_CONSOLE, env=child_env())
        else:
            subprocess.Popen([exe, *args], env=child_env())


def default_members():
    return {'codex': CLIConnector('codex'), 'claude': CLIConnector('claude'), 'gpt': GPTConnector()}
