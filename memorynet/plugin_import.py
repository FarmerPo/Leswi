"""Stage external packages without running them; install only the recognized skills and plugins.

The five public functions are shared by the inbox, uploads and approval cards. Results are JSON
serializable and survive a restart. Private metadata stays beside the staged copy, never in a URL.
"""
import hashlib
import importlib.util
import json
import lzma
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import subprocess
import tarfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
import zlib

from . import persona_sources, personacard, plugins, skills
from .companion import CORE_MAX  # what one persona sends each round; a card may hold more (personacard.py)

MAX_DOWNLOAD = 40 * 1024 * 1024
MAX_BYTES = 160 * 1024 * 1024
MAX_FILES = 2000
INBOX = '插件收件箱'
SAY = {
    'cordis': '这是 DSH 专用的 Node 插件，要在 DSH 里才能跑，Leswi 跑不了。',
    'need_node': '这个插件要用 Node.js 运行，你的电脑上没有装 Node.js；下载后一路点下一步，装完回来再勾。Leswi 不替你装。',
    'need_package': '这个插件要先在电脑上装 {needs}，Leswi 不替你装。',
    'nothing_known': '这里面没有技能说明（SKILL.md），也没有认得的插件说明，看不出是什么。',
    'hooks_only': '这个包里只有自动执行的设置，Leswi 出于安全不装这种。',
    'card_world': '角色卡的世界书需要先核对导入差异。原包已保留，请在创建角色的导入预览里确认。{details}',
    'cards_several': '这个包里有不止一张角色卡，Leswi 一次只装一张，怕装错，原包留在收件箱里没动。把要用的那张单独放进来，别的先挪出去。',
    'cards_unscanned': '这个包里的图片和 JSON 文件太多（超过 {limit} 个），Leswi 没有全部看完，就不能确定里面是不是只有一张角色卡，整包没装，原包留在收件箱里没动。把要用的那张卡单独放进来。',
    'too_big': '文件太大或太多，超过上限，可能不是插件（下载限 40 MB，展开限 160 MB、2000 项）。',
    'path_escape': '这个包想把文件放到它自己的文件夹外面，或带有链接、不能安全保存的文件名，已拒绝。',
    'broken_archive': '这个包打不开，可能没下完，或者内容已经改过了。',
    'cannot_open_archive': '这种压缩包 Leswi 打不开，请换成 zip 再放进来。',
    'repo_missing': '打不开这个地址：仓库不存在，或者是私有的。',
    'offline': '连不上下载地址，过一会儿再试。',
    'not_a_package_url': '这个网址不是认得的下载地址，需要请成员看看。',
}
ARCHIVES = ('.zip', '.7z', '.rar', '.tar.gz', '.tgz')
MANIFESTS = ('plugin.json', '.mcp.json', 'mcp.json', 'marketplace.json', 'package.json')  # read as packages, not cards
CARD_SCAN = 12  # how many pictures / JSON files are read looking for a card before the rest goes unread
_RESERVED = re.compile(r'^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)', re.I)
_INSTALL_LOCK = threading.Lock()


class _Refuse(Exception):
    def __init__(self, reason, details=''):
        self.reason, self.details = reason, details


class _Budget:
    def __init__(self):
        self.count = self.size = 0

    def add(self, size=0):
        self.count += 1
        self.size += size
        if self.count > MAX_FILES or self.size > MAX_BYTES:
            raise _Refuse('too_big')


class _TarStream:
    def __init__(self, stream):
        self.stream = stream
        self.remaining = MAX_BYTES + MAX_FILES * 1024

    def read(self, size):
        data = self.stream.read(min(size, 65536, self.remaining + 1))
        self.remaining -= len(data)
        if self.remaining < 0:
            raise _Refuse('too_big')
        return data


def _archive(path):
    return str(path).lower().endswith(ARCHIVES)


def _parts(name):
    name = str(name).replace('\\', '/')
    if name.startswith('/') or PureWindowsPath(name).drive:
        raise _Refuse('path_escape')
    parts = [p for p in name.split('/') if p and p != '.']
    if any(p == '..' or p.endswith((' ', '.')) or _RESERVED.match(p) or
           any(ord(c) < 32 or c in '<>:"|?*' for c in p) for p in parts):
        raise _Refuse('path_escape')
    return parts


def _folder(root, *parts):
    """Never follow a pre-existing junction in the inbox or destination libraries."""
    root = Path(root).resolve()
    out = root
    for part in parts:
        out = out / part
        if out.is_symlink() or out.is_junction():
            raise _Refuse('path_escape')
    out.mkdir(parents=True, exist_ok=True)
    return out


def _copy(source, dest, budget, skip=False):
    if source.is_symlink() or source.is_junction():
        raise _Refuse('path_escape')
    if source.is_dir():
        budget.add()
        dest.mkdir(parents=True, exist_ok=False)
        for p in sorted(source.iterdir()):
            if skip and p.name in ('hooks', 'commands', 'hooks.json', '.claude-plugin'):
                continue
            _parts(p.name)
            _copy(p, dest / p.name, budget, skip)
    elif source.is_file():
        size = source.stat().st_size
        budget.add(size)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with source.open('rb') as src, dest.open('xb') as dst:
            _stream(src, dst, size)
    else:
        raise _Refuse('path_escape')


def _stream(src, dst, limit):
    count = 0
    while data := src.read(min(65536, limit - count + 1)):
        count += len(data)
        if count > limit:
            raise _Refuse('too_big')
        dst.write(data)
    return count


def _target(dest, name, seen):
    parts = _parts(name)
    if not parts:
        return dest
    key = '/'.join(parts).casefold()
    if key in seen:
        raise _Refuse('path_escape')
    seen.add(key)
    path = dest.joinpath(*parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _unpack(path, dest, budget):
    dest.mkdir()
    seen = set()
    if path.suffix.lower() == '.zip':
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                name = info.orig_filename
                if not info.flag_bits & 0x800:
                    raw = name.encode('cp437')
                    try:
                        name = raw.decode('utf-8')
                    except UnicodeDecodeError:
                        name = raw.decode('gbk')
                mode = info.external_attr >> 16
                if stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise _Refuse('path_escape')
                budget.add(info.file_size)
                target = _target(dest, name, seen)
                if info.is_dir():
                    target.mkdir(exist_ok=True)
                else:
                    with archive.open(info) as src, target.open('xb') as dst:
                        _stream(src, dst, info.file_size)
        return
    executable = shutil.which('tar.exe')
    if not executable:
        raise _Refuse('cannot_open_archive')
    # bsdtar's @archive converts formats to a tar stream. Validate each entry BEFORE writing;
    # do not let an external extractor write links or paths onto the filesystem even briefly.
    process = subprocess.Popen([executable, '-cf', '-', '--format', 'pax', '@' + str(path.resolve())],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    timer = threading.Timer(60, process.kill)
    timer.start()
    try:
        with tarfile.open(fileobj=_TarStream(process.stdout), mode='r|') as archive:
            for info in archive:
                if not (info.isfile() or info.isdir()):
                    raise _Refuse('path_escape')
                budget.add(info.size)
                target = _target(dest, info.name, seen)
                if info.isdir():
                    target.mkdir(exist_ok=True)
                else:
                    with archive.extractfile(info) as src, target.open('xb') as dst:
                        _stream(src, dst, info.size)
        if process.wait(timeout=5):
            raise _Refuse('cannot_open_archive')
    except tarfile.TarError:
        raise _Refuse('cannot_open_archive') from None
    finally:
        timer.cancel()
        if process.poll() is None:
            process.kill()
        process.stdout.close()
        process.wait()


def _expand(folder, budget):
    # One outer archive and one nested archive layer, never recursive archive bombs.
    for depth in range(2):
        pending = [p for p in folder.rglob('*') if p.is_file() and _archive(p)]
        for path in pending:
            dest = path.with_name(path.name + '.unpacked')
            _unpack(path, dest, budget)
            path.unlink()
        if not pending:
            break


def _json(path):
    if path.stat().st_size > 2 * 1024 * 1024:
        raise _Refuse('too_big')
    value = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(value, dict):
        raise _Refuse('broken_archive')
    return value


def _write(path, value):
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.writing')
    with temporary.open('x', encoding='utf-8') as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=1))
    temporary.replace(path)


def _missing(info):
    command = str(info.get('command', ''))
    base = Path(command).name.lower().removesuffix('.exe').removesuffix('.cmd')
    if base in ('node', 'npx', 'npm') and not shutil.which('node'):
        return 'need_node', ['Node.js']
    if command and command != '{python}' and not shutil.which(command):
        return 'need_package', [command]
    args = info.get('args') or []
    if (base.startswith('python') or command == '{python}') and len(args) > 1 and args[0] == '-m':
        module = args[1].split('.')[0]
        # find_spec on a top-level name does not import the package's code.
        if importlib.util.find_spec(module) is None:
            return 'need_package', [args[1]]
    return None, []


def _mcp_info(info):
    if isinstance(info.get('url'), str) and re.match(r'https?://[^\s/]+', info['url']):
        return  # a server on the web (2026-11-17); its key comes from the settings (_asks_keys)
    if (not isinstance(info.get('command'), str) or not info['command'].strip() or
            not isinstance(info.get('args', []), list) or
            any(not isinstance(a, str) for a in info.get('args', [])) or
            not isinstance(info.get('env', {}), dict)):
        raise _Refuse('nothing_known')


def _asks_keys(info):
    """A server written for Claude Code names its keys as ${NAME} (in env, or "Authorization": "Bearer ${NAME}"):
    those become keys the user fills in the settings (mcp_list.key_names), never copied values."""
    info = dict(info)
    names = [k for k in (info.get('keys') or []) if isinstance(k, (str, dict))]
    have = {k if isinstance(k, str) else k.get('name') for k in names}
    def asked(value):
        found = re.fullmatch(r'(?:Bearer\s+)?\$\{([A-Za-z_][A-Za-z0-9_]*)\}', str(value).strip())
        if found and found.group(1) not in have:
            names.append(found.group(1))
            have.add(found.group(1))
        return found.group(1) if found else None
    env = info.get('env') if isinstance(info.get('env'), dict) else {}
    info['env'] = {k: v for k, v in env.items() if asked(v) != k}  # the key itself arrives under that name
    headers = info.pop('headers', None)
    if isinstance(headers, dict) and info.get('url'):
        token = next((asked(v) for k, v in headers.items() if k.lower() == 'authorization'), None)
        if token:
            info['token'] = token
    if names:
        info['keys'] = names
    info.pop('type', None)  # "http" / "stdio" in Claude Code's file; here the plugin type is "mcp"
    return info


def _server_paths(info, folder):
    def expand(value):
        value = str(value).replace('${CLAUDE_PLUGIN_ROOT}', str(folder))
        # A packaged relative script must still point at that package after staging is moved.
        if value and not Path(value).is_absolute() and (folder / value).is_file():
            return str((folder / value).resolve())
        return value
    if 'command' not in info:  # a server on the web: no files of its own to point at
        return info
    return dict(info, command=expand(info['command']), args=[expand(a) for a in info.get('args', [])],
                env={k: str(v).replace('${CLAUDE_PLUGIN_ROOT}', str(folder)) for k, v in info.get('env', {}).items()})


def _check_links(folder):
    pending = [folder]
    while pending:
        path = pending.pop()
        if path.is_symlink() or path.is_junction():
            raise _Refuse('path_escape')
        if path.is_dir():
            pending.extend(path.iterdir())


def _card(payload, stage):
    """(a dropped character card written out as a persona plugin folder or None, whether the whole package was read).

    A card (personacard.py) is read only after nothing else in the package was recognized, so a plugin that happens
    to carry a picture is never mistaken for a card. The folder is a plain plugin folder: plugin.json, persona.md
    and her picture or world book. One card at a time: a package holding several is refused and left in the inbox rather than
    read half-way (2026-11-22 review).

    Reading stops at CARD_SCAN files for speed, and the second half of the answer then says so: "only one card
    among those 12" is not "the package holds one card". Installing on that guess would delete the whole original,
    an unread second card with it, so the caller refuses the package instead.
    """
    found, tried = [], 0
    for path in sorted(payload.rglob('*')):
        if not path.is_file() or path.is_symlink() or path.suffix.lower() not in ('.png', '.json'):
            continue
        if path.name.lower() in MANIFESTS:
            continue  # a package's own manifest says what a package is, never who she is
        if tried == CARD_SCAN:
            return None, False
        tried += 1
        try:
            card = personacard.read(path)
        except (OSError, ValueError):
            continue  # a broken picture or JSON is not a card; the package still gets its usual answer
        if not card:
            continue
        found.append(card)
        if len(found) > 1:
            raise _Refuse('cards_several')
    if not found:
        return None, True
    card = found[0]
    if notices := card.get('world_warnings'):
        raise _Refuse('card_world', '；'.join(notices))
    info = {'id': 'persona', 'name': card['name'], 'type': 'persona', 'model': '',
            'description': '从一张角色卡转来' + (f"（原卡作者：{card['author']}）" if card.get('author') else '')}
    folder = stage / 'card'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'persona.md').write_text(card['text'] + '\n', encoding='utf-8')
    persona_sources.write_sidecar(folder, card.get('world_book'))
    if card['picture']:
        (folder / 'avatar.png').write_bytes(card['picture'])
    _write(folder / 'plugin.json', info)
    return {'folder': folder, 'info': info, 'card': {'chars': len(card['text']), 'limit': CORE_MAX}}, True


def _recognized(stage):
    payload, items, covered = stage / 'payload', [], []
    budget = _Budget()
    skipped = any(p.name in ('hooks', 'commands', 'hooks.json') for p in payload.rglob('*'))

    def allowed(path):
        return not any(p in ('hooks', 'commands') for p in path.relative_to(payload).parts)

    def add(kind, source, name, info):
        target = stage / 'items' / str(len(items))
        _copy(source, target, budget, skip=True)
        touches = info.get('touches', [])
        needs = info.get('needs', [])
        items.append({'kind': kind, 'name': str(name), 'renamed_from': None,
                      'touches': touches if isinstance(touches, list) else [],
                      'network': info.get('network') if type(info.get('network')) is bool else None,
                      'needs': needs if isinstance(needs, list) else []})
        return target

    for manifest in sorted(payload.rglob('plugin.json')):
        if not allowed(manifest) or manifest.parent.name == '.claude-plugin' or any(manifest.is_relative_to(p) for p in covered):
            continue
        info = _json(manifest)
        if info.get('type') not in plugins.TYPES:
            continue
        if info['type'] == 'mcp':
            _mcp_info(info)
        if 'entry' in info:
            _parts(info['entry'])
        skipped = skipped or bool(info.get('hooks') or info.get('commands'))
        info.pop('hooks', None)
        info.pop('commands', None)
        name = info.get('name') or info.get('id') or manifest.parent.name
        target = add('mcp' if info['type'] == 'mcp' else 'plugin', manifest.parent, name, info)
        _write(target / 'plugin.json', info)
        covered.append(manifest.parent)
    for page in sorted(payload.rglob('SKILL.md')):
        if not allowed(page) or any(page.is_relative_to(p) for p in covered):
            continue
        info, _ = skills.parse(page.read_text(encoding='utf-8-sig'))
        name = skills._text(info.get('name') or page.parent.name)
        add('skill', page.parent, name, info)
    manifests = list(payload.rglob('.mcp.json'))
    definitions = set()
    manifests += [p for p in payload.rglob('plugin.json') if p.parent.name == '.claude-plugin']
    for manifest in sorted(manifests):
        if not allowed(manifest) or any(manifest.is_relative_to(p) for p in covered):
            continue
        value = _json(manifest)
        skipped = skipped or bool(value.get('hooks') or value.get('commands'))
        servers = value.get('mcpServers', {})
        if isinstance(servers, str):
            server_file = manifest.parent.parent.joinpath(*_parts(servers))
            servers = _json(server_file).get('mcpServers', {})
        if not isinstance(servers, dict):
            raise _Refuse('broken_archive')
        for name, info in servers.items():
            if not isinstance(info, dict):
                raise _Refuse('nothing_known')
            _mcp_info(info)
            info = {k: v for k, v in info.items() if k not in ('hooks', 'commands')}
            # Keep relative scripts and data beside each MCP server, excluding automatic hooks/commands.
            source = manifest.parent.parent if manifest.parent.name == '.claude-plugin' else manifest.parent
            definition = (str(source), name, json.dumps(info, sort_keys=True))
            if definition in definitions:
                continue
            definitions.add(definition)
            target = add('mcp', source, name, info)
            _write(target / 'plugin.json', dict(_asks_keys(info), type='mcp', id=str(name), name=str(name), approve=False))
    if not items:
        made, whole = (None, True) if skipped else _card(payload, stage)
        if made:  # a character card someone made for another program (user decision 2026-11-22)
            add('plugin', made['folder'], made['info']['name'], made['info'])
            _write(stage / 'items' / str(len(items) - 1) / 'plugin.json', made['info'])
            items[-1]['card'] = made['card']
    if not items:
        if skipped:
            raise _Refuse('hooks_only')
        if any(p.name in ('cordis.patch.yml', 'cordis.yml') for p in payload.rglob('*')):
            raise _Refuse('cordis')
        packages = list(payload.rglob('package.json'))
        if any('cordis' in str(_json(p).get('dependencies', {})).lower() for p in packages):
            raise _Refuse('cordis')
        if not whole:  # part of the package was never looked at: say so rather than "nothing known"
            raise _Refuse('cards_unscanned')
        raise _Refuse('nothing_known')
    return items, skipped


def _names(root, stage, items, skill_folder='skills'):
    taken = {}
    for kind, book_type, dirname in (('skill', skills.Skills, skill_folder), ('plugin', plugins.Plugins, 'plugins')):
        folder = _folder(root, dirname)
        book = book_type(folder)
        entries = book.all()
        taken[kind] = {p.name.casefold() for p in folder.iterdir()}
        taken[kind].update(str(p['name']).casefold() for p in entries)
        taken[kind].update(str(p['id']).casefold() for p in entries)
    for i, item in enumerate(items):
        group = 'skill' if item['kind'] == 'skill' else 'plugin'
        folder = stage / 'items' / str(i)
        info = skills.parse((folder / 'SKILL.md').read_text(encoding='utf-8-sig'))[0] if group == 'skill' else _json(folder / 'plugin.json')
        name = item.setdefault('_name', str(info.get('name') or item['name']))
        original_id = item.setdefault('_id', str(info.get('id') or name))
        base = skills.safe_id(name) if group == 'skill' else re.sub(r'[^\w-]', '', original_id)[:40] or 'plugin'
        if item['kind'] == 'mcp':
            base = base.replace('_', '-').strip('-') or 'plugin'
        if _RESERVED.match(base):
            base = 'item-' + base
        n, new_name, sid = 1, name, base
        while sid.casefold() in taken[group] or new_name.casefold() in taken[group]:
            n += 1
            sid, new_name = f'{base[:34]}-{n}', f'{name}（{n}）'
        taken[group].update((sid.casefold(), new_name.casefold()))
        was_renamed = item['renamed_from'] is not None
        item.update(id=sid, name=new_name, renamed_from=name if n > 1 else None)
        if group == 'skill' and (n > 1 or was_renamed) and info.get('name') != new_name:
            text = (folder / 'SKILL.md').read_text(encoding='utf-8-sig')
            fields, body = skills.parse(text)
            fields['name'] = new_name
            front = '\n'.join(f'{k}: {json.dumps(v, ensure_ascii=False)}' for k, v in fields.items())
            (folder / 'SKILL.md').write_text(f'---\n{front}\n---\n{body}', encoding='utf-8')
        elif group == 'plugin':
            info.update(id=sid, name=new_name)
            _write(folder / 'plugin.json', info)


def _dependencies(stage, items):
    reason = None
    for i, item in enumerate(items):
        if item['kind'] != 'mcp':
            continue
        folder = stage / 'items' / str(i)
        info = _server_paths(_json(folder / 'plugin.json'), folder)
        problem, missing = _missing(info)
        item['needs'] = missing
        reason = reason or problem
    return reason


def _say(result):
    reason = result['reason']
    if reason:
        needs = '、'.join(str(n) for item in result['items'] for n in item['needs'])
        result['say'] = SAY[reason].format(needs=needs, limit=CARD_SCAN, details=result.get('details', ''))
    else:
        result['say'] = '已识别：' + '、'.join(i['name'] for i in result['items']) + '。'
        renamed = [f'和已有的同名，已改名为 {i["name"]}。' for i in result['items'] if i['renamed_from']]
        result['say'] += ''.join(renamed)
        card = next((i['card'] for i in result['items'] if i.get('card')), None)
        if card:  # what she holds and what reaches her each round, said before the user ticks it (2026-11-22)
            result['say'] += (f'这是一张角色卡，{card["chars"]} 字，卡里的内容原样都存进了人设，没有删；'
                              f'每轮带给她的只有前面的 {card["limit"]} 字，想删减可以在这里改。'
                              '装好后在插件列表里选一个成员，把模型借给她。')
    if result.get('_skipped'):
        result['say'] += '这个包里有一段会自动执行的设置，没有装。'
    if result.get('_installed'):
        result['say'] = '已装到列表里。' + result['say']
    return result


def _new(root):
    stage = _folder(root, INBOX, '.staged', uuid.uuid4().hex)
    return stage, {'staged': str(stage), 'items': [], 'reason': None, 'say': ''}


def _save(stage, result):
    _say(result)
    if (stage / 'items').exists():
        result['_hash'] = skills._digest(stage / 'items', fresh=True)
    _write(stage / 'result.json', result)
    return result


def _stamp(path):
    if path.is_symlink() or path.is_junction():
        raise _Refuse('path_escape')
    budget = _Budget()
    digest = hashlib.sha256()
    def visit(p):
        if p.is_symlink() or p.is_junction():
            raise _Refuse('path_escape')
        budget.add(p.stat().st_size if p.is_file() else 0)
        digest.update(str(p.relative_to(path.parent)).encode('utf-8') + b'\0')
        digest.update(str(p.stat().st_size if p.is_file() else -1).encode() + b'\0')
        if p.is_dir():
            for child in sorted(p.iterdir()):
                visit(child)
        else:
            with p.open('rb') as stream:
                while data := stream.read(65536):
                    digest.update(data)
    visit(path)
    return digest.hexdigest()


def _identity(path):
    value = path.lstat()
    return [value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns]


def _finish(root, stage, result, budget):
    _expand(stage / 'payload', budget)
    items, skipped = _recognized(stage)
    result.update(items=items, _skipped=skipped)
    _names(root, stage, items)
    result['reason'] = _dependencies(stage, items)


def take(root, path) -> dict:
    """Copy one local input into staging. Originals outside the inbox are never moved or removed."""
    stage, result = _new(root)
    try:
        source = Path(path).absolute()
        if stage.is_relative_to(source) or source.is_relative_to(stage.parent):
            raise _Refuse('path_escape')
        result['_source'] = str(source)
        result['_identity'] = _identity(source)
        if source.is_file() and source.stat().st_size > MAX_DOWNLOAD:
            raise _Refuse('too_big')
        result['_stamp'] = _stamp(source)
        payload = stage / 'payload'
        payload.mkdir()
        _parts(source.name)
        if source.is_dir():
            _copy(source, payload / source.name, budget := _Budget())
        else:
            if source.stat().st_size > MAX_DOWNLOAD:
                raise _Refuse('too_big')
            _parts(source.name)
            _copy(source, payload / source.name, budget := _Budget())
        _finish(root, stage, result, budget)
    except _Refuse as exc:
        result['reason'] = exc.reason
        if exc.details:
            result['details'] = exc.details
    except (OSError, ValueError, TypeError, RuntimeError, EOFError, lzma.LZMAError, zlib.error,
            tarfile.TarError, zipfile.BadZipFile, subprocess.SubprocessError):
        result['reason'] = 'broken_archive'
    return _save(stage, result)


def _staged(root, result):
    base = _folder(root, INBOX, '.staged')
    stage = Path(result.get('staged', ''))
    if stage.parent != base or not re.fullmatch(r'[a-f0-9]{32}', stage.name) or stage.is_symlink() or stage.is_junction():
        raise _Refuse('path_escape')
    _check_links(stage)
    saved = _json(stage / 'result.json')
    if saved.get('staged') != str(stage):
        raise _Refuse('path_escape')
    return stage, saved


def scan(root) -> list[dict]:
    """Inspect each inbox item once; reuse its staged card until that source changes."""
    inbox, existing = _folder(root, INBOX), {}
    _folder(root, INBOX, '.staged')
    for path in (inbox / '.staged').glob('*/result.json'):
        try:
            _check_links(path.parent)
            result = _json(path)
            existing[result.get('_source')] = result
        except (OSError, ValueError, _Refuse):
            continue
    out = []
    for path in sorted(inbox.iterdir()):
        if path.name == '.staged':
            continue
        result = existing.get(str(path))
        try:
            unchanged = result and result.get('_identity') == _identity(path) and (
                not result.get('_stamp') or result['_stamp'] == _stamp(path))
        except (OSError, _Refuse):
            unchanged = False
        if unchanged:
            result = recheck(root, result)
        out.append(result if unchanged else take(root, path))
    return out


def recheck(root, result) -> dict:
    """One that waited for Node.js or a package: look again, so installing it and coming back is enough."""
    if result.get('reason') not in ('need_node', 'need_package'):
        return result
    try:
        stage, result = _staged(root, result)
        if skills._digest(stage / 'items', fresh=True) != result.get('_hash'):
            raise _Refuse('broken_archive')
        result['reason'] = _dependencies(stage, result['items'])
        return _save(stage, result)
    except _Refuse as exc:
        return _say(dict(result, reason=exc.reason))


def _remove_source(root, result, explicit=False):
    source = Path(result.get('_source', ''))
    inbox = Path(root).resolve() / INBOX
    if source.parent != inbox or source.name == '.staged':
        return
    # A file replaced while its card was open belongs to the next import, not this one.
    if not source.exists() and not source.is_symlink():
        return
    if result.get('_identity') != _identity(source):
        return
    if explicit and not result.get('_stamp'):
        unchanged = True
    elif source.is_symlink() or source.is_junction():
        return
    else:
        unchanged = source.exists() and result.get('_stamp') == _stamp(source)
    if unchanged:
        if source.is_symlink():
            source.unlink()
        elif source.is_junction():
            source.rmdir()
        elif source.is_dir():
            shutil.rmtree(source)
        else:
            source.unlink()


def install(root, result, tick=False, *, all_spaces=False, life=False) -> dict:
    """Install staged bytes; tick is reserved for an approval card the user actually clicked.

    The install can use the unrestricted workspace scope. An install without that choice starts with spaces=[].
    Never load plugin code here, even for tick=True; the normal round loads approved plugins.
    """
    with _INSTALL_LOCK:
        return _install(root, result, tick, all_spaces, life)


def _install(root, result, tick, all_spaces, life):
    created, states = [], []
    skill_folder = skills.LIFE_FOLDER if life else 'skills'
    try:
        stage, saved = _staged(root, result)
        if saved.get('_installed'):
            _remove_source(root, saved)
            return saved
        if saved['reason'] not in (None, 'need_node', 'need_package'):
            return saved
        if skills._digest(stage / 'items', fresh=True) != saved.get('_hash'):
            raise _Refuse('broken_archive')
        saved['reason'] = _dependencies(stage, saved['items'])
        if saved['reason']:
            return _save(stage, saved)
        _names(root, stage, saved['items'], skill_folder)
        _save(stage, saved)
        for i, item in enumerate(saved['items']):
            target = _folder(root, skill_folder if item['kind'] == 'skill' else 'plugins') / item['id']
            # mkdir is exclusive: a concurrently installed package must never be overwritten.
            target.mkdir()
            created.append(target)
            shutil.copytree(stage / 'items' / str(i), target, dirs_exist_ok=True)
            if item['kind'] == 'plugin' and _json(target / 'plugin.json').get('type') == 'persona':
                (target / 'persona-instance').write_text(uuid.uuid4().hex, encoding='ascii')
            item['folder'] = str(target)
            book = skills.Skills(target.parent) if item['kind'] == 'skill' else plugins.Plugins(target.parent)
            previous = book.state_file.read_bytes() if book.state_file.exists() else None
            state = book._state()
            entry = {'state': 'on' if tick else 'off'}
            if tick:
                entry['hash'] = (skills if item['kind'] == 'skill' else plugins)._digest(target, fresh=True)
            if not all_spaces and (item['kind'] == 'mcp' or item['kind'] == 'skill' and not life):
                entry['spaces'] = []
            if item['kind'] == 'mcp':
                info = _server_paths(_json(target / 'plugin.json'), target)
                info['approve'] = bool(tick)
                _write(target / 'plugin.json', info)
                if tick:
                    entry['hash'] = skills._digest(target, fresh=True)
            state[item['id']] = entry
            book._save(state)
            states.append((book.state_file, previous, book.state_file.read_bytes()))
        saved['_installed'] = True
        saved['all_spaces'] = all_spaces
        saved['reason'] = None
        saved = _save(stage, saved)
        # Commit before removing the inbox original. A failed cleanup must not duplicate an install.
        created.clear()
        states.clear()
        try:
            _remove_source(root, saved)
            for name in ('payload', 'items'):
                shutil.rmtree(stage / name)
        except (OSError, _Refuse):
            saved['say'] += '原文件或暂存副本还没移走，可以稍后再试。'
        return saved
    except _Refuse as exc:
        return _say(dict(result, reason=exc.reason))
    except (OSError, ValueError, TypeError):
        return _say(dict(result, reason='broken_archive'))
    finally:
        for path, previous, written in reversed(states):
            if path.exists() and path.read_bytes() == written:
                if previous is None:
                    path.unlink()
                else:
                    path.write_bytes(previous)
        for target in reversed(created):
            shutil.rmtree(target)


def discard(root, result) -> None:
    """Remove this staged copy and its unchanged inbox original; never an external original."""
    stage, saved = _staged(root, result)
    _remove_source(root, saved, explicit=True)
    shutil.rmtree(stage)


def _url(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ('https', 'http') or not parsed.hostname or parsed.username or parsed.password:
        raise _Refuse('not_a_package_url')
    return parsed


def _request(url):
    _url(url)
    request = urllib.request.Request(url, headers={'User-Agent': 'Leswi', 'Accept': 'application/vnd.github+json'})
    try:
        response = urllib.request.urlopen(request, timeout=20)
        try:
            _url(response.url)
        except _Refuse:
            response.close()
            raise
        return response
    except urllib.error.HTTPError as exc:
        reason = 'repo_missing' if exc.code in (401, 403, 404) else 'offline'
        exc.close()
        raise _Refuse(reason) from None
    except (OSError, ValueError):
        raise _Refuse('offline') from None


def _api(url):
    with _request(url) as response:
        data = response.read(2 * 1024 * 1024 + 1)
        if len(data) > 2 * 1024 * 1024:
            raise _Refuse('too_big')
        value = json.loads(data)
        if not isinstance(value, dict):
            raise _Refuse('broken_archive')
        return value


def _download(url, target, remaining):
    with _request(url) as response:
        if target.suffix == '.unknown':
            filename = response.headers.get_filename() or urllib.parse.urlsplit(response.url).path
            suffix = next((s for s in ARCHIVES if filename.lower().endswith(s)), None)
            suffix = suffix or {'application/zip': '.zip', 'application/x-zip-compressed': '.zip',
                                'application/x-7z-compressed': '.7z', 'application/vnd.rar': '.rar',
                                'application/x-rar-compressed': '.rar', 'application/gzip': '.tar.gz',
                                'application/x-gzip': '.tar.gz'}.get(response.headers.get_content_type())
            if not suffix:
                raise _Refuse('not_a_package_url')
            target = target.with_suffix(suffix)
        length = int(response.headers.get('Content-Length') or 0)
        if length > remaining:
            raise _Refuse('too_big')
        with target.open('xb') as stream:
            return _stream(response, stream, remaining)


def fetch(root, url) -> dict:
    """Download a public repository, subtree, latest/tagged release's archives, or direct archive URL."""
    stage, result = _new(root)
    try:
        parsed = _url(url)
        # shown on the grey row and in the install helper's brief; _url refuses login parts, query and fragment dropped
        result['_url'] = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, '', ''))
        payload = stage / 'payload'
        payload.mkdir()
        urls, subtree = [], None
        if parsed.hostname == 'github.com':
            parts = [urllib.parse.unquote(p) for p in parsed.path.strip('/').split('/') if p]
            if len(parts) < 2:
                raise _Refuse('not_a_package_url')
            owner, repo = parts[:2]
            repo = repo.removesuffix('.git')
            api = 'https://api.github.com/repos/' + urllib.parse.quote(owner, safe='') + '/' + urllib.parse.quote(repo, safe='')
            if len(parts) == 2 or (len(parts) > 2 and parts[2] == 'tree'):
                meta = _api(api)
                if int(meta.get('size', 0)) * 1024 > MAX_DOWNLOAD:
                    raise _Refuse('too_big')
                ref = meta['default_branch']
                if len(parts) > 2:
                    if len(parts) < 4:
                        raise _Refuse('not_a_package_url')
                    # Resolve slash-containing branches by the longest existing ref.
                    for end in range(len(parts), 3, -1):
                        candidate = '/'.join(parts[3:end])
                        try:
                            commit = _api(api + '/commits/' + urllib.parse.quote(candidate, safe=''))
                        except _Refuse as exc:
                            if exc.reason != 'repo_missing':
                                raise
                            continue
                        ref, subtree = commit['sha'], parts[end:]
                        break
                    else:
                        raise _Refuse('repo_missing')
                urls = [api + '/zipball/' + urllib.parse.quote(ref, safe='')]
            elif parts[2] == 'releases' and (len(parts) == 3 or parts[3:] == ['latest'] or
                                           (len(parts) >= 5 and parts[3] == 'tag')):
                release_path = 'tags/' + urllib.parse.quote('/'.join(parts[4:]), safe='') if len(parts) >= 5 else 'latest'
                release = _api(api + '/releases/' + release_path)
                urls = [a['browser_download_url'] for a in release.get('assets', []) if _archive(a.get('name', ''))]
                if sum(int(a.get('size', 0)) for a in release.get('assets', []) if _archive(a.get('name', ''))) > MAX_DOWNLOAD:
                    raise _Refuse('too_big')
                if not urls:
                    raise _Refuse('nothing_known')
            elif _archive(parsed.path):
                urls = [url]
            else:
                raise _Refuse('not_a_package_url')
        elif _archive(parsed.path) or (parsed.hostname == 'codeload.github.com' and
                                      any('/' + kind + '/' in parsed.path for kind in ('zip', 'tar.gz'))):
            urls = [url]
        else:
            urls = [url]
        remaining = MAX_DOWNLOAD
        if len(urls) > MAX_FILES:
            raise _Refuse('too_big')
        for n, address in enumerate(urls):
            path = urllib.parse.urlsplit(address).path.lower()
            suffix = next((s for s in ARCHIVES if path.endswith(s)), None)
            if suffix is None:
                host = urllib.parse.urlsplit(address).hostname
                suffix = '.tar.gz' if '/tar.gz/' in path else '.zip' if host in ('api.github.com', 'codeload.github.com') else '.unknown'
            remaining -= _download(address, payload / f'package-{n}{suffix}', remaining)
        budget = _Budget()
        _expand(payload, budget)
        if subtree:
            _parts('/'.join(subtree))
            unpacked = next(payload.iterdir())
            entries = list(unpacked.iterdir())
            if len(entries) != 1 or not entries[0].is_dir():
                raise _Refuse('broken_archive')
            selected = entries[0].joinpath(*subtree)
            if not selected.is_dir():
                raise _Refuse('repo_missing')
            shutil.copytree(selected, stage / 'selected')
            shutil.rmtree(payload)
            (stage / 'selected').rename(payload)
        items, skipped = _recognized(stage)
        result.update(items=items, _skipped=skipped)
        _names(root, stage, items)
        result['reason'] = _dependencies(stage, items)
    except _Refuse as exc:
        result['reason'] = exc.reason
        if exc.details:
            result['details'] = exc.details
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, EOFError, lzma.LZMAError, zlib.error,
            zipfile.BadZipFile, subprocess.SubprocessError):
        result['reason'] = 'broken_archive'
    return _save(stage, result)
