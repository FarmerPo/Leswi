"""Members (ROADMAP: 成员接入预留统一接口). API members are configured here (members.json, no code); a member
that needs its own code comes as a "member" plugin (plugins.py).

Every member, built in or added by the user, offers the same few things:
    label                      shown name
    can_change_files           may it change a bound project
    send(prompt, cancelled, project=None, images=())  -> reply text
    status() -> (ok, text)     shown next to its name
    mention                    regex for its name in a message

Built in: Codex and Claude (their command-line tools, the user's subscriptions) and GPT (ChatGPT sign-in).
These stay (user decision: people who already pay for a plan must not be pushed to buy API access).
Added by the user: members reached through an OpenAI-compatible API, e.g. DeepSeek. The key is typed by the
user in the window and sealed with DPAPI; nobody else handles it.
"""
import json
import os
import pathlib
import re
import urllib.parse
import urllib.request

from .connectors import CLIConnector, GPTConnector
from .paths import data_dir
from .protect import default_protector
from .connector_deepseek import (APIMember, hands_on, check_base_url, chat_tools, LOCAL_HOSTS,
                                 DEEPSEEK_HOSTS, CHAT_MODEL, CHANGE_MODEL, TEXT_ONLY)

BUILT_IN = {'codex': r'codex|科迪克斯', 'claude': r'claude|克劳德', 'gpt': r'chatgpt|gpt'}
# Checked against DeepSeek's API reference on 2026-10-27: models deepseek-flash and deepseek-v4-pro; tools and
# image_url parts in the OpenAI chat format. The model can be changed or pinned in the settings.
PRESETS = {
    'deepseek': {'label': 'DeepSeek', 'base_url': 'https://api.deepseek.com', 'model': 'deepseek-flash', 'mention': r'deepseek|深度求索',
                 'vision': True, 'key_hint': '在 DeepSeek 开放平台（platform.deepseek.com）创建的 API 密钥，以 sk- 开头'},
    # User decision 2026-11-18: "点名字＋粘密钥" for these eight. One AI is one member: the key of OpenAI or Anthropic
    # connects GPT or Claude itself (member), instead of the sign-in or the command line, and the memory stays hers.
    # The model is the one the service lists first among `family` when the key is checked (fetch_models); `model` is
    # only the fallback when the list cannot be read. Base URLs and model names to be confirmed with real keys.
    'openai': {'label': 'OpenAI', 'member': 'gpt', 'base_url': 'https://api.openai.com/v1', 'model': 'gpt-6.1', 'family': 'gpt-',
               'vision': True, 'key_hint': '在 platform.openai.com 创建的 API 密钥，以 sk- 开头'},
    'anthropic': {'label': 'Anthropic', 'member': 'claude', 'base_url': 'https://api.anthropic.com/v1', 'model': 'claude-opus-5-5',
                  'family': 'claude-opus', 'vision': True, 'key_hint': '在 console.anthropic.com 创建的 API 密钥，以 sk-ant- 开头'},
    # User 2026-11-22: Gemini gets its own button. Google's OpenAI-compatible endpoint. Checked against Google's model
    # and deprecation pages 2026-11-22: gemini-2.5-flash is closed to new users (Codex found it); "gemini-flash-latest"
    # is Google's alias that follows the current Flash, and 3.5 Flash-Lite is what Google names for new projects.
    # `also`: tried in turn when the first cannot answer for this key (add_preset). Not yet tried with a real key.
    'gemini': {'label': 'Gemini', 'base_url': 'https://generativelanguage.googleapis.com/v1beta/openai', 'model': 'gemini-flash-latest',
               'also': ('gemini-3.5-flash-lite',), 'family': '', 'mention': r'gemini|双子座', 'vision': True,
               'key_hint': '在 Google AI Studio（aistudio.google.com）创建的 API 密钥，以 AIza 开头；有免费额度'},
    'grok': {'label': 'Grok', 'base_url': 'https://api.x.ai/v1', 'model': 'grok-4', 'family': 'grok', 'mention': r'grok',
             'vision': False, 'key_hint': '在 console.x.ai 创建的 API 密钥，以 xai- 开头'},
    'kimi': {'label': 'Kimi', 'base_url': 'https://api.moonshot.cn/v1', 'model': 'kimi-k2', 'family': 'kimi', 'mention': r'kimi|月之暗面',
             'vision': False, 'key_hint': '在 Kimi 开放平台（platform.moonshot.cn）创建的 API 密钥，以 sk- 开头'},
    'qwen': {'label': '通义', 'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1', 'model': 'qwen-plus', 'family': 'qwen',
             'mention': r'通义|千问|qwen', 'vision': False, 'key_hint': '在阿里云百炼（bailian.console.aliyun.com）创建的 API 密钥，以 sk- 开头'},
    'zhipu': {'label': '智谱', 'base_url': 'https://open.bigmodel.cn/api/paas/v4', 'model': 'glm-4.6', 'family': 'glm',
              'mention': r'智谱|glm', 'vision': False, 'key_hint': '在智谱开放平台（open.bigmodel.cn）创建的 API 密钥'},
    'openrouter': {'label': 'OpenRouter', 'base_url': 'https://openrouter.ai/api/v1', 'model': 'openrouter/auto', 'family': 'openrouter/auto',
                   'mention': r'openrouter', 'vision': False, 'key_hint': '在 openrouter.ai 创建的 API 密钥，以 sk-or- 开头'},
    'ollama': {'label': 'Ollama', 'base_url': 'http://127.0.0.1:11434/v1', 'model': '', 'family': '', 'mention': r'ollama',
               'vision': False, 'local': True, 'key_hint': '本机的 Ollama 不用密钥，先装好 Ollama 并下载一个模型'},
}
LOCAL_KEY = 'local-no-key'  # a server on this computer takes no key; the store still holds one so the member counts as set up
NOT_SET_UP = ('未安装', '未登录', '未填密钥')  # what status() says of a member not connected on this computer (app.js NOT_SET_UP)


def follow_status(rooms, member, ok, text):
    """User 2026-11-22 ("接入几个显示几个"): a member not installed or not signed in is not listed and not invited.
    Once she is connected she is invited again, in the rooms she was taken out of only (an unticked box stays)."""
    unset = not ok and text in NOT_SET_UP
    for room in [r for r in rooms if r is not None]:
        held = vars(room).setdefault('not_set_up', set())
        if unset and member in room.enabled:
            room.enabled.discard(member)
            held.add(member)
        elif not unset and member in held:
            room.enabled.add(member)
            held.discard(member)


def connection(m, c, label, status=None):
    """How one member is connected, as the member bar and the settings' member cards read it. status: the last
    (ok, text) her status() gave; None: still being checked."""
    ok, text = status or (None, '检查中…')
    return {'id': m, 'label': label, 'ok': ok, 'status': text, 'api': not hasattr(c, 'login'),
            # a built-in one can be connected either way, from her name (user 2026-11-19)
            'builtin': m in BUILT_IN, 'by_key': bool(getattr(c, 'by_key', False)) or (m in BUILT_IN and not hasattr(c, 'login')),
            'key_hint': PRESETS['anthropic' if m == 'claude' else 'openai']['key_hint'] if m in BUILT_IN else ''}


def fetch_models(base_url, key, timeout=15):
    """The model ids the service lists for this key, in its order. PermissionError: the key was refused."""
    import urllib.error
    headers = {'Authorization': 'Bearer ' + key}
    if 'anthropic.com' in base_url:  # its model list takes the key in its own header
        headers.update({'x-api-key': key, 'anthropic-version': '2023-06-01'})
    req = urllib.request.Request(base_url.rstrip('/') + '/models', headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise PermissionError('密钥不对，或者这个密钥没有开通 API。') from None
        raise
    listed = [str(m.get('id')) for m in (data.get('data') or data.get('models') or []) if isinstance(m, dict) and m.get('id')]
    if urllib.parse.urlsplit(base_url).hostname in LOCAL_HOSTS:
        listed = [m for m in listed if can_chat_locally(base_url, m, timeout) is not False]
    return listed


def try_chat(base_url, key, model, timeout=30):
    """One tiny message to the model, so a member is never kept that shows connected but cannot answer (Codex
    11-22: a model the service lists, or a default it does not list, may still be closed to this key).
    PermissionError: the key was refused. LookupError: this model does not answer for this key (not there, not open
    to new users, no quota). Anything else: the service could not be reached."""
    import urllib.error
    # the same request shape as a real message (connector_deepseek sends no token cap): o-series models refuse
    # max_tokens, and a thinking model given a small cap can spend it all thinking and say nothing (Codex 11-22)
    body = {'model': model, 'messages': [{'role': 'user', 'content': 'hi'}]}
    req = urllib.request.Request(base_url.rstrip('/') + '/chat/completions', data=json.dumps(body).encode('utf-8'),
                                 headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise PermissionError('密钥不对，或者这个密钥没有开通 API。') from None
        if exc.code in (400, 403, 404, 429):
            raise LookupError(exc.code) from None
        raise
    # a 200 with no readable words in it is no answer (Codex 11-22: empty `choices`, then an empty or non-text
    # `content`, was kept, and every message after failed)
    try:
        content = json.loads(raw.decode('utf-8'))['choices'][0]['message']['content']
    except (ValueError, KeyError, IndexError, TypeError):
        content = None
    if not (isinstance(content, str) and content.strip()):
        raise LookupError('no answer')


def can_chat_locally(base_url, model, timeout=5):
    """A local Ollama says what each model can do (/api/show); an embedding-only model cannot answer. None: the
    server did not say (not Ollama, or the call failed). The model list keeps those for a custom server; the Ollama
    preset only takes a model Ollama says can chat (add_preset)."""
    root = base_url.rstrip('/').removesuffix('/v1')
    req = urllib.request.Request(root + '/api/show', data=json.dumps({'model': model}).encode('utf-8'),
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            capabilities = json.loads(r.read().decode('utf-8')).get('capabilities')
    except Exception:
        return None
    return 'completion' in capabilities if isinstance(capabilities, list) else None


def chat_only(listed):
    """The listed models without the embedding ones (they search, they cannot talk)."""
    return [m for m in listed if 'embed' not in m.lower()]


def pick_model(preset, listed):
    """The preset's model when the service lists it, else the first listed of its family; a local server (no family)
    takes the first chat model it has. Otherwise the preset's own (a list of embedding models is no reason to pick one)."""
    if preset['model'] and preset['model'] in [m.removeprefix('models/') for m in listed]:  # Google lists "models/…"
        return preset['model']
    if preset.get('local'):
        listed = chat_only(listed)
        return listed[0] if listed else preset['model']
    family = [m for m in listed if preset.get('family') and m.lower().startswith(preset['family'])]
    return family[0] if family else preset['model']


def mention_for(member_id, connector, extra=()):
    """extra: the names and nicknames the user gave it (names.py); its original name keeps working too."""
    from .names import word_pattern
    original = getattr(connector, 'default_label', None) or getattr(connector, 'label', member_id)
    pattern = BUILT_IN.get(member_id) or getattr(connector, 'mention', None)
    pattern = '|'.join(([f'(?:{pattern})'] if pattern else []) + [word_pattern(w) for w in [original, *extra] if w])
    return re.compile(pattern, re.I)


def configure_work_member(room, member, connector, power, pins, choices):
    room.default_models[member] = getattr(connector, 'model', None)
    if member in power and hasattr(connector, 'max_power'):
        connector.max_power = bool(power[member])
    if member in pins and hasattr(connector, 'model'):
        connector.model = pins[member]
        connector.pinned = room.pins.chosen(member) is not None
    if member in choices and hasattr(connector, 'effort'):
        connector.effort = choices[member].get('effort', '')
    if hasattr(connector, 'effort'):  # a saved effort under the channel default goes only while that model takes it
        connector.effort_fits = (room, member)  # (model_choices.effort)


class KeyStore:
    """API keys, one sealed file per member, in MemoryNet's own accounts folder. prefix 'plugin': the keys plugins
    ask for (plugins.py), sealed the same way in the same folder (user decision 2026-11-17)."""
    def __init__(self, folder=None, protector=None, prefix='api'):
        self.folder = pathlib.Path(folder or data_dir() / 'accounts')
        self.protector = protector or default_protector()
        self.prefix = prefix

    def _file(self, member_id):
        return self.folder / f'{self.prefix}-{member_id}.key'

    def has(self, member_id):
        return self._file(member_id).is_file()

    def save(self, member_id, key):
        key = (key or '').strip()
        if len(key) < 8 or any(c.isspace() for c in key):
            raise ValueError('密钥格式不对。')
        self.folder.mkdir(parents=True, exist_ok=True)
        self._file(member_id).write_bytes(self.protector.seal(key.encode('utf-8')))

    def load(self, member_id):
        f = self._file(member_id)
        return self.protector.open(f.read_bytes()).decode('utf-8') if f.exists() else None

    def remove(self, member_id):
        self._file(member_id).unlink(missing_ok=True)


class Registry:
    """Which API members the user added (members.json, no secrets in it)."""
    def __init__(self, folder=None, keys=None):
        self.file = pathlib.Path(folder or data_dir()) / 'members.json'
        self.keys = keys or KeyStore()

    def added(self):
        return json.loads(self.file.read_text(encoding='utf-8')) if self.file.exists() else []

    def _write(self, items):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        temp = self.file.with_suffix('.tmp')
        temp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding='utf-8')
        os.replace(temp, self.file)

    def add_preset(self, preset, key, models=None, can_chat=can_chat_locally, chat=None):
        """models: fetch_models in the window, to check the key with the service's model list before keeping it and
        pick the model (None: no call out). can_chat: asks a local server whether a model can chat (True/False/None).
        chat: try_chat in the window; the model kept is the first (picked, then the preset's `also`) that answers.
        GPT and Claude by key: the same member as by sign-in or command line (one way at a time), so her words and
        memory stay one."""
        if preset not in PRESETS:
            raise KeyError(preset)
        info = PRESETS[preset]
        member_id = info.get('member', preset)
        key = LOCAL_KEY if info.get('local') and not str(key or '').strip() else str(key or '').strip()
        try:
            listed = models(info['base_url'], key) if models else []
        except PermissionError:
            raise
        except Exception:
            if info.get('local'):
                raise ValueError('连不上这台电脑上的 Ollama。先打开 Ollama，再下载一个模型（比如 ollama pull qwen3）。') from None
            # unchecked is not added: the key is not kept and her old way of connecting stays as it was
            raise ValueError(f'现在连不上 {info["label"]}，没法确认这个密钥能用，所以没有保存，原来的连接没动。'
                             '检查一下网络，过一会儿再试。') from None
        if info.get('local') and models:  # only a model Ollama itself says can chat; unsure is not saved
            answers = {m: can_chat(info['base_url'], m) for m in chat_only(listed)}
            if None in answers.values() and True not in answers.values():
                raise ValueError('Ollama 没说清它的模型能不能聊天，所以没有保存，原来的连接没动。'
                                 '把 Ollama 更新到新版再试。')
            listed = [m for m, ok in answers.items() if ok]
        model = pick_model(info, listed)
        if not model:
            raise ValueError('Ollama 里还没有能聊天的模型（只用来检索的向量模型不算）。'
                             '先下载一个（比如 ollama pull qwen3），再来添加。')
        if chat and not info.get('local'):
            model = self._answering(info, key, [model, *[m for m in info.get('also', ()) if m != model]], chat)
        self.keys.save(member_id, key)
        items = [i for i in self.added() if i['id'] != member_id]
        item = {k: v for k, v in info.items() if k not in ('member', 'family', 'local', 'key_hint', 'also')}
        if member_id in BUILT_IN:  # keeps the built-in name and the built-in way of calling her (BUILT_IN patterns)
            item.update(label={'gpt': 'GPT', 'claude': 'Claude'}.get(member_id, item['label']), mention=None)
        items.append(dict(item, id=member_id, preset=preset, model=model))
        self._write(items)
        return member_id

    @staticmethod
    def _answering(info, key, candidates, chat):
        """The first model that answers one message; nothing answering is not kept (the old connection stays).
        A server error (5xx) tries the next model too: user 11-24, Gemini's default model gave 503 while the key and
        the network were fine, and she was told to check her network."""
        import urllib.error
        busy = None
        for model in candidates:
            try:
                chat(info['base_url'], key, model)
                return model
            except PermissionError:
                raise
            except LookupError:
                continue
            except urllib.error.HTTPError as exc:
                if exc.code >= 500:
                    busy = exc.code
                    continue
                raise ValueError(f'{info["label"]} 回了错误码 {exc.code}，试发一句话没有成功，所以没有保存，原来的连接没动。'
                                 '过一会儿再试。') from None
            except Exception as exc:
                timed_out = isinstance(exc, TimeoutError) or 'timed out' in str(exc)
                why = '等了 30 秒没有回音' if timed_out else f'连接出错：{getattr(exc, "reason", exc)}'
                raise ValueError(f'现在连不上 {info["label"]}（{why}），没法确认这个密钥能发消息，所以没有保存，原来的连接没动。'
                                 '检查一下网络，过一会儿再试。') from None
        if busy:
            raise ValueError(f'{info["label"]} 那边的服务器出错了（错误码 {busy}，多半是太忙），不是密钥或网络的问题。'
                             '这次没有保存，原来的连接没动，过几分钟再试。')
        raise ValueError(f'这个密钥能连上 {info["label"]}，但试发一句话没有成功（模型对这个密钥没开放，或者额度用完了），'
                         '所以没有保存，原来的连接没动。过一会儿再试，或者到那家的网站看看额度。')

    def replace_key(self, member_id, key, models=None, chat=None):
        """A new key for a member already added, checked like adding her (Codex 11-22: a refused key was kept and she
        was invited again, then every message got 401). Not answering: not kept, the old key stays."""
        item = next((i for i in self.added() if i['id'] == member_id), None)
        if item is None:
            raise KeyError('没有这个成员。')
        key = str(key or '').strip()
        local = urllib.parse.urlsplit(item['base_url']).hostname in LOCAL_HOSTS
        try:
            if models:
                models(item['base_url'], key)
        except PermissionError:
            raise
        except Exception:
            raise ValueError(f'现在连不上 {item["label"]}，没法确认这个密钥能用，所以没有保存，原来的密钥没动。'
                             '检查一下网络，过一会儿再试。') from None
        if chat and not local:
            self._answering(item, key, [item['model']], chat)
        self.keys.save(member_id, key)

    def add_custom(self, label, base_url, model, key, vision=False, chat=None):
        """Any OpenAI-compatible service (another company's API, or a model server on this computer). chat: try_chat in
        the window; a service on the internet that does not answer one message is not added (same as add_preset)."""
        label, model = str(label or '').strip()[:20], str(model or '').strip()[:80]
        if not label or not model:
            raise ValueError('要填名字和模型名。')
        base_url = check_base_url(base_url)
        if chat and urllib.parse.urlsplit(base_url).hostname not in LOCAL_HOSTS:
            self._answering({'label': label, 'base_url': base_url}, str(key or '').strip(), [model], chat)
        member_id = re.sub(r'[^a-z0-9]+', '-', label.lower()).strip('-') or 'api'
        taken = set(BUILT_IN) | {i['id'] for i in self.added()}
        while member_id in taken:
            member_id += '-2'
        self.keys.save(member_id, key)
        items = self.added()
        items.append({'id': member_id, 'label': label, 'base_url': base_url, 'model': model, 'vision': bool(vision),
                      'mention': re.escape(label), 'preset': 'custom'})
        self._write(items)
        return member_id

    def remove(self, member_id):
        self._write([i for i in self.added() if i['id'] != member_id])
        self.keys.remove(member_id)

    def build(self):
        built = {}
        for i in self.added():
            member = built[i['id']] = APIMember(i['id'], i['label'], i['base_url'], i['model'], self.keys, i.get('mention'),
                                                i.get('vision', False))
            member.preset = i.get('preset', i['id'])  # where she came from, as the settings card reads it (web.py 'added')
        return built

    # A built-in member the user has no plan for can be hidden (2026-11-17: the list must not assume these three).
    # Hidden means not built at all: no login check, no invitations, not in the side list. Its words stay in memory.
    def _hidden_file(self):
        return self.file.with_name('members-hidden.json')

    def hidden(self):
        f = self._hidden_file()
        return [m for m in json.loads(f.read_text(encoding='utf-8')) if m in BUILT_IN] if f.exists() else []

    def initialize(self):
        # Check before startup saves the default space or opens its container.
        root = self.file.parent
        existing = ('spaces.json', 'spaces.mns', 'container/net.db', 'container/net.mnc',
                    'container/originals', 'spaces', 'life-chats')
        if not self.file.exists() and not self._hidden_file().exists() and not any((root / p).exists() for p in existing):
            self._save_hidden(list(BUILT_IN))

    def set_hidden(self, member_id, hide):
        if member_id not in BUILT_IN:
            raise KeyError('没有这个内置成员。')
        now = [m for m in self.hidden() if m != member_id] + ([member_id] if hide else [])
        self._save_hidden(now)

    def _save_hidden(self, ids):
        f = self._hidden_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        temp = f.with_suffix('.tmp')
        temp.write_text(json.dumps(ids), encoding='utf-8')
        os.replace(temp, f)


def builtin_connector(member):
    if member == 'gpt':
        return GPTConnector()
    connector = CLIConnector(member)
    connector.managed_memory = True
    return connector


def all_members(registry=None):
    registry = registry or Registry()
    registry.initialize()
    hidden = set(registry.hidden())
    by_key = registry.build()  # GPT or Claude connected by key replaces her sign-in / command line (add_preset)
    members = {m: builtin_connector(m) for m in ('codex', 'claude', 'gpt') if m not in hidden and m not in by_key}
    members.update((m, c) for m, c in by_key.items() if m not in hidden)
    return members
