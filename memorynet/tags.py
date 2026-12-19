"""Finding the blocks a member writes in an answer, outside backtick code. Depends on nothing else in Leswi; everything
that reads tags out of an answer (notes, build, relay, chapters, ...) uses this."""
import re

# Backtick code (a fenced block, or `inline` on one line). A tag written there is an example being shown, not a block
# (measured 2026-10-29: a member explaining a tag in backticks had the rest of her answer hidden twice).
# Inline code opens with a run of one or two backticks and closes at the next run of exactly as many (``a `b` c``);
# reading pairs of single backticks instead left what sat between ``…`` outside the code (review 2026-10-29).
# A fenced block opens only with ``` at the start of a line, as in Markdown and the window (app.js); an unclosed one
# runs to the end. A lone ``` mid-sentence once opened a "block" that swallowed every real tag after it (measured
# 2026-10-29, 0.1.115); mid-line it is now inline code closed on that line, or plain characters.
_BLOCK = r'^[ \t]{0,3}(`{3,})[^`\n]*(?:\n.*?)?(?:\n[ \t]{0,3}\1`*[ \t]*(?=\n|\Z)|\Z)'
FENCED = re.compile(_BLOCK, re.S | re.M)
_CODE = re.compile(_BLOCK + r'|(?<!`)(`+)(?!`)[^\n]*?(?<!`)\2(?!`)', re.S | re.M)
_OPEN_INLINE = re.compile(r'(?<!`)`+(?!`)[^\n]*\Z')


def _code_spans(text, typing=False):
    spans = [m.span() for m in _CODE.finditer(text)]
    if typing:  # still being written: an inline code span not yet closed runs to the end
        last = spans[-1][1] if spans else 0
        m = _OPEN_INLINE.search(text, last)
        if m:
            spans.append(m.span())
    return spans


class OutsideCode:
    """A hidden-block pattern that only matches outside backtick code; same search / findall / sub / finditer."""

    def __init__(self, pattern, typing=False):
        self.pattern, self.typing = pattern, typing

    def finditer(self, text, pos=0):
        spans = _code_spans(text, self.typing)
        while pos <= len(text):
            m = self.pattern.search(text, pos)
            if not m:
                return
            inside = next((end for start, end in spans if start <= m.start() < end), None)
            if inside is None:
                yield m
                pos = m.end() if m.end() > m.start() else m.end() + 1
            else:
                pos = inside

    def search(self, text, pos=0):
        return next(self.finditer(text, pos), None)

    def findall(self, text):
        groups = self.pattern.groups
        return [m.group(0) if not groups else m.group(1) if groups == 1 else m.groups() for m in self.finditer(text)]

    def sub(self, repl, text):
        out, last = [], 0
        for m in self.finditer(text):
            out += [text[last:m.start()], repl(m) if callable(repl) else m.expand(repl)]
            last = m.end()
        return ''.join(out) + text[last:]


def outside_code(pattern, flags=0):
    return OutsideCode(re.compile(pattern, flags) if isinstance(pattern, str) else pattern)


def request_tag(names, inner=r'(.*?)'):
    """A fetch request (<取附件>{…}</取附件>) the host fulfils. One left unclosed also counts when what follows is a JSON
    object running to the end of the answer (found 2026-11-25: Codex sent <取附件>{…} three times with no closing tag;
    each was shown as her answer and the round ended having read nothing). Prose naming the tag is still not a request."""
    if isinstance(names, str):  # one name: the body is group 1, as findall's callers expect
        name, close = names, names
    else:  # several: only searched or removed, so the name may take a group
        name, close = '(' + '|'.join(names) + ')', r'\1'
    return outside_code(rf'<{name}>\s*(?=\{{|.*?</{close}>){inner}\s*(?:</{close}>|\Z)', re.S)
