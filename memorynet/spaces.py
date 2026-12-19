"""Memory spaces (ROADMAP 2): each space has its own memory net and its own chat history.

User decisions: a new space starts completely empty; the user switches spaces in the window.
The first space is the container that already existed (data_root/container), so nothing moves.
The list itself is plain, like the rest of the user's data (protect.py): spaces.json. The sealed spaces.mns of
versions before 2026-10-29 is read once if there is no spaces.json, and left as it was, so an older version the user
goes back to still opens.
"""
import json
import os
import pathlib
import threading
import time
import uuid

from .protect import data_protector

FIRST = {'id': 'default', 'name': '默认空间', 'folder': 'container'}


def _available(space):
    return space.get('kind') != 'life' or space.get('life') in ('single', 'group')


class Spaces:
    def __init__(self, root, protector=None, own_folders=False):
        self.root = pathlib.Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.protector = protector or data_protector()
        self.file = self.root / 'spaces.json'
        self.old_file = self.root / 'spaces.mns'  # sealed, from before 2026-10-29: read, never written
        # Every change of the list holds it: a rename and a removal both wrote spaces.tmp, and the first replace took
        # the other's temp file away (Codex review 2026-11-23).
        self.lock = threading.RLock()
        # A new work space gets its own project folder in 文档\Leswi when first opened (user 2026-12-06). Only the
        # real app turns it on, so a test never makes folders in the user's documents.
        self.own_folders = own_folders
        self.state = self._load()
        if not any(s['id'] == self.state['current'] for s in self.all()):
            self.state['current'] = self.last_work()
        if self.old_file.exists():
            self.ensure_index()

    def _load(self):
        if self.file.exists():
            state = json.loads(self.protector.open(self.file.read_bytes()).decode('utf-8'))
            state['spaces'].extend(state.pop('life_chats', []))
            life_current = state.pop('life_current', None)
            if any(s['id'] == life_current and s.get('life') for s in state['spaces']):
                state['current'] = life_current
            guide = state.get('guide') or {}
            if state['current'] == 'default' and guide.get('done') and guide.get('default_decision') == 'empty':
                target = guide.get('target')
                if any(s['id'] == target and s.get('life') == 'single' for s in state['spaces']):
                    state['current'] = target
            return state
        if self.old_file.exists():
            return json.loads(self.protector.open(self.old_file.read_bytes()).decode('utf-8'))
        state = {'current': FIRST['id'], 'spaces': [dict(FIRST, created=time.strftime('%Y-%m-%d %H:%M:%S'))]}
        if not (self.root / FIRST['folder']).exists():
            state['initial_default'] = True
        return state

    def ensure_index(self):
        """Keep the first-use marker before the first container exists and leave the sealed index intact."""
        with self.lock:
            if not self.file.exists():
                self._save()

    def _save(self):
        with self.lock:
            temp = self.file.with_suffix('.tmp')
            temp.write_bytes(self.protector.seal(json.dumps(self.saved_state(), ensure_ascii=False).encode('utf-8')))
            os.replace(temp, self.file)

    def saved_state(self):
        with self.lock:
            # Old releases seat every companion in a life space. Keep new chats out of the index they read.
            chats = [s for s in self.state['spaces'] if s.get('life') in ('single', 'group')]
            state = dict(self.state, spaces=[s for s in self.state['spaces'] if s not in chats])
            if chats:
                state['life_chats'] = chats
            if self.current().get('life') in ('single', 'group'):
                state['life_current'] = state['current']
                state['current'] = self.last_work()
            return state

    def all(self):
        # The retired shared room stays readable by older versions and exports, outside the live space list.
        return [dict(s) for s in self.state['spaces'] if _available(s)]

    def stored(self):
        """Every space on disk, including retired rooms, for portable.export_all."""
        return [dict(s) for s in self.state['spaces']]

    def get(self, space_id):
        found = next((s for s in self.state['spaces'] if s['id'] == space_id and _available(s)), None)
        if not found:
            raise KeyError('没有这个空间。')
        return dict(found)

    def current(self):
        return self.get(self.state['current'])

    def hidden_default(self):
        guide = self.guide()
        target = guide.get('target')
        return bool(guide.get('done') and guide.get('default_decision') == 'empty'
                    and any(s['id'] == target for s in self.lives()))

    def folder(self, space_id=None):
        return self.root / self.get(space_id or self.state['current'])['folder']

    def _clean(self, name):
        name = ' '.join(str(name or '').split())[:40]
        if not name:
            raise ValueError('空间名字不能为空。')
        if any(s['name'] == name and s.get('life') != 'single' for s in self.all()):
            raise ValueError('已经有叫这个名字的空间了。')
        return name

    def create(self, name, kind='work', *, life=None, members=(), excluded_work_members=(), creation=None):
        """A new, completely empty space. A life chat keeps its original roster."""
        if (kind == 'life' or life is not None) and (kind != 'life' or life not in ('single', 'group')
                                                    or any(not isinstance(m, str) or not m for m in members)
                                                    or len(set(members)) != len(members)
                                                    or (len(members) != 1 if life == 'single' else len(members) < 2)):
            raise ValueError('单聊需要一位陪伴成员，群聊需要至少两位不同的陪伴成员。')
        space_id = uuid.uuid4().hex[:12]
        with self.lock:
            space = {'id': space_id, 'name': str(name) if life == 'single' else self._clean(name),
                     'folder': ('life-chats/' if life else 'spaces/') + space_id,
                     'created': time.strftime('%Y-%m-%d %H:%M:%S'), 'kind': kind}
            if life:
                space.update(life=life, members=list(members))
            elif kind != 'life' and self.own_folders:
                space['needs_folder'] = True
            if excluded_work_members:
                space['excluded_work_members'] = list(excluded_work_members)
            self.state['spaces'].append(space)
            try:
                if creation is None:
                    self._save()
                else:
                    self.set_creation(dict(creation, target=space_id))
            except OSError:
                self.state['spaces'].pop()
                raise
        return dict(space)

    def lives(self):
        return [s for s in self.all() if s.get('kind') == 'life']

    def single_of(self, member):
        return next((s for s in self.lives() if s.get('life') == 'single' and s.get('members') == [member]), None)

    def ensure_single(self, member, label, *, creation=None):
        with self.lock:
            return self.single_of(member) or self.create(label, 'life', life='single', members=[member], creation=creation)

    def last_work(self):
        work = [s['id'] for s in self.work()]
        last = self.state.get('last_work')
        if self.hidden_default():
            work = [s for s in work if s != 'default'] or work
        return last if last in work else work[0]

    def last_life(self, companions, *, excluding=None, remember=True):
        chats = [s for s in self.lives() if s['id'] != excluding]
        singles = [s['id'] for m in companions for s in chats if s.get('life') == 'single' and s.get('members') == [m]]
        groups = [s['id'] for s in chats if s.get('life') == 'group']
        choices = singles + groups
        last = self.state.get('last_life') if remember else None
        return last if last in choices else next(iter(choices), None)

    def work(self):
        return [dict(s) for s in self.state['spaces'] if s.get('kind', 'work') != 'life']

    def linked_work(self):
        """Work spaces other spaces may look into. An isolated space (a test space, user decision 2026-10-31) is
        connected to nothing: not the life area, not another work space."""
        return [s for s in self.work() if not s.get('isolated')]

    def set_isolated(self, space_id, isolated=True):
        with self.lock:
            space = next(s for s in self.state['spaces'] if s['id'] == space_id)
            space['isolated'] = bool(isolated)
            self._save()
            return dict(space)

    def is_life(self, space_id=None):
        return self.get(space_id or self.state['current']).get('kind') == 'life'

    def guide(self):
        """Where the first-use guide stands (user 2026-11-28): {'step': 2..4, ...} while under way, {'done': True, ...}
        once finished, {} before it starts. Kept here so the restart that brings new members in goes on from there."""
        guide = dict(self.state.get('guide') or {})
        guide.pop('kept_life_guide', None)
        guide.pop('kept_life_creation', None)
        return guide

    def set_guide(self, guide):
        with self.lock:
            previous = self.state.get('guide')
            updated = dict(guide)
            # Preserve drafts held by earlier builds until the user resumes them.
            for key in ('kept_life_creation', 'kept_life_guide'):
                if not updated.setdefault(key, (previous or {}).get(key)):
                    updated.pop(key)
            self.state['guide'] = updated
            try:
                self._save()
            except OSError:
                if previous is None:
                    self.state.pop('guide', None)
                else:
                    self.state['guide'] = previous
                raise

    def creation(self):
        guide = self.state.get('guide') or {}
        current = guide.get('creation') or {}
        if current:
            return dict(current)
        kept = guide.get('kept_life_creation') or {}
        welcome = guide.get('kept_life_guide')
        if guide.get('step') and not guide.get('done'):
            return {} if welcome or guide.get('kind') == 'work' else dict(kept)
        if kept:
            restored = dict(kept)
            restored.pop('onboarding', None)
            if guide.get('done'):
                restored['deferred'] = True
            return restored
        if welcome:
            # Resume from the sidebar as a regular creation so work onboarding stays complete.
            return dict(welcome, kind='life', origin='default', deferred=True, legacy_life_guide=True)
        return {}

    def set_creation(self, creation):
        with self.lock:
            guide = dict(self.state.get('guide') or {})
            if not guide.get('creation') and self.creation():
                kept = guide.get('kept_life_creation')
                guide['kept_life_creation'] = None
                if not kept or kept.get('onboarding'):
                    guide['kept_life_guide'] = None
            if creation:
                guide['creation'] = creation
            else:
                guide.pop('creation', None)
            self.set_guide(guide)

    def restore_default(self):
        """The default work space hidden after the guide went to a life chat is shown again. It never had a project
        (that is why it was hidden), so it gets its folder like a new work space (Codex review 2026-12-06)."""
        with self.lock:
            if not self.hidden_default():
                return
            default = next(s for s in self.state['spaces'] if s['id'] == 'default')
            if self.own_folders:
                default['needs_folder'] = True
            try:
                self.set_guide(dict(self.guide(), default_decision='restored'))
            except OSError:
                default.pop('needs_folder', None)
                raise

    def folder_made(self, space_id, folder):
        """Kept until the folder is on the project list, so a break in between lists this one, not a second."""
        with self.lock:
            space = next((s for s in self.state['spaces'] if s['id'] == space_id), None)
            if space and space.get('made_folder') != folder:
                space['made_folder'] = folder
                self._save()

    def folder_given(self, space_id):
        """Not saved, the marks stay as they were, so the next opening tries again (Codex review 2026-12-06)."""
        with self.lock:
            space = next((s for s in self.state['spaces'] if s['id'] == space_id), None)
            kept = {k: space[k] for k in ('needs_folder', 'made_folder') if k in space} if space else {}
            if not kept:
                return
            for k in kept:
                space.pop(k)
            try:
                self._save()
            except OSError:
                space.update(kept)
                raise

    def rename(self, space_id, name):
        with self.lock:
            space = next((s for s in self.state['spaces'] if s['id'] == space_id and _available(s)), None)
            if not space:
                raise KeyError('没有这个空间。')
            if space['name'] != ' '.join(str(name or '').split())[:40]:
                space['name'] = self._clean(name)
                if space_id == 'default':
                    self.state['default_renamed'] = True
                self._save()
            return dict(space)

    def set_work_exclusions(self, member_ids):
        with self.lock:
            space = next(s for s in self.state['spaces'] if s['id'] == 'default')
            previous = space.get('excluded_work_members')
            if (previous or []) != member_ids:
                space['excluded_work_members'] = list(member_ids)
                try:
                    self._save()
                except OSError:
                    if previous is None:
                        space.pop('excluded_work_members')
                    else:
                        space['excluded_work_members'] = previous
                    raise

    def remove(self, space_id):
        """The user takes a space off the list (2026-11-17). Its folder is moved whole into removed/, never deleted,
        so a wrong pick can be brought back by hand. The caller closes it first; the first space and the last work
        space stay."""
        with self.lock:
            space = self.get(space_id)
            if space_id == FIRST['id']:
                raise ValueError('第一个空间不能删除，可以改名。')
            if space.get('kind') != 'life' and len(self.work()) <= 1:
                raise ValueError('至少要留一个工作空间。')
            if self.state['current'] == space_id:
                raise ValueError('先切到别的空间，再删除这个。')
            folder = self.root / space['folder']
            target = None
            if folder.exists():
                target = self.root / 'removed' / f"{space['id']}-{time.strftime('%Y%m%d-%H%M%S')}"
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(folder, target)
            before = self.state.copy()
            self.state['spaces'] = [s for s in self.state['spaces'] if s['id'] != space_id]
            for key in ('last_work', 'last_life'):
                if self.state.get(key) == space_id:
                    self.state.pop(key)
            try:
                self._save()
            except OSError:
                self.state = before
                if target is not None:
                    os.replace(target, folder)
                raise
            return space

    def set_current(self, space_id):
        with self.lock:
            space = self.get(space_id)
            key = 'last_life' if space.get('life') else 'last_work' if space.get('kind') != 'life' else None
            if self.state['current'] == space_id and (key is None or self.state.get(key) == space_id):
                return
            self.state['current'] = space_id
            if key:
                self.state[key] = space_id
            self._save()
