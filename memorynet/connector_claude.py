"""Claude CLI arguments, text and receipts; moved unchanged from connectors (D)."""
import base64
import json
import pathlib
from . import mcp_list

def progress_event(event):
    """Only model output and tool results reset the chat silence clock."""
    kind = event.get('type')
    if kind == 'assistant':
        return True
    if kind == 'stream_event':
        return (event.get('event') or {}).get('type') == 'content_block_delta'
    if kind == 'user':
        return any(isinstance(block, dict) and block.get('type') == 'tool_result'
                   for block in (event.get('message') or {}).get('content') or [])
    return False

def _closing_text(out):
    """Everything Claude wrote after her last tool use, in order (2026-11-07: her report was lost: a background-task
    notice arrived after it, her one-line reply to the notice became the run's last "result", and only that was
    shown). Empty when the output is not stream-json or holds no text after the last tool use."""
    tail = []
    for raw in out.splitlines():
        try:
            event = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if not isinstance(event, dict) or event.get('type') != 'assistant':
            continue
        for block in (event.get('message') or {}).get('content') or []:
            if not isinstance(block, dict):
                continue
            if block.get('type') == 'tool_use':
                tail = []
            elif block.get('type') == 'text' and str(block.get('text') or '').strip():
                tail.append(block['text'].strip())
    return '\n\n'.join(tail)

def claude_args(self, output, write=False, image_paths=(), draw=False, read=None, stream=False, system=None, live=False, guarded=False):
    """system: what she knows and where we are (layers.py). Codex: the text, as its developer instructions.
    Claude: a file with it, added after Claude Code's own system prompt (not in place of it).
    live (Claude): stdin stays open for the user's interjections; measured 2026-11-13 with Claude Code 2.1.310: a
    message written mid-work is taken after the running tool's result, before her next step, and replayed on stdout."""
    from .model_choices import effort as asked
    model = ['--model', self.model] if self.model else []
    effort = asked(self)
    if effort:
        model += (['-c', 'model_reasoning_effort=' + json.dumps(effort)] if self.provider == 'codex'
                  else ['--effort', effort])
    if system and self.provider == 'codex':
        model += ['-c', 'developer_instructions=' + json.dumps(system, ensure_ascii=False)]
    elif system:
        model += ['--append-system-prompt-file', str(system)]
    text_only = getattr(self, 'text_only', False)
    memory_settings = getattr(self, 'claude_memory_settings', None)
    if text_only:
        settings = json.loads(memory_settings or '{}') | {'disableAllHooks': True}
        tools = ['--safe-mode', '--tools', '', '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}',
                 '--setting-sources', '', '--settings', json.dumps(settings)]
    elif guarded:
        readonly = self.CLAUDE_READ_TOOLS + ',' + self.CLAUDE_WEB_TOOLS + ',ToolSearch'
        tools = ['--tools=' + readonly + ',Write,Edit,Bash,PowerShell', '--add-dir', str(read),
                 '--allowedTools', readonly, '--permission-mode', 'default', '--permission-prompt-tool', 'stdio']
    elif write and getattr(self, 'max_power', False):
        # The user switched on maximum permissions for change rounds (user decision 2026-10-27): every tool,
        # commands and the web included, with no confirmations.
        tools = ['--tools', 'default', '--dangerously-skip-permissions']
    elif write:
        # A change round the user approved: like Codex (full access while changing), she can also run commands,
        # so she can run the tests and the preview page herself (2026-11-06: without a shell she could do neither).
        # Reading is open anywhere (user 2026-11-06): Read/Glob/Grep need no confirmation outside the project.
        tools = ['--tools=' + self.CLAUDE_EDIT_TOOLS + ',Bash', '--permission-mode', 'acceptEdits',
                 '--allowedTools', 'Bash,' + self.CLAUDE_READ_TOOLS]
    elif read:  # chat round (bound project or the empty chat folder): read, find and search (anywhere), and the web
        # Claude Code loads every MCP definition upfront when ToolSearch is excluded.
        read_tools = self.CLAUDE_READ_TOOLS + ',' + self.CLAUDE_WEB_TOOLS + ',ToolSearch'
        tools = ['--tools=' + read_tools, '--add-dir', str(read), '--allowedTools', read_tools]
    else:  # calls outside a chat round (bookmarks, home): no files, but the web stays
        tools = ['--tools=' + self.CLAUDE_WEB_TOOLS, '--allowedTools', self.CLAUDE_WEB_TOOLS]
    # Images go to Claude inside the stdin message itself (base64), as in the old app.
    # Measured: this Claude CLI requires stream-json output (and --verbose) with stream-json input.
    # stream: the answer is handed over while written (--include-partial-messages gives the text pieces).
    output_format = (['--output-format', 'stream-json', '--verbose'] + (['--include-partial-messages'] if stream else [])
                     + (['--input-format', 'stream-json'] if image_paths or live else [])
                     + (['--replay-user-messages'] if live else [])) if image_paths or write or stream or live else ['--output-format', 'json']
    servers = {} if text_only else mcp_list.for_request(self)
    if servers and not draw:  # the shared MCP plugins the user listed (mcp_list.py; measured 2026-11-06 with -p)
        plugin_args, allowed = mcp_list.claude_args(servers, pathlib.Path(output).parent, getattr(self, 'mcp_cache', None))
        if allowed and '--allowedTools' in tools:
            at = tools.index('--allowedTools') + 1
            tools = tools[:at] + [tools[at] + ',' + ','.join(allowed)] + tools[at + 1:]
        elif allowed:
            tools = tools + ['--allowedTools', ','.join(allowed)]
        tools = tools + plugin_args
    if memory_settings is not None and not text_only:
        tools += ['--setting-sources', '', '--settings', memory_settings]
    return model + ['-p', '--no-session-persistence'] + output_format + tools


class ClaudeTools:
    @staticmethod
    def text_delta(event):
        """The piece of answer text in one Claude stream-json event, if any."""
        inner = event.get('event') if isinstance(event, dict) and event.get('type') == 'stream_event' else None
        delta = (inner or {}).get('delta') or {}
        return delta.get('text') if (inner or {}).get('type') == 'content_block_delta' and delta.get('type') == 'text_delta' else None

    @staticmethod
    def claude_result(out):
        """One JSON object, or (stream-json) the last "result" event among many lines."""
        try:
            return json.loads(out)
        except ValueError:
            for line in reversed(out.splitlines()):
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get('type') == 'result':
                    return event
            raise RuntimeError('Claude 的输出看不懂：' + out[-300:])

    @staticmethod
    def claude_message(prompt, images, *, after=''):
        content = [{'type': 'text', 'text': prompt}]
        for name, raw, kind in images:
            content.append({'type': 'text', 'text': '图片：' + name})
            content.append({'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png' if kind == 'png' else 'image/jpeg',
                                                        'data': base64.b64encode(raw).decode('ascii')}})
        if after:
            content.append({'type': 'text', 'text': after})
        return json.dumps({'type': 'user', 'message': {'role': 'user', 'content': content}, 'parent_tool_use_id': None},
                          ensure_ascii=False) + '\n'

    @staticmethod
    def replayed_text(event):
        """The text of a user message the CLI replays (--replay-user-messages), or None for anything else."""
        if not isinstance(event, dict) or event.get('type') != 'user':
            return None
        content = (event.get('message') or {}).get('content')
        if isinstance(content, str):
            return content
        texts = [b.get('text', '') for b in content or [] if isinstance(b, dict) and b.get('type') == 'text']
        return ''.join(texts) if texts else None

    @staticmethod
    def claude_usage(data):
        """Claude's result event -> (receipt, model): usage (all calls of this run together), modelUsage (per model)
        and the CLI's own cost figure, kept as they came; model: the first in modelUsage. (None, None) without usage."""
        if not isinstance(data, dict) or not isinstance(data.get('usage'), dict) and not isinstance(data.get('modelUsage'), dict):
            return None, None
        receipt = {k: data[k] for k in ('usage', 'modelUsage', 'total_cost_usd') if k in data}
        return receipt, next(iter(data.get('modelUsage') or {}), None)



def chat_parts(prompt):
    # Keep turn-specific reference material out of Claude Code's appended system block.
    if prompt.work_context or prompt.separate_chat_context:
        return prompt.cli_parts()
    system, message = prompt.system(with_recent=False), prompt.message()
    if prompt.recent:
        message = ('[Recent chat]\n' if prompt.english else '[最近对话]\n') + prompt.message(with_recent=True)
    if prompt.delivery_span:
        start, end = prompt.delivery_span
        before, after = prompt.opening[:start].rstrip('\n'), prompt.opening[end:].lstrip('\n')
        system = '\n\n'.join(part for part in (prompt.base, before, after) if part)
        current = message if prompt.recent else (prompt.mark or '') + message
        heading = '[This round’s material]\n' if prompt.english else '[本轮材料]\n'
        message = heading + prompt.opening[start:end] + '\n\n' + current
    return system, message


def image_message(self, prompt, layered, message, images):
    before, after = prompt.sample_parts(message) if layered else (message, '')
    if after and prompt.work_context:
        # A CLI can deliver a trailing text block yet the model may answer the sample instead.
        before += ('\n\n[Read the assignment after the last image. Use that assignment, not a default example.]'
                   if prompt.english else '\n\n[最后一张图后还有本项任务。按图后分配的具体任务制作，不要套用背景里的默认项。]')
    return self.claude_message(before, images, after=after) if after else self.claude_message(before, images)


def prepare(self, prompt, layered, system, message, exe, tmp, output, paths, images, project, read, draw, native_stream, env):
    if layered and prompt.claude_chat and read and not project and not draw:
        system, message = chat_parts(prompt)
    if system:
        path = pathlib.Path(tmp) / 'system.txt'
        path.write_text(system, encoding='utf-8')
        system = path
    if images:
        message = image_message(self, prompt, layered, message, images)
    return exe, system, message


def answer(self, out, err, output, cwd, draw, drawn, collected, since):
    data = self.claude_result(out)
    self.last_model = next(iter(data.get('modelUsage') or {}), None) or getattr(self, 'last_model', None)  # for watch.py
    if data.get('is_error'):
        raise RuntimeError('Claude 返回错误：' + str(data.get('result', ''))[:800])
    text = data.get('result', '')
    closing = _closing_text(out)
    if closing and text.strip() in closing:  # the whole closing part, not only her very last line
        text = closing
    return text


def receipt(self, out, err):
    try:
        receipt, used = self.claude_usage(self.claude_result(out))
    except RuntimeError:
        receipt, used = None, None  # no result event: stopped, timed out or crashed before it
    return receipt, used or self.model
