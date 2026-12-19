"""Which motions she has, in words (user 2026-11-09: the tool instructions may not list the names, so she has to be able
to ask, and a wrong name must not come back as a bare "no such action").

The motions themselves stay where they are: webui/yard/motions_lib.js, data only, which the page loads and plays -- the
base layer underneath (standing, walking, crouching) and the actions on top. This module is that same list said in
words: a name, one plain sentence about what it looks like, the other names it goes by, and one category. Nothing here
runs anything or chooses for her: it answers "what can I do" and "which one did I mean".

The table is checked against the library by tests/test_yardmotions.py, so the two cannot drift apart quietly.
"""
import datetime
import json
import pathlib
import re


KINDS = ('招呼', '回应', '心情', '姿势', '休息', '亲近', '做事')

# name -> what it looks like (one line), other names it goes by, one category. The base layer of the library
# (待机, 蹲着 and the ways of walking) is deliberately absent: it is what she does underneath, not something she picks.
MOTIONS = {
    '坐垫正坐': {'about': '跪坐到坐垫上，臀部落在脚跟上，停住；离开时会先起身。', 'also': ('坐垫跪坐', '正坐'), 'kind': '休息'},
    '挥手': {'about': '抬起一只手来回挥几下，像在跟人打招呼。', 'also': ('招手', '摆手', '挥手打招呼'), 'kind': '招呼'},
    '点头': {'about': '头往下点两下，像在答应。', 'also': ('答应', '点头答应'), 'kind': '回应'},
    '摇头': {'about': '头左右摇两下，像在说不。', 'also': ('不同意', '否认'), 'kind': '回应'},
    '拍手': {'about': '两手在胸前拍几下，带着笑。', 'also': ('鼓掌', '拍拍手'), 'kind': '心情'},
    '托腮': {'about': '一只手托着下巴，头歪一点，停住不动。', 'also': ('撑着下巴', '手托着脸'), 'kind': '姿势'},
    '转圈': {'about': '原地转一圈，胳膊轻轻张开。', 'also': ('旋转一圈', '转个身'), 'kind': '心情'},
    '趴地上': {'about': '趴到地上，两手支着下巴，停住。', 'also': ('趴下', '躺在地上'), 'kind': '休息'},
    '张望': {'about': '站着左右看，身体跟着轻轻转。', 'also': ('四处看', '看看周围', '找人'), 'kind': '姿势'},
    '伸懒腰': {'about': '两臂举起来，胸挺起，头往后一点，再放下。', 'also': ('伸展', '打哈欠', '活动一下'), 'kind': '姿势'},
    '晃来晃去': {'about': '站着轻轻左右晃。', 'also': ('晃悠', '来回晃'), 'kind': '心情'},
    '打招呼': {'about': '一只手举高晃几下，是见面的礼数。', 'also': ('问好', '招个手', '跟人问好'), 'kind': '招呼'},
    '笑而不语': {'about': '一只手放到嘴边，头低一点，停住，像有话没说。', 'also': ('微笑', '抿嘴笑'), 'kind': '心情'},
    '叉腰': {'about': '一只手叉在腰上，停住。', 'also': ('手叉腰', '叉着腰'), 'kind': '姿势'},
    '出神': {'about': '一只手贴到脸边，头转开一点，停住，像在想事。', 'also': ('走神', '想事情', '发呆'), 'kind': '心情'},
    '摇摇': {'about': '两手在身前交叠，轻轻摇。', 'also': ('不安地摇', '摇摆'), 'kind': '心情'},
    '害羞': {'about': '一只手放胸前，头低下去，带着笑。', 'also': ('脸红', '不好意思'), 'kind': '心情'},
    '晃晃': {'about': '胸和头歪向一边轻轻晃，带点俏皮。', 'also': ('歪头晃', '俏皮地晃'), 'kind': '心情'},
    '女挥手': {'about': '动作库里的女式挥手，只动上半身，走路时也能做。', 'also': ('轻轻挥手', '女式挥手'), 'kind': '招呼'},
    '女举手': {'about': '动作库里的举手，只动上半身，走路时也能做。', 'also': ('举起手', '举一下手'), 'kind': '回应'},
    '女双手挥': {'about': '动作库里的双手挥动，只动上半身，走路时也能做。', 'also': ('两只手挥', '双手挥手'), 'kind': '招呼'},
    '说话': {'about': '动作库里的说话姿态，嘴一直在动，走路时也能做。', 'also': ('讲话', '开口讲话'), 'kind': '回应'},
    '跪着修东西': {'about': '跪下来修东西。', 'also': ('修东西', '蹲下修'), 'kind': '做事'},
    '坐下': {'about': '坐到椅子上，腿并着，停住；离开时会先起身。', 'also': ('坐', '坐下来', '歇一会儿', '坐下歇'), 'kind': '休息'},
    '躺下': {'about': '躺到床上或地上，停住。', 'also': ('躺', '躺下来', '躺一会儿'), 'kind': '休息'},
    '坐沙发': {'about': '坐到沙发里，停住，比坐椅子松一些。', 'also': ('坐沙发里', '窝在沙发'), 'kind': '休息'},
    '看书': {'about': '两手捧着书，停住。', 'also': ('读书', '翻书'), 'kind': '做事'},
    '坐着看书': {'about': '坐下以后捧着书看，停住。', 'also': ('坐着读书', '坐下读'), 'kind': '做事'},
    '趴着看书': {'about': '趴着看书，停住。', 'also': ('趴着读', '趴着翻书'), 'kind': '做事'},
    '牵手': {'about': '伸右手牵住对方，停住；target 填牵谁。', 'also': ('拉手', '牵住手'), 'kind': '亲近'},
    '牵手左': {'about': '伸左手牵住对方，停住。', 'also': ('左手牵手', '左手拉手'), 'kind': '亲近'},
    '拥抱': {'about': '张开两臂抱住对方，停住。', 'also': ('抱住', '抱一下'), 'kind': '亲近'},
    '亲吻': {'about': '手搭在对方身上亲一下，停住。', 'also': ('亲一下', '吻一下'), 'kind': '亲近'},
    '后背抱': {'about': '从后面抱住对方，停住。', 'also': ('从背后抱', '背后抱'), 'kind': '亲近'},
    '被后背抱': {'about': '被人从后面抱住，停住。', 'also': ('被从背后抱', '被背后抱住'), 'kind': '亲近'},
    '公主抱': {'about': '把对方横着抱起来，停住。', 'also': ('横抱起来', '抱起对方'), 'kind': '亲近'},
    '被公主抱': {'about': '被人横着抱起来，停住。', 'also': ('被抱起', '被横抱'), 'kind': '亲近'},
    '抱腰转': {'about': '搂着对方的腰转一下。', 'also': ('搂腰转', '抱着转'), 'kind': '亲近'},
    '被抱转': {'about': '被人搂着转一下。', 'also': ('被抱着转', '被搂着转'), 'kind': '亲近'},
    '插花': {'about': '伸手拿一枝花插进花器。', 'also': ('摆花', '把花插好'), 'kind': '做事'},
    '插花左': {'about': '用左手拿花插进花器。', 'also': ('左手插花', '左手摆花'), 'kind': '做事'},
    '拿书': {'about': '弯腰把书拿起来。', 'also': ('取书', '拿起书'), 'kind': '做事'},
    '放回书': {'about': '弯腰把书放回去。', 'also': ('收书', '把书放回去'), 'kind': '做事'},
}

SUGGEST, MOST = 0.34, 5  # a wrong name: close names only; never more than five at once
MEANING = 0.5  # "what can I do that looks like this": only what is plainly about it
_CUT = re.compile(r'[\s，。、！？,.!?;；:：""\'\'（）()…\-—~～·]')


def names():
    """Every action she can pick, in the library's order."""
    return list(MOTIONS)


def about(name):
    return MOTIONS.get(name, {}).get('about', '')


def kind(name):
    return MOTIONS.get(name, {}).get('kind', '')


def plain(text):
    return _CUT.sub('', str(text or '')).lower()


def _distance(one, other):
    """How many letters one has to be changed into the other (kept here rather than in a dependency)."""
    if len(one) < len(other):
        one, other = other, one
    row = list(range(len(other) + 1))
    for i, a in enumerate(one, 1):
        last, row[0] = row[0], i
        for j, b in enumerate(other, 1):
            last, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, last + (a != b))
    return row[-1]


def _looks(one, other):
    """How much one name looks like another, 0..1 -- a change in a short name counts for more than in a long one, so a
    near miss of the name itself ("做下") is not beaten by a longer name it goes by ("坐下读")."""
    one, other = plain(one), plain(other)
    if not one or not other:
        return 0.0
    return 1 - _distance(one, other) / max(len(one), len(other))


def _name_score(what, name, entry):
    """How much a spoken or typed name looks like this one: the same, a name it goes by, or a near miss."""
    name, also = plain(name), [plain(alias) for alias in entry['also']]
    if what == name:
        return 1.0
    if what in also:
        return 0.95
    best = _looks(what, name)
    for text in [name] + also:
        if len(text) >= 2 and (text in what or what in text):
            best = max(best, 0.85 if text == name else 0.8)  # "跟她抱一下" holds a name it goes by
        best = max(best, _looks(what, text) * (1.0 if text == name else 0.9))
    return best


def _meaning_score(what, entry):
    """"What can I do that looks like this": the whole of what she said appears in the sentence. Weaker than a name,
    and never guessed from one shared word -- a stray common pair would answer with something she did not ask for."""
    said = plain(what)
    if len(said) < 2:
        return 0.0
    return 0.6 if said in plain(entry['about'] + ''.join(entry['also'])) else 0.0


def _ranked(what, only=None, meanings=True):
    what = plain(what)
    if not what:  # nothing said: nothing to answer, and certainly not everything
        return []
    allowed = MOTIONS if only is None else [n for n in MOTIONS if n in set(only)]
    rows = []
    for order, name in enumerate(allowed):
        entry = MOTIONS[name]
        score = _name_score(what, name, entry)
        if meanings:
            score = max(score, _meaning_score(what, entry), 0.9 if what == entry['kind'] else 0.0)
        if score:
            rows.append((score, order, name))
    rows.sort(key=lambda row: (-row[0], row[1]))
    return rows


def find(what, only=None, limit=MOST):
    """By a name, a name it goes by, a category, or what she wants to do: at most `limit` (5), best first. Only what
    is as close as the best one: a stray look-alike is not an answer."""
    rows = _ranked(what, only)
    if not rows:
        return []
    floor = max(MEANING, rows[0][0] - 0.25)
    return [dict(name=name, about=about(name), kind=kind(name)) for score, _, name in rows[:limit] if score >= floor]


def suggest(name, only=None, limit=MOST):
    """A name she got wrong: the few it could have been (never one she cannot do), and nothing rather than a guess."""
    rows = _ranked(name, only, meanings=False)
    if not rows or rows[0][0] < SUGGEST:  # nothing near enough: say so, never guess a name for her
        return []
    floor = rows[0][0] - 0.15  # a name it could have been: of the same shape, not merely in the same neighbourhood
    return [row[2] for row in rows[:limit] if row[0] >= floor]


def answer(what, found):
    """What home_find says back: each name with its one line and its category, or how to ask differently."""
    if not found:
        return ('没找到「' + str(what)[:40] + '」这样的动作。换个说法再说说：手在做什么、身体在做什么；'
                '也可以只说类别：' + '、'.join(KINDS) + '。')
    lines = ['按「' + str(what)[:40] + '」找到 ' + str(len(found)) + ' 个（最多回 ' + str(MOST) + ' 个）：']
    lines += ['- ' + item['name'] + '：' + item['about'] + '（' + item['kind'] + '）' for item in found]
    lines.append('要用哪一个，就把名字原样填进 home_act。')
    return '\n'.join(lines)


def refusal(name, only=None):
    """A name she got wrong, said back with the few it could have been; never the whole list, never picked for her."""
    picked = suggest(name, only=only)
    if picked:
        return ('错误：院子里没有这个动作。想说的是不是：' + '、'.join(picked) +
                '？名字要一字不差；也可以换个说法用 home_find 按意思查。')
    return '错误：院子里没有这个动作。名字要一字不差；想不起来名字，用 home_find 按意思查。'


def record_miss(folder, name, member=None):
    """The names she reaches for and does not have, one line each: what is missing from the library, over time."""
    if not folder or not str(name or '').strip():
        return
    line = json.dumps({'at': datetime.datetime.now().isoformat(timespec='seconds'), 'member': member,
                       'name': str(name)[:80]}, ensure_ascii=False)
    try:
        path = pathlib.Path(folder) / 'yard_motion_misses.jsonl'
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8') as file:
            file.write(line + '\n')
    except OSError:  # a log line is never worth losing the answer she is waiting for
        pass
