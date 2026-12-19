"""Model pickers for the existing subscription/API channels. Unknown capabilities stay hidden.

Codex capabilities come from model/list; GPT from its sign-in model catalog. Claude's explicit
model IDs and DeepSeek's official endpoint use documented capabilities (checked 2026-10-28).
No model names or effort settings are added to member prompts.
"""
import contextlib
import json
import subprocess
import threading
import time
from urllib.parse import urlsplit

LABELS = {'': '默认', 'none': '关闭思考', 'minimal': '最低', 'low': '低', 'medium': '中',
          'high': '高', 'xhigh': '很高', 'max': '最高', 'ultra': '超高'}
HOME_DEFAULT = 'low'  # the home effort when the user has not chosen one (user 2026-11-10)

# One request's effort, carried by the thread that sends it (user 2026-11-10: the home effort goes with the home request,
# the shared connection's own effort -- the work one -- is never switched and switched back).
_asked = threading.local()


@contextlib.contextmanager
def asked_effort(value):
    """Inside: every request this thread sends uses `value` ('' = the channel's default) instead of conn.effort."""
    previous = getattr(_asked, 'value', None)
    _asked.value = value
    try:
        yield
    finally:
        _asked.value = previous


def effort(conn):
    """The effort of the request being sent now: the one asked for this thread, else the connection's own -- under the
    channel's default model only while that model is known to take it (effort_fits: her (room, member); the default can
    move under a saved effort, user 2026-12-10), the channel's own ('') otherwise."""
    value = getattr(_asked, 'value', None)
    if value is not None:
        return value
    own = getattr(conn, 'effort', '')
    fits = getattr(conn, 'effort_fits', None)
    return own if not own or getattr(conn, 'model', None) or fits is None or default_takes(*fits, own) else ''


def home_effort(choice, efforts):
    """The home effort to send: the chosen one, else low; only one the model is known to take ('' when none fits)."""
    values = [e['value'] if isinstance(e, dict) else e for e in efforts]
    wanted = (choice or {}).get('home_effort')
    wanted = HOME_DEFAULT if wanted is None else wanted
    return wanted if wanted in values else ''


def lowest_effort(efforts):
    """The lowest effort the model is known to take that still thinks ('none' is left out); '' when none fits."""
    values = {e['value'] if isinstance(e, dict) else e for e in efforts}
    return next((e for e in LABELS if e not in ('', 'none') and e in values), '')


def known_efforts(room, member, conn):
    """Confirmed efforts for the current model. A refreshed room catalog wins over cached capabilities.
    Only nonempty results are cached; an unavailable/unknown model can be looked up again next time.
    Callers decide whether unknown capabilities mean a channel default or skipping this request."""
    base = getattr(conn, 'base', conn)
    try:  # "the channel's default model": the efforts of the model it really answers with
        model = str(getattr(base, 'model', '') or default_model(room, member, base) or '')
    except Exception:
        return None
    key = (member, model)
    if not model and not unnamed_default(base):
        # A channel that names its default does not name one now: the settings' "使用渠道默认模型" entry and its cache
        # still hold the former default's efforts, which are not this one's (Codex review 2026-12-10).
        room.home_efforts.pop(key, None)
        return []
    listed = next((c for c in room.model_options.get(member, []) if c['model'] == model), None)
    if listed is None:
        if efforts := room.home_efforts.get(key):
            return efforts
        room.home_efforts.pop(key, None)  # Discard empty entries left by earlier versions too.
        try:
            catalog = available(base)
        except Exception:
            return None
        listed = next((c for c in catalog if c['model'] == model), None) if model \
            else {'efforts': shared_efforts(catalog)}
    efforts = listed['efforts'] if listed else []
    if efforts:
        room.home_efforts[key] = efforts
    else:
        room.home_efforts.pop(key, None)
    return efforts


def default_takes(room, member, value):
    """Whether the model her channel answers with now takes her saved effort (effort(), for work requests under
    "使用渠道默认模型"): looked up at most once a minute, unknown counts as no."""
    seen = room.default_fits.get(member)
    if seen is None or time.monotonic() - seen[0] > 60:
        efforts = known_efforts(room, member, room.work_members.get(member)) or ()
        seen = room.default_fits[member] = (time.monotonic(), [e['value'] if isinstance(e, dict) else e for e in efforts])
    return value in seen[1]


def shared_efforts(catalog):
    """The efforts every listed model takes alike ([] when they differ): what a default the channel does not name
    takes whichever of them it is (user 2026-12-10: Claude's three models all take low..max)."""
    sets = [c['efforts'] for c in catalog if c.get('model')]
    return sets[0] if sets and all(s == sets[0] for s in sets) else []


def default_efforts(room, member, conn, catalog):
    """The efforts offered with "使用渠道默认模型": those of the model the channel answers with, else the shared ones."""
    try:
        model = default_model(room, member, conn)
    except Exception:
        return []
    if model:
        return next((c['efforts'] for c in catalog if c['model'] == model), [])
    return shared_efforts(catalog) if unnamed_default(conn) else []


def unnamed_default(conn):
    """Only Claude's command line never names its default; its listed models' shared efforts stand for it. Where a
    channel that names its default (GPT, Codex) does not name one now, its efforts are unknown (Codex review
    2026-12-10: a lone listed model is not the default)."""
    from .connectors import CLIConnector
    return isinstance(conn, CLIConnector) and conn.provider != 'codex'


def default_model(room, member, conn):
    """The model a channel answers with when none is pinned, where the channel tells it ('' where it does not: the
    Claude command line's alias may move; its efforts are then the ones all its listed models share).
    GPT keeps its own (forgotten on a new login). Codex's settings are read for each request that uses them."""
    from .connectors import CLIConnector, GPTConnector
    if isinstance(conn, GPTConnector):
        return conn.module().default_model()
    if not (isinstance(conn, CLIConnector) and conn.provider == 'codex'):
        return ''
    # Without --model Codex uses its current settings. Cache only the catalog's recommendation and capabilities.
    if model := codex_configured_model(conn):
        return model
    # A refreshed catalog is authoritative, even if the former default still exists or no default is listed.
    listed = room.model_options.get(member)
    if listed is None:
        if cached := room.home_efforts.get((member, None)):
            return cached
        listed = available(conn)
    recommended = next((c for c in listed if c.get('default') and c.get('model')), None)
    if recommended is None:
        room.home_efforts.pop((member, None), None)
        return ''
    model = recommended['model']
    room.home_efforts[(member, model)] = recommended['efforts']
    room.home_efforts[(member, None)] = model
    return model


def option(model, efforts=(), label=None):
    return {'model': model, 'label': label or model,
            'efforts': [{'value': e, 'label': LABELS[e]} for e in efforts if e in LABELS and e]}


def codex_models(conn):
    result = []

    def take(page):
        result.extend(dict(option(m['model'], [e['reasoningEffort'] for e in m.get('supportedReasoningEfforts', [])],
                                  m.get('displayName')), **({'default': True} if m.get('isDefault') else {}))
                      for m in page['data'] if not m.get('hidden'))
        return {'cursor': page['nextCursor'], 'limit': 100} if page.get('nextCursor') else None

    ok = _codex_ask(conn, 'model/list', {'limit': 100, 'includeHidden': False}, take)
    if not ok or not result:
        raise ValueError('未能获取 Codex 的模型列表，请确认已登录后重试。')
    return result


def codex_configured_model(conn):
    """The model Codex's own settings name for her requests (config/read in her home and folder, as she is sent:
    config.toml, its profile, the project's); '' when none is set."""
    found = []

    def take(answer):
        config = answer.get('config') or {}
        found.append(((config.get('profiles') or {}).get(config.get('profile') or '') or {}).get('model')
                     or config.get('model') or '')

    if not _codex_ask(conn, 'config/read', {'includeLayers': False, 'cwd': str(conn.workdir())}, take) or not found:
        raise ValueError('未能读取 Codex 的设置，请确认已登录后重试。')
    return str(found[0])


def _codex_ask(conn, method, params, take):
    """One request to Codex's app-server, run in her own home and folder; take(result) -> the next params (paging) or
    None. False when it failed or took too long."""
    from .connectors import cli_args, child_env, _kill
    # The app-server protocol needs a live stdin (the .cmd one-shot stdin wrapper cannot do that).
    args = cli_args(conn.executable(), ['app-server'], stdin=False)
    proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            cwd=conn.workdir(), env=conn.env() if hasattr(conn, 'env') else child_env(),  # by key: her own home
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    errors = []

    def send(message):
        proc.stdin.write((json.dumps(message) + '\n').encode())
        proc.stdin.flush()

    def read():
        try:
            send({'id': 1, 'method': 'initialize', 'params': {
                'clientInfo': {'name': 'leswi', 'version': '1'}, 'capabilities': {}}})
            for line in proc.stdout:
                data = json.loads(line)
                if data.get('error'):
                    raise RuntimeError(method)
                if data.get('id') == 1:
                    send({'method': 'initialized'})
                    send({'id': 2, 'method': method, 'params': params})
                elif data.get('id') == 2:
                    more = take(data['result'])
                    if not more:
                        return
                    send({'id': 2, 'method': method, 'params': more})
        except Exception as exc:
            errors.append(exc)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(30)
    timed_out = reader.is_alive()
    if not timed_out:
        proc.stdin.close()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            _kill(proc)
    else:
        _kill(proc)
    reader.join(2)
    if not proc.stdin.closed:
        proc.stdin.close()
    proc.stdout.close()
    return not (timed_out or errors)


def available(conn):
    from .connectors import CLIConnector, GPTConnector
    from .members import APIMember
    if isinstance(conn, CLIConnector):
        if conn.provider == 'codex':
            return codex_models(conn)
        # Explicit IDs avoid silently changing capability when a CLI alias moves to another model.
        return [option('claude-' + name, ('low', 'medium', 'high', 'xhigh', 'max'))
                for name in ('opus-5-5', 'sonnet-5-5', 'haiku-5-5')]
    if isinstance(conn, GPTConnector):
        return conn.module().model_options()
    if isinstance(conn, APIMember) and urlsplit(conn.base_url).hostname == 'api.deepseek.com':
        return [option(m, ('none', 'low', 'high', 'max')) for m in ('deepseek-flash', 'deepseek-v4-pro')]
    if isinstance(conn, APIMember):  # the other services (2026-11-18): what the service lists, efforts unknown so none
        from .members import fetch_models, chat_only
        try:
            key = conn.keys.load(conn.member_id) if conn.keys else None
            return [option(m) for m in chat_only(fetch_models(conn.base_url, key))] if key else []
        except Exception:
            return []
    return []
