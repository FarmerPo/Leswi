"""When a round may change the project (phase 4C).

User decision 2026-10-28, "Leswi 给的是约束，而不是锁链": the member understands the user and decides herself whether
to change files; Leswi asks at the action, never makes the user say a password.
User decision 2026-11-11: being allowed to change files and being asked to are kept apart, and no words are read as
an order ("请用记忆工具打开工作记录" hit 开工 and started a change round). A change round starts only when a member
ends her answer with <要动手> (with maximum permissions on she goes on at once, else the user gets a card), when the
user clicks the card's 同意. Who gets a message is never decided here (modes.py).
"""
import json
import os
import pathlib
import re

from .tags import outside_code

# "接着做完" a change round that was cut off: written by the software only, never read from the user's words. The
# 接着做完 button's text starts with it (changes.resume_unfinished); a member's <要动手> with "接着做":true gets it.
RESUME_MARK = '[接着做完]'


# A member asking to change files, in a read-only round: <要动手>{"做什么":"一句话"}</要动手> (hidden from the user).
REQUEST = outside_code(r'<要动手>\s*(.*?)\s*</要动手>', re.S)
ASSIGNMENTS = outside_code(r'<分工>\s*(.*?)\s*</分工>', re.S)
ASSIGN_HOW = ('[动手分工] 如果讨论的方案需要由指定成员动手，在汇总最后另写 '
              '<分工>[{"成员":"codex","做什么":"任务","文件":["相对路径.py"]}]</分工>。'
              '成员用本轮参与者的标识；文件逐个列明，不能写目录或通配符。同一文件交给多人按列表顺序排队，不同文件可并行。'
              '若任务必须用到前面成员的成果，加可选的"等谁":["codex"]，只填本列表前面成员的标识；'
              '等谁表示必须成功完成并合回，失败或停止则暂停后续任务；仅共用文件无需填写。'
              '只写当前已决定要做的工作，不把以后审核、接力或尚未同意的工作安排进去。'
              '不确定文件范围时省略文件，该任务会独占整个项目。不要同时写要动手。')


SELF_SPLIT = '没指定做法时自行判断：可独立核对的多项查询、互不依赖的模块可直接分给自己并行，先派工再动手；小事、同文件修改或互相依赖的步骤不拆成并行。未指定批次时，同类工作优先均分2～3批，需中途调整或单批过大再多排；先定共同标准，派工正文写一次，分项只补差异。只交附件时用只读分批，写明各批文件名，合计不超过20件。'
DELEGATE_HOW = ('如果用户把多项工作交给你统筹，并让你现在派活，或明确要你并行开工，本轮只派工，不先动手；回复末尾一次提交 <分工>'
                '[{"编号":"数值","成员":"成员标识","做什么":"制作数值表","文件":["data/numbers.json"]},'
                '{"编号":"素材","成员":"另一成员标识","做什么":"制作素材","文件":["art/scene.png"]},'
                '{"编号":"接入","成员":"成员标识","做什么":"接入项目","文件":["game.py"],"等谁":["数值","素材"]}]</分工>。'
                '独立任务一起开工，只有确实需要前置成果才写「等谁」，引用前面步骤的编号。可安排自己的工作。按工作量给自己分 2～10 项独立任务，编号不同，最多同时做三项，最后由你汇总。' + SELF_SPLIT +
                '按实际相对路径逐个列出旧文件和要新建的文件。只读检查写「只读」为 true，省略文件。'
                '软件核对各人的权限和文件占用。只讨论方案或等用户决定时先别提交分工。提交分工时不要再递单人交接。单独审时如用户允许修复，可加 repair_files（可修文件）列本轮改过的文件。')


def solo_delegation(ctx):
    # No colleague list in a one-member space. Give the planner its own exact routing ID.
    example = '<分工>' + json.dumps([{'编号': n, '成员': ctx.member, '做什么': n, '文件': [n + '.svg']}
                                  for n in ('A', 'B')], ensure_ascii=False, separators=(',', ':')) + '</分工>'
    from . import prompt_locale as en
    return ctx.wording('。只讨论方案或等用户决定时不派工。明确要并行开工时只派工，不先动手；回复末尾一次给自己分2～10项，最多三路同时做。' + SELF_SPLIT +
                       '编号不同，逐项列出文件，只读用"只读":true替代文件。示例：',
                       '. Do not dispatch during discussion or pending a decision. When asked to start in parallel, dispatch only. Assign yourself 2–10 jobs (up to three '
                       'at once). ' + en.SELF_SPLIT + ' At the end append one list with distinct IDs and exact '
                       'files, replacing 文件 with "只读":true for read-only jobs. Example: ') + example


def lead_wave(connector, count, chars, width):
    # Only carriers with measured reuse. Never delay a full wave or a short brief.
    if count <= width or count % width != 1 or chars < 6000:
        return False
    from .connector_gpt import GPTConnector
    from .connector_deepseek import APIMember, CHAT_MODEL
    return type(connector) is GPTConnector or (
        type(connector) is APIMember and connector.native_memory and connector.model == CHAT_MODEL
        and connector.base_url.rstrip('/') in ('https://api.deepseek.com', 'https://api.deepseek.com/v1'))


def lead_work(connector, jobs, batch, reads, automatic, width):
    # A real job, never a dummy request. Do not wait for an approval card or mix scopes.
    if not automatic or not lead_wave(connector, len(jobs), len(batch['prompt'].message()), width):
        return False
    if reads:
        return True
    if any(job['readonly'] for *_, job in jobs):
        return False
    # An unpinned change model can differ from the measured chat model. Earlier shared
    # images alone do not trigger the vision model in change rounds (rounds.along).
    images = batch['images']
    if hasattr(connector, 'model_for') and connector.model_for(True, images[:len(images)-batch['shared']]) != connector.model:
        return False
    paths = [os.path.normcase(p).casefold() for _, _, files, _ in jobs for p in files]
    return len(paths) == len(set(paths))


def report_prompt(batch):
    from . import deliveries
    prompt = batch['prompt']  # already carries the planner's reply rules
    if batch.get('report_prefix') and not batch.get('updated_sample'):
        # Only homogeneous read-only Responses batches. The host's UI rules stay developer content.
        return prompt._with(report_rules=deliveries.resend_hint(prompt.english))
    return prompt._with(sample_at=None)


def is_relay(items):
    return any(item.get('接力') is True or '图片' in item or '验收人' in item for item in items or ())


def parallel_plan(items):
    return len(items or ()) > 1 and not is_relay(items)


def take_assignments(text):
    """Structured action assignments, never inferred from names in prose."""
    match = ASSIGNMENTS.search(text or '')
    if not match:
        return text, None
    try:
        items = json.loads(match.group(1))
        if not isinstance(items, list) or not items:
            raise ValueError('分工必须是非空列表。')
        seen = set()
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get('成员'), str) or not item.get('做什么'):
                raise ValueError('每项分工必须写明成员和要做什么。')
            if '图标' in item:
                raise ValueError('旧的图标分工已停用，请按普通只读任务分批交付。')
            key = item.get('编号', item['成员'])
            if not isinstance(key, str) or not key:
                raise ValueError('分工编号必须是非空文字。')
            if key in seen:
                raise ValueError('每项分工请写不同的编号。')
            seen.add(key)
        return ASSIGNMENTS.sub('', text).strip(), items
    except (ValueError, TypeError) as exc:
        raise ValueError('动手分工没有执行：' + str(exc)) from exc


def merge_lines(base, ours, theirs, git=None):
    """Three-way line merge of one file (bytes) with the git Leswi already finds for checkpoints (the bundled MinGit
    first in practice; nothing is installed). -> the merged bytes, or None when both sides changed the same lines or
    git cannot merge them (binary). User 2026-11-03: a claimed file someone else changed meanwhile is merged by line
    instead of throwing the whole round away; only a real clash is left alone and told to both."""
    import subprocess
    import tempfile
    from .checkpoint import find_git
    git = git or find_git()
    if not git:
        raise RuntimeError('找不到自带的 git，没法按行合并。')
    with tempfile.TemporaryDirectory(prefix='leswi-merge-') as temp:
        paths = []
        for name, data in (('ours', ours), ('base', base), ('theirs', theirs)):
            path = pathlib.Path(temp) / name
            path.write_bytes(data)
            paths.append(str(path))
        flags = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
        # An explicit mapping keeps empty Git config values after Windows environment updates.
        result = subprocess.run([git, 'merge-file', '-p', *paths], env=os.environ.copy(), capture_output=True, timeout=120, **flags)
    return result.stdout if result.returncode == 0 else None


def claim_paths(project, files):
    """Canonical file claims; an absent list means exclusive project access."""
    if files is None:
        return None
    if not isinstance(files, list) or not files:
        raise ValueError('认领文件必须是非空列表；不确定范围时请省略文件。')
    root = pathlib.Path(project).resolve()
    result = set()
    for name in files:
        if not isinstance(name, str) or not name.strip() or any(c in name for c in '*?'):
            raise ValueError('认领时请写具体文件路径。')
        path = pathlib.Path(name)
        target = (root / path).resolve()
        if name.rstrip().endswith(('/', '\\')) or target.is_dir():
            raise ValueError('认领的路径是文件夹，请逐个写具体文件：' + name)
        if path.is_absolute() or target == root or not target.is_relative_to(root):
            raise ValueError('只能认领项目里的文件：' + name)
        if any(part.lower() in {'.git', '.memorynet'} for part in path.parts):
            raise ValueError('不能认领项目的内部存档：' + name)
        result.add(target.relative_to(root).as_posix())
    return sorted(result)


# Found 2026-11-01: a plan said webui/app.js for memorynet/webui/app.js and the member stopped work. Plans are
# checked before a card: an unmarked missing path is refused with likely places, never rewritten silently.
_SKIP_DIRS = {'.git', '.memorynet', 'node_modules', '__pycache__', 'vendor', 'models'}


def _exists_any_case(root, relative):
    """Existence with case ignored on every system; a directory counts."""
    here = root
    for part in pathlib.PurePosixPath(relative).parts:
        if (here / part).exists():
            here = here / part
            continue
        try:
            here = next(p for p in here.iterdir() if p.name.lower() == part.lower())
        except (StopIteration, OSError):
            return False
    return True


def _likely_places(root, name, limit=3):
    found = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d.lower() not in _SKIP_DIRS)
        for entry in sorted(files):
            if entry.lower() == name.lower():
                found.append((pathlib.Path(folder) / entry).relative_to(root).as_posix())
                if len(found) >= limit:
                    return found
    return found


def missing_claims(project, files, new=None):
    """-> problem text for claimed paths that are missing and not marked 新建, or None.
    files are canonical (claim_paths); new is the plan's "新建" list."""
    if new is not None and (not isinstance(new, list) or any(not isinstance(p, str) for p in new)):
        raise ValueError('"新建"必须是文件路径列表。')
    if not files or not project:  # nothing to check against; plans never run without a project anyway
        return None
    root = pathlib.Path(project).resolve()
    marked = {p.lower() for p in claim_paths(project, new)} if new else set()
    if marked - {p.lower() for p in files}:
        raise ValueError('"新建"里的文件也必须写在"文件"里。')
    lines = []
    for path in files:
        if path.lower() in marked or _exists_any_case(root, path):
            continue
        places = _likely_places(root, pathlib.PurePosixPath(path).name)
        lines.append(f'{path} 在项目里找不到' + ('，可能是：' + '、'.join(places) if places else '')
                     + '。要新建的文件请写进"新建"。')
    return '\n'.join(lines) or None


def resume_new_paths(project, files, original_new, added):
    root = pathlib.Path(project)
    # Old confirmed plans did not keep the new-file flags. At recovery the user sees the exact paths again.
    allowed = files
    if original_new is not None:
        marked = list(set(original_new) | set(added))
        allowed = claim_paths(project, marked) if marked else []
    return [p for p in allowed if not _exists_any_case(root, p)]


def godot_sidecars(before, claimed, merged, changes, unmerged):
    """Recognize import outputs in a scoped copy by their source files, never by suffix alone."""
    if 'project.godot' not in before or not merged.issuperset(claimed):
        return set()
    added = set(changes['added'])
    deleted = set(changes['deleted'])
    generated = set()
    for name in unmerged:
        if name in deleted:
            continue
        if name.endswith('.import') or (name in added and name.endswith(('.gd.uid', '.gdshader.uid'))):
            source = name.rsplit('.', 1)[0]
            if (source in before or source in merged) and source not in deleted:
                generated.add(name)
    # A CSV import emits one resource per column alongside the CSV.
    csv = {name.removesuffix('.csv.import') for name in generated if name.endswith('.csv.import')}
    for name in unmerged:
        if name in added and name.endswith('.translation'):
            base, _, column = name.removesuffix('.translation').rpartition('.')
            if base in csv and column and '/' not in column:
                generated.add(name)
    return generated


def assignment_files(claimed, handoff, outcome):
    """Return blocking paths and the failure reason without changing the archived evidence."""
    unmerged = outcome.get('unmerged_files') or []
    if generated := outcome.get('godot_sidecars'):
        required = {os.path.normcase(os.path.normpath(p)) for p in
                    (*claimed, *handoff.get('文件', ()), *handoff.get('扩展文件', ()))}
        unmerged = [p for p in unmerged if p not in generated or os.path.normcase(p) in required]
    problem = outcome.get('error') or (outcome.get('build') or {}).get('problem')
    if unmerged and not problem:
        names = '、'.join(unmerged[:3]) + (' 等' if len(unmerged) > 3 else '')
        problem = f'有 {len(unmerged)} 个文件未合回：{names}。'
    return unmerged, problem


def extra_claims(project, claimed, handoff, unmerged):
    approved = {p.casefold() for p in claimed}
    candidates = [*handoff.get('扩展文件', ()), *unmerged]
    try:
        return [p for p in (claim_paths(project, candidates) if candidates else []) if p.casefold() not in approved]
    except (OSError, ValueError):
        return []
CARD_POINTER = outside_code(
    r'(?m)(?:^|(?<=[。！？；]))[ \t]*(?:请(?:你)?|你(?:可以)?|接下来(?:请)?)?[ \t]*(?:点击?|按下?)'
    r'[ \t]*(?:下面|下方|右侧|这张|该)[ \t]*的?[ \t]*[「『“"]?(?:确认(?:开工)?|开工|授权|动手)?'
    r'(?:确认)?[」』”"]?[ \t]*卡(?:片)?[^。！？；\r\n]*[。！？；]?')


ASK_REQUEST = ('[申请开工] 判断需要改项目时，用 <要动手>{"做什么":"要改的内容"}</要动手>。'
               '已弹出的开工卡由用户点卡确认。续做上次中断的改动时可加 "接着做":true，软件会带上已记录的改动。')
ASK_HOW = '[本轮只读] 这一轮你只能读项目，不能改文件。\n' + ASK_REQUEST + '只有你写了这一段才会动手。'


def take_request(text):
    """-> (text without the block, what she wants to do or None)."""
    m = REQUEST.search(text or '')
    if not m:
        return text, None
    raw = m.group(1)
    resume = False
    try:
        value = json.loads(raw)
        what = str(value.get('做什么') or '').strip() if isinstance(value, dict) else str(value).strip()
        resume = isinstance(value, dict) and value.get('接着做') is True
    except ValueError:
        what = raw.strip()
    what = (what or '按刚才说的改')[:300]
    return REQUEST.sub('', text).strip(), (RESUME_MARK + ' ' + what if resume else what)


def wants_resume(text):
    """Only the software's own mark (the 接着做完 button, or a member's "接着做":true), never the user's wording."""
    return RESUME_MARK in (text or '')


def shown_what(what):
    """What the card and the side show: the mark is the software's, the user reads only the task (2026-11-11)."""
    return str(what or '').replace(RESUME_MARK, '').strip()


def resume_prompt(trigger, member_label, changes, *, english=False):
    """What the software itself recorded, not what the member remembers saying it did."""
    if english:
        names = {'added': 'Added', 'modified': 'Modified', 'deleted': 'Deleted'}
        lines = [names[k] + ': ' + ', '.join(v[:40]) + (f' ({len(v)} total)' if len(v) > 40 else '')
                 for k, v in changes.items() if v]
        return ('[Resume unfinished work] The previous round was disconnected or stopped. The user asked: ' + trigger[:800]
                + f'\n{member_label} worked on it. Recorded file changes: ' + ('; '.join(lines) if lines else 'none')
                + '.\nInspect the current files. Check what is finished or partial, then finish the remaining work.')
    names = {'added': '新增', 'modified': '修改', 'deleted': '删除'}
    lines = [f'{names[k]}：' + '、'.join(v[:40]) + (f' 等 {len(v)} 个' if len(v) > 40 else '') for k, v in changes.items() if v]
    return ('[接着做] 上一次动手没有完成（中途断开或被停止）。当时用户的要求是：' + trigger[:800] + '\n'
            f'当时动手的是 {member_label}。软件实际记录到的改动：' + ('；'.join(lines) if lines else '没有文件变化') + '。\n'
            '先看这些文件现在的实际内容，确认哪些已经做好、哪些做了一半，再接着完成剩下的部分；不要从头重做已经做好的部分。')


def load_power(root):
    """Members whose maximum permissions the user switched on for change rounds (power.json, per computer)."""
    try:
        return json.loads((pathlib.Path(root) / 'power.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def save_power(root, member, on):
    power = load_power(root)
    power[member] = bool(on)
    (pathlib.Path(root) / 'power.json').write_text(json.dumps(power, ensure_ascii=False), encoding='utf-8')
    return power


def request_prompt(request, *, english=False):
    """What she judged the user wants, after her read-only answer (<要动手>). It differs every round, so it rides
    after the part that stays the same (GroupChat prompt 'now'), letting a service reuse the rules before it (2026-11-19)."""
    if not request:
        return ''
    return (f'[Current task] You determined that the user requests a change, which you can now make: {request[:800]}'
            if english else f'[这次要做的] 你刚才看过以后判断用户要你动手，现在可以改了。要做的是：{request[:800]}')


def builder_prompt(label, project, has_shell, full=False, *, english=False):
    """full: the user switched on this member's maximum permissions for change rounds (user decision 2026-10-27).
    project: the path itself is said once, in the project note right after (GroupChat.project_note, 2026-11-14)."""
    if english:
        from . import prompt_locale as en
        rules = [f'[Editing round] The user asked you ({label}) to modify the project.',
                 en.BUILD_FULL if full else en.BUILD_LIMITED, en.BUILD_CHECKS]
        if not has_shell:
            rules.append('You have file tools in this round. You cannot run commands, tests, or programs.')
        return '\n'.join(rules)
    rules = [f'[本轮动手] 用户要求你（{label}）修改项目。'] + [
             ('用户给了你这一轮最大权限：需要时可以运行命令、跑测试、安装这个项目需要的依赖，不用再问。'
              '但只做和本次要求有关的事；不要动与任务无关的文件和程序，不要删除与任务无关的内容，不要改系统设置，'
              '不要读取或输出账号凭证和 Leswi 自己的数据。这些边界全靠你遵守。') if full else
             ('只修改这个项目里与本次要求有关的文件；不要动这个项目文件夹以外的任何东西，不要删除与任务无关的内容，'
              '不要读取或输出账号凭证，不要安装软件、不要改系统设置。你这一轮有完全的本地访问权限，所以这些边界全靠你遵守。'),
             '没有运行过的检查不能说通过。',
             '宿主会在你动手前后各记一次文件状态，并把实际改动列给用户。',
             '文件排队由软件负责，不要在本轮等待或轮询其他成员的产出；前提不满足就说明情况并直接收工。',
             # (its English repeat went 2026-11-14: rule 3 asks for both languages for the caretaker only)
             # Scratch files inside the project can vanish mid-snapshot and get listed as her changes;
             # the reason is spelled out so she can handle cases the rule does not name.
             ('跑测试或做试验产生的临时文件、临时文件夹，请放到项目文件夹外面，放进本轮实验文件夹（路径在后面；在那里建文件可以，'
              '不算动项目以外的东西，也不算读写 Leswi 自己的数据），不要放进系统临时文件夹。这一轮结束后软件会把实验文件夹整个删掉，'
              '不用自己删，也不要留着下一轮再用。原因：宿主记文件状态时，项目里的临时文件可能正好被删掉，记录会出错，'
              '还会被当成你的改动列给用户；系统临时文件夹里的东西没人知道哪些还在用，没法替你清理。')]
    if not has_shell:
        rules.append('你这次只有读写文件的工具，没有命令行，不能运行测试或程序。')
    return '\n'.join(rules)


def power_prompt(label, project, *, english=False):
    """The switch grants capabilities in this round; it does not turn discussion into an edit order."""
    rules = builder_prompt(label, project, True, True, english=english).split('\n', 1)[1]
    if english:
        return (f'[Permissions for this round] You ({label}) can edit the linked project. Follow what the user '
                'asked for in this round. Discussion and permissions on their own do not request changes. The app '
                'has made a snapshot. Respect read-only requests and assigned file scope. The user confirms any '
                'open start card. Direct edits during a chat may overlap with other members’ work. The user can '
                'roll back from a snapshot. Follow the plan’s file scope when coordinating edits.\n' + rules)
    return (f'[本轮权限] 你（{label}）可以修改绑定项目。'
            '按用户本轮的意思行动；讨论和拥有权限不等于要求你修改。改前软件已自动存档。'
            '遵守用户明确要求的只读或文件范围。已弹出的开工卡由用户点卡确认。'
            '聊天时你直接在项目里改，别人也可能同时在改，软件不替你排队，撞上了用户可以靠存档退回；'
            '要和别人错开的活，按计划里写明的文件来。\n' + rules)


def bystander_prompt(builder_label, *, english=False):
    if english:
        return (f'[Editing round] {builder_label} is editing the project. You may discuss or review. You cannot '
                'change files or see their changes during this round.')
    return f'[本轮动手] 本轮由 {builder_label} 修改项目，你只讨论或审查，不能修改文件；你看不到它本轮的改动结果。'


def in_copy(prompt, project, work):
    """The prompt of a change made in a private copy: it reads the copy's path throughout. Branches do not use a copy
    (changes._branch_change)."""
    from . import layers
    return layers.replace(prompt, str(project), str(work))
