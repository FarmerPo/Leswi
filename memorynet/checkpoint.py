"""Protecting a project while a member changes it (phase 4C).

Shadow checkpoints: a separate git store kept in MemoryNet's data folder, pointed at the project
as its work tree. The project folder itself is never touched (no .git added, and a project that
already uses git keeps its own history untouched). Without git, the project is still scanned
before and after so the user sees exactly what changed, but nothing can be rolled back.
"""
import hashlib
import os
import pathlib
import re
import subprocess
import threading
import time

from .paths import data_dir, find_git
# .test-tmp / .codex-test-tmp: members' test scratch folders; files vanish mid-checkpoint and break `git add`
SKIP_DIRS = {'.git', '.memorynet', '.godot', '.import', 'node_modules', '__pycache__', '.vs', 'Library', 'Temp', 'obj', 'bin',
             '.test-tmp', '.codex-test-tmp'}
MAX_FILE = 20 * 1024 * 1024  # larger files (asset packs, videos) are left out of checkpoints, and the user is told
RETRY_WAIT = 1.0  # seconds before retrying a failed `git add`; scratch files are usually gone by then
UNSAVED = 'unsaved:'  # commit-message marker listing files that could not be read into that checkpoint


_locks = {}
_locks_guard = threading.Lock()


def _store_lock(store):
    with _locks_guard:
        return _locks.setdefault(str(store).lower(), threading.RLock())


def scan(project):
    """Size and modification time of every file, skipping tool/cache folders."""
    project = pathlib.Path(project)
    out = {}
    for root, dirs, files in os.walk(project):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            p = pathlib.Path(root) / name
            try:
                st = p.stat()
            except OSError:
                continue
            out[p.relative_to(project).as_posix()] = (st.st_size, st.st_mtime_ns)
    return out


def diff(before, after):
    return {'added': sorted(set(after) - set(before)), 'deleted': sorted(set(before) - set(after)),
            'modified': sorted(n for n in set(before) & set(after) if before[n] != after[n])}


class Shadow:
    """A git store outside the project that records snapshots of it."""
    def __init__(self, project, git=None, store=None, scope=None):
        self.project = pathlib.Path(project).resolve()
        self.git = git or find_git()
        self.scope = scope
        identity = str(self.project) + ('\n' + scope if scope else '')
        key = hashlib.sha256(identity.lower().encode('utf-8')).hexdigest()[:16]
        self.store = pathlib.Path(store) if store else data_dir() / 'checkpoints' / key
        self.skipped = []
        self.unsaved = []

    @property
    def available(self):
        return bool(self.git)

    def _exec(self, *args, stdin=None):
        env = os.environ.copy()
        env.update(GIT_DIR=str(self.store), GIT_WORK_TREE=str(self.project), GIT_AUTHOR_NAME='MemoryNet', GIT_AUTHOR_EMAIL='memorynet@localhost',
                   GIT_COMMITTER_NAME='MemoryNet', GIT_COMMITTER_EMAIL='memorynet@localhost', GIT_TERMINAL_PROMPT='0')
        flags = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
        return subprocess.run([self.git, '-c', 'core.autocrlf=false', '-c', 'core.quotepath=false', *args], cwd=self.project, env=env,
                              input=stdin, capture_output=True, timeout=600, **flags)

    def _run(self, *args, check=True, stdin=None):
        r = self._exec(*args, stdin=stdin) if stdin is not None else self._exec(*args)
        if check and r.returncode:
            raise RuntimeError('git 存档点失败：' + r.stderr.decode('utf-8', 'replace')[-400:])
        return r.stdout.decode('utf-8', 'replace')

    def _too_big(self, names):
        out = []
        for n in names:
            try:
                if (self.project / n).stat().st_size > MAX_FILE:
                    out.append(n)
            except OSError:
                continue
        return out

    def _prepare(self):
        """Returns what git reports as changed since the last checkpoint (empty: nothing changed)."""
        if not (self.store / 'HEAD').exists():
            self.store.mkdir(parents=True, exist_ok=True)
            self._run('init', '-q')
        excludes = [d + '/' for d in sorted(SKIP_DIRS)]
        exclude = self.store / 'info' / 'exclude'
        (self.store / 'info').mkdir(exist_ok=True)
        try:
            old = exclude.read_text(encoding='utf-8')
        except OSError:
            old = ''
        def write(skipped):
            text = '\n'.join(excludes + ['/' + n for n in skipped]) + '\n'
            if text != old:
                exclude.write_text(text, encoding='utf-8')
            return text
        # Only files git reports as new or changed are measured, not the whole project on every checkpoint
        # (user decision 2026-11-02: chat rounds checkpoint before each answer). Large files skipped earlier stay
        # skipped while they are still large.
        kept = sorted(self._too_big(line[1:] for line in old.splitlines() if line.startswith('/')))
        written = write(kept)
        status = [e for e in self._run('status', '--porcelain', '-z', '--untracked-files=all', '--no-renames').split('\0') if e]
        self.skipped = sorted(set(kept) | set(self._too_big(e[3:] for e in status)))
        if self.skipped != kept:
            written = write(self.skipped)
        if [line for line in written.splitlines() if not line.startswith('/')] != [line for line in old.splitlines() if not line.startswith('/')]:
            # the skipped folders changed (or a new store): an older store may still track one; drop it from the index
            # (the files stay on disk). With the same list as last time this already ran.
            self._run('rm', '-r', '-q', '--cached', '--ignore-unmatch', '--', *[':(glob)**/' + d + '/**' for d in sorted(SKIP_DIRS)])
            return status or ['?']
        return status

    def _add(self):
        """Stage the whole project. Files can vanish or be locked mid-add (any member's test scratch, an open editor);
        retry once, then keep everything that can be staged and return the files that could not."""
        for attempt in range(2):
            r = self._exec('add', '-A', '.')
            if not r.returncode:
                return []
            if attempt == 0:
                time.sleep(RETRY_WAIT)
        r = self._exec('add', '-A', '--ignore-errors', '.')
        err = r.stderr.decode('utf-8', 'replace')
        failed = sorted(set(re.findall(r"unable to index file '(.+)'", err)))
        if r.returncode and not failed:
            raise RuntimeError('git 存档点失败：' + err[-400:])  # not a per-file problem: no partial checkpoint to offer
        return failed

    def snapshot(self, label):
        """Commit the project's current state into the shadow store; returns the commit id. Nothing changed since the
        last checkpoint: that one is returned instead of a new one (user decision 2026-11-02)."""
        with _store_lock(self.store):  # members chatting at once share one store; git allows one writer at a time
            if self.scope:
                target = self.project / self.scope
                if target.resolve() != target:
                    raise RuntimeError('确认过的文件路径已变，不再使用这份存档。')
                if not (self.store / 'HEAD').exists():
                    self.store.mkdir(parents=True, exist_ok=True)
                    self._run('init', '-q')
                if target.exists():
                    if not target.is_file() or target.stat().st_size > MAX_FILE:
                        raise RuntimeError('目标不是可完整存档的文件。')
                    self._run('--literal-pathspecs', 'add', '-f', '-A', '--', self.scope)
                else:
                    self._run('--literal-pathspecs', 'rm', '--cached', '--ignore-unmatch', '--', self.scope)
                self._run('commit', '-q', '--allow-empty', '-m', label)
                return self._run('rev-parse', 'HEAD').strip()
            if not self._prepare():  # git sees no change, staged or not: no add, no commit
                head = self._exec('rev-parse', '--verify', '-q', 'HEAD')
                if not head.returncode:
                    self.unsaved = []
                    return head.stdout.decode('utf-8', 'replace').strip()
            self.unsaved = self._add()
            message = label + ' ' + time.strftime('%Y-%m-%d %H:%M:%S')
            if self.unsaved:
                message += '\n\n' + UNSAVED + '\n' + '\n'.join(self.unsaved)
            self._run('commit', '-q', '--allow-empty', '-m', message)
            return self._run('rev-parse', 'HEAD').strip()

    def _unsaved_in(self, commit):
        body = self._run('log', '-1', '--format=%B', commit)
        _, found, names = body.partition(UNSAVED + '\n')
        return set(names.splitlines()) if found else set()

    def changes(self, before, after):
        out = {'added': [], 'deleted': [], 'modified': []}
        unsaved = self._unsaved_in(before)
        for line in self._run('diff', '--name-status', '--no-renames', before, after).splitlines():
            status, _, name = line.partition('\t')
            if SKIP_DIRS & set(name.split('/')[:-1]):
                continue  # untracked by a newer skip list: not the member's change, and rollback must not touch it
            if status[:1] == 'A' and name in unsaved:
                continue  # already there but unreadable at the first checkpoint: not new, and rollback must not delete it
            out[{'A': 'added', 'D': 'deleted'}.get(status[:1], 'modified')].append(name)
        return out

    def patch(self, before, after):
        """Review exactly the saved versions, with the same exclusions as the file summary."""
        changed = self.changes(before, after)
        names = [name for group in changed.values() for name in group]
        if not names:
            return ''
        return self._run('diff', '--no-color', '--no-ext-diff', '--no-textconv', '--no-renames', '--unified=3',
                         before, after, '--', *names)

    def changed_since(self, before, after):
        """The files of that change whose content is no longer what it left (changed again later, by anyone).
        Undoing it would overwrite that later work, so rollback is refused for them (roadmap 20)."""
        with _store_lock(self.store):
            changed = self.changes(before, after)
            later = [n for n in changed['deleted'] if (self.project / n).exists()]
            kept = [n for n in changed['added'] + changed['modified'] if (self.project / n).is_file()]
            later += [n for n in changed['added'] + changed['modified'] if n not in kept]
            if kept:
                tree = {}
                for entry in self._run('ls-tree', '-r', '-z', after).split('\0'):
                    meta, _, name = entry.partition('\t')
                    if name:
                        tree[name] = meta.split()[-1]
                # hashed as git would store them now, with the same filters as at the checkpoint
                now = self._run('hash-object', '--stdin-paths', stdin='\n'.join(kept).encode('utf-8') + b'\n').split()
                later += [n for n, h in zip(kept, now) if tree.get(n) != h]
            return sorted(later)

    def rollback(self, before, after):
        """Undo exactly what changed between the two snapshots; anything else is left alone. A file of that change
        changed again since is never overwritten: nothing is undone, and the files are named (roadmap 20)."""
        with _store_lock(self.store):
            if self.scope and (self.project / self.scope).resolve() != self.project / self.scope:
                raise RuntimeError('确认过的文件路径已变，不能退回。')
            later = self.changed_since(before, after)
            if later:
                raise RuntimeError('这些文件在这次改动之后又被改过，退回会盖掉后来的改动，所以没有退回：'
                                   + '、'.join(later[:10]) + (f' 等 {len(later)} 个' if len(later) > 10 else ''))
            changed = self.changes(before, after)
            for name in changed['added']:
                (self.project / name).unlink(missing_ok=True)
            restore = changed['modified'] + changed['deleted']
            if restore:
                self._run('checkout', before, '--', *restore)
            return changed
