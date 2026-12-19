"""Tokens for the entry index.

SQLite's default tokenizer treats a whole run of Chinese characters as one word, so
"存档系统" would never match "存档". We pre-split Chinese into overlapping character pairs
and keep latin words whole; the index and the query use the same split.
"""
import re
import unicodedata

_CJK = '㐀-䶿一-鿿豈-﫿'
_PIECES = re.compile(f'[{_CJK}]+|[A-Za-z0-9_]+')
_COUNTS = re.compile(r'(?<![A-Za-z0-9_])([0-9]{1,2})\s*(?=[个件项条处])|([零一二两三四五六七八九十]{1,3})\s*(?=[个件项条处])')


def count_variants(text):
    """Query aliases only: old indexes and stored wording stay intact."""
    digits = '零一二三四五六七八九'

    def alias(match):
        if match[1]:
            n = int(match[1])
            return (digits[n] if n < 10 else (digits[n // 10] if n >= 20 else '') + '十' +
                    (digits[n % 10] if n % 10 else ''))
        word = match[2].replace('两', '二')
        if '十' in word:
            a, b = word.split('十', 1)
            if len(a) > 1 or len(b) > 1 or (a and a not in digits) or (b and b not in digits):
                return match[0]
            return str((digits.index(a) if a else 1) * 10 + (digits.index(b) if b else 0)) + ' '
        return str(digits.index(word)) + ' ' if len(word) == 1 else match[0]

    changed = _COUNTS.sub(alias, text)
    return [text, changed] if changed != text else [text]


def tokens(text: str) -> list[str]:
    out = []
    for piece in _PIECES.findall(text or ''):
        if piece[0].isascii():
            out.append(piece.lower())
        elif len(piece) == 1:
            out.append(piece)
        else:
            out.extend(piece[i:i + 2] for i in range(len(piece) - 1))
    return out


def index_text(text: str) -> str:
    return ' '.join(tokens(text))


def purpose_score(query: str, text: str) -> int:
    """Rank catalog metadata by phrase first, then English words and nearby Chinese characters."""
    query, text = query.casefold(), text.casefold()
    terms = set(tokens(query))
    return (len(terms) + 1 if query and query in text else 0) + len(terms.intersection(tokens(text)))


def match_query(text: str, limit: int = 32) -> str:
    """FTS5 OR-query over the distinct tokens; empty string when nothing is searchable."""
    seen = list(dict.fromkeys(tokens(text)))[:limit]
    return ' OR '.join('"' + t.replace('"', '""') + '"' for t in seen)


_IDENTIFIER = re.compile(r'[A-Za-z0-9_]+(?:[./\\-][A-Za-z0-9_]+)+|#[0-9]+')


def identifier(query):
    return bool(_IDENTIFIER.search(query) or re.fullmatch(r'[0-9]+', query.strip()))


def literal_pattern(query):
    terms = list(dict.fromkeys((query.strip(), *_IDENTIFIER.findall(query))))
    pattern = '|'.join(re.escape(term) for term in terms)
    return re.compile(r'(?<![a-z0-9_.-])(?:' + pattern + r')(?![a-z0-9_]|[./\\-][a-z0-9_])', re.I | re.ASCII)


def rank_hits(words, meanings, exact=()):
    """Map hits to their priority, in result order."""
    ranked = {}
    all_words = (node for node, full in words.items() if full)
    for priority, group in enumerate((exact, all_words, meanings, words)):
        for node in group:
            ranked.setdefault(node, priority)
    return ranked


def compact_summary(text, width):
    text = ' '.join(text.split())
    for i, ch in enumerate(text):
        width -= 2 if unicodedata.east_asian_width(ch) in 'WF' else 1
        if width < 0:
            head = re.sub(r'[a-zA-Z0-9_./\\-]+$', '', text[:i]) if re.match(r'[a-zA-Z0-9_./\\-]', ch) else text[:i]
            return head.rstrip() + '…'
    return text


def keyword_hits(db, index, queries, limit, *, scope='', args=()):
    """Map each lexical candidate to whether it matched every query token."""
    words = {}
    for query in queries:
        expr = match_query(query)
        if not expr:
            continue
        head = tokens(query)[:32]
        phrase = '"' + ' '.join(head) + '"'
        all_terms = expr.replace(' OR ', ' AND ')
        identifiers = ['"' + ' '.join(tokens(part)[:32]) + '"' for part in _IDENTIFIER.findall(query)[:4]]
        for match in dict.fromkeys((phrase, *identifiers, all_terms, expr)):
            full = match == all_terms or (match == phrase and len(set(head)) == len(expr.split(' OR ')))
            for (node,) in db.execute(f'SELECT rowid FROM {index} WHERE {index} MATCH ? ' + scope +
                                      ' ORDER BY rank LIMIT ?', (match, *args, limit)):
                words[node] = words.get(node, False) or full
    return words


def chapter_hits(db, query, k, *, meanings=(), visible=False):
    number = re.fullmatch(r'(?:第\s*)?([0-9]{1,18})(?:\s*章)?', query.strip())
    direct = [int(number[1])] if number else []
    words = keyword_hits(db, 'chapter_index', count_variants(query), max(k, 40))
    found = list(dict.fromkeys((*direct, *words, *meanings)))
    if not found:
        return {}
    marks = ','.join('?' * len(found))
    shown = 'EXISTS(SELECT 1 FROM chapter_rounds WHERE chapter=c.id AND round NOT IN (SELECT round FROM hidden_rounds))'
    rows = {r[0]: r[1:] for r in db.execute(
        'SELECT c.id,c.title,c.covers,c.outcome,c.line,c.cautions,' + shown + f' FROM chapters c WHERE c.id IN ({marks})', found)}
    pattern = literal_pattern(query)
    exact = [i for i in words if i in rows and any(pattern.search(field or '') for field in rows[i][:-1])]
    written = [(i, priority) for i, priority in rank_hits(words, meanings, direct + exact).items()
               if i in rows and (rows[i][0] or i in direct)
               and (rows[i][-1] or not visible and i in words)]
    return dict(written[:k])
