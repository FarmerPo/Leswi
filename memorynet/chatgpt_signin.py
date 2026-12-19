"""Official "Sign in with ChatGPT" plan usage, adapted from AI_Workbench 0.12.50 chatgpt_connector.py.

Differences: MemoryNet keeps its own login under %LOCALAPPDATA%\\MemoryNet\\accounts (DPAPI-protected),
registers itself under its own name, and has no image input. No private endpoints, no API-billing fallback.
"""
import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import layers
from .paths import data_dir, runtime_dir
from .gpt_tools import (CHAT_STEPS, CHANGE_STEPS, RequestFailure, beat, http_failure, on_hang_up, shut,
                        silence_only, tool_loop, window_for)
from .tool_catalog import Catalog, dumps
from .request_trace import Trace
from .protect import default_protector

AUTH = 'https://auth.openai.com'
RESOURCE = 'https://api.openai.com/v1'
SCOPE = 'openid profile email offline_access resource.invoke chatgpt.tokens.use.direct'
LOCK = threading.RLock()

_BAD_REQUEST_CODES = frozenset('''
    invalid_request invalid_request_error invalid_json invalid_type invalid_value missing_required_parameter
    unknown_parameter unsupported_parameter unsupported_value context_length_exceeded invalid_prompt
    invalid_model model_not_found model_not_supported invalid_grant invalid_client invalid_scope
    invalid_image invalid_image_format invalid_base64_image invalid_image_url image_too_large image_too_small
    image_parse_error image_content_policy_violation invalid_image_mode image_file_too_large unsupported_image_media_type
    empty_image_file failed_to_download_image image_file_not_found invalid_tool invalid_function_parameters invalid_json_schema
    insufficient_quota quota_exceeded billing_hard_limit_reached
'''.split())
_BAD_REQUEST_FIELDS = frozenset('''
    model input messages role content type text instructions input_text input_image image_url url detail file_id file_data
    tools tool_choice function name description parameters properties required additional_properties strict arguments call_id output
    reasoning effort summary format schema response_format include store stream stream_options prompt_cache_key
    previous_response_id max_output_tokens max_tool_calls parallel_tool_calls temperature top_p truncation service_tier
'''.split())
_FIELD_PATH = re.compile(r'[a-z_]+(?:\.(?:[a-z_]+|[0-9]{1,4})|\[[0-9]{1,4}\]){0,12}')


def _bad_request_message(body):
    """An error body can echo input or credentials. Keep only known codes and field names."""
    lines = ['ChatGPT 官方服务拒绝了本次请求（HTTP 400）。']
    try:
        envelope = json.loads(body)
    except (ValueError, RecursionError):
        envelope = None
    error = envelope.get('error') if isinstance(envelope, dict) else None
    code = error.get('code') if isinstance(error, dict) else error
    field = error.get('param') if isinstance(error, dict) else None
    if isinstance(code, str) and code in _BAD_REQUEST_CODES:
        lines.append(f'错误码：{code}。')
    if (isinstance(field, str) and len(field) <= 160 and _FIELD_PATH.fullmatch(field)
            and all(part in _BAD_REQUEST_FIELDS for part in re.findall(r'[a-z_]+', field))):
        lines.append(f'出错字段：{field}。')
    if len(lines) == 1:
        lines.append('服务端未提供可显示的错误码或字段。')
    return '\n'.join(lines)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _request(url, data=None, token=None, form=False):
    headers = {'session_id': SESSION} if token and data is not None and not form else {}  # model requests (SESSION)
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if data is not None:
        data = (urlencode(data) if form else json.dumps(data)).encode()
        headers['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
    try:
        return build_opener(_NoRedirect).open(Request(url, data=data, headers=headers), timeout=60)
    except HTTPError as e:
        code = e.code
        headers = e.headers
        with e:
            try:
                body = (e.read(65536) if code == 400 else e.read()).decode('utf-8', 'replace')
            except (OSError, http.client.HTTPException):
                body = ''
        if code == 400:
            raise _Reached(_bad_request_message(body)) from None
        failure = http_failure(f'ChatGPT 官方服务返回 HTTP {code}。请检查登录授权、套餐权限或额度；不会切换到付费 API。',
                               code, headers, body)
        raise _Reached(str(failure), retryable=failure.retryable, retry_after=failure.retry_after) from None
    except URLError:  # no connection: the request never reached the service
        raise RequestFailure('无法连接 ChatGPT 官方服务，请检查网络后重试。', retryable=True) from None
    except TimeoutError:  # sent, but no answer in time
        raise _Reached('无法连接 ChatGPT 官方服务，请检查网络后重试。', retryable=True) from None
    except (OSError, http.client.HTTPException):
        raise _Reached('连接中断，本次答复尚未完成。', retryable=True) from None


class _Reached(RequestFailure):
    """A request that reached the service and failed there: it still counts as a call (usage_ledger.py)."""


def _get_json(url, **kwargs):
    with _request(url, **kwargs) as r:
        return json.load(r)


def _account_dir():
    p = data_dir() / 'accounts'
    p.mkdir(parents=True, exist_ok=True)
    return p


def _auth_path():
    return _account_dir() / 'chatgpt.dpapi'


def _load():
    p = _auth_path()
    if not p.exists():
        return None
    try:
        return json.loads(default_protector().open(p.read_bytes()))
    except Exception:
        raise RuntimeError('无法读取 ChatGPT 登录，请重新登录。') from None


def _save(profile):
    p = _auth_path()
    tmp = p.with_suffix('.tmp')
    tmp.write_bytes(default_protector().seal(json.dumps(profile).encode()))
    os.replace(tmp, p)


def disconnect():
    with LOCK:
        _auth_path().unlink(missing_ok=True)
    forget_default()


def _jwt(emit):
    dest = data_dir() / 'auth-dependencies'
    if str(dest) not in sys.path:
        sys.path.insert(0, str(dest))
    # The installed Python has no pip (2026-12-09, sandbox): PyJWT and cryptography already ship in runtime/vendor-mcp.
    # Appended, so nothing there shadows what Leswi itself imports.
    shipped = runtime_dir() / 'vendor-mcp'
    if shipped.is_dir() and str(shipped) not in sys.path:
        sys.path.append(str(shipped))
    try:
        import jwt
        return jwt
    except ImportError:
        pass
    emit('正在准备 ChatGPT 官方登录所需的验证组件…')
    flags = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
    result = subprocess.run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check', '--only-binary=:all:',
                             '--target', str(dest), 'PyJWT[crypto]>=2.10,<3'], capture_output=True, timeout=240, **flags)
    if result.returncode:
        raise RuntimeError('登录验证组件安装失败，请检查网络后再次点击登录。')
    import importlib
    importlib.invalidate_caches()
    import jwt
    return jwt


def _validate_identity(token, client, nonce, emit):
    jwt = _jwt(emit)
    jwks = _get_json(AUTH + '/.well-known/jwks.json')
    header = jwt.get_unverified_header(token)
    if header.get('alg') not in ('RS256', 'ES256'):
        raise RuntimeError('不支持的身份签名算法。')
    keys = [k for k in jwks.get('keys', []) if k.get('kid') == header.get('kid') and k.get('use', 'sig') == 'sig']
    if len(keys) != 1:
        raise RuntimeError('无法核验 ChatGPT 身份签名。')
    key = jwt.PyJWK.from_dict(keys[0], algorithm=header['alg']).key
    claims = jwt.decode(token, key, algorithms=[header['alg']], audience=client, issuer=AUTH, leeway=5,
                        options={'require': ['exp', 'iat', 'sub', 'nonce']})
    if not hmac.compare_digest(str(claims['nonce']), nonce) or not claims['sub']:
        raise RuntimeError('ChatGPT 身份校验失败。')
    if isinstance(claims.get('aud'), list) and len(claims['aud']) > 1 and claims.get('azp') != client:
        raise RuntimeError('ChatGPT 客户端身份不匹配。')
    return claims


def _callback_values(path, state, client):
    url = urlsplit(path)
    if url.path != '/auth/callback':
        raise ValueError('invalid callback')
    q = parse_qs(url.query)
    if any(len(v) != 1 for v in q.values()) or not hmac.compare_digest(q.get('state', [''])[0], state):
        raise ValueError('invalid state')
    if 'error' in q:
        raise RuntimeError('ChatGPT 登录未授权。')
    issued = q.get('client_id', [client])[0]
    if not issued or issued == 'dynamic_agent_client' or (client != 'dynamic_agent_client' and issued != client):
        raise RuntimeError('ChatGPT 注册未完成或客户端不匹配。')
    code = q.get('code', [''])[0]
    if not code:
        raise RuntimeError('ChatGPT 登录没有返回授权码。')
    return code, issued


def sign_in(emit=lambda _: None):
    with LOCK:
        _jwt(emit)
        previous = _load()
        host_file = _account_dir() / 'chatgpt-host.json'
        if host_file.exists():
            host = json.loads(host_file.read_text())['host']
        else:
            host = 'urn:uuid:' + str(uuid.uuid4())
            host_file.write_text(json.dumps({'host': host}))
        client = previous['client_id'] if previous else 'dynamic_agent_client'
        state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        result = {}

        class Callback(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                try:
                    result['value'] = _callback_values(self.path, state, client)
                except ValueError:
                    self.send_response(400)
                    self.end_headers()
                    return
                except RuntimeError as e:
                    result['error'] = str(e)
                self.send_response(200)
                self.send_header('Content-Type', 'text/plain; charset=utf-8')
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write('已收到登录结果，请返回 Leswi 窗口。'.encode())

        with HTTPServer(('127.0.0.1', 0), Callback) as server:
            server.timeout = 1
            redirect = f'http://127.0.0.1:{server.server_port}/auth/callback'
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
            args = dict(client_id=client, ext_agent_host_id=host, response_type='code', redirect_uri=redirect, scope=SCOPE,
                        resource=RESOURCE, state=state, nonce=nonce, code_challenge_method='S256', code_challenge=challenge)
            if previous:
                args['id_token_hint'] = previous['id_token']
            else:
                args['agent_name_hint'] = 'Leswi'
            webbrowser.open(AUTH + '/api/accounts/authorize?' + urlencode(args))
            emit('请在浏览器完成 ChatGPT 登录与套餐使用授权。')
            deadline = time.monotonic() + 300
            while not result and time.monotonic() < deadline:
                server.handle_request()
        if not result:
            raise RuntimeError('ChatGPT 登录等待超时，请重新点击登录。')
        if 'error' in result:
            raise RuntimeError(result['error'])
        code, issued = result['value']
        tokens = _get_json(AUTH + '/api/accounts/oauth/token', data=dict(grant_type='authorization_code', client_id=issued, code=code,
                                                                        code_verifier=verifier, redirect_uri=redirect, resource=RESOURCE), form=True)
        try:
            identity = _validate_identity(tokens['id_token'], issued, nonce, emit)
        except Exception:
            raise RuntimeError('ChatGPT 身份验证失败，未保存新登录。') from None
        if previous and identity['sub'] != previous['subject']:
            raise RuntimeError('返回账号与原账号不符，请先断开再连接其他账号。')
        if 'chatgpt.tokens.use.direct' not in tokens.get('scope', '').split():
            raise RuntimeError('已登录但未授权套餐使用，不能调用模型。')
        if not tokens.get('access_token'):
            raise RuntimeError('登录未返回模型访问授权。')
        _save({**tokens, 'client_id': issued, 'subject': identity['sub'], 'email': identity.get('email', ''),
               'expires_at': time.time() + float(tokens.get('expires_in', 0))})
        forget_default()
        return status()


def _access():
    with LOCK:
        profile = _load()
        if not profile:
            raise RuntimeError('GPT 尚未登录。请在窗口里点击 GPT 的"登录"。')
        if profile['expires_at'] < time.time() + 60:
            if not profile.get('refresh_token'):
                raise RuntimeError('ChatGPT 授权已过期，请重新登录。')
            tokens = _get_json(AUTH + '/api/accounts/oauth/token', data=dict(grant_type='refresh_token', client_id=profile['client_id'],
                                                                            refresh_token=profile['refresh_token'], resource=RESOURCE), form=True)
            if not tokens.get('access_token'):
                raise RuntimeError('ChatGPT 续期失败，请重新登录。')
            profile.update(tokens)
            profile['expires_at'] = time.time() + float(tokens.get('expires_in', 0))
            _save(profile)
        if 'chatgpt.tokens.use.direct' not in profile.get('scope', '').split():
            raise RuntimeError('ChatGPT 套餐使用授权不可用，请重新登录。')
        return profile['access_token']


def status():
    try:
        p = _load()
        ok = bool(p and 'chatgpt.tokens.use.direct' in p.get('scope', '').split() and (p.get('refresh_token') or p.get('expires_at', 0) > time.time()))
        return ok, ('已登录 · ' + p.get('email', '')) if ok else '未登录'
    except Exception:
        return False, '需要重新登录'


def models():
    data = _get_json(RESOURCE + '/models', token=_access())
    return [r['slug'] for r in data.get('models', []) if r.get('visibility') == 'list' and isinstance(r.get('slug'), str)]


DEFAULT_MODEL = None
# One key for all of Leswi's GPT requests: the service routes requests with the same key and prefix to the same
# cache, so who she is and her memories, sent first every round, are read from cache more often.
CACHE_KEY = 'leswi-gpt'
# The key alone was not enough (measured 2026-11-19: four identical 10k-token requests, 0 cached each; with a
# session_id header 9856 of 10034 cached from the second or third on, as Codex's own client sends it). One per run of
# Leswi, so every round and step of GPT keeps landing where its prefix is already cached.
SESSION = uuid.uuid4().hex


def default_model():
    """The model used when none is pinned: asked once, then remembered (it was one more request before every answer)."""
    global DEFAULT_MODEL
    if not DEFAULT_MODEL:
        choices = models()
        if not choices:
            raise RuntimeError('ChatGPT 未返回可用模型，请检查账号权限。')
        DEFAULT_MODEL = choices[0]
    return DEFAULT_MODEL


def forget_default():
    """A new or removed login may offer other models."""
    global DEFAULT_MODEL
    DEFAULT_MODEL = None


def model_options():
    from .model_choices import option
    data = _get_json(RESOURCE + '/models', token=_access())
    # Official model pages; only used when this catalog omits capabilities.
    documented = {m: ['low', 'medium', 'high', 'xhigh', 'max']
                  for m in ('gpt-6.1-sol', 'gpt-6-astra', 'gpt-6.3-astra')}
    return [option(r['slug'], [e['reasoning_effort'] if isinstance(e, dict) else e
                              for e in r.get('supported_reasoning_efforts', documented.get(r['slug'], []))])
            for r in data.get('models', []) if r.get('visibility') == 'list' and isinstance(r.get('slug'), str)]


def _report(usage, event, model, told=None):
    """Hand the usage receipt of a response on (usage_ledger.py): response.usage as it came, or None. told: a list
    marking that this response was handed on already, so one sent request is never two rows."""
    if usage is not None and not told:
        if told is not None:
            told.append(True)
        response = event.get('response') if isinstance(event.get('response'), dict) else {}
        usage(response.get('usage'), response.get('model') or model)


def _counted(read, usage, model):
    """A reader of one sent response hands on exactly one receipt: the one it got, or None when the stream broke,
    timed out or was stopped before a final event (review of 73: those calls were missing from the ledger)."""
    told = []
    try:
        return read(told)
    except (OSError, URLError, http.client.HTTPException) as exc:
        _report(usage, {}, model, told)
        raise RequestFailure('连接中断，本次答复尚未完成。', retryable=True) from exc
    except BaseException:
        _report(usage, {}, model, told)
        raise


def _consume(stream, cancelled, usage=None, model=None):
    return _counted(lambda told: _consume_once(stream, cancelled, usage, model, told), usage, model)


def _consume_once(stream, cancelled, usage, model, told):
    # an import read (retry_quiet) is ended by silence alone: a summary still writing is not cut (review 12-04)
    deadline = time.monotonic() + (float('inf') if silence_only() else 1800)
    chunks, completed, event_lines = [], False, []
    generation = beat(cancelled)  # an import read counts silence from the last content, not from the start
    for line in stream:
        if cancelled.is_set():
            raise RuntimeError('已停止。')
        if time.monotonic() > deadline:
            raise RuntimeError('ChatGPT 本轮已超时。')
        text = line.decode('utf-8').rstrip('\r\n')
        if text.startswith('data:'):
            beat(cancelled, generation)
            event_lines.append(text[5:].lstrip())
        if text != '':
            continue
        raw = '\n'.join(event_lines)
        event_lines = []
        if not raw or raw == '[DONE]':
            continue
        event = json.loads(raw)
        kind = event.get('type')
        if kind == 'response.output_text.delta':
            chunks.append(event.get('delta', ''))
        if kind in ('response.failed', 'response.incomplete', 'error'):
            _report(usage, event, model, told)
            error = event.get('response', {}).get('error') or event.get('error') or event
            raise RequestFailure('ChatGPT 未完成本次答复，可能因权限、额度或服务错误。未保存不完整答复。',
                                 retryable=error.get('code') in ('server_error', 'rate_limit_exceeded'))
        if kind == 'response.completed':
            _report(usage, event, model, told)
            if event.get('response', {}).get('status') not in (None, 'completed'):
                raise RequestFailure('ChatGPT 返回未完成状态。')
            completed = True
            break
    # a stream that closed before its completed event is a broken connection, retried like _consume_items_once
    # (review 12-04: part of a reading came back, then the connection closed, and the import stopped)
    if not completed:
        raise RequestFailure('ChatGPT 连接中断，未标记成功。', retryable=True)
    if not ''.join(chunks).strip():
        raise RuntimeError('ChatGPT 返回空答复，未标记成功。')
    return ''.join(chunks)


def _consume_items(stream, cancelled, on_text=None, usage=None, model=None, journal=None):
    """Like _consume, but also returns every finished output item (tool calls, reasoning) for the next step.
    on_text: called with each piece of answer text as it arrives (shown while written).
    usage: called (receipt, model) once for this response, also when it failed or broke off (_counted)."""
    return _counted(lambda told: _consume_items_once(stream, cancelled, on_text, usage, model, told, journal), usage, model)


def _consume_items_once(stream, cancelled, on_text, usage, model, told, journal=None):
    deadline = time.monotonic() + (float('inf') if silence_only() else 1800)
    chunks, items, completed, event_lines = [], [], False, []
    generation = beat(cancelled)  # the round's watcher: a stream with no content for minutes is stuck
    for line in stream:
        if cancelled.is_set():
            raise RuntimeError('已停止。')
        if time.monotonic() > deadline:
            raise RuntimeError('ChatGPT 本轮已超时。')
        text = line.decode('utf-8').rstrip('\r\n')
        if text.startswith('data:'):
            beat(cancelled, generation)
            event_lines.append(text[5:].lstrip())
        if text != '':
            continue
        raw = '\n'.join(event_lines)
        event_lines = []
        if not raw or raw == '[DONE]':
            continue
        event = json.loads(raw)
        if journal:
            journal.event('gpt-stream', raw)
        kind = event.get('type')
        if kind == 'response.output_text.delta':
            chunks.append(event.get('delta', ''))
            if on_text:
                on_text(event.get('delta', ''))
        elif kind == 'response.output_item.done':
            items.append(event.get('item') or {})
        elif kind in ('response.failed', 'response.incomplete', 'error'):
            _report(usage, event, model, told)
            error = event.get('response', {}).get('error') or event.get('error') or event
            raise RequestFailure('ChatGPT 未完成本次答复，可能因权限、额度或服务错误。未保存不完整答复。',
                                 retryable=error.get('code') in ('server_error', 'rate_limit_exceeded'))
        elif kind == 'response.completed':
            _report(usage, event, model, told)
            if event.get('response', {}).get('status') not in (None, 'completed'):
                raise RequestFailure('ChatGPT 返回未完成状态。')
            completed = True
            break
    if not completed:
        raise RequestFailure('ChatGPT 连接中断，未标记成功。', retryable=True)
    return ''.join(chunks), items


def _sent(url, payload, usage, model):
    """Open a response stream. Refused by the service or no answer in time: the request went out, so it is one
    receipt without usage; no connection at all is no call."""
    token = _access()  # a failed login refresh is not a model request
    try:
        return _request(url, data=payload, token=token)
    except _Reached:
        _report(usage, {}, model)
        raise


LAST_MODEL = None
FIXED_INSTRUCTIONS = '对话开头那条说明写着你是谁、你记得的事、这一轮的情况和能做什么，照它来。'


def _response_text_size(item):
    """Count visible input, tool calls and tool results. Image bytes and encrypted reasoning are opaque."""
    if item.get('type') == 'function_call':
        return len(dumps(item))
    content = item.get('output') or item.get('content') or item.get('summary') or ''
    if isinstance(content, list):
        return sum(len(part.get('text') or '') for part in content if isinstance(part, dict))
    return len(content)


def respond_with_tools(prompt, model, cancelled, images=(), tools=(), run_tool=None, max_steps=CHAT_STEPS, effort='', on_text=None,
                       usage=None, journal=None, prompt_count=None, *, plugin_notice=''):
    """A turn where GPT may use tools: web search runs at OpenAI; function tools are run here by run_tool
    (name, arguments) -> text. The sign-in allows only these two kinds (measured 2026-10-27).
    usage: called (receipt, model) for each response, i.e. each step (usage_ledger.py)."""
    global LAST_MODEL
    model = model or default_model()
    LAST_MODEL = model  # recorded with the answer (GroupChat.model_of); GPT itself is never told
    prompt = layers.extend(prompt, plugin_notice)
    # Version 0.2 (user 2026-10-31: "醒来就记得"): what she knows and where we are as the instructions, the recent
    # chat as real turns, the user's line last (layers.py).
    # The service puts the instructions ahead of the tools (receipts 2026-11-19: with identical tools the first step
    # still missed the whole tools block), so whatever changes per round would cut the tools out of the cache. The
    # instructions carry only what never changes. Ordinary solo chats keep their changing context near the latest turn.
    catalog = Catalog(tools, run_tool, cancelled)
    tools = catalog.tools
    instructions = FIXED_INSTRUCTIONS
    if catalog.directory:
        # Only changes when the user toggles a plugin.
        instructions = instructions + '\n\n' + catalog.directory
    picture_inputs = [{'type': 'input_image', 'image_url': 'data:' + ('image/png' if kind == 'png' else 'image/jpeg') + ';base64,'
                       + base64.b64encode(raw).decode('ascii')} for _name, raw, kind in images]

    def render(material):
        turns, last = [], material
        if isinstance(material, layers.Layered):
            opening, pairs, last, context = material.wire_turns()
            turns = [{'role': role, 'content': text} for role, text in pairs]
            if opening:
                turns.insert(0, {'role': 'developer', 'content': opening})
            if context:
                turns.append({'role': 'developer', 'content': context})
        if catalog.round_directory:
            turns.append({'role': 'developer', 'content': catalog.round_directory})
        content = str(last)
        before, after = material.sample_parts(content) if isinstance(material, layers.Layered) else (content, '')
        if after and material.work_context:
            # Keep the whole frozen user turn, including shared images, at user priority.
            # Private work starts in a fresh message, never in a shared tool conversation.
            shared = [{'type': 'input_text', 'text': before}, *picture_inputs] if picture_inputs else before
            turns.append({'role': 'user', 'content': shared})
            content = after
        elif picture_inputs:
            content = [{'type': 'input_text', 'text': before}, *picture_inputs]
            if after:
                content.append({'type': 'input_text', 'text': after})
        if getattr(material, 'report_rules', ''):
            turns.append({'role': 'developer', 'content': material.report_rules})
        return turns + [{'role': 'user', 'content': content}]

    conversation = render(prompt)
    opening_count = len(conversation)
    run_tool = catalog.run
    trace = Trace('responses', usage, journal)
    context_chars = len(instructions or '') + len(json.dumps(tools, ensure_ascii=False))

    def step(no_tools=False, emit=None):
        if cancelled.is_set():
            raise RuntimeError('已停止。')
        payload = {'model': model, 'input': conversation, 'tools': catalog.tools, 'store': False, 'stream': True,
                   'prompt_cache_key': CACHE_KEY, 'include': ['reasoning.encrypted_content']}  # nothing is stored at OpenAI, so reasoning travels with us
        if no_tools and tools:
            payload['tool_choice'] = 'none'  # the history holds tool calls, so the tools stay declared
        if instructions:
            payload['instructions'] = instructions
        if effort:
            payload['reasoning'] = {'effort': effort}
        if getattr(prompt, 'life_parts', None) is not None:
            schemas = len(dumps(payload['tools'])) if payload['tools'] else 0
            def size(items):
                return len(instructions) + schemas + sum(map(_response_text_size, items))
            fitted, payload['input'] = prompt.fit_life_request(conversation, opening_count, render, size)
            if prompt_count is not None:
                plugins = len(catalog.directory) + len(catalog.round_directory)
                tool_history = sum(map(_response_text_size, conversation[opening_count:]))
                prompt_count(fitted.prompt_sizes(size(payload['input']), fitted.wire_recent_size(), plugins, schemas, tool_history))
        receipt = trace.start(payload)
        with _sent(RESOURCE + '/responses', payload, receipt, model) as stream:
            if journal:
                return _consume_items(stream, cancelled, emit, receipt, model, journal=journal)
            return (_consume_items(stream, cancelled, emit, receipt, model) if receipt is not None
                    else _consume_items(stream, cancelled, emit))

    def capture():
        captured = getattr(getattr(run_tool, '__self__', None), 'take_images', lambda: [])()
        if not captured:
            return []
        return [{'role': 'user', 'content': [{'type': 'input_text', 'text': '本次网页操作生成的截图。'}] + [
            {'type': 'input_image', 'image_url': 'data:image/png;base64,' + base64.b64encode(raw).decode('ascii')}
            for _name, raw, _kind in captured]}]

    owner = getattr(run_tool, '__self__', None)
    # Older callers pass their old cap; the shared shell owns the actual change-round limit.
    steps = CHANGE_STEPS if getattr(owner, 'commands', False) else max_steps
    return tool_loop(conversation, step, cancelled, run_tool, responses=True, max_steps=steps, capture=capture,
                     on_text=on_text, model=model, journal=journal, catalog=catalog,
                     context_window=window_for(model, subscription=True), context_chars=context_chars)


def respond(prompt, model, cancelled, images=(), effort='', usage=None):
    if cancelled.is_set():
        raise RuntimeError('已停止。')
    model = model or default_model()
    content = prompt
    if images:  # as in the old app: each image as a data URL next to the text
        content = [{'type': 'input_text', 'text': prompt}] + [
            {'type': 'input_image', 'image_url': 'data:' + ('image/png' if kind == 'png' else 'image/jpeg') + ';base64,'
             + base64.b64encode(raw).decode('ascii')} for _name, raw, kind in images]
    payload = {'model': model, 'input': [{'role': 'user', 'content': content}], 'store': False, 'stream': True,
               'prompt_cache_key': CACHE_KEY}
    if effort:
        payload['reasoning'] = {'effort': effort}
    receipt = Trace('responses', usage).start(payload)
    with _sent(RESOURCE + '/responses', payload, receipt, model) as stream:
        release = on_hang_up(cancelled, lambda: shut(stream))
        try:
            return _consume(stream, cancelled, receipt, model)
        finally:
            release()
