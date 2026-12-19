"""A map of the code, made by the software from the code itself (user 2026-11-10: members re-read the whole codebase every
turn because each turn starts a fresh shell; a hand-written map goes stale, so it is generated, never written by hand).

For every Python file: its classes and functions, the line each starts on, and the first line of its docstring.
For the page scripts (.js, dyn.html): named functions and the comment line right above them.
Nothing here calls a model and nothing is stored: the map is read fresh from the files each time, so it is never out of
date. `relevant` keeps only what shares words with the task, so a member is pointed at the right few places instead of
being handed all of them.

    python -m memorynet.codemap                 # one line per file
    python -m memorynet.codemap 在家 醒来 waking  # the places that match, with line numbers
"""
import ast
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent
SKIP_DIRS = {'__pycache__', 'vendor', 'node_modules', 'retired', '第三方动作'}
JS_FUNC = re.compile(
    r'^[ \t]*(?:export\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\('
    r'|^[ \t]*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)',
    re.M)
WORD = re.compile(r'[A-Za-z][a-z]+|[A-Z]+(?![a-z])|\d+')
CJK = re.compile(r'[一-鿿]+')


class Entry:
    __slots__ = ('path', 'line', 'name', 'doc', 'kind')

    def __init__(self, path, line, name, doc, kind):
        self.path, self.line, self.name, self.doc, self.kind = path, line, name, doc, kind

    def text(self):
        return f'{self.line}: {self.name}' + (f' -- {self.doc}' if self.doc else '')


def _first_line(text):
    for line in (text or '').strip().splitlines():
        line = line.strip()
        if line:
            return line[:160]
    return ''


def _python(path, rel):
    source = path.read_text(encoding='utf-8', errors='replace')
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return _first_line(''), []
    found = []

    def visit(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = prefix + child.name
                kind = 'class' if isinstance(child, ast.ClassDef) else 'def'
                found.append(Entry(rel, child.lineno, name, _first_line(ast.get_docstring(child)), kind))
                if isinstance(child, ast.ClassDef):
                    visit(child, name + '.')
    visit(tree, '')
    return _first_line(ast.get_docstring(tree)), found


def _comment_above(lines, index):
    """The comment right above a JS function, if any: // line(s) or the first line of a /** */ block."""
    i = index - 1
    while i >= 0 and not lines[i].strip():
        i -= 1
    if i < 0:
        return ''
    line = lines[i].strip()
    if line.startswith('//'):
        start = i
        while start - 1 >= 0 and lines[start - 1].strip().startswith('//'):
            start -= 1
        return _first_line(lines[start].strip().lstrip('/').strip())
    if line.endswith('*/'):
        start = i
        while start > 0 and '/*' not in lines[start]:
            start -= 1
        body = ' '.join(l.strip().strip('/*').strip() for l in lines[start:i + 1])
        return _first_line(body)
    return ''


def _script(path, rel):
    source = path.read_text(encoding='utf-8', errors='replace')
    lines = source.splitlines()
    found = []
    for m in JS_FUNC.finditer(source):
        line = source.count('\n', 0, m.start()) + 1
        found.append(Entry(rel, line, m.group(1) or m.group(2), _comment_above(lines, line - 1), 'function'))
    head = ''
    for line in lines[:5]:
        s = line.strip()
        if s.startswith('//'):
            head = _first_line(s.lstrip('/').strip())
            break
    return head, found


def scan(root=ROOT):
    """-> {relative path: (one line about the file, [Entry])}, read fresh from the files."""
    root = pathlib.Path(root)
    out = {}
    for path in sorted(root.rglob('*')):
        if not path.is_file() or SKIP_DIRS & set(path.relative_to(root).parts):
            continue
        rel = path.relative_to(root).as_posix()
        if path.suffix == '.py':
            out[rel] = _python(path, rel)
        elif path.suffix == '.js' and not re.search(r'\.test\.js$|\.min\.js$', path.name) or path.name == 'dyn.html':
            out[rel] = _script(path, rel)
    return out


def overview(root=ROOT):
    """One line per file: what it is about (its own first docstring or comment line) and how many places it has."""
    rows = []
    for rel, (head, entries) in scan(root).items():
        rows.append(f'{rel} ({len(entries)}): {head}' if head else f'{rel} ({len(entries)})')
    return '\n'.join(rows)


def _terms(text):
    text = str(text or '')
    terms = {w.lower() for w in WORD.findall(text) if len(w) > 1}
    for run in CJK.findall(text):
        terms.update(run[i:i + 2] for i in range(len(run) - 1))
        if len(run) == 1:
            terms.add(run)
    return terms


def relevant(task, root=ROOT, budget=4000):
    """The places that share the most words with the task, grouped by file, at most `budget` characters.
    A word in the name counts more than a word only in the description; the file's name only adds to a place that
    matches by itself (else every place in a matching file would come back)."""
    wanted = _terms(task)
    if not wanted:
        return ''
    scored = []
    for rel, (_head, entries) in scan(root).items():
        path_terms = _terms(rel)
        for e in entries:
            score = 2 * len(wanted & _terms(e.name.replace('_', ' '))) + len(wanted & _terms(e.doc))
            if score:
                scored.append((score + len(wanted & path_terms), e))
    scored.sort(key=lambda s: (-s[0], s[1].path, s[1].line))
    picked, size = {}, 0
    for _score, e in scored:
        line = '  ' + e.text()
        extra = len(line) + 1 + (0 if e.path in picked else len(e.path) + 1)
        if size + extra > budget:
            continue
        picked.setdefault(e.path, []).append(e)
        size += extra
    blocks = []
    for path, entries in picked.items():
        blocks.append(path + '\n' + '\n'.join('  ' + e.text() for e in sorted(entries, key=lambda e: e.line)))
    return '\n'.join(blocks)


def main(argv):
    print((relevant(' '.join(argv)) or '（没有找到相关的地方）') if argv else overview())


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    main(sys.argv[1:])
