"""File claims, project changes, rollback and release."""
import contextlib
import json
import os
import pathlib
import shutil
import stat
import tempfile
import threading
import time
import uuid
from . import build, layers, preview, progress, release, worklog, prompt_locale as en
from .codex_guard import claude_command, literal_local_path
from .checkpoint import Shadow, diff, scan
from .paths import ORDINARY
from .review_tests import run as run_review_tests

RELEASE_STAGES = {'tests': '测试没通过', 'import': '新版本载入失败', 'verify': '文件核对失败',
                  'lock': '另一次发布还在进行', 'source': '不是源码文件夹', 'version': '版本号冲突',
                  'unstable': '复制源码时一直有文件在改', 'unfinished': '有改到一半的改动',
                  'builtin': '自带插件用不了'}

def _writable_again(func, path, error):
    """rmtree on Windows: read-only files (git objects in copied projects) are made writable and tried once more."""
    if isinstance(error, FileNotFoundError):
        return
    os.chmod(path, stat.S_IWRITE)
    func(path)


SCRATCH = 'scratch'  # under the app folder: one folder per execution, named by its id, removed when it ends
# (user 2026-11-16: a round's trials go there and Leswi removes them; guessing from file times what in the system temp
# folder is out of use was dropped -- nothing there says which task still needs a folder)


CLAIM_SCOPE = layers.PromptPatch('claim_scope', layers.add_opening, lambda files:
                                '\n[认领范围] 只改这些文件：' + '、'.join(files) + '。其他改动不会合回项目。')
READ_ONLY_FALLBACK = layers.PromptPatch('read_only_fallback', layers.add_opening, lambda why:
                                        f'\n[本轮只读] {why}，这一轮我只能看项目、不能改文件；用户要我改的话，我就说明这个原因。')
FREE_ROUND_POWER = layers.PromptPatch('free_round_power', layers.add_opening, lambda said: '\n' + said)


class ProjectGate:
    # Authorize and checkpoint at the first attempted project mutation.
    def __init__(self, chat, member, prompt):
        self.chat, self.member, self.prompt = chat, member, prompt
        self.project = chat.project()
        self.attachment_paths = ()
        self.cancelled = chat._cancel(member)
        self.entry = chat._task_entry(member)
        self.begin = chat._carry(chat._in(self.project, chat._begin_change))
        self.user_text = (self.entry or {}).get('project_text', '')
        self.lock = threading.RLock()
        self.state, self.on_start = None, None
        self.problem, self.closed = '', False
        self.report_blocked = progress.round_notice_reporter(chat, member, {}, 'tool_blocked')

    def claude_tool(self, hook, updated, *, managed=False):
        return self.report_denial(self._check_claude_tool(hook, updated, managed))

    def report_denial(self, reason):
        if reason and reason.startswith('已写入并核对存档：'):
            return reason + '。软件已完成这次写入，请继续后续任务。'
        if reason and not reason.startswith(('已停止。', '已在界面显示实际目标和写入确认卡')):
            causes = (('这轮没有明确的项目操作', '本轮没有可写的项目。'),
                      ('需要用户确认', '本轮缺少写入授权。'),
                      ('本轮只读', '本轮只有读取权限。'),
                      ('正在发布', '软件正在发布，项目暂时只读。'),
                      ('请填写可核对', '文件路径无法核对。'),
                      ('文件路径经过', '文件路径经过链接或重定向。'))
            detail = next((text for prefix, text in causes if reason.startswith(prefix)), '操作未通过项目检查或改前存档。')
            self.report_blocked('Leswi 拦截了工具调用。' + detail)
        return reason

    def _check_claude_tool(self, hook, updated, managed):
        if self.closed or self.cancelled.is_set():
            return '已停止。'
        if not isinstance(hook, dict) or not isinstance(inputs := hook.get('tool_input'), dict):
            return '没有收到可核对的工具参数。'
        tool = hook.get('tool_name')
        if tool in ('PowerShell', 'Bash'):
            reason, rewritten = claude_command(tool, inputs, self.project, cwd=hook.get('cwd'), attachments=self.attachment_paths,
                                               before_change=self, maximum=self._has_max_power, managed=managed,
                                               stopped=lambda: self.closed or self.cancelled.is_set())
            if rewritten:
                updated.update(inputs, command=rewritten)
            return reason
        if tool not in ('Write', 'Edit') or not (path := literal_local_path(inputs.get('file_path'))):
            return '请填写可核对的本地文件绝对路径。'
        try:
            target = path.resolve()
            if path != target:
                return '文件路径经过链接或重定向，请填写实际路径。'
            if self.project and target.is_relative_to(pathlib.Path(self.project).resolve()):
                return self()
            return self.chat._external_write(self, target, tool, inputs)
        except (OSError, RuntimeError, ValueError) as error:
            return '无法确认项目外的文件：' + str(error)

    def _has_max_power(self):
        return self.chat._can_use_write_gate(self.member)

    def confirm_computer_use(self, name, executable):
        confirm = getattr(self.chat, 'confirm_computer_use', None)  # the window asks the user, see web
        return bool(confirm) and not self.authorize() and confirm(self, name, executable) is True

    def authorize(self):
        with self.lock:
            if self.closed or self.cancelled.is_set():
                return '已停止。'
            if self.chat._project_readonly(self.member, self.entry):
                return '本轮只读，不能改项目文件。'
            if not self.project or not self.user_text:
                return '这轮没有明确的项目操作。需要动手时请先选择项目并说明要做什么。'
            # Maximum power is the user's go-ahead: the member decides herself whether this message needs changes
            # (user 2026-11-18 "开了最大权限你们直接做了"; 2026-11-28 a local model judging each message as
            # "not authorized" kept stopping work the user had already agreed to, so that judge was removed).
            if not self._has_max_power():
                return '需要用户确认。请按原有方式申请开工。'
            if not self.chat.registered(self.project):
                return '这轮没有明确的项目操作。原项目已移出本空间的项目清单。'
            return ''

    def __call__(self):
        return self.report_denial(self._before_change())

    def _before_change(self):
        with self.lock:
            if reason := self.authorize():
                return reason if self.closed or self.cancelled.is_set() else reason + ' 软件未因此登记确认卡，别让用户点卡。'
            if self.problem:
                return self.problem
            if self.state is None:
                self.state, problem = self.begin(self.member, self.prompt, self.user_text, True, True,
                                                 complete_checkpoint=True)
                if problem:
                    self.problem = str(problem.get('error') or '正在发布，暂时只能读项目。')
                    return self.problem
                if self.on_start and not self.cancelled.is_set():
                    self.on_start()
            return '已停止。' if self.cancelled.is_set() else ''

    def visible_reply(self, text):
        if not text or (self.entry or {}).get('external_approval'):
            return text
        shown = build.CARD_POINTER.sub('', text)
        return text if shown == text else shown.strip() or '这轮没有生成确认卡。'

    def finish(self, outcome):
        with self.lock:
            self.closed = True
            if self.state is not None:
                self.chat._end_change(self.state, outcome, True, problem=self.problem)


class ChangesMixin:
    run_review_tests = staticmethod(run_review_tests)

    def _project_readonly(self, member, entry=None, *, include_call=True):
        """Assigned access, optionally including the restriction on the model call itself."""
        entry = (self._task_entry(member) if entry is None else entry) or {}
        limited = entry.get('progress_kind') == 'review' and not self._can_use_write_gate(member)
        return bool(limited or entry.get('project_readonly') or entry.get('parallel_readonly')
                    or (include_call and entry.get('call_readonly')) or entry.get('project_action') in ('chat', 'read', 'unclear'))

    def _can_use_write_gate(self, member):
        connector = self.members[member]
        return (getattr(connector, 'can_change_files', False)
                and (getattr(connector, 'max_power', False) or self.power_of(member)))

    @contextlib.contextmanager
    def round_scratch(self, member):
        """This execution's own folder for trial files, removed (with _drop_copy's retries) when the round ends,
        stopped or failed. -> its path."""
        current = progress.CURRENT.get()
        eid = current[2] if current and current[:2] == (self.net, member) else uuid.uuid4().hex
        folder = pathlib.Path(self.root) / SCRATCH / eid
        folder.mkdir(parents=True, exist_ok=True)
        try:
            yield folder
        finally:
            self._drop_copy(str(folder))

    def _review_diff(self, row, checkpoint):
        note = '[本轮改动对比]\n审核下面存档之间的改动，交代写了「起点：」的长活另按纸条把最终成品和基准比一遍；只跑作者点名的测试，一轮、15 分钟以内，不另设计实验。问题分「必须修」和「记待办」，用户碰不到的问题记待办。\n'
        if row and row['chapter']:
            note += worklog.review_evidence(self.net, row['chapter'])
        if not row or not row['project'] or not checkpoint.get('before') or not checkpoint.get('after') or not checkpoint.get('git'):
            return note + '无法生成本轮逐行对比：执行记录缺少完整存档，请明确报告证据缺口。'
        try:
            scope = checkpoint.get('file_scope')
            patch = (Shadow(row['project'], scope=scope) if scope else Shadow(row['project'])).patch(
                checkpoint['before'], checkpoint['after'])
        except Exception as exc:
            return note + '无法生成本轮逐行对比：' + str(exc)
        if checkpoint.get('shared'):
            note += '同一时段还有成员改项目，这份对比可能包含她们的改动，不能全部算作作者所写。\n'
        return note + f"改动前：{checkpoint['before']}\n改动后：{checkpoint['after']}\n" + (patch or '两个存档之间没有文件变化。')

    def release_text(self, result, *, english=False):
        return en.release_notice(result, RELEASE_STAGES, english=english)

    def unfinished_build(self):
        """The last change round on the current project, if it did not finish and was not undone."""
        with self.net.lock:
            row = self.net.db.execute('SELECT * FROM builds WHERE project=? ORDER BY id DESC LIMIT 1', (self.project(),)).fetchone()
        return dict(row) if row and not row['ok'] and not row['rolled_back'] else None

    def _build(self, member, prompt, trigger):
        # Queued work just starts (the user can stop it) and the project is the one the round already picked; a member
        # who judges it is another listed project's says so (projects_note), which makes the switch card.
        entry = self._task_entry(member)
        owner = self._write_owner(member, entry)
        try:
            with self.busy_lock:
                files = self.file_claims.get(owner) if owner == member else self.file_claims[owner]
                if owner in self.claim_activity:
                    self.claim_activity[owner].update(worker=threading.current_thread(), updated=time.monotonic())
                if entry is not None:
                    started = time.time()
                    entry['build_progress'] = {'started': started, 'activity': '', 'updated': started,
                                               'lane': self._task_lane(entry)}
            if files is not None and getattr(prompt, 'forked', False):
                outcome = self._branch_change(member, prompt, trigger, files)
            elif files is not None:
                outcome = self._scoped_change(member, prompt, trigger, files)
            else:
                with self.merge_lock:
                    outcome = self._change(member, prompt, trigger)
        except Exception as exc:
            outcome = {'error': exc, 'prompt_chars': len(prompt), 'sent_chars': 0, 'fetches': 0, 'seconds': 0.0}
        finally:
            with self.busy_lock:
                if entry is not None:
                    entry.pop('build_progress', None)
            self._release_claim(member, entry)
        self._report_build(member, outcome)
        return outcome

    def _report_build(self, member, outcome):
        """Report observed changes, merge results and waits, including rounds stopped before calling a member."""
        record = outcome.get('build') or {}
        changes = outcome.get('work_changes', record.get('changes'))
        if record.get('problem') and 'work_changes' not in outcome:
            changes = None
        names = {'added': '新建', 'modified': '修改', 'deleted': '删除'}
        changed = '；'.join(names[k] + ' ' + '、'.join(v) for k, v in (changes or {}).items() if v)
        unmerged = outcome.get('unmerged_files')
        if outcome.get('direct_branch'):
            merge = '直接在项目中工作，无需合回'
        elif unmerged:
            merge = '未合回：' + '、'.join(unmerged)
        elif changes is None or record.get('problem'):
            merge = '合回情况未能核实'
        else:
            merge = '全部合回，未合回文件：无' if changed else '无需合回，未合回文件：无'
        waits = (self._task_entry(member) or {}).get('build_waits', [])
        status = '停止' if self._cancel(member).is_set() else '失败' if 'error' in outcome else '完成'
        shared = [self.label(m) for m in record.get('shared') or []]
        text = (f'{self.label(member)} 动手结果：{status}；'
                + (changed or ('没有文件改动' if changes is not None else '文件改动未能核实'))
                + '；' + merge + '；' + ('曾等待：' + '、'.join(waits) if waits else '未排队或等待前置任务')
                + ('；这段时间' + '、'.join(shared) + ' 也在改项目，上面列的改动可能包括她们的' if shared else '') + '。'
                + (self.mixed_with(record) if record.get('id') else ''))
        text_en = en.build_notice(self.label(member), changes, unmerged, record.get('problem'), status, waits, shared, direct=outcome.get('direct_branch'))
        self.keep_notice(text, member=member, english_text=text_en)
        self.on_event('notice', {'member': member, 'text': text, 'kept': True})

    def _scoped_change(self, member, prompt, trigger, files):
        """CLI tools write a private copy; only claimed files reach the bound project, under one checkpoint."""
        project = pathlib.Path(self.project())
        temp = tempfile.mkdtemp(prefix='leswi-build-')
        retained = False
        try:
            work = pathlib.Path(temp) / 'project'
            with self.merge_lock:
                shutil.copytree(project, work, ignore=shutil.ignore_patterns('.git', '.memorynet', '__pycache__'), symlinks=True)
                if any(p.is_symlink() or p.is_junction() for p in work.rglob('*')):
                    raise ValueError('项目含有链接目录或文件，不能安全创建独立副本；请改用全项目独占任务。')
                archives = project / '.memorynet' / 'unmerged-changes'
                if archives.is_dir():
                    if not archives.resolve().is_relative_to(project.resolve()) or archives.is_symlink() or archives.is_junction():
                        raise ValueError('未合回存档指向链接目录，不能安全复制。')
                    shutil.copytree(archives, work / '.memorynet' / 'unmerged-changes', symlinks=True)
                    if any(p.is_symlink() or p.is_junction() for p in (work / '.memorynet').rglob('*')):
                        raise ValueError('未合回存档含有链接，不能安全复制。')
                original = {p: (work / p).read_bytes() if (work / p).is_file() else None for p in files}
                copied_at = time.strftime('%Y-%m-%d %H:%M:%S')
            private_prompt = CLAIM_SCOPE.apply(build.in_copy(prompt, project, work), files)
            before = scan(work)
            merged, outcome = set(), None
            try:
                try:
                    outcome = self._timed(member, private_prompt, str(work))
                except Exception as exc:
                    outcome = {'error': exc, 'prompt_chars': len(prompt), 'sent_chars': 0, 'fetches': 0, 'seconds': 0.0}
                if 'error' in outcome or self._cancel(member).is_set():
                    if 'error' not in outcome:
                        outcome['error'] = RuntimeError('已停止，独立副本没有合回项目。')
                    return outcome
                with self.merge_lock:
                    # Check symlinks and external edits before copying anything back. A file someone else changed
                    # meanwhile is merged by line (user 2026-11-03: not the whole round thrown away); only one where
                    # both changed the same lines stays as it is in the project, and both are told.
                    mixed, clashed = {}, []
                    for p in files:
                        target, source = (project / p).resolve(), (work / p).resolve()
                        if not target.is_relative_to(project.resolve()) or not source.is_relative_to(work.resolve()):
                            raise ValueError('认领文件指向了项目外，改动没有合回：' + p)
                        if target.is_dir() or source.is_dir():
                            raise ValueError('认领文件变成了目录，改动没有合回：' + p)
                        current = target.read_bytes() if target.is_file() else None
                        if current == original[p]:
                            continue
                        mine = source.read_bytes() if source.is_file() else None
                        if mine == original[p] or mine == current:
                            mixed[p] = None  # she left it alone, or ended where the other did: the project keeps it
                            continue
                        merged_bytes = (build.merge_lines(original[p], mine, current)
                                        if None not in (original[p], mine, current) else None)
                        if merged_bytes is None:
                            clashed.append(p)
                        else:
                            mixed[p] = merged_bytes
                    def merge():
                        if self._cancel(member).is_set():
                            return dict(outcome, error=RuntimeError('已停止，独立副本没有合回项目。'))
                        for p in files:
                            source, target = work / p, project / p
                            if p in clashed:
                                continue
                            if p in mixed:
                                if mixed[p] is not None:
                                    target.write_bytes(mixed[p])
                                merged.add(p)
                            elif source.is_file():
                                target.parent.mkdir(parents=True, exist_ok=True)
                                shutil.copy2(source, target)
                                merged.add(p)
                            elif original[p] is not None:
                                target.unlink()
                                merged.add(p)
                        return outcome
                    outcome = self._change(member, prompt, trigger, action=merge, scoped=True)
                    if clashed and 'error' not in outcome:
                        self._tell_clash(member, clashed, copied_at)
                    return outcome
            except Exception as exc:
                outcome['error'] = exc
                return outcome
            finally:
                changes = diff(before, scan(work))
                unmerged = sorted({p for paths in changes.values() for p in paths} - merged)
                if outcome is not None:
                    outcome['work_changes'] = changes
                    outcome['unmerged_files'] = unmerged
                    worklog.host_result(self.net, outcome.get('work_chapter'),
                                        {'副本实际变化': changes, '已合回': sorted(merged), '未合回': unmerged})
                if unmerged:
                    try:
                        archive = self._archive_unmerged(work, original, unmerged, member)
                        if outcome is not None:
                            outcome['unmerged_archive'] = str(archive)
                            outcome['godot_sidecars'] = build.godot_sidecars(before, files, merged, changes, unmerged)
                        saved = '改动和对照材料已存档：' + str(archive)
                        saved_en = 'Changes and comparison files were archived at ' + str(archive)
                    except Exception as exc:
                        retained = True  # Never discard the only copy when archiving fails.
                        saved = f'存档失败（{exc}），独立副本已保留：{work}'
                        saved_en = f'Archiving failed ({exc}). The independent copy is at {work}'
                    text = f'{self.label(member)} 改了但未合回的文件：' + '、'.join(unmerged) + '。' + saved
                    text_en = f"{self.label(member)} changed these files without merging them: {', '.join(unmerged)}. {saved_en}"
                    self.keep_notice(text, 'notice', member, english_text=text_en)
                    self.on_event('notice', {'member': member, 'text': text})
        finally:
            preview.stop(pathlib.Path(temp) / 'project')
            if not retained:
                self._drop_copy(temp)

    def _archive_unmerged(self, work, original, files, member):
        """Keep delivered files, bases and project bytes outside the disposable copy."""
        import zipfile
        folder = pathlib.Path(self.project()) / '.memorynet' / 'unmerged-changes'
        if not folder.resolve().is_relative_to(pathlib.Path(self.project()).resolve()):
            raise ValueError('存档目录指向了项目外，保留独立副本。')
        folder.mkdir(parents=True, exist_ok=True)
        archive = folder / (uuid.uuid4().hex + '.zip')
        deleted = []
        with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as saved:
            for name in files:
                source = work / name
                if not source.resolve().is_relative_to(work.resolve()) or source.is_symlink():
                    raise ValueError('未合回文件含链接，保留独立副本：' + name)
                if source.is_file():
                    saved.write(source, 'files/' + name)
                else:
                    deleted.append(name)
                if original.get(name) is not None:
                    saved.writestr('base/' + name, original[name])
                current = pathlib.Path(self.project()) / name
                if current.is_file() and current.resolve().is_relative_to(pathlib.Path(self.project()).resolve()):
                    saved.write(current, 'project/' + name)
            saved.writestr('说明.json', json.dumps({'成员': member, '项目': self.project(), '文件': files,
                                                  '成员删除的文件': deleted}, ensure_ascii=False).encode('utf-8'))
        return archive

    def _tell_clash(self, member, files, since):
        """Claimed files she and someone else changed on the same lines: not merged, the project keeps the other
        change. Both are told (and the window), so neither thinks her work went in."""
        with self.net.lock:
            rows = self.net.db.execute('SELECT member, changes FROM builds WHERE project=? AND created>=? AND member<>?',
                                       (str(self.project()), since, member)).fetchall()
        others = []
        for row in rows:
            try:
                touched = {p for v in json.loads(row['changes'] or '{}').values() for p in v}
            except ValueError:
                continue
            if touched & set(files) and row['member'] not in others:
                others.append(row['member'])
        who = '、'.join(self.label(m) for m in others) if others else '别人'
        names = '、'.join(files)
        text = (f'{self.label(member)} 交回时，{names} 已被 {who} 改过，而且两边改到了同一处，这几份没有合并，'
                f'项目里留的是 {who} 的版本；{self.label(member)} 的其他文件照常合回了。请两位对一下，再由一位重新改这几处。')
        self.keep_notice(text, 'notice')
        self.on_event('notice', {'text': text, 'kept': True})  # kept above; the window must not keep it again
        for m in [member] + [o for o in others if o in self.members]:
            self.keep_notice(f'我改的 {names} 和别人改到了同一处，没有合回项目，要对一下再改。' if m == member else
                             f'{self.label(member)} 改的 {names} 和我的改动撞在同一处，项目里留的是我的版本，要和 {self.label(member)} 对一下。',
                             'notice', m,
                             english_text=(f"My changes to {', '.join(files)} conflicted and did not merge. Coordinate before editing again."
                                           if m == member else
                                           f"{self.label(member)} changed {', '.join(files)}, but our changes conflict and "
                                           f"the project kept my version. Coordinate with {self.label(member)} before editing again."))

    def _free_change(self, member, prompt, trigger, show=False, checkpoints=None):
        """A maximum-permission round writes in place. It waits for scoped copies of this project to finish."""
        project = self.project()
        def read_only(why):
            return self._timed(member, READ_ONLY_FALLBACK.apply(prompt, why), show=show, free=False)
        if checkpoints is None:
            with self.busy_lock:
                publishing = self.release_pending or release.publishing(self.release_home)
            if publishing:
                outcome = read_only('正在打包发布，聊天照常回答')
                outcome['project_held'] = True
                return outcome
        # With maximum permissions she works with her change model from the start (found 2026-11-06: a separate change
        # model first had to answer read-only, so every change took a second round).
        if checkpoints is None and not Shadow(project).available:
            return read_only('自动存档不可用')
        said = build.power_prompt(self.label(member), project)
        # once only (P3, 2026-11-10: her base already says it when she is not the round's builder; it came twice)
        power = prompt if said in str(prompt) else FREE_ROUND_POWER.apply(prompt, said)
        prepared = checkpoints.result()[member] if checkpoints is not None else None
        outcome = self._change(member, power, trigger, action=lambda: self._timed(member, power, project, show=show),
                               quiet=True, prepared=prepared)
        if outcome.get('publish_held'):
            outcome = read_only('正在打包发布，聊天照常回答')
            outcome['project_held'] = True
            return outcome
        if outcome.get('no_checkpoint'):
            return read_only('自动存档不可用' if outcome.get('no_git') else '改动前的存档没有建好')
        if outcome.get('build'):
            self._report_build(member, outcome)
        return outcome

    COPY_RETRY_SECONDS = (5, 30, 120)  # waits before trying again to remove a working copy that was still in use

    _leftover_lock = threading.Lock()

    def _drop_copy(self, temp, attempt=0):
        """Removes a scoped working copy; never raises. On Windows a stopped tool can hold files in it for a while
        (found 2026-10-30: WinError 32 after stopping Codex replaced the "已停止" result). What cannot be removed is
        written down, tried again a few times, and removed when Leswi opens next (_clear_leftovers)."""
        with contextlib.suppress(OSError):
            shutil.rmtree(temp, onexc=_writable_again)
        if not pathlib.Path(temp).exists():
            if attempt:
                self._leftovers(drop=temp)
            return True
        if not attempt:
            self._leftovers(add=temp)
        if attempt < len(self.COPY_RETRY_SECONDS):
            timer = threading.Timer(self.COPY_RETRY_SECONDS[attempt], self._drop_copy, (temp, attempt + 1))
            timer.daemon = True
            timer.start()
        return False

    def _leftovers(self, add=None, drop=None):
        """The working copies that could not be removed yet (a list of paths in the app folder)."""
        path = pathlib.Path(self.root) / 'leftover-copies.json'
        with self._leftover_lock:
            try:
                kept = json.loads(path.read_text(encoding='utf-8')) if path.exists() else []
            except (OSError, ValueError):
                kept = []
            if add and add not in kept:
                kept.append(add)
            if drop in kept:
                kept.remove(drop)
            if add or drop:
                try:
                    if kept:
                        path.write_text(json.dumps(kept, ensure_ascii=False), encoding='utf-8')
                    elif path.exists():
                        path.unlink()
                except OSError:
                    pass
            return kept

    def _clear_leftovers(self):
        """At start: removes only the copies and round folders written down by _drop_copy, never every leswi-build-*
        folder (another Leswi or a test may be using its own)."""
        temp_root = pathlib.Path(tempfile.gettempdir()).resolve()
        scratch_root = (pathlib.Path(self.root) / SCRATCH).resolve()
        for p in self._leftovers():
            folder = pathlib.Path(p)
            ours = (folder.name.startswith('leswi-build-') and folder.resolve().parent == temp_root
                    or folder.resolve().parent == scratch_root)
            if ours:
                with contextlib.suppress(OSError):
                    shutil.rmtree(folder, onexc=_writable_again)
            if not ours or not folder.exists():  # anything else in the list is not touched, only forgotten
                self._leftovers(drop=p)

    def _project_gate(self, member, prompt):
        if (self._task_entry(member) or {}).get('project_action') == 'at_tool':
            return ProjectGate(self, member, prompt)
        return None

    def _change_activity(self, member, activity, change_words):
        with self.busy_lock:
            entry = self._task_entry(member)
            if not entry or entry.get('parallel_readonly'):
                return
            state, updated = entry.get('build_progress'), time.time()
            if state is None:
                if not str(activity or '').startswith(change_words):
                    return
                started = entry.get('started') or updated
                state = entry['build_progress'] = {'started': started, 'activity': '', 'updated': updated,
                                                   'lane': self._task_lane(entry)}
            state.update(activity=activity, updated=updated)
            claim = self.claim_activity.get(self._write_owner(member, entry))
            if claim is not None:
                claim.update(updated=time.monotonic())
                claim.pop('warned', None)
        self.on_event('build_progress', {'member': member, 'activity': activity, 'lane': state['lane'],
                                         'started': state['started'], 'updated': updated})

    def _change(self, member, prompt, trigger, action=None, quiet=False, scoped=False, prepared=None):
        """Checkpoint (or scan), let one member change the project, then record exactly what changed.
        quiet: a chat round (_free_change); nothing is shown or recorded unless files changed."""
        state, problem = (prepared if prepared is not None else
                          self._begin_change(member, prompt, trigger, quiet, self._full_round(member), scoped=scoped))
        if problem is not None:
            return problem
        if prepared is not None and self._cancel(member, state[6]).is_set():
            self._discard_writer(state[5], state[3])
            return {'error': RuntimeError('已停止，尚未开始动手。')}
        try:
            outcome = action() if action else self._timed(member, prompt, state[1]['project'])
        except Exception as exc:
            outcome = {'error': exc, 'prompt_chars': len(prompt), 'sent_chars': 0, 'fetches': 0, 'seconds': 0.0}
        return self._end_change(state, outcome, quiet)

    def _begin_change(self, member, prompt, trigger, quiet, require_checkpoint, *, complete_checkpoint=False, scoped=False,
                      file_scope=None):
        return self._begin_changes({member: prompt}, trigger, quiet, require_checkpoint,
                                   complete_checkpoint=complete_checkpoint, scoped=scoped, file_scope=file_scope)[member]

    def _begin_changes(self, prompts, trigger, quiet, require_checkpoint, *, complete_checkpoint=False, scoped=False,
                       file_scope=None):
        results = {member: (None, {'error': RuntimeError('本轮只读，不能改项目文件。')})
                   for member in prompts if self._project_readonly(member)}
        if len(results) == len(prompts):
            return results
        project = self.project()
        root = self.project_key(project)
        shadow = Shadow(project, scope=file_scope) if file_scope else Shadow(project)
        checkpoint = {'project': project, 'trigger': trigger, 'git': shadow.available}
        if file_scope:
            checkpoint['file_scope'] = file_scope
        before = None
        writers = {}
        try:
            for member, prompt in prompts.items():
                if member in results:
                    continue
                if require_checkpoint and not shadow.available:
                    results[member] = None, {'error': RuntimeError('自动存档不可用，本轮未动手，无法保证一键退回。'),
                                             'no_checkpoint': True, 'no_git': True, 'prompt_chars': len(prompt),
                                             'sent_chars': 0, 'fetches': 0, 'seconds': 0.0}
                    continue
                entry = self._task_entry(member)
                owner = self._write_owner(member, entry)
                met, problem = self._enter_writer(member, entry, root, quiet, scoped)
                if problem:
                    results[member] = None, problem
                else:
                    writers[member] = met, owner, entry
            if not writers:
                return results
            # Everyone using this baseline is registered before any of them can write.
            began = time.strftime('%Y-%m-%d %H:%M:%S')
            if shadow.available:
                checkpoint['before'] = shadow.snapshot('改动前')
                checkpoint['skipped'] = shadow.skipped
                checkpoint['unsaved'] = shadow.unsaved
                if complete_checkpoint and checkpoint['unsaved']:
                    raise RuntimeError('有文件未能存档。')
            else:
                before = scan(project)
        except Exception as exc:
            for met, owner, _ in writers.values():
                self._discard_writer(owner, met)
            for member in prompts.keys() - results.keys():
                results[member] = None, {'prompt_chars': len(prompts[member]), 'sent_chars': 0, 'fetches': 0,
                                         'seconds': 0.0, 'no_checkpoint': True,
                                         'error': RuntimeError('改动前的存档点没有建好，本轮没有动手：' + str(exc))}
            return results
        started = time.time()
        for member, (met, owner, entry) in writers.items():
            if not quiet:
                with self.busy_lock:
                    if entry is not None:
                        entry['build_progress'] = {'started': started, 'activity': '', 'updated': started,
                                                   'lane': self._task_lane(entry)}
                self.on_event('build_start', {'member': member, 'project': project, 'trigger': trigger, 'started': started,
                                              **({'lane': self._task_lane(entry), 'what': entry.get('task')} if entry is not None else {}),
                                              'checkpoint': shadow.available, 'skipped': checkpoint.get('skipped', []),
                                              'unsaved': checkpoint.get('unsaved', [])})
            results[member] = (shadow, dict(checkpoint, member=member), before, met, began, owner, entry), None
        return results

    def _end_change(self, state, outcome, quiet, *, problem=''):
        shadow, record, before, met, began, owner, entry = state
        member, project, trigger = (record[key] for key in ('member', 'project', 'trigger'))
        current = progress.CURRENT.get()
        eid = outcome.get('execution_id') or (current[2] if current and current[:2] == (self.net, member) else None)
        if eid:
            activity = '已收到回复，正在核对项目改动' if outcome.get('reply') else '正在核对项目改动'
            progress.record(self.net, eid, '测试', activity, {'host_check': True})
        try:
            if problem:
                raise RuntimeError(problem)
            if shadow.available:
                record['after'] = shadow.snapshot('改动后')
                record['changes'] = shadow.changes(record['before'], record['after'])
            else:
                record['changes'] = diff(before, scan(project))
        except Exception as exc:
            record['changes'] = {'added': [], 'deleted': [], 'modified': []}
            record['problem'] = '改动后的记录失败：' + str(exc)
        # Scoped owners are unique tuples, not keys in wrote. Retain overlaps even after the peer exits.
        changed_any = bool(any((record.get('changes') or {}).values()))
        with self.busy_lock:
            self.writers.pop(owner, None)
            self.writer_roots.pop(owner, None)
            if owner == member:
                self.wrote[member] = changed_any
            record['shared'] = sorted({self._claim_member(key) for key in met if isinstance(key, tuple) or key in self.writers or self.wrote.get(key)})
        if (entry or {}).get('direct_claim'):
            self._audit_branch(owner, entry['direct_claim'], record, outcome)
        if not changed_any and owner == member:
            self._not_mixed(member, began)
        failed = 'error' in outcome or self._cancel(member, entry).is_set()
        if eid:
            progress.metadata(self.net, eid, observed_changes=None if record.get('problem') else record['changes'],
                              checkpoint={k: record.get(k) for k in ('before', 'after', 'git', 'shared', 'file_scope')})
        worklog.host_result(self.net, outcome.get('work_chapter'),
                            {'实际文件变化': record['changes'], '存档异常': bool(record.get('problem')),
                             '状态': '异常或停止' if failed else '完成'})
        if quiet and not any(record['changes'].values()) and not record.get('problem'):
            return outcome  # only talked: no record, no rollback point, nothing to report
        with self.net.lock:
            cur = self.net.db.execute('INSERT INTO builds(turn, member, project, trigger, git, before, after, changes, ok, created, shared, file_scope) '
                                      'VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                                      (self.net.turn, member, project, trigger, int(shadow.available), record.get('before'), record.get('after'),
                                       json.dumps(record['changes'], ensure_ascii=False), int('error' not in outcome), time.strftime('%Y-%m-%d %H:%M:%S'),
                                       json.dumps(record['shared'], ensure_ascii=False) if record['shared'] else '', record.get('file_scope')))
            record['id'] = cur.lastrowid
        record['mixed'] = self.mixed_with(record)
        if 'error' in outcome and self.companions:
            self.pulse.note('upset', time.time())  # a failed change: a signal for the companion, not its content
        with self.busy_lock:
            if entry is not None:
                entry.pop('build_progress', None)
        self.on_event('build_done', dict(record, execution=eid, lane=self._task_lane(entry)) if entry is not None else record)
        outcome['build'] = record
        if quiet:
            clash = self._direct_clash(member, record, began)
            if clash:
                self.keep_notice(clash, 'notice')
                # Kept above; without 'kept' the window kept it again and each line showed twice (found 2026-11-09).
                self.on_event('notice', {'text': clash, 'kept': True})
        shipped = {p for v in record['changes'].values() for p in v if release.ships(p)}
        if not ORDINARY and shipped and release.is_source(project):
            # Held, not published (user decision 2026-11-01): the user's 发布新版 button publishes the held changes at once.
            # Stopped or failed: written down as unfinished, and no publish goes out until it is undone or finished
            # (user decision 2026-11-02). Only files a version is made of count (release.ships).
            try:
                if not failed:
                    release.note_unreleased(self.release_home, source=str(project), member=member, build_id=record['id'],
                                            space_id=self.space_id, trigger=str(trigger)[:200])
                else:
                    release.note_unfinished(self.release_home, files=shipped,
                                            source=str(project), member=member, label=self.label(member),
                                            build_id=record['id'], space_id=self.space_id, trigger=str(trigger)[:200],
                                            created=record.get('created') or time.strftime('%Y-%m-%d %H:%M:%S'))
                    self.on_event('unfinished', {'items': self.unfinished_changes()})
            except Exception:
                pass  # writing it down never fails the change itself
        return outcome

    def _direct_clash(self, member, record, began):
        """A chat round changes the project itself with no queue and no lock (_free_change), and the software cannot
        step in while a member's own tool writes. So it says afterwards who changed which files at the same time:
        other chat rounds, and planned work holding those files in its copy (user 2026-11-03: 事后提醒; while a
        release waits for active writers, and new chat rounds answer read-only). '' when nobody else was on it."""
        files = sorted({p for v in (record.get('changes') or {}).values() for p in v})
        if not files:
            return ''
        root = self.project_key(record['project'])
        with self.busy_lock:
            claimed = [(m, scope) for m, scope in self.file_claims.items()
                       if isinstance(m, str) and m != member and self._same_root(self.claim_roots.get(m), root)]
        lines = []
        shared = [m for m in record.get('shared') or [] if m != member]
        if shared:
            with self.net.lock:
                rows = self.net.db.execute('SELECT member, changes FROM builds WHERE project=? AND created>=? AND id<>?',
                                           (record['project'], began, record.get('id') or 0)).fetchall()
            theirs = {}
            for row in rows:
                if row['member'] in shared:
                    try:
                        theirs.setdefault(row['member'], set()).update(
                            p for v in json.loads(row['changes'] or '{}').values() for p in v)
                    except ValueError:
                        pass
            for m in shared:
                both = sorted(set(files) & theirs.get(m, set()))
                lines.append(f'{self.label(member)} 和 {self.label(m)} 同时在聊天里直接改项目'
                             + (f'，两人都改了：{"、".join(both[:8])}，请对一下有没有互相盖掉。' if both else
                                f'；{self.label(member)} 这次改了：{"、".join(files[:8])}' + ('等' if len(files) > 8 else '')
                                + '。'))
        for m, scope in claimed:
            hit = files if scope is None else [f for f in files if self._claims_overlap([f], scope)]
            if hit:
                lines.append(f'{self.label(m)} 正按分工在改{"整个项目" if scope is None else "这些文件"}，'
                             f'{self.label(member)} 刚在聊天里直接改到了：{"、".join(hit[:8])}' + ('等' if len(hit) > 8 else '')
                             + f'；{self.label(m)} 交回时这几份会先和这次的改动合并，改到同一处的会再提醒。')
        return '\n'.join(lines)

    def unfinished_changes(self):
        """The half-done change rounds holding back the publish, for the window: who, which files, and what can be done
        (退回 needs its own checkpoint and no one else's changes mixed in; 接着做完 always can)."""
        items = []
        for e in release.unfinished(self.release_home):
            row = None
            if e.get('space_id') == self.space_id:
                with self.net.lock:
                    row = self.net.db.execute('SELECT * FROM builds WHERE id=?', (int(e.get('build_id') or 0),)).fetchone()
            undo = bool(row and row['git'] and row['before'] and row['after'] and not row['rolled_back'] and not self.mixed_with(row))
            resuming = e.get('space_id') == self.space_id and self._unfinished_live(e.get('build_id'))
            if resuming:  # someone is finishing it right now: undoing it under her is not offered
                undo = False
            who = self.label(e['member']) if e.get('member') in self.members else e.get('label') or e.get('member') or '有成员'
            items.append({'build_id': e.get('build_id'), 'space_id': e.get('space_id'), 'here': e.get('space_id') == self.space_id,
                          'member': e.get('member'), 'label': who, 'files': e.get('files') or [],
                          'at': str(e.get('created') or '')[5:16], 'rollback': undo,
                          'why': self.mixed_with(row) if row else '',
                          'resuming': resuming})
        return items

    def _unfinished_live(self, build_id):
        """Someone is finishing that half-done change now (working on it, or waiting for files or a card).
        Read without busy_lock: callers may hold net.lock, and the order elsewhere is busy_lock then net.lock."""
        if build_id is None:
            return False
        if any(e.get('unfinished_build') == build_id for e in list(self.busy.values())):
            return True
        return any(not j['done'].is_set() and j.get('unfinished') == build_id for j in list(self.assignment_jobs))

    FINISHERS = ('claude', 'codex')

    def resume_unfinished(self, build_id):
        """接着做完 (user 2026-11-06, simplest way): a member who can run tests finishes it in a normal change round;
        when that round goes through, the change no longer holds the publish (_unfinished_done). No roadmap step and no
        second member reviewing it: publishing still runs every test, which is the real gate.
        It works on the project the half-done change was made in, if that is still listed, whatever the default."""
        with self._holding_space():
            source = next((e.get('source') for e in release.unfinished(self.release_home)
                           if e.get('build_id') == int(build_id) and e.get('space_id') == self.space_id), None)
            folder = self.find_project(source)['folder'] if source and self.registered(source) else ''
            with self.pinned(folder):
                return self._resume_unfinished_in(build_id)

    def _resume_unfinished_in(self, build_id):
        build_id = int(build_id)
        with self.busy_lock, self.net.lock:
            entry = next((e for e in release.unfinished(self.release_home)
                          if e.get('build_id') == build_id and e.get('space_id') == self.space_id), None)
            if not entry:
                raise KeyError('这次改动已经处理过了。')
            able = [m for m in self.FINISHERS if m in self.enabled
                    and getattr(self.members.get(m), 'can_change_files', False)]
            if not able or not self.project() or self.in_life() or self.project_key(self.project()) != self.project_key(entry.get('source')):
                raise RuntimeError('现在没有能跑测试的成员可以接着做，或者没有绑定原来的项目。')
            user_id = self.net.db.execute("SELECT max(id) FROM originals WHERE speaker='user'").fetchone()[0]
            if not user_id:
                raise RuntimeError('还没有聊天记录，没法安排成员接着做。')
            if self._unfinished_live(build_id):
                raise RuntimeError('已经有成员在接着做这次改动，不用再点按钮。')
            # the one who started it first, else whoever is free
            member = sorted(able, key=lambda m: (m != entry.get('member'), m in self.busy))[0]
            text = (f"[接着做完] {entry.get('label') or self.label(entry.get('member') or member)} 改到一半停了："
                    f"{entry.get('trigger') or '（没记下当时要做什么）'}\n"
                    f"这次涉及的全部文件：{'、'.join(entry.get('files') or []) or '（没记下）'}。先看实际内容，把半截改动做完，"
                    '运行相关测试，说清楚改了什么、测试结果怎样。这一轮顺利做完，发布就不再被它挡着；发布时还会跑全部测试。')
            if self.prompt_english():
                text = en.resume_unfinished(build.RESUME_MARK, entry.get('label') or
                                            self.label(entry.get('member') or member), entry)
            job = {'ticket': (member, None), 'needs': [], 'project': self.project(), 'unfinished': build_id,
                   'done': threading.Event(), 'stopped': threading.Event(), 'ok': False}
            self.assignment_jobs.append(job)
            self.claim_queue.append(job['ticket'])
        try:
            self._offer_build(member, '接着做完改到一半的改动', text, user_id, job=job)
        except Exception:
            self._finish_assignment(job)
            raise
        self.on_event('unfinished', {'items': self.unfinished_changes()})
        return {'ok': True, 'member': member, 'label': self.label(member)}

    def finish_unfinished_reviewed(self, build_id, reviewer):
        """已经做完并审过 (user 2026-11-13): a round that stopped halfway was finished later in ordinary conversation
        and someone reviewed it, but the "half done" mark stayed and held back every publish (build 567 was cleared by
        hand with release.finish_unfinished). The user says who reviewed it; that name is written next to the change,
        so nothing claims a review nobody did, and the publish stops being held by it. Publishing still runs every test.
        A review that was passed in the chat leaves no structured word to read (the old <收尾审核> tag was removed), so
        this is not guessed from talk: the user confirms it here."""
        name = ' '.join(str(reviewer or '').split())[:40]
        if not name:
            raise ValueError('要写明是谁审过的：这次改动后来是谁审过、说通过的，写下名字再解除。')
        build_id = int(build_id)
        with self.busy_lock, self.net.lock:
            entry = next((e for e in release.unfinished(self.release_home)
                          if e.get('build_id') == build_id and e.get('space_id') == self.space_id), None)
            if not entry:
                raise KeyError('这次改动已经处理过了。')
            author = entry.get('member')
            if author in self.members and name in (author, self.label(author)):
                raise ValueError('审核不能写改这处的人自己（' + self.label(author) + '）；写实际审过它的成员。')
            if self._unfinished_live(build_id):
                raise RuntimeError('已经有成员在接着做这次改动，等它那一轮做完就好。')
            # Checked and lifted under the same two locks: a member registering "接着做完" in between would otherwise
            # hold the work while the mark had already been cleared (Codex 2026-11-13, two threads, reproduced).
            done = release.finish_unfinished(self.release_home, build_id, self.space_id, reviewed_by=name,
                                             how='用户点“已经做完并审过”')
            if not done:
                raise KeyError('这次改动已经处理过了。')
        who = self.label(author) if author in self.members else entry.get('label') or author or '有成员'
        self.on_event('notice', {'text': f'{who} 改到一半的那次改动，你确认已经做完、审核人是 {name}；'
                                          '发布不再被它挡着（发布时照常跑全套测试）。'})
        self.on_event('unfinished', {'items': self.unfinished_changes()})
        return {'ok': True, 'build_id': build_id, 'reviewed_by': name, 'label': who,
                'files': done[0].get('files') or []}

    def publish_held(self):
        """The user's 发布新版 button: one publish (the whole test suite, as always) for every change held so far."""
        home = self.release_home or release.app_home()
        half = release.unfinished(home)
        if half:  # the publish would refuse anyway (release._held_back); say why at once
            raise RuntimeError('有改到一半的改动，这次没有发布。' + release.unfinished_text(
                [dict(e, label=self.label(e['member']) if e.get('member') in self.members else e.get('label')) for e in half]))
        held = release.unreleased(home)
        if not held:
            raise RuntimeError('没有还没发布的改动。')
        with self.busy_lock:
            queued = self.release_pending > 0
        if queued or release.publishing(home):
            raise RuntimeError('已经在准备新版本了。')
        names = '、'.join(dict.fromkeys(self.label(e['member']) if e.get('member') in self.members else str(e.get('member') or '?')
                                       for e in held))
        self.start_release(held[-1]['source'], f'用户手动发布：{len(held)} 处改动（{names}）')
        return {'ok': True, 'changes': len(held)}

    def start_release(self, source, note='', member='', build_id=None):
        """Self-upgrade: the member only changed the source; testing, numbering and publishing are
        done here by the software, in the background. The new version starts next time. The publish runs in a process
        of its own, so closing Leswi meanwhile does not cut it off (follow_release tells its result next time)."""
        space_id = self.space_id
        with self.busy_lock:
            self.release_pending = getattr(self, 'release_pending', 0) + 1
        def work():
            try:  # waits for the source to stay unchanged a while: changes made close together go out as one version
                self.on_event('release_start', {'source': str(source)})
                while True:
                    with self.busy_lock:
                        if not getattr(self, 'file_claims', {}) and not getattr(self, 'building', None) \
                                and not getattr(self, 'writers', {}):
                            break
                    self._warn_stalled_claims()
                    time.sleep(0.1)
                with self.merge_lock if hasattr(self, 'merge_lock') else contextlib.nullcontext():
                    result = release.publish_apart(source=source, home=self.release_home, note=note[:200], settle=release.COOLDOWN,
                                                   member=member, space_id=space_id, build_id=build_id)
            except Exception as exc:
                result = {'ok': False, 'stage': 'error', 'detail': str(exc)}
            finally:
                with self.busy_lock:
                    self.release_pending -= 1
            with self.busy_lock:
                if self.space_id == space_id:
                    self._release_done(result, member)
                else:
                    result.update(member=member, space_id=space_id, build_id=build_id)
                    home = pathlib.Path(self.release_home or release.app_home())
                    release._write_report(home / release.REPORTS / f'{uuid.uuid4().hex}.json', result)
        threading.Thread(target=work, name='memorynet-release', daemon=True).start()

    def _release_done(self, result, member=''):
        """The member whose change this was hears the result once, next time she is asked."""
        skipped = result.get('skipped')
        text = f"这次的改动已经包含在新版本 {result.get('version')} 里，不用再单独发布；同一版可能还有别人的改动。" if skipped else None
        try:  # keeping it never stops the window from hearing it
            text_en = (f"These changes are already in version {result.get('version')}, possibly with other members' changes."
                       if skipped else self.release_text(result, english=True)) if member else None
            self.keep_notice(text or self.release_text(result), 'error' if not skipped and not result.get('ok') else 'notice',
                             member, english_text=text_en)
        except Exception:
            pass
        if skipped:  # an earlier publish in the queue already took this change
            self.on_event('notice', {'text': text, 'kept': True})
        else:
            self.on_event('release_done', result)

    def follow_release(self, every=5):
        """On opening: a publish that Leswi was closed during went on by itself. Say so if it still runs, and tell its
        result once it is done (or already was)."""
        if ORDINARY:
            return
        def work():
            if release.publishing(self.release_home):
                self.on_event('notice', {'text': '上次关闭 Leswi 时新版本还在准备，现在仍在进行，好了会告诉你。'})
                while release.publishing(self.release_home):
                    time.sleep(every)
                # its result is written just after its lock goes: wait for it, a minute at most
                deadline = time.monotonic() + 60
                while release.reports_being_written(self.release_home) and time.monotonic() < deadline:
                    time.sleep(min(every, 1))
            with self.busy_lock:
                for result in release.take_reports(self.release_home, self.space_id):
                    self._release_done(dict(result, earlier=True), result.get('member') or '')
        threading.Thread(target=work, name='memorynet-release-follow', daemon=True).start()

    def rollback(self, build_id):
        with self.merge_lock:
            return self._rollback(build_id)

    def _rollback(self, build_id):
        """Undo one change round. Only rounds with a git checkpoint can be undone."""
        with self.net.lock:
            row = self.net.db.execute('SELECT * FROM builds WHERE id=?', (int(build_id),)).fetchone()
        if not row:
            raise KeyError('没有这次改动的记录。')
        if not row['git'] or not row['before'] or not row['after']:
            raise RuntimeError('这次改动没有存档点（当时没有 git），不能一键退回。')
        if row['rolled_back']:
            raise RuntimeError('这次改动已经退回过了。')
        mixed = self.mixed_with(row)
        if mixed:
            raise RuntimeError(mixed)
        # Check the record's own project and keep new claims out until the rollback has finished.
        root = self.project_key(row['project'])
        files = [p for paths in json.loads(row['changes'] or '{}').values() for p in paths]
        with self.busy_lock:
            if (any(self._same_root(self.writer_roots.get(key), root) for key in self.writers)
                    or any(self._same_root(self.claim_roots.get(key), root) and self._claims_overlap(scope, files)
                           for key, scope in self.file_claims.items())):
                raise RuntimeError('这次改动涉及的文件还可能被另一条正在运行的任务写入，请等它结束再退回。')
            shadow = Shadow(row['project'], scope=row['file_scope']) if row['file_scope'] else Shadow(row['project'])
            changed = shadow.rollback(row['before'], row['after'])
        with self.net.lock:
            self.net.db.execute('UPDATE builds SET rolled_back=1 WHERE id=?', (int(build_id),))
        try:  # a rollback of a change already published has to go out too
            if not ORDINARY and release.is_source(row['project']):
                if any(release.ships(p) for p in files):
                    release.rolled_back_unreleased(self.release_home, int(build_id), self.space_id, source=str(row['project']),
                                                   member=row['member'], trigger='用户退回改动')
                else:  # notes only: nothing a version holds, though one written down before 2026-12-10 may still wait
                    release.forget_unreleased(self.release_home, int(build_id), self.space_id)
                self.on_event('unfinished', {'items': self.unfinished_changes()})  # a half-done round undone no longer holds the publish
        except Exception:
            pass
        count = sum(len(v) for v in changed.values()) if isinstance(changed, dict) else len(changed)
        self.keep_notice(f"用户把 {row['created'][5:16]} 那次改动退回了（{count} 个文件回到改动前）。", 'notice', row['member'],
                         english_text=f"The user rolled back the changes from {row['created'][5:16]} ({count} files restored).")
        return changed

    def mixed_with(self, row):
        """Why a change round cannot be undone on its own, or '': another member changed the project at the same
        time, so its checkpoints hold her changes too (user decision 2026-11-02: no one-click undo for these)."""
        shared = (row.get('shared') if isinstance(row, dict) else row['shared'] if 'shared' in row.keys() else '') or []
        if isinstance(shared, str):
            try:
                shared = json.loads(shared)
            except ValueError:
                shared = []
        names = '、'.join(self.label(m) for m in shared)
        return f'这次和 {names} 的改动混在一起，不能单独退回。' if names else ''

    def _not_mixed(self, member, since):
        """She worked at the same time as others but changed nothing: their change records written meanwhile no
        longer name her, so they can be undone on their own again."""
        with self.net.lock:
            rows = self.net.db.execute("SELECT id, shared FROM builds WHERE created>=? AND shared<>''", (since,)).fetchall()
            for row in rows:
                try:
                    names = json.loads(row['shared'])
                except ValueError:
                    continue
                if member in names:
                    names = [m for m in names if m != member]
                    self.net.db.execute('UPDATE builds SET shared=? WHERE id=?',
                                        (json.dumps(names, ensure_ascii=False) if names else '', row['id']))

    def last_build(self, project=None):
        """The last change round in a project (default: the one picked now), not the space's last one: undoing must
        not reach into another project (roadmap 20)."""
        key = self.project_key(project if project is not None else self.project())
        with self.net.lock:
            rows = self.net.db.execute('SELECT * FROM builds ORDER BY id DESC').fetchall()
        row = next((r for r in rows if self.project_key(r['project']) == key), None)
        return dict(row) if row else None

    def builds_of(self, project=None, limit=20):
        """The change list of one project, newest first. undo: it can be undone on its own (the same checks as
        _rollback, so the window offers no button the software would refuse); why: else, the reason in a line."""
        key = self.project_key(project if project is not None else self.project())
        with self.net.lock:
            rows = self.net.db.execute('SELECT id, member, project, trigger, git, before, after, changes, ok, rolled_back, '
                                       'created, shared FROM builds ORDER BY id DESC').fetchall()
        out = []
        for r in rows:
            if self.project_key(r['project']) != key:
                continue
            changes, mixed = json.loads(r['changes'] or '{}'), self.mixed_with(r)
            why = ('已退回' if r['rolled_back'] else
                   '这次没有存档点（当时没有 git），不能一键退回。' if not (r['git'] and r['before'] and r['after']) else
                   mixed or ('' if any(changes.values()) else '没有文件变化'))
            item = {k: r[k] for k in ('id', 'member', 'project', 'trigger', 'ok', 'rolled_back', 'created', 'shared')}
            out.append(dict(item, changes=changes, mixed=mixed, undo=not why, why=why))
            if len(out) >= limit:
                break
        return out
