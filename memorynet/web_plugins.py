"""The plugin and skill parts of the settings page (plan steps 2 and 3), moved out of web.py, which may only get
shorter: the lists, and what their ticks and buttons do. web.py hands every action here first (act returns None for
the ones that are not ours).

Each row has one tick (plan step 3). The first tick of a plugin or skill, or the first after it changed, shows what
`explain` says here; the page only shows these lines, it does not make up its own.

Adding from outside (plan step 4): files dropped on the window or picked, and a pasted address. A drop or pick is
uploaded file by file into a batch beside the staged copies, then moved into the inbox as it is, so all three go the
same way: plugin_import reads it; what it recognizes waits as a card saying what it is and is installed
only after the user confirms. What it cannot install stays as a grey row with its reason.
"""
import http.server
import json
import pathlib
import re
import secrets
import shutil
import tempfile
import threading
import time
import urllib.parse

from . import attachments, chat_import, lanes, mcp_list, own, panel_usage, persona_biography, persona_sources, plugin_import, skills, web_import, web_import_wizard
from . import life_material
from . import plugins as plugin_kinds
from .plugins import CAPABILITIES, PANEL_DATA_LINES, TYPES, recommended

_INBOX_LOCK = threading.Lock()  # one look at the inbox at a time: two would stage the same new file twice
_CHAT_INSTALL_LOCK = threading.Lock()
_CHAT_INSTALLS = 'chat_addon_installs'
CARD_NEWS = {'chat_import_card': '有聊天记录等你确认导入', 'addon_install_card': '有插件和技能等你确认安装'}
_UPLOADS = {}  # batch -> [files, bytes] received so far
_UPLOAD_LOCK = threading.Lock()
_WAITING = ('need_node', 'need_package')  # recognized, but something must be installed on the computer first
# Services whose MCP address Leswi knows, by the site the user would paste (any page on it, e.g. the account page).
# Also the buttons at the top of the 接网上的服务 form (2026-11-19: a new user cannot know an MCP address), so key_page
# says where the key is copied from and does what it is for.
KNOWN_SERVICES = {'pixellab.ai': {'name': 'PixelLab', 'url': 'https://api.pixellab.ai/mcp',
                                  'key_page': 'https://www.pixellab.ai/account', 'does': '画像素图、角色动画、游戏地图和音效'}}

ON_LIST = {'yes': '推荐清单：在', 'changed': '推荐清单：在推荐清单里，但内容和推荐的那版不一样',
           'no': '推荐清单：不在（不在的意思是 Leswi 没见过它，不是说它有问题）'}


def explain_plugin(chat, p):
    """The lines of the first tick's box for a plugin, or None when ticking asks nothing."""
    if p['asked']:
        return None
    label = getattr(chat, 'label', str)
    lines = ['它的内容改过了，和你上次勾的时候不一样。'] if p['changed'] else []
    if p['type'] == 'persona':
        lines.append('这是一份陪伴人设：只有文字和一张图，不运行程序。')
    elif p['type'] == 'panel':  # never "cannot reach the network" (interface v4 section 8): only what is stopped
        lines += ['这是一个面板插件：只有一份网页，不运行程序。勾上后设置左栏会多一个入口，在隔离的小框里显示。',
                  '它能做：' + (p['description'] or '这个插件没说'),
                  '要的数据：' + ('、'.join(PANEL_DATA_LINES[d] for d in p['panel']['data']) if p['panel'] else '没说'),
                  '要不要联网：插件声明不联网。Leswi 拦住了其中 7 种方式，另有 1 种（WebRTC）拦不住，第一次打开面板时会写明。',
                  ON_LIST[recommended('plugins', p)]]
        return lines
    elif p.get('url'):
        lines.append('这个插件在网上运行，成员用它时连到：' + p['url'])
    else:
        lines.append('这个插件会在你的电脑上运行。')
    lines.append('它能做：' + (p['description'] or '这个插件没说'))
    if p['type'] != 'persona':
        lines.append('会碰：' + ('、'.join(p['touches']) if p['touches'] else '这个插件没说会碰什么'))
        lines.append('要不要联网：' + {True: '要', False: '不要', None: '这个插件没说要不要联网，按会联网对待'}[p['network']])
    if p['keys']:
        lines.append('要你填的密钥：' + '、'.join(k['label'] for k in p['keys']) + '（勾上后在下面填，只交给这个插件）')
    if p['type'] == 'mcp':
        lines.append('给这些成员用：' + ('、'.join(label(m) for m in p['members']) if p['members'] else '所有成员'))
    lines.append(ON_LIST[recommended('plugins', p)])
    return lines


def explain_skill(s):
    if s['asked']:
        return None
    lines = ['它的内容改过了，和你上次勾的时候不一样。'] if s['changed'] else []
    lines.append('它教成员做什么：' + (s['description'] or '这个技能没说'))
    if s['scripts']:
        lines.append('里面有脚本，Leswi 不会运行，成员只能看。')
    lines.append(ON_LIST[recommended('skills', s)])
    return lines


def skill_listing(chat):
    out = []
    for s in chat.skills.all():
        row = dict({k: s[k] for k in ('id', 'name', 'description', 'builtin', 'state', 'author', 'body', 'spaces', 'changed')},
                   plugin=s.get('plugin', False), explain=explain_skill(s))
        prev = pathlib.Path(s['folder']) / 'SKILL.md.prev'
        if s['changed'] and prev.is_file():  # what it said when the user last ticked it (skills.add_from_member keeps it)
            row['prev'] = prev.read_text(encoding='utf-8', errors='replace')
        out.append(row)
    return out


def _cache(chat):
    root = getattr(chat, 'mcp_root', None)
    return mcp_list.path(root).with_name(mcp_list.CACHE) if root is not None else None


def tool_choices(chat, p):
    """The tools a tool plugin can hand out, for picking (2026-11-17): what it listed when it last started, within
    what its plugin.json offers. None: it never started here, so they are not known yet."""
    entry, cache = (chat.plugins.mcp_entry(p, keys=False), _cache(chat)) if p['type'] == 'mcp' else (None, None)
    known = mcp_list.known_tools(entry, cache) if entry and cache else None
    if known is None:
        return None
    return [{'name': t['name'], 'description': t['description'].split('。', 1)[0].split('. ', 1)[0][:80]}
            for t in known if not entry['tools'] or t['name'] in entry['tools']]


def look_inside(chat, pid):
    """Start a tool plugin once so its tool list is known for picking; the user asked, and it is on (approved)."""
    from .mcp_client import Bridge
    p = chat.plugins.get(pid)
    entry = chat.plugins.mcp_entry(p) if p and p['type'] == 'mcp' and p['state'] == 'on' and not p['problem'] else None
    if entry is None or _cache(chat) is None:
        raise ValueError('这个插件现在没开，开着才能看里面有哪些工具。')
    if len(entry['secrets']) < len(entry['keys']):
        raise ValueError('先把这个插件要的密钥填上，才能打开看。')
    bridge = Bridge({pid: entry}, _cache(chat))  # not in the cache yet, so it starts and is remembered
    try:
        bridge.start()
        if bridge.problems:
            raise ValueError('没打开：' + '；'.join(bridge.problems)[:300])
    finally:
        bridge.close()


# A tool that only reads the account (balance, credits, quota) and needs no arguments: calling it costs nothing and
# shows the key really works, which a tool list alone does not (some services list tools without one).
ACCOUNT_TOOL = re.compile(r'(get|check|show|view|read|fetch|my)?_?(account_)?'
                          r'(balance|credits?|quota|usage|subscription|account|whoami)(_info|_status)?', re.I)


def _account_check(bridge):
    """{tool, ok, said} from one free read of the account, or None when the service offers no such tool."""
    for t in bridge.tools:
        tool = t['name'].split('__', 2)[-1]
        if ACCOUNT_TOOL.fullmatch(tool) and not (t.get('parameters') or {}).get('required'):
            said = str(bridge.call(t['name'], '{}', seconds=20))
            return {'tool': tool, 'ok': not said.startswith('错误：'), 'said': ' '.join(said.split())[:300]}
    return None


def try_web(chat, url, key='', check=True):
    """Connect once to a service the user typed in, before anything is added: {tools: [{name, description}],
    check: _account_check}. The tool list is remembered (the cache) so it is there for picking once it is added."""
    from .mcp_client import Bridge, remember
    url, key = str(url or '').strip(), str(key or '').strip()
    if not mcp_list._safe_url(url):
        raise ValueError('网址要以 https:// 开头（这台电脑上的服务可以用 http://127.0.0.1）。')
    entry = mcp_list.entry('web', {'url': url, 'keys': ['KEY'], 'token': 'KEY'})
    entry['secrets'] = {'KEY': key} if key else {}
    bridge = Bridge({'web': entry})  # no cache: a known address would be listed from memory, not tried
    try:
        bridge.start()
        if bridge.problems:
            raise ValueError('没连上：' + bridge.problems[0].split('：', 1)[-1][:240]
                             + '。看看网址是不是那家写的 MCP 地址，密钥对不对；有的服务要在网页上登录，这里接不了。')
        listed = [dict(t, name=t['name'].split('__', 2)[-1]) for t in bridge.tools]
        checked = _account_check(bridge) if check and listed else None
    finally:
        bridge.close()
    if not listed:
        raise ValueError('连上了，但它没列出能做的事，接上也用不了。')
    remember(_cache(chat), entry, [{k: t[k] for k in ('name', 'description', 'parameters')} for t in listed])
    return {'tools': [{'name': t['name'], 'description': ' '.join(t['description'].split())[:120]} for t in listed],
            'check': checked}


def add_web(chat, name, url, key='', costs=True, *, all_spaces=False):
    """The user said 装上 after seeing the list: tried once more as it is now, then added."""
    tools = try_web(chat, url, key, check=False)['tools']
    pid = chat.plugins.add_web(name, url, key, '能做：' + '、'.join(t['name'] for t in tools[:12]) + ('等' if len(tools) > 12 else ''),
                               costs=costs, all_spaces=all_spaces)
    p = chat.plugins.get(pid)
    return {'say': f'「{p["name"]}」接上了，已经勾上。', 'ticked': True, 'all_spaces': all_spaces,
            'skills': [], 'plugins': [{'id': pid, 'name': p['name']}]}


def listing(chat):
    """The plugins, then the old mcp.json entries no plugin has taken (they run as they are; the user can move one
    into a plugin to turn it on and off here)."""
    out = [dict({k: p[k] for k in ('id', 'name', 'type', 'description', 'builtin', 'state', 'problem', 'author', 'model', 'changed', 'spaces', 'picked', 'keys', 'url', 'paid')},
                leftover=p.get('leftover_mark') or '', kind=TYPES.get(p['type'], p['type']) + ('·' + CAPABILITIES[p['capability']] if p['capability'] in CAPABILITIES else ''),
                explain=explain_plugin(chat, p), tools=tool_choices(chat, p), **_panel_row(chat, p))
           for p in chat.plugins.all()]
    for row in out:
        if row['type'] == 'persona':
            row['relationship'] = chat.pulse.relationship(row['id'])
            row['relationship_stage'] = chat.life_relationship(row['id'])
    if getattr(chat, 'mcp_root', None) is not None:
        taken = chat.plugins.mcp_taken()
        out += [{'id': n, 'name': n, 'type': 'mcp', 'description': e['note'], 'builtin': False, 'state': 'on',
                 'problem': '', 'author': '', 'model': '', 'kind': TYPES['mcp'], 'old': True}
                for n, e in mcp_list.load(chat.mcp_root).items() if n not in taken]
    return out


def _panel_row(chat, p):
    """A panel plugin's settings entry: hidden, need_grant (with what the grant page says) or granted."""
    if p['type'] != 'panel':
        return {}
    state = chat.plugins.panel_state(p)
    return {'panel_state': state, 'panel': panel_entry(p) if state != 'hidden' else None}


def panel_act(app, action, body):
    """The settings page's side of a panel (interface v4 sections 4 and 5). An answer to a panel's request is
    {'result': …} or {'error': {code, message, data}}, passed on as JSON-RPC."""
    plugins, host = app.chat.plugins, panel_host(app)
    pid, instance, space = str(body.get('id', '')), str(body.get('instance', '')), body.get('space')
    if action == 'panel_grant':
        plugins.grant_panel(pid)
        return app.settings()
    if action == 'panel_revoke':
        plugins.revoke_panel(pid)
        host.close(instance)
        return app.settings()
    if action == 'panel_left':  # the proxy saw the panel's frame load a second time: it navigated by itself
        host.close(instance)
        plugins.panel_left(pid)
        return app.settings()
    if action == 'panel_close':
        host.close(instance)
        return {'ok': True}
    try:
        if action == 'panel_open':
            return {'result': host.open(pid, space)}
        return {'result': host.usage(pid, instance, space, body.get('span'), body.get('target'))}
    except PanelError as exc:
        return {'error': exc.error}


def _root(chat):
    # resolved: plugin_import compares staged paths against the resolved inbox
    return pathlib.Path(chat.plugins.folder).parent.resolve()


def _staged_folder(root):
    return root / plugin_import.INBOX / '.staged'


def _card(r):
    """A grey row: what it is and, in plugin_import's words, why it is not installed."""
    source = r.get('_source')
    names = '、'.join(i['name'] for i in r.get('items', []))
    return {'id': pathlib.Path(r['staged']).name, 'name': pathlib.Path(source).name if source else names or _url_name(r.get('_url')),
            'items': names if source else '', 'reason': r['reason'], 'say': r['say'], 'inbox': bool(source)}


def _url_name(url):
    """A pasted address as a row name: owner/repo on GitHub, else the last part of the path, else the host."""
    if not url:
        return '贴的网址'
    parts = urllib.parse.urlsplit(url)
    path = [p for p in parts.path.split('/') if p]
    if parts.hostname == 'github.com' and len(path) >= 2:
        return '/'.join(path[:2])
    return urllib.parse.unquote(path[-1]) if path else parts.hostname or '贴的网址'


# The whole brief must fit attachments.INLINE_TEXT, or members get only the file's name and the box shows 0 字
# (DeepSeek, 11-17); the margin leaves room for a short note the user attaches beside it.
_BRIEF_LIMIT = attachments.INLINE_TEXT - 100
_BRIEF_EACH = 1200
_BRIEF_NAMES = ('readme', 'package.json', 'pyproject.toml', 'requirements.txt', 'setup.cfg', 'plugin.json',
                'marketplace.json', 'mcp.json', '.mcp.json', 'manifest.json', 'skill.md', 'install', 'license')


def _brief_wanted(rel):
    """The files that say what a package is: readmes, manifests and other notes near the top, never deep inside."""
    name = rel.name.lower()
    return len(rel.parts) <= 4 and (name.startswith(_BRIEF_NAMES) or (rel.suffix.lower() == '.md' and len(rel.parts) <= 2))


def brief(chat, sid):
    """The install helper (2026-11-17): a grey row the user wants a member to look at. Leswi writes what is in the
    staged copy (the file list and the text of its readmes and manifests) into one attachment and a question for
    the input box; nothing is sent, so no member is asked and nothing is spent until the user sends it."""
    root = _root(chat)
    if not re.fullmatch(r'[a-f0-9]{32}', str(sid)):
        raise ValueError('没有这一项。')
    stage, r = plugin_import._staged(root, {'staged': str(_staged_folder(root) / sid)})
    name = _card(r)['name']
    payload = stage / 'payload'
    files = []
    for p in (payload.rglob('*') if payload.is_dir() else []):
        if p.is_file():
            rel = p.relative_to(payload)
            if len(rel.parts) > 1 and re.fullmatch(r'package-\d+\..+\.unpacked', rel.parts[0]):
                rel = pathlib.PurePosixPath(*rel.parts[1:])  # a pasted address's download name means nothing to anyone
            files.append((p, rel))
    files.sort(key=lambda f: (len(f[1].parts), f[1].as_posix()))  # the top first: it says most if the list is cut
    head = [f'# 装不上的包：{name}', '', f'Leswi 说：{r["say"]}', '']
    if r.get('_source'):
        head.append(f'放进来的是：{pathlib.Path(r["_source"]).name}')
    if r.get('_url'):
        head.append(f'贴的网址是：{r["_url"]}')
    if r.get('items'):
        head.append('Leswi 认出了一部分：' + '、'.join(i['name'] for i in r['items']))
    listed = [f'- {rel.as_posix()}（{p.stat().st_size} 字节）' for p, rel in files] or ['（包没能打开，里面的内容读不到。）']
    notes = []
    for p, rel in files:
        if not _brief_wanted(rel):
            continue
        try:
            with p.open('rb') as stream:  # only the start: a huge readme is never read whole
                raw = stream.read(_BRIEF_EACH * 4)
                more = bool(stream.read(1))
        except OSError:
            continue
        text = raw.decode('utf-8', errors='replace')
        cut = more or len(text) > _BRIEF_EACH
        notes.append((rel.as_posix(), text[:_BRIEF_EACH].replace('```', "'''").strip(), cut))
    room = _BRIEF_LIMIT - len('\n'.join(head)) - 40  # 40: the list's heading
    wanted = sum(len(n) + len(t) + 30 for n, t, _ in notes)
    list_room = max(room - wanted, room * 2 // 5)  # the notes say more, but the list keeps at least two fifths
    shown, used = [], 0
    for line in listed:
        if used + len(line) + 1 > list_room:
            break
        shown.append(line)
        used += len(line) + 1
    body = ['', f'## 里面的文件（共 {len(files)} 个' + (f'，只列前 {len(shown)} 个' if len(shown) < len(files) else '') + '）', ''] + shown
    left = room - used
    for rel, text, cut in notes:
        fit = left - len(rel) - 20
        if fit < 80:
            break
        if cut or len(text) > fit:  # cut at _BRIEF_EACH or by the room left: either way say so (DeepSeek, 11-17)
            text = text[:fit - 10] + '\n……（后面省略）'
        body += ['', f'## {rel}', '', '```', text, '```']
        left -= len(rel) + len(text) + 20
    text = '\n'.join(head + body) + '\n'
    ask = (f'帮我看看这个装不上的插件包「{name}」（附件里是 Leswi 整理的文件清单和说明）。'
           '它是干什么的？为什么装不上？要我自己在电脑上装什么、怎么装？能不能整理成 Leswi 认得的技能或插件？')
    return {'file': re.sub(r'[\\/:*?"<>|]', '-', name) + '-包里有什么.md', 'text': text[:_BRIEF_LIMIT], 'ask': ask}


def _look(r, i, item):
    """One recognized item before it is installed (2026-11-17, the user's picture): its type, what it does, what it
    may touch, and what to watch out for, read from the staged copy only (nothing in it runs)."""
    folder = pathlib.Path(r['staged']) / 'items' / str(i)
    if item['kind'] == 'skill':
        info = skills.parse((folder / 'SKILL.md').read_text(encoding='utf-8-sig'))[0]
        info = {k: skills._text(v) for k, v in info.items()}
        scripts = any(p.is_file() and p.suffix.lower() in skills.SCRIPTS for p in folder.rglob('*'))
        tag, power = '技能', ['只是一份给成员看的做法，不运行程序。']
        if scripts:
            power.append('里面带了脚本，Leswi 不会运行，成员只能看。')
        runs = False
    else:
        info = json.loads((folder / 'plugin.json').read_text(encoding='utf-8'))
        kind = info.get('type', 'mcp')
        tag = '工具插件' if kind == 'mcp' else TYPES.get(kind, '插件') + ('·' + CAPABILITIES[info['capability']] if info.get('capability') in CAPABILITIES else '')
        runs = kind not in ('persona', 'panel')
        if kind == 'panel':
            power = ['只有一份网页，不运行程序；勾上后在设置里一个隔离的小框里显示。',
                     '要不要联网：插件声明不联网。Leswi 拦住了其中 7 种方式，另有 1 种（WebRTC）拦不住，第一次打开面板时会写明。']
        elif runs:
            power = ['会在你的电脑上运行。',
                     '会碰：' + ('、'.join(map(str, item['touches'])) if item['touches'] else '它没说会碰什么'),
                     '要不要联网：' + {True: '要', False: '不要', None: '它没说，按会联网对待'}[item['network']]]
            if info.get('url'):
                power[0] = '在网上运行：' + str(info['url'])
            if mcp_list.key_names(info):
                power.append('要你在设置里填密钥：' + '、'.join(k['label'] for k in mcp_list.key_names(info)))
        else:
            power = ['只有文字和一张图，不运行程序。']
    risk = []
    if recommended('skills' if item['kind'] == 'skill' else 'plugins', dict(info, folder=folder)) != 'yes':
        risk.append('不在推荐清单里：Leswi 没见过它，' + ('确认来源可信再装。' if runs else '不是说它有问题。'))
    if runs and item['network'] is None:
        risk.append('没说要不要联网。')
    if item['renamed_from']:
        risk.append(f'和已有的同名，装上后叫「{item["name"]}」。')
    return {'tag': tag, 'name': item['name'], 'does': str(info.get('description') or '它没说'), 'power': power, 'risk': risk}


def _ready(r, life=False):
    # Work collision names are provisional; the companion library resolves its own names on install.
    items = (dict(i, name=i.get('_name', i['name']), renamed_from=None) if life and i['kind'] == 'skill' else i for i in r['items'])
    card = dict(_card(r), ready=True, look=[_look(r, i, item) for i, item in enumerate(items)])
    if r.get('_skipped'):
        card['look'][0]['risk'].append('包里有一段会自动执行的设置，Leswi 不装这一段。')
    return card


def _done(r):
    return {'say': r['say'], 'all_spaces': bool(r.get('all_spaces')), 'names': [i['name'] for i in r['items']],
            'skills': [{'id': i['id'], 'name': i['name']} for i in r['items'] if i['kind'] == 'skill'],
            'plugins': [{'id': i['id'], 'name': i['name']} for i in r['items'] if i['kind'] == 'mcp']}


def _fetched(root):
    """Fetched packages not installed yet (waiting for the user, or for Node.js or a package): they have no inbox
    original, so scan does not see them."""
    out = []
    for path in _staged_folder(root).glob('*/result.json'):
        try:
            r = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if isinstance(r, dict) and not r.get('_source') and not r.get('_installed') and (r.get('reason') is None or r.get('reason') in _WAITING):
            out.append(plugin_import.recheck(root, r))
    return out


def inbox(chat):
    """List packages awaiting approval and grey rows for packages with a problem."""
    root = _root(chat)
    life = hasattr(chat, 'life_skills') and chat.in_life()
    cards = []
    with _INBOX_LOCK:
        for r in plugin_import.scan(root) + _fetched(root):
            if r.get('_installed'):  # installed before; only its inbox original was left behind
                plugin_import.install(root, r)
                continue
            cards.append(_ready(r, life) if r['reason'] is None else _card(r))
    return {'cards': cards, 'installed': []}


def install_one(app, chat, sid, enable=None):
    """Install only after approval. The checkbox can explicitly enable the reviewed contents."""
    root = _root(chat)
    life = hasattr(chat, 'life_skills') and chat.in_life()
    if not re.fullmatch(r'[a-f0-9]{32}', str(sid)):
        raise ValueError('没有这一项。')
    with _INBOX_LOCK:
        saved = plugin_import._staged(root, {'staged': str(_staged_folder(root) / sid)})[1]
        r = plugin_import.install(root, saved, tick=enable is True, all_spaces=isinstance(enable, bool), life=life)
    out = inbox(chat)
    if r.get('_installed'):
        if not saved.get('_installed'):
            if book := getattr(chat, 'life_skills' if life else 'work_skills', None):
                book._listed = (0.0, None)
            if enable is True and any(i['kind'] == 'plugin' for i in r['items']):
                with app.space_lock:
                    chat.plugins.load()
                    app.refresh_companions()
                    app.open_life()
            elif any(i['kind'] != 'skill' for i in r['items']):
                chat.plugins._listed = (0.0, None)
        return dict(out, installed=[_done(r)])
    return dict(out, say=r['say'])


def watch_room(app, chat):
    chat.offer_chat_import = lambda *args: chat_import.offer(app, chat, *args)
    chat.offer_addon_install = lambda member, original, readonly: offer_addon_install(app, chat, member, original, readonly)


def room_cards(app, chat):
    return {'chat_import_cards': chat_import.cards(app, chat), 'addon_install_cards': list(_addon_cards(chat).values())}


def _addon_cards(chat):
    return json.loads(chat.net._meta(_CHAT_INSTALLS) or '{}')


def offer_addon_install(app, chat, member, original, readonly):
    entry = chat._task_entry(member)
    lane = lanes.entry_lane(chat.net, entry)
    if (not entry or not entry.get('since') or original > entry['since']
            or lanes.lane_of(chat.net, original) != lane or not chat.file_visible(original, member)):
        raise ValueError('请使用本轮能看到的、当前附栏内的附件消息。')
    files = [f for f in chat.files_for(original) if plugin_import._archive(pathlib.Path(f['name']))]
    if not files:
        raise ValueError('这条消息没有插件或技能压缩包。')
    stopped = chat._cancel(member, entry)
    with _CHAT_INSTALL_LOCK:
        cards = _addon_cards(chat)
        card = next((c for c in cards.values() if c['original'] == original), None)
        if not card and (receipt := chat.net._meta(f'{_CHAT_INSTALLS}:{original}')):
            return '这条消息的安装已完成。' + receipt
        new = card is None
        if new:
            root = _root(chat)
            with tempfile.TemporaryDirectory() as folder:
                batch = pathlib.Path(folder) / '聊天附件'
                batch.mkdir()
                for f in files:
                    name, raw = chat.read_file(original, f['index'])
                    (batch / f'{f["index"]}-{attachments.safe_name(name)}').write_bytes(raw)
                result = plugin_import.take(root, batch)
            if result['reason'] or stopped.is_set():
                plugin_import.discard(root, result)
                raise ValueError('已停止，尚未安装。' if stopped.is_set() else result['say'])
            card = dict(_ready(result), original=original, member=member, lane=lane, files=[f['name'] for f in files])
            cards[card['id']] = card
            chat.net._set_meta(_CHAT_INSTALLS, json.dumps(cards, ensure_ascii=False))
    with app.space_lock:
        if stopped.is_set():
            raise ValueError('已停止，尚未安装。')
        if card['id'] not in _addon_cards(chat):
            return chat.net._meta(f'{_CHAT_INSTALLS}:{original}') or '这张安装确认卡已处理。'
        if (chat.power_of(member) and member in chat.enabled and not readonly
                and not chat._project_readonly(member)):
            done = answer_addon_install(app, chat, card['id'], True)
            text = f'{chat.label(member)} {done["receipt"]}'
            chat.keep_notice(text, after=entry['since'], lane=lane)
            chat.on_event('notice', {'text': text, 'kept': True, 'lane': lane})
            return done['receipt'] + '已在当前附栏通知用户。'
        if new:
            chat.on_event('addon_install_card', card.copy())
    return '已在当前聊天放出一张安装确认卡。用户可回复「你装」或点「装上」，确认后安装并启用。'


def addon_install_for_message(chat, text, lane, talking_to, targets):
    """Resolve a direct user confirmation to one already reviewed batch."""
    if chat.in_life() or (targets is not None and len(targets) != 1):
        return None
    if text.startswith('@'):
        named = chat.at_members(text)
        if len(named) != 1 or not (mention := chat.mentions[named[0]].match(text, 1)):
            return None
        talking_to = named[0]
        text = text[mention.end():].lstrip(' ，,：:')
    if targets is not None:
        if talking_to and talking_to != targets[0]:
            return None
        talking_to = targets[0]
    # Exact user confirmations are an alternative to the button. Quoted text, attachments and model
    # output cannot authorize this action. In particular, no installer target can be supplied in the text.
    said = text.strip().rstrip('。！!.').casefold()
    if said not in ('你装', '你装吧', '你来装', '装上', '这五个都装上', 'go ahead and install', 'install them'):
        return None
    cards = [c for c in _addon_cards(chat).values() if c['lane'] == lane
             and c['member'] in chat.enabled and (not talking_to or c['member'] == talking_to)]
    if len(cards) == 1 and (said != '这五个都装上' or len(cards[0]['files']) == 5):
        return cards[0]
    return None


def answer_addon_install(app, chat, sid, approve, *, if_pending=False):
    if not isinstance(sid, str) or not re.fullmatch(r'[a-f0-9]{32}', sid) or type(approve) is not bool:
        raise ValueError('没有这张安装确认卡。')
    with app.space_lock, _CHAT_INSTALL_LOCK:
        cards = _addon_cards(chat)
        if sid not in cards:
            if if_pending:
                return None
            raise ValueError('这张安装确认卡已处理，或不在这个空间。')
        card = cards.pop(sid)
        done = {'id': sid, 'lane': card['lane'], 'approved': approve}
        if approve:
            result = install_one(app, chat, sid, enable=True)
            if not result['installed']:
                raise ValueError(result['say'])
            done['receipt'] = '已安装并启用：' + '、'.join(result['installed'][0]['names']) + '。'
            chat.net._set_meta(f'{_CHAT_INSTALLS}:{card["original"]}', done['receipt'])
        else:
            root = _root(chat)
            plugin_import.discard(root, {'staged': str(_staged_folder(root) / sid)})
        chat.net._set_meta(_CHAT_INSTALLS, json.dumps(cards, ensure_ascii=False))
    chat.on_event('addon_install_done', done.copy())
    return done


def install_from_chat(app, chat, card, user_id):
    try:
        if answer_addon_install(app, chat, card['id'], True, if_pending=True) is None:
            return
        text = '用户已在聊天里确认，这批插件和技能已安装并启用。可以继续使用。'
    except (ValueError, OSError) as exc:
        text = f'这批插件和技能没有装上：{exc}'
    chat.keep_notice(text, member=card['member'], after=user_id, lane=card['lane'])
    chat.on_event('notice', {'text': text, 'kept': True, 'lane': card['lane']})


def _upload_dir(root, batch):
    if not re.fullmatch(r'[a-f0-9]{32}', str(batch)):
        raise ValueError('上传编号不对。')
    return _staged_folder(root) / ('upload-' + batch)


def upload(chat, batch, name, raw):
    """One dropped file, at its path inside what was dropped (a folder keeps its layout)."""
    root = _root(chat)
    folder = _upload_dir(root, batch)
    try:
        parts = plugin_import._parts(name)
    except plugin_import._Refuse:
        raise ValueError(plugin_import.SAY['path_escape']) from None
    if not parts:
        raise ValueError(plugin_import.SAY['path_escape'])
    with _UPLOAD_LOCK:
        if batch not in _UPLOADS:
            _UPLOADS[batch] = [0, 0]
            _clear_old_uploads(root)
        got = _UPLOADS[batch]
        got[0] += 1
        got[1] += len(raw)
        if got[0] > plugin_import.MAX_FILES or got[1] > plugin_import.MAX_DOWNLOAD:
            raise ValueError(plugin_import.SAY['too_big'])
    target = folder.joinpath(*parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('xb') as stream:
        stream.write(raw)
    return {'ok': True}


def _clear_old_uploads(root):
    for old in _staged_folder(root).glob('upload-*'):
        try:
            if time.time() - old.stat().st_mtime > 3600 and old.name[len('upload-'):] not in _UPLOADS:
                shutil.rmtree(old)
        except OSError:
            pass


def _free_name(inbox, name):
    if not (inbox / name).exists():
        return inbox / name
    suffix = next((s for s in plugin_import.ARCHIVES if name.lower().endswith(s)), pathlib.Path(name).suffix)
    stem = name[:len(name) - len(suffix)] if suffix else name
    n = 2
    while (inbox / f'{stem}（{n}）{suffix}').exists():
        n += 1
    return inbox / f'{stem}（{n}）{suffix}'


def upload_done(chat, batch, keep=True):
    """Everything dropped has arrived: move it into the inbox as it is, then look at the inbox (keep=False drops it)."""
    root = _root(chat)
    folder = _upload_dir(root, batch)
    with _UPLOAD_LOCK:
        _UPLOADS.pop(batch, None)
    if folder.is_dir():
        if keep:
            inbox_folder = root / plugin_import.INBOX
            for entry in sorted(folder.iterdir()):
                entry.rename(_free_name(inbox_folder, entry.name))
        shutil.rmtree(folder, ignore_errors=True)
    return inbox(chat) if keep else {'ok': True}


def fetch(chat, url):
    """A pasted address. Recognized: kept as a card waiting for the user's yes (one that waits for Node.js as a grey
    row); anything else is said and its download thrown away. A web page that is not a package (a service's site)
    comes back as web: {name, url} for the 接网上的服务 form, filled in when the service is known."""
    root, url = _root(chat), str(url).strip()
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or '').lower() if parts.scheme in ('https', 'http') else ''
    known = next((s for site, s in KNOWN_SERVICES.items() if host == site or host.endswith('.' + site)), None)
    if known:
        return dict(inbox(chat), say='', web=dict(known))
    r = plugin_import.fetch(root, url)
    if r['reason'] is None or r['reason'] in _WAITING:
        return dict(inbox(chat), new=pathlib.Path(r['staged']).name, say='')
    plugin_import.discard(root, r)
    if r['reason'] == 'not_a_package_url' and host and host != 'github.com' and not host.endswith('.github.com'):
        return dict(inbox(chat), say='', web={'name': '', 'url': ''})
    return dict(inbox(chat), say=r['say'])


def post(handler, app, url, query, raw):
    """The one route web.py hands over for uploads (plan step 4); False when it is not ours."""
    if url.path != '/api/plugins/upload':
        return False
    handler._send(200, upload(app.chat, (query.get('batch') or [''])[0], (query.get('path') or [''])[0], raw))
    return True


def act(app, action, body):
    try:
        return _act(app, action, body)
    except plugin_import._Refuse as exc:  # e.g. a junction put where the inbox should be
        raise ValueError(plugin_import.SAY[exc.reason]) from None


def _act(app, action, body):
    chat = app.chat
    if action.startswith("memory_ownership") or action == "companion_diary":
        from . import web_memory
        return web_memory.act(app, action, body)
    if action.startswith('import_assistant_'):
        return web_import.act(app, action.removeprefix('import_assistant_'), body)
    if action.startswith('chat_import_'):
        return chat_import.act(app, action, body)
    if action == 'companion_features':
        if body.get('name') is None:
            raise ValueError('无效的陪伴开关。')
        features = chat.pulse.features(body['name'], body.get('on'))
        if (body['name'] == 'instant_reply' and body.get('on')) or (body['name'] == 'enabled' and not body.get('on')):
            chat.life_delivery_tick(flush=True)
        return features
    if action == 'companion_sticker_tags':
        member = body.get('member')
        if not isinstance(member, str) or member not in chat.companions:
            raise ValueError('找不到这位陪伴成员。')
        return {'stickers': chat.sticker_book(member).manual_tags(body.get('name'), body.get('tags'))}
    if action == 'companion_web_search':
        endpoint = life_material.search_endpoint(body.get('endpoint'))
        return chat.pulse.web_search({'endpoint': endpoint, 'limit': body.get('limit')})
    if action == 'companion_reach':
        changes = {key: body[key] for key in ('frequency', 'quiet') if key in body}
        if not changes:
            raise ValueError('无效的主动联系设置。')
        return chat.pulse.reach(changes)
    if action == 'companion_relation':
        member = body.get('member')
        if not isinstance(member, str) or member not in chat.companions:
            raise ValueError('找不到这位陪伴成员。')
        if not isinstance(body.get('value'), str):
            raise ValueError('无效的关系设置。')
        return {'relationship': chat.pulse.relationship(member, body['value'])}
    if action in ('panel_grant', 'panel_revoke', 'panel_left', 'panel_close', 'panel_open', 'panel_usage'):
        return panel_act(app, action, body)
    if action == 'preview_sandbox':  # files.js shows a web page through the same token-free proxy as a panel
        return {'origin': panel_host(app).origin()}
    if action == 'plugin_inbox':
        return inbox(chat)
    if action == 'plugin_inbox_drop':  # 从收件箱删掉 / 不要了
        root = _root(chat)
        if not re.fullmatch(r'[a-f0-9]{32}', str(body.get('id', ''))):
            raise ValueError('没有这一项。')
        plugin_import.discard(root, {'staged': str(_staged_folder(root) / body['id'])})
        return inbox(chat)
    if action == 'plugin_fetch':
        return fetch(chat, body.get('url', ''))
    if action == 'plugin_web_known':  # the services the form offers as one click
        return {'services': list(KNOWN_SERVICES.values())}
    if action == 'plugin_web_try':  # 接网上的服务: 连一下. The key is used for this try only, never kept here.
        return try_web(chat, body.get('url', ''), body.get('key', ''))
    if action == 'plugin_web_add':  # …then 装上
        return dict(inbox(chat), installed=[add_web(chat, body.get('name', ''), body.get('url', ''), body.get('key', ''),
                                                            body.get('costs') is not False, all_spaces=body.get('all_spaces') is True)])
    if action == 'plugin_ask':  # 请成员看看 on a grey row
        return brief(chat, body.get('id', ''))
    if action == 'plugin_install':  # 装上 on a card
        return install_one(app, chat, body.get('id', ''), body.get('enable'))
    if action == 'addon_install_answer':
        return answer_addon_install(app, chat, body.get('id'), body.get('approve'))
    if action == 'plugin_upload_done':
        return upload_done(chat, body.get('batch', ''), keep=body.get('keep', True) is not False)
    if action == 'plugin_limits':
        return {'bytes': plugin_import.MAX_DOWNLOAD, 'files': plugin_import.MAX_FILES, 'say': plugin_import.SAY['too_big']}
    if action == 'plugin_state':
        with app.space_lock:  # a removal of the life area checks for companions under it (Codex review 2026-11-23)
            chat.plugins.set_state(body['id'], bool(body.get('on')))
            app.refresh_companions()  # read under the lock; a persona switched on brings the life area, her model's status
            app.open_life()
        return app.settings()
    if action == 'plugin_spaces':
        chat.plugins.set_spaces(body['id'], body.get('spaces') or [])
        return app.settings()
    if action == 'plugin_tools':  # tools: the names kept; null: all of them again
        tools = body.get('tools')
        chat.plugins.set_tools(body['id'], None if tools is None else list(tools))
        return app.settings()
    if action == 'plugin_key':  # a key the plugin asks for, typed by the user; empty takes it away. Never sent back.
        chat.plugins.save_key(body['id'], str(body.get('name', '')), str(body.get('key', '')))
        return app.settings()
    if action == 'plugin_look_inside':
        look_inside(chat, body['id'])
        return app.settings()
    if action == 'plugin_adopt':  # an old mcp.json entry moves into a plugin folder, on as it was
        written = mcp_list.written(chat.mcp_root).get(body['id'])
        if not isinstance(written, dict) or mcp_list.entry(body['id'], written) is None:
            raise KeyError('旧的设置文件里没有这一条了。')
        chat.plugins.adopt(body['id'], written)
        return app.settings()
    if action in ('persona_get', 'persona_save', 'persona_biography_edit', 'persona_biography_estimate',
                  'persona_biography_redraft', 'persona_biography_material'):
        from .companion import CORE_MAX, Persona
        p = chat.plugins.get(body['id'])
        if not p or p['type'] != 'persona':
            raise KeyError('没有这个人设。')
        if action.startswith('persona_biography_'):
            return web_import_wizard.saved_biography(app, action, p, body, web_import._helper)
        if action == 'persona_get':
            folder = pathlib.Path(p['folder'])
            store = own.store(chat.root, True)
            with store.lock:
                biography = persona_biography.load(store.db, persona_biography.member_key(p['id'], folder))
            return {'ok': True, 'name': p['name'], 'relationship_stage': chat.life_relationship(p['id']),
                    'text': (folder / 'persona.md').read_text(encoding='utf-8'),
                    'limit': CORE_MAX, 'appearance': chat.pulse.photo_appearance(p['id']),
                    'fiction': dict(persona_sources.public(persona_biography.materials(biography, folder)),
                                    revision=(biography or {}).get('revision', 0)),
                    **({'biography': persona_biography.public(biography, english=app.prompt_english())}
                       if biography and biography['entries'] else {})}
        appearance = persona_biography.photo_appearance(body.get('appearance'))
        if 'appearance' in body and appearance is None:
            raise ValueError('请选择角色照片的画风。')
        Persona(p['id'], p['folder']).save_core(body.get('text', ''))  # the user edits who she is; nobody else can
        if p['state'] == 'on':
            chat.plugins.set_state(p['id'], True)  # the user's own edit keeps it approved
        with app.space_lock:
            app.refresh_companions()
        if appearance:
            chat.pulse.photo_appearance(p['id'], appearance)
        return app.settings()
    if action == 'persona_model':  # which API member lends her the model; a card from elsewhere has none of its own
        from .companion import Persona
        p = chat.plugins.get(body['id'])
        if not p or p['type'] != 'persona' or p['builtin']:
            raise KeyError('没有这个人设。')
        Persona(p['id'], p['folder']).save_model(body.get('model', ''))
        if p['state'] == 'on':
            chat.plugins.set_state(p['id'], True)  # the user's own choice keeps it approved
        else:
            chat.plugins.load()  # the list's five-second cache would still show the old model
        with app.space_lock:  # a model lent to her may make her a companion again
            app.refresh_companions()  # the new model's status, not the old one's
        return app.settings()
    if action == 'plugin_delete':
        chat.plugins.delete(body['id'])
        with app.space_lock:
            app.refresh_companions()  # a deleted persona leaves the member list at once (found 2026-11-17)
        return app.settings()
    if action == 'plugin_clear_copy':  # 清掉旧副本: the very copy she was shown (copy: its mark), never another plugin
        chat.plugins.clear_copy(body['id'], str(body.get('copy') or ''))
        return app.settings()
    if action == 'skill_state':
        chat.skills.set_state(body['id'], bool(body.get('on')))
        return app.settings()
    if action == 'skill_spaces':
        chat.skills.set_spaces(body['id'], body.get('spaces') or [])
        return app.settings()
    if action == 'skill_delete':
        chat.skills.delete(body['id'])
        return app.settings()
    return None

# ----- panel plugins, host side (plan 2026-11-25 step 2, interface v4) --------------------------------------------
# A static HTML page shown as a settings group, two frames deep as MCP Apps asks: the settings page (P1) holds a
# sandbox proxy served from a second listener on another port (P2, another origin, without the window's token or any
# /api/), and the proxy holds the panel in an srcdoc frame with only allow-scripts. Both layers carry a CSP allowing
# no network at all, and the proxy's frame-src 'none' stops the panel navigating away. WebRTC still gets out (risk accepted
# 2026-11-25); the grant page says so in PANEL_RISK, and nothing here may say the panel cannot reach the network.
# The panel asks for data with leswi/usage/read; the settings page passes it to PanelHost.usage, which checks the
# grant and the plugin's digest every time, cuts the answer to the granted scope, and merges only identical requests.
PANEL_SPANS = ('6h', '12h', '24h', '7d', '30d', 'all')  # dashboard.SPANS
PANEL_USAGE_KEYS = ('since', 'today', 'total', 'members', 'buckets')  # left out entirely without the usage grant
PANEL_ALL_KEYS = ('target', 'spaces', 'unread')  # the other spaces' names: only with usage_all
PANEL_ALWAYS_KEYS = ('schema', 'scope', 'space', 'span', 'generated_at')
# Interface v4 section 5.2: fixed words, never shortened or softened; the user had them match the Edge check on 2026-12-05.
PANEL_RISK = ('首版面板有一种方式拦不住：WebRTC。面板网页想跳到外部网址会被拦下；网页一旦离开当前页面，Leswi 会关掉面板并停用插件。'
        '万一插件用 WebRTC 往外连，上面这些数据可能被传出去，传几次、传多久都没法保证，已经传出去的数据追不回来。'
        '聊天内容、密钥、文件路径不会交给面板。')
_POLICY = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; media-src data:; "
           "font-src data:; connect-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'; object-src 'none'")
SANDBOX_CSP = _POLICY  # the proxy page's header (3.2 a)
PANEL_META = f'<meta http-equiv="Content-Security-Policy" content="{_POLICY}">'  # the panel's own layer (3.2 b)
PANEL_MAX_INSTANCES = 20


class PanelError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.error = {'code': code, 'message': message, **({'data': data} if data is not None else {})}


def _need_grant():
    return PanelError(-32000, '未授权', {'state': 'need_grant'})


def panel_with_meta(html):
    """The panel's HTML with its CSP meta as the very first element, so no script of the page runs before it: right
    after a doctype (an HTML parser puts a meta there into <head>), else at the start."""
    text = html.lstrip('﻿')
    m = re.match(r'\s*<!doctype[^>]*>', text, re.I)
    at = m.end() if m else 0
    return text[:at] + PANEL_META + text[at:]


def panel_resource(p):
    """The panel as an MCP Apps UI resource record (interface v4 section 2.1)."""
    file = plugin_kinds.panel_file(p['folder'], p['panel'])
    if file is None:
        raise _need_grant()
    return {'uri': p['panel']['resource'], 'mimeType': 'text/html;profile=mcp-app',
            'text': file.read_text(encoding='utf-8'), '_meta': {'ui': {'csp': {}, 'permissions': {}}}}


def panel_scope(p):
    """Asked for in plugin.json, granted by the user, allowed here (6.1 rule 1)."""
    granted = (p['panel']['grant'] or {}).get('data') or []
    return [d for d in plugin_kinds.PANEL_DATA if d in p['panel']['data'] and d in granted]


def panel_entry(p):
    """What the settings page needs to list a panel and draw its grant page; None when it shows no entry."""
    return {'title': p['panel']['title'], 'title_en': p['panel'].get('title_en', ''), 'data': [PANEL_DATA_LINES[d] for d in p['panel']['data']], 'risk': PANEL_RISK}


def panel_cut(result, allowed, recent_usage):
    """Only the granted blocks of an answer, whatever the data side handed back (left out, never emptied)."""
    usage = 'usage' in allowed or 'usage_all' in allowed
    out = {k: v for k, v in result.items() if k in PANEL_ALWAYS_KEYS or (k in PANEL_USAGE_KEYS and usage)
           or (k in PANEL_ALL_KEYS and 'usage_all' in allowed) or (k == 'quota' and 'quota' in allowed)}
    if recent_usage and usage and 'recent' in result:
        out['recent'] = result['recent']
    out['scope'] = list(allowed)
    return out


def _panel_compute(chat, *, instance, space, span, authorize, target=None):
    """Step 3's data side: it merges only requests still being computed with the same grant version, and checks the
    grant again before it answers; its refusals reach the panel as they are."""
    try:
        return panel_usage.read(chat, instance=instance, space=space, authorize=authorize, span=span, target=target)
    except panel_usage.UsageError as exc:
        raise PanelError(exc.error['code'], exc.error['message'], exc.error.get('data') or None) from None


def _sandbox_page(host_origin):
    """The proxy (3.1, 3.3): forwards as it is between the settings page and the panel, answers only the two
    sandbox-* notifications, and tells the settings page when the panel's page is replaced (it navigated), even before
    it loaded: a listener put right after the CSP meta, ahead of the page, reports pagehide; a second load also counts."""
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>html,body{{margin:0;height:100%;background:transparent}}
iframe{{border:0;width:100%;height:100%;display:block}}</style></head><body><script>
(() => {{
  const HOST = {json.dumps(host_origin)};
  // A message sent during pagehide arrives with no source (its window is gone), so it carries a fresh random key.
  const KEY = crypto.getRandomValues(new Uint32Array(4)).join('-');
  const WATCH = '<script>((p, m) => addEventListener("pagehide", () => p.postMessage(m, "*"), true))(parent, '
    + '{{jsonrpc: "2.0", method: "ui/notifications/sandbox-pagehide", params: {{key: "' + KEY + '"}}}})</' + 'script>';
  let inner = null, loads = 0;
  const own = m => m && typeof m.method === 'string' && m.method.startsWith('ui/notifications/sandbox-');
  const tell = method => window.parent.postMessage({{jsonrpc: '2.0', method, params: {{}}}}, HOST);
  const leave = () => {{ inner.remove(); inner = null; tell('ui/notifications/sandbox-left'); }};
  window.addEventListener('message', e => {{
    if (e.source === window.parent && e.origin === HOST) {{
      if (own(e.data)) {{
        if (e.data.method === 'ui/notifications/sandbox-resource-ready' && !inner) build(e.data.params || {{}});
        return;
      }}
      if (inner) inner.contentWindow.postMessage(e.data, '*'); return;
    }}
    if (inner && own(e.data) && e.data.method === 'ui/notifications/sandbox-pagehide' && e.data.params?.key === KEY) leave();
    else if (inner && e.source === inner.contentWindow && !own(e.data)) window.parent.postMessage(e.data, HOST);
  }});
  function build(p) {{
    inner = document.createElement('iframe');
    inner.setAttribute('sandbox', 'allow-scripts');
    inner.addEventListener('load', () => {{ if (++loads >= 2 && inner) leave(); }});
    const html = String(p.html || ''), at = html.match(/^(\\s*<!doctype[^>]*>)?(\\s*<meta http-equiv="Content-Security-Policy"[^>]*>)?/i)[0].length;
    inner.srcdoc = html.slice(0, at) + WATCH + html.slice(at);
    document.body.appendChild(inner);
  }}
  tell('ui/notifications/sandbox-proxy-ready');
}})();
</script></body></html>"""


class _SandboxServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):  # a closed frame mid-request is normal here
        pass


class PanelHost:
    """One per window: the sandbox listener and the open panel instances."""

    def __init__(self, app):
        self.app = app
        self.server = None
        self.lock = threading.Lock()
        self.instances = {}  # instance -> {pid, space, at}

    def host_origin(self):
        server = getattr(self.app, 'server', None)
        return f'http://127.0.0.1:{server.server_port}' if server is not None else ''

    def origin(self):
        """The proxy's origin, started on first use and kept for the window's life (a daemon thread)."""
        with self.lock:
            if self.server is None:
                host = self

                class Handler(http.server.BaseHTTPRequestHandler):
                    def log_message(self, *args):
                        pass

                    def do_GET(self):
                        if self.path.split('?', 1)[0] != '/sandbox.html' or not host.host_origin():
                            self.send_error(404)
                            return
                        body = _sandbox_page(host.host_origin()).encode('utf-8')  # read now: P1 may have moved
                        self.send_response(200)
                        self.send_header('Content-Type', 'text/html; charset=utf-8')
                        self.send_header('Content-Security-Policy', SANDBOX_CSP)
                        self.send_header('Cache-Control', 'no-store')
                        self.send_header('X-Content-Type-Options', 'nosniff')
                        self.send_header('Content-Length', str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)

                self.server = _SandboxServer(('127.0.0.1', 0), Handler)
                threading.Thread(target=self.server.serve_forever, name='leswi-panel-sandbox', daemon=True).start()
            return f'http://127.0.0.1:{self.server.server_port}'

    def _granted(self, pid, fresh=True):
        p = self.app.chat.plugins.get(pid)
        if self.app.chat.plugins.panel_state(p, fresh=fresh) != 'granted':
            raise _need_grant()
        return p

    def open(self, pid, space):
        """A new instance of a granted panel in this space: what the settings page hands the proxy."""
        p = self._granted(pid)
        allowed = panel_scope(p)
        if not allowed:
            raise _need_grant()
        page, instance = panel_resource(p), secrets.token_urlsafe(18)
        with self.lock:
            while len(self.instances) >= PANEL_MAX_INSTANCES:
                self.instances.pop(min(self.instances, key=lambda k: self.instances[k]['at']))
            self.instances[instance] = {'pid': pid, 'space': space, 'at': time.monotonic()}
        return {'instance': instance, 'origin': self.origin(), 'resource': dict(page, text=panel_with_meta(page['text'])),
                'scope': allowed, 'spans': list(PANEL_SPANS)}

    def close(self, instance):
        with self.lock:
            self.instances.pop(instance, None)

    def _live(self, instance, pid, space):
        with self.lock:
            held = self.instances.get(instance)
        if not held or held['pid'] != pid or held['space'] != space:
            raise _need_grant()

    def _authorize(self, pid, instance, space):
        """What panel_usage.read asks before and after computing: (digest, asked for, grant) of this very plugin as it
        is now, or None when the instance was closed or moved or the grant no longer holds."""
        with self.lock:
            held = self.instances.get(instance)
        if not held or held['pid'] != pid or held['space'] != space:
            return None
        p = self.app.chat.plugins.get(pid)
        if self.app.chat.plugins.panel_state(p, fresh=True) != 'granted':
            return None
        grant = p['panel']['grant']
        return grant['digest'], list(p['panel']['data']), grant

    def usage(self, pid, instance, space, span, target=None):
        """One leswi/usage/read (4.3): checked again every time, cut to the scope. Only requests still being computed
        are merged, by the data side; nothing finished is kept (GPT's review 2026-11-25). target: panel_usage.read."""
        span = 'all' if span in (None, '') else span
        if span not in PANEL_SPANS:
            raise PanelError(-32602, '不认识的时间范围', {'span': span})
        self._live(instance, pid, space)
        authorize = lambda: self._authorize(pid, instance, space)  # noqa: E731
        try:
            result = _panel_compute(self.app.chat, instance=instance, space=space, span=span, target=target,
                                    authorize=authorize)
        except PanelError:
            raise
        except Exception as exc:  # the data side failing is said, never a crash of the window
            raise PanelError(-32603, '用量数据读取失败：' + str(exc)[:200]) from None
        checked = authorize()  # closed, moved or revoked since the data side's own last check: nothing goes back
        allowed = panel_usage.scope_for(*checked) if checked else []
        if not allowed:
            raise _need_grant()
        return panel_cut(result, allowed, checked[2].get('recent_usage') is True)


def panel_host(app):
    found = getattr(app, '_panel_host', None)
    if found is None:
        found = app._panel_host = PanelHost(app)
    return found
