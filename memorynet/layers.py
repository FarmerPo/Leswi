"""The prompt in three layers (user decision 2026-10-31: "醒来就记得这些东西"):

- base: what she knows when she wakes: who she is, her own page and the agreements that stay, her tools, then this
  round's own rules (the only part that changes with the kind of round);
- opening: where we are: Leswi's version and the home line, then the chapters and her note this round's question
  brought, then what the software says once (a notice, the work that ended since she last spoke), then the round's
  own task — least changeable first, so a service can reuse the longest opening (user 2026-11-23: "那个不变的放在
  最前面 最容易变的放后面"); a line said once and gone the next round goes after the memories, or it takes their
  prefix with it (Codex reviewed 2026-11-23);
- user: the user's line, and nothing after it.

A Layered prompt is still one plain text for logs and members without layers. For work rounds the host sends
only the base in the fixed instructions. The opening accompanies this turn, with the recent chat kept as
role messages on transports that support them.
"""
from dataclasses import dataclass
from typing import Callable


OWN = ('我：', '我（')  # how her own lines start once GroupChat.as_mine has turned her name into 我
USER_MARK = '[用户这次说]\n'  # only in the one-text form, where the user's line has to be told apart
USER_MARK_EN = '[Current user message]\n'
LIFE_PROMPT_BUDGET = 22000


@dataclass(frozen=True)
class Section:
    """One source in an ordered prompt layer. The separator follows any preceding content."""
    name: str
    source: Callable
    when: Callable | None = None
    separator: str = '\n\n'
    tag: bool = False


def render_sections(sections, context, *, spans=None):
    parts = []
    for section in sections:
        if section.when is None or section.when(context):
            text = section.source(context)
            if text:
                if parts:
                    parts.append(section.separator)
                if spans is not None and section.name in spans:
                    start = sum(map(len, parts))
                    spans[section.name] = (start, start + len(text))
                parts.append(text)
    return ''.join(parts)


@dataclass(frozen=True)
class PromptPatch:
    """A source applied at its existing point in the send path, after the main layers are built."""
    name: str
    operation: Callable
    source: Callable | None = None  # replacement uses its runtime arguments directly
    tag: bool = False
    measure: str = ''

    def apply(self, prompt, *args):
        changed = self.operation(prompt, self.source(*args)) if self.source else self.operation(prompt, *args)
        if self.measure and (parts := getattr(prompt, 'life_parts', None)) is not None and len(changed) > len(prompt):
            changed = changed._with(life_parts={**parts, self.measure: parts.get(self.measure, 0) + len(changed) - len(prompt)})
        return changed


class Traced(str):
    """A text with optional memory references carried alongside it for the developer view."""
    def __new__(cls, text, memory_trace=(), *, english=False):
        self = super().__new__(cls, text)
        self.memory_trace = memory_trace
        self.english = english
        return self


class RecentLine(str):
    """A recent-chat line with the host-owned ID of its original."""
    def __new__(cls, text, original, *, body=None):
        line = super().__new__(cls, text)
        line.original, line.body = original, body
        return line

    def replace(self, old, new, count=-1):
        return type(self)(super().replace(old, new, count), self.original, body=self.body)


class Truncated(RecentLine):
    """An original whose full text was not delivered."""


def memory_payload(text, trace, context):
    bookmarks = getattr(context, 'bookmark_groups', ())
    if not trace and not bookmarks:
        return text
    payload = Traced(text, trace)
    payload.bookmark_groups = bookmarks
    return payload


def trace_of(text):
    return getattr(text, 'memory_trace', ())


def trace_summary(source, found=False):
    scope = {'work': '工作', 'home': '家园', 'life': '陪伴区'}[source['scope']]
    if source.get('cross'):
        scope += '（换边带一句）'
    chapter_key, original_key = ('found', 'found_originals') if found else ('chapters', 'originals')
    refs = [f'第 {n} 章' for n in source.get(chapter_key, ())] + [f'原话 #{n}' for n in source.get(original_key, ())]
    return scope + '：' + ('、'.join(refs) if refs else '无章节或旧原话')


class Layered(Traced):
    """mark: what heads the last message in the one-text form; '' when it is not the user speaking (a companion
    reaching out by herself, or two companions talking). said: when the user said this line ("09:25"); it is then
    headed like every recent line, "用户（09:25）：…" (user 2026-11-02). The recent lines come without a heading of
    their own: each says who and when."""
    def __new__(cls, base, opening='', recent=(), user='', tail='', mark=USER_MARK, said='', memory_trace=(),
                *, claude_chat=False, delivery_span=None, bookmark_groups=(), separate_chat_context=False, work_context=False,
                project_spans=(), life_parts=None, english=False, forked=False, planning=False, sample_at=None, report_rules='', guarded_prefix=False,
                codex_prefix=None):
        recent = list(recent)
        if english and mark == USER_MARK:
            mark = USER_MARK_EN
        head = (f'User ({said}): ' if english else f'用户（{said}）：') if said and mark else ''
        history = '\n'.join(recent)
        context = (history, opening) if separate_chat_context and life_parts is not None else (opening, history)
        text = '\n\n'.join(p for p in (base, *context, report_rules, mark + head + user + tail) if p)
        self = super().__new__(cls, text, memory_trace)
        self.base, self.opening, self.recent, self.user, self.tail, self.mark = base, opening, recent, user, tail, mark
        self.truncated_originals = frozenset(line.original for line in recent if isinstance(line, Truncated))
        self.said, self.head = said, head
        self.claude_chat = claude_chat
        self.delivery_span = delivery_span
        self.bookmark_groups = bookmark_groups
        self.separate_chat_context = separate_chat_context
        self.work_context = work_context
        self.project_spans = project_spans
        self.sample_at, self.report_rules = sample_at, report_rules
        self.guarded_prefix, self.codex_prefix = guarded_prefix, codex_prefix
        self.forked = forked
        self.planning = planning
        self.life_parts = life_parts
        self.english = english
        return self

    def _with(self, **changes):
        fields = dict(base=self.base, opening=self.opening, recent=self.recent, user=self.user, tail=self.tail, mark=self.mark,
                      said=self.said, memory_trace=self.memory_trace, claude_chat=self.claude_chat,
                      delivery_span=self.delivery_span, bookmark_groups=self.bookmark_groups,
                      separate_chat_context=self.separate_chat_context, work_context=self.work_context,
                      project_spans=self.project_spans, life_parts=self.life_parts, english=self.english, forked=self.forked, planning=self.planning,
                      sample_at=self.sample_at, report_rules=self.report_rules,
                      guarded_prefix=self.guarded_prefix, codex_prefix=self.codex_prefix)
        fields.update(changes)
        return Layered(**fields)

    def sample_parts(self, text):
        # This boundary belongs to the host. A quoted task heading in a document is not a delimiter.
        if self.forked and self.sample_at is not None:
            suffix = self.tail[self.sample_at:]
            if suffix and len(text) > len(suffix) and text.endswith(suffix):
                return text[:-len(suffix)], suffix
        return text, ''

    def project_material(self):
        return {name: self.opening[start:end] for name, start, end in self.project_spans}

    def fit_life(self, size=len):
        """Remove oldest complete turns first. The current material and latest turn have priority over the budget."""
        if self.life_parts is None or size(self) <= LIFE_PROMPT_BUDGET:
            return self
        starts = [i for i, line in enumerate(self.recent) if line.startswith(('用户：', '用户（'))]
        # An initial fragment belongs to an older turn. Without a user line, keep at least the latest reply.
        cuts = [i for i in starts if i] if starts else range(1, len(self.recent))
        prompt = self
        for i in cuts:
            prompt = self._with(recent=self.recent[i:])
            if size(prompt) <= LIFE_PROMPT_BUDGET:
                break
        return prompt

    def fit_life_request(self, messages, opening_count, render, size):
        """Fit the input to one service request, retaining tool results appended by the same turn."""
        def rendered(prompt):
            return messages if prompt is self else render(prompt) + messages[opening_count:]
        prompt = self.fit_life(lambda candidate: size(rendered(candidate)))
        return prompt, rendered(prompt)

    def prompt_sizes(self, total=None, recent=None, plugins=0, schemas=0, tool_history=0):
        """Sizes of the disjoint text sections, in Unicode characters."""
        parts = {**self.life_parts, 'recent': len('\n'.join(self.recent)) if recent is None else recent,
                 'fetches': len(self.tail), 'schemas': schemas, 'tool_history': tool_history}
        parts['plugins'] = parts.get('plugins', 0) + plugins
        parts['other'] = (len(self) if total is None else total) - sum(parts.values())
        return {name: size for name, size in parts.items() if size}

    def wire_recent_size(self):
        lead, turns, last = self.turns()
        return len('\n'.join(lead)) + sum(len(text) for _, text in turns) + len(last) - len(self.message())

    def system(self, with_recent=True):
        """The system part: base and opening, and (for members without real turns) the last rounds as text."""
        recent = '\n'.join(self.recent) if with_recent else ''
        return '\n\n'.join(p for p in (self.base, self.opening, recent) if p)

    def message(self, with_recent=False):
        """The one message: the user's line (and, after a fetch, what she asked for). with_recent: the last rounds
        come first in it (a command line too short for them in the system part)."""
        if with_recent and self.recent:
            return '\n'.join(self.recent) + '\n\n' + (self.mark or '') + self.head + self.user + self.tail
        return self.head + self.user + self.tail

    def turns(self):
        """The recent chat as real turns: her own lines are hers (assistant), everyone else's are the other side
        (user), with names. -> (earlier lines that could not open a conversation, [(role, text)], last message)."""
        turns = []
        for line in self.recent:
            role = 'assistant' if line.startswith(OWN) else 'user'
            text = line.split('：', 1)[1] if role == 'assistant' and '：' in line else line
            if turns and turns[-1][0] == role:
                turns[-1] = (role, turns[-1][1] + '\n' + text)
            else:
                turns.append((role, text))
        lead = []
        while turns and turns[0][0] == 'assistant':  # a conversation opens with the other side
            lead.append('我：' + turns.pop(0)[1])
        last = self.message()
        if turns and turns[-1][0] == 'user':  # others spoke after her last word: one message, the user's line last
            user_label = '\nUser: ' if self.english else '\n用户：'
            last = turns.pop()[1] + (user_label if self.mark and not self.head else '\n') + last
        return lead, turns, last

    def wire_turns(self):
        """System text, history as real turns, current user text, and any late host context."""
        lead, turns, last = self.turns()
        if self.work_context or self.separate_chat_context:
            return self.base, turns, last, '\n\n'.join(filter(None, (self.opening, '\n'.join(lead))))
        opening = self.system(with_recent=False) + ('\n\n' + '\n'.join(lead) if lead else '')
        return opening, turns, last, ''

    def cli_parts(self):
        """The same fixed and per-turn material for a CLI that accepts one user message."""
        if not (self.work_context or self.separate_chat_context):
            return self.system(), self.message()
        material = ('[This round’s material]\n' if self.english else '[本轮材料]\n') + self.opening if self.opening else ''
        history = ('[Recent chat]\n' if self.english else '[最近对话]\n') + '\n'.join(self.recent) if self.recent else ''
        parts = (history, material) if self.life_parts is not None else (material, history)
        # Keep the user's request last on the initial CLI turn. Later tool results follow it.
        if self.planning:
            return self.base, '\n\n'.join(filter(None, (*parts, self.tail.lstrip('\n'), self.mark + self.head + self.user)))
        return self.base, '\n\n'.join(filter(None, (*parts, self.mark + self.message())))


def extend(prompt, extra):
    """prompt + extra (what a fetch brought back) after the user's line."""
    if not extra:
        return prompt
    if isinstance(prompt, Layered):
        return prompt._with(tail=prompt.tail + extra)
    text = prompt + extra
    return Traced(text, prompt.memory_trace, english=prompt.english) if isinstance(prompt, Traced) else text


def add_base(prompt, text):
    """A line more in what she knows (a tool, an instruction for this kind of round)."""
    if not text:
        return prompt
    if isinstance(prompt, Layered):
        return prompt._with(base=prompt.base + text)
    return extend(prompt, text)


def add_opening(prompt, text):
    if not text:
        return prompt
    if isinstance(prompt, Layered):
        if prompt.forked or prompt.planning:
            # Once the common context is frozen, paths and other per-execution material follow the task.
            return extend(prompt, '\n\n' + text.lstrip('\n'))
        return prompt._with(opening=(prompt.opening + text) if prompt.opening else text.lstrip('\n'))
    return extend(prompt, text)


def add_delivery_folder(prompt, instruction, project):
    if not project and isinstance(prompt, Layered) and prompt.claude_chat and not prompt.work_context:
        return extend(prompt, '\n\n' + instruction)
    return add_opening(prompt, '\n' + instruction)


def replace(prompt, old, new):
    if isinstance(prompt, Layered):
        opening = prompt.opening.replace(old, new)
        return prompt._with(base=prompt.base.replace(old, new), opening=opening,
                            delivery_span=prompt.delivery_span if opening == prompt.opening else None,
                            project_spans=prompt.project_spans if opening == prompt.opening else (),
                            recent=[r.replace(old, new) for r in prompt.recent], user=prompt.user.replace(old, new),
                            sample_at=None if prompt.sample_at is None else len(prompt.tail[:prompt.sample_at].replace(old, new)),
                            tail=prompt.tail.replace(old, new))
    return prompt.replace(old, new)
