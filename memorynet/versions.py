"""Which model wrote each reply, and pinned model versions (user decision 2026-10-27).

- Every reply records its model (originals.model); the member is never told.
- A member's model can be pinned (pins.json); upgrading is then the user's call.
The handover for a model from another maker (samples of how she talked, re-reading her own replies, "不像你了") was
removed 2026-10-31 with the old card net: her own words come every round in the recent chat, marked as hers, and her
page and her notes are hers, whichever model reads them.
"""
import json
import pathlib
import re
import threading

def family(model):
    """'claude-opus-5-5' -> ('claude', 'opus'): the words of a model's name, without version numbers."""
    return tuple(t for t in re.split(r'[^a-z]+', str(model).lower()) if t and t not in ('v', 'latest', 'preview'))


# Which maker a model comes from, by any word in its name. OpenAI names do not all start with gpt (o3, codex-mini).
MAKERS = (('anthropic', re.compile(r'^(?:anthropic|claude|opus|sonnet|haiku|fable)$')),
          ('openai', re.compile(r'^(?:openai|gpt|chatgpt|codex|o\d+)$')),
          ('deepseek', re.compile(r'^deepseek$')))


def maker(model):
    """'gpt-6.1-sol' -> 'openai', 'us.anthropic.claude-opus-5-5' -> 'anthropic'; unknown: the first word of its name."""
    words = [w for w in re.split(r'[^a-z0-9]+', str(model).lower()) if w]
    for name, pattern in MAKERS:
        if any(pattern.match(w) for w in words):
            return name
    return (family(model) or ('',))[0]


def big_change(old, new):
    """Only a model from another maker is a big change; an upgrade from the same maker is not."""
    return maker(old) != maker(new)


class Pins:
    """Pinned model versions per member, per computer (the same choice in every space)."""
    def __init__(self, folder):
        self.file = pathlib.Path(folder) / 'pins.json'
        self.choices_file = pathlib.Path(folder) / 'model_choices.json'
        self.lock = threading.RLock()

    def choices(self):
        try:
            old = json.loads(self.file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            old = {}
        choices = {m: {'model': v, 'effort': ''} for m, v in old.items() if isinstance(v, str)}
        try:
            choices.update(json.loads(self.choices_file.read_text(encoding='utf-8')))
        except (OSError, ValueError):
            pass
        return choices

    def all(self):
        return {m: v['model'] for m, v in self.choices().items() if v['model']}

    def chosen(self, member):
        """The model the user explicitly chose for this member, or None when it is left on the channel default.
        A chosen model is a choice even when its name equals the channel default (e.g. a chosen DeepSeek Flash),
        which is what members.py uses to know not to switch the model automatically."""
        return self.all().get(member)

    def set(self, member, model, effort='', home_effort=None):
        """home_effort: her effort at home (user 2026-11-10), kept beside the work one; None leaves it as it was."""
        model = str(model or '').strip()[:80]
        with self.lock:
            choices = self.choices()
            kept = choices.get(member, {}).get('home_effort')
            choices[member] = {'model': model, 'effort': effort}
            if (kept if home_effort is None else home_effort) is not None:
                choices[member]['home_effort'] = kept if home_effort is None else home_effort
            self.file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.choices_file.with_suffix('.tmp')
            tmp.write_text(json.dumps(choices, ensure_ascii=False, indent=1), encoding='utf-8')
            tmp.replace(self.choices_file)
        return self.all()

    def clear(self, member):
        """Back to the channel default: a member that changed how she connects (members.py add_preset) may not have
        the old model or effort on the new way, so the old choice is dropped from both files."""
        with self.lock:
            for f in (self.file, self.choices_file):
                try:
                    data = json.loads(f.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    continue
                if isinstance(data, dict) and data.pop(member, None) is not None:
                    tmp = f.with_suffix('.tmp')
                    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
                    tmp.replace(f)
        return self.all()


def note_model(net, member, model):
    """Called with the model behind each answer. Returns None, or (old, new, big) when it changed.
    The version is recorded; the window may say so in developer mode."""
    model = str(model or '').strip()
    if not model:
        return None
    old = net._meta('model:' + member)
    net._set_meta('model:' + member, model)
    if not old or old == model:
        return None
    return old, model, big_change(old, model)


def seen_models(net, member, limit=5):
    with net.lock:
        return [dict(r) for r in net.db.execute(
            "SELECT model, count(*) AS replies, max(created) AS last FROM originals WHERE member=? AND model!='' "
            'GROUP BY model ORDER BY max(id) DESC LIMIT ?', (member, limit))]
