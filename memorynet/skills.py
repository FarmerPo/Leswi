"""Skills (user decision 2026-10-27): abilities kept in Leswi, not in one model, so every member can use them
and they survive a change of model, like the memory.

A skill is a folder with SKILL.md (the same shape as Claude's and Codex's skills: a front block with name and
description, then the full instructions). Members see a one-line list every round and read the full text when
they need it (the 取记忆 request, "技能"). Built-in skills ship with Leswi; members may write new ones, which stay
"pending" until the user approves them, and an approved skill that changes goes back to pending.
Leswi never runs a skill's scripts itself: a skill is know-how a member follows with her own tools, or, for a
built-in "runner" (drawing), a request the user answers first.
"""
import hashlib
import json
import pathlib
import re
import time

from .tags import outside_code
from .textindex import purpose_score

BUILTIN = pathlib.Path(__file__).with_name('builtin_skills')
LIFE_FOLDER = 'skills-life'
RUNNERS = {'draw'}  # what Leswi itself can do for a skill; only built-in skills may name one
USE = outside_code(r'<用技能>(.*?)</用技能>', re.S)
NEW = outside_code(r'<新技能>(.*?)</新技能>', re.S)
MAX_TEXT = 8000
FILES_LISTED = 20  # a skill's other files named when it is read; past it only counted
MENU_WORDS = 40  # one description in the per-round menu; the settings page still shows it whole
MENU_CHARS = 1500  # the whole menu; past it the rest are only named, and read by name
NAMES_CHARS = 300  # of that budget, the names of the ones that did not fit
SEARCH_TAG = '<取记忆>{"技能搜索":["用途关键词"]}</取记忆>'
SCRIPTS = {'.py', '.js', '.mjs', '.ts', '.sh', '.ps1', '.bat', '.cmd', '.exe'}  # said on the first tick; never run
_KEY = re.compile(r'(\w[\w-]*)\s*:(?:\s+(.*)|$)')
_BLOCK = re.compile(r'[|>][+-]?\d?[+-]?$')


def parse(text):
    """SKILL.md -> (fields, body). Skills from elsewhere write their front block as YAML (folded "description: >-",
    quotes, lists); it is read here without a YAML library. Nested maps are kept as their indented text."""
    text = text.lstrip('﻿').replace('\r\n', '\n')
    lines = text.split('\n')
    end = next((i for i in range(1, len(lines)) if lines[i].rstrip() == '---'), None) if lines[0].rstrip() == '---' else None
    if end is None:
        return {}, text
    fields, i, front = {}, 0, lines[1:end]
    while i < len(front):
        m = _KEY.match(front[i])
        i += 1
        if not m:
            continue
        block = []
        while i < len(front) and (not front[i].strip() or front[i][:1] in ' \t' or (not m.group(2) and front[i][:1] == '-')):
            block.append(front[i])
            i += 1
        fields[m.group(1)] = _value((m.group(2) or '').strip(), block)
    return fields, '\n'.join(lines[end + 1:])


def _unquote(value):
    if len(value) > 1 and value[0] == value[-1] == '"':
        try:
            return json.loads(value)
        except ValueError:
            return value[1:-1]
    if len(value) > 1 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    return value


def _value(value, block):
    while block and not block[-1].strip():
        block.pop()
    indent = min((len(b) - len(b.lstrip()) for b in block if b.strip()), default=0)
    block = [b[indent:] for b in block]
    if _BLOCK.match(value):  # | keeps the lines, > folds them into one paragraph per blank line
        if value[0] == '|':
            return '\n'.join(block).strip()
        return '\n'.join(' '.join(p.split('\n')) for p in '\n'.join(block).split('\n\n')).strip()
    if not value and block and all(b.startswith('- ') or b == '-' for b in block if b.strip() and b[0] not in ' \t'):
        return [_unquote(b[1:].strip()) for b in block if b.startswith('-')]
    if not value:
        return '\n'.join(block).strip()
    if value.startswith('[') and value.endswith(']'):
        return [_unquote(v.strip()) for v in value[1:-1].split(',') if v.strip()]
    return _unquote(' '.join([value] + [b.strip() for b in block if b.strip()]))  # a plain or quoted value may wrap


def _text(value):
    return '、'.join(map(str, value)) if isinstance(value, list) else str(value)


def menu(items, budget=MENU_CHARS):
    """The per-round lines for some skills -> (["name：description", ...], how many did not fit). One rule for the
    work list and the life list, so neither grows with every skill added. Leswi's own descriptions are kept whole
    (a plugin's skill is cut like a member's)."""
    shown, used = [], 0
    for s in items:
        words = s['description'] if s['builtin'] and not s.get('plugin') else _short(s['description'])
        entry = f"{s['name']}：{words}" if words else s['name']
        if len(entry) > budget:
            entry = entry[:budget - 1] + '…'
        if shown and used + len(entry) > budget:
            break
        shown.append(entry)
        used += len(entry)
    return shown, len(items) - len(shown)


def _plain(value):
    """A one-line front-block value that parse() reads back the same."""
    return json.dumps(value, ensure_ascii=False) if value[:1] in tuple('"\'>|[-&*!%@`{#?:,') else value


def _short(text):
    text = ' '.join(str(text).split())
    return text if len(text) <= MENU_WORDS else text[:MENU_WORDS - 1] + '…'


_DIGESTS = {}  # folder -> (sizes and times of its files, digest): unchanged files are not read again


def _digest(folder, fresh=False):
    """What the user approved, exactly. Measured 2026-10-27: hashing every file every round cost 13 ms with 20 skills
    and 27 ms with 5 plugins, so a folder is hashed again only when a file's size or time changed.
    fresh=True always reads every byte: used right before plugin code is run."""
    folder = pathlib.Path(folder)
    files = sorted(p for p in folder.rglob('*') if p.is_file() and '__pycache__' not in p.parts)
    stamp = tuple((p.relative_to(folder).as_posix(), p.stat().st_size, p.stat().st_mtime_ns) for p in files)
    cached = _DIGESTS.get(folder)
    if cached and cached[0] == stamp and not fresh:
        return cached[1]
    h = hashlib.sha256()
    for p in files:
        h.update(p.relative_to(folder).as_posix().encode() + b'\0' + p.read_bytes())
    _DIGESTS[folder] = (stamp, h.hexdigest())
    return h.hexdigest()


def safe_id(name):
    return re.sub(r'[^\w一-鿿-]+', '-', name.strip()).strip('-')[:40] or 'skill'


class Skills:
    menu = staticmethod(menu)

    def __init__(self, folder, builtin=BUILTIN, extra=None):
        self.folder, self.builtin = pathlib.Path(folder), pathlib.Path(builtin)
        self.state_file = self.folder / 'skills.json'
        self.extra = extra or (lambda: [])  # [(id, SKILL.md)] from plugins that are on (plugins.Plugins.skill_files)
        self._listed = (0.0, None)  # measured: every member reads the list every round; one look serves a few seconds

    LIST_SECONDS = 5  # a change made through Leswi shows at once; a file edited by hand within a few seconds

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
        if listed is not None and time.monotonic() - at < self.LIST_SECONDS:
            return [dict(s) for s in listed]
        listed = self._read_all()
        self._listed = (time.monotonic(), listed)
        return [dict(s) for s in listed]

    def _read_all(self):
        state, out = self._state(), []
        for root, builtin in ((self.builtin, True), (self.folder, False)):
            for skill in sorted(root.glob('*/SKILL.md')) if root.is_dir() else []:
                fields, body = parse(skill.read_text(encoding='utf-8'))
                fields = {k: _text(v) for k, v in fields.items()}
                sid = ('builtin:' if builtin else '') + skill.parent.name
                s = state.get(sid, {})
                same = bool(s.get('hash')) and s.get('hash') == _digest(skill.parent)
                if builtin:
                    status = 'off' if s.get('state') == 'off' else 'on'
                elif s.get('state') == 'off':
                    status = 'off'
                else:  # a member's skill is on only as the user approved it; any change asks again
                    status = 'on' if s.get('state') == 'on' and same else 'pending'
                out.append({'id': sid, 'name': fields.get('name') or skill.parent.name, 'description': fields.get('description', ''),
                            'runner': fields.get('runner', '') if builtin and fields.get('runner') in RUNNERS else '',
                            'confirm': fields.get('confirm', ''), 'builtin': builtin, 'state': status,
                            'author': s.get('author', ''), 'body': body.strip(), 'folder': str(skill.parent),
                            'spaces': _spaces(s), 'source': _text(fields.get('source', '')),
                            # the first tick explains it; ticking again as it is asks nothing (plan step 3)
                            'asked': builtin or same, 'changed': not builtin and bool(s.get('hash')) and not same,
                            'scripts': any(p.is_file() and (p.suffix.lower() in SCRIPTS or 'scripts' in p.relative_to(skill.parent).parts)
                                           for p in skill.parent.rglob('*'))})
        for sid, skill in self.extra():  # comes and goes with its plugin; approved together with the plugin's code
            fields, body = parse(skill.read_text(encoding='utf-8'))
            fields = {k: _text(v) for k, v in fields.items()}
            out.append({'id': sid, 'name': fields.get('name') or sid, 'description': fields.get('description', ''), 'runner': '',
                        'confirm': '', 'builtin': True, 'plugin': True, 'state': 'on', 'author': '', 'body': body.strip(),
                        'folder': str(skill.parent), 'spaces': _spaces(state.get(sid, {})), 'source': '',
                        'asked': True, 'changed': False, 'scripts': False})
        return out

    def enabled(self, space=None):
        """space: only the skills ticked for that space (None: every space, the life library's case)."""
        return [s for s in self.all() if s['state'] == 'on' and (space is None or s['spaces'] is None or space in s['spaces'])]

    def find(self, name, space=None):
        name = str(name).strip()
        return next((s for s in self.enabled(space) if name in (s['name'], s['id'], s['id'].split(':')[-1])), None)

    def search(self, query, space=None):
        ranked = []
        for skill in self.enabled(space):
            score = purpose_score(query, skill['name'] + ' ' + skill['description'])
            if score:
                ranked.append((-score, skill['name'], skill['id'], _short(skill['description'])))
        if not ranked:
            return '没有搜到已启用的相关技能，可换用途关键词。'
        return '相关技能（按编号或名称读正文）：\n' + '\n'.join(
            f'  · {name}（{sid}）：{description}' for _, name, sid, description in sorted(ranked)[:5])

    def seen_from(self, space):
        """The library as one space sees it: its menu, reading and use follow that space's ticks."""
        return SpaceView(self, space)

    def set_spaces(self, sid, spaces):
        """Which spaces may use a skill (user decision 2026-11-17): ticked per space on the settings page; none
        ticked keeps it in the list for no space. A skill never ticked (older ones) is in every space."""
        if not any(s['id'] == sid for s in self.all()):
            raise KeyError('没有这个技能。')
        state = self._state()
        state[sid] = dict(state.get(sid, {}), spaces=sorted({str(x) for x in spaces}))
        self._save(state)

    def prompt_block(self, space=None, *, native=False, english=False):
        """The short list every member gets each round."""
        on = self.enabled(space)
        if not on:
            return ''
        # version 0.2 (user 2026-10-31): in her own voice, as what she has at hand
        # One item of her tools list (GroupChat.prompt), its lines indented under it.
        how = '用 skill_read' if native else '<取记忆>{"技能":["名称"]}</取记忆>'
        how_en = 'skill_read' if native else '<取记忆>{"skills":["name"]}</取记忆>'
        lines = [f'[Skills] Shared practices. Read the full instructions with {how_en}:' if english else
                 '[技能] 大家共用的做法，' + how + ' 看完整做法：']
        shown, rest = menu(on)
        if rest:  # the rest are named, so "按名字取" can be done; room for their names comes out of the same budget
            shown, rest = menu(on, MENU_CHARS - NAMES_CHARS)
        lines += [f'  · {entry}' for entry in shown]
        if rest:
            names = '、'.join(s['name'] for s in on[-rest:])
            names = names if len(names) <= NAMES_CHARS else names[:NAMES_CHARS - 1] + '…'
            lines.append(f'  {rest} more, available by name: {names}' if english else f'  另有 {rest} 个，按名字取：{names}')
            search = ('skill_read(query="purpose")' if native else '<取记忆>{"skill_search":["purpose"]}</取记忆>') if english else (
                'skill_read(query="用途关键词")' if native else SEARCH_TAG)
            lines.append(('  Find skills by purpose: ' if english else '  按用途找技能：') + search)
        if any(s['runner'] for s in on):  # how to ask comes with the skill's full text (read, 2026-11-14)
            lines.append('  Skills that require user approval, such as drawing, include the request format.' if english else
                         '  "画图"这类要用户点头的，看完整做法时附有申请的写法。')
        lines.append('  Propose a reusable skill with <新技能>{"名称":"","说明":"one sentence","内容":"full instructions"}</新技能>. '
                     'It becomes available to everyone after user approval.' if english else
                     '  摸索出值得反复用的做法，可以写 <新技能>{"名称":"","说明":"一句话","内容":"完整做法"}</新技能>，用户同意后大家都能用。')
        return '\n'.join(lines)

    def read(self, name, space=None):
        s = self.find(name, space)
        if not s:
            return f'没有启用的技能叫"{name}"。'
        # Measured with real Claude: told only "ask the user first", she asked in words and never sent the request,
        # so the user got no button. The request itself is the asking.
        ask = ('\n要用就写 <用技能>{"技能":"' + s['name'] + '","请求":"具体要什么","张数":1}</用技能>：'
               '用户点「画吧」才生成。若样图必须先由用户选好才能继续，在申请里加 "需选图":true。'
               '普通素材生成后会交回原任务。') if s['runner'] else ''
        # User decision 2026-11-17: the body is cut at MAX_TEXT, so the folder and a status line come first and a member
        # reads the rest with her own file tools. What changes least comes first (name, folder, files, then counts).
        body, folder = s['body'], pathlib.Path(s['folder'])
        lines = [f"[技能：{s['name']}]", f'技能文件夹：{folder}']
        others = _other_files(folder)
        if others:
            shown = others[:FILES_LISTED]
            more = f'，另有 {len(others) - len(shown)} 个' if len(others) > len(shown) else ''
            lines.append('其他文件：' + '、'.join(shown) + more)
        given = min(len(body), MAX_TEXT)
        state = '已给完' if given == len(body) else '未给完，全文在上面文件夹的 SKILL.md'
        lines.append(f'主文件：{len(body):,} 字｜本次给出：{given:,} 字｜状态：{state}')
        return '\n'.join(lines) + '\n' + body[:MAX_TEXT] + ask

    def page_for(self, name, description, body):
        """Where a member's skill would be written and the exact text -> (SKILL.md path, text). add_from_member writes
        this; a life-area slip retried after reopening compares with it, so both follow one rule."""
        name, description, body = str(name).strip()[:40], str(description).strip()[:200], str(body).strip()[:MAX_TEXT]
        if not name or not body:
            raise ValueError('新技能要有名称和内容。')
        if any(s['builtin'] and s['name'] == name for s in self.all()):
            raise ValueError(f'"{name}"是 Leswi 自带的技能，成员不能改它。')
        name, description = ' '.join(name.split()), ' '.join(description.split())  # one line each in the front block
        # No "runner" from a member: what Leswi itself does is decided in Leswi's code, not by a skill file.
        return self._folder_for(name) / 'SKILL.md', f'---\nname: {_plain(name)}\ndescription: {_plain(description)}\n---\n{body}\n'

    def add_from_member(self, member, name, description, body):
        """A member's new or changed skill: written, and pending until the user approves it."""
        page, text = self.page_for(name, description, body)
        folder = page.parent
        folder.mkdir(parents=True, exist_ok=True)
        if page.exists():  # the same skill written again: the old text is kept beside it, the user sees what changed
            (folder / 'SKILL.md.prev').write_bytes(page.read_bytes())
        page.write_text(text, encoding='utf-8')
        state = self._state()
        state[folder.name] = dict(state.get(folder.name, {}), author=member, written=time.strftime('%Y-%m-%d %H:%M'))
        self._save(state)
        return folder.name

    def _folder_for(self, name):
        """The folder a member's skill is written to. Different names can make the same folder name ("A/B" and
        "A B", or only letter case on Windows); a different skill never takes over one that is there."""
        base = safe_id(name)
        taken = {p.name.casefold(): p for p in self.folder.iterdir() if p.is_dir()} if self.folder.is_dir() else {}
        for n in range(1, 1000):
            sid = base if n == 1 else f'{base[:36]}-{n}'
            there = taken.get(sid.casefold())
            if there is None:
                return self.folder / sid
            page = there / 'SKILL.md'
            try:
                same = page.is_file() and _text(parse(page.read_text(encoding='utf-8'))[0].get('name', '')) == name
            except (OSError, UnicodeDecodeError):
                same = False
            if same:
                return there
        raise ValueError(f'"{name}"这个名字撞车太多次，换个名字吧。')

    def set_state(self, sid, on, by='user'):
        skill = next((s for s in self.all() if s['id'] == sid), None)
        if not skill:
            raise KeyError('没有这个技能。')
        state = self._state()
        entry = state.get(sid, {})
        entry['state'] = 'on' if on else 'off'
        if on and not skill['builtin']:  # approved exactly as it is now; who and when are kept with it
            entry.update(hash=_digest(skill['folder'], fresh=True), by=by, at=time.strftime('%Y-%m-%d %H:%M'))
        state[sid] = entry
        self._save(state)

    def delete(self, sid):
        skill = next((s for s in self.all() if s['id'] == sid), None)
        if not skill or skill['builtin']:
            raise ValueError('自带的技能不能删除，可以取消勾。')
        import shutil
        shutil.rmtree(skill['folder'])
        state = self._state()
        state.pop(sid, None)
        self._save(state)


def _other_files(folder):
    """A skill's files besides SKILL.md (references, examples), as paths inside its folder."""
    try:
        return sorted(p.relative_to(folder).as_posix() for p in folder.rglob('*')
                      if p.is_file() and p.name not in ('SKILL.md', 'SKILL.md.prev') and '__pycache__' not in p.parts)
    except OSError:
        return []


def _spaces(entry):
    spaces = entry.get('spaces')
    return [str(x) for x in spaces] if isinstance(spaces, list) else None


class SpaceView:
    """One library seen from one space. Everything else (the settings list, approving, writing) is the library's own."""

    def __init__(self, library, space):
        self.library, self.space = library, space

    def __getattr__(self, name):
        return getattr(self.library, name)

    def enabled(self):
        return self.library.enabled(self.space)

    def find(self, name):
        return self.library.find(name, self.space)

    def read(self, name):
        return self.library.read(name, self.space)

    def search(self, query):
        return self.library.search(query, self.space)

    def prompt_block(self, *, native=False, english=False):
        return self.library.prompt_block(self.space, native=native, english=english)


def split(reply):
    """Remove the hidden skill blocks from a reply -> (text, uses, new skills, problems)."""
    uses, new, problems = [], [], []
    for pattern, out, need in ((USE, uses, '技能'), (NEW, new, '名称')):
        for raw in pattern.findall(reply):
            try:
                value = json.loads(raw.strip())
                if not isinstance(value, dict) or not str(value.get(need, '')).strip():
                    raise ValueError
                out.append(value)
            except ValueError:
                problems.append('技能段不是有效的 JSON 或缺少' + need + '，已略过。')
    return NEW.sub('', USE.sub('', reply)).strip(), uses, new, problems
