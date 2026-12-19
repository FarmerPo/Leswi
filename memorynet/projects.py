"""Project registration, selection and thread-local context."""
import contextlib
import json
import os
import pathlib
import uuid
from . import build
from . import lanes
from . import preview
from . import progress
from . import release

class ProjectsMixin:
    def project(self):
        """The project this round works on: fixed when its message or job came in (pinned), else the space's default
        for the next message. A later switch of the default never moves work already under way (roadmap 20)."""
        pinned = getattr(self._pin, 'folder', None)
        return pinned if pinned is not None else self.net._meta('project') or ''

    @contextlib.contextmanager
    def pinned(self, folder):
        old = getattr(self._pin, 'folder', None)
        self._pin.folder = folder
        try:
            yield folder
        finally:
            self._pin.folder = old

    def _in(self, folder, fn):
        """fn run in another thread, on the given project."""
        def run(*args, **kwargs):
            with self.pinned(folder):
                return fn(*args, **kwargs)
        return run

    def _carry(self, fn):
        """fn run in a pool thread, on the project this thread works on."""
        entries = self.task_entries.get()
        pinned = self._in(getattr(self._pin, 'folder', None), fn)

        def run(*args, **kwargs):
            with self._task_scope(entries):
                return pinned(*args, **kwargs)
        return run

    @staticmethod
    def project_key(folder):
        """One key per real folder: case and the way it was written do not make two projects."""
        if not folder:
            return ''
        try:
            return os.path.normcase(str(pathlib.Path(folder).resolve()))
        except OSError:
            return os.path.normcase(str(folder))

    def _scoped_holder(self, root):
        return next((key for key, files in self.file_claims.items()
                     if files is not None and self._same_root(self.claim_roots.get(key), root)), None)

    def _enter_writer(self, member, entry, root, quiet, scoped):
        owner = self._write_owner(member, entry)
        cancelled = self._cancel(member, entry)
        try:
            while True:
                with self.busy_lock:
                    if cancelled.is_set():
                        return None, {'error': RuntimeError('已停止，尚未开始动手。')}
                    if quiet and (self.release_pending or release.publishing(self.release_home)):
                        return None, {'publish_held': True}
                    holder = None if scoped else self._scoped_holder(root)
                    if holder is None:
                        same = {key for key in self.writers if key != owner
                                and self._same_root(self.writer_roots.get(key), root)}
                        for key in same:
                            self.writers[key].add(owner)
                            # Keep a peer's claim until the last overlapping checkpoint, even for short tasks.
                            if scoped and key in self.claim_activity and owner in self.claim_activity:
                                for a, b in ((key, owner), (owner, key)):
                                    self.claim_activity[a].setdefault('peer_files', set()).update(self.file_claims.get(b) or ())
                        self.writers[owner] = same
                        self.writer_roots[owner] = root
                        return same, None
                    self._show_write_wait(entry, self._claim_member(holder))
                cancelled.wait(0.1)
        finally:
            if entry is not None:
                with self.busy_lock:
                    if entry.pop('progress_waits', None) and entry.get('execution_id'):
                        progress.leave_queue(self.net, entry['execution_id'])

    def _discard_writer(self, owner, met):
        with self.busy_lock:
            if self.writers.get(owner) is met:
                self.writers.pop(owner)
                self.writer_roots.pop(owner, None)
                for other in self.writers.values():
                    other.discard(owner)

    def _discard_checkpoints(self, checkpoints):
        if checkpoints is not None and checkpoints.exception() is None:
            for state, _ in checkpoints.result().values():
                if state is not None:
                    _, _, _, met, _, owner, _ = state
                    self._discard_writer(owner, met)

    def projects(self):
        """The space's project list [{id, name, folder}]. A space bound before the list existed gets its one
        project listed the first time it is read; nothing else is rewritten."""
        with self.net.lock:
            try:
                listed = json.loads(self.net._meta('projects') or '[]')
            except ValueError:
                listed = []
            current = self.net._meta('project') or ''
            if current and not any(self.project_key(p['folder']) == self.project_key(current) for p in listed):
                listed.append({'id': uuid.uuid4().hex[:8], 'name': pathlib.Path(current).name or current, 'folder': current})
                self.net._set_meta('projects', json.dumps(listed, ensure_ascii=False))
            return listed

    def registered(self, folder):
        return bool(folder) and any(self.project_key(p['folder']) == self.project_key(folder) for p in self.projects())

    def find_project(self, which):
        """A listed project by id or folder; anything not on the list is refused, never bound on the fly."""
        for p in self.projects():
            if which in (p['id'], p['folder']) or (which and self.project_key(which) == self.project_key(p['folder'])):
                return p
        raise ValueError('这个项目不在本空间的项目清单里。')

    def add_project(self, folder, name=None):
        if self.in_life():
            raise ValueError('陪伴区不绑定项目；项目在工作空间里绑定。')
        folder = pathlib.Path(folder).resolve()
        if not folder.is_dir():
            raise ValueError('项目文件夹不存在：' + str(folder))
        if folder == self.net.folder.resolve() or self.net.folder.resolve().is_relative_to(folder):
            raise ValueError('不能把记忆容器所在的文件夹当作项目。')
        with self.net.lock:
            listed = self.projects()
            same = next((p for p in listed if self.project_key(p['folder']) == self.project_key(folder)), None)
            if same:
                return same
            entry = {'id': uuid.uuid4().hex[:8], 'name': (name or '').strip()[:40] or folder.name or str(folder),
                     'folder': str(folder)}
            listed.append(entry)
            self.net._set_meta('projects', json.dumps(listed, ensure_ascii=False))
            return entry

    def remove_project(self, which):
        """Off the list: later messages cannot pick it, and waiting work on it stops instead of starting. Records,
        checkpoints and the files themselves are kept."""
        with self.busy_lock, self.net.lock:
            gone = self.find_project(which)
            if self.project_key(gone['folder']) in self.claim_roots.values():
                raise RuntimeError('这个项目里还有成员正在改，等改完再移出清单。')
            listed = [p for p in self.projects() if p['id'] != gone['id']]
            self.net._set_meta('projects', json.dumps(listed, ensure_ascii=False))
            if self.project_key(self.net._meta('project') or '') == self.project_key(gone['folder']):
                self.net._set_meta('project', '')
            preview.stop(gone['folder'])
            return gone

    def choose_project(self, which):
        """The default for the next messages (the tag beside the input box)."""
        with self.net.lock:
            chosen = self.find_project(which)
            self.net._set_meta('project', chosen['folder'])
            return chosen

    def _named_project(self, which):
        """A listed project by the name, id or folder a member wrote in her structured request."""
        which = str(which or '').strip()
        for p in self.projects():
            if which.casefold() in (p['id'].casefold(), p['name'].casefold(), pathlib.Path(p['folder']).name.casefold()) \
                    or self.project_key(which) == self.project_key(p['folder']):
                return p
        return None

    def _take_switch(self, text):
        """-> (text, None | {'project': listed project, 'what': ''} | {'missing': name}): her <要动手> names another
        project than this round's. The block is taken out, so nothing starts here; the round asks the user."""
        m = build.REQUEST.search(text or '')
        if not m or self.in_life():
            return text, None
        try:
            value = json.loads(m.group(1))
        except ValueError:
            return text, None
        if not isinstance(value, dict) or not str(value.get('项目') or '').strip():
            return text, None
        target = self._named_project(value['项目'])
        if target and self.project_key(target['folder']) == self.project_key(self.project()):
            return text, None  # she named the project this round is on: an ordinary request
        rest = build.REQUEST.sub('', text).strip()
        if not target:
            return rest, {'missing': str(value['项目']).strip()[:40]}
        return rest, {'project': target, 'what': str(value.get('做什么') or '').strip()[:300],
                      'same_task': str(value.get('沿用') or '').strip()}

    def switch_work_note(self, member):
        """Offer references for another card in this lane, without changing the fixed system prompt."""
        user_id = (self._task_entry(member) or {}).get('since')
        if not self.switch_work or not user_id or not getattr(self.members.get(member), 'can_change_files', False):
            return ''
        lane, here = lanes.lane_of(self.net, user_id), self.project_key(self.project())
        with self.net.lock:
            oldest = self.net.db.execute("SELECT min(id) FROM (SELECT id FROM originals WHERE lane=? AND speaker='user' "
                                         'AND id<? ORDER BY id DESC LIMIT 4)', (lane, user_id)).fetchone()[0]
        with self.busy_lock:
            choices = [f'{rid} · {work["name"]} · {work["what"]}'
                       for rid, work in reversed(self.switch_work.items())
                       if work['user_id'] < user_id and work['lane'] == lane and work['folder'] != here
                       and (work['status'] == '安排' or (oldest is not None and work['user_id'] >= oldest))][:4]
        if not choices:
            return ''
        return ('\n\n[已有的切项目卡片]\n' + '\n'.join(choices)
                + '\n如果切项目后要做的仍是其中同一件事，在 <要动手> 的 JSON 里加「沿用」，值填那张卡的编号。'
                  '同一项目的新工作省略「沿用」。')

    def _offer_switch(self, member, switch, text, user_id, built=None):
        """The card: switch to the project she named. Nothing is changed in it before the click (answer_switch)."""
        if switch.get('missing'):
            self.on_event('notice', {'text': f"{self.label(member)} 觉得这件事是「{switch['missing']}」的，"
                                             '可它不在项目清单里，所以没有动手。要改的话先把它加进清单。'})
            return None
        here = self.project_key(self.project())
        cur = next((p['name'] for p in self.projects() if self.project_key(p['folder']) == here), '')
        rid = uuid.uuid4().hex[:10]
        project = switch['project']
        folder, lane = self.project_key(project['folder']), lanes.lane_of(self.net, user_id)
        request = {'id': rid, 'member': member, 'label': self.label(member), 'project': project['id'],
                   'name': project['name'], 'from': cur, 'what': switch.get('what') or '', 'text': text, 'user_id': user_id}
        with self.busy_lock:
            if request['what']:
                ref = switch.get('same_task')
                work = self.switch_work.get(ref)
                if work is None or (work['folder'], work['lane']) != (folder, lane):
                    ref = rid
                    self.switch_work[ref] = dict(folder=folder, lane=lane, user_id=user_id, name=request['name'],
                                                 what=request['what'], status='')
                request['task_id'] = ref
            self.switch_requests[rid] = request
        changed = sum(len(v) for v in ((built or {}).get('changes') or {}).values())
        if changed:  # she was told to touch nothing first; if she did, the user hears it and where to undo it
            self.on_event('notice', {'text': f'{self.label(member)} 这一轮已经在「{cur or "当前项目"}」里改了 {changed} 个文件，'
                                             '不想要的话可以在"改动列表"里退回那次。'})
        self.on_event('switch_request', {k: v for k, v in request.items() if k != 'text'})
        return rid

    def answer_switch(self, rid, accept):
        """切过去: the tag moves to her project, then her request goes on there as any other would (max permissions on:
        at once; off: the usual card). 不切: nothing is changed anywhere."""
        with self._holding_space():
            with self.busy_lock:
                request = self.switch_requests.pop(rid, None)
            if not request:
                raise KeyError('这个请求已经处理过了。')
            if not accept:
                return request
            target = self.choose_project(request['project'])  # off the list since: refused, nothing switched
            member = request['member']
            if request['what'] and getattr(self.members.get(member), 'can_change_files', False):
                with self.busy_lock, self.pinned(target['folder']):
                    work = self.switch_work[request['task_id']]
                    if work['status']:
                        self.on_event('notice', {'text': f'这件事已经{work["status"]}，没有重复派活。'})
                    else:
                        work['status'] = '安排'
                        try:
                            self._offer_build(member, request['what'], request['text'], request['user_id'], switch_task=work)
                        except Exception:
                            work['status'] = ''
                            raise
            return dict(request, chosen=target)

    def set_project(self, folder):
        """Kept for the old one-project way: binding a folder lists it and makes it the default; '' only clears
        the default (the list stays, so work under way keeps its project)."""
        if folder and self.in_life():
            raise ValueError('陪伴区不绑定项目；项目在工作空间里绑定。')
        if not folder:
            self.net._set_meta('project', '')
            return
        with self.net.lock:
            self.net._set_meta('project', self.add_project(folder)['folder'])
