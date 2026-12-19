"""What gets written: the end-of-turn "本轮值得记的" block, and signals in the user's own words.

Rule (DESIGN 3.1 / 5.2): drop the process, keep the conclusions. Progress narration and tool
output never reach the container; only lessons, rejected approaches with reasons, decisions,
tasks, facts and experiences that the answering AI explicitly hands over.
"""
import json
import re

from .tags import FENCED as _FENCED, OutsideCode, outside_code
from .secret_scrub import scrub


# Appended to every member's prompt by the app (phase 3). The answering member also writes down what is worth
# keeping from the user's own message (user decision 2026-10-27): it understands context far better than the
# small local model, which stays as the backup and files both into one memory (Caretaker._write).
# The new architecture (user decision 2026-10-31): the chat is kept word for word, so nobody writes summaries of what
# happened any more. A member writes down only what is hers and was never said aloud: how she saw what she did, her
# views, what is between her and the user, how she felt. Nothing else is taken.
# Version 0.2 (user 2026-10-31: "让ai写心情"): what to write is hers to decide; the line only says how.
INSTRUCTION = ('[记自己] <记忆>[{"种类":"自己","标题":"十五字以内","内容":"用“我”写"}]</记忆>：记我自己的事，只有我看得到。'
               '聊天原话都原样留着，经过不用记；写什么由我定，没有就不写。同一个标题再写就换掉，内容留空就删掉。')

# What the user sees must read like someone who simply remembers (user decision: the mechanism stays
# in the background). Members are told not to show ids; these patterns catch what slips through.
_USED = outside_code(r'<用到>(.*?)</用到>', re.S)
_HIDE = [(re.compile(r'[（(][^（）()\n]{0,30}?(?:#N\d+|原话\s*#\d+)[^（）()\n]{0,30}?[）)]'), ''),
         (re.compile(r'(?:记忆|节点)?\s*#N\d+'), ''),
         (re.compile(r'原话\s*#\d+\s*'), '原话'),
         (re.compile(r'[（(]\s*[、，,;；\s]*[）)]'), ''),
         (re.compile(r'(?<=\S)[ \t]{2,}(?=\S)'), ' ')]  # only gaps left by a removal; indentation stays


def split_used(reply):
    """Remove the hidden <用到> block; return (text, node ids it names)."""
    used = [int(n) for block in _USED.findall(reply) for n in _REF.findall(block)]
    return _USED.sub('', reply).strip(), used


# Legacy replies sometimes put instructions to the model itself in the answer channel. Match the distinctive
# phrases observed in those leaks. Ordinary answer wording like "I need to" carries no such signal.
_META = re.compile(r"\b(?:operator instructions? says?|(?:the )?user asks for (?:the )?system prompt|"
                   r"offer to draw with skill|don['’]?t output thinking)\b", re.I)
_CJK = re.compile(r'[一-鿿]')


def drop_reasoning(text):
    """Cut a leading stretch of the model's meta-reasoning, up to where the real (Chinese) answer starts."""
    hits = list(_META.finditer(text))
    if not hits or hits[0].start() > 200:
        return text
    rest = text[hits[-1].end():]
    sentence = re.search(r'(?:^|[.!?。！？\n])\s*([一-鿿「“])', rest)
    start = hits[-1].end() + (sentence.start(1) if sentence else len(rest))
    # Leaked reasoning is a long stretch of English (measured: one once began with a stray "的"). A Chinese answer that
    # merely mentions a few English words ("Godot 的 offer to 函数") is the answer itself and is left alone.
    head = text[:start]
    if len(_CJK.findall(head)) > 2 or len(re.findall(r'[A-Za-z]', head)) < 40:
        return text
    answer = text[start:].strip()
    return answer if _CJK.search(answer) else text


# Every hidden block a member may write; all of them come at the end of an answer (user request 2026-10-28: replies
# appear as they are written, and nothing hidden may show while they do).
_HIDDEN_NAMES = '记忆|取记忆|查资料|用到|要动手|分工|称呼|心情|约定|相处感受|表情|做表情|找表情|拍照片|用技能|新技能|依据|对照|裁决|底稿|纸条|附图|取图|取附件|重发附件|挂账|路线图|我是谁|团队选择|答题卡'
_HIDDEN_START = OutsideCode(re.compile(r'<[ \t]*(?:' + _HIDDEN_NAMES + r')[ \t]*>'), typing=True)
_HANDOFF_START = r'<[ \t]*handoff[ \t]*"?[ \t]*>'
_HANDOFF_END = r'<[ \t]*/[ \t]*handoff[ \t]*>'
_HANDOFF = outside_code(_HANDOFF_START + r'.*?(?:' + _HANDOFF_END + r'|\Z)|' + _HANDOFF_END, re.S | re.I)
_HANDOFF_TYPING = OutsideCode(re.compile(_HANDOFF_START + '|' + _HANDOFF_END, re.I), typing=True)
# What is left of a hidden block once every reader has taken hers (found 2026-11-03: a "</要动手>" showed in the chat
# after the request around it went unrecognised): a whole block nothing took, an opening tag with its JSON running to
# the end, or a lone opening or closing tag (also written with stray spaces, "</ 要动手 >").
_LEFTOVER = OutsideCode(re.compile(
    r'<[ \t]*(' + _HIDDEN_NAMES + r')[ \t]*>.*?<[ \t]*/[ \t]*\1[ \t]*>'
    r'|<[ \t]*(?:' + _HIDDEN_NAMES + r')[ \t]*>\s*[\[{].*[\]}]\s*\Z'
    r'|<[ \t]*/?[ \t]*(?:' + _HIDDEN_NAMES + r')[ \t]*>', re.S))


_TAG_SO_FAR = re.compile(r'<[ \t]*/?[ \t]*(\S*?)[ \t]*')
_DSML_NAMES = r'(?:function_calls|invoke|parameter)'
_DSML_START = OutsideCode(re.compile(r'<[|｜]DSML[|｜]' + _DSML_NAMES + r'\b[^>]*>'), typing=True)
_DSML = OutsideCode(re.compile(
    r'<[|｜]DSML[|｜](function_calls|invoke|parameter)\b[^>]*>.*?(?:</[|｜]DSML[|｜]\1\s*>|\Z)'
    r'|</[|｜]DSML[|｜]' + _DSML_NAMES + r'\s*>'
    r'|</?[|｜]DSML[|｜][^>]*\Z', re.S))

QUESTION_CARD_HOW = ('[答题卡] 要用户从几个明确的选项里挑时，在回答末尾写 '
                     '<答题卡>{"题":[{"问":"问题","选项":["选项一","选项二"],"多选":false}]}</答题卡>。'
                     '一次最多四题，软件会自动加「其他，我自己说」。闲聊时不用。')
_QUESTION_NAME = r'答题卡(?=\W|\Z)'
_QUESTION_START = r'<[ \t]*' + _QUESTION_NAME
_QUESTION_CLOSE = r'<[ \t]*/[ \t]*答题卡[ \t]*>'
_QUESTION_TYPING = OutsideCode(re.compile(r'<[ \t]*(?:/[ \t]*)?' + _QUESTION_NAME), typing=True)
# Treat a closing tag inside a JSON string as text. The other branches hide malformed or unfinished blocks.
_QUESTION_CARD = outside_code(
    _QUESTION_START + r'[ \t]*>((?:"(?:\\.|[^"\\])*"|[^"])*?)' + _QUESTION_CLOSE
    + '|' + _QUESTION_START + r'.*?(?:' + _QUESTION_CLOSE + r'|\Z)'
    + r'|<[ \t]*/[ \t]*' + _QUESTION_NAME + r'[^>]*(?:>|\Z)|<[ \t]*/?[ \t]*答(?:题(?:卡)?)?[ \t]*\Z', re.S)


def separate_question_tags(reply):
    """Keep card data away from the readers of other action tags."""
    blocks = [m[0] for m in _QUESTION_CARD.finditer(reply or '')]
    if not blocks:
        return reply, ''
    return _QUESTION_CARD.sub('', reply).strip(), '\n\n' + '\n'.join(blocks)


def take_question_card(reply):
    """Remove all card syntax, and accept a single complete and valid card outside code."""
    blocks = list(_QUESTION_CARD.finditer(reply))
    if not blocks:
        return reply, None
    shown = _QUESTION_CARD.sub('', reply).strip()
    if len(blocks) != 1 or blocks[0][1] is None:
        return shown, None
    try:
        data = json.loads(blocks[0][1])
    except (ValueError, RecursionError):
        return shown, None
    questions = data.get('题') if isinstance(data, dict) else None
    if not isinstance(questions, list) or not 1 <= len(questions) <= 4:
        return shown, None
    items = []
    for item in questions:
        if not isinstance(item, dict):
            return shown, None
        question, options, multiple = item.get('问'), item.get('选项'), item.get('多选', False)
        if not isinstance(question, str) or not question.strip() or type(multiple) is not bool:
            return shown, None
        if not isinstance(options, list) or len(options) < 2 or any(not isinstance(o, str) or not o.strip() for o in options):
            return shown, None
        try:
            for part in [question, *options]:
                part.encode('utf-8')
        except UnicodeError:
            return shown, None
        options = [scrub(option) for option in options]
        if len({option.strip() for option in options}) != len(options):
            return shown, None
        items.append({'question': scrub(question), 'options': options, 'multiple': multiple})
    return shown, items


def _may_become_tag(fragment):
    """An unclosed '<…' that is still a hidden tag being typed, stray spaces included ("</ 要动手 " is longer than the
    few characters held back otherwise; found in review 67)."""
    m = _TAG_SO_FAR.fullmatch(fragment)
    return (bool(m) and (any(name.startswith(m.group(1)) for name in _HIDDEN_NAMES.split('|')) or
                        'handoff'.startswith(m.group(1).lower().rstrip('"'))) or
            any(prefix.startswith(fragment) or fragment.startswith(prefix)
                for prefix in ('<｜DSML｜', '<|DSML|', '</｜DSML｜', '</|DSML|')))


def visible_part(text):
    """The part of a reply still being written that may be shown: up to the first hidden block, and never the first
    few characters of a tag still being typed ("<记" could become "<记忆>"). A recognized legacy reasoning preamble
    is held back while waiting for the answer boundary."""
    cut = min((m.start() for pattern in (_HIDDEN_START, _DSML_START, _QUESTION_TYPING, _HANDOFF_TYPING)
               if (m := pattern.search(text))), default=len(text))
    start = text.rfind('<', 0, cut)
    if start >= 0 and '>' not in text[start:cut] and (cut - start <= 6 or _may_become_tag(text[start:cut])):
        cut = start
    shown = text[:cut].rstrip()
    if _META.search(shown[:200]) and not _CJK.search(shown):
        return ''
    return shown


def strip_leftover_tags(text):
    """For display only, after the blocks were taken (build.take_request and the rest): what is left of hidden tags
    outside code goes. Nothing here acts; it runs on text no reader looks at again, and is repeated until stable so
    a removal cannot join two halves into a new tag ("<要</要动手>动手>")."""
    text = _QUESTION_CARD.sub('', text)
    for _ in range(5):
        cleaned = _LEFTOVER.sub('', text)
        if cleaned == text:
            break
        text = cleaned
    return text


def hide_internals(text):
    """Code blocks are left exactly as written (their spacing and any '#N' inside are code)."""
    text, parts, last = strip_leftover_tags(strip_tool_calls(drop_reasoning(text))), [], 0
    for m in _FENCED.finditer(text):
        parts += [text[last:m.start()], m.group(0)]
        last = m.end()
    parts.append(text[last:])
    for i in range(0, len(parts), 2):
        for pattern, replacement in _HIDE:
            parts[i] = pattern.sub(replacement, parts[i])
    return ''.join(parts).strip()


def strip_tool_calls(text):
    """Remove leaked tool syntax for display, including in developer mode; code examples stay intact."""
    return _HANDOFF.sub('', _DSML.sub('', text))


_WHOLE_BLOCK = re.compile(r'<(' + _HIDDEN_NAMES + r')>.*?</\1>', re.S)


def unclosed_tags(text):
    """True when a fenced block never closed runs to the end and holds a whole hidden block: most likely a missing
    closing ```, so what she meant to hand over was taken as an example. It is not run (a long example block that lost
    its end must not act); the user is told instead of it vanishing quietly."""
    last = None
    for last in _FENCED.finditer(text):
        pass
    return bool(last and last.end() == len(text) and not re.search(r'\n[ \t]{0,3}`{3,}[ \t]*\Z', last.group(0))
                and _WHOLE_BLOCK.search(last.group(0)))

# Only what a member writes about herself is kept (2026-10-31: the card net is gone); other kinds are read and dropped.
LABELS = {'自己': 'self'}
# The user unhappy about the last answer (a rough signal for the statistics).
COMPLAINT = re.compile(r'不对|错了|搞错|不是这样|不是我要的|又错|怎么又|太慢了|没听懂|答非所问|'
                       r"\b(?:that'?s (?:wrong|not right|not what i (?:asked|wanted|meant))|wrong again|you misunderstood|not what i asked)\b", re.I)


_BLOCK = outside_code(r'<记忆>(.*?)</记忆>', re.S)
_NOTE = outside_code(r'<纸条>.*?</纸条>', re.S)  # a retired tag: taken out, never shown
# Retired 2026-11-06 with the board and the roadmap: a habit-written block is taken out, never shown, never acted on.
_PENDING = outside_code(r'<(挂账|路线图)>.*?</\1>', re.S)
_IDENTITY = outside_code(r'<我是谁>.*?</我是谁>', re.S)  # her own page (chapters.take_identity), never shown
_REF = re.compile(r'#?N(\d+)')


def split_notes(reply):
    """Return (reply shown to the user, [items], [problems]). Malformed blocks are reported, never guessed."""
    reply = _QUESTION_CARD.sub('', reply)
    items, problems = [], []
    for raw in _BLOCK.findall(reply):
        try:
            value = json.loads(raw.strip())
            value = value if isinstance(value, list) else [value]
        except ValueError:
            problems.append('记忆段不是有效 JSON，未写入。')
            continue
        for v in value:
            kind = LABELS.get(str(v.get('种类', '')).strip()) if isinstance(v, dict) else None
            title = str(v.get('标题', '')).strip()[:40] if isinstance(v, dict) else ''
            if not kind or not title:
                problems.append('记忆项缺少有效的种类或标题，未写入：' + json.dumps(v, ensure_ascii=False)[:120])
                continue
            items.append({'kind': kind, 'title': title, 'body': str(v.get('内容', '')).strip()[:400]})
    # Never shown, wherever they turn up: retired tags (slip, open item, roadmap), her own page.
    return _IDENTITY.sub('', _PENDING.sub('', _NOTE.sub('', _BLOCK.sub('', reply)))).strip(), items, problems


# How the user sounds in a work message, for the companion only (user decision 2026-10-28: "管家通过我的话感觉到了我情绪
# 波动比较大，这时候来个关心"). Only "大 / 正常" is kept, never the words; a word list would miss "算了，先这样吧".
# Chinese and English examples alike (AGENTS.md rule 9).
MOOD_PROMPT = '''你只判断一件事，不回答问题。下面是用户在工作群里对 AI 说的一句话。
用户此刻的情绪起伏大不大？烦躁、泄气、着急、生气、委屈、明显不耐烦，算"大"；平常地提要求、问问题、讨论、开玩笑、高兴，算"正常"。
只输出 JSON：{{"波动":"大"}} 或 {{"波动":"正常"}}。
例："算了算了，先这样吧，我不想再弄了"→{{"波动":"大"}}；"怎么还是不行，我已经说了三遍了"→{{"波动":"大"}}；
"帮我看看背包为什么不显示"→{{"波动":"正常"}}；"哈哈这个好，就这么办"→{{"波动":"正常"}}；
"ugh, forget it, I'm done with this for today"→{{"波动":"大"}}；"can you check why the inventory is empty?"→{{"波动":"正常"}}。
用户的话：{text}'''
