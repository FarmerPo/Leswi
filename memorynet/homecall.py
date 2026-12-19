"""A member woken at home answers with her own body (user 2026-11-07: the yard's characters stop being puppets).

She gets homenet's waking (one line, the caretaker's memory, what she meant to do, what is in front of her, why she was
woken) and decides herself: say something, do one of the yard's motions, take a good look, write down her plan (this
step, the next, how long until it: that is her alarm), or nothing at all. These are tools, like the memory tools
(memory_tools.py); the software only carries out what she chose and never picks a reaction for her. What she says and
does is told to the others as it happens (homenet.Home.happened), seen or heard as their place allows.
Movement and actions are submitted commands, completed only by a numbered page receipt.

The instructions never list the actions (user 2026-11-09): she asks for them in her own words (home_find, yardmotions.py),
and a name she got wrong comes back with the few it could have been, never with a look-alike done for her.

How she says "go and do this" and "wait this long" is hers too (B of the wake chain, WAKE_TERMS 11.1, 2026-11-09):
home_do submits one ordered little string of body steps for the backend to carry on (one step is a string of one), and
home_wait holds her for a time (sleeping is only a waiting in her own words, no type of its own; zero seconds is refused
on the spot).
One suspension at a time: a home round that has already sent something out reports the second request back instead.

One waking, one call (user 2026-11-10): she answers with one whole instruction; once the yard has taken it the round
ends, and what comes after it in the same answer is not run. Only what has its answer on the spot -- a refusal (a wrong
name, a place that is not there, a way of writing a call that was not understood), home_find or a memory lookup -- is given back to her
in the same round. Only what she says with home_say is heard and shown over her head; her other words are her thoughts.
"""
import json
import math
import re
import time

from . import homefocus, homegather, yardmotions
from .memory_tools import LOOKUPS
from .chapters import IDENTITY_HOW
from .homenet import PROMPT, EXPRESSIONS, FOCUS_WAKERS, call_wake
from .notes import INSTRUCTION as NOTES_HOW
from .tags import outside_code


# What a home round may run (groupchat's home_tool admits these). User 2026-11-10: home_go and home_act went into
# home_do (one step is a string of one); home_move is gone until the yard can move furniture (the page refused every one);
# home_wait waits a time only (no event ever woke anyone). home_say and home_plan since 11-10; home_look not yet.
ADMITTED = ('home_say', 'home_do', 'home_find', 'home_wait', 'home_plan', 'home_focus', 'home_invite',
            'home_answer') + LOOKUPS
# Said and done with on the spot, as home_say: nothing comes back to ask her about (homescene home_tool). home_answer
# that sets her body off ends the round as any home_do does.
SPOKEN = ('home_say', 'home_invite', 'home_answer')
# Each of these leaves one suspension behind, and there is one at a time: one of them a round (groupchat refuses a
# second one in the same home round rather than stopping the body she has just sent out). home_focus (11-14): her
# stretch of focus goes on after the round (homefocus.run).
SUSPEND_TOOLS = ('home_do', 'home_wait', 'home_plan', 'home_focus')
CALL = outside_code(r'<家中工具>(.*?)</家中工具>', re.S)
# What looks like a call she meant but is not one the software reads (11-10: DeepSeek's home_find came out as raw code
# over her head, and nothing was done): a tool's name or the block's tag left in her words.
LOOKS_LIKE_CALL = re.compile(r'\bhome_(?:say|act|find|go|move|do|wait|plan|look|invite|answer)\b|\bmemory_(?:search|open|originals)\b|</?家中工具>')
EXAMPLE = '<家中工具>{"name":"home_do","arguments":{"steps":[{"go":"客厅"}]}}</家中工具>'
UNREAD = ('错误：这段调用的写法没认出来，什么都没做（也没给别人看见）。照这样写，不要放进代码块：' + EXAMPLE +
          '。别把原来那段原样再发一次。')
THOUGHT = '（心里想）'  # her words at home that were not said aloud (home_say): kept as hers, never as "she said"


def unread(text):
    """Her words hold something written like a call that was not run: it is refused on the spot, not shown."""
    return bool(LOOKS_LIKE_CALL.search(str(text or '')))


def actions(path):
    """Read names from the same data-only motion library the yard loads, without another backend list.
    The base layer (standing, crouching, the ways of walking) is what she does underneath, not something she picks."""
    text = path.read_text(encoding='utf-8').split('export const MOTIONS = {', 1)[1]
    starts = [(m.group(1), m.end()) for m in re.finditer(r'^  (\w+)\s*:\s*\{', text, re.M)]
    picked = []
    for index, (name, at) in enumerate(starts):
        end = starts[index + 1][1] if index + 1 < len(starts) else len(text)
        if "layer: 'base'" in text[at:end]:
            continue
        picked.append(name)
    return picked


def instruction():
    """The home's own how-to: the same words every waking, so it goes first in her prompt (prompt caching reuses an
    unchanged beginning; user 2026-11-10). What a tool does, its arguments and when it fails -- one line each; the
    warnings that used to pile up here are said when she gets something wrong (the tool's answer), or kept by her."""
    return (PROMPT + '\n'
            '只有 home_say 会说出口，其余是心里话。先说再做，院子接下指令这轮就结束。做完、受阻、有人找或到点再醒。\n'
            '照例子写，别放进代码块。' + EXAMPLE + '\n' +
            '\n'.join(_line(t) for t in tools(())) + '\n'
            '翻记忆：memory_search 搜索、memory_open 打开、memory_originals 读原话；不填 scope 查自己的家，scope="work" 查工作网。只读，不自动搬运；编号只在所选网内有效。\n'
            '- ' + IDENTITY_HOW + '\n'
            '- ' + NOTES_HOW)


def _line(tool):
    """One tool in one line: name, what it does, its arguments with what each takes (from the same definition a native
    tool call would use, so the two never differ)."""
    props = tool['parameters']['properties']
    args = '、'.join(f'{k}（{v["description"]}）' for k, v in props.items())
    return f'- {tool["name"]} {tool["description"]}{args}。'


def _arg(kind, what, **more):
    return dict({'type': kind, 'description': what}, **more)


def tools(action_names=()):
    """The home tools, in the form a native tool call takes. The action names themselves are never listed
    here or in an error: she asks (home_find) and gets a few candidates back, never the whole library."""
    return [
        {'type': 'function', 'name': 'home_say', 'strict': False,
         'description': '开口。',
         'parameters': {'type': 'object', 'properties': {
             'text': _arg('string', '说的话'),
             'expression': _arg('string', '可选表情，同 home_do，不用另做动作', enum=list(EXPRESSIONS)),
             'to': _arg('string', '成员编号或 user。填“大家”叫醒身边听清的人，留空只让附近听见')}, 'required': ['text']}},
        {'type': 'function', 'name': 'home_do',  'strict': False,
         'description': '顺序做一步或多步，受阻就停。',
         'parameters': {'type': 'object', 'properties': {
             'steps': _arg('array', '数组，每步 {"go":地名、成员编号、user、某人的左边/右边或坐标(x,z)米} 或 {"act":动作名}。'
                           '可加 target 朝向人或物，双人动作填对方编号，到了由她决定接不接。可加 expression ' + '、'.join(EXPRESSIONS) +
                           '。也可编动作 {"act":"自创","keys":[{"t":0.4,"头歪":10},{"t":1,"右肩外":35}]}。'
                           '1到16帧，t 秒递增，最长8秒。角度用头点/转/歪、弯腰、腰转/歪、挺胸、左或右肩前/外/扭、肘弯/侧、手腕弯/转',
                           items={'type': 'object', 'properties': {'go': {'type': 'string'}, 'act': {'type': 'string'},
                                                                   'target': {'type': 'string'},
                                                                   'keys': {'type': 'array', 'items': {'type': 'object'}},
                                                                   'expression': {'type': 'string', 'enum': list(EXPRESSIONS)}}}),
             'minutes': _arg('number', '做完以后保持几分钟，可不填'),
             'intent': _arg('string', '你打算做什么，原话会留着'),
             'then': _arg('string', '醒来打算做什么，可不填')}, 'required': ['steps']}},
        {'type': 'function', 'name': 'home_find', 'strict': False,
         'description': '按意思查动作名，最多5个。',
         'parameters': {'type': 'object', 'properties': {'what': _arg('string', '想做什么，一两个词也行')},
                        'required': ['what']}},
        {'type': 'function', 'name': 'home_wait', 'strict': False,
         'description': '到点再醒，替换旧等待。',
         'parameters': {'type': 'object', 'properties': {
             'minutes': _arg('number', '大于零的分钟数'), 'intent': _arg('string', '在等什么'),
             'then': _arg('string', '醒来要做什么')}, 'required': ['minutes', 'intent', 'then']}},
        {'type': 'function', 'name': 'home_plan', 'strict': False,
         'description': '写下打算和闹钟，新的替换旧的。',
         'parameters': {'type': 'object', 'properties': {
             'step': _arg('string', '这一步做什么'), 'next': _arg('string', '下一步'),
             'after_minutes': _arg('number', '几分钟后叫醒你'),
             'focus': _arg('boolean', 'true 时专心，except 里的人能叫醒你；用户在院子里的广播也会叫醒你'),
             'except': _arg('array', '专心时能叫醒你的人，默认 user 和 world（天亮天黑）；用户碰你总会叫醒你',
                            items={'type': 'string'})}, 'required': ['step']}},
        {'type': 'function', 'name': 'home_focus', 'strict': False,
         'description': '专心做到你说停，笔记留在家里。先用 home_do 摆好姿势。',
         'parameters': {'type': 'object', 'properties': {
             'how': _arg('string', '读书、上网 或 想', enum=['读书', '上网', '想']),
             'about': _arg('string', '读什么、查什么或想什么'),
             'book': _arg('string', '读书时的书名，记得读到第几页；书架上有：' + homefocus.titles()),
             'interrupt': _arg('string', '可以打断、勿扰（仅用户碰你能打断），默认用户和天亮天黑可打断', enum=list(homefocus.GUARDS)),
             'continue': _arg('boolean', 'true 时接着做上次停在半路的那件，别的不用填')}, 'required': []}},
        {'type': 'function', 'name': 'home_invite', 'strict': False,
         'description': '发邀请，回话和到达会通知你。',
         'parameters': {'type': 'object', 'properties': {
             'who': _arg('array', '成员编号的列表，或写 大家（家里所有人）', items={'type': 'string'}),
             'what': _arg('string', '一起做什么'), 'where': _arg('string', '在哪，可不填：不填是你身边')},
                        'required': ['who', 'what']}},
        {'type': 'function', 'name': 'home_answer', 'strict': False,
         'description': '回邀请或双人动作，也可不回。',
         'parameters': {'type': 'object', 'properties': {
             'to': _arg('string', '回谁：对方的编号或 user'),
             'answer': _arg('string', '回邀请写 来、晚点来、不来、走开（答应过又要离开）；回动作写 接 或 不接',
                            enum=list(homegather.ANSWERS) + list(homegather.PAIR_ANSWERS)),
             'go': _arg('string', '来或走开时去哪，可不填：来 默认去邀请说的地方，没说就到对方身边')},
                        'required': ['to', 'answer']}},
    ]


class HomeRound:
    """One waking of one member: carries out her tool calls and keeps what the yard should show (self.out).
    suspended: this round left something for her to be woken by (a body string sent out, a wait, a plan), so the
    caller stops here instead of asking her again."""
    def __init__(self, home, member, actions, place=None, perceivers=None, replace=False):
        """replace: a home waking -- what she chooses now takes the place of a body still under way (it is stopped
        first, then this one follows by itself) instead of being refused (user 2026-11-10)."""
        self.home, self.member, self.actions = home, member, list(actions)
        self.place, self.perceivers = place, perceivers or (lambda: {})
        self.out, self.suspended, self.replace, self.focused = [], False, replace, False

    def run(self, name, arguments):
        try:
            args = json.loads(arguments or '{}') if isinstance(arguments, str) else dict(arguments or {})
        except (ValueError, TypeError):
            return '错误：参数不是 JSON。'
        if not isinstance(args, dict):
            return '错误：参数必须是 JSON 对象。'
        who = self.home.label(self.member)
        if name == 'home_say':
            text, to = str(args.get('text') or '').strip()[:300], str(args.get('to') or '').strip()
            if not text:
                return '错误：没有要说的话。'
            everyone = to in homegather.EVERYONE
            line = {'say': text, 'to': '' if everyone else to}
            if args.get('expression') in EXPRESSIONS:
                line['expression'] = args['expression']
            self.out.append(line)
            heard = (f'{who}对{self.home.label(to)}说：{text}' if to and not everyone else
                     f'{who}对大家说：{text}' if everyone else f'{who}说：{text}')
            # said to someone: it wakes her, as the user speaking to her does; said to no one: heard by who is near,
            # nobody woken; said to everyone: those who hear the words are woken, each as her own list says (11-14)
            perceivers = self.perceivers()
            woken = self.home.happened('addressed' if to and not everyone else 'say', self.member, heard,
                                       target='' if everyone else to, place=self.place, perceivers=perceivers)
            if everyone:
                woken = [m for m, how in perceivers.items() if how == '听清' and self.home._may_wake(m, self.member)]
            wake = getattr(self.home, 'wake', None)
            for member in woken or []:  # (Codex's review 11-10: the one she spoke to was told, never woken)
                if member not in (self.member, 'user') and wake is not None:
                    call_wake(wake, member, f'{who}在家里对{"大家" if everyone else "你"}说话', 0)
            return '说了。' if not everyone or '听清' in perceivers.values() else '说了，不过身边没有人听得清。'
        if name == 'home_find':
            what = str(args.get('what') or args.get('q') or args.get('action') or '').strip()[:60]
            if not what:
                return '错误：说说想做什么（手在做什么、身体在做什么），或者说一个类别。'
            return yardmotions.answer(what, yardmotions.find(what, only=self.actions))
        if name == 'home_do':
            raw = args.get('steps')
            if not isinstance(raw, list) or not raw:
                return ('错误：steps 至少要有一步，每一步是 {"go":地名} 或 {"act":动作名}。例如 '
                        '{"steps":[{"go":"客厅"},{"act":"坐下"}]}')
            steps = []
            for item in raw:
                if not isinstance(item, dict) or not ({'go', 'act'} & set(item)):
                    if isinstance(item, dict) and 'move' in item:
                        return '错误：院子现在还不能搬家具，这一串什么都没做。别的步骤可以去掉 move 再发。'
                    return '错误：每一步写成 {"go":地名} 或 {"act":动作名}，这一串什么都没做。'
                action = str(item.get('act') or '').strip() if 'act' in item else ''
                if action and action != '自创' and action not in self.actions:
                    yardmotions.record_miss(getattr(self.home, 'folder', None), action, self.member)
                    return yardmotions.refusal(action, only=self.actions)  # a wrong name submits nothing
                if action in homegather.PAIRS:  # two together (11-05): she goes first, the other decides
                    other = str(item.get('target') or '').strip()
                    if other not in homegather.present(self.home, self.member):
                        return (f'错误：{action}是两个人一起做的，target 写对方的编号（现在家里的：' +
                                ('、'.join(homegather.present(self.home, self.member)) or '没有别人') +
                                '）；这一串什么都没做。')
                steps.append(dict(item, act=action) if action else item)
            hold = args.get('minutes')
            if hold in (None, ''):
                hold = None
            else:
                try:
                    hold = None if isinstance(hold, bool) else float(hold)
                except (TypeError, ValueError):
                    hold = None
                if hold is None or not math.isfinite(hold) or hold <= 0:
                    return '错误：minutes 是做完以后保持多久，要填大于零的分钟数，比如 5；不保持就不填。'
            return self._submit_sequence(steps, str(args.get('intent') or '').strip()[:300],
                                         str(args.get('then') or '').strip()[:300], hold)
        if name == 'home_wait':
            intent, then = str(args.get('intent') or '').strip()[:300], str(args.get('then') or '').strip()[:300]
            if not intent or not then:
                return '错误：要写下你在等什么（intent），和醒来要做什么（then）。'
            minutes = args.get('minutes')
            # (user 2026-11-10: "等某件事" is gone -- nothing in the yard ever said such an event had come)
            if isinstance(minutes, bool):
                return '错误：minutes 要填分钟数，比如 5。'
            try:
                given = float(minutes)
            except (TypeError, ValueError):
                return '错误：minutes 要填大于零的分钟数，比如 5；现在只能等一段时间，不能等某件事。'
            if not math.isfinite(given) or given <= 0:
                # Zero seconds makes no suspension and wakes nobody to say so (WAKE_TERMS 3.3).
                return '错误：要等就填大于零的分钟数；零秒、负数或看不清的时长没有挂起，也没有叫醒。'
            at = time.time() + given * 60
            try:
                plan = self.home.wait(self.member, intent, then, at=at, replace=self.replace)
            except ValueError as exc:
                return '错误：' + str(exc)
            if plan.get('queued'):
                self.suspended = True  # taken: the wait starts once the old body has stopped (Codex's review 11-10)
                return '已交给院子：' + plan['message']
            if plan.get('cancellation_pending'):
                return '错误：' + plan['message']
            self.suspended = True
            return f'记下了：{given:g} 分钟后叫醒你，醒来要做的是「{then}」。原来的等待已经替换。'
        if name == 'home_plan':
            step = str(args.get('step') or '').strip()
            if not step:
                return '错误：这一步是空的。'
            try:
                after = float(args['after_minutes']) if args.get('after_minutes') not in (None, '') else None
            except (TypeError, ValueError):
                return '错误：多久以后要填分钟数。'
            focus = None
            if args.get('focus'):
                given = args.get('except') if isinstance(args.get('except'), list) else FOCUS_WAKERS
                focus = [str(w).strip() for w in given if str(w).strip()]
            try:
                self.home.plan(self.member, step, str(args.get('next') or '').strip(), after, focus=focus)
            except ValueError as exc:  # paused, stopped old body, or a time that cannot be kept: said, not hidden
                return '错误：' + str(exc)
            self.suspended = True
            return ('记下了' + (f'，{after:g} 分钟后叫醒你' if after else '') +
                    (f'；专心期间可叫醒你的是 {"、".join("天亮天黑" if w == "world" else self.home.label(w) for w in focus) or "闹钟"}；用户在院子里的广播也会叫醒你'
                     if focus is not None else '') + '。')
        if name == 'home_focus':
            try:
                told = homefocus.begin(self.home, self.member, args)
            except ValueError as exc:  # paused, a book not on the shelf, nothing to go on with: nothing started
                return '错误：' + str(exc)
            self.suspended = self.focused = True  # the stretch itself runs once this round is over
            return told
        if name == 'home_invite':
            try:
                invited, missing = homegather.invite(self.home, self.member, args.get('who'), args.get('what'),
                                                     args.get('where'))
            except ValueError as exc:
                return '错误：' + str(exc)
            return ('邀请发出去了：' + '、'.join(self.home.label(m) for m in invited) + '。来不来由她们自己定，回话和到了都会告诉你。' +
                    ('（' + '、'.join(missing) + ' 不在家里，没有邀请到）' if missing else ''))
        if name == 'home_answer':
            try:
                told, steps, about = homegather.answer(self.home, self.member, args.get('to'), args.get('answer'),
                                                       args.get('go'))
            except ValueError as exc:
                return '错误：' + str(exc)
            if not steps:
                return told
            done = self._submit_sequence(steps, f'回{self.home.label(str(args.get("to")))}：{args.get("answer")}', '',
                                         about=about)
            return (told + done) if not done.startswith('错误') else (
                done + ('（回话已经告诉对方了，只是身子没动；可以再用 home_do 走过去）' if told else ''))
        return '错误：没有这个工具：' + str(name)

    def _submit_sequence(self, steps, intent, then, hold=None, about=None):
        """A little string of body steps, carried on by the backend: one waking at its end, never one per step.
        hold: minutes she stays as the last step left her before she is woken (lie down, stay five minutes).
        about: what together it answers (homegather.answer), known by its steps when they end."""
        if about:
            homegather.expect(self.home, self.member, about, steps)
        try:
            plan = self.home.submit_sequence(self.member, steps, intent, then, hold_minutes=hold, replace=self.replace)
        except ValueError as exc:
            homegather.expect(self.home, self.member, None, steps)
            return '错误：' + str(exc)  # bad steps, paused or stale round: nothing is replaced
        if plan.get('queued'):
            self.suspended = True  # taken: it starts once the old body has stopped
            return '已交给院子：' + plan['message']
        if plan.get('cancellation_pending'):
            homegather.expect(self.home, self.member, None, steps)
            return '错误：' + plan['message']  # old body not confirmed stopped: no new string is established
        self.suspended = True
        self.out.append(plan['command'])
        return (f'已提交，编号 {plan["command"]["id"]}，一共 {len(steps)} 步；后端一步步接着做，'
                + (f'最后一步做完再过 {hold:g} 分钟叫醒你，' if hold else '最后一步做完才叫醒你一次，')
                + '中途出岔子会停下并说明做到哪里。')
