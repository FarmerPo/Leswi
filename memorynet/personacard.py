"""A character card made for other software, read into a persona plugin.

The user's decision (2026-11-22): Leswi keeps no persona cards of its own; people bring their own. A card that
someone drops in therefore has to be understood before it becomes a persona plugin (plugins.py 'persona'): this
reads the two shapes cards come in and says who she is, her world settings and what picture to use. Nothing
here runs, and nothing here writes into the data folder (plugin_import.py does that after asking the user).

- PNG: the card rides along in a text chunk, keyword "chara" (base64 JSON) or "ccv3" for the newer spec.
- JSON: {"spec": "chara_card_v2" | "chara_card_v3", "data": {...}}, or the older flat {name, description, ...}.

Fields that make a greeting ("first_mes", "alternate_greetings") are left out: a persona says who she is, and her
own first words belong to the chat, not to her core. The author's own notes ("creator_notes") stay out too.

What is read is kept whole. Only what reaches her each round is cut (companion.CORE_MAX), so nothing a card says is
lost at import: the card itself is gone from the inbox once installed (2026-11-22 review).
"""
import base64
import binascii
import hashlib
import json
import pathlib
import struct
import zlib

from . import persona_sources

PNG = b'\x89PNG\r\n\x1a\n'
MAX_BYTES = 8 * 1024 * 1024  # a card bigger than this is not a card
MAX_UNPACKED = 8 * 1024 * 1024  # text a picture may unpack to, in all; a chunk that says more is not the card
KEYWORDS = (b'chara', b'ccv3')  # the chunk names a card rides in; every other chunk is left alone
# What a card says about her, in the order someone reading persona.md would want it. The two languages in each
# heading are for whoever opens the file later; the card's own words stay as written.
FIELDS = (('description', '描述 Description'), ('personality', '性格 Personality'), ('scenario', '场景 Scenario'),
          ('system_prompt', '设定 System prompt'), ('mes_example', '说话的样子 Examples'))
# Cards made for fish (dsh-fish-soul) carry her day, her way of seeing things and how she talks in each mood under
# extensions.fish_soul (fish lib/persona.js). Kept as sections of persona.md, so her day plan and every round see them.
FISH = (('routine', '作息 Routine'), ('perspective', '看事情的方式 Perspective'), ('moods', '不同心情下怎么说话 Moods'))
MACROS = (('{{char}}', 0), ('{{Char}}', 0), ('<BOT>', 0), ('{{user}}', 1), ('{{User}}', 1), ('<USER>', 1))


def read(path):
    """A character card for this file, or None."""
    path = pathlib.Path(path)
    try:
        if path.stat().st_size > MAX_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    return from_bytes(data)


def from_bytes(data):
    if len(data) > MAX_BYTES:
        return None
    values = _png_cards(data) if data[:8] == PNG else _json_cards(data)
    for value in values:
        card = _describe(value)
        if card:
            if data[:8] == PNG:  # her face: the card's own picture
                card['picture'] = data
            return card
    return None


def _png_cards(data):
    out = []
    for _, text in _texts(data):
        value = _json_value(text)
        if isinstance(value, dict):
            out.append(value)
    return out


def _json_cards(data):
    value = _json_value(data)
    return [value] if isinstance(value, dict) else []


def _json_value(raw):
    """The card's JSON: base64 as SillyTavern writes it, or plain JSON as a few other tools do."""
    raw = raw.strip()
    if not raw:
        return None
    try:
        return json.loads(base64.b64decode(raw, validate=False).decode('utf-8-sig'))
    except (ValueError, UnicodeDecodeError, binascii.Error):
        pass
    try:
        return json.loads(raw.decode('utf-8-sig'))
    except (UnicodeDecodeError, ValueError):
        return None


def _texts(data):
    """(keyword, value) of the card's own text chunks: tEXt, zTXt and iTXt, compressed or not.

    Only the card's keywords are unpacked, and what they unpack to counts against MAX_UNPACKED: a small picture must
    not be able to make Leswi expand megabytes of text it will never use (2026-11-22 review).
    """
    at, budget = 8, MAX_UNPACKED
    while at + 8 <= len(data):
        length = struct.unpack('>I', data[at:at + 4])[0]
        kind, body = data[at + 4:at + 8], data[at + 8:at + 8 + length]
        if len(body) != length:
            return  # truncated: keep what was read so far
        at += 12 + length
        if kind == b'IEND':
            return
        if kind not in (b'tEXt', b'zTXt', b'iTXt'):
            continue
        keyword, _, rest = body.partition(b'\0')
        if keyword.strip().lower() not in KEYWORDS:
            continue  # a picture's own caption, a program's notes: nothing here to unpack
        if kind == b'tEXt':
            yield keyword, rest
        elif kind == b'zTXt':
            if rest[:1] == b'\0':
                text, budget = _unpacked(rest[1:], budget)
                if text is not None:
                    yield keyword, text
        else:  # iTXt: compression flag, method, language tag, translated keyword, then the text
            flag, method, rest = rest[:1], rest[1:2], rest[2:]
            _, _, rest = rest.partition(b'\0')
            _, _, text = rest.partition(b'\0')
            if flag == b'\x01' and method == b'\0':
                text, budget = _unpacked(text, budget)
            elif flag != b'\x00':
                text = None  # a compression this reader does not know
            if text is not None:
                yield keyword, text


def _unpacked(data, budget):
    """(text, budget left), or (None, budget) when this chunk is not something zlib wrote or unpacks past the cap."""
    if budget <= 0:
        return None, 0  # zlib reads max_length=0 as no limit: never hand it zero
    stream = zlib.decompressobj()
    try:
        text = stream.decompress(data, budget)
    except zlib.error:
        return None, budget  # broken or not compressed: try the next chunk instead
    if stream.unconsumed_tail or not stream.eof:
        return None, 0  # more to come than a card could hold; nothing else is unpacked from this file
    return text, budget - len(text)


def _describe(value):
    data = value.get('data') if isinstance(value.get('data'), dict) else value
    name = ' '.join(_clean(data.get('name') or value.get('name'), 60).split())
    if not name:
        return None
    extensions = data.get('extensions') if isinstance(data.get('extensions'), dict) else {}
    fish = extensions.get('fish_soul') if isinstance(extensions.get('fish_soul'), dict) else {}
    # The fish sections go before the examples, often the longest part: only CORE_MAX of persona.md is sent each round.
    sections = [(title, _clean(data.get(key))) for key, title in FIELDS[:-1]]
    sections += [(title, _fish_text(fish.get(key))) for key, title in FISH]
    sections.append((FIELDS[-1][1], _clean(data.get(FIELDS[-1][0]))))
    parts = [f'## {title}\n' + _fill(body, name) for title, body in sections if body]
    if not parts:
        return None
    # Kept whole, however long: the card is gone once installed, so a cut here would be the only copy (2026-11-22).
    text = f'# {name}\n\n' + '\n\n'.join(parts)
    card = {'name': name, 'text': text, 'author': _clean(data.get('creator') or value.get('creator'), 60), 'picture': None}
    book = data.get('character_book')
    if isinstance(book, dict) and isinstance(rows := book.get('entries'), list):
        warnings = []
        if world := persona_sources.world_rows(rows, embedded=True, warnings=warnings):
            card['world_book'] = world
        if warnings:
            card['world_warnings'] = warnings
    return card


def identity(card):
    parts = [card['name'], card['text']]
    if world := card.get('world_book'):
        parts.append(world)
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode('utf-8') + b'\0'
                          + (card['picture'] or b'')).hexdigest()[:24]


def public_cards(cards):
    return [{'id': key, 'name': card['name'], 'text': card['text'],
             **{field: card[field] for field in ('world_book', 'world_warnings', 'biography', 'appearance', 'recognized_source')
                if card.get(field)},
             **({'picture': base64.b64encode(card['picture']).decode('ascii')} if card['picture'] else {})}
            for key, card in list(cards.items())[:6]]


def _clean(value, limit=None):
    if not isinstance(value, str):
        return ''
    text = value.replace('\x00', '').strip()
    return text[:limit] if limit else text


def _fish_text(value):
    """fish writes routine as text, perspective as a list of lines, moods as {mood: how she talks then}."""
    if isinstance(value, list):
        return '\n'.join(f'- {line}' for item in value if (line := _clean(item)))
    if isinstance(value, dict):
        return '\n'.join(f'- {_clean(mood)}：{line}' for mood, how in value.items() if _clean(mood) and (line := _clean(how)))
    return _clean(value)


def _fill(text, name):
    """{{char}} and its older spellings are her; the other side is the user, whoever they are."""
    other = '用户'
    for macro, side in MACROS:
        text = text.replace(macro, name if side == 0 else other)
    return text
