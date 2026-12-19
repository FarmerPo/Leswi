"""Show the Markdown the AIs write (bold, lists, quotes, code) as formatting instead of raw symbols.

parse() is pure (text -> [(piece, tags)]) so it can be tested without a window; show() inserts the
pieces into a Tk Text widget whose tags were set up by setup().
"""
import re

INLINE = re.compile(r'(`[^`\n]+`'                       # `code`
                    r'|\*\*(?=\S)[^\n]+?(?<=\S)\*\*'     # **bold**
                    r'|__(?=\S)[^\n]+?(?<=\S)__'         # __bold__
                    r'|(?<![*\w])\*(?=[^\s*])[^*\n]+?(?<=[^\s*])\*(?![*\w])'  # *italic*
                    r'|~~(?=\S)[^\n]+?(?<=\S)~~'         # ~~strike~~ (shown plain)
                    r'|\[[^\]\n]+\]\([^)\s]+\))')        # [text](link)


def _inline(text, tags):
    out, pos = [], 0
    for m in INLINE.finditer(text):
        if m.start() > pos:
            out.append((text[pos:m.start()], tags))
        tok = m.group(0)
        if tok.startswith('`'):
            out.append((tok[1:-1], tags + ('md_code',)))
        elif tok.startswith(('**', '__')):
            out.extend(_inline(tok[2:-2], tags + ('md_bold',)))
        elif tok.startswith('~~'):
            out.extend(_inline(tok[2:-2], tags))
        elif tok.startswith('['):
            label, link = re.match(r'\[([^\]]+)\]\(([^)]+)\)', tok).groups()
            out.append((label, tags + ('md_link',)))
            out.append((f'（{link}）', tags + ('md_dim',)))
        else:
            out.extend(_inline(tok[1:-1], tags + ('md_italic',)))
        pos = m.end()
    if pos < len(text):
        out.append((text[pos:], tags))
    return out


def parse(text):
    out, in_code, blank = [], False, 0
    for line in text.strip('\n').split('\n'):
        if line.strip().startswith('```'):
            in_code = not in_code
            continue
        if in_code:
            out.append((line + '\n', ('md_codeblock',)))
            continue
        if not line.strip():
            blank += 1
            if blank == 1:  # several empty lines in a row show as one
                out.append(('\n', ()))
            continue
        blank = 0
        if m := re.match(r'\s*#{1,6}\s+(.*)', line):
            out += _inline(m.group(1), ('md_heading',))
        elif re.fullmatch(r'\s*([-*_])(\s*\1){2,}\s*', line):
            out.append(('──────────', ('md_dim',)))
        elif m := re.match(r'\s*>\s?(.*)', line):
            out += _inline(m.group(1), ('md_quote',))
        elif m := re.match(r'(\s*)[-*+]\s+(.*)', line):
            tag = 'md_list2' if len(m.group(1).expandtabs(4)) >= 2 else 'md_list'
            out.append(('• ' if tag == 'md_list' else '◦ ', (tag,)))
            out += _inline(m.group(2), (tag,))
        elif m := re.match(r'(\s*)(\d+)[.)]\s+(.*)', line):
            tag = 'md_list2' if len(m.group(1).expandtabs(4)) >= 2 else 'md_list'
            out.append((m.group(2) + '. ', (tag,)))
            out += _inline(m.group(3), (tag,))
        else:
            out += _inline(line, ())
        out.append(('\n', ()))
    return out


def setup(widget, font):
    family, size = font[0], font[1]
    widget.tag_configure('md_bold', font=(family, size, 'bold'))
    widget.tag_configure('md_italic', font=(family, size, 'italic'))
    widget.tag_configure('md_heading', font=(family, size + 1, 'bold'), spacing1=4)
    widget.tag_configure('md_code', font=('Consolas', size), background='#eeeeee')
    widget.tag_configure('md_codeblock', font=('Consolas', size), background='#f0f0f0', lmargin1=12, lmargin2=12)
    widget.tag_configure('md_quote', foreground='#555555', lmargin1=14, lmargin2=14)
    widget.tag_configure('md_list', lmargin1=8, lmargin2=22)
    widget.tag_configure('md_list2', lmargin1=26, lmargin2=40)
    widget.tag_configure('md_link', foreground='#1d5fbf', underline=True)
    widget.tag_configure('md_dim', foreground='#999999')
    for tag in ('md_code', 'md_link'):  # inline styles win over the line styles
        widget.tag_raise(tag)
    widget.tag_raise('md_bold')
    widget.tag_raise('md_italic')


def show(widget, text):
    for piece, tags in parse(text):
        widget.insert('end', piece, tags)
