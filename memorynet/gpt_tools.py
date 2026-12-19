"""Tools Leswi gives GPT (user decision 2026-10-27).

GPT's ChatGPT sign-in has no tools of its own on this computer, but it accepts "developer-defined function tools"
and web search. So GPT asks, and Leswi does: list, read, write and edit files, only inside the bound project,
reading in chat rounds, writing and commands in change rounds (the same rules, checkpoint and rollback as the others).

Reading is open (user 2026-11-06): a member's tools (reach) read anywhere by an absolute path, accounts and keys
excepted; at maximum permissions (free) they write anywhere too. Otherwise writing stays inside the project.
Boundary (user decision 2026-11-02, #76 option A): soft, not hard; run_command only *starts* in the project folder. A command, like Codex and
Claude at maximum permissions, can still write anywhere the user can: nothing here stops that, and nothing claims to.
Hardlinked files are refused because their other names cannot be confined by resolving a path. Recursive listing
validates entries before descending and does not descend through directory links. These checks are not an OS sandbox.
"""
import hashlib
import json
import pathlib
import re

from .notes import separate_question_tags, strip_leftover_tags, strip_tool_calls, take_question_card
from .paths import APP_DATA, find_git
from .process_tree import kill_tree, spawn


class RequestFailure(RuntimeError):
    """Transport adapters preserve retry metadata without inspecting human error messages."""
    def __init__(self, message, *, retryable=False, retry_after=None):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


def http_failure(message, code, headers=None, body=''):
    retryable = code == 429 or 500 <= code < 600
    try:
        error = json.loads(body).get('error') or {}
        if error.get('code') in ('insufficient_quota', 'quota_exceeded', 'billing_hard_limit_reached'):
            retryable = False
    except (ValueError, AttributeError, TypeError):
        pass
    delay = None
    value = (headers or {}).get('Retry-After')
    if value:
        try:
            delay = float(value)
        except (ValueError, TypeError):
            from email.utils import parsedate_to_datetime
            import time
            try:
                delay = parsedate_to_datetime(value).timestamp() - time.time()
            except (ValueError, TypeError, OverflowError):
                pass
    return RequestFailure(message, retryable=retryable, retry_after=delay)


# Only certain signs count as stuck (user 2026-11-13: GPT waited 115 minutes on a command whose process was gone).
# A long command that is still running is never stuck; a stream that sends words is never stuck.
STALL_AFTER_EXIT = 60     # the command's process has ended, its result has not come back for this long
SILENT_STREAM = 300       # an opened answer stream has brought no content for this long
_watches, _watch_lock = None, __import__('threading').Lock()


class Watch:
    """What the round's watcher can see of the step in flight: the command's process, the stream's last word."""
    def __init__(self):
        import time
        self.proc, self.ended, self.beat, self.armed, self.generation = None, None, time.monotonic(), False, 0
        self.closers = []
        self.silence_limit = None  # A connector that delivers only at the end can set its own limit.
        self.unstopped = False  # a process of this request could not be confirmed gone


def on_hang_up(cancelled, close):
    """A request in flight leaves how to end it from outside (shut its socket, kill its process); returns the undo.
    (review 12-04: a stuck import read was sent again while the old GPT stream and Codex process still ran.)"""
    if cancelled is None:
        return lambda: None
    closers = watch(cancelled).closers
    closers.append(close)

    def undo():
        if close in closers:
            closers.remove(close)
    return undo


def hang_up(cancelled):
    """End every request left under this stop event; a blocked read or write fails at once instead of hanging.
    A closer returning False (kill_tree could not confirm the process gone) leaves the request marked unstopped."""
    w = watch(cancelled)
    for close in list(w.closers):
        try:
            if close() is False:
                w.unstopped = True
        except Exception:
            w.unstopped = True


def left_running(cancelled):
    """A connector whose process could not be confirmed gone says so; the next try must not go out beside it.
    (review 12-04: the reader thread ended, the old Codex process still ran, and the retry went out.)"""
    if cancelled is not None:
        watch(cancelled).unstopped = True


def silence_only():
    """True inside retry_quiet: the request is ended by silence alone, so a total time limit would cut an answer
    still being written (review 12-04: a GPT summary still sending text was cut at 30 minutes)."""
    return SINGLE_TRY.get()


def shut(response):
    """Shut the socket under an urllib response: a read blocked on it in another thread ends."""
    import socket
    try:
        response.fp.raw._sock.shutdown(socket.SHUT_RDWR)
    except (AttributeError, OSError):
        pass


def watch(cancelled):
    """One per round, found by the round's stop event (every adapter already passes it down to its readers)."""
    global _watches
    import weakref
    with _watch_lock:
        if _watches is None:
            _watches = weakref.WeakKeyDictionary()
        try:
            return _watches.setdefault(cancelled, Watch())
        except TypeError:
            return Watch()


# The generation a request (and every retry of it) belongs to; set in the thread that runs it (review 11-13: an
# abandoned stream that broke off was retried and picked up the new generation, speaking into the round again).
_attempt = __import__('contextvars').ContextVar('leswi_attempt', default=None)
ABANDONED = '这次请求卡住后已被中断。'


def abandoned(cancelled):
    """True in a request the watcher already gave up on."""
    mine = _attempt.get()
    return cancelled is not None and mine is not None and mine != watch(cancelled).generation


def beat(cancelled, generation=None):
    """A stream reader calls this when it opens and for each line with content. A reader whose request the watcher
    already gave up on ends at its next line instead of speaking into the round."""
    import time
    if cancelled is None:
        return None
    w = watch(cancelled)
    if generation is None:
        generation = _attempt.get()
    if generation is not None and generation != w.generation:
        raise RuntimeError(ABANDONED)
    w.beat, w.armed = time.monotonic(), True
    return w.generation


def _waited(work, cancelled, stuck, left=None):
    """(True, result) when work finishes; (False, seconds) when stuck() reports a certain hang. The hung thread is
    left behind (a blocked read cannot be ended from outside); what it returns later is dropped.
    left: a list that gets the worker thread, for a caller that ends the request itself and waits for it."""
    import contextvars
    import threading
    box, context = {}, contextvars.copy_context()

    def run():
        try:
            box['value'] = context.run(work)
        except BaseException as exc:
            box['error'] = exc
    worker = threading.Thread(target=run, daemon=True)
    if left is not None:
        left.append(worker)
    worker.start()
    while worker.is_alive():
        worker.join(.2)
        if worker.is_alive():
            if cancelled.is_set():
                raise RuntimeError('已停止。')
            waited = stuck()
            if waited:
                return False, waited
    if 'error' in box:
        raise box['error']
    return True, box.get('value')


# Set by a caller that retries the whole send itself (chat_import.send), so the tries do not multiply
# (review 12-04: a DeepSeek batch under a lasting 429 went out 9 times, 3 inside 3).
SINGLE_TRY = __import__('contextvars').ContextVar('leswi_single_try', default=False)


def request_with_retry(request, cancelled):
    """Only the failed request is retried, at most twice; stop interrupts the backoff."""
    tries = 1 if SINGLE_TRY.get() else 3
    for attempt in range(tries):
        if cancelled.is_set():
            raise RuntimeError('已停止。')
        if abandoned(cancelled):  # an abandoned request is not retried; the round goes on without it
            raise RuntimeError(ABANDONED)
        try:
            return request()
        except RequestFailure as exc:
            if not exc.retryable or attempt == tries - 1 or abandoned(cancelled):
                raise
            delay = exc.retry_after if exc.retry_after is not None else 2 ** attempt
            if cancelled.wait(max(0, min(delay, 30))):
                raise RuntimeError('已停止。') from None


def retry_quiet(send, cancelled, quiet, grace):
    """send(attempt, retry) up to three times. A try that brings no new content for `quiet` seconds is stuck: it is
    hung up and must end within `grace` before the next one goes out (review 12-04: a total limit cut a summary
    still being written; the next try went out while the old stream or process still ran). retry marks every send
    after the first in the ledger. A connector that cannot stream can set its own longer silence limit."""
    import threading
    import time
    sent = []

    def once():
        attempt, done, left = threading.Event(), False, []
        heard = watch(attempt)  # each connector's reader beats it for every piece of content
        retry = bool(sent)
        sent.append(True)
        token = SINGLE_TRY.set(True)  # these three tries are all there are: the connector does not retry inside
        try:
            done, value = _waited(lambda: send(attempt, retry), cancelled, lambda: time.monotonic() - heard.beat > (heard.silence_limit or quiet), left)
        finally:
            try:
                if not done:  # stuck, stopped or failed: its socket shut, its process killed (still SINGLE_TRY, so
                    attempt.set()  # an ended CLI's leftover children are ended too: connectors._kill)
                    hang_up(attempt)
                    for worker in left:
                        worker.join(grace)
                    # also when the try failed by itself: a retry must not go out beside a process still running
                    if any(worker.is_alive() for worker in left) or watch(attempt).unstopped:
                        raise RequestFailure('上一次请求停不下来，没有再发。')
            finally:
                SINGLE_TRY.reset(token)
        if not done:
            minutes = max(1, round((heard.silence_limit or quiet) / 60))
            raise RequestFailure(f'{minutes} 分钟没有新内容，重新发。', retryable=True, retry_after=0)
        return value
    return request_with_retry(once, cancelled)


SKIP = {'.git', '.godot', '.import', 'node_modules', '__pycache__', '.venv', 'venv', '.memorynet'}
MAX_READ, MAX_WRITE, MAX_LIST = 60000, 2 * 1024 * 1024, 400
MAX_SCAN, MAX_SCAN_BYTES = 4000, 4 * 1024 * 1024  # search_project: how many files, and how big one may be to read
CHAT_STEPS, CHANGE_STEPS = 24, 150
WEB_SEARCH = {'type': 'web_search'}


def _function(name, description, properties, required):
    return {'type': 'function', 'name': name, 'description': description, 'strict': False,
            'parameters': {'type': 'object', 'properties': properties, 'required': required, 'additionalProperties': False}}


PROJECT_TOOLS = [
    _function('list_files', '列出文件。相对路径从项目根目录算；写绝对路径可以看电脑上别处的文件夹。recursive=true 时包括子文件夹。',
              {'path': {'type': 'string', 'description': '文件夹，默认 "."'}, 'recursive': {'type': 'boolean'}}, []),
    _function('read_file', '读取带行号的文本。只需一段时填 start_line 和 end_line。有日期或关键词时，可先用 search_project 定位。相对路径从项目根目录算，也可用绝对路径（账号密钥除外）。',
              {'path': {'type': 'string'}, 'start_line': {'type': 'integer'}, 'end_line': {'type': 'integer'}}, ['path']),
    _function('search_project', '在项目里找一个词或一句原文，返回「文件:行号: 那一行」；只读，用来定位，不必整段读大文件。',
              {'pattern': {'type': 'string', 'description': '要找的词或原文片段（按普通文字找，不分大小写）'},
               'path': {'type': 'string', 'description': '要查的文件或文件夹，默认整个项目；也可以写绝对路径'},
               'max_hits': {'type': 'integer', 'description': '最多返回多少处，默认 60'}},
              ['pattern']),
    _function('write_file', '写入（新建或整体覆盖）项目里的一个文本文件。',
              {'path': {'type': 'string'}, 'content': {'type': 'string'}}, ['path', 'content']),
    _function('replace_in_file', '把文件里的一段原文换成新内容。old 必须在文件里恰好出现一次（除非 replace_all=true）。',
              {'path': {'type': 'string'}, 'old': {'type': 'string'}, 'new': {'type': 'string'}, 'replace_all': {'type': 'boolean'}},
              ['path', 'old', 'new']),
]

_EN_PROJECT_TOOLS = {
    'list_files': ('List files. Relative paths are based on the project root. Use an absolute path for another folder. '
                   'Set recursive to true to include subfolders.', {'path': 'Folder, defaults to "."'}),
    'read_file': ('Read numbered lines of a text file. Use start_line and end_line for an excerpt. Use search_project '
                  'first to locate a keyword or date. Relative paths start at the project root. Absolute paths are '
                  'supported, except for account credentials.', {}),
    'search_project': ('Find literal text in project files. Returns file, line number, and matching line. '
                       'Read-only.', {'pattern': 'Literal word or text', 'path': 'Project-relative or absolute path. Defaults to the whole project.',
                                      'max_hits': 'Maximum hits, defaults to 60'}),
    'write_file': ('Create or fully replace a project text file.', {}),
    'replace_in_file': ('Replace text in a file. The old text must appear exactly once unless replace_all is true.', {}),
    'run_command': ('Run a PowerShell command from the project folder and return its exit code and output. '
                    'Use for tests, builds, and installing project dependencies.', {'timeout_seconds': 'Defaults to 120 seconds'}),
}


def project_tools(project, *, english=False, readonly=False, commands=False):
    # The web page is the browser plugin's now (preview.py only serves the folder; 2026-11-06).
    tools = list(READ_TOOLS if readonly else PROJECT_TOOLS)
    if commands:
        tools.append(COMMAND_TOOL)
    if english:
        for i, tool in enumerate(tools):
            description, fields = _EN_PROJECT_TOOLS[tool['name']]
            properties = tool['parameters']['properties']
            tools[i] = _function(tool['name'], description,
                                 {key: {**value, 'description': fields[key]} if key in fields else value
                                  for key, value in properties.items()}, tool['parameters']['required'])
    return tools


def keep_shots(journal, images):
    """Screenshots a plugin returned go into her work record too (the old preview tool kept them; 2026-11-06)."""
    for name, data, _kind in images if journal else ():
        try:
            journal.activate()
            journal.append('截图', {'来源': name, '进度预览': True}, image=data)
        except Exception:
            pass


# Calling is no longer a tool (user 2026-11-06): a member's @ uses the same names as the user's @.
# the software already reads in the user's own messages. A tool disappeared here and nothing took its place.

READ_TOOLS = [t for t in PROJECT_TOOLS if t['name'] in ('list_files', 'read_file', 'search_project')]
# In change rounds (user decision 2026-10-27: at maximum permissions; 2026-11-06: every approved change round, as
# Codex and Claude have, so the tests can be run).
COMMAND_TOOL = _function('run_command', '在项目文件夹里运行一条 PowerShell 命令，返回退出码和输出。用来跑测试、构建、安装这个项目需要的依赖。',
                         {'command': {'type': 'string'}, 'timeout_seconds': {'type': 'integer', 'description': '默认 120 秒'}},
                         ['command'])
PROJECT_WRITE_TOOLS = frozenset(t['name'] for t in PROJECT_TOOLS if t not in READ_TOOLS) | {COMMAND_TOOL['name']}
COMMAND_OUTPUT = 8000


def git_status_args(command):
    match = re.fullmatch(r'git(?:\.exe)?[ \t]+status((?:[ \t]+(?:-s|-b|-sb|-bs|--short|--branch|--porcelain(?:=v[12])?))*)',
                         str(command).strip(), re.I)
    return match[1].split() if match else None


def git_status_argv(root, options):
    """Disable optional index writes and programs Git can launch while checking status."""
    import os
    import subprocess
    git = find_git()
    if not git:
        raise ValueError('没有找到 Git。')
    argv = [git, '-C', pathlib.Path(root).as_posix(), '--no-pager', '--no-optional-locks', '-c', 'core.fsmonitor=false']
    flags = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
    filters = subprocess.run([*argv, 'config', '--null', '--name-only', '--get-regexp', r'^filter\..*\.(clean|process|required)$'],
                             cwd=root, capture_output=True, timeout=5, **flags)
    if filters.returncode not in (0, 1):
        raise ValueError('无法安全读取 Git 的状态配置。')
    for key in filter(None, filters.stdout.decode('utf-8').split('\0')):
        argv.extend(('-c', key + ('=false' if key.endswith('.required') else '=')))
    return [*argv, 'status', '--ignore-submodules=dirty', *options]


def git_read_args(command):
    if (status := git_status_args(command)) is not None:
        return 'status', status
    log = re.fullmatch(r'git(?:\.exe)?[ \t]+log((?:[ \t]+(?:--oneline|-[1-9][0-9]?|--max-count=[1-9][0-9]?)){1,2})',
                       str(command).strip(), re.I)
    options = log[1].lower().split() if log else []
    if options.count('--oneline') == 1:
        return 'log', options
    return None


def git_read_argv(root, read):
    action, options = read
    if action == 'status':
        return git_status_argv(root, options)
    if not (git := find_git()):
        raise ValueError('没有找到 Git。')
    return [git, '-C', pathlib.Path(root).as_posix(), '--no-pager', '--no-optional-locks',
            'log', '--no-show-signature', '-20', *options, '--']


def direct_test_command(command):
    """Recognize a direct test invocation for model choice and progress, never for permission."""
    simple = str(command).strip().removeprefix('&').strip()
    python = r'(?:python(?:\d+(?:\.\d+)?)?|py)(?:\.exe)?'
    executable = rf'(?:"(?:[^"\r\n]*[\\/])?{python}"|(?:[^\s"]*[\\/])?{python})'
    tests = (rf'{executable}\s+(?:-B\s+)?-m\s+(?:unittest|pytest|memorynet\.testrun)\b.*|'
             r'(?:pytest(?:\.exe)?|npm\s+test|cargo\s+test|go\s+test|dotnet\s+test)\b.*')
    return not re.search(r'[;|&\r\n`]', simple) and bool(re.fullmatch(tests, simple, re.I))
# 历史到这个量（字符数，中文约一字一 token，英文约四字一 token）才把早先读过的内容换成一句话：平常不动，
# 因为每改一次历史，前面攒下的缓存就整段失效重算（2026-11-06 实测：每 4 轮的瘦身让一轮里 40,584 个未命中
# token 白花，占那次未命中的 47%）。
# Unknown models get a generous fallback trigger, not a claim about their actual capacity.
SWELL_AT = 900_000
# Published token windows, conservatively estimated as one character per token. Leave 10% for wire overhead.
WINDOWS = {
    'gpt-6.1': 1_050_000,           # developers.openai.com/api/docs/models/gpt-6.1-sol (2026-11-14)
    'gpt-6': 1_050_000,
    'deepseek-flash': 1_048_576,    # api-docs.deepseek.com/api/list-models (checked 2026-11-06)
    'deepseek-v4-pro': 1_048_576,
    'deepseek-reasoner': 128_000,
    'gpt-5': 400_000,               # platform.openai.com/docs/models
    'gpt-4o': 128_000,
}


def window_for(model='', subscription=False):
    """Match a model family and its suffixes, without matching unrelated names such as gpt-60."""
    name = str(model or '').strip().lower()
    for family in sorted(WINDOWS, key=len, reverse=True):
        if name == family or name.startswith(family + '-'):
            # ChatGPT subscriptions publish 500K for GPT-6/6.1, not the API's 1.05M window.
            return 500_000 if subscription and family in ('gpt-6', 'gpt-6.1') else WINDOWS[family]
    return None


def swell_at(model='', context_window=None):
    """How much history a model may hold before old tool results are folded away."""
    window = context_window or window_for(model)
    return int(window * 0.9) if window else SWELL_AT


def clip(text, limit):
    """Head and tail of a long tool result with the cut said in words (2026-11-06: results were cut to their head
    with no word of it, so a member edited against text she never saw; errors usually sit at the end)."""
    text = str(text)
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    return (text[:head] + f'\n……（中间省略 {len(text) - limit} 字；要看完整内容，请分段读）……\n' + text[-tail:])


def tool_loop(history, request, cancelled, run_tool=None, *, responses=False, max_steps=CHAT_STEPS,
              label='ChatGPT', action='', progress=None, capture=None, on_text=None, model='', journal=None,
              catalog=None, context_window=None, context_chars=0, user_content=None):
    """One tool loop; adapters only send requests and encode images in their wire format."""
    budget = swell_at(model, context_window)
    def ask(no_tools=False):
        if cancelled.is_set():
            raise RuntimeError('已停止。')
        # This is a conservative text budget, not an exact tokenizer; the remaining 10% is headroom for the wire
        # format and non-text inputs. An oversized opening or four recent results cannot be fixed by folding.
        if (context_window or window_for(model)) and chars(history) + context_chars > budget:
            raise RuntimeError('这一轮上下文按保守容量估算仍然过大，已停止发送。请减少开头携带的内容，或分段读取工具结果后重试。')
        attempted = False
        def send():
            nonlocal attempted
            emit = on_text if not attempted else None
            attempted = True
            # A retried stream may differ; the final reply replaces the partial display.
            return request(no_tools, emit) if on_text else request(no_tools)
        import time
        w = watch(cancelled)

        def silent():
            # Armed only once a stream opened: a plain (non-streamed) answer has no words to count before it ends.
            quiet = time.monotonic() - w.beat
            return quiet if w.armed and quiet > SILENT_STREAM else 0
        while True:
            w.beat, w.armed = time.monotonic(), False
            started = time.monotonic()

            def attempt(mine=w.generation):
                _attempt.set(mine)  # in the worker's own context copy only
                return request_with_retry(send, cancelled)
            done, reply = _waited(attempt, cancelled, silent)
            if done:
                break
            w.generation += 1  # the abandoned reader stops at its next line
            history.append({'role': 'user', 'content': stalled('等模型回复', time.monotonic() - started)})
        if journal:
            journal.event('回复', reply[1] if responses else reply)
        if responses:
            text, items = reply
            kept = [i for i in items if i.get('type') in ('reasoning', 'function_call', 'message')]
            calls = [(i.get('call_id'), i.get('name', ''), i.get('arguments', '{}'))
                     for i in items if i.get('type') == 'function_call']
        else:
            text = reply.get('content') or ''
            raw_calls = reply.get('tool_calls') or []
            item = {'role': 'assistant', 'content': text, 'tool_calls': raw_calls}
            if 'reasoning_content' in reply:
                item['reasoning_content'] = reply['reasoning_content']
            kept = [item] if raw_calls else []
            calls = [(i.get('id', ''), (i.get('function') or {}).get('name', ''),
                      (i.get('function') or {}).get('arguments')) for i in raw_calls]
        return text, kept, calls

    def wrap_up(why):
        history.append({'role': 'user', 'content': why + '这一轮不能再调用工具，也不能再改文件。请直接用文字收尾：'
                        '做了什么（改了哪些文件、各改了什么）；还没做完的；没验证过的。'})
        text, _kept, _calls = ask(True)
        return text.strip()

    worked = False
    previous, repeats = None, 0
    old_results = []
    stalls = []
    pending_card = ''
    pending_said = ''

    def with_card(text):
        # 2026-12-02: DeepSeek wrote the whole analysis beside a handoff, then only "已经登记好" reached the chat.
        if pending_said and pending_said not in text:
            text = pending_said + '\n\n' + text
        return text + pending_card if pending_card and not separate_question_tags(text)[1] else text

    def stalled(where, seconds):
        """Every stall: the hung step is cut and she goes on in this round. The round never stops by itself (user
        2026-11-13); from the second on, 等你处理 shows how often and offers 停止."""
        minutes = max(1, round(seconds / 60))
        stalls.append((where, minutes))
        if journal and hasattr(journal, 'append'):
            try:
                journal.append('卡住', {'步骤': where, '分钟': minutes, '第几次': len(stalls), '处理': '已中断，接着做'})
            except Exception:
                pass  # the record never decides whether she goes on
        return f'上一步卡住了 {minutes} 分钟，已经中断，请接着做。'

    def run_watched(name, arguments):
        """A command whose process has ended but whose result does not come back is stuck; a running one never is."""
        import time
        w = watch(cancelled)
        w.proc, w.ended, started = None, None, time.monotonic()

        def gone():
            proc = w.proc
            if proc is None or proc.poll() is None:
                w.ended = None
                return 0
            w.ended = w.ended or time.monotonic()
            return time.monotonic() - started if time.monotonic() - w.ended >= STALL_AFTER_EXIT else 0
        done, value = _waited(lambda: run_tool(name, arguments), cancelled, gone)
        w.proc = None
        return value if done else stalled('运行命令', value)

    def chars(value):
        # Image URLs and encrypted reasoning are opaque encodings: their wire length is not their token cost.
        if isinstance(value, str):
            return len(value)
        if isinstance(value, list):
            return 2 + sum(chars(item) + 2 for item in value)
        if isinstance(value, dict):
            return 2 + sum(len(key) + 6 + chars(body) for key, body in value.items()
                           if key not in ('image_url', 'encrypted_content'))
        return 0

    # 开头那段（身份、记忆、聊天记录）一进这一轮就在那儿了（user 2026-11-06：把它也算进“这一轮攒下的”，
    # 于是开工就超过门槛，每一步都收起一遍，读过的东西 4 步后就没影了，只能重读）。
    opening, start = chars(history) + context_chars, len(history)

    def room():
        """Only the remaining budget is available; an oversized opening grants no extra room."""
        return max(0, budget - opening)

    def spent():
        """只算这一轮的工具结果：开头那段不是这一轮攒下的。"""
        return sum(chars(item.get('output') or item.get('content') or '') for item in history[start:]
                   if item.get('role') == 'tool' or item.get('type') == 'function_call_output')

    def swell(step):
        """Nearly full only: what was read early becomes one line saying it was read. The last four rounds stay
        exact for the edit or test being diagnosed right now."""
        if spent() < room() and chars(history) + context_chars < budget:
            return
        eligible = [r for r in old_results if r[0] < step - 4]
        saved = sum(max(0, len(item[key]) - len(brief)) for _round, item, key, brief, _read in eligible)
        # Batch enough old results to reclaim useful headroom, rather than rewriting one result each step.
        # If recent results/opening leave no room, the send guard stops instead of thrashing the cache.
        reserve = min(int(budget * 0.20), max(2000, int(room() * 0.40)))
        if not eligible or saved < reserve:
            return
        for _round, item, key, brief, _read in eligible:
            item[key] = brief
        old_results[:] = [r for r in old_results if r[0] >= step - 4]

    from . import progress as _progress
    inbox = _progress.INBOX.get()

    def interjections():
        """What the user sent while she worked goes in with the next request (user 2026-11-13)."""
        try:
            taken = _progress.interjections(inbox) if inbox is not None else []
        except Exception:
            return []  # the inbox never stops the work; undelivered words still go after the round
        for _rid, said, pictures in taken:
            content = _progress.INTERJECTION + said
            if pictures and responses:
                content = [{'type': 'input_text', 'text': content}] + [
                    {'type': 'input_image', 'image_url': _progress.image_url(raw, kind)} for _, raw, kind in pictures]
            elif pictures:
                content = user_content(content, pictures)
            history.append({'role': 'user', 'content': content})
        return [rid for rid, _, _ in taken]

    for _step in range(max_steps):
        if _step:
            swell(_step)
        heard = interjections()
        if heard:
            pending_card = pending_said = ''  # she spoke: what was written before may be what she took back
        text, kept, calls = ask()
        if heard:
            try:
                inbox.delivered(heard)
            except Exception:
                pass
        if not calls:
            if text.strip():
                return with_card(text)
            if not worked:
                raise RuntimeError(f'{label} 返回了空回复。')
            history.extend(kept)
            return with_card(wrap_up('你刚才最后一条没有写字。') or '（这一轮用工具做了事，但没有写说明。）')
        worked = True
        pending_card = pending_said = ''
        history.extend(kept)
        stuck = False
        for call_id, name, arguments in calls:
            dispatch_error = None
            if catalog is not None:
                name, arguments, dispatch_error = catalog.resolve(name, arguments)
            if cancelled.is_set():
                raise RuntimeError('已停止。')
            try:
                args = json.loads(arguments or '{}')
                signature = name, json.dumps(args, sort_keys=True, ensure_ascii=False)
            except (ValueError, TypeError):
                args = None
                signature = name, str(arguments)
            repeats = repeats + 1 if signature == previous else 1
            previous = signature
            stuck = stuck or repeats >= 4
            dispatched = not stuck and not dispatch_error and run_tool is not None
            if journal and dispatched:
                journal.event('工具调用', {'id': call_id, 'name': name, 'arguments': arguments})
            if progress is not None:
                try:
                    progress(name, arguments)
                except Exception:
                    pass  # UI updates never stop the work.
            if stuck:
                output = '连续重复同一个调用，已停止执行。请用文字说明目前进度和卡在哪里。'
            else:
                try:
                    output = (dispatch_error if dispatch_error else
                              run_watched(name, arguments) if run_tool and name == 'run_command' else
                              run_tool(name, arguments) if run_tool else '错误：这一轮没有可用的工具。')
                except Exception:
                    if journal:
                        journal.event('工具结果', {'id': call_id, 'name': name, 'status': '未成功'})
                    raise
                if getattr(getattr(run_tool, '__self__', None), 'made_progress', False):
                    previous, repeats = None, 0
                elif repeats == 3:
                    output = str(output) + '\n连续重复同一个调用，尚无新进展。请换一种做法；再次重复会停止工具并收尾。'
            original = str(output)
            if dispatched and name == 'handoff' and original.startswith('已登记'):
                # A native handover can be followed by a receipt without the just-authored words and question card.
                said, tags = separate_question_tags(text)
                # Visible words only: an action block here would be read again from the final reply (Codex 2026-12-02).
                pending_said = strip_leftover_tags(strip_tool_calls(said or '')).strip()
                if tags and take_question_card(tags)[1]:
                    pending_card = tags
            if journal:
                journal.event('工具结果', {'id': call_id, 'name': name, 'output': original,
                                         'status': '' if dispatched else '未执行'})
            output = clip(original, MAX_READ)
            key = 'output' if responses else 'content'
            item = ({'type': 'function_call_output', 'call_id': call_id} if responses else
                    {'role': 'tool', 'tool_call_id': call_id})
            if (not stuck and len(output) >= 2000 and isinstance(args, dict) and
                    (name == 'read_file' and not original.startswith('错误：') or
                     name == 'run_command' and original.startswith('退出码 0\n'))):
                size = f'原工具结果 {len(original)} 字、{len(original.encode("utf-8"))} 字节'
                read = None
                if name == 'read_file':
                    read = (signature, hashlib.sha256(original.encode('utf-8')).digest())
                    brief = (f'之前读过 {args.get("path", "")}（请求第 {args.get("start_line", 1)} 行至 '
                             f'{args.get("end_line") or "末尾"}，{size}）；需要内容请再次 read_file。')
                else:
                    brief = f'之前运行过命令 {args.get("command", "")}（退出码 0，{size}）；需要细节请重新检查。'
                prior = next((r for r in reversed(old_results) if read is not None and r[4] and r[4][0] == signature), None)
                if prior and prior[4] == read:
                    old_results.remove(prior)
                    old_results.append((_step, *prior[1:]))  # Keep the original while the new result refers to it.
                    output = f'{args.get("path", "")} 本次读取的内容与前一次完全一致，原文见前一次工具结果。'
                elif len(brief) < len(output):
                    old_results.append((_step, item, key, brief, read))
            item[key] = output
            history.append(item)
        if capture:
            history.extend(capture())
        if stuck:
            text = wrap_up('连续重复同一个调用，已经停下工具。')
            return '（连续重复调用，工具已停下，下面是收尾说明。）\n\n' + (text or '这一轮没有写出收尾说明。')
    text = wrap_up(f'工具已经用满 {max_steps} 轮。')
    if text:
        return with_card(f'（工具已用满 {max_steps} 轮，{action}停在这里，下面是收尾说明。）\n\n' + text)
    raise RuntimeError('GPT 调用工具的次数太多，这一轮先停下。' if responses else
                       f'{label} 连续调用工具超过 {max_steps} 轮仍没有给出回答，已停下。')


def _secret(path):
    """Accounts, keys and logins: never read or written by a member, whatever her permissions (the one hard line kept
    when the user opened reading up, 2026-11-06). Leswi's own and the old apps' account folders, and the official
    CLIs' login files. Also the user's own notepad (notepad.py, 11-26): hers alone, no member reads it."""
    parts = [p.casefold() for p in path.parts]
    if 'accounts' in parts and 'aiworkbench' in parts:
        return True
    if path.is_relative_to((APP_DATA / 'notepad').resolve()):
        return True
    name = path.name.casefold()
    parent = path.parent.name.casefold()
    return (parent == '.codex' and name == 'auth.json') or (parent == '.claude' and name == '.credentials.json') \
        or (name == '.claude.json' and path.parent == pathlib.Path.home())


class PluginTools:
    """A round with no folder (plain chat): only the shared MCP plugins the user listed, e.g. web search (2026-11-06)."""
    def __init__(self):
        self.bridge, self.images, self.shots, self.made_progress, self.journal = None, [], [], False, None

    def run(self, name, arguments):
        if str(name).startswith('mcp__') and self.bridge:
            return self.bridge.call(name, arguments)
        return '错误：这一轮没有这个工具：' + str(name)

    def take_images(self):
        images = self.bridge.take_images() if self.bridge else []
        self.shots += images
        keep_shots(self.journal, images)
        return images


class ProjectTools:
    """reach: the member's own tools (user 2026-11-06, "直接放开读取"): reading goes anywhere on this computer by an
    absolute path, accounts and keys excepted; free (maximum permissions on): writing too. Without reach (the preview
    server's own file checks) everything stays inside the folder, as before."""
    def __init__(self, project, read_only=False, commands=False, reach=False, free=False, project_gate=None, before_change=None):
        self.root = pathlib.Path(project).resolve()
        self.project_gate = project_gate
        self.before_change = before_change
        self.read_only = read_only
        self.commands = commands and not read_only
        self.reach = reach
        self.free = free and reach and not read_only
        self.claimed_files = None
        self.changed = []
        self.images = []
        self.made_progress = False
        self.bridge = None  # the round's MCP plugins (mcp_client.Bridge), when the user listed any
        self.journal = None
        self.cancelled = None  # the round's stop (threading.Event): a running command is ended when it is set

    def take_images(self):
        """The pictures the round's tools made since the last call: for her to look at. A copy stays in shots, so
        the user sees them under her answer too (2026-11-06: DeepSeek said "截图在下面" and the user got nothing)."""
        images, self.images = self.images, []
        images = images + (self.bridge.take_images() if self.bridge else [])
        self.shots = getattr(self, 'shots', []) + images
        keep_shots(self.journal, images)
        return images

    def run_command(self, command, timeout_seconds=120):
        """Runs in the project folder; its effects reach wherever the command does (that is what the user allowed)."""
        import os
        import subprocess
        import tempfile
        if self.cancelled is not None and self.cancelled.is_set():
            raise RuntimeError('已停止。')
        flags = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
        script = '[Console]::OutputEncoding = [Text.Encoding]::UTF8; $OutputEncoding = [Text.Encoding]::UTF8; ' + str(command)
        argv = ['powershell', '-NoProfile', '-NonInteractive', '-Command', script]
        if self.project_gate is not None and (git := git_read_args(command)):
            argv = git_read_argv(self.root, git)
            if self.cancelled is not None and self.cancelled.is_set():
                raise RuntimeError('已停止。')
        try:  # maximum permissions: as long as she asks for (the user can stop it); otherwise up to 10 minutes
            limit = max(5, int(timeout_seconds or 120) if self.free else min(int(timeout_seconds or 120), 600))
        except (TypeError, ValueError):
            limit = 120
        # Output goes to a file, not a pipe: a server the command started (npm run dev, a test server) keeps a pipe
        # open after powershell ends, and reading it would hang the whole round (2026-11-06).
        with tempfile.TemporaryFile() as sink:
            proc = spawn(argv, cwd=self.root, stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.STDOUT, **flags)
            if self.cancelled is not None:
                watch(self.cancelled).proc = proc  # the round's watcher sees whether it is still alive
            # Waited in short steps so a stop ends the command too (user 2026-11-09: DeepSeek, at maximum permissions,
            # did not stop when the user pressed 停止 -- a command can have a long timeout then).
            import time
            deadline, code, stopped, gone = time.monotonic() + limit, None, False, True
            while True:
                try:
                    code = proc.wait(timeout=max(0.05, min(0.5, deadline - time.monotonic())))
                    break
                except subprocess.TimeoutExpired:
                    if self.cancelled is not None and self.cancelled.is_set():
                        stopped = True
                        gone = kill_tree(proc)
                        break
                    if time.monotonic() >= deadline:
                        gone = kill_tree(proc)
                        break
            sink.seek(0)
            out = sink.read().decode('utf-8', 'replace')
        if stopped:
            raise RuntimeError('已停止。' if gone else '已停止，但它启动的程序没能确认全部退出。')
        if code is None:
            ended = '已连同它启动的程序一起停止' if gone else '已让它和它启动的程序停止，但没能确认全部退出，工作文件夹可能仍被占用'
            return (f'超时（{limit} 秒）没有结束，{ended}。项目网页已由软件开成本地网址（见本轮开头），不用自己起服务。\n'
                    + (clip(out, COMMAND_OUTPUT) if out.strip() else '（没有输出）'))
        # Only a direct test invocation with a test summary counts, not `echo pytest` or an arbitrary command.
        summary = re.search(r'Ran \d+ tests? in |\d+ (?:passed|failed)|test result:|(?:通过|失败|总计).*\d+', out)
        self.made_progress = bool(summary and direct_test_command(command))
        return f'退出码 {code}\n' + (clip(out, COMMAND_OUTPUT) if out.strip() else '（没有输出）')

    def _path(self, rel, write=False):
        path = (self.root / str(rel or '.')).resolve()
        if self.reach and _secret(path):
            raise ValueError('账号、密钥、登录信息和用户的记事本不读也不改。')
        inside = path == self.root or path.is_relative_to(self.root)
        if write and self.claimed_files is not None:
            if not inside or not any(path == self.root / name for name in self.claimed_files):
                raise ValueError('请只改本项认领的文件。')
            if path.is_file() and path.stat().st_nlink > 1:
                raise ValueError('不能通过硬链接修改认领文件。')
        if self.reach and not inside and (not write or self.free):
            return path  # anywhere: reading always, writing at maximum permissions
        if not inside:
            raise ValueError('只能改绑定的项目文件夹里的文件。' if self.reach else '只能操作绑定的项目文件夹里的文件。')
        parts = set(path.relative_to(self.root).parts)
        if '.memorynet' in parts and write or (SKIP & parts and not (self.reach and not write)):
            raise ValueError('这个文件夹不让动：' + str(rel))  # .memorynet holds the checkpoints: never written
        # A hardlink has no unique resolved target; another name may be outside the project.
        if (write or not self.reach) and not self.free and path.is_file() and path.stat().st_nlink > 1:
            raise ValueError('不能操作硬链接文件：无法确认其他链接是否在项目内。')
        return path

    def _rel(self, path):
        return path.relative_to(self.root).as_posix() or '.' if path.is_relative_to(self.root) else str(path)

    def _entries(self, folder, recursive):
        for p in folder.iterdir():
            # Heavy or internal folders are not walked into on their own; asking for one by path still lists it.
            if p.is_dir() and p.name in SKIP and not (SKIP & set(folder.parts)):
                continue
            try:
                self._path(p)
            except ValueError:
                continue
            yield p
            # Validate before descending; rglob follows Windows junctions outside the project.
            if recursive and p.is_dir() and not p.is_symlink() and not p.is_junction():
                yield from self._entries(p, True)

    def list_files(self, path='.', recursive=False):
        folder = self._path(path)
        if not folder.is_dir():
            raise ValueError('不是文件夹：' + str(path))
        items = self._entries(folder, recursive)
        out = []
        for p in sorted(items):
            out.append(self._rel(p) + ('/' if p.is_dir() else f'  ({p.stat().st_size} 字节)'))
            if len(out) >= MAX_LIST:
                out.append('……（太多了，只列出前 %d 个）' % MAX_LIST)
                break
        return '\n'.join(out) or '（空文件夹）'

    def read_file(self, path, start_line=1, end_line=None):
        from .attachments import decode
        file = self._path(path)
        if not file.is_file():
            raise ValueError('没有这个文件：' + str(path))
        lines = decode(file.read_bytes()).splitlines()
        start = max(1, int(start_line or 1))
        end = min(len(lines), int(end_line or len(lines)))
        text = '\n'.join(f'{i}: {lines[i - 1]}' for i in range(start, end + 1))
        # 只留一道截断（user 2026-11-06）：这里原来先按头切一次，tool_loop 又按头尾切一次，读长文件时
        # 第二次切的是已经切过的文本，中间那半永远看不到。现在交给 tool_loop 的 clip 一处切，头和尾都在。
        return f'{self._rel(file)}（共 {len(lines)} 行）\n' + text

    def search_project(self, pattern, path='.', max_hits=60):
        """Read-only: says where a word sits, so one line can be found without reading a whole file into the round
        (2026-11-06: reading big files was what filled the history and got results cut)."""
        from .attachments import decode
        needle = str(pattern or '')
        if not needle.strip():
            raise ValueError('要找什么？请给一个词或一句原文。')
        target = self._path(path)
        files = [target] if target.is_file() else list(self._entries(target, True))
        try:
            limit = max(1, min(int(max_hits or 60), 200))
        except (TypeError, ValueError):
            limit = 60
        folded = needle.casefold()
        hits, scanned, skipped = [], 0, 0
        for file in files:
            if not file.is_file():
                continue
            if scanned >= MAX_SCAN:
                skipped += 1  # past the file budget: not searched
                continue
            try:
                raw = file.read_bytes()
            except OSError:
                skipped += 1
                continue
            if len(raw) > MAX_SCAN_BYTES or b'\x00' in raw[:4096]:  # binary or too big to be worth it
                skipped += 1
                continue
            try:
                text = decode(raw)
            except ValueError:
                skipped += 1
                continue
            scanned += 1
            for number, line in enumerate(text.splitlines(), 1):
                if folded in line.casefold():
                    hits.append(f'{self._rel(file)}:{number}: {line.strip()[:200]}')
                    if len(hits) >= limit:
                        break
            if len(hits) >= limit:
                break
        said = f'在 {scanned} 个文件里找「{needle}」'
        if not hits:
            return said + '：没有找到。' + (f'（另有 {skipped} 个文件没找：二进制、太大，或已超过 {MAX_SCAN} 个文件）' if skipped else '')
        more = '（只给到上限，换更具体的词或指定 path 再找）' if len(hits) >= limit else ''
        scanned_note = f'（另有 {skipped} 个文件没找：二进制、太大，或已超过 {MAX_SCAN} 个文件）' if skipped else ''
        return f'{said}：{len(hits)} 处{more}{scanned_note}\n' + '\n'.join(hits)

    @staticmethod
    def _same_endings(original, new):
        """New text follows the file's own line endings (GPT writes \n; many Windows files use \r\n)."""
        return new.replace('\r\n', '\n').replace('\n', '\r\n') if '\r\n' in original else new

    def write_file(self, path, content):
        from .attachments import decode
        file = self._path(path, write=True)
        content = str(content)
        if file.is_file():
            try:
                content = self._same_endings(decode(file.read_bytes()), content)
            except ValueError:
                pass
        data = content.encode('utf-8')
        if len(data) > MAX_WRITE and not self.free:
            raise ValueError('内容太大。')
        file.parent.mkdir(parents=True, exist_ok=True)
        changed = not file.exists() or file.read_bytes() != data
        file.write_bytes(data)
        self.made_progress = changed
        self.changed.append(self._rel(file))
        return f'已写入 {self._rel(file)}（{len(data)} 字节）'

    def replace_in_file(self, path, old, new, replace_all=False):
        from .attachments import decode
        file = self._path(path, write=True)
        text = decode(file.read_bytes())
        old, new =self._same_endings(text, old), self._same_endings(text, new)
        count = text.count(old)
        if count == 0:
            raise ValueError('原文没有找到，没有改。先 read_file 看一下现在的内容。')
        if count > 1 and not replace_all:
            raise ValueError(f'原文出现了 {count} 次，没有改。请给更长、唯一的原文，或者 replace_all=true。')
        # bytes, not write_text: Windows text mode would turn the file's own \r\n into \r\r\n
        replaced = text.replace(old, new) if replace_all else text.replace(old, new, 1)
        data = replaced.encode('utf-8')
        changed = file.read_bytes() != data
        file.write_bytes(data)
        self.made_progress = changed
        self.changed.append(self._rel(file))
        return f'已修改 {self._rel(file)}（替换 {count if replace_all else 1} 处）'

    def run(self, name, arguments):
        """One tool call from GPT. Errors go back to GPT as text, so it can correct itself."""
        self.made_progress = False
        if str(name).startswith('mcp__'):  # a shared MCP plugin the user listed (mcp_list.py)
            return self.bridge.call(name, arguments) if self.bridge else '错误：这一轮没有可用的插件。'
        try:
            args = json.loads(arguments or '{}')
            allowed = ('list_files', 'read_file', 'search_project') if self.read_only else ('list_files', 'read_file', 'search_project', 'write_file', 'replace_in_file') \
                + (('run_command',) if self.commands else ())
            if name not in allowed:
                raise ValueError('这一轮只能读，不能改文件。' if name in ('write_file', 'replace_in_file') else
                                 '这一轮不能运行命令。' if name == 'run_command' else '没有这个工具：' + name)
            if name in PROJECT_WRITE_TOOLS and not (name == 'run_command' and self.project_gate is not None
                                                     and git_read_args(args.get('command'))):
                if self.before_change and (reason := self.before_change(name, args)):
                    return reason
                if self.project_gate and (reason := self.project_gate()):
                    return reason
            return getattr(self, name)(**args)
        except Exception as exc:
            return '错误：' + str(exc)
