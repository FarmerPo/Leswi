"""Names the user gives the members (user request 2026-10-28: "万一以后要给你们起名字", and typing the full names
is tiring). One name each, shown everywhere and used to tell her who she is, plus a few nicknames for calling her.
Her original name keeps working when calling, and she is told it is still her in older memories.

Kept app-wide in names.json beside members.json: a name belongs to the member, not to one space.
"""
import json
import re

from .tags import outside_code

MAX_NAME = 12
MAX_NICKS = 5


class Names:
    def __init__(self, root):
        self.file = root / 'names.json'

    def all(self):
        try:
            return json.loads(self.file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}

    def get(self, member):
        return self.all().get(member) or {}

    def set(self, member, name, nicks, others):
        """others: {member id: the words that call it now (its default name and its own names)}, for clashes."""
        name = ' '.join(str(name or '').split())[:MAX_NAME]
        nicks = [n for n in dict.fromkeys(' '.join(str(x).split())[:MAX_NAME] for x in nicks or []) if n and n != name][:MAX_NICKS]
        for word in ([name] if name else []) + nicks:
            if len(word) < 2:
                raise ValueError(f'"{word}"太短了：名字和昵称至少两个字，不然一句话里很容易被误认成在叫它。')
            for other, words in others.items():
                if other != member and any(word.lower() == w.lower() for w in words):
                    raise ValueError(f'"{word}"已经是别的成员在用的名字了。')
        names = self.all()
        if name or nicks:
            names[member] = {'name': name, 'nicks': nicks}
        else:
            names.pop(member, None)  # back to the original name
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps(names, ensure_ascii=False, indent=1), encoding='utf-8')
        return names.get(member) or {}

    def words(self, member):
        """The user's name and nicknames for her (what also calls her in a message)."""
        own = self.get(member)
        return [w for w in [own.get('name')] + list(own.get('nicks') or []) if w]


# User decision 2026-10-28: names come from talking, not from a settings page. "干脆我叫你小克吧" -> she takes the name
# herself with a hidden block; the software applies it at once and says so in the chat (the settings stay as a way back).
BLOCK = outside_code(r'<称呼>\s*(.*?)\s*</称呼>', re.S)
NOTE = ('[称呼] 用户真要给我起名字时写 <称呼>{"名字":"小克"}</称呼>；外号写 {"外号":"cc"}，不再这么叫了写 {"不用":"cc"}。'
        '只写我自己的。')  # version 0.2: one line of the tools list, in her own voice


def take(text):
    """-> (text without the blocks, [{'名字'|'外号'|'不用': word}])."""
    found = []
    for raw in BLOCK.findall(text):
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        for item in item if isinstance(item, list) else [item]:
            if isinstance(item, dict):
                found += [{k: str(v).strip()} for k, v in item.items() if k in ('名字', '外号', '不用') and str(v).strip()]
    return BLOCK.sub('', text).strip(), found


def changed(current, item):
    """current {'name', 'nicks'} + one item from take() -> (name, nicks) after it."""
    name, nicks = current.get('name', ''), list(current.get('nicks') or [])
    if '名字' in item:
        name = item['名字']
        nicks = [n for n in nicks if n != name]
    elif '外号' in item:
        nicks.append(item['外号'])
    else:
        word = item['不用']
        nicks = [n for n in nicks if n != word]
        if name == word:
            name = ''
    return name, nicks


def word_pattern(word):
    """A Latin nickname must stand alone ("cc" is not part of "accept"); Chinese ones have no spaces to go by."""
    escaped = re.escape(word)
    return rf'(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])' if re.fullmatch(r'[A-Za-z0-9 ._-]+', word) else escaped
