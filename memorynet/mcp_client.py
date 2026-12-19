"""MCP plugins for the members whose tool loop Leswi runs (DeepSeek, GPT), through the official MCP SDK.

The SDK lives in its own folder beside Leswi's vendor (runtime/vendor-mcp, user approved 2026-11-06). One Bridge per
round: it offers the listed servers' tools as functions named mcp__<server>__<tool>, runs a call and returns its text;
pictures a tool returns are kept for the round's capture.
Started when first used (2026-11-06, web search in every chat round): a server whose tools are already known (the
cache file, written the first time it started) is not started with the round, only at its first call, so a round
that never uses it costs nothing. A server never seen before starts with the round, all of them side by side.
Nothing here decides which servers exist or may run unasked: that is the user's list (mcp_list.py).
"""
import asyncio
import base64
import contextlib
import json
import os
import re
import sys
import threading

from . import mcp_list
from .paths import runtime_dir
from .secret_scrub import scrub

PREFIX = 'mcp__'
START_SECONDS = 60
CALL_SECONDS = 300


def _sdk():
    """Import the SDK from runtime/vendor-mcp. pywin32 there was installed with --target, so its .pth was never
    processed: add the folders and DLL directory it would have added (measured 2026-11-06)."""
    folder = runtime_dir() / 'vendor-mcp'
    if not folder.is_dir():
        raise RuntimeError('没有装 MCP 插件需要的组件（vendor-mcp）。')
    for extra in ('', 'win32', os.path.join('win32', 'lib'), 'Pythonwin'):
        p = str(folder / extra) if extra else str(folder)
        if p not in sys.path:
            sys.path.insert(0, p)
    dlls = folder / 'pywin32_system32'
    if os.name == 'nt' and dlls.is_dir():
        os.add_dll_directory(str(dlls))
    import mcp
    from mcp.client.stdio import stdio_client
    return mcp, stdio_client


def _picture(data, mime, images):
    kind = {'image/jpeg': 'jpg', 'image/jpg': 'jpg'}.get(str(mime or '').lower(), 'png')
    images.append((f'插件截图.{kind}', base64.b64decode(data), kind))
    return '（附了一张图，见下面的截图）'


def _text(result, images):
    """What a call returned, as text for the model; pictures kept for the round. A video, a sound or a file is never
    carried here: its address is said, so she can hand it to the user (2026-11-19, a service that makes videos)."""
    parts = []
    for item in getattr(result, 'content', None) or []:
        kind = getattr(item, 'type', '')
        if kind == 'text':
            parts.append(item.text)
        elif kind == 'image' and getattr(item, 'data', None):
            parts.append(_picture(item.data, getattr(item, 'mimeType', ''), images))
        elif kind == 'resource_link':
            named = getattr(item, 'name', '') or ''
            parts.append(f"（给了一个文件{f'「{named}」' if named else ''}，地址：{item.uri}）")
        elif kind == 'resource':
            res = item.resource
            mime = str(getattr(res, 'mimeType', '') or '')
            if getattr(res, 'text', None):
                parts.append(res.text)
            elif getattr(res, 'blob', None) and mime.startswith('image/'):
                parts.append(_picture(res.blob, mime, images))
            else:
                parts.append(f'（给了一个{mime or "文件"}，这里收不下，地址：{res.uri}）')
        elif kind == 'audio':
            parts.append('（给了一段声音，这里收不下）')
    text = '\n'.join(parts) or '（插件没有返回文字）'
    return ('错误：' + text) if getattr(result, 'is_error', False) else text


def reason(exc):
    """The error inside: a web server's failure arrives wrapped as "unhandled errors in a TaskGroup" (seen 2026-11-19)."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return str(exc) or type(exc).__name__


def startup_note(bridge):
    problems = getattr(bridge, 'problems', ())
    if isinstance(problems, (list, tuple)) and problems:
        return '\n\n[本轮插件状态，仅供诊断]\n' + '\n'.join(problems)
    return ''


def _key(name, entry):
    return mcp_list.cache_key(entry)


def remember(cache, entry, listed):
    """Keep a server's tool list in the cache file (mcp_list.CACHE); no cache, nothing kept."""
    if not cache:
        return
    try:
        with open(cache, encoding='utf-8') as f:
            known = json.load(f)
    except (OSError, ValueError):
        known = {}
    known = known if isinstance(known, dict) else {}
    known[mcp_list.cache_key(entry)] = listed
    try:
        with open(cache, 'w', encoding='utf-8') as f:
            json.dump(known, f, ensure_ascii=False)
    except OSError:
        pass


class Bridge:
    def __init__(self, servers, cache=None):
        """cache: a file keeping each server's tool list, so a known server starts only when used (None: no cache,
        every server starts with the round)."""
        self.servers, self.cache = servers, cache
        self.loop = None
        self.sessions, self.tools, self.images, self.problems = {}, [], [], []
        self._start_failures = {}
        self.waiting = {}  # name -> entry: offered from the cache, not started yet
        self._ready, self._stop = threading.Event(), None
        self._thread, self._held = None, []

    def start(self):
        if not self.servers:
            return self
        self._thread = threading.Thread(target=self._run, daemon=True, name='leswi-mcp')
        self._thread.start()
        if not self._ready.wait(START_SECONDS + 1):
            self.problems.append('等待插件启动超时，本轮未能列出全部插件工具。')
        for problem in self.problems[:]:
            mcp_list.report_start_failure(problem)
        return self

    def _run(self):
        self.loop = asyncio.new_event_loop()
        try:
            self.loop.run_until_complete(self._serve())
        finally:
            self.loop.close()

    def _known(self):
        try:
            with open(self.cache, encoding='utf-8') as f:
                known = json.load(f)
            return known if isinstance(known, dict) else {}
        except (OSError, TypeError, ValueError):
            return {}

    def _remember(self, name, entry, listed):
        remember(self.cache, entry, listed)

    def _offer(self, name, entry, listed):
        keep = set(entry['tools'])
        for tool in listed:
            if keep and tool['name'] not in keep:
                continue
            self.tools.append({'type': 'function', 'name': f'{PREFIX}{name}__{tool["name"]}', 'strict': False,
                               'plugin_purpose': entry.get('note', ''),
                               'plugin_work_only': entry.get('when', 'always') != 'always',
                               'description': tool.get('description') or '',
                               'parameters': tool.get('parameters') or {'type': 'object', 'properties': {}}})

    async def _serve(self):
        self._stop = asyncio.Event()
        try:
            self._mcp, self._stdio = _sdk()
        except Exception as exc:
            self._start_failed('', exc)
            self._ready.set()
            return
        known = self._known() if self.cache else {}
        fresh = []
        for name, entry in self.servers.items():
            listed = known.get(_key(name, entry))
            if isinstance(listed, list):
                self.waiting[name] = entry
                self._offer(name, entry, listed)
            else:
                fresh.append(name)
        for name, listed in zip(fresh, await asyncio.gather(*(self._open(n) for n in fresh))):
            if listed is not None:
                self._offer(name, self.servers[name], listed)
        self._ready.set()
        await self._stop.wait()
        await asyncio.gather(*self._held, return_exceptions=True)

    async def _open(self, name):
        """Start one server; its tools as plain dicts, or None when it did not start (told in problems)."""
        opened = self.loop.create_future()
        self._held.append(asyncio.ensure_future(self._hold(name, self.servers[name], opened)))
        try:
            listed = await asyncio.wait_for(asyncio.shield(opened), START_SECONDS)
        except Exception as exc:  # one plugin failing to start never stops the round
            self._start_failed(name, exc)
            return None
        self._remember(name, self.servers[name], listed)
        return listed

    def _start_failed(self, name, exc):
        text = '等待启动超时' if isinstance(exc, TimeoutError) else reason(exc)
        entry = self.servers.get(name, {})
        secrets = list((entry.get('secrets') or {}).values())
        secrets.extend(value for key, value in entry.get('env', {}).items()
                       if re.search(r'key|token|secret|password|credential|authorization', key, re.I))
        for value in sorted(filter(None, secrets), key=len, reverse=True):
            text = text.replace(value, '［已隐藏］')
        text = scrub(re.sub(r'https?://[^\s"\'<>]+', '［服务地址］', text))
        label = f"插件 {entry.get('label') or name} " if name else '插件连接组件'
        problem = label + '没有启动：' + ' '.join(text.split())[:240]
        self._start_failures[name] = problem
        self.problems.append(problem)

    async def _hold(self, name, entry, opened):
        """One server, held open in its own task until the round ends (its streams must close where they opened)."""
        mcp = self._mcp
        try:
            async with self._transport(entry) as (read, write):
                async with mcp.ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    self.sessions[name] = session
                    opened.set_result([{'name': t.name, 'description': t.description or '',
                                        'parameters': t.input_schema or {'type': 'object', 'properties': {}}}
                                       for t in listed.tools])
                    await self._stop.wait()
        except BaseException as exc:
            if not opened.done():
                opened.set_exception(exc if isinstance(exc, Exception) else RuntimeError('插件被停止'))
            if not isinstance(exc, Exception):
                raise

    @contextlib.asynccontextmanager
    async def _transport(self, entry):
        """A server on this computer (its keys in its environment) or on the web (its token in the header)."""
        secrets = entry.get('secrets') or {}
        if entry.get('url'):
            from mcp.client.streamable_http import streamable_http_client
            from mcp.shared._httpx_utils import create_mcp_http_client
            token = secrets.get(entry.get('token') or '')
            async with create_mcp_http_client(headers={'Authorization': f'Bearer {token}'} if token else None) as client:
                async with streamable_http_client(entry['url'], http_client=client) as streams:
                    yield streams
            return
        extra = {**entry['env'], **secrets}
        params = self._mcp.StdioServerParameters(command=entry['command'], args=entry['args'],
                                                 env=({**os.environ, **extra} if extra else None))
        async with self._stdio(params) as streams:
            yield streams

    def call(self, name, arguments, seconds=CALL_SECONDS):
        result = self.call_raw(name, arguments, seconds)
        return result if isinstance(result, str) else _text(result, self.images)

    def call_raw(self, name, arguments, seconds=CALL_SECONDS):
        """Run an authorized tool; keep native images and resources for MCP clients."""
        server, _, tool = name[len(PREFIX):].partition('__')
        if name not in {t['name'] for t in self.tools}:  # an unticked tool is refused, not only left unnamed
            return f'错误：{tool or name} 这一轮不可用。'
        if self.loop is None or self.loop.is_closed():
            return f'错误：插件 {server} 这一轮不可用。'
        if server in self.waiting:  # first use this round: start it now
            self.waiting.pop(server)
            try:
                asyncio.run_coroutine_threadsafe(self._open(server), self.loop).result(START_SECONDS + 5)
            except Exception as exc:
                self._start_failed(server, exc)
            if problem := self._start_failures.get(server):
                mcp_list.report_start_failure(problem)
        if problem := self._start_failures.get(server):
            return '错误：' + problem
        session = self.sessions.get(server)
        if session is None:
            return f'错误：插件 {server} 这一轮不可用。'
        try:
            args = json.loads(arguments or '{}') if isinstance(arguments, str) else (arguments or {})
        except ValueError:
            return '错误：参数不是 JSON。'
        try:
            future = asyncio.run_coroutine_threadsafe(session.call_tool(tool, args), self.loop)
            return future.result(seconds)
        except TimeoutError:
            future.cancel()
            waited = f'{seconds // 60} 分钟' if seconds >= 60 else f'{seconds} 秒'
            return (f'错误：插件 {server} 的 {tool} {waited}没回结果。它可能还在那边做，'
                    '别马上重试（会重复花钱），先告诉用户。')
        except Exception as exc:
            return f'错误：插件 {server} 的 {tool} 没有完成：{reason(exc)}'[:500]

    def take_images(self):
        images, self.images = self.images, []
        return images

    def close(self):
        if self.loop is not None and self._stop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._stop.set)
        if self._thread is not None:
            self._thread.join(15)
