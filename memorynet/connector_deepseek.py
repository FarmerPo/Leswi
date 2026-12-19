"""DeepSeek / OpenAI-compatible API transport; moved from members.py (D)."""
import datetime
import json
import http.client
import inspect
import threading
import urllib.error
import urllib.parse
import urllib.request
from . import layers, mcp_list
from .quota import Quota
from .gpt_tools import CHAT_STEPS, CHANGE_STEPS as SHELL_CHANGE_STEPS, RequestFailure, http_failure, on_hang_up, shut

LOCAL_HOSTS = ('127.0.0.1', 'localhost', '::1')
# User decision 2026-11-01: DeepSeek changes files with its Pro model (text only, better at long work) and chats and
# looks at pictures with Flash. Only for DeepSeek's own service and only while the user has not chosen a model in
# settings (a model chosen there, even a chosen Flash, is used exactly as chosen).
DEEPSEEK_HOSTS = ('api.deepseek.com',)
CHAT_MODEL, CHANGE_MODEL = 'deepseek-flash', 'deepseek-v4-pro'
TEXT_ONLY = (CHANGE_MODEL,)
# Where a call's usage receipt goes (usage_ledger.py, roadmap 73): the `usage` callback of the send running on this
# thread. Thread-local, because one member may answer in two rounds at once.
_receipts = threading.local()


def hands_on(sink, receipt, served, sent, at):
    """Give one receipt to the ledger callback. `served` is the model name the service answered with (kept as it came);
    `sent` is the name the call went out with — the one the price is looked up by — and `at` is when the request went
    out, which picks 高峰 or 空闲. A callback that only takes (receipt, model) still gets its row; the two extras are
    passed only to a callback that names them."""
    try:
        wanted = [p for p in ('sent', 'at') if p in inspect.signature(sink).parameters]
    except (TypeError, ValueError):
        wanted = []
    given = {'sent': sent, 'at': at}
    sink(receipt, served, **{p: given[p] for p in wanted})


def check_base_url(url):
    """https only, except a server on this computer (e.g. a local model): the key must never travel in clear text."""
    import urllib.parse
    url = str(url or '').strip().rstrip('/')
    parsed = urllib.parse.urlparse(url)
    if parsed.hostname and (parsed.scheme == 'https' or (parsed.scheme == 'http' and parsed.hostname in LOCAL_HOSTS)):
        return url
    raise ValueError('服务地址要以 https:// 开头（本机的服务可以用 http://127.0.0.1）。')


def chat_tools(tools):
    """Leswi's project tools (gpt_tools, Responses format) in the chat-completions format API services use."""
    return [{'type': 'function', 'function': {'name': t['name'], 'description': t['description'], 'parameters': t['parameters']}}
            for t in tools if t.get('type') == 'function']


def _message_chars(content):
    if isinstance(content, list):
        return sum(len(part.get('text', '')) for part in content if part.get('type') == 'text')
    return len(content or '')


class APIMember:
    """A member reached through an OpenAI-compatible chat API (DeepSeek and the like). Same rights as GPT (user
    decision 2026-10-27): in a chat round it may read the bound project, in a change round change it, through
    Leswi's own file tools (gpt_tools, confined to the project); it sees pictures if its model can."""
    supports_project_routing = True
    separates_chat_context = True
    can_change_files = True
    can_run_commands = True  # like GPT: its change rounds get run_command, so it may be a relay reviewer
    can_read_project = True
    writes_bookmarks = True  # a real online model: may be asked, fresh and with no memory, to write a bookmark
    max_power = False  # the user's switch (groupchat applies power.json): change rounds start without a card
    billing = 'api'  # paid per call (usage_ledger.py)
    MAX_STEPS = CHAT_STEPS
    CHANGE_STEPS = SHELL_CHANGE_STEPS
    effort = ''

    @property
    def native_memory(self):
        return self.member_id == 'deepseek'

    def __init__(self, member_id, label, base_url, model, keys, mention=None, vision=False, timeout=300):
        self.member_id, self.label, self.base_url, self.model = member_id, label, base_url.rstrip('/'), model
        self.keys, self.mention, self.vision, self.timeout = keys, mention, vision, timeout
        self.quota = Quota()
        self.configured_model = model  # from members.json; groupchat sets self.model to a pinned version or back to this
        self.pinned = False  # True when self.model is a model the user explicitly chose in settings: never auto-switched

    def status(self):
        return (True, '已填密钥 · API') if self.keys.load(self.member_id) else (False, '未填密钥')

    def model_for(self, project=None, images=()):
        """The model of one answer. self.model is shared by rounds running at once, so it is never switched here.
        A model the user explicitly chose always wins (even a chosen Flash); a round with pictures stays on the model
        that sees them; otherwise a change round on DeepSeek's own service switches to the change model."""
        if self.pinned:  # the user chose this model in settings: use it exactly as chosen
            return self.model
        auto = (self.model == self.configured_model == CHAT_MODEL
                and urllib.parse.urlsplit(self.base_url).hostname in DEEPSEEK_HOSTS)
        if not auto:
            return self.model
        return CHANGE_MODEL if project and not images else CHAT_MODEL

    def model_notice(self, project=None, images=()):
        """For the user only (never in a member's prompt): a change round that left the change model for pictures."""
        if project and images and self.model_for(project, images) == CHAT_MODEL != self.model_for(project):
            return (f'{self.label} 这一轮改文件用的是 {CHAT_MODEL}：这次带了图片，'
                    f'平时改文件用的 {CHANGE_MODEL} 看不到图，所以换成了能看图的 {CHAT_MODEL}。')
        return None

    def content(self, prompt, images=(), model=None):
        # DeepSeek's Pro model is text-only; changing the model must not send it image parts.
        model = model or self.model
        text_only = urllib.parse.urlsplit(self.base_url).hostname in DEEPSEEK_HOSTS and model in TEXT_ONLY
        if images and (not self.vision or text_only):
            return prompt + '\n\n（用户这条消息附了图片，但你这边看不到图片内容；需要时请让用户用文字描述。）'
        if images:
            import base64
            return [{'type': 'text', 'text': prompt}] + [
                {'type': 'image_url', 'image_url': {'url': ('data:image/png;base64,' if kind == 'png' else 'data:image/jpeg;base64,')
                                                    + base64.b64encode(raw).decode('ascii')}} for _name, raw, kind in images]
        return prompt

    def messages(self, prompt, images=(), model=None, round_directory=''):
        """Send her own lines as assistant turns. Ordinary solo chat puts changing host context by the latest user
        message, in a single user message for APIs that expect alternating roles."""
        if not isinstance(prompt, layers.Layered):
            text = round_directory + '\n\n' + prompt if round_directory else prompt
            return [{'role': 'user', 'content': self.content(text, images, model)}]
        system, turns, last, context = prompt.wire_turns()
        context = '\n\n'.join(filter(None, (context, round_directory)))
        if context:
            last = f'[软件提供的当轮材料]\n{context}\n\n[用户这条消息]\n{last}'
        content = self.content(last, images, model)
        if isinstance(content, list):
            before, after = prompt.sample_parts(last)
            if after:
                content[0]['text'] = before
                if self.native_memory and prompt.work_context and len(content) > 2:
                    # The API gets pixels without filenames. Bind references to their upload order;
                    # do not send local directories or change other providers' wire formats.
                    from pathlib import PureWindowsPath
                    blocks = [content[0]]
                    for i, ((name, _, _), image) in enumerate(zip(images, content[1:], strict=True), 1):
                        label = PureWindowsPath(str(name)).name[:100]
                        title = 'Image' if prompt.english else '图片'
                        blocks.extend(({'type': 'text', 'text': f'{title} {i}: ' + json.dumps(label, ensure_ascii=False)}, image))
                    content = blocks
                content.append({'type': 'text', 'text': after})
        return ([{'role': 'system', 'content': system}] + [{'role': role, 'content': text} for role, text in turns]
                + [{'role': 'user', 'content': content}])

    def request(self, prompt, images=()):
        model = self.model_for(None, images)
        return {'model': model, 'messages': self.messages(prompt, images, model), 'stream': False, **self.thinking_options()}

    def thinking_options(self):
        from .model_choices import effort as asked
        effort = asked(self)
        if not effort:
            return {}
        if effort == 'none':
            return {'thinking': {'type': 'disabled'}}
        return {'thinking': {'type': 'enabled'}, 'reasoning_effort': effort}

    streams = True  # OpenAI-compatible services stream with "stream": true (server-sent events)

    reports_progress = True  # groupchat passes progress in change rounds (what she is reading or writing)
    reports_prompt_sizes = True
    records_work = True

    @staticmethod
    def activity(name, arguments):
        """What one tool call does, for the window (found 2026-11-02: DeepSeek changed 7 files for 16 minutes while
        the window said nothing had happened, and she was stopped as hung). The file's path, never a command's text."""
        try:
            path = str((json.loads(arguments or '{}') or {}).get('path') or '').strip()
        except (TypeError, ValueError, AttributeError):
            path = ''
        what = {'list_files': '查看项目文件', 'read_file': '读', 'write_file': '写', 'replace_in_file': '改',
                'run_command': '运行命令'}.get(name, '使用工具')
        return f'{what} {path}' if path and what in ('读', '写', '改') else what

    def send(self, prompt, cancelled=None, project=None, images=(), read=None, drawn=None, on_text=None, progress=None,
             usage=None, journal=None, tool_session=None, project_gate=None, prompt_count=None, **_options):
        """project: a change round (read and write inside it); read: a chat round, from the bound project or the empty
        chat folder (read only).
        on_text: called with each piece of the answer as it is written. progress: told each tool call (change rounds).
        usage: called (receipt, model) once for every call to the service that answered (usage_ledger.py)."""
        _receipts.sink = usage
        _receipts.journal = journal
        try:
            return self._send(prompt, cancelled, project, images, read, drawn, on_text, progress, journal, tool_session,
                              project_gate, prompt_count)
        finally:
            _receipts.sink = None
            _receipts.journal = None
            self.quota.spent()

    def _send(self, prompt, cancelled, project, images, read, drawn, on_text, progress, journal=None, tool_session=None,
              project_gate=None, prompt_count=None):
        from .gpt_tools import project_tools, PluginTools, ProjectTools, direct_test_command, tool_loop
        from .tool_catalog import Catalog, dumps
        from .request_trace import Trace
        if drawn is not None:
            raise RuntimeError(f'{self.label} 不会画图。')
        cancelled = cancelled or threading.Event()
        servers = mcp_list.for_request(self)
        # reach (user 2026-11-06): reading anywhere by an absolute path, keys excepted; free: writing too, at maximum
        # permissions. Without a project or a folder to read there are no file tools; listed plugins (web search) stay.
        folder = project or (read if project_gate else None)
        model = self.model_for(project, images)
        work_model = self.model_for(project_gate.project, images) if project_gate else model
        sent_model = model

        def before_change(name, arguments):
            nonlocal model
            if sent_model == work_model or (sent_model == model and name == 'run_command'
                                              and direct_test_command(arguments.get('command'))):
                return ''
            if reason := project_gate.authorize():
                return reason
            model = work_model
            return '已切换到工作模型，请重新调用本次需要的工具。'

        runner = (ProjectTools(folder, commands=True, reach=True, free=self.max_power,
                               project_gate=project_gate, before_change=before_change if model != work_model else None) if folder else
                  ProjectTools(read, read_only=True, reach=True) if read else PluginTools() if servers else None)
        # Never use the declaration profile to select the runner or the model.
        full = bool(folder or (getattr(prompt, 'guarded_prefix', False) and prompt.forked))
        asked = (project_tools(folder or read, english=getattr(prompt, 'english', False), readonly=not full,
                               commands=full) if folder or read else [])
        bridge = None
        if runner and servers:  # the shared MCP plugins the user listed (mcp_list.py), open for this round only
            from .mcp_client import Bridge, startup_note
            bridge = runner.bridge = Bridge(servers, getattr(self, 'mcp_cache', None)).start()
            asked += bridge.tools
            prompt = layers.extend(prompt, startup_note(bridge))
        tools = asked if runner else []
        run_tool = runner.run if runner else None
        if tool_session is not None:
            tools = tools + tool_session.tools
            run_tool = tool_session.bind(run_tool)
        if runner:
            runner.journal = journal
            runner.cancelled = cancelled
        catalog = Catalog(tools, run_tool, cancelled)
        tools, run_tool = chat_tools(catalog.tools), catalog.run

        def render(material):
            messages = self.messages(material, images, model, catalog.round_directory)
            if catalog.directory:
                if messages and messages[0].get('role') == 'system':
                    messages[0]['content'] += '\n\n' + catalog.directory
                else:
                    messages.insert(0, {'role': 'system', 'content': catalog.directory})
            return messages

        messages = render(prompt)
        first_messages = len(messages)
        context_chars = len(json.dumps(tools, ensure_ascii=False))
        receipts = getattr(_receipts, 'sink', None), getattr(_receipts, 'journal', None)
        trace = Trace('chat-completions', receipts[0], journal)

        def request(no_tools, emit=None):
            nonlocal sent_model
            sent_model = model
            # tool_loop's watcher sends from its own thread; this round's receipts go with the request.
            _receipts.sink, _receipts.journal = receipts
            if tool_session is not None:
                tool_session.begin_reply()
            body = {'model': model, 'messages': messages, 'stream': bool(on_text), **self.thinking_options()}
            if tools:
                body['tools'] = chat_tools(catalog.tools)
                if no_tools:
                    body['tool_choice'] = 'none'
            if getattr(prompt, 'life_parts', None) is not None:
                schemas = len(dumps(body['tools'])) if body.get('tools') else 0
                tool_turns = [m for m in messages[first_messages:] if m['role'] in ('assistant', 'tool')]
                carried = sum(len(dumps(m['tool_calls'])) + len(m.get('reasoning_content') or '')
                              for m in tool_turns if m.get('tool_calls'))
                def size(items):
                    return schemas + carried + sum(_message_chars(m.get('content')) for m in items)
                fitted, body['messages'] = prompt.fit_life_request(messages, first_messages, render, size)
                if prompt_count is not None:
                    plugins = len(catalog.directory) + len(catalog.round_directory)
                    tool_history = carried + sum(_message_chars(m.get('content')) for m in tool_turns)
                    prompt_count(fitted.prompt_sizes(size(body['messages']), fitted.wire_recent_size(), plugins, schemas, tool_history))
            _receipts.sink = trace.start(body)
            return self._call(body, cancelled, emit) if on_text else self._call(body, cancelled)

        def capture():
            images = runner.take_images() if runner else []
            return [{'role': 'user', 'content': self.content('本次网页操作生成的截图。', images, model)}] if images else []

        try:
            return tool_loop(messages, request, cancelled, run_tool,
                             user_content=lambda text, pictures: self.content(text, pictures, model),
                             max_steps=self.CHANGE_STEPS if folder else self.MAX_STEPS,
                             label=self.label, action='改动' if project else '查看', capture=capture, on_text=on_text,
                             model=model, journal=journal, catalog=catalog, context_chars=context_chars,
                             progress=(lambda name, args: progress(self.activity(name, args))) if progress is not None else None)
        finally:
            if bridge is not None:
                bridge.close()
            self._shots = list(getattr(runner, 'shots', []) or []) if runner else []

    def take_shots(self):
        """The pictures this round's tools made (screenshots), for the chat to show under her answer; once."""
        shots, self._shots = getattr(self, '_shots', []), []
        return shots

    @staticmethod
    def read_stream(response, on_text, cancelled, kept=None, journal=None, idle=None, clock=None):
        """Server-sent events of chat completions -> the same response a non-streamed call gives (text, reasoning and
        tool calls put back together), passing each piece of text on as it comes. The usage receipt (the last chunk,
        when asked for with stream_options.include_usage) is kept as the non-streamed response has it.
        kept: a dict that gets the receipt and model as soon as they arrive, so a stream cut off later still has them.
        idle: seconds a stream may go without a data line. (11-08: DeepSeek's round sat 2 h 13 min on one open call --
        the server kept sending ": keep-alive" comments and nothing else, and each comment reset the socket timeout.)"""
        import time
        clock = clock or time.monotonic
        content, reasoning, calls, model, usage = [], [], {}, None, None
        completed = False
        kept = kept if kept is not None else {}
        last = clock()
        from .gpt_tools import beat
        generation = beat(cancelled)  # the round's watcher: a stream with no content for minutes is stuck
        for raw in response:
            if cancelled.is_set():
                raise RuntimeError('已停止。')
            line = raw.decode('utf-8', 'replace').strip()
            if not line.startswith('data:'):
                if idle and clock() - last > idle:
                    raise RequestFailure(f'{int(idle)} 秒只收到保活信号、没有内容，已断开重试。', retryable=True)
                continue
            last = clock()
            beat(cancelled, generation)
            data = line[5:].strip()
            if data == '[DONE]':
                completed = True
                break
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            if journal:
                journal.event('deepseek-stream', data)
            model = kept['model'] = chunk.get('model') or model
            if isinstance(chunk.get('usage'), dict):
                usage = kept['usage'] = chunk['usage']
            for choice in chunk.get('choices') or []:
                delta = choice.get('delta') or {}
                if delta.get('content'):
                    content.append(delta['content'])
                    if on_text:
                        on_text(delta['content'])
                if delta.get('reasoning_content'):
                    reasoning.append(delta['reasoning_content'])
                for call in delta.get('tool_calls') or []:
                    slot = calls.setdefault(call.get('index', 0), {'id': '', 'type': 'function', 'function': {'name': '', 'arguments': ''}})
                    slot['id'] = call.get('id') or slot['id']
                    fn = call.get('function') or {}
                    slot['function']['name'] += fn.get('name') or ''
                    slot['function']['arguments'] += fn.get('arguments') or ''
        if not completed:
            raise RequestFailure('连接中断，本次答复尚未完成。', retryable=True)
        message = {'role': 'assistant', 'content': ''.join(content)}
        if reasoning:
            message['reasoning_content'] = ''.join(reasoning)
        if calls:
            message['tool_calls'] = [calls[i] for i in sorted(calls)]
        data = {'model': model, 'choices': [{'message': message}]}
        if usage is not None:
            data['usage'] = usage
        return data

    def _call(self, payload, cancelled, on_text=None):
        journal = getattr(_receipts, 'journal', None)
        key = self.keys.load(self.member_id)
        if not key:
            raise RuntimeError(f'{self.label} 还没有填 API 密钥（未登录），请在设置的“成员”里填写。')
        if payload.get('stream') and urllib.parse.urlsplit(self.base_url).hostname in DEEPSEEK_HOSTS:
            # A stream carries no usage unless asked (checked with a real DeepSeek call 2026-11-05). Only DeepSeek's own
            # service: another OpenAI-compatible server might refuse a field it does not know.
            payload = dict(payload, stream_options={'include_usage': True})
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        req = urllib.request.Request(self.base_url + '/chat/completions', data=body, method='POST',
                                     headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key})
        result, kept = {}, {}
        asked = payload.get('model') or self.model  # the model this call used, which may not be self.model
        # One receipt for every call that went out, once (review of 73: failed, timed-out and stopped calls were
        # missing). A URLError before a response means no connection; during a response it must still count.
        sink, state, guard = getattr(_receipts, 'sink', None), {'sent': False, 'told': False}, threading.Lock()

        def tell(receipt, model):
            with guard:
                if sink is None or state['told'] or not state['sent']:
                    return
                state['told'] = True
            hands_on(sink, receipt, model, asked, state.get('at'))

        def call():
            with guard:
                if cancelled.is_set():
                    return  # stopped before it went out
                state['sent'] = True
                # The moment the request goes out: the price page splits the day into 高峰 and 空闲 by this moment.
                state['at'] = datetime.datetime.now().astimezone().isoformat(timespec='seconds')
            reached = False
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    reached = True
                    release = on_hang_up(cancelled, lambda: shut(r))  # a stuck import read ends this socket
                    try:
                        streamed = payload.get('stream') and 'text/event-stream' in (r.headers.get('Content-Type') or '')
                        result['data'] = (self.read_stream(r, on_text, cancelled, kept, journal=journal, idle=self.timeout)
                                          if streamed else json.loads(r.read().decode('utf-8')))
                    finally:
                        release()
            except urllib.error.HTTPError as exc:
                with exc:
                    try:
                        body = exc.read().decode('utf-8', 'replace')
                    except (OSError, http.client.HTTPException):
                        body = ''
                    result['error'] = http_failure(self.explain(exc.code, body), exc.code, exc.headers, body)
            except urllib.error.URLError as exc:
                with guard:
                    state['sent'] = reached
                result['error'] = RequestFailure(f'{self.label} 连接失败（network）：{exc}', retryable=True)
            except (OSError, http.client.HTTPException) as exc:
                result['error'] = RequestFailure(f'{self.label} 连接失败（network）：{exc}', retryable=True)
            except RequestFailure as exc:
                result['error'] = exc
            except Exception as exc:
                result['error'] = f'{self.label} 连接失败（network）：{exc}'
        worker = threading.Thread(target=call, daemon=True)
        worker.start()
        try:
            while worker.is_alive():
                worker.join(.2)
                if cancelled.is_set():
                    raise RuntimeError('已停止。')
            if 'error' in result:
                error = result['error']
                raise error if isinstance(error, Exception) else RuntimeError(error)
        except BaseException:
            tell(kept.get('usage'), kept.get('model') or asked)  # sent but no full answer: a row without a receipt
            raise
        data = result.get('data')
        tell(data.get('usage') if isinstance(data, dict) else None,
             (data.get('model') or asked) if isinstance(data, dict) else asked)
        try:
            message = result['data']['choices'][0]['message']
            if not isinstance(message, dict):
                raise TypeError
        except (KeyError, IndexError, TypeError):
            raise RuntimeError(f'{self.label} 返回的内容看不懂：' + json.dumps(result.get('data'), ensure_ascii=False)[:300])
        self.last_model = (result['data'].get('model') or asked) if isinstance(result['data'], dict) else asked
        return message

    def explain(self, code, body):
        reason = {401: '密钥无效或已失效（unauthorized），请在设置里重新填写', 402: '账户余额不足（quota）',
                  429: '请求太频繁（rate limit），稍后再试'}.get(code, '')
        return f'{self.label} 调用失败（HTTP {code}）' + ('：' + reason if reason else '') + ('\n' + body[-500:] if not reason else '')
