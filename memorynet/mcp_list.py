"""The members' shared MCP plugins (user decision 2026-11-06: use existing plugins first; "本来要自己做的东西 做好了也是
得挂上去 插件也是得挂上去 其实没差 只是看如何优化这个挂").

One list in the data folder (mcp.json), the same shape for everyone; each member's shell gets it in its own form:
Claude Code a --mcp-config file, Codex -c mcp_servers.* settings, DeepSeek and GPT Leswi's own loop (mcp_client.py).
An entry: {"command", "args", "env", "approve": the tools run without a confirmation (non-interactive rounds cannot
ask), "when": "work" (change rounds only) or "always", "tools": only these tools are offered (fewer descriptions per
round), "members": only these members get it (empty: everyone; e.g. web search only for the members whose own shell
has none), "note": what it is for}. The user adds and approves an entry; the members never edit this file.
In command and args, {python} is this computer's python.exe and {leswi} the folder of Leswi's own code (pyplugin.py
starts a Python plugin installed in its own folder), {runtime} Leswi's runtime folder and {data} its data folder.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import pathlib
import re
import sys

from .paths import data_dir

FILE = 'mcp.json'
CACHE = 'mcp-tools.json'  # each plugin's tool list, so a known plugin starts only when used (mcp_client.Bridge)
_REQUEST = ContextVar('mcp_request', default=(None, {}, None))


@contextmanager
def request(connector, servers, on_start_failure=None):
    token = _REQUEST.set((connector, servers, on_start_failure))
    try:
        yield
    finally:
        _REQUEST.reset(token)


def for_request(connector):
    owner, servers, _ = _REQUEST.get()
    if owner is connector:
        return servers
    return getattr(connector, 'mcp_servers', None) or {}


def report_start_failure(text):
    if report := _REQUEST.get()[2]:
        report(text)


def _expand(text):
    here = pathlib.Path(sys.executable)
    python = here.with_name('python.exe') if here.name.lower() == 'pythonw.exe' else here
    text = str(text).replace('{python}', str(python)).replace('{leswi}', str(pathlib.Path(__file__).parent))
    if '{runtime}' in text or '{data}' in text:  # the built-in search and browser (2026-12-06)
        from .paths import runtime_dir
        text = text.replace('{runtime}', str(runtime_dir())).replace('{data}', str(data_dir()))
    return text


def path(root=None):
    return pathlib.Path(root) / FILE if root else data_dir() / FILE


def usable_name(name):
    return bool(name) and str(name).replace('-', '').isalnum()


def key_names(raw):
    """[{name, label, hint}] for the keys a plugin.json asks for ("keys": [{"name": "PIXELLAB_API_KEY", "label":
    "PixelLab 密钥", "hint": "…"}], or just the names). The name is the environment variable the server reads it from;
    the user types the key in the settings and it is sealed with the members' keys (plugins.Plugins.save_key)."""
    out = []
    for k in raw.get('keys') or [] if isinstance(raw, dict) else []:
        k = {'name': k} if isinstance(k, str) else k
        name = str(k.get('name', '')) if isinstance(k, dict) else ''
        if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}', name) and name not in {o['name'] for o in out}:
            out.append({'name': name, 'label': str(k.get('label') or name)[:40], 'hint': str(k.get('hint') or '')[:200]})
    return out


def _safe_url(url):
    """https only, except a server on this computer: its key goes in the header and must never travel in clear text
    (the same rule as connector_deepseek.check_base_url)."""
    import urllib.parse
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except ValueError:
        return False
    return bool(parsed.hostname) and (parsed.scheme == 'https' or
                                      (parsed.scheme == 'http' and parsed.hostname in ('127.0.0.1', 'localhost', '::1')))


def entry(name, raw):
    """One server as a round uses it, or None when it cannot run. The same shape from the old mcp.json and from an
    mcp plugin's plugin.json (plugins.Plugins.mcp_servers). A server on the web has "url" instead of "command"
    (2026-11-17), and "token": the name of one of its keys, sent as "Authorization: Bearer <key>"."""
    if not (isinstance(raw, dict) and usable_name(name)):
        return None
    keys = [k['name'] for k in key_names(raw)]
    url = raw.get('url') if isinstance(raw.get('url'), str) and _safe_url(raw['url']) else ''
    if not url and not isinstance(raw.get('command'), str):
        return None
    token = str(raw.get('token') or '')
    return {'command': '' if url else _expand(raw['command']), 'args': [] if url else [_expand(a) for a in raw.get('args') or []],
            'env': {str(k): _expand(v) for k, v in (raw.get('env') or {}).items()},
            'url': url, 'token': token if url and token in keys else '', 'keys': keys,
            'secrets': {},  # the keys' values, filled in only for a round (plugins.Plugins.mcp_entry); never written out
            'approve': bool(raw.get('approve')), 'when': raw.get('when', 'work'),
            'tools': [str(t) for t in raw.get('tools') or []],
            'members': [str(m) for m in raw.get('members') or []], 'note': str(raw.get('note') or raw.get('description') or '')}


def secret_env(servers):
    """{name: key} for the environment of a member's own shell, which starts these servers: Claude Code reads
    ${name} in --mcp-config and its servers inherit it (measured 2026-11-18 with 2.1.310), Codex forwards env_vars
    and bearer_token_env_var. Never on a command line or in a file."""
    out = {}
    for e in servers.values():
        for k, v in (e.get('secrets') or {}).items():
            out.setdefault(k, v)
    return out


def cache_key(entry):
    # Without the name: a server moved from the old mcp.json into a plugin (or renamed on a clash) keeps its tool list.
    return json.dumps([entry['url']] if entry.get('url') else [entry['command'], entry['args']], ensure_ascii=False)


def known_tools(entry, cache):
    """[{name, description}] a server listed the last time it started (the CACHE file), or None when it never
    started here, so nothing is known yet."""
    try:
        listed = json.loads(pathlib.Path(cache).read_text(encoding='utf-8')).get(cache_key(entry))
    except (OSError, TypeError, ValueError, AttributeError):
        return None
    if not isinstance(listed, list):
        return None
    return [{'name': str(t.get('name', '')), 'description': ' '.join(str(t.get('description') or '').split())}
            for t in listed if isinstance(t, dict) and t.get('name')]


def written(root=None):
    """{name: entry as written} in the old hand-written mcp.json ({python} not expanded), for moving one into a
    plugin; nothing listed or an unreadable file is empty."""
    try:
        raw = json.loads(path(root).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    servers = raw.get('servers') if isinstance(raw, dict) else None
    return {str(n): v for n, v in servers.items()} if isinstance(servers, dict) else {}


def load(root=None):
    """{name: entry} from the old hand-written mcp.json, still read (Leswi never writes it; new ones are plugins);
    nothing listed (or an unreadable file) is an empty list, never an error in a round."""
    return {n: e for n, v in written(root).items() if (e := entry(n, v)) is not None}


def wanted(servers, work, member=None, *, editor_read=False):
    """The entries for this round: 'always' ones in every round, 'work' ones in change rounds; an entry naming its
    members only for them."""
    if editor_read and not work and (read := godot_editor_read(servers.get('godot-ai'))):
        servers = dict(servers, **{'godot-ai': dict(read, when='always')})
    return {n: e for n, e in servers.items() if (e['when'] == 'always' or work)
            and (not e.get('members') or member in e['members'])}


def godot_editor_read(entry):
    """The installed Godot bridge may report editor state in chat. Filter at the protocol boundary."""
    if (not entry or entry.get('when') != 'work' or not entry.get('command')
            or (entry['tools'] and 'editor_state' not in entry['tools'])):
        return None
    python = pathlib.Path(sys.executable)
    if python.name.lower() == 'pythonw.exe':
        python = python.with_name('python.exe')
    return dict(entry, command=str(python), args=['-B', str(pathlib.Path(__file__).with_name('mcp_editor_read.py')),
                                                 entry['command'], *entry['args']], tools=['editor_state'])


def paid_note(servers, english=False):
    """What a member is told about the services in her round that spend the user's money (2026-11-19): they are left
    out of calls nobody asked for (GroupChat.mcp_servers_for paid=False); here, whether the user asked is hers to
    read. '' when none."""
    paid = [e.get('label') or n for n, e in servers.items() if e.get('paid')]
    if not paid:
        return ''
    if english:
        names = ', '.join(paid)
        if len(names) > 300:
            names = names[:300] + '… (and other paid plugins)'
        return (f'\n[Paid services] Each use of {names} costs the user money. Call a service only when the user '
                'explicitly requests it this round. Otherwise ask and wait for their reply. Do not retry immediately '
                'after a timeout or missing result. The service may still be running and the retry may charge again.')
    names = '、'.join(paid)
    if len(names) > 300:
        names = names[:300] + '…（还有其他付费插件）'
    return (f"\n[花钱的服务] {names} 每用一次都花用户的钱。用户这一轮明说要用，才调用它；没明说就先问一句，"
            '等用户回话。超时或没回结果时别马上重试，它可能还在那边做，重试会重复花钱。')


def claude_args(servers, folder, cache=None):
    """--mcp-config (a file in the call's own temporary folder) and the tools that run without asking. A server
    listing only some tools has its other known ones (cache) taken away: allowing alone would leave them callable
    when every tool runs without asking (measured 2026-11-17: Claude Code keeps MCP tools out of the prompt until
    she looks one up, so this is about what she may run, not about length)."""
    if not servers:
        return [], []
    file = pathlib.Path(folder) / 'leswi-mcp.json'
    file.write_text(json.dumps({'mcpServers': {n: _claude_server(e) for n, e in servers.items()}}, ensure_ascii=False),
                    encoding='utf-8')
    allowed, hidden = [], []
    for n, e in servers.items():
        if e['approve']:
            auto = e.get('auto_tools', e['tools'])
            allowed += [f'mcp__{n}__{t}' for t in auto] if auto else [f'mcp__{n}']
        if e['tools'] and cache:
            hidden += [f'mcp__{n}__{t["name"]}' for t in known_tools(e, cache) or [] if t['name'] not in e['tools']]
    return ['--mcp-config', str(file), '--strict-mcp-config'] + (['--disallowedTools', ','.join(hidden)] if hidden else []), allowed


def _claude_server(e):
    """The key's value stays out of the file: ${name} is filled from her environment (secret_env)."""
    if e.get('url'):
        server = {'type': 'http', 'url': e['url']}
        if e.get('token'):
            server['headers'] = {'Authorization': 'Bearer ${' + e['token'] + '}'}
        return server
    return {'command': e['command'], 'args': e['args'], 'env': e['env']}


def _toml(value):
    """A TOML literal: single-quoted strings pass a Windows command line intact (measured 2026-11-06)."""
    if isinstance(value, list):
        return '[' + ','.join(_toml(v) for v in value) + ']'
    return "'" + str(value).replace("'", '') + "'"


def codex_args(servers):
    """-c settings for codex exec. approve: its tools need no confirmation (with -a never an asked call fails)."""
    out = []
    for n, e in servers.items():
        if e.get('url'):  # a server on the web; the key by the name of the variable that holds it (secret_env)
            out += ['-c', f'mcp_servers.{n}.url={_toml(e["url"])}']
            if e.get('token'):
                out += ['-c', f'mcp_servers.{n}.bearer_token_env_var={_toml(e["token"])}']
        else:
            out += ['-c', f'mcp_servers.{n}.command={_toml(e["command"])}', '-c', f'mcp_servers.{n}.args={_toml(e["args"])}']
            for k, v in e['env'].items():
                out += ['-c', f'mcp_servers.{n}.env.{k}={_toml(v)}']
            if n == 'leswi-memory' and e['env'].get('LESWI_MEMORY_SCOPE') == 'review':
                out += ['-c', 'mcp_servers.leswi-memory.tool_timeout_sec=260']
            if e.get('keys'):  # Codex passes a server only some of its own environment: these too
                out += ['-c', f'mcp_servers.{n}.env_vars={_toml(e["keys"])}']
        if e['tools']:
            out += ['-c', f'mcp_servers.{n}.enabled_tools={_toml(e["tools"])}']
        if e.get('tool_timeout'):
            out += ['-c', f"mcp_servers.{n}.tool_timeout_sec={e['tool_timeout']}"]
        if e.get('required'):
            out += ['-c', f'mcp_servers.{n}.required=true']
        if e['approve']:
            out += ['-c', f"mcp_servers.{n}.default_tools_approval_mode='approve'"]
            for tool in sorted(set(e['tools']) - set(e.get('auto_tools', e['tools']))):
                out += ['-c', f"mcp_servers.{n}.tools.{tool}.approval_mode='prompt'"]
    return out
