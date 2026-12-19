"""Rules shared by imported-chat organization and the daily companion review."""
import re
import unicodedata

from .secret_scrub import scrub
from .textindex import tokens


RULES = (
    '整理时保留每个说话人，以及原话里的时间和条件限定。比如「那周上午十点前别催我」要保留「那周」。'
    '把相对日期换成绝对日期时，用所引用原话的发送日期作为当时的「今天」，不用整理当天的日期。'
    '没有可靠日期或无法确定是哪天时，保留原话的相对说法。'
    '前后说法有冲突又没解释，就记「没说原因」，保留两次说法和各自语境。'
    '用户提出的保密边界必须记下，标「私密」为 true。临时相处约定也必须记，写全时间和条件。'
    '把随口的计划、想象和事实分开；陪伴成员主动开口时说的话不能当作已发生的事。'
    '第三个人的身份对不上时宁可留空，不猜，也不归到用户身上。纯寒暄、玩笑和表情没有值得整理的内容时留空。'
)


def summary(value):
    return scrub(' '.join(value.split())[:60]) if isinstance(value, str) else ''


def local_date(stamp):
    if stamp is None:
        return '时间不明'
    local = stamp.astimezone()
    return f'{local:%Y-%m-%d %H:%M} 星期{"一二三四五六日"[local.weekday()]}'


def rejected(candidate, previous):
    """Use the existing Chinese text tokens for conservative overlap; the review handles broader paraphrases."""
    def normalized(text):
        return ''.join(char for char in unicodedata.normalize('NFKC', text).casefold() if char.isalnum())

    a, b = normalized(candidate), normalized(previous)
    if a and a == b:
        return True
    if re.findall(r'\d+', candidate) != re.findall(r'\d+', previous):
        return False
    left, right = set(tokens(candidate)), set(tokens(previous))
    common = len(left & right)
    return common >= 8 and common * 4 >= len(left | right) * 3
