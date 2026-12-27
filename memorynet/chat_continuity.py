"""Short-lived, in-memory CLI sessions for ordinary chat."""
from contextlib import contextmanager, nullcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time

from . import chapters, claude_memory, connector_claude, connector_codex, connectors, lane_background, lanes, mcp_list, startnotes
from .cli_tools import plugin_catalog, with_tools
from .codex_guard import ShellGate, literal_local_path
from .connectors import CLIConnector, _kill
from .local_model import _bind_to_us
from .memory_channel import DENIED
from .memory_tools import ROUNDS
from .model_choices import effort
from .process_tree import kill_tree, spawn
from .progress import INBOX, INTERJECTION, ToolSafetyBlocked, claude_background, claude_safety_blocked, interjections

IDLE_SECONDS = 120
MAX_TURNS = 8
MAX_IDLE = 4
BACKGROUND_FOLLOWUP_IDLE = 30
COUNTERS = ('input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens', 'output_tokens')


class Unavailable(Exception):
    """The input was not sent, so the ordinary one-shot path can take over."""


def bookmark_parts(prompt):
    if not prompt.bookmark_groups or not prompt.delivery_span:
        return '', {}
    start, end = prompt.delivery_span
    prefix = '\n\n'.join(heading + '\n' + '\n'.join(entries.values()) for heading, entries in prompt.bookmark_groups)
    if not prompt.opening[start:end].startswith(prefix):
        return '', {}
    return prefix, {number: text for _heading, entries in prompt.bookmark_groups for number, text in entries.items()}


def incremental(prompt, seen, known, previous_project=None):
    """Remove material already delivered by this session."""
    recent = [line for line in prompt.recent if getattr(line, 'original', None) not in seen]
    prefix, books = bookmark_parts(prompt)
    opening, delivery = prompt.opening, prompt.delivery_span
    previous_project = previous_project or {}
    edits = []
    trim_opening = False
    if books:
        start, end = delivery
        blocks, current = [], []
        for heading, entries in prompt.bookmark_groups:
            if heading in (lane_background.INTRO, lane_background.INTRO_EN):
                # A live bookmark may have been opened since this historical copy was first shown.
                changed = [text for n, text in entries.items() if known.get(n) != text]
                if changed:
                    blocks.append(heading + '\n' + '\n'.join(changed))
                continue
            for number, text in entries.items():
                current.append(f'第 {number} 章')
                if known.get(number) != text:
                    blocks.append((f'第 {number} 章书签更新，以本轮为准。\n' if number in known else '') + text)
        if current:
            blocks.insert(0, '[本轮相关] ' + '、'.join(current))
        material = '\n\n'.join(blocks) + opening[start + len(prefix):end]
        edits.append((start, end, material))
        delivery = (start, start + len(material))
    for name, start, end in prompt.project_spans:
        if previous_project.get(name) != opening[start:end]:
            continue
        # Remove the preceding break, or trim the leading break after all edits.
        trim_opening |= start == 0
        if start and opening[start - 2:start] == '\n\n':
            start -= 2
        edits.append((start, end, ''))
        if delivery and end <= prompt.delivery_span[0]:
            delivery = tuple(offset - (end - start) for offset in delivery)
    for start, end, replacement in sorted(edits, reverse=True):
        opening = opening[:start] + replacement + opening[end:]
    if trim_opening and opening.startswith('\n\n'):
        opening = opening[2:]
        if delivery:
            delivery = tuple(offset - 2 for offset in delivery)
    # A round asking several members sends the list in full but untracked; 无 is only for a list that went away.
    if (previous_project.get('start_notes') not in (None, startnotes.EMPTY)
            and not any(name == 'start_notes' for name, _, _ in prompt.project_spans)
            and startnotes.HEADING not in prompt.opening):
        clear = startnotes.EMPTY + '\n\n'
        opening = clear + opening if opening else startnotes.EMPTY
        if delivery:
            delivery = tuple(offset + len(clear) for offset in delivery)
    return prompt._with(recent=recent, opening=opening, delivery_span=delivery, project_spans=())


class TurnBinding:
    """The CLI keeps a tool endpoint; only the current turn can use it."""
    def __init__(self, memory):
        self.tools, self.current = memory.tools, None
        self.token = ROUNDS.register(self)
        server = memory.mcp_config['leswi-memory']
        self.mcp_config = {'leswi-memory': dict(server, env=dict(server['env'], LESWI_MEMORY_TOKEN=self.token))}

    @property
    def closed(self):
        return self.current is None

    @contextmanager
    def bind(self, memory):
        self.current = memory
        try:
            yield
        finally:
            self.current = None

    def run(self, name, arguments):
        turn = self.current
        if turn is None or turn.closed:
            return DENIED
        result = turn.run(name, arguments)
        return result if self.current is turn and not turn.closed else DENIED

    def close(self):
        self.current = None


class Sessions:
    def __init__(self):
        self.lock, self.idle, self.closed = threading.Lock(), {}, False

    def take(self, scope):
        with self.lock:
            item = self.idle.pop(scope, None)
        if item:
            session, timer = item
            timer.cancel()
            return session
        return None

    def put(self, scope, session):
        def expire():
            with self.lock:
                if self.idle.get(scope) != (session, timer):
                    return
                del self.idle[scope]
            session.close()

        timer = threading.Timer(IDLE_SECONDS, expire)
        timer.daemon = True
        with self.lock:
            if not self.closed:
                evicted = [self.idle.pop(scope)] if scope in self.idle else []
                if len(self.idle) >= MAX_IDLE:
                    evicted.append(self.idle.pop(next(iter(self.idle))))
                self.idle[scope] = (session, timer)
                timer.start()
            else:
                evicted = [(session, timer)]
        for previous, alarm in evicted:
            alarm.cancel()
            previous.close()

    def discard(self, scope):
        session = self.take(scope)
        if session:
            session.close()

    def close(self):
        with self.lock:
            self.closed = True
            idle, self.idle = self.idle, {}
        for session, timer in idle.values():
            timer.cancel()
            session.close()


class Session:
    def __init__(self, base, memory, executable, read, system, env, signature, guarded=False, *, deny_changes=False):
        self.base, self.signature = base, signature
        self.guarded = guarded
        self.background_gate = self.memory_dir = None
        self.seen, self.books, self.events = set(), {}, queue.Queue()
        self.project_material = {}
        self.user_id = self.turns = self.generation = self.completed_generation = 0
        self.cost = 0
        self.session_id = None
        self.binding = TurnBinding(memory) if memory else None
        self.folder = self.process = None
        try:
            self.folder = tempfile.TemporaryDirectory(prefix='mn-claude-chat-', dir=base.workdir(), ignore_cleanup_errors=True)
            root = Path(self.folder.name)
            path = root / 'system.txt'
            path.write_text(system, encoding='utf-8')
            configured = plugin_catalog(with_tools(base, self.binding, forked=deny_changes), root)
            env.update(mcp_list.secret_env(mcp_list.for_request(configured)))
            if getattr(configured, 'managed_memory', False):
                claude_memory.prepare(configured, executable, connectors.cli_args, env)
            if deny_changes:
                # Require confirmation even if a tool would normally auto-allow. Both the
                # PreToolUse hook and every stdio permission request unconditionally decline.
                settings = json.loads(getattr(configured, 'claude_memory_settings', None) or '{}')
                settings['autoMemoryEnabled'] = False
                permissions = settings.setdefault('permissions', {})
                permissions.setdefault('ask', []).extend(['Write', 'Edit', 'Bash', 'PowerShell'])
                configured.claude_memory_settings = json.dumps(settings)
            memory_settings = json.loads(getattr(configured, 'claude_memory_settings', None) or '{}')
            if memory_settings.get('autoMemoryEnabled') and memory_settings.get('autoMemoryDirectory'):
                self.memory_dir = Path(memory_settings['autoMemoryDirectory']).resolve()
            argv = configured.args(root / 'last.txt', read=read, stream=True, system=path, live=True, guarded=guarded)
            flags = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
            self.process = spawn(connectors.cli_args(executable, argv, stdin=False), bind=_bind_to_us,
                                 cwd=base.workdir(), env=env, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **flags)
            self.reader = threading.Thread(target=self._read, daemon=True)
            self.reader.start()
            if self.guarded:
                self._packet({'type': 'control_request', 'request_id': 'project_guard', 'request': {
                    'subtype': 'initialize', 'hooks': {'PreToolUse': [
                        {'matcher': 'Write|Edit|Bash|PowerShell', 'hookCallbackIds': ['project_guard'], 'timeout': 120}]}}})
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.binding:
            ROUNDS.close(self.binding.token)
        problem = ''
        if self.process:
            if self.background_gate:
                # The CLI can exit first. Its job still owns every descendant, including orphaned shells.
                try:
                    stopped = kill_tree(self.process)
                except OSError:
                    stopped = False
                if not stopped:
                    problem = self.background_gate.problem = '无法确认后台命令已全部停止，本轮未建立改后存档。'
            else:
                _kill(self.process)
            self.process.stdin.close()
            if reader := getattr(self, 'reader', None):
                reader.join(2)
        if self.folder:
            self.folder.cleanup()
        if problem:
            raise RuntimeError(problem)

    def _read(self):
        try:
            with self.process.stdout:
                for raw in self.process.stdout:
                    try:
                        event = json.loads(raw)
                    except ValueError:
                        continue
                    if event.get('type') == 'system' and event.get('subtype') == 'compact_boundary':
                        self.generation += 1
                    self.events.put((raw, event))
        finally:
            self.events.put((b'', None))

    def require_guard(self, cancelled):
        # A worker must not see its input until the CLI acknowledges the host guard.
        deadline = time.monotonic() + min(30, self.base.timeout)
        while not cancelled.is_set() and time.monotonic() < deadline:
            try:
                _, event = self.events.get(timeout=.1)
            except queue.Empty:
                continue
            if not event or event.get('type') not in ('system', 'control_response'):
                break
            response = event.get('response') or {}
            if response.get('request_id') == 'project_guard':
                if response.get('subtype') == 'success':
                    return
                break
        raise RuntimeError('已停止。' if cancelled.is_set() else '未确认只读权限检查，未发送任务。')

    def _write(self, message, images=()):
        self.process.stdin.write(self.base.claude_message(message, images).encode('utf-8'))
        self.process.stdin.flush()

    def _packet(self, event):
        self.process.stdin.write((json.dumps(event, ensure_ascii=False) + '\n').encode('utf-8'))
        self.process.stdin.flush()

    def _own_memory(self, hook):
        inputs = hook.get('tool_input') if isinstance(hook, dict) else None
        if not getattr(self, 'memory_dir', None) or hook.get('tool_name') not in ('Write', 'Edit') or not isinstance(inputs, dict):
            return False
        path = literal_local_path(inputs.get('file_path'))
        try:
            return bool(path) and path.suffix.lower() == '.md' and path == path.resolve() \
                and path.parent == self.memory_dir
        except (OSError, RuntimeError, ValueError):
            return False

    def _control(self, event, gate):
        request = event.get('request') or {}
        subtype = request.get('subtype')
        launched = None
        if subtype == 'hook_callback' and request.get('callback_id') == 'project_guard':
            updated = {}
            hook = request.get('input') or {}
            inputs = hook.get('tool_input') if isinstance(hook, dict) else None
            ident = request.get('tool_use_id') or (hook.get('tool_use_id') if isinstance(hook, dict) else None)
            if (isinstance(inputs, dict) and inputs.get('run_in_background') is True
                    and hook.get('tool_name') in ('Bash', 'PowerShell') and isinstance(ident, str) and ident
                    and getattr(getattr(self, 'process', None), '_leswi_job', None)):
                reason = gate.claude_tool(hook, updated, managed=True)
                if not reason and gate.state is not None:
                    self.background_gate = gate
                    launched = ident
            elif self._own_memory(hook):
                # The member's own memory folder sits in app data, outside every project (user 2026-12-22: "我本来想把
                # 这条记进长期记忆，但软件拦下了项目外的写入"); it needs no project checkpoint or write card.
                reason = ''
            else:
                reason = gate.claude_tool(hook, updated)
            result = {'hookSpecificOutput': {'hookEventName': 'PreToolUse',
                                             'permissionDecision': 'deny' if reason else 'allow',
                                             'permissionDecisionReason': reason or 'Leswi 已检查权限和存档。'}}
            if updated and not reason:
                result['hookSpecificOutput']['updatedInput'] = updated
        else:
            result = {'behavior': 'deny', 'message': '这项操作没有获得本轮授权。'}
        self._packet({'type': 'control_response', 'response': {'subtype': 'success',
                      'request_id': event['request_id'], 'response': result}})
        return launched

    def _usage(self, result, requests, usage):
        receipt, model = self.base.claude_usage(result or {})
        if receipt and isinstance(receipt.get('total_cost_usd'), (int, float)):
            total = receipt['total_cost_usd']
            cost, self.cost = max(0, total - self.cost), total
        else:
            cost = None
        if usage is None:
            return
        if requests:
            actual = {field: sum(item.get(field, 0) for item in requests) for field in COUNTERS}
            usage(dict(usage=actual, **({'total_cost_usd': cost} if cost is not None else {})), model or self.base.model)
        else:
            usage(receipt if not self.turns else None, model or self.base.model)

    def _receive(self, cancelled, on_text, observer, journal, inbox, requests, gate=None):
        lines, offered = [], {}
        background, pending_tools = set(), set()
        launching, finished = set(), set()
        waiting_since = result = None
        background_followup = False
        started = last_activity = time.monotonic()
        limit = self.base.timeout
        hard_limit = max(limit, self.base.build_timeout)
        hard_deadline = started + hard_limit
        # An opened project gate has authorized maximum-power work and saved its checkpoint.
        while not cancelled.is_set() and (time.monotonic() < min(last_activity + limit, hard_deadline)
                                          or (gate is not None and gate.state is not None)):
            if (launching or background) and time.monotonic() - last_activity >= hard_limit:
                raise RuntimeError('后台任务长时间没有返回进度，本轮已中断。')
            try:
                raw, event = self.events.get(timeout=.2)
            except queue.Empty:
                # A child can inherit stdout and keep it open after the CLI can no longer report completion.
                if (launching or background) and getattr(self, 'background_gate', None) and self.process.poll() is not None:
                    raise RuntimeError('Claude 本轮会话已结束，后台任务未返回结果。')
                grace = BACKGROUND_FOLLOWUP_IDLE if background_followup else self.base.UNHEARD_AFTER
                if (not launching and not background and waiting_since is not None
                        and not (background_followup and pending_tools)
                        and time.monotonic() - waiting_since >= grace):
                    # A late result still belongs to this turn. Do not pool this process.
                    return result, lines, False
                if inbox and (result is None or launching or background):
                    for ident, text, images in interjections(inbox, offered, gate):
                        message = INTERJECTION + text
                        if images:
                            self._write(message, images)
                        else:
                            self._write(message)
                        offered[ident] = message + ''.join('图片：' + name for name, _, _ in images)
                        inbox.offered(ident)
                continue
            if event is None:
                if result and not launching and not background:
                    return result, lines, False
                raise RuntimeError('Claude 本轮会话已结束，未完成回复。')
            kind = event.get('type')
            job, state = claude_background(event)
            if kind in ('assistant', 'user'):
                for block in (event.get('message') or {}).get('content') or []:
                    if not isinstance(block, dict):
                        continue
                    if kind == 'assistant' and block.get('type') == 'tool_use':
                        if isinstance(ident := block.get('id'), str) and ident:
                            pending_tools.add(ident)
                    elif kind == 'user' and block.get('type') == 'tool_result':
                        if isinstance(ident := block.get('tool_use_id'), str):
                            pending_tools.discard(ident)
                            if job or block.get('is_error'):
                                launching.discard(ident)
            if job or connector_claude.progress_event(event):
                last_activity = time.monotonic()
                if waiting_since is not None:
                    waiting_since = last_activity
            if job:
                if isinstance(ident := event.get('tool_use_id'), str):
                    launching.discard(ident)
                if state == 'running':
                    if job not in finished:
                        background.add(job)
                else:
                    finished.add(job)
                    background.discard(job)
                    if not background and waiting_since is not None:
                        background_followup = True
            if gate and kind == 'control_request':
                if ident := self._control(event, gate):
                    launching.add(ident)
                    last_activity = time.monotonic()
                continue
            if gate and kind == 'control_response':
                response = event.get('response') or {}
                if response.get('request_id') == 'project_guard' and response.get('subtype') != 'success':
                    raise RuntimeError('Claude 的执行检查未启用，本轮已停止。')
                continue
            lines.append(raw)
            if kind == 'stream_event':
                frame = event['event']
                if frame.get('type') == 'message_start':
                    requests.append(dict(frame['message']['usage']))
                elif frame.get('type') == 'message_delta' and requests:
                    requests[-1].update(frame.get('usage') or {})
            if kind == 'rate_limit_event' and isinstance(event.get('rate_limit_info'), dict):
                self.base.quota.claude(event['rate_limit_info'])
            if on_text and (piece := self.base.text_delta(event)):
                on_text(piece)
            if observer and (activity := self.base.activity(event)):
                observer(activity)
            if journal:
                journal.event('claude', raw.decode('utf-8', 'replace').rstrip('\r\n'))
            if claude_safety_blocked(event):
                raise ToolSafetyBlocked()
            if kind == 'user' and inbox:
                replay = self.base.replayed_text(event)
                ids = [ident for ident, text in offered.items() if text is not None and text == replay][:1]
                if ids:
                    inbox.delivered(ids)
                    for ident in ids:
                        offered[ident] = None
                    waiting_since = result = None
            if kind == 'result':
                result = event
                if not launching and not background and not any(text is not None for text in offered.values()):
                    return result, lines, not offered
                background_followup = False
                waiting_since = time.monotonic()
        if cancelled.is_set():
            raise RuntimeError('已停止。')
        elapsed = hard_limit if time.monotonic() >= hard_deadline else limit
        raise RuntimeError(f'{self.base.label} 超时（{elapsed // 60:g} 分钟）。')

    def send(self, prompt, user_id, memory, cancelled, usage, on_text, observer, journal, collected=None, *, images=(), gate=None,
             on_drawn=None):
        if self.process.poll() is not None:
            raise Unavailable()
        if cancelled.is_set():
            raise RuntimeError('已停止。')
        generation = self.generation
        full = self.turns == 0 or self.completed_generation != generation
        if full:
            self.seen.clear()
            self.books.clear()
        sent = prompt if full else incremental(prompt, self.seen, self.books, self.project_material)
        _, message = connector_claude.chat_parts(sent)
        requests, result = [], None
        # A successful write is never replayed on another process just because the result is missing.
        with (self.binding.bind(memory) if self.binding else nullcontext()):
            try:
                if images and getattr(prompt, 'forked', False):
                    packet = connector_claude.image_message(self.base, sent, True, message, images)
                    self.process.stdin.write(packet.encode('utf-8'))
                    self.process.stdin.flush()
                else:
                    self._write(message, images)
            except BrokenPipeError as error:
                raise Unavailable() from error
            try:
                result, lines, reusable = self._receive(cancelled, on_text, observer, journal, INBOX.get(), requests, gate)
            finally:
                self._usage(result, requests, usage)
        ident = result.get('session_id')
        if self.session_id and ident != self.session_id:
            raise RuntimeError('Claude 本轮会话已更换，未能确认回复。')
        self.session_id = ident
        reply = connector_claude.answer(self.base, b''.join(lines).decode('utf-8', 'replace'), '', None, None,
                                        False, None, None, 0)
        if not reply.strip():
            raise RuntimeError(f'{self.base.label} 返回了空回复。')
        self.turns += 1
        self.user_id = user_id
        self.completed_generation = generation
        self.seen.update(line.original for line in sent.recent if hasattr(line, 'original'))
        self.seen.add(user_id)
        self.books.update(bookmark_parts(prompt)[1])
        self.project_material = prompt.project_material()
        return reply, bool(ident) and reusable and self.turns < MAX_TURNS


class CodexSession:
    def __init__(self, base, memory, executable, read, system, env, signature, guarded=False):
        exe = connector_codex.native_environment(executable, env) or (executable if guarded else None)
        if not exe:
            raise Unavailable()
        self.base, self.signature, self.read, self.system = base, signature, read, system
        self.user_id = self.turns = 0
        self.seen, self.books = set(), {}
        self.project_material = {}
        self.binding = TurnBinding(memory) if memory else None
        self.server = self.shell_gate = self.plugin_folder = None
        self.image_folders = []
        try:
            self.plugin_folder = tempfile.TemporaryDirectory(prefix='mn-codex-tools-', dir=base.workdir(),
                                                             ignore_cleanup_errors=True)
            self.configured = plugin_catalog(with_tools(base, self.binding), self.plugin_folder.name)
            env.update(mcp_list.secret_env(mcp_list.for_request(self.configured)))
            args = self.configured.args(None, app_server=True)
            if guarded:
                self.shell_gate = ShellGate(env)
                hook_args = self.shell_gate.args()
                discovery_args = args[:-1] + hook_args + args[-1:]
                discover = connector_codex.AppServer(connectors.cli_args(exe, discovery_args, stdin=False), read, env, _kill)
                try:
                    hook = discover.discover_hook(read, self.shell_gate)
                finally:
                    discover.close()
                trust = 'hooks.state={' + json.dumps(hook['key']) + '={trusted_hash=' + json.dumps(hook['currentHash']) + '}}'
                args = discovery_args[:-1] + ['-c', trust] + args[-1:]
            argv = connectors.cli_args(exe, args, stdin=False)
            self.server = connector_codex.AppServer(argv, read, env, _kill)
            self.process = self.server.process
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.binding:
            ROUNDS.close(self.binding.token)
        if self.server:
            self.server.close()
        if self.shell_gate:
            self.shell_gate.close()
        if self.plugin_folder:
            self.plugin_folder.cleanup()
        for folder in self.image_folders:
            folder.cleanup()
        self.image_folders.clear()

    def send(self, prompt, user_id, memory, cancelled, usage, on_text, observer, journal, collected=None, *, images=(), gate=None,
             on_drawn=None):
        sent = incremental(prompt, self.seen, self.books, self.project_material) if self.turns else prompt
        paths = ()
        if images:
            # The server may need its old local images again as it extends the same thread.
            folder = tempfile.TemporaryDirectory(prefix='mn-codex-image-', dir=self.base.workdir(), ignore_cleanup_errors=True)
            self.image_folders.append(folder)
            paths = connectors._image_paths(images, folder.name)
        with (self.binding.bind(memory) if self.binding else nullcontext()):
            if self.shell_gate:
                self.shell_gate.active = gate
            try:
                reply = connector_codex.app_turn(self.configured, self.server, self.system, sent.cli_parts()[1],
                                                 self.read, cancelled, observer, on_text, usage, journal,
                                                 connectors._partial_text, paths=paths, collected=collected,
                                                 gate=gate, shell_gate=self.shell_gate, on_drawn=on_drawn)
            except connector_codex.ResumeUnavailable as error:
                raise Unavailable() from error
            finally:
                if self.shell_gate:
                    self.shell_gate.active = None
        self.base.last_model = self.configured.last_model
        self.turns += 1
        self.user_id = user_id
        self.seen.update(line.original for line in sent.recent if hasattr(line, 'original'))
        self.seen.add(user_id)
        self.books.update(bookmark_parts(prompt)[1])
        self.project_material = prompt.project_material()
        return reply, (bool(self.server.receipt) and not self.server.compacted and not self.server.steered
                       and self.turns < MAX_TURNS)


class ReadOnlyClaude:
    """One guarded, disposable process. It has no project authority or foreground binding."""
    state = None
    attachment_paths = ()

    def __init__(self, base):
        self.base = base

    @staticmethod
    def claude_tool(_request, _updated, *, managed=False):
        return '本项只读，不能修改文件或运行命令。'

    def send(self, prompt, cancelled, **options):
        memory = options.get('tool_session')
        base = self.base
        process = Session(base, memory, base.executable(), options['read'], connector_claude.chat_parts(prompt)[0],
                          base.env(), (), guarded=True, deny_changes=True)
        try:
            process.require_guard(cancelled)
            reply, _ = process.send(prompt, 0, memory, cancelled, options.get('usage'), options.get('on_text'),
                                    options.get('progress'), options.get('journal'), options.get('collected'),
                                    gate=self, images=options.get('images') or ())
            return reply
        finally:
            process.close()


class ChatCall:
    planner = None

    def __init__(self, base, pool, scope, user_id, policy, stats, keep=True):
        self.base, self.pool, self.scope, self.user_id = base, pool, scope, user_id
        self.policy, self.stats, self.keep = policy, stats, keep

    def send(self, prompt, cancelled, **options):
        if self.base.provider == 'codex':
            return self.base.send(prompt, cancelled, chat_session=self, **options)
        return self.send_turn(prompt, cancelled, **options)

    def send_turn(self, prompt, cancelled, **options):
        memory, read = options.get('tool_session'), options['read']
        gate = options.get('project_gate')
        self.stats['continuity_scope'] = self.pool, self.scope
        codex = self.base.provider == 'codex'
        process = self.pool.take(self.scope)
        retained = False
        try:
            exe = self.base.executable()
            if not codex and not gate and Path(exe).suffix.lower() in ('.cmd', '.bat', '.ps1'):
                raise Unavailable()
            system = prompt.base if codex else connector_claude.chat_parts(prompt)[0]
            servers = mcp_list.for_request(self.base)
            plugin_version = sha256(json.dumps(servers, sort_keys=True, default=str).encode('utf-8')).digest()
            memory_env = memory.mcp_config['leswi-memory']['env'] if memory else {}
            memory_binary = claude_memory.fingerprint(exe) if not codex and getattr(self.base, 'managed_memory', False) else None
            signature = (exe, memory_binary, read, self.base.model, effort(self.base), system, self.policy, plugin_version,
                         memory_env.get('LESWI_MEMORY_URL'), memory_env.get('LESWI_MEMORY_SCOPE'), memory_env.get('LESWI_MEMORY_ENGLISH'),
                         self.base.by_key if codex else None, bool(gate))
            if process and (process.signature != signature or process.user_id >= self.user_id or process.process.poll() is not None):
                process.close()
                process = None
            def fresh_session():
                session_type = CodexSession if codex else Session
                try:
                    return session_type(self.base, memory, exe, read, system, self.base.env(),
                                        signature, guarded=bool(gate))
                except OSError as error:
                    raise Unavailable() from error

            def send(session):
                return session.send(prompt, self.user_id, memory, cancelled, options.get('usage'), options.get('on_text'),
                                    options.get('progress'), options.get('journal'), options.get('collected'),
                                    gate=gate, images=options.get('images') or (), on_drawn=options.get('on_drawn'))

            reuse = process is not None
            if not reuse:
                process = fresh_session()
            try:
                reply, retain = send(process)
            except Unavailable:
                if not (gate and reuse and not gate.state):
                    raise
                process.close()
                process = fresh_session()
                reply, retain = send(process)
            if retain and self.keep and not (gate and gate.state):
                if self.planner is not None:
                    # Only the completed dispatch gives its own children cache affinity. No history or live handle.
                    prefix = getattr(getattr(process, 'server', None), 'codex_prefix', None)
                    self.planner['fork_prompt'] = self.planner['fork_prompt']._with(codex_prefix=prefix)
                self.stats['continuity_reply'] = process.seen.add
                self.pool.put(self.scope, process)
                retained = True
            return reply
        except Unavailable:
            pass
        finally:
            if process and not retained:
                process.close()
        return self.base.send(prompt, cancelled, **options)


def for_round(chat, scene, member, turn, prompt, options):
    base, stats = chat.members[member], getattr(scene, 'stats', None)
    if stats is None:
        return base
    prior = stats.pop('continuity_scope', None)
    if prior:
        prior[0].discard(prior[1])  # A tag-based follow-up keeps its full original prompt.
        stats.pop('continuity_reply', None)
    entry = chat._task_entry(member) or {}
    if getattr(prompt, 'planning', False) and entry.get('fork_prompt'):
        from .accounting import branch_source
        entry.setdefault('plan_source', branch_source(base))
        # Snapshot the actual call shape, not the mutable gate, token or connector.
        guarded = bool(options.get('project_gate') and options.get('read') and not options.get('project'))
        entry['fork_prompt'] = entry['fork_prompt']._with(guarded_prefix=guarded, codex_prefix=None)
    if getattr(prompt, 'forked', False):
        from .accounting import same_source
        job = entry.get('progress_job') or {}
        binding = (job.get('fork') or {}).get('source') or entry.get('report_source')
        if binding and not same_source(binding, base):
            raise RuntimeError('派工后服务或模型已变，未发送原任务资料。')
        if 'first_receipt' in job:
            scene.account.first_receipt = job['first_receipt']
        if (getattr(prompt, 'guarded_prefix', False) and type(base) is CLIConnector and base.provider == 'claude'
                and options.get('read') and not options.get('project') and not options.get('project_gate')
                and options.get('drawn') is None and not getattr(base, 'text_only', False)):
            return ReadOnlyClaude(base)
        return base  # Never borrow a foreground session, including a follow-up tool turn.
    gate = options.get('project_gate')
    if ((turn and not gate) or type(base) is not CLIConnector or entry.get('project_action') in ('read', 'unclear')
            or options.get('project') or not options.get('read')
            or (options.get('images') and not base.supports_chat_session_images) or options.get('drawn') is not None):
        return base
    codex = base.provider == 'codex'
    if not (gate or getattr(prompt, 'separate_chat_context' if codex else 'claude_chat', False)):
        return base
    memory = options.get('tool_session')
    user = entry.get('since')
    if not user or (not codex and not memory and not gate) or (memory and 'leswi-memory' not in getattr(memory, 'mcp_config', {})):
        return base
    pool = chat.codex_chats if codex else chat.claude_chats
    scope = (str(chat.net.folder.resolve()), lanes.lane_of(chat.net, user), member)
    policy = tuple(chat.net.setting(key) for key in ('recent_rounds', 'message_chars', 'recent_chars', 'memory_chars', 'memory_chars_max'))
    if not policy[0]:
        pool.discard(scope)
        if not gate:
            return base
    call = ChatCall(base, pool, scope, user, (policy, chapters.hidden(chat.net)), stats, keep=bool(policy[0]))
    if codex and gate and getattr(prompt, 'planning', False) and entry.get('fork_prompt') and not base.by_key:
        call.planner = entry
    return call
