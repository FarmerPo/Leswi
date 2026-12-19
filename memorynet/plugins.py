"""Plugins (user decision 2026-10-27): one entry for whatever a user later wants to plug into Leswi, without
changing its core. Skills (skills.py) are know-how a member follows; a plugin is code Leswi runs.

A plugin is a folder with plugin.json and the code it names:
    {"id": "comfyui", "name": "ComfyUI", "type": "capability", "capability": "draw",
     "description": "…", "entry": "plugin.py", "costs": true}
and may carry a SKILL.md telling members how to use it (it joins the skill list while the plugin is on).

Types:
- capability: something Leswi does for members. The first kind is "draw": the module's create(context) returns
  an engine with available() -> (ok, text) and draw(brief, references, count, transparent, cancelled) ->
  [(name, bytes, 'png'|'jpg')]. An engine may instead name a member that draws itself ("member": "codex").
- member: a new AI in the group; create(context) returns a connector (send, status, label).
- persona: a companion (ROADMAP: 大肥鱼): plugin.json names the API member whose model she uses ("model"), and
  persona.md says who she is. Text and a picture only, no code (companion.py).
- mcp: an MCP server the members' shells start themselves; plugin.json carries an mcp_list entry (command, args,
  env, approve, when, tools, members; or url and token for one on the web). Never loaded here; mcp_servers() hands
  the ones that are on to each round.
- panel (plan 2026-11-25, interface v4): one static HTML page shown as a settings group in an isolated frame
  (web_plugins.PanelHost). No code of its own, never loaded here, never seen by members; it reads the data the user granted.

Any plugin may ask for keys ("keys", mcp_list.key_names): the user types them in the settings, they are sealed with
the members' keys, and a plugin gets them when it starts (context['keys'], or an mcp server's environment).

Plugins are code that runs on the user's computer, so a plugin the user added or a member wrote loads only after
the user approves it, exactly as it was then: any change sends it back to "pending". Built-in plugins ship with
Leswi and are on unless the user turns them off. A plugin that fails to load is reported, never fatal.
"""
import csv
import filecmp
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import time

BUILTIN = pathlib.Path(__file__).with_name('builtin_plugins')
TYPES = {'capability': '能力', 'member': '成员', 'persona': '陪伴人设', 'mcp': 'MCP 插件', 'panel': '面板插件'}
CAPABILITIES = {'draw': '画图', 'chat_import': '聊天记录导入'}
LOADABLE = {'capability', 'member', 'persona'}
PANEL_DATA = ('usage', 'usage_all', 'quota')  # what a panel may ask for (interface v4 section 6.1; usage_all 12-07)
# What the grant page says each one hands over (user 2026-12-07: reading every space is granted again, said in words).
PANEL_DATA_LINES = {'usage': '你当时打开的那个空间的用量汇总，以及最近 20 次调用明细（时间、成员、类型、模型、token 数、花费、是否重试）',
                    'usage_all': '所有空间（含陪伴区）的名字和各自的用量汇总、最近 20 次调用明细，可在面板里切换或看合计；'
                                 '隔离的测试空间只能单独看，不算进合计',
                    'quota': '各成员账户的额度读数（所有空间共用）'}
PANEL_HTML_MAX = 2 * 1024 * 1024
PANEL_LEFT = '面板试图离开本地，已经停用。确认没问题再重新勾上。'


def panel_problem(folder, info):
    """'' when a panel plugin's plugin.json keeps to the first version's rules (interface v4 section 1), else why not."""
    panel = info.get('panel')
    if not isinstance(panel, dict):
        return 'plugin.json 里没写面板（panel）'
    if any(k in info for k in ('command', 'url', 'args', 'keys', 'entry')):
        return '首版面板插件不能带自己的程序'
    if info.get('network') is not False:
        return '首版面板插件必须声明 network: false'
    if not str(panel.get('resource') or '').startswith('ui://'):
        return '面板地址必须以 ui:// 开头'
    data = panel.get('data')
    if not isinstance(data, list) or not data:
        return '面板没说要什么数据'
    if strange := [str(d) for d in data if d not in PANEL_DATA]:
        return '面板要了不认识的数据：' + '、'.join(strange)
    ui = panel.get('ui') or {}
    if not isinstance(ui, dict) or ui.get('csp') or ui.get('permissions'):
        return '首版面板不支持放行外部域名' if isinstance(ui, dict) and ui.get('csp') else '首版面板不能要摄像头等权限'
    file = panel_file(folder, panel)
    if file is None:
        return '找不到面板文件'
    if file.stat().st_size > PANEL_HTML_MAX:
        return '面板文件太大'
    try:
        file.read_bytes().decode('utf-8')
    except UnicodeDecodeError:
        return '面板文件不是 UTF-8'
    return ''


def panel_file(folder, panel):
    """The panel's HTML inside its plugin folder, or None (missing, or a path that leaves the folder)."""
    name = str(panel.get('html') or '')
    folder = pathlib.Path(folder).resolve()
    if not name or pathlib.PurePath(name).is_absolute() or '..' in pathlib.PurePath(name.replace('\\', '/')).parts:
        return None
    file = (folder / name).resolve()
    return file if folder in file.parents and file.is_file() else None


def runtime_missing(info):
    """Check the declared components and the installed files they need before offering a built-in plugin."""
    needs = info.get('runtime') if isinstance(info.get('runtime'), list) else []
    if not needs:
        return []
    from .paths import runtime_dir
    root = runtime_dir()
    missing = [n for n in needs if not (root / n).exists()]
    for part in sorted({n.split('/')[0] for n in needs}):
        if part in missing:
            continue
        folder = root / part
        if part == 'vendor-mcp':
            sizes = _sdk_sizes(folder)
        else:
            parts = _shipped(folder)
            sizes = {rel: size for rel, (size, _) in parts.items()}
            if any(n.split('/', 1)[1] not in sizes for n in needs if n.startswith(part + '/')):
                sizes = {}
        if not sizes or not _has_files(folder, sizes):
            missing.append(part)
    return missing


def _has_files(folder, sizes):
    # On Windows a directory listing already supplies type and size. Never carry it across checks.
    by_dir = {}
    for rel, size in sizes.items():
        parent, _, name = rel.rpartition('/')
        by_dir.setdefault(parent, []).append((name, size))
    for parent, files in by_dir.items():
        base = folder / parent
        try:
            with os.scandir(base) as entries:
                found = {entry.name: entry for entry in entries}
        except OSError:
            found = {}
        # Keep the original path lookup for case differences and directories we cannot list.
        if any(not _has_file(found.get(name) or base / name, size) for name, size in files):
            return False
    return True


def _has_file(path, size):
    try:
        return path.is_file() and (size is None or path.stat().st_size == size)
    except OSError:
        return False


def _sdk_sizes(folder):
    """The shared SDK is a pip target, so use its installed RECORDs instead of a PARTS.json."""
    sizes = {}
    try:
        for record in folder.glob('*.dist-info/RECORD'):
            with record.open(encoding='utf-8', newline='') as lines:
                for rel, _, size in csv.reader(lines):
                    path = pathlib.PurePosixPath(rel)
                    if not rel or '\\' in rel or ':' in rel:
                        return {}
                    if path.is_absolute() or '..' in path.parts or '__pycache__' in path.parts or path.suffix == '.pyc':
                        continue
                    sizes[rel] = int(size) if size else None
    except (OSError, ValueError, csv.Error):
        return {}
    stdio = {'mcp/client/stdio.py', 'mcp/client/stdio/__init__.py'}
    return sizes if 'mcp/__init__.py' in sizes and stdio & sizes.keys() else {}


def _shipped(folder):
    """The expected files in a web component built and checked by the installer."""
    try:
        files = json.loads((folder / 'PARTS.json').read_text(encoding='utf-8'))['files']
        for rel, (size, digest) in files.items():
            path = pathlib.PurePosixPath(rel)
            if (path.is_absolute() or '..' in path.parts or '\\' in rel or ':' in rel
                    or type(size) is not int or size < 0 or not re.fullmatch(r'[0-9a-f]{64}', digest)):
                return {}
        return files
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def _plain_path(path):
    """An absolute path with no symlink or junction on its way."""
    if not path.is_absolute():
        return False
    return os.path.normcase(str(path.resolve(strict=True))) == os.path.normcase(os.path.abspath(path))


def _plain_contents(folder):
    """Only ordinary entries directly in this folder. Never follow a link to read or remove its target."""
    if not _plain_path(folder) or folder.is_symlink() or folder.is_junction():
        return {}
    files = {p.name: p for p in folder.iterdir()}
    return files if all(p.is_file() and not p.is_symlink() for p in files.values()) else {}


_SAME = {}


def _same_hash(path, want, fresh=False):
    st = path.stat()
    stamp = (st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino)
    if not fresh and path in _SAME and _SAME[path][0] == stamp:
        return _SAME[path][1] == want
    with path.open('rb') as file:
        digest = hashlib.file_digest(file, 'sha256').hexdigest()
    _SAME[path] = (stamp, digest)
    return digest == want


def _tree(folder):
    """File and directory inventory of an ordinary tree, refusing unexamined or redirected entries."""
    if not _plain_path(folder):
        return {}
    paths = {}
    pending = [folder]
    while pending:
        for path in pending.pop().iterdir():
            if path.is_symlink() or path.is_junction():
                return {}
            paths[path.relative_to(folder).as_posix()] = path
            if path.is_dir():
                pending.append(path)
            elif not path.is_file():
                return {}
    return paths


def _same_tree(folder, want, fresh=False):
    """Match the complete legacy tree, including directory names. A reference is a shipped file or a published hash."""
    tree = _tree(folder)
    dirs = {p.as_posix() for name in want for p in pathlib.PurePosixPath(name).parents if p.parts}
    if not want or tree.keys() != want.keys() | dirs or any(not tree[d].is_dir() for d in dirs):
        return False
    for name, expected in want.items():
        actual = tree[name]
        if not actual.is_file():
            return False
        if isinstance(expected, pathlib.Path):
            if fresh:
                if actual.read_bytes() != expected.read_bytes():
                    return False
            elif not filecmp.cmp(actual, expected, shallow=False):
                return False
        elif not _same_hash(actual, expected, fresh):
            return False
    return True


def _runs_shipped(mine, sign, info, fresh=False):
    from .paths import runtime_dir
    root = runtime_dir()
    part = root / sign['shipped']
    shipped = {rel: digest for rel, (_, digest) in _shipped(part).items()}
    command = pathlib.Path(mcp_list._expand(info.get('command') or ''))
    args = [mcp_list._expand(a) for a in info['args']] if isinstance(info.get('args'), list) else []
    if not _plain_path(command) or not command.is_file() or not args:
        return False
    if sign.get('python'):
        if command != pathlib.Path(mcp_list._expand(mine['command'])) or len(args) != 3:
            return False
        script, folder, module = args
        launcher = pathlib.Path(script)
        if (launcher != pathlib.Path(__file__).with_name('pyplugin.py') or not launcher.is_file()
                or not _plain_path(launcher) or module != sign['python'] + '.server'):
            return False
        sdk = root / 'vendor-mcp'
        sdk_sizes = _sdk_sizes(sdk)
        if not sdk_sizes or not shipped or not pathlib.Path(folder).is_absolute() or os.pathsep in folder:
            return False
        # One legacy pip target supplied both search and the SDK. Anything else in its import path stays with it.
        want = {rel: sdk / rel for rel in sdk_sizes}
        want.update(shipped)
        return _same_tree(pathlib.Path(folder), want, fresh)
    options = [mcp_list._expand(a) for a in mine['args'][1:]]
    if args[1:] != options and not (options[-2:-1] == ['--output-dir'] and args[1:-1] == options[:-1]
                                     and pathlib.Path(args[-1]) == pathlib.Path(options[-1])):
        return False
    if command.name.casefold() != 'node.exe' or not shipped.get('node.exe') or not _same_hash(command, shipped['node.exe'], fresh):
        return False
    entry = pathlib.Path(args[0])
    names = sign['node']
    suffix = pathlib.Path('node_modules', names[0], sign['entry'])
    if not _plain_path(entry) or not entry.is_file() or pathlib.Path(*entry.parts[-len(suffix.parts):]) != suffix:
        return False
    modules = entry.parents[len(suffix.parts) - 2]
    for name in names:
        if '/' in name and (modules / name.split('/')[0] / 'node_modules').exists():
            return False
        prefix = f'node_modules/{name}/'
        want = {rel[len(prefix):]: digest for rel, digest in shipped.items() if rel.startswith(prefix)}
        if not _same_tree(modules / name, want, fresh):
            return False
    return True


def is_older_copy(mine, info, mine_folder=None, folder=None, fresh=False):
    """Only replace a verified legacy install with the same settings and a complete built-in replacement."""
    sign = mine.get('replaces')
    if not isinstance(sign, dict) or not isinstance(info, dict) or info.get('broken'):
        return False
    if (info.get('type') or 'mcp') != sign.get('type'):
        return False
    try:
        if sign['type'] == 'panel':
            if folder is None or mine_folder is None:
                return False
            expected = {k: v for k, v in mine.items() if k != 'replaces'}
            files = _plain_contents(folder)
            return (info == expected and files.keys() == {'plugin.json', mine['panel']['html']}
                    and not panel_problem(mine_folder, mine)
                    and files[mine['panel']['html']].read_bytes() == (mine_folder / mine['panel']['html']).read_bytes())
        if folder is not None and _plain_contents(folder).keys() != {'plugin.json'}:
            return False
        launch = {'command', 'args', 'runtime', 'replaces', 'check'}
        allowed = mine.keys() - launch | {'command', 'args'}
        if info.keys() - allowed or any(info[k] != mine[k] for k in info.keys() - {'command', 'args'}):
            return False
        defaults = {'approve': False, 'when': 'work', 'members': [], 'tools': [], 'costs': False, 'network': None}
        if any(info.get(k, default) != mine.get(k, default) for k, default in defaults.items()):
            return False
        return not runtime_missing(mine) and _runs_shipped(mine, sign, info, fresh)
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        return False


def copy_mark(folder, fresh=False):
    """Which older copy the user saw: its folder name and contents. 清掉旧副本 sends it back and nothing else is
    deleted (Codex review 2026-12-06)."""
    return f'{pathlib.Path(folder).name}:{_digest(folder, fresh=fresh)}'


def _read_manifest(folder):
    try:
        info = json.loads((folder / 'plugin.json').read_text(encoding='utf-8'))
        if isinstance(info, dict):
            return info
    except (OSError, ValueError):
        pass
    return {'name': folder.name, 'type': '', 'broken': 'plugin.json 不是有效的 JSON'}


def _pid(folder, info):
    return re.sub(r'[^\w-]', '', str(info.get('id') or folder.name)) or folder.name


from . import mcp_list
from .skills import _digest, _spaces


class Plugins:
    def __init__(self, folder, builtin=BUILTIN, context=None, keys=None):
        self.folder, self.builtin = pathlib.Path(folder), pathlib.Path(builtin)
        self.state_file = self.folder / 'plugins.json'
        self.context = context or {}  # what a plugin may use: {'members': {...}, 'data': folder}
        self.keys = keys  # members.KeyStore(prefix='plugin'): the keys plugins ask for; None: none can be kept
        self.loaded, self.errors = {}, {}
        self._listed = (0.0, None)  # one look serves a few seconds (read several times per message)

    LIST_SECONDS = 5

    def _state(self):
        try:
            return json.loads(self.state_file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}

    def _save(self, state):
        self.folder.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding='utf-8')
        self._listed = (0.0, None)

    def all(self):
        at, listed = self._listed
        if listed is None or time.monotonic() - at >= self.LIST_SECONDS:
            listed = self._read_all()
            self._listed = (time.monotonic(), listed)
        return [dict(p, problem=p['problem'] or self.errors.get(p['id'], '')) for p in listed]

    def _read_all(self):
        state, out, mine = self._state(), [], {}
        read = {}
        for root in (self.builtin, self.folder):
            folders = [m.parent for m in sorted(root.glob('*/plugin.json'))] if root.is_dir() else []
            read[root] = [(f, info, _pid(f, info)) for f in folders for info in [_read_manifest(f)]]
        # Leswi's own wins over the user's older copy of it (本体清单 B1, 2026-12-06): both shared one on/off entry, so
        # it is listed once; the copy stays on disk until she clears it (delete). Another plugin, or an old mcp.json
        # entry, under the same id is hers and keeps working as before: then the built-in one stands aside.
        old_mcp = mcp_list.written(self.folder.parent)
        theirs = {}
        for folder, info, pid in read[self.folder]:
            theirs.setdefault(pid, []).append((folder, info))
        for root, builtin in ((self.builtin, True), (self.folder, False)):
            for folder, info, pid in read[root]:
                if builtin and (any(not is_older_copy(info, other, folder, at) for at, other in theirs.get(pid, []))
                                or pid in old_mcp and not is_older_copy(info, old_mcp[pid])):
                    continue
                if not builtin and pid in mine:
                    if not mine[pid]['leftover']:
                        mine[pid].update(leftover=str(folder), leftover_mark=copy_mark(folder))
                    continue
                s = state.get(pid, {})
                if s.get('state') == 'off':
                    status = 'off'
                elif builtin:
                    status = 'on'
                else:
                    status = 'on' if s.get('state') == 'on' and s.get('hash') == _digest(folder) else 'pending'
                kind = info.get('type', '')
                problem = info.get('broken') or ('' if kind in TYPES else f'不认识的插件类型：{kind}')
                if kind == 'capability' and info.get('capability') not in CAPABILITIES:
                    problem = problem or f"不认识的能力：{info.get('capability')}"
                if kind == 'mcp' and mcp_list.entry(pid, info) is None:
                    problem = problem or 'plugin.json 里没写怎么启动（command）或网址（url），或名字里有字母数字和 - 以外的字'
                if builtin and (missing := runtime_missing(info)):
                    problem = problem or f"软件自带的组件不全（{'、'.join(missing)}），重新安装 Leswi 可以补上"
                panel = None
                if kind == 'panel' and not problem:
                    written = panel_problem(folder, info)
                    problem = written or (PANEL_LEFT if s.get('panel_left') else '')
                    if not written:
                        grant = s.get('panel_grant') if isinstance(s.get('panel_grant'), dict) else None
                        panel = {'title': str(info['panel'].get('title') or info.get('name') or pid),
                                 'title_en': str(info['panel'].get('title_en') or ''),
                                 'resource': str(info['panel']['resource']), 'html': str(info['panel']['html']),
                                 'data': [d for d in PANEL_DATA if d in info['panel']['data']], 'grant': grant}
                touches = info.get('touches')
                asks = [dict(k, filled=bool(self.keys and self.keys.has(f'{pid}.{k["name"]}'))) for k in mcp_list.key_names(info)]
                out.append({'keys': asks, 'url': str(info.get('url') or '') if kind == 'mcp' else '','id': pid, 'name': info.get('name') or pid, 'type': kind, 'capability': info.get('capability', ''),
                            'description': info.get('description', ''), 'costs': bool(info.get('costs', True)),
                            # an mcp plugin the user said spends money (2026-11-19): only when she asked, never on its own
                            'paid': kind == 'mcp' and info.get('costs') is True,
                            'member': info.get('member', ''), 'model': info.get('model', ''),
                            'entry': info.get('entry', 'plugin.py'), 'builtin': builtin,
                            'state': status, 'problem': problem, 'folder': str(folder),
                            'author': s.get('author', ''), 'skill': (folder / 'SKILL.md').is_file(), 'panel': panel,
                            # what the first tick tells the user; missing is said as missing, never guessed (plan step 3)
                            'touches': [str(t) for t in touches] if isinstance(touches, list) else None,
                            'network': info['network'] if type(info.get('network')) is bool else None,
                            'members': [str(m) for m in info.get('members') or []] if kind == 'mcp' else [],
                            # which work spaces may use an mcp plugin (as skills); None: never ticked, every space
                            'spaces': _spaces(s) if kind == 'mcp' else None,
                            # which of its tools the user kept (2026-11-17); None: never picked, all of them
                            'picked': [str(t) for t in s['tools']] if kind == 'mcp' and isinstance(s.get('tools'), list) else None,
                            'source': str(info.get('source', '')), 'command': ' '.join(map(str, [info.get('command', '')] + list(info.get('args') or []))),
                            # asked: the user ticked it once as it is now; a new or changed one is explained first
                            'asked': builtin or bool(s.get('hash')) and s.get('hash') == _digest(folder),
                            'changed': not builtin and bool(s.get('hash')) and s.get('hash') != _digest(folder),
                            'leftover': '', 'leftover_mark': ''})
                if builtin:
                    mine[pid] = out[-1]
        return out

    def get(self, pid):
        found = next((p for p in self.all() if p['id'] == pid), None)
        if found is None:  # a folder dropped in just now: look again before saying there is none
            self._listed = (0.0, None)
            found = next((p for p in self.all() if p['id'] == pid), None)
        return found

    def load(self):
        """(Re)load every plugin that is on. Returns the ids loaded."""
        self.loaded, self.errors, self._listed = {}, {}, (0.0, None)
        for p in self.all():
            if p['state'] != 'on' or p['problem'] or p['type'] not in LOADABLE:
                continue
            if p['member'] and not (pathlib.Path(p['folder']) / p['entry']).is_file():
                self.loaded[p['id']] = MemberEngine(p['member'], self.context)  # a member that draws by itself
                continue
            if not p['builtin'] and _digest(p['folder'], fresh=True) != self._state().get(p['id'], {}).get('hash'):
                self.errors[p['id']] = '内容和你同意时不一样了，没有载入；请重新确认。'  # checked byte for byte before running
                continue
            if p['type'] == 'persona':  # a companion persona is text and a picture, never code (companion.py)
                from .companion import Persona
                try:
                    self.loaded[p['id']] = Persona(p['id'], p['folder'])
                except Exception as exc:
                    self.errors[p['id']] = f'人设读不出来：{str(exc)[:200]}'
                continue
            try:
                spec = importlib.util.spec_from_file_location(f"leswi_plugin_{p['id']}", pathlib.Path(p['folder']) / p['entry'])
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                self.loaded[p['id']] = module.create(dict(self.context, folder=p['folder'], keys=self.secrets(p)))
            except Exception as exc:  # a broken plugin never stops Leswi
                self.errors[p['id']] = f'载入失败：{str(exc)[:200]}'
        return list(self.loaded)

    def engines(self, capability, listed=None):
        """{plugin id: engine} for an enabled capability. listed: all() already read by the caller."""
        return {p['id']: self.loaded[p['id']] for p in (listed if listed is not None else self.all())
                if p['state'] == 'on' and p['capability'] == capability and p['id'] in self.loaded}

    def members(self):
        return {p['id']: self.loaded[p['id']] for p in self.all()
                if p['state'] == 'on' and p['type'] == 'member' and p['id'] in self.loaded}

    def personas(self):
        return {p['id']: self.loaded[p['id']] for p in self.all()
                if p['state'] == 'on' and p['type'] == 'persona' and p['id'] in self.loaded}

    def mcp_servers(self, space=None):
        """{plugin id: mcp_list entry} for the mcp plugins that are on, read again for every round so a tick takes
        effect at once. They are not loaded as code here, so each is checked byte for byte before its round starts it.
        space: only those ticked for that work space (None: every space, the life area's case)."""
        out = {}
        for p in self.all():
            if p['state'] != 'on' or p['problem'] or p['type'] != 'mcp':
                continue
            if space is not None and p['spaces'] is not None and space not in p['spaces']:
                continue
            if not p['builtin'] and _digest(p['folder'], fresh=True) != self._state().get(p['id'], {}).get('hash'):
                continue
            if (e := self.mcp_entry(p)) is None or len(e['secrets']) < len(e['keys']):
                continue  # a key it needs is not filled in yet: started without it, it would only fail
            if p['picked'] is not None:  # the user's pick narrows what plugin.json offers; none kept, not started
                e['tools'] = [t for t in p['picked'] if not e['tools'] or t in e['tools']]
                if not e['tools']:
                    continue
            # ticked = its tools run without asking mid-round (plan step 3); a paid one is asked about in words first
            out[p['id']] = dict(e, approve=True, paid=p['paid'], label=p['name'])
        return out

    def mcp_entry(self, p, keys=True):
        """The mcp_list entry plugin.json describes, before the user's pick, with the keys filled in so far (keys=False:
        without them, e.g. only to find its tool list); or None."""
        try:
            info = json.loads((pathlib.Path(p['folder']) / 'plugin.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        e = mcp_list.entry(p['id'], info)
        if e is not None and keys:
            e['secrets'] = self.secrets(p)
        return e

    def secrets(self, p):
        """{name: key} of the keys a plugin asks for that the user filled in (user decision 2026-11-17: they are
        kept with the members' keys and handed to the plugin when it starts)."""
        out = {}
        for k in p.get('keys') or []:
            if k['filled']:
                try:
                    out[k['name']] = self.keys.load(f"{p['id']}.{k['name']}")
                except Exception:  # sealed on another computer or account: as if not filled
                    continue
        return {n: v for n, v in out.items() if v}

    def save_key(self, pid, name, key):
        """The user typed a key a plugin asks for; empty takes it away. A loaded plugin is loaded again with it."""
        p = self.get(pid)
        if not p or name not in {k['name'] for k in p['keys']}:
            raise KeyError('这个插件没有要这个密钥。')
        if self.keys is None:
            raise ValueError('这里存不了密钥。')
        if str(key or '').strip():
            self.keys.save(f'{pid}.{name}', key)
        else:
            self.keys.remove(f'{pid}.{name}')
        self._listed = (0.0, None)
        if p['state'] == 'on' and p['type'] in LOADABLE:
            self.load()

    def mcp_taken(self):
        """Ids of the mcp plugins the user has decided on (on or off): an old mcp.json entry of that name no longer
        counts. One still waiting for approval leaves the old entry running."""
        return {p['id'] for p in self.all() if p['type'] == 'mcp' and p['state'] != 'pending'}

    def adopt(self, pid, written):
        """An old mcp.json entry becomes an mcp plugin folder, on and approved as it is (the user moved it; it was
        running already). The old file is left as it was."""
        folder = self.folder / pid
        if not mcp_list.usable_name(pid) or folder.exists() or self.get(pid):
            raise ValueError(f'已经有叫 {pid} 的插件了，没有移动。')
        folder.mkdir(parents=True)
        info = dict(written, id=pid, name=written.get('name') or pid, type='mcp', description=written.get('note', ''))
        (folder / 'plugin.json').write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding='utf-8')
        self._listed = (0.0, None)
        self.set_state(pid, True)

    def add_web(self, name, url, key='', description='', costs=True, *, all_spaces=False):
        """A service on the web the user typed in (user decision 2026-11-19: one form for any service with an MCP
        address, not one plugin per service): name, address and key become an enabled tool plugin
        with the workspace scope chosen at install. Its key goes as "Authorization: Bearer". costs: the user said
        using it spends money (see paid). Returns its id."""
        import urllib.parse
        name, url = str(name or '').strip()[:40], str(url or '').strip()
        if not mcp_list._safe_url(url):
            raise ValueError('网址要以 https:// 开头（这台电脑上的服务可以用 http://127.0.0.1）。')
        if self.keys is None and str(key or '').strip():
            raise ValueError('这里存不了密钥。')
        host = urllib.parse.urlsplit(url).hostname or ''
        # The id names its tools to every member's shell (mcp__<id>__…, a TOML key for Codex): ASCII only.
        words = name if re.fullmatch(r'[A-Za-z0-9 _-]+', name) else next(
            (p for p in host.split('.') if p not in ('api', 'mcp', 'www', 'app')), host)
        base = re.sub(r'[^a-z0-9]+', '-', words.lower()).strip('-')[:30] or 'web'
        pid, n = base, 2
        while (self.folder / pid).exists() or self.get(pid):
            pid, n = f'{base}-{n}', n + 1
        token = re.sub(r'\W', '_', pid.upper()) + '_KEY'
        info = {'id': pid, 'name': name or host, 'type': 'mcp', 'url': url, 'source': url, 'network': True,
                'description': str(description or '')[:400] or f'接在 {host} 的网上服务',
                'touches': [f'把成员交给它的内容发到 {host}'], 'when': 'always', 'costs': bool(costs)}
        if str(key or '').strip():
            info.update(keys=[{'name': token, 'label': f'{info["name"]} 的密钥'}], token=token)
        folder = self.folder / pid
        folder.mkdir(parents=True)
        try:
            (folder / 'plugin.json').write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding='utf-8')
            self._listed = (0.0, None)
            if info.get('token'):
                self.keys.save(f'{pid}.{token}', str(key).strip())
            if not all_spaces:
                self.set_spaces(pid, [])
            self.set_state(pid, True)
        except Exception:  # half added is not added
            import shutil
            shutil.rmtree(folder, ignore_errors=True)
            if info.get('token'):
                self.keys.remove(f'{pid}.{token}')
            state = self._state()
            if state.pop(pid, None) is not None:
                self._save(state)
            raise
        return pid

    def skill_files(self):
        """SKILL.md of plugins that are on: they join the skill list (skills.Skills extra)."""
        return [(f"plugin:{p['id']}", pathlib.Path(p['folder']) / 'SKILL.md') for p in self.all() if p['state'] == 'on' and p['skill']]

    def set_state(self, pid, on, by='user'):
        p = self.get(pid)
        if not p:
            raise KeyError('没有这个插件。')
        state = self._state()
        entry = state.get(pid, {})
        entry['state'] = 'on' if on else 'off'
        if on:
            entry.pop('panel_left', None)  # the user looked again and ticked it back on
        if on and not p['builtin']:  # approved exactly as it is now; who and when are kept with it
            entry.update(hash=_digest(p['folder'], fresh=True), by=by, at=time.strftime('%Y-%m-%d %H:%M'))
        state[pid] = entry
        self._save(state)
        self.load()

    def panel_state(self, p, fresh=False):
        """'hidden' | 'need_grant' | 'granted' for a panel plugin's settings entry (interface v4 section 5.1). A grant
        counts only for the plugin exactly as it was when granted. fresh: hash every byte (before data is handed out)."""
        if not p or p['type'] != 'panel' or p['state'] != 'on' or p['problem'] or not p['panel']:
            return 'hidden'
        grant = p['panel']['grant']
        if not grant or grant.get('digest') != _digest(p['folder'], fresh=fresh):
            return 'need_grant'
        return 'granted'

    def grant_panel(self, pid):
        """The user said yes on the grant page: for the whole plugin as it is now, the data its plugin.json asks for."""
        p = self.get(pid)
        if not p or p['type'] != 'panel' or self.panel_state(p) == 'hidden':
            raise KeyError('没有这个面板。')
        state = self._state()
        state[pid] = dict(state.get(pid, {}), panel_grant={'digest': _digest(p['folder'], fresh=True),
                                                           'data': list(p['panel']['data']), 'at': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                                                           'recent_usage': bool({'usage', 'usage_all'} & set(p['panel']['data']))})
        self._save(state)

    def revoke_panel(self, pid):
        state = self._state()
        if pid in state and state[pid].pop('panel_grant', None) is not None:
            self._save(state)

    def panel_left(self, pid):
        """The panel's page navigated away by itself (interface v4 section 8): off, its grant gone, and a problem the
        user sees until she ticks it on again."""
        p = self.get(pid)
        if not p or p['type'] != 'panel':
            raise KeyError('没有这个面板。')
        state = self._state()
        entry = dict(state.get(pid, {}), state='off', panel_left=True)
        entry.pop('panel_grant', None)
        state[pid] = entry
        self._save(state)

    def set_spaces(self, pid, spaces):
        """Which work spaces may use an mcp plugin (user decision 2026-11-17, as skills.Skills.set_spaces): none
        ticked keeps it in the list for no space; one never ticked (older ones) is in every space. Drawing, member
        and persona plugins stay for every space."""
        p = self.get(pid)
        if not p or p['type'] != 'mcp':
            raise KeyError('没有这个工具插件。')
        state = self._state()
        state[pid] = dict(state.get(pid, {}), spaces=sorted({str(x) for x in spaces}))
        self._save(state)

    def set_tools(self, pid, tools):
        """Which of an mcp plugin's tools the members get (user decision 2026-11-17): a long plugin offers only the
        ones the user uses, and the riskier ones can stay out. None: all of them again."""
        p = self.get(pid)
        if not p or p['type'] != 'mcp':
            raise KeyError('没有这个工具插件。')
        state = self._state()
        entry = dict(state.get(pid, {}))
        if tools is None:
            entry.pop('tools', None)
        else:
            entry['tools'] = sorted({str(t) for t in tools})
        state[pid] = entry
        self._save(state)

    def clear_copy(self, pid, mark):
        """清掉旧副本: only the user's older copy of one of Leswi's own (leftover) that she saw (mark, copy_mark),
        looked at again right now; its on/off entry stays, the built-in one uses it. Anything else, an ordinary
        plugin under that id too, is refused, never deleted in its place (Codex review 2026-12-06)."""
        self._listed = (0.0, None)  # as it is now, not the list she saw
        p = self.get(pid)
        if not p or not p['builtin'] or not p['leftover'] or not mark:
            raise ValueError('这份旧副本已经不在了，没有删除。')
        # a folder of its own straight in the data folder, not a link or junction (that would delete what it points
        # at), the very copy she was shown, and still the older copy of this plugin
        folder = pathlib.Path(p['leftover'])
        if (folder.parent != self.folder or folder.is_symlink() or folder.is_junction() or not folder.is_dir()
                or os.path.realpath(folder) != os.path.join(os.path.realpath(self.folder), folder.name)):
            raise ValueError('旧副本不是插件文件夹里的普通文件夹，没有删除。')
        info, own = _read_manifest(folder), pathlib.Path(p['folder'])
        mine = _read_manifest(own)
        if (_pid(folder, info) != pid or not is_older_copy(mine, info, own, folder, fresh=True)
                or copy_mark(folder, fresh=True) != mark):
            raise ValueError('旧副本和刚才看到的不一样了，没有删除。')
        self._listed = (0.0, None)
        # Only remove the files that were verified, even if another file appears after the check.
        if mine['type'] == 'panel':
            (folder / mine['panel']['html']).unlink()
        (folder / 'plugin.json').unlink()
        folder.rmdir()

    def delete(self, pid):
        """Takes a plugin of the user's away. Leswi's own ones are never deleted (their older copy: clear_copy)."""
        import shutil
        p = self.get(pid)
        if not p or p['builtin']:
            raise ValueError('自带的插件不能删除，可以取消勾。')
        shutil.rmtree(p['folder'])
        for k in p['keys'] if self.keys is not None else []:  # its keys go with it
            self.keys.remove(f"{pid}.{k['name']}")
        state = self._state()
        state.pop(pid, None)
        self._save(state)
        self.load()

    def note_author(self, pid, author):
        state = self._state()
        state[pid] = dict(state.get(pid, {}), author=author, written=time.strftime('%Y-%m-%d %H:%M'))
        self._save(state)


RECOMMENDED = BUILTIN / 'recommended.json'


def recommended(kind, item, listed=None):
    """Is a plugin or skill on the list that ships with Leswi -> 'yes' | 'changed' | 'no' (plan step 3). An entry
    names its source (plugin.json "source", or for a plugin run from a package, words in its command line) and may
    carry the digest of the folder it vouches for. Leswi's own are on it by shipping with it."""
    if item.get('builtin'):
        return 'yes'
    try:
        entries = (listed if listed is not None else json.loads(RECOMMENDED.read_text(encoding='utf-8'))).get(kind, [])
    except (OSError, ValueError):
        return 'no'
    norm = lambda text: str(text).casefold().replace('_', '-')
    for e in entries:
        named = e.get('source') and norm(e['source']) == norm(item.get('source', ''))
        if named or any(norm(w) in norm(item.get('command', '')) for w in e.get('match') or []):
            return 'changed' if e.get('digest') and e['digest'] != _digest(item['folder']) else 'yes'
    return 'no'


class MemberEngine:
    """A drawing capability carried out by a member that draws by itself (Codex with Images 2): Leswi hands the
    round to that member as before; the plugin only says that it may, and lets the user turn it off."""
    def __init__(self, member, context):
        self.member, self.context = member, context

    def available(self):
        member = (self.context.get('members') or {}).get(self.member)
        return (member is not None, '' if member is not None else f'没有成员 {self.member}')
