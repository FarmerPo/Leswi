"""How a message is answered: single, separate, discussion, team planning, rollcall or summary.

In 自动, explicit addressing and ordinary follow-ups keep their recipients. The local model reads the request to
choose how to reply when a new route is needed (user decision 2026-12-07).
User decisions 2026-10-28: who a message is for comes first and is decided in a fixed order, the same for any number of
members: named at the start > called in the middle > "大家" > the member the user has been talking to > the window.
User decision 2026-11-19: in every mode, a message that @s no one new goes on to the member the user has been talking to
a bare name does not end it there. "大家", "你们俩", ✕ or a new window mode do, and so does "商量一下" in a
合作讨论 window. Named participants in a new discussion go directly in, and a lone @ is a conversation with one member.
User decision 2026-11-03 19:56: explicit window modes win over words like "各自 / 商量".
"动手 / 修" words never decide who gets a message (build.py decides only whether files may change).
"""
import json
import re

from . import prompt_locale
from .tags import outside_code

# Shortcuts kept by the explicit free and discussion windows.
FREE_ROLLCALL = re.compile(r'\s*(?:现在|请问|嘿|嗨|hi|hello)?[，,\s]*(?:都有谁在|谁在|有人在吗|大家在吗|你们都在吗|都在吗|全体报到|大家报个到|报个到|'
                      r'大家打个招呼|大家好|who(?:\'s| is) (?:here|around|online)|(?:is )?any(?:one|body) (?:here|there|around)|(?:is )?everyone here|'
                      r'roll ?call|(?:hi|hello|hey) (?:all|everyone|everybody))[？?！!。~.\s]*', re.I)
DISCUSS_GROUP = re.compile(r'商量(?:好|一下|出)|统一(?:一下)?(?:答复|意见|回答|结论|口径)|一起(?:研究|商量|定|想想?|讨论出|拿个?主意)|'
                   r'共同(?:研究|决定|形成|讨论)|合作(?:给|出|研究|想|定)|合计一下|达成一致|讨论出(?:一个)?结论|给我一个(?:统一|共同)|'
                   r'\bdiscuss (?:it |this |that )?(?:together|among yourselves)|\breach (?:an? )?(?:agreement|consensus)|'
                   r'\bagree on (?:an? |one )?(?:answer|plan|conclusion)|\b(?:joint|unified|single agreed) answer|\bwork it out together', re.I)
# "然后大家都去看看我跟 Claude 做的事 / 大家觉得 GPT 说得对吗": spoken to everyone, the names in it are only the topic
# (found in real use: the name won and only Claude answered). Only where it addresses the group: at the start of a
# clause or after 请 / 然后 / 听听…; "GPT 说大家都同意了" reports what someone said and is not a call.
EVERYONE = re.compile(r'(?:^|[，,。！!？?；;：:\s]|然后|那|好|请|麻烦|辛苦|听听|问问)\s*'
                      r'(?:大家|你们(?![俩两二三]|这|那)|所有人|全员|各位|诸位|everyone\b|all of you\b|'
                      r'each of you\b|you all\b|everybody\b)', re.I)
# "你们俩说说 / 你们几个看看": more than the one member being talked to, though not said to whom exactly; it ends talking
# to one member and goes by the window's mode (found 2026-10-28: it went on to Codex alone, so a following
# "Claude 不对" could not be put on Claude's own history).
PLURAL = re.compile(r'你(?:们)?(?:俩|两个|两位|二位|几个|几位)|\b(?:you two|both of you)\b', re.I)
PAIR = re.compile(r'你(?:们)?(?:俩|两个|两位|二位)|\b(?:you two|both of you)\b', re.I)
# No member names here: a name at the start is already taken off by the caller's addressing (found 2026-10-28:
# the names were written in and DeepSeek was missing). Any short word before a separator is skipped instead.
FREE_SUMMARY = re.compile(r'^\s*(?:@?[^\s，,:：]{1,16}[，,:：\s]+)?(?:请|帮我|那|好，?|(?:please|can you|could you)\s+)?(?:总结一下|总结下|汇总一下|统一一下|归纳一下|总结|summari[sz]e|sum (?:it |this )?up|recap)[\s，,。!！.]*'
                     r'(?:吧|你们的|刚才的|上面的|大家的|(?:it|this|that|everything|the (?:last )?round|what (?:you |everyone )?(?:all |both )?said|your answers)\b)?.{0,12}$', re.I)
# A name in the middle is only the topic ("我跟 claude 做的事"), unless the user calls that member with it
# ("让 Codex 改一下 / 问问 GPT 和 DeepSeek"). User decision 2026-10-28: who a message is for is the core of the group.
# In a 合作 window such a call only picks who leads (see plan()); @ is what asks one member alone there.
CALL = r'(?:让|请|叫|喊|问问|问一下|麻烦|拜托|交给|\b(?:ask|let|tell)\s+|\b(?:hand|pass)\s+(?:it\s+)?(?:over\s+)?to\s+)\s*'
JOINER = r'\s*(?:和|跟|与|还有|以及|、|,|，|/|&|\band\b)\s*'
# "别让 Codex 改 / Don't ask Claude yet" says who is not to be asked (Codex review 2026-12-06).
NOT_CALL = re.compile(r"(?:别|不要|不用|先别|先不要|不必|没|(?<!要)不|\b(?:don['’]?t|do not|dont|never|no need to))\s*$", re.I)
# Words never make a message a drawing (user decision 2026-11-10, architecture step E: only @ and the window decide).
# Every rule that guessed a picture from "画 / 生成 / 头像" took messages from the one asked (found 2026-10-28,
# 10-29, 11-06, 11-10), and each fix was one more exception. The one asked judges herself and asks to draw with
# the 画图 skill (a card the user answers); a drawing round starts only from that card.
NEW_DRAWING = re.compile(r'新画|另外画|换一个|画个别的|重新开始画|新的一张|另一张新的')
# The user saying the last call was wrong (recorded as a misjudgement, see GroupChat.misjudges)
NOT_CORRECTION = re.compile(r"这不是纠正|不是在纠正|我没说你错|不是说你错|没有纠正|\b(?:that wasn'?t a correction|i'?m not correcting you|you weren'?t wrong)\b", re.I)
MODES = {'auto': '自动', 'free': '自由', 'discuss': '合作讨论', 'team': '团队任务'}
# One line each, beside the mode above the input box (user 2026-11-19: new users did not know what the names meant)
MODE_HINTS = {'free': '没点名时，勾选的成员各答一遍',
              'discuss': '先选成员，再轮流说，每位说一次', 'auto': '续聊直接接上，新分派由本机小模型判断回答方式',
              'team': '一位成员拆任务，你确认接力单后开工'}

AUTO_PROMPT = '''你是群聊调度员。根据用户本句真正要求的回复方式分类，只输出一个 JSON。中英混写同样处理。
{{"方式":"单人|各自|合作|团队任务|总结|报到","成员":["成员ID"],"明确要求派工":false}}
- 单人（默认）：一个人即可回答的请求，包括查已有卡、读文档并总结、询问别人说过的话。忽略引用、否定或转述的请求，以及用户说自己要做的事。
- 各自：现在明确要多位成员分别给出自己的回答。对全群说「你们各自」时列出所有成员。
- 合作：现在要多位成员互相商量后给一个答案。
- 团队任务：现在要新分工或分工卡（可等用户确认），包括只读任务、一个人做另一个人验收。此时填 "明确要求派工":true。
- 总结：只用于明确汇总上一轮多位成员的发言。总结报告等其他内容用单人。
- 报到：本句只问谁在场，或只和群体打招呼。
例：「我会分别测几个页面，日志在哪？」→ 单人；「派一个人读报告，再请另一位检查」→ 团队任务，明确要求派工 true。 英文请求也按同样规则分类：“Where is the old relay card?” → 单人；“Assign someone to read the report, then have someone else check the findings” → 团队任务，明确要求派工 true。
成员标识和名字：{members}。已点名：{addressed}。上一轮有多位回答：{has_last_round}。
只用合法 ID；汇总或分工选一位。最近聊天仅用于理解指代；「你俩」无法确定是哪两位时，成员留空。
最近聊天：
{context}
待分类的用户本句：{text}'''
_AUTO_WAYS = {'单人': 'single', '各自': 'separate', '合作': 'discuss', '团队任务': 'team',
              '总结': 'summary', '报到': 'rollcall'}
# A complete literal reply request explicitly rules out project tools; a clause inside a longer request does not.
LITERAL_REPLY = re.compile(r'(?:@[^\s，,：:]+[ \t，,：:]+)*只回复[ \t]*(?:「[^「」\r\n]+」|“[^“”\r\n]+”)[，,][ \t]*不要用工具[。.!！]?')


def brief(line, size=300):
    """A long message cut down for a judging model, keeping its start and its end: the question or the choices put to
    the user sit at the end (2026-11-26: "一起做了吧" answered two options cut off a 300-character head, so it was
    judged unclear and the edit refused)."""
    line = str(line)
    if len(line) <= size:
        return line
    head = size // 3
    return line[:head] + '……' + line[-(size - head):]


def name_hits(text, mentions):
    """Resolve each written name once to a stable member ID, not every matching alias."""
    hits = []
    for member, pattern in mentions.items():
        stable = re.compile(r'(?<![A-Za-z0-9_])' + re.escape(member) + r'(?![A-Za-z0-9_])', re.I)
        for hit in [*pattern.finditer(text), *stable.finditer(text)]:
            start, end = hit.span()
            if start == end:
                continue
            # Built-in patterns predate nickname word boundaries; don't match GPT inside ChatGPT.
            ascii_word = lambda c: c.isascii() and (c.isalnum() or c == '_')
            if ((start and ascii_word(text[start]) and ascii_word(text[start - 1])) or
                    (end < len(text) and ascii_word(text[end - 1]) and ascii_word(text[end]))):
                continue
            hits.append((start, end, member))
    out, end = [], 0
    for start in sorted({h[0] for h in hits}):
        if start < end:
            continue
        candidates = list(dict.fromkeys(h for h in hits if h[0] == start))
        longest = max(h[1] for h in candidates)
        candidates = [h for h in candidates if h[1] == longest]
        exact = [h for h in candidates if text[start:longest].casefold() == h[2].casefold()]
        candidates = exact or candidates
        if len(candidates) != 1:
            raise ValueError('这个名字对应多位成员，请使用成员标识点名：' + '、'.join(h[2] for h in candidates))
        out.append(candidates[0])
        end = longest
    return out


def called(text, mentions):
    """Members called in the middle of a message: "让 Codex 和 Claude 看看" -> both. mentions: {member: compiled name}.
    A name that is only talked about is not a call."""
    if not mentions:
        return []
    names = '|'.join(f'(?:{p.pattern}|{re.escape(m)})' for m, p in mentions.items())
    out = []
    resolved = name_hits(text, mentions)
    for hit in re.finditer(CALL + f'@?(?:{names})(?:{JOINER}@?(?:{names}))*', text, re.I):
        if NOT_CALL.search(text, 0, hit.start()):
            continue
        out += [m for start, end, m in resolved if hit.start() <= start and end <= hit.end()]
    return list(dict.fromkeys(out))


# Why a message went where it went, shown to the user under the message (user decision 2026-10-28: a guess must be visible).
REASONS = {'named': '你点了名', 'called': '你叫了', 'everyone': '你说了“大家”', 'continue': '接着刚才的对话',
           'continue_lead': '接着刚才的对话，没加 @ 的名字不换人',
           'window': '按窗口的回答方式', 'auto': '自动判断', 'rollcall': '打招呼', 'summary': '总结上一轮',
           'joint': '一起商量', 'separate': '各自回答', 'plural': '你说了“你们”',
           'discuss': '窗口是合作讨论，按选好的成员轮流说',
           'clarify': '你说了“你们俩”，没看出是哪两位',
           'team': '一人负责规划'}


def plan(text, mode, enabled, named, mentioned, has_last_round=False, model=None,
         joint_pool=None, talking_to=None, why=None, context=(), labels=None, at=(), allow_team=False,
         on_auto=None, english=False):
    """-> (way, members). way: single | separate | discuss | team | rollcall | summary | clarify.
    named: members addressed at the start; mentioned: members called in the middle (see called()).
    at: members written with @. A lone @ asks that member outside the discussion.
    talking_to: the member the user has been talking to alone (user decisions 2026-10-28, 2026-11-19: a message that
    @s no one new goes on to her, in every window mode).
    why: a list that gets the reason key."""
    def because(key, result):
        if why is not None:
            why.append(key)
        return result

    mode = 'discuss' if mode == 'joint' else mode
    people = list(at) or named or mentioned
    asked = 'named' if at or named else 'called'
    if mode == 'team':
        return because('named' if at else 'team', ('team', [synthesiser(enabled, at or [talking_to])] if enabled else []))
    if len(at) == 1:
        return because('named', ('single', list(at)))
    if mode == 'free' and FREE_ROLLCALL.fullmatch(text):
        return because('rollcall', ('rollcall', list(enabled)))
    if mode == 'free' and has_last_round and FREE_SUMMARY.match(text):
        return because('summary', ('summary', people[:1]))
    everyone = not (named or at) and EVERYONE.search(text) is not None
    if everyone:  # names in the middle are the topic, not the ones asked
        people = []
    plural = PLURAL.search(text) is not None
    if mode == 'auto':
        if talking_to in enabled and not (named or mentioned or at) and (
                not (everyone or plural) or LITERAL_REPLY.fullmatch(text)):
            return because('continue', ('single', [talking_to]))
        pair = not people and not everyone and PAIR.search(text) is not None
        decided = None
        if model is not None and (len(enabled) > 1 or allow_team or has_last_round or pair):
            if on_auto is not None:
                on_auto()
            decided = ask_model(text, enabled, model, context, labels, addressed=people,
                                has_last_round=has_last_round, group_addressed=everyone, english=english)
        if pair:
            if decided and decided[0] in ('separate', 'discuss') and len(decided[1]) == 2:
                return because('plural', decided)
            return because('clarify', ('clarify', []))
        if decided:
            way, members = decided
            if way == 'team' and allow_team and len(at) < 2:
                return because('named' if named else 'team', ('team', [synthesiser(enabled, named or members)]))
            if way == 'summary' and has_last_round and len(people) <= 1:
                return because('summary', ('summary', people or members))
            if way == 'rollcall' and not people:
                return because('rollcall', ('rollcall', list(enabled)))
            if way == 'discuss' and (len(people) != 1 or people[0] in members):
                participants = people if len(people) >= 2 else dict.fromkeys(
                    [*people, *(joint_pool or (enabled if everyone else members))])
                participants = [m for m in participants if m in enabled]
                if len(participants) >= 2:
                    return because('everyone' if everyone else asked if people else 'joint', (way, participants))
            if way == 'separate':
                if everyone:
                    return because('everyone', (way, list(enabled)))
                if len(people) >= 2:
                    return because(asked, (way, people))
                if not people:
                    return because('separate', decided)
            if way == 'single' and not (people or everyone):
                return because('auto', decided)
    if everyone:  # group addressing still ends the ongoing conversation in a free window
        return because('everyone', ('discuss', list(enabled if joint_pool is None else joint_pool))
                       if mode == 'discuss' else ('separate', list(enabled)))
    # "商量一下" in a discussion window ends talking to one, like "你们俩" (user 2026-11-19).
    together = mode == 'discuss' and DISCUSS_GROUP.search(text) is not None
    if people and mode == 'discuss':
        if len(people) == 1 and not at and talking_to in enabled and not plural and not together:
            return because('continue_lead', ('single', [talking_to]))
        return because(asked, ('discuss', people))
    if people:
        return because(asked, (('single' if len(people) == 1 else 'separate'), people))
    if talking_to in enabled and not plural and not together:
        return because('continue', ('single', [talking_to]))
    if mode == 'discuss':
        return because('discuss', ('discuss', list(enabled if joint_pool is None else joint_pool)))
    return because('plural' if plural else 'window', ('separate', list(enabled)))


def ask_model(text, enabled, model, context=(), labels=None, *, addressed=(), has_last_round=False, group_addressed=False, english=False):
    if callable(context):
        context = context()
    template = prompt_locale.AUTO if english else AUTO_PROMPT
    prompt = template.format(members=json.dumps({m: (labels or {}).get(m, m) for m in enabled}, ensure_ascii=False),
                                addressed=json.dumps(list(addressed), ensure_ascii=False),
                                has_last_round=(('yes' if has_last_round else 'no') if english else ('有' if has_last_round else '无')),
                                context='\n'.join(context) or ('(none)' if english else '（暂无）'), text=brief(text, 800))
    try:
        value = model.chat_json(prompt, max_tokens=100)
    except Exception:
        value = None
    if not isinstance(value, dict):
        return None
    said = str(value.get('方式', '')).strip()
    selected = value.get('成员')
    members = list(dict.fromkeys(m for m in selected if isinstance(m, str) and m in enabled)) if isinstance(selected, list) else []
    way = _AUTO_WAYS.get(said)
    if not way:
        return None
    if way == 'team' and group_addressed and value.get('明确要求派工') is not True:
        return None
    if way == 'rollcall':
        return way, list(enabled)
    if way in ('team', 'summary'):
        return way, members[:1]
    if way == 'single':
        return (way, members[:1]) if members else None
    return (way, members) if len(members) >= 2 else None


def team_how(ctx):
    def available(capability):
        return '、'.join(f'{m}（{ctx.chat.label(m)}）' for m, connector in ctx.chat.members.items()
                        if m in ctx.chat.enabled and getattr(connector, capability, False)) or '无'

    details = ctx.team or {}
    decisions = '\n'.join(details.get('decisions', ()))
    feedback = details.get('feedback', '')
    chinese = ('[团队任务] 你负责规划。需要用户决定时给可点击的选择卡，例如 '
            '<团队选择>{"问题":"用哪种语言？","选项":[{"标题":"中文","说明":"中文交付"},{"标题":"英文","说明":"英文交付"}]}</团队选择>。'
            '一轮只提交一个选择卡或一张接力单，等用户选完再出分工。给每项写清负责人、交付物、验收人和前置步骤，把用户选择写进交代。'
            '查资料、分析、讨论和汇总等无需改项目文件的步骤，写 "只读":true，省略文件认领，可在未选项目时执行。'
            '只读步骤的验收人只需能回答；文件步骤的验收人要能检查文件。'
            '要改的项目与当前选择不一致或目标不明时，用 <团队选择>{"项目":true}</团队选择> 向用户确认目录。'
            '标清哪些可并行，改同一批文件的步骤排好先后。项目里还没有、计划要建的文件，认领时同时写进两项，'
            '例如 {"文件":["说明.txt"],"新建":["说明.txt"]}；后一项如果也认领前一项新建的文件，同样要标。'
            '用上面的接力单写法提交整套计划，等用户点确认后由软件派发。'
            '这轮只规划，不改文件，不先交棒。')
    editors, reviewers = available("can_change_files"), available("can_run_commands")
    return (ctx.wording(chinese + f'\n可改文件成员：{editors}。可验收文件成员：{reviewers}。',
                        prompt_locale.TEAM + f'\nCan edit files: {editors}. Can review files: {reviewers}.')
            + (ctx.wording('\n[原任务]\n', '\n[Original task]\n') + details["brief"] if decisions or feedback else '')
            + (ctx.wording('\n[用户已决定]\n', '\n[User decisions]\n') + decisions if decisions else '')
            + (ctx.wording('\n[软件校验反馈]\n', '\n[Validation feedback]\n') + feedback if feedback else ''))


def synthesiser(members, named, preferred=('claude', 'gpt', 'codex')):
    """Who writes the agreed answer: the member the user addressed, else a fixed preference."""
    return next((m for m in named if m in members), None) or next((m for m in preferred if m in members), members[0])


_BASIS = outside_code(r'<依据>(.*?)</依据>', re.S)


def split_basis(reply):
    """The synthesiser's hidden basis: (shown text, {'title', 'reasons', 'rejected': [(plan, why)], 'risks', 'disagreements'})."""
    basis = {'title': '', 'conclusion': '', 'reasons': [], 'rejected': [], 'risks': [], 'disagreements': []}
    for raw in _BASIS.findall(reply):
        try:
            value = json.loads(raw.strip())
        except ValueError:
            continue
        if not isinstance(value, dict):
            continue
        basis['title'] = str(value.get('结论标题', '') or basis['title']).strip()[:40]
        if isinstance(value.get('结论'), str):
            basis['conclusion'] = value['结论'].strip()
        listed = lambda key: [str(x).strip()[:300] for x in (value.get(key) or []) if str(x).strip()] if isinstance(value.get(key), list) else []
        basis['reasons'] += listed('理由')
        basis['risks'] += listed('风险')
        basis['disagreements'] += listed('分歧')
        for item in value.get('否决') or []:
            if isinstance(item, dict) and str(item.get('方案', '')).strip():
                basis['rejected'].append((str(item['方案']).strip()[:120], str(item.get('原因', '')).strip()[:300]))
    return _BASIS.sub('', reply).strip(), basis


SUMMARY_SYNTH = ('[汇总上一轮] 用户请你汇总上一轮各成员的回答。\n'
                 '答复之后另起一段输出 <依据>{{"结论标题":"十五字以内","结论":"一两句完整结论，保留取舍和条件，不把成员建议写成用户决定","理由":[],"否决":[{{"方案":"","原因":""}}],"风险":[],"分歧":[]}}</依据>，不会显示给用户。\n'
                 '[上一轮各成员的回答]\n{drafts}')
DRAW_NOTE = ('[画图] 用户要你画图。用你的图片生成功能画；用户给了参考图就参考它们。'
             '画好后不用保存、复制或移动文件，也不要运行任何命令，宿主会自己取图。')
LIFE_DRAW_NOTE = DRAW_NOTE + '最后用一两句中文告诉用户画了什么；不要提文件和过程。'
_NUMBERS = {'一': 1, '两': 2, '二': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10, '几': 3}
# "画三张 / 来几张让我挑 / 出 4 版 / 画三种风格": several pictures at once. "画两只猫" is one picture with two cats.
_COUNT = re.compile(r'(?:画|来|出|抽|生成|做|多画|多来)\s*([一二两三四五六七八九十几]|\d+)\s*(?:张|幅|版|款|个版本|种)')
MAX_AT_ONCE = 4


def draw_count(text):
    """How many pictures to draw at the same time (1 to MAX_AT_ONCE)."""
    found = _COUNT.search(text)
    if not found:
        return 1
    n = _NUMBERS.get(found.group(1)) or int(found.group(1))
    return max(1, min(MAX_AT_ONCE, n))


def subject(text):
    """'画一张白色的龙，角向后弯' -> '白色的龙，角向后弯' (a short name for a drawing)."""
    text = re.sub(r'^\s*(?:@?\w+[，,:：\s]+)?(?:请|帮我|给我)?(?:再)?(?:画|生成|做|设计)(?:一|几|两|个|张|幅|只|条|头|位|款|套|组|下)*', '', text.strip())
    return text.strip(' ，,。') or '一张图'


DISCUSS_HOW = ('[讨论] 这是合作讨论。说完软件会自动请下一位成员看大家的原话接着说，'
               '各说一次后停下问用户。本轮不改文件。'
               '用户可在同一附栏 @ 对应成员并交代任务，无需切换模式。实际写入按项目权限检查。'
               '不要写 <交给>，也不要 @用户，那样讨论会提前停下。'
               '觉得已经可以结束了，就在回复最后单独写 <讨论结束/>，只认这个标记。')


ROLLCALL_NOTE = '[报到] 这是群体招呼，各成员分别回应。'
# User 2026-12-10 (起点/回复排版.md): work chat only; companion and draw prompts stay without it.
REPLY_FLOW = ('有先后、有分支的事可以写简单的 Mermaid 流程图（```mermaid，flowchart TD 或 LR），'
              'Leswi 会画成卡片加箭头；节点文字可用 <br> 分出一行灰色说明。')
REPLY_LAYOUT = ('回复内容分成三块以上时，用 `##` 标题；比较三项以上时，用表格；一两句能说完的，直接说。'
                '跟用户说话少贴文件路径，交审和交接时除外。')
