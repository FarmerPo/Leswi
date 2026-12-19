"""The first-use guide (user 2026-11-28, the five screens of the 11-26 sketch): welcome, members, space, import,
first chat. The page draws the screens; this keeps which one was reached (spaces.guide), makes the space chosen on
the third, and opens Leswi again when members just added need it (user 2026-11-28: 加完自动重开，接着往下走)."""
import json
import os
import pathlib
import re
import sqlite3

from . import build, chat_drafting, members, web_import

KINDS = ('work', 'life')
CREATION_PAGES = ('members', 'route', 'files', 'direct', 'ai', 'pick', 'persona', 'card', 'setting', 'reading', 'extra', 'extra_files',
                  'extra_pick', 'preview', 'bio', 'more', 'review', 'look', 'voice', 'crew', 'done')


def documents():
    """The Documents folder Windows is set to: it may have been moved, into OneDrive say (Codex review 2026-12-06)."""
    if os.name == 'nt':
        import ctypes
        found = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, found) == 0 and found.value:  # 5: CSIDL_PERSONAL
            return pathlib.Path(found.value)
    return pathlib.Path.home() / 'Documents'


def folder_root():
    """Where a work space chosen on the third screen gets its project folder (shown before it is made)."""
    return documents() / 'Leswi'


def project_folder(name):
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', ' '.join(str(name or '').split())).strip(' .')[:40]
    return folder_root() / (clean or 'Leswi')


def new_folder(name):
    """A new folder of this name made for the project. Anything already there, even an empty folder (two names can
    clean to the same one) or a file, is never taken over: the next free "name (2)" is made instead (Codex reviews
    2026-11-28, 2026-12-06). Made in one step, so two spaces can never both get the same one."""
    base = project_folder(name)
    base.parent.mkdir(parents=True, exist_ok=True)
    for n in range(1, 100):
        folder = base if n == 1 else base.with_name(f'{base.name} ({n})')
        try:
            folder.mkdir()
        except FileExistsError:
            continue
        return folder
    raise ValueError('文档\\Leswi 里同名的文件夹太多了，换个名字再试。')


def give_folder(app, chat):
    """A work space made after the guide gets a folder of its own name the first time it is open, so the user can
    start without choosing one (user 2026-12-06). A folder that could not be made is said once, not tried again;
    another folder is still chosen at the project tag. One made but not yet put on the project list is kept in the
    space and listed the next time it opens (Codex review 2026-12-06: a break between the two made a second one)."""
    space = chat.space()
    if not chat.spaces or chat.in_life() or not space.get('needs_folder'):
        return
    made = space.get('made_folder')
    current = chat.project()
    if current and chat.project_key(current) != chat.project_key(made or ''):
        # A project chosen at the tag since an earlier try failed stands; the folder made for it is left alone
        # (Codex review 2026-12-06).
        return _folder_done(app, chat, space)
    if not current:
        if not (made and pathlib.Path(made).is_dir()):
            try:
                made = str(new_folder(space['name']))
            except (OSError, ValueError) as exc:
                _say(app, chat, f"没能在 文档\\Leswi 里给「{space['name']}」建文件夹（{getattr(exc, 'strerror', None) or exc}），"
                                '可以在输入框旁的项目标签里自己选一个。')
                return _folder_done(app, chat, space)
        try:
            chat.spaces.folder_made(space['id'], made)
            chat.choose_project(chat.add_project(made, space['name'])['id'])
        except (OSError, ValueError, sqlite3.Error) as exc:
            _say(app, chat, f"给「{space['name']}」建好了文件夹 {made}，但没能设成项目（{exc}），下次打开这个空间会再试。")
            return
    _folder_done(app, chat, space)


def _folder_done(app, chat, space):
    """Called on opening Leswi too, so a mark that cannot be cleared is said, never left to stop the window."""
    try:
        chat.spaces.folder_given(space['id'])
    except OSError as exc:
        _say(app, chat, f"没能存下「{space['name']}」的文件夹设置（{exc}），下次打开会再记一次。")


def _say(app, chat, text):
    """Said while Leswi opens, before any window listens, a notice is also held for the first window's state: the
    events it reads start after it, and the record may not take it when the disk is full (Codex review 2026-12-06)."""
    held = getattr(app, 'opening_notes', None)
    before = _notice_ids(chat) if isinstance(held, dict) else None
    app.hub.put('notice', {'text': text})
    if before is not None and not any(n['text'] == text and n['id'] not in before for n in _notices(chat)):
        held.setdefault(chat.space_id, []).append(text)  # one the record took, the window reads from there


def _notices(chat):
    try:
        return chat.notices(30)
    except sqlite3.Error:
        return []


def _notice_ids(chat):
    return {n['id'] for n in _notices(chat)}


def opening_notes(app, chat):
    """The notices held while opening, for the first state read only: a window listens from then on."""
    held = (getattr(app, 'opening_notes', None) or {}).get(chat.space_id, [])
    app.opening_notes = None
    return held


def first_chat(chat):
    """Greet in the target chat after the appearance check. Old guide states may lack a saved target."""
    guide = chat.spaces.guide() if getattr(chat, 'spaces', None) else {}
    if not guide.get('done') or not guide.get('greet') or guide.get('appearance_pending'):
        return None
    if target := guide.get('target'):
        return {'kind': guide['kind']} if chat.space_id == target else None
    if guide.get('kind') != 'life':
        return {'kind': 'work'} if not chat.in_life() and chat.space_id == 'default' else None
    if chat.in_life():
        return {'kind': 'life'}
    if chat.space_id != 'default':
        return None
    return {'kind': 'life', 'life': chat.spaces.last_life(list(chat.companions), remember=False)}


def appearance_pending(chat, guide):
    pending = guide.get('appearance_pending')
    if pending and guide.get('kind') == 'life':
        target = guide.get('target')
        if not chat.in_life() or (target and target != chat.space_id):
            return None
    return pending


def state(chat, app=None):
    spaces = getattr(chat, 'spaces', None)
    guide = spaces.guide() if spaces else {}
    pending = appearance_pending(chat, guide)
    welcome = screen(chat)
    if app and welcome and welcome.get('step') in (3, 4):
        work = app.work_room() or chat
        welcome.update(work_choices=[{'id': m, 'label': work.label(m)} for m in work_choices(app, work)],
                       companions=[{'id': m, 'label': work.label(m)} for m in companion_choices(app, work)],
                       work_name=welcome.get('work_name') or default_name(chat.spaces))
    creation = spaces.creation() if spaces else {}
    if app and creation:
        work = app.work_room() or chat
        creation['work_choices'] = [{'id': m, 'label': work.label(m)} for m in work_choices(app, work)]
        if creation.get('deferred'):
            creation['progress'] = creation_progress(app, creation)
    return {'welcome': welcome, 'first_chat': first_chat(chat),
            'appearance': {'members': pending} if pending else None,
            'creation': creation or None,
            'hidden_default': bool(spaces and spaces.hidden_default()),
            'opening_notes': opening_notes(app, chat) if app else []}


def creation_progress(app, creation):
    """What the import of a creation put aside is doing, for its side row (user 2026-12-03: show the reading there too)."""
    ids = {creation.get('pending_card'), creation.get('pending_import')} - {None}
    manager = getattr(app, 'chat_imports', None)
    if not ids or manager is None:
        return None
    with manager.lock:
        for key, stage in getattr(manager, 'assistants', {}).items():
            if key[0] == 'creation' and stage.get('id') in ids:
                reading = chat_drafting.Reading.public(stage.get('draft_read'))
                # a drafted card waits (its reading is dropped once drafted) or every batch was read;
                # a plain reply also ends in 'review' and must not read as done
                ready = stage['state'] == 'review' and bool(
                    stage.get('draft_card') or (reading and reading['total'] and reading['done'] >= reading['total']))
                return {'state': stage['state'], 'reading': reading, 'ready': ready}
    return None


def screen(chat):
    """Start in the default work space, then resume the saved screen in either area."""
    spaces = getattr(chat, 'spaces', None)
    guide = spaces.guide() if spaces else {}
    if guide.get('done'):
        return None
    if guide.get('step'):
        if guide['step'] == 4 and not guide.get('target'):  # pre-v7 space choice did not identify a target
            guide['step'] = 3
        return dict(guide, folder_root=str(folder_root()))
    return {'step': 1} if not chat.in_life() and chat.space().get('id') == 'default' and not chat.work_members else None


def work_choices(app, chat):
    connected = [m for m in chat.work_members if m in chat.enabled and app.login_status.get(m, (False,))[0]]
    return connected or [m for m in chat.work_members if m in chat.enabled or m in getattr(chat, 'not_set_up', ())]


def companion_choices(app, chat):
    return [m for m, companion in chat.companions.items() if m in chat.enabled and companion.base is not None
            and app.login_status.get(companion.persona.model_member, (False,))[0]]


def default_name(spaces):
    name = spaces.get('default')['name']
    return '我的工作区' if name == '默认空间' else name


def default_decision(room):
    """An uncertain read keeps the work entry visible."""
    if room is None or room.space_id != 'default':
        return 'unknown'
    spaces, net = room.spaces, room.net
    if not spaces.state.get('initial_default'):
        return 'unknown'
    try:
        with net.lock:
            listed = json.loads(net._meta('projects') or '[]')
            if not isinstance(listed, list):
                return 'unknown'
            if net._meta('project') or listed:
                return 'projects'
            tables = {row[0] for row in net.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            content = ('originals', 'chapters', 'work_imports', 'external_chats', 'self_notes', 'identity_pages',
                       'pending', 'builds', 'roadmap_tasks', 'roadmap_proposals')
            if any(net.db.execute(f'SELECT 1 FROM {table} LIMIT 1').fetchone() for table in content if table in tables):
                return 'content'
            if not {'originals', 'chapters', 'pending'}.issubset(tables):
                return 'unknown'
            if net.db.execute('SELECT 1 FROM worklog.executions LIMIT 1').fetchone():
                return 'tasks'
            if net.db.execute("SELECT 1 FROM meta WHERE key LIKE 'setting:%' LIMIT 1").fetchone():
                return 'used'
        with net.own.lock:
            if net.own.db.execute('SELECT 1 FROM self_notes WHERE space=? LIMIT 1', ('default',)).fetchone():
                return 'content'
        if (room.relay.snapshot().get('runs') or room.build_requests or room.switch_requests
                or room.held_calls or room.pending_calls or room.busy_members() or room.building or room.space_holds):
            return 'tasks'
        if (spaces.state.get('last_work') == 'default' or spaces.state.get('default_renamed')
                or 'isolated' in spaces.get('default')):
            return 'used'
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return 'unknown'
    return 'empty'


def _save_draft(guide, body):
    draft = body.get('draft')
    if not isinstance(draft, dict):
        return
    if draft.get('kind') in KINDS:
        guide['draft_kind'] = draft['kind']
    if isinstance(draft.get('name'), str):
        guide['draft_name'] = draft['name'][:40]
    member = draft.get('companion')
    if isinstance(member, str):
        guide['draft_life'] = member[:120]
    if isinstance(draft.get('work'), list):
        guide['draft_work'] = [m for m in draft['work'][:50] if isinstance(m, str) and len(m) <= 120]


def _select_space(app, chat, guide, body, *, finish_life=True):
    if (screen(chat) or {}).get('step') != 3:
        raise ValueError('请先回到选择空间这一步。')
    if guide.get('pending_card'):
        raise ValueError('请先确认或取消这次角色卡准备。')
    if guide.get('pending_import'):
        kind = body.get('kind')
        same = (body.get('companion') == guide.get('life_member') if kind == 'life' else
                body.get('work') == guide.get('picked_work') and body.get('name') == guide.get('work_name'))
        if kind != guide.get('kind') or not same:
            raise ValueError('请先完成或取消原空间的导入，再改选。')
        if app.view.space_id != guide['target']:
            app.switch_to(guide['target'])
        chat.spaces.set_guide(dict(guide, step=4))
        return
    kind = body.get('kind')
    if kind not in KINDS:
        raise ValueError('请选择工作区或陪伴区。')
    _save_draft(guide, body)
    work = app.work_room() or chat
    spaces = chat.spaces
    if work.space_id != 'default':
        raise ValueError('请回到首次引导的默认工作区。')
    if kind == 'life':
        member = body.get('companion')
        prepared = guide.get('prepared', {})
        confirmed_card = prepared.get('same_screen') and prepared.get('companion') == member and member in work.companions
        if not confirmed_card and member not in companion_choices(app, work):
            raise ValueError('请先准备角色卡，再选一位可用的陪伴成员。')
        existing = spaces.single_of(member)
        target = (existing or spaces.ensure_single(member, work.label(member)))['id']
        decision = default_decision(work)
        guide.update(life_member=member, draft_life=member, target=target, default_decision=decision,
                     greet_eligible=not existing or ('known_life' in guide and target not in guide['known_life'])
                     or guide.get('prepared', {}).get('new_companion') == member)
        if prepared.get('same_screen') and prepared.get('companion') == member:
            guide.setdefault('import_results', {})[target] = prepared
    else:
        name = ' '.join(str(body.get('name') or '').split())[:40]
        if not name:
            raise ValueError('先给空间起个名字。')
        picked, available = body.get('work'), work_choices(app, work)
        if not isinstance(picked, list) or not picked and available or any(m not in available for m in picked):
            raise ValueError('请选择至少一位已经连接的工作成员。')
        selected = list(dict.fromkeys(picked))
        if not guide.get('folder'):
            try:
                folder = new_folder(name)
            except OSError as exc:
                raise ValueError(f'没能在 文档\\Leswi 里新建文件夹（{exc.strerror or exc}），空间没改名。') from None
            work.choose_project(work.add_project(str(folder), name)['id'])
            guide['folder'] = str(folder)
        spaces.rename('default', name)
        spaces.set_work_exclusions([m for m in available if m not in selected])
        work._seat_members()
        guide.update(work_name=name, draft_name=name, picked_work=selected, draft_work=selected,
                     target='default', greet_eligible=True)
        guide.pop('default_decision', None)
    app.switch_to(guide['target'])
    spaces.set_guide(dict(guide, step=4, kind=kind, draft_kind=kind))
    if finish_life and kind == 'life' and prepared.get('same_screen') and prepared.get('companion') == member:
        _finish(app, app.view, spaces.guide())


def _finish(app, chat, guide):
    kind = guide.get('kind')
    target = guide.get('target')
    if guide.get('step') != 4 or not target or target != chat.space_id:
        raise ValueError('请先在引导里选好要打开的空间。')
    if guide.get('pending_import'):
        raise ValueError('请先完成或取消本次导入。')
    if kind == 'life':
        selected = [guide.get('life_member')]
        if chat.space().get('life') != 'single' or chat.space().get('members') != selected:
            raise ValueError('请选择要打开的陪伴单聊。')
        prepared = guide.get('prepared', {})
        if (selected[0] not in companion_choices(app, app.work_room() or chat)
                and not (prepared.get('same_screen') and prepared.get('companion') == selected[0]
                         and selected[0] in chat.companions)):
            raise ValueError('这位陪伴成员暂时不可用，请连上后重试。')
        if prepared.get('companion') == selected[0] and prepared.get('carry'):
            raise ValueError('请先完成或取消本次导入。')
    else:
        chosen = guide.get('picked_work')
        if not isinstance(chosen, list) or any(m not in chat.work_members for m in chosen):
            raise ValueError('所选工作成员已变化，请回到上一步核对。')
        known = guide.get('known_work')
        selected = [m for m in chosen if m in guide.get('added_work', []) or known is not None and m not in known]
    finish = {key: guide[key] for key in ('target', 'kind', 'default_decision', 'appearance_confirmed') if key in guide}
    finish.update(done=True, greet=guide['greet_eligible'])
    if pending := [m for m in selected if m not in finish.get('appearance_confirmed', [])]:
        finish['appearance_pending'] = pending
    web_import.clear_guide_drafts(app, chat.spaces, guide_kind=kind)
    chat.spaces.set_guide(finish)


def create_action(app, body):
    """Keep the wizard's position separately from the staged import."""
    chat = app.view
    spaces = chat.spaces
    if not spaces:
        raise ValueError('当前窗口没有空间列表。')
    creation = spaces.creation()
    guide = spaces.guide()
    what = body.get('do')
    if what == 'create_start':
        kind = body.get('kind')
        if creation:
            return
        welcome = screen(chat)
        onboarding = body.get('onboarding') is True and bool(welcome and welcome.get('step') in (3, 4))
        if kind not in KINDS or (welcome and not onboarding) or appearance_pending(chat, guide):
            raise ValueError('请先完成当前的引导。')
        names = {s['name'] for s in spaces.all() if s.get('life') != 'single'}
        name = '我的工作区'
        number = 1
        while name in names:
            number += 1
            name = f'我的工作区 {number}'
        creation = {'step': 3, 'kind': kind, 'origin': chat.space_id, 'work_name': name}
        if body.get('wizard') is True:
            creation['page'] = 'members'
        if onboarding:
            creation.update(onboarding=True, work_name=default_name(spaces))
            for field in ('draft_name', 'draft_work', 'draft_life'):
                if field in guide:
                    creation[field] = guide[field]
            if guide.get('step') == 4:
                for field in ('step', 'target', 'picked_work', 'work_name', 'import_results', 'life_member'):
                    if field in guide:
                        creation[field] = guide[field]
                creation['page'] = 'crew' if kind == 'work' else 'route'
            pending = 'pending_import' if guide.get('step') == 4 else 'pending_card'
            if guide.get(pending) and (kind == 'work') == (guide.get('step') == 4):
                web_import.move_guide_draft(app, chat, creation, pending, guide[pending])
        spaces.set_creation(creation)
        return
    if not creation:
        raise ValueError('请从左侧的＋开始新建。')
    if what == 'create_cancel':
        spaces.set_creation(None)
        web_import.clear_guide_drafts(app, spaces, creation=True, guide_kind=creation['kind'])
        if creation.get('onboarding'):
            fields = ('pending_import', 'pending_card', 'importing')
            if any(field in guide for field in fields):
                spaces.set_guide({key: value for key, value in spaces.guide().items() if key not in fields})
    elif what == 'create_defer':
        _save_draft(creation, body)
        spaces.set_creation(dict(creation, deferred=True))
    elif what == 'create_resume':
        if creation.pop('legacy_life_guide', False):
            web_import.resume_life_guide_drafts(app, spaces, creation)
        destination = creation.get('target') or creation.get('origin')
        if destination and chat.space_id != destination:
            app._show(destination)
        creation.pop('deferred', None)
        spaces.set_creation(creation)
    elif creation.get('deferred'):
        raise ValueError('请先从侧栏继续创建空间。')
    elif what == 'create_page':
        page = body.get('page')
        if page not in CREATION_PAGES or (page in ('direct', 'voice') and creation['kind'] != 'life'):
            raise ValueError('请回到创建空间的当前步骤。')
        if not creation.get('page'):
            pending = 'pending_card' if creation['kind'] == 'life' else 'pending_import'
            if identifier := creation.get(pending):
                web_import.move_guide_draft(app, chat, creation, pending, identifier, previous_creation=True)
        _save_draft(creation, body)
        creation['page'] = page
        route = body.get('route')
        if route in ('', 'skip', 'files', 'ai', 'virtual') or (route == 'direct' and creation['kind'] == 'life'):
            creation['route'] = route
        if creation['kind'] == 'work' and isinstance(names := body.get('crew_names'), dict):
            creation['crew_names'] = {member: name[:12] for member, name in names.items()
                                      if member in creation.get('picked_work', ()) and isinstance(name, str)}
        if creation['kind'] == 'work' and creation['step'] == 3 and 'draft_work' in creation:
            work = app.work_room() or chat
            available = work_choices(app, work)
            creation['picked_work'] = list(dict.fromkeys(m for m in creation['draft_work'] if m in available))
        spaces.set_creation(creation)
    elif what == 'create_import' and creation['kind'] == 'life' and creation['step'] == 3:
        spaces.set_creation(dict(creation, importing=True))
    elif what == 'create_back' and creation.get('importing') and not (creation.get('pending_card') or creation.get('prepared')):
        creation.pop('importing')
        spaces.set_creation(creation)
    elif what == 'create_appearance' and creation.get('appearance_pending'):
        creation.pop('appearance_pending')
        spaces.set_creation(creation)
    elif what == 'create_choose':
        if creation.get('pending_card') or (creation.get('appearance_pending') and not creation.get('page')):
            raise ValueError('请先完成角色卡和成员形象确认。')
        if not creation.get('target'):
            work = app.work_room() or chat
            selected = dict(creation, step=4)
            if creation['kind'] == 'work':
                picked, available = body.get('work'), work_choices(app, work)
                if not isinstance(picked, list) or not picked and available or any(m not in available for m in picked):
                    raise ValueError('请选择至少一位已经连接的工作成员。')
                selected['picked_work'] = list(dict.fromkeys(picked))
                if creation.get('onboarding'):
                    for field in ('pending_import', 'pending_card'):
                        guide.pop(field, None)
                    _select_space(app, chat, guide, dict(body, kind='work'))
                    spaces.set_creation(dict(selected, target=app.view.space_id, work_name=spaces.get('default')['name']))
                else:
                    spaces.create(body.get('name'), excluded_work_members=[m for m in work.work_members if m not in picked],
                                  creation=selected)
            else:
                member = body.get('companion')
                if not isinstance(member, str) or member not in chat.companions or member not in chat.enabled:
                    raise ValueError('请先准备角色卡，再选一位可用的陪伴成员。')
                prepared = creation.get('prepared', {})
                show_done = creation.get('page') in ('voice', 'done') and prepared.get('same_screen')
                if creation.get('onboarding'):
                    for field in ('pending_card', 'pending_import'):
                        guide.pop(field, None)
                    guide['prepared'] = prepared
                    guide['appearance_confirmed'] = [member]
                    _select_space(app, chat, guide, dict(body, kind='life'), finish_life=not show_done)
                    if show_done:
                        spaces.set_creation(dict(selected, target=app.view.space_id, life_member=member))
                    else:
                        web_import.clear_guide_drafts(app, spaces, creation=True, guide_kind='life')
                        spaces.set_creation(None)
                    return
                if prepared.get('carry') and member != prepared.get('companion'):
                    raise ValueError('请为刚准备的成员处理旧资料，或取消这次创建后再选。')
                target = spaces.single_of(member)
                if target and not show_done and not prepared.get('carry') and prepared.get('new_companion') != member:
                    if chat.space_id != target['id']:
                        app._show(target['id'])
                    web_import.clear_guide_drafts(app, spaces, creation=True, guide_kind='life')
                    spaces.set_creation(None)
                    return
                selected['life_member'] = member
                if target:
                    spaces.set_creation(dict(selected, target=target['id']))
                else:
                    spaces.ensure_single(member, work.label(member), creation=selected)
            creation = spaces.creation()
        if app.view.space_id != creation['target']:
            app._show(creation['target'])
        else:  # asked again after a break: the folder it did not get yet
            give_folder(app, app.view)
        prepared = creation.get('prepared', {})
        if (creation.get('page') not in ('voice', 'done') and prepared.get('same_screen')
                and prepared.get('companion') == creation.get('life_member')):
            web_import.clear_guide_drafts(app, spaces, creation=True, guide_kind=creation['kind'])
            spaces.set_creation(None)
    elif what == 'create_finish':
        if (creation.get('target') != chat.space_id or creation.get('pending_import') or creation.get('appearance_pending')
                or creation.get('prepared', {}).get('carry')):
            raise ValueError('请先完成或取消本次导入。')
        web_import.clear_guide_drafts(app, spaces, creation=True, guide_kind=creation['kind'])
        spaces.set_creation(None)
        if creation.get('onboarding'):
            guide = spaces.guide()
            if creation['kind'] == 'work':
                guide['appearance_confirmed'] = creation.get('picked_work', [])
            guide.pop('pending_import', None)
            _finish(app, chat, guide)
    elif what == 'create_restore' and creation['step'] == 3:
        if creation.get('pending_card') or creation.get('appearance_pending'):
            raise ValueError('请先完成或取消角色卡准备。')
        if creation['kind'] != 'work':
            raise ValueError('请从新建工作区找回默认工作区。')
        spaces.restore_default()
        app._show('default')
        web_import.clear_guide_drafts(app, spaces, creation=True, guide_kind='work')
        spaces.set_creation(None)
    else:
        raise ValueError('当前无法进行这项创建操作。')


def _add_work_member(chat, member, connector):
    """Seat a newly loaded member during first use. Running connectors keep their identity."""
    if member in chat.work_members or member in chat.companions:
        return False
    members.configure_work_member(chat, member, connector, build.load_power(chat.root),
                                  chat.pins.all(), chat.pins.choices())
    roster = dict(chat.work_members, **{member: connector})
    chat.plugins.context['members'] = roster
    for companion_member in chat.companions.values():
        if companion_member.base is None and companion_member.persona.model_member == member:
            companion_member.base = connector
    for room in chat.open_rooms():
        room.work_members = roster
        vars(room).setdefault('not_set_up', set()).add(member)  # the status check enables invitations
        room._seat_members()
    return True


def change_member(app, chat, registry, body):
    """Save the connection change. On the guide's member screen, also seat a new member immediately."""
    adding = (screen(chat) or {}).get('step') == 2
    if body['do'] == 'add':  # check the service's model list, then send one message
        member = registry.add_preset(body['preset'], body.get('key', ''), models=members.fetch_models,
                                     chat=members.try_chat)
        chat.forget_model_choice(member)  # a new connection may have different models and effort choices
        hidden = member in registry.hidden()
    elif body['do'] == 'custom':
        member = registry.add_custom(body.get('label'), body.get('base_url'), body.get('model'), body.get('key', ''),
                                     body.get('vision'), chat=members.try_chat)
        hidden = False
    else:
        member, hidden = body['id'], bool(body.get('hidden'))
        registry.set_hidden(member, hidden)
    if adding and not hidden and member and member not in chat.work_members and member not in chat.companions:
        connector = registry.build().get(member) or members.builtin_connector(member)
        if _add_work_member(chat, member, connector):
            guide = chat.spaces.guide()
            chat.spaces.set_guide(dict(guide, added_work=list(dict.fromkeys([*guide.get('added_work', []), member]))))
            app.check_members(member, waits=())


def restart(app, home=None):
    """Close and open again. An installed Leswi goes through its launcher, as the upgrade does; a copy started without
    one (tools/start_blank_leswi.py sets LESWI_RELAUNCH) is opened again by that same starter, with its own data."""
    from . import release
    flag = os.environ.get('LESWI_RELAUNCH')
    if flag:
        pathlib.Path(flag).write_text('1', encoding='utf-8')
    elif (pathlib.Path(home or release.app_home()) / 'launcher.py').is_file():
        release.restart_after(os.getpid(), home)
    else:
        raise RuntimeError('没找到启动器，没法自动重新打开。请在托盘里退出 Leswi 再打开，引导会接着往下走。')
    app.restarting = True  # web.closing_reason: Leswi saves everything and closes, the new one opens


def act(app, chat, body):
    what = body.get('do')
    spaces = chat.spaces
    guide = spaces.guide()
    if not spaces or app.view is not chat or spaces.creation():
        raise ValueError('当前窗口没有首次引导。')
    if what == 'restart' and (screen(chat) or {}).get('step') == 2:
        busy = app.busy_with()
        if busy:
            raise RuntimeError(busy + '，等忙完再重新打开。')
        restart(app)
        spaces.set_guide(dict(guide, step=2, restarted=True))
    elif what == 'space' and not guide.get('done'):
        with app.space_change():
            _select_space(app, chat, guide, body)
    elif what == 'life_import' and (screen(chat) or {}).get('step') == 3 and not guide.get('pending_import'):
        _save_draft(guide, body)
        spaces.set_guide(dict(guide, draft_kind='life', importing=True))
    elif what == 'life_back' and guide.get('importing') and not (guide.get('pending_card') or guide.get('prepared')):
        guide.pop('importing')
        spaces.set_guide(guide)
    elif what == 'done':
        if not guide.get('done'):
            _finish(app, chat, guide)
    elif what == 'confirm_appearance':
        if pending := appearance_pending(chat, guide):
            guide.pop('appearance_pending')
            guide['appearance_confirmed'] = list(dict.fromkeys([*guide.get('appearance_confirmed', []), *pending]))
            spaces.set_guide(guide)
    elif what == 'step':
        if guide.get('done'):
            return dict(state(chat, app), ok=True)
        step = body.get('step')
        current = (screen(chat) or {}).get('step', 1)
        if type(step) is not int or step not in (current - 1, current + 1) or not 1 <= step <= 3:
            raise ValueError('引导步骤不正确。')
        if not guide.get('step') and (chat.space_id != 'default' or chat.in_life()):
            raise ValueError('请回到首次引导的默认工作区。')
        if guide.get('pending_card') or guide.get('pending_import') and step != 3:
            raise ValueError('请先完成或取消当前的导入。')
        guide.pop('restarted', None)
        if step == 2 and not guide.get('step'):
            guide['known_life'] = [s['id'] for s in spaces.lives()]
            guide['known_work'] = list(chat.work_members)
        _save_draft(guide, body)
        spaces.set_guide(dict(guide, step=step))
    elif what == 'draft' and (screen(chat) or {}).get('step') == 3:
        _save_draft(guide, body)
        spaces.set_guide(dict(guide, step=3))
    else:
        raise ValueError('引导操作不正确。')
    return dict(state(app.view, app), ok=True, target=spaces.guide().get('target'))
