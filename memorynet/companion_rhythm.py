"""Relationship and pacing rules for one companion conversation."""
import datetime
import json
import random
import re

from .secret_scrub import scrub
from .tags import _code_spans, outside_code

QUIET_SECONDS = 3
BURST_LIMIT = 8
BUBBLE_LIMIT = 4
CLOSE_RISE_GAP = 2 * 86400
SCORE_START = {'': 24, '朋友': 42, '家人': 58, '恋人': 58, '导师': 34}
DAILY_RISE, DAILY_FALL = 3, 4
STAGES = ((75, '已经很亲近'), (52, '相处得很亲近'), (30, '越来越熟了'), (0, '还有点生分'))
FEEDBACK = outside_code(r'<相处感受>(.*?)</相处感受>', re.S)
FEEDBACK_HOW = ('[相处与回复] 你可以按换行发几条短消息。若这轮确实改变了相处感受，在末尾另写 '
                '<相处感受>{"变化":"更熟|不舒服|闹别扭|被哄好","原因":"简短依据"}</相处感受>。'
                '小事可以不写。闹别扭时只回一条简短冷淡的话，另写隐藏块。缓和由你判断。这是你的感受。')


# Self-written output hygiene, not user-intent classification or an extra model call.
PARAGRAPH_CHARS = 160
_STOCK_LINE = re.compile(r'(?:好问题|希望(?:这(?:些|个)?)?对你有帮助|我能理解你的感受|让我们来看看|综上所述)[。！？!?，,:：\s]*\Z')
_STOCK_LEAD = re.compile(r'^(?:综上所述|让我们来看看)[，,:：]\s*')
_SENTENCE = re.compile(r'[^。！？!?\n]+[。！？!?]*[ \t]*|[。！？!?]+[ \t]*')
_PROTECTED = re.compile(
    r'<([\w-]+)(?:\s[^>\n]*)?>.*?</\1>|<[\w-]+(?:\s[^>\n]*)?>[^<]*\Z'
    r'|“[^”]*”|「[^」]*」|『[^』]*』|‘[^’]*’|"[^"\n]*"'
    r"|(?<!\w)'[^'\n]*'(?!\w)"
    r'|https?://[^\s<>“”「」]+'
    r'|^[ \t]{0,3}~{3,}[^\n]*(?:\n.*?)(?:\n[ \t]{0,3}~{3,}[ \t]*(?=\n|\Z)|\Z)'
    r'|^(?: {4,}|\t+)[^\n]*$'
    r'|^[ \t]*(?:>|#{1,6}[ \t]|[-*+][ \t]|\d+[.)][ \t]|\|)[^\n]*$'
    r'|\[[^\]\n]*\]\([^\n)]*\)', re.S | re.M)


def _prose(text):
    rows, previous = [], ''
    for line in text.split('\n'):
        pieces, width = [], 0
        for match in _SENTENCE.finditer(line):
            sentence = _STOCK_LEAD.sub('', match[0])
            if _STOCK_LINE.fullmatch(sentence.strip()):
                continue
            key = re.sub(r'\s', '', sentence)
            meaningful = len(re.sub(r'\W', '', key)) >= 6
            if meaningful and key == previous:
                continue
            previous = key if meaningful else ''
            if width and width + len(sentence) > PARAGRAPH_CHARS:
                pieces.append('\n')
                width = 0
            pieces.append(sentence)
            width += len(sentence)
        if pieces or not line.strip():
            rows.append(''.join(pieces))
    cleaned = '\n'.join(rows)
    # Never replace a filler-only answer with invented words or an empty bubble.
    return cleaned if cleaned.strip() or not text.strip() else text


def clean_reply(text):
    """Clean new life replies before storage/showing; never rewrite old originals.

    Keep code, quotations, links, structured Markdown and hidden actions byte-for-byte.
    Repetition means adjacent exact sentences in this answer, not past replies.
    Long sentences without safe boundaries are kept, never sliced or truncated.
    """
    spans = sorted(_code_spans(text) + [m.span() for m in _PROTECTED.finditer(text)])
    protected = []
    for start, end in spans:
        if protected and start <= protected[-1][1]:
            protected[-1] = (protected[-1][0], max(end, protected[-1][1]))
        else:
            protected.append((start, end))
    result, last = [], 0
    for start, end in protected:
        result.extend((_prose(text[last:start]), text[start:end]))
        last = end
    result.append(_prose(text[last:]))
    return ''.join(result)


def parts(text, *, typo=False, rng=random):
    rows = [line.strip() for line in text.splitlines() if line.strip()]
    if chr(96) * 3 in text or text.startswith('我更正一下。') or not rows:
        return [text]
    rows = rows[:5] + ['\n'.join(rows[5:])] if len(rows) > 6 else rows
    if typo and len(rows) < 6 and len(rows[-1]) >= 4 and rng.random() < .04:
        line = rows[-1]
        for before, after in (('的', '得'), ('在', '再'), ('吗', '嘛')):
            if before in line:
                rows[-1] = line.replace(before, after, 1)
                rows.append('*' + line)
                break
    return rows


_MOOD_STYLE = {
    '开心': (.85, '有兴致时可以多说一点，也可以用个贴切的表情。'),
    '想念': (.7, '可以热切一点，话和表情顺着当下的情境来。'),
    '担心': (.9, '认真听对方说，少开玩笑，也少用表情。'),
    '委屈': (1.4, '可以少说一点，通常先用文字。'),
    '生气': (1.7, '平常可以简短一点，通常先用文字。'),
    '低落': (1.4, '可以少说一点，少用表情。'),
    '犯懒': (1.35, '可以松一点、少说几句，想发表情再发。'),
}


def mood_style(mood):
    if not mood:
        return 1, ''
    label = '低落' if mood['心情'] == '失落' else mood['心情']
    rate, hint = _MOOD_STYLE.get(label, (1, ''))
    return 1 + (rate - 1) * mood['强度'], hint


def gap(line, score, cold, *, rng=random, pace=1):
    base = .6 + .9 * rng.random() + .15 * len(line)
    return min(BUBBLE_LIMIT, base * (1.2 if cold else .85 if score >= 75 else 1) * pace)


def first_wait(pace=1, *, rng=random):
    # Like fish, a private chat always answers; being busy, asleep or sulky only shows in the words.
    return min(6, (pace - 1) * rng.uniform(3.5, 6.5)) if pace > 1.05 else 0


def parse_feedback(reply):
    match = FEEDBACK.search(reply or '')
    value = {}
    if match:
        try:
            value = json.loads(match[1])
        except ValueError:
            pass
    if not isinstance(value, dict):
        value = {}
    change, reason = value.get('变化'), value.get('原因')
    return FEEDBACK.sub('', reply or ''), (change if change in ('更熟', '不舒服', '闹别扭', '被哄好') else '',
                                          scrub(reason[:160]) if isinstance(reason, str) else '')


def state(pulse, chat, member):
    return pulse.chat(chat).setdefault('relationships', {}).setdefault(member, {
        'score': SCORE_START.get(pulse.relationship(member), SCORE_START[''])})


def stage(score):
    return next(label for lower, label in STAGES if score >= lower)


def profile(pulse, chat, member):
    with pulse.lock:
        data = pulse.state['chats'].get(chat, {}).get('relationships', {}).get(member, {})
        return stage(data.get('score', SCORE_START.get(pulse.relationship(member), SCORE_START[''])))


def update(pulse, chat, member, now, change='', reason='', *, user=False):
    with pulse.lock:
        data = state(pulse, chat, member)
        day = datetime.datetime.fromtimestamp(now).date().isoformat()
        if data.get('day') != day:
            data.update(day=day, rise=0, fall=0)
        before = stage(data['score'])
        amount = {'更熟': 1, '不舒服': -2, '闹别扭': -3, '被哄好': 2}.get(change, 0)
        last = data.get('last_user', now)
        if data.get('last_user') and now - last >= 3 * 86400 and data.get('decay_day') != day:
            current_day = datetime.date.fromisoformat(day)
            starts = datetime.datetime.fromtimestamp(last).date() + datetime.timedelta(days=2)
            if data.get('decay_day'):
                starts = max(starts, datetime.date.fromisoformat(data['decay_day']))
            data['score'] = max(0, data['score'] - max(0, (current_day - starts).days))
            data['decay_day'] = day
        if user:
            data.pop('unanswered', None)
            data.pop('quiet_checks', None)
            data.pop('next_ping', None)
            amount += 1 if not data.get('last_user') or now - last >= 3600 else 0
            data['last_user'] = now
            data['recent'] = [t for t in data.get('recent', ()) if 0 <= now - t < 7 * 86400][-80:] + [now]
        if change == '闹别扭' and not data.get('sulk'):
            data['sulk'] = {'at': now, 'reason': reason, 'replies': 0}
        if change == '被哄好':
            data.pop('sulk', None)
        fall = 1 if data['score'] < 30 else DAILY_FALL
        amount = max(-max(0, fall - data['fall']), min(DAILY_RISE - data['rise'], amount))
        if amount > 0 and data['score'] >= 75:
            amount = int(now - data.get('last_rise', now - CLOSE_RISE_GAP) >= CLOSE_RISE_GAP)
        if amount > 0:
            data['last_rise'] = now
        data['rise'] += max(0, amount)
        data['fall'] += max(0, -amount)
        data['score'] = max(0, min(100, data['score'] + amount))
        after = stage(data['score'])
        if before != after:
            data['review'] = after
        pulse._save()
        return before, after


def outreach(data, frequency, now, baseline=None):
    score = data.get('score', 24)
    recent = sum(1 for t in data.get('recent', ()) if 0 <= now - t < 7 * 86400)
    scale = {'less': 1.45, 'normal': 1, 'more': .8}[frequency]
    hours = 3.75 if score < 30 else 3.4 if score < 52 else 2.9 if score < 75 else 2.5
    cap = 1 + score / 25 + recent / 30
    if baseline:
        hours *= baseline['idle_hours'] / 3.4
        cap *= baseline['daily_starts'] / 3
    return max(2, hours * scale - min(2, recent / 10)), max(1, min(6, round(cap / scale)))
