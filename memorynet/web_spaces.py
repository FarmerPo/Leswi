"""Which space the window shows, moved out of web.py, which may only get shorter: switching, a new space, removing
one, and keeping active work spaces open in the background.

Only an explicit companion removal can move the window. Window requests name their room by space ID.
A work space that has been closed by a switch must be reopened before taking requests again.
A removal may still wait for the life room's relay to stop; meanwhile no space change is taken, and switching a
companion on takes the same lock as the removal's last step.
"""
import contextlib
import json
import os
import secrets
import time
import webbrowser
from urllib.parse import urlsplit

from . import chat_media, imported_transcript, life_leftover, monthly_review, notepad, web_files, web_guide, web_import, web_voice
from . import attachments, lanes, web_plugins, web_progress, sidebar_preview, sidebar_preview
from .groupchat import BUSY_CLOSING, SpaceBusy
from .paths import find_edge


# Fixed documentation destinations only: the page cannot ask the OS to open an arbitrary URL or file.
MEMBER_INSTALL_URLS = {
    'codex': 'https://developers.openai.com/codex/cli/',
    'claude': 'https://code.claude.com/docs/en/setup',
}


# These actions address the app, the home window, or a space explicitly named in their own payload.
UNSCOPED_ACTIONS = frozenset({
    'attention', 'attention_settings', 'bye', 'draft', 'embed_model', 'home_window',
    'release_lock_clear', 'space', 'test_queue_clear', 'upgrade',
})


def room_awaits_guide(room):
    guide = room.spaces.guide() if room.spaces else {}
    return bool(web_guide.appearance_pending(room, guide) or (guide.get('step') in (3, 4) and not guide.get('done')))


class SpaceSwitching:
    """Mixed into WebApp; it sets space_lock (reentrant), removing (the name of the space being removed, or None) and
    news."""

    file_drag_grip = None

    def enable_file_drag(self, note):
        if os.name != 'nt' or not find_edge():
            return

        def drag_failed(error):
            note(f'文件拖出失败，Windows 错误码 {getattr(error, "winerror", None)}')
            self.hub.put('file_drag_error', {})

        try:
            from .win_drag import FileDragGrip
            self.file_drag_grip = FileDragGrip(self.root, drag_failed)
        except (AttributeError, OSError) as exc:
            note('未能启用文件拖出按钮：' + str(exc)[:150])

    def prepare_file_drag(self, space, body):
        grip = self.file_drag_grip
        if grip is None:
            return {'ok': False}
        from .win_drag import grip_position
        position = grip_position(body['geometry'])
        if not position:
            return {'ok': False}
        with self.request_space(space) as room:
            path = web_files.drag_copy(room, body['original'], body['index'])
        return {'ok': self.on_tk(lambda: grip.show(position, path))}

    def import_everything(self, passphrase):
        """A whole export from another computer. What is here now moves into a backup folder; logins and keys stay."""
        from . import portable
        path = self.native('open', '全部导入')
        if not path:
            return {'ok': False}

        def close_rooms():
            from . import own
            if self.imported or self.anyone_busy():
                raise RuntimeError('还有任务没结束，请稍后再导入。')
            self.imported = True
            self.chat.close()
            self.chat.net.db.close()
            own.close_all()

        try:
            result = portable.install_all(path, passphrase, self.chat.spaces.root, self.chat.net.protector,
                                          before_switch=close_rooms)
        except Exception:
            if self.imported:
                self.hub.put('restart', {'text': '全部导入没完成，请关闭后重新打开软件，检查并恢复原来的资料。'})
            raise
        originals = sum(c['originals'] for c in result['counts'].values())
        self.hub.put('restart', {'text': f"已导入 {len(result['spaces'])} 个空间、{originals} 条原话。这台电脑原来的内容留在：{result['backup']}。"
                                         '登录和 API 密钥没有带过来，重新打开软件后请重新登录、重新填密钥。请关闭窗口后重新打开软件。'})
        return {'ok': True}

    def open_first(self):
        """Opening Leswi: the room beside, and the folder a space reopened straight away still waits for (Codex
        review 2026-12-06: closed between the switch and the folder, it opens there without passing _show)."""
        self.open_life()
        self.opening_notes = {}  # space id -> notices said before any window listens (web_guide.opening_notes)
        web_guide.give_folder(self, self.view)

    def open_life(self):
        """With a companion, the life area gets a room of its own next to the work space, so talking with her never
        waits for the work side (which may be changing a project for an hour)."""
        chat = self.view
        if not chat.spaces or chat.sibling:
            return
        if chat.in_life():  # Leswi was closed in the life area: the work room opens the last work space
            chat.life_day_activity()
            other = chat.room(chat.spaces.last_work())
        else:
            space_id = chat.spaces.last_life(chat.companions)
            if space_id is None:
                return
            other = chat.room(space_id)
        self._watch_room(other)
        other.caretaker.start()

    @contextlib.contextmanager
    def space_change(self):
        """Held by every change of which space is open; refused while a removal is under way."""
        with self.space_lock:
            if self.removing:
                raise ValueError(f'正在删除空间「{self.removing}」，删完再换空间。')
            yield

    @contextlib.contextmanager
    def request_space(self, space_id, *, discover=False):
        """Resolve the request once, then keep that room open through the last read or write."""
        with self.space_lock:
            room = self.view if discover else self.open_room(space_id)
            if self.imported or room is None or room.closed:
                raise ValueError('空间状态已变化，请确认当前空间后重试。')
            self.request_context.room = room
            try:
                yield room
            finally:
                del self.request_context.room

    def window_action(self, action, body):
        space = body.get('space')
        if action == 'progress_discard_uploads':
            # A cancelled upload can return after a switch has already closed its room.
            draft = body.get('interjection_draft')
            if draft:
                with self.space_lock:
                    self.release_uploads(key for key in body['attachments'] if self.upload_spaces.get(key) == space
                                         and self.upload_drafts.get(key) == draft)
            return {'ok': True}
        if action in ('app_update_check', 'app_update_open'):
            if self.app_updates is None:
                raise ValueError('此版本没有公开版更新入口。')
            if action == 'app_update_check':
                return self.app_updates.check()
            return self.window_action('open_link', {'url': self.app_updates.download_page(body.get('version'))})
        if action == 'member_install':  # available before a new user has created a space
            member = body.get('member')
            if not isinstance(member, str) or member not in MEMBER_INSTALL_URLS:
                raise ValueError('没有这个成员的安装说明。')
            if not webbrowser.open(MEMBER_INSTALL_URLS[member], new=2):
                raise ValueError('没能打开浏览器，请复制安装网址到浏览器打开。')
            return {'ok': True}
        if action == 'open_link':  # user 2026-12-05: a link in the window opens in their own browser, not this Edge
            url = body.get('url')
            try:  # isprintable rejects control, format and Unicode separator chars; .port raises on a bad port
                parts = urlsplit(url) if (isinstance(url, str) and len(url) <= 4096
                                          and all(c.isprintable() and not c.isspace() for c in url)) else None
                ok = (parts and parts.scheme in ('http', 'https') and parts.hostname and parts.port != 0
                      and parts.username is None and parts.password is None)
            except ValueError:
                ok = False
            if not ok:
                raise ValueError('只能打开 http 或 https 网址。')
            if not webbrowser.open(url, new=2):
                raise ValueError('没能打开浏览器，请复制网址到浏览器打开。')
            return {'ok': True}
        if action == 'notepad':  # the user's own notepad: one for the window, no room involved
            return notepad.act(body)
        if action == 'prepare_file_drag':
            return self.prepare_file_drag(space, body)
        if action in ('import_assistant_files', 'import_assistant_find', 'import_assistant_search_folder', 'import_assistant_catalog', 'import_assistant_reference'):
            return web_import.load_files(self, action.removeprefix('import_assistant_'), body)
        if action == 'ping':  # keep the app alive even when the requesting work room has already closed
            with self.space_lock:
                if self.open_room(space) and not self.imported:
                    with self.request_space(space):
                        return self.act(action, body)
                result = self.act(action, body)
                if space is not None and result['upgrade'] is not None:
                    for item in result['upgrade']['unfinished']:
                        item.update(here=False, rollback=False, resuming=False, why='')
                return result
        if action in UNSCOPED_ACTIONS:
            if action == 'draft':
                with self.space_lock:
                    return self.act(action, body)
            return self.act(action, body)
        if action == 'send':
            # Keep the last typing even if a switch has already closed the room.
            with self.space_lock:
                self.keep_send_draft(body, space)
        if action == 'voice_tuning_preview':
            return web_voice.tuning_preview(self, space, body)
        with self.request_space(space) as room:
            if action == 'phone':
                from . import web_phone
                return web_phone.desktop(self, room, body)
            if action.startswith('voice_'):
                return web_voice.act(self, room, action, body)
            if action in ('monthly_review', 'monthly_compare', 'monthly_growth_revoke'):
                return monthly_review.window_action(self, room, action, body)
            if action == 'companion_photos':
                return room.photo_album(body.get('member'), original=body.get('original'))
            if action == 'like_life_photo':
                return room.like_life_photo(body.get('original'))
            if action in ('send', 'question_answer'):
                creation = room.spaces.creation() if room.spaces else {}
                if not creation.get('deferred') and creation.get('target') == room.space_id:
                    raise ValueError('请先完成新建空间，再开始聊天。')
                if room_awaits_guide(room):
                    raise ValueError('请先完成首次引导，再开始聊天。')
            result = self.act(action, body)
            if self.phone and action == 'close_lane' and any(
                    w.chat is room and w.lane == lanes.clean(body.get('lane')) for w in self.phone.routes.values()):
                self.phone.close('thread')
            if self.phone and action in ('project', 'power', 'power_all', 'switch_answer', 'send'):
                self.phone.active()
            return result

    def upload(self, name, raw, *, interjection_draft=None):
        space = self.chat.space_id
        used = sum(len(a.text) for key, a in self.uploads.copy().items()
                   if self.upload_spaces.get(key, space) == space and self.upload_drafts.get(key) == interjection_draft)
        item = attachments.from_bytes(name, raw, used)
        key = secrets.token_hex(8)
        self.uploads[key] = item
        self.upload_spaces[key] = space
        if interjection_draft:
            self.upload_drafts[key] = interjection_draft
        return {'id': key, 'name': item.name, 'kind': item.kind, 'size': len(item.raw), 'chars': len(item.text)}

    def release_uploads(self, ids):
        with self.draft_lock:
            for key in ids:
                self.uploads.pop(key, None)
                self.upload_spaces.pop(key, None)
                self.upload_drafts.pop(key, None)
            for request, pending in list(self.interjection_sends.items()):
                if any(key not in self.uploads for key in pending['uploads']):
                    self.interjection_sends.pop(request)

    def send_message(self, chat, body):
        draft = body.get('draft')
        if not hasattr(getattr(self, 'request_context', None), 'room'):
            self.keep_send_draft(body, chat.space_id)
        ids = body.get('attachments', [])
        if any(self.upload_spaces.get(i, chat.space_id) != chat.space_id for i in ids):
            raise ValueError('附件属于另一个空间，请切回原空间发送。')
        source = chat.interjection_target(body.get('member'), body['interjection']) if 'interjection' in body else None
        if source:
            body = dict(body, lane=lanes.run_lane(chat.net, source), targets=[source['member']], talking_to=source['member'])
        owner = body.get('interjection_draft') if source else None
        if any(self.upload_drafts.get(i) != owner or (source and i not in self.uploads) for i in ids):
            raise ValueError('附件已失效，请重新添加。')
        items = [self.uploads[i] for i in ids if i in self.uploads]
        attachments.check_limits(items)
        text = (body.get('text') or '').strip() or (attachments.ALONE if items else '')
        if not text:
            raise ValueError('消息是空的。')
        # Who the line above the input box named when the user pressed send (user decision 2026-11-11): decided
        # here, not when the worker gets to it, so a message sent right after another keeps its own.
        talking_to = body['talking_to'] if 'talking_to' in body else chat.talking_in(body.get('lane') or '')
        talking_to = talking_to if isinstance(talking_to, str) and talking_to in chat.members else None
        if (targets := body.get('targets')) is not None and (not isinstance(targets, list) or not targets or any(not isinstance(m, str) or m not in chat.enabled for m in targets)):
            raise ValueError('指定的成员不可用，请重新选择。')
        lane = lanes.clean(body.get('lane'))
        install = web_plugins.addon_install_for_message(chat, text, lane, talking_to, targets) if not source and not ids and not body.get('from_phone') else None
        if install:
            talking_to = install['member']
            targets = [talking_to]
        if targets is None and chat.mode(lane) == 'discuss' and chat.preview(text, talking_to, lane).get('pick_discussion'):
            return {'pick_discussion': True}
        if source:
            folder = source['project']  # Even an empty project is pinned, without changing the ordinary composer.
        else:
            project = body.get('project') or None  # the tag beside the input box: this message's project
            folder = chat.choose_project(project)['folder'] if project else chat.project()

        fallback = None
        if source and ids:
            # Share the admission flag across retries for as long as the draft owns these uploads.
            body['request_id'] = str(body.get('request_id') or ids[0])
            request = (chat.space_id, body['request_id'])
            signature = (source['id'], source['member'], folder, lane, text)
            with self.draft_lock:
                if any(i not in self.uploads for i in ids):
                    raise ValueError('附件已失效，请重新添加。')
                fallback = self.interjection_sends.setdefault(request, {'signature': signature, 'uploads': tuple(ids)})
                if fallback['signature'] != signature or fallback['uploads'] != tuple(ids):
                    raise ValueError('这次发送编号已经用于另一条插话。')

        def work():
            self.send_context.draft = draft
            self.send_context.request_id = body.get('request_id')
            self.send_context.window = body.get('send_window')
            self.send_context.uploads = ids
            self.send_context.recorded = False
            try:
                after_user = (lambda user_id: web_plugins.install_from_chat(self, chat, install, user_id)) if install else None
                chat.send(text, attachments=items, talking_to=talking_to,
                          **({'_from_phone': True} if body.get('from_phone') else {}),
                          **({'way': ('single', targets)} if source else {}),
                          **({'_interjection': fallback} if fallback is not None else {}),
                          **({'lane': lane} if lane else {}), **({'targets': targets} if targets is not None else {}),
                          **({'_after_user': after_user} if after_user else {}))
            except Exception as exc:
                self.hub.put('failed', {'text': str(exc), 'request_id': body.get('request_id'),
                                        'recorded': self.send_context.recorded, 'event_space': chat.space_id,
                                        'lane': lane, 'send_window': body.get('send_window')})
        # The space is checked and held in one step, before the thread starts: a switch in between would put
        # the line and its answers into the space switched to (Codex review 2026-11-22).
        chat._space_thread(chat._in(folder, work), space=draft['space'] if draft is not None else None)
        return {'ok': True}

    def keep_send_draft(self, body, space):
        draft = body.get('draft')
        if draft is None:
            return
        chat = self.chat
        known = {s['id'] for s in chat.spaces.all()} if chat.spaces else {chat.space_id}
        if not isinstance(draft, dict) or draft.get('space') != space or space not in known:
            raise ValueError('空间不正确，请重新发送。')
        self.draft(space, draft.get('text'), draft.get('seq'), lane=draft.get('lane') or '')

    def window_read(self, path, query):
        if path.startswith('/api/notepad/'):
            return notepad.image(path.removeprefix('/api/notepad/'))
        if path not in ('/api/state', '/api/messages', '/api/history-members', '/api/notices', '/api/settings', '/api/files', '/api/companion-photo',
                        '/api/imported-transcript') and not path.startswith(('/api/gallery/', '/api/file/', '/api/imported-media/', '/api/progress/')):
            return None
        space = (query.get('space') or [None])[0]  # an empty ID is the single-container room
        with self.request_space(space, discover=path == '/api/state' and space is None) as room:
            if path == '/api/state':
                opened = query.get('open_lane', ()) if query.get('tabs_space') == [room.space_id] else ()
                return (self.state(opened),)
            if path == '/api/messages':
                before = (query.get('before') or [None])[0]
                return (self.messages((query.get('view') or ['all'])[0], int(before) if before else None,
                                      int((query.get('limit') or ['60'])[0]), (query.get('q') or [''])[0],
                                      json.loads(query['lane'][0]) if 'lane' in query else None),)
            if path == '/api/history-members':
                return (self.history_members(),)
            if path == '/api/notices':
                return (room.notices(int((query.get('limit') or ['30'])[0]),
                                     json.loads(query['lane'][0]) if 'lane' in query else None),)
            if path == '/api/settings':
                return (self.settings(),)
            if path.startswith('/api/gallery/'):
                return room.gallery.picture(int(path.removeprefix('/api/gallery/')))
            if path.startswith('/api/progress/'):
                if room.in_life():
                    raise ValueError('这里没有工作进度。')
                eid, _, step = path.removeprefix('/api/progress/').partition('/')
                if step:
                    return web_progress.update_picture(room.net, eid, int(step))
                return (web_progress.updates(room.net, eid, int(query.get('after', ['0'])[0])),)
            if path == '/api/files':
                return (web_files.history(room, query, self.token),)
            if path == '/api/companion-photo':
                return room.photo_album(query.get('member', [''])[0], read=query.get('file', [''])[0])
            if path == '/api/imported-transcript':
                return (imported_transcript.items(room.net, silk_decoder=chat_media.installed_silk_decoder() is not None),)
            if path.startswith('/api/imported-media/'):
                line, index = path.removeprefix('/api/imported-media/').split('/')[:2]
                name, data = imported_transcript.media(room.net, int(line), int(index))
                if name.lower().endswith('.silk') and (decoder := chat_media.installed_silk_decoder()):
                    try:
                        data = chat_media.silk_to_wav(data, decoder)
                    except chat_media.MediaError:
                        raise ValueError('这条微信语音没能解码播放。') from None
                    name = name[:-5] + '.wav'
                return web_files.imported(name, data)
            original, index = path.removeprefix('/api/file/').split('/')[:2]
            return web_files.response(room, original, index, query)

    def track_reply(self, room, kind, data):
        """Keep only the latest visible text, even when the room is not sending events to the window."""
        if (kind not in ('partial', 'reply', 'error', 'free') or not data.get('member')
                or data.get('standalone') or data.get('home')):
            return
        key = (room.space_id, data['member'], data.get('execution') or data.get('attention_execution'))
        if kind == 'partial':
            lanes.tag(room, kind, data)
        with self.hub.lock:
            if kind != 'partial':
                self.live_replies.pop(key, None)
                return
            draft = {k: data[k] for k in ('member', 'execution', 'lane', 'opening', 'text') if k in data}
            if data.get('held') and key in self.live_replies:
                # The full bubble stays visible during file checks. Only its opening survives the final reply.
                draft.update(keep=data['text'], text=self.live_replies[key]['text'])
            if draft['text'].strip():
                self.live_replies[key] = draft
            else:
                self.live_replies.pop(key, None)

    def stream_state(self, room):
        with self.hub.lock:
            partials = [draft for (space, _, _), draft in self.live_replies.items() if space == room.space_id]
            return {'seq': self.hub.seq, 'partials': partials}

    def switch_to(self, space_id):
        with self.space_change():
            return self._show(space_id)

    def space_rows(self, chat):
        if not chat.spaces:
            return []
        life = chat.spaces.lives()
        spaces = (chat.spaces.work()
                  + [s for m in chat.companions for s in life if s.get('life') == 'single' and s['members'] == [m]]
                  + [s for s in life if s.get('life') == 'group']
                  + [s for s in life if s.get('life') == 'single' and s['members'][0] not in chat.companions])
        working = {room.space_id for room in self.rooms() if room is not self.view
                   and (room.busy_members() or room.building or room.space_holds)}
        return [{'id': s['id'], 'name': chat.label(s['members'][0]) if s.get('life') == 'single'
                 and s['members'][0] in chat.companions else s['name'],
                 'life': s.get('kind') == 'life', 'life_type': s['life'] if s.get('kind') == 'life' else '',
                 'members': s.get('members', []), 'unread': chat.pulse.unread(s['id']),
                 'news': self.news.get(s['id'], 0),
                  'working': s['id'] in working,
                  **(sidebar_preview.for_space(self, chat, s) if s.get('kind') == 'life' else {})}
                for s in spaces if s['id'] != 'default' or not chat.spaces.hidden_default()]

    def life_absent(self, chat):
        """Companions this life chat is for who are not in it, and why (2026-12-06: an unticked 瑶 left only 「添加成员」)."""
        if not chat.in_life():
            return []
        # a card whose plugin.json no longer reads has no type left: it is broken, not gone (Codex 12-06)
        plugins = {p['id']: p for p in chat.plugins.all() if p['type'] == 'persona' or not p['type'] and p['problem']}
        space, out = chat.space(), []
        for m in space['members']:
            if m in chat.members:
                continue
            p = plugins.get(m)
            name = p['name'] if p else (space['name'] if space.get('life') == 'single' else m)
            if p is None:
                why = '角色卡不在了'
            elif p['problem']:
                why = '角色卡出错：' + p['problem'][:60]
            elif p['state'] == 'off':
                why = '没有启用'
            elif p['state'] == 'pending':
                why = '角色卡改过，要重新确认'
            else:
                why = '还没载入'
            out.append({'id': m, 'label': name, 'why': why, 'plugin': p is not None})
        return out

    def space_action(self, body):
        what = body.get('do')
        if what in ('create_start', 'create_choose', 'create_import', 'create_back', 'create_page',
                    'create_appearance', 'create_finish', 'create_cancel', 'create_restore',
                    'create_defer', 'create_resume'):
            with self.space_change():
                web_guide.create_action(self, body)
                return self.state()
        if what == 'switch':
            with self.space_change():
                creation = self.view.spaces.creation() if self.view.spaces else {}
                if creation and not creation.get('deferred'):
                    raise ValueError('请先完成新建空间，或选择「最小化」。')
                space = self._show(body['id'])
                return {'space': space} if body.get('snapshot') is False else self.state()
        if self.view.spaces and self.view.spaces.creation():
            raise ValueError('请先完成新建空间。')
        if what == 'create':
            self.create_space(body.get('name'), body.get('switch'))
        elif what == 'create_group':
            self.create_group(body.get('name'), body.get('members'))
        elif what == 'rename':
            self.chat.spaces.rename(body['id'], body.get('name'))
        elif what == 'restore_default':
            with self.space_change():
                self.view.spaces.restore_default()
                self._show('default')
        elif what == 'remove':
            self.remove_space(body['id'])
        elif what == 'remove_life':
            self.remove_space(body['id'], remove_life=True)
        with self.space_lock:
            return self.state()

    def create_space(self, name, switch=False):
        with self.space_change():
            space = self.view.spaces.create(name)
            if switch:
                self._show(space['id'])

    def create_group(self, name, members):
        with self.space_change():
            chat = self.view
            if not isinstance(members, list) or any(not isinstance(m, str) or m not in chat.companions
                                                    or m not in chat.enabled for m in members):
                raise ValueError('请从当前启用的陪伴成员中选择。')
            space = chat.spaces.create(name, 'life', life='group', members=members)
            self._show(space['id'])

    def _show(self, space_id, *, allow_hidden_default=False):
        """Show another space. The other open room is only looked at, never closed: what runs there keeps running."""
        spaces = self.view.spaces
        if space_id == 'default' and not allow_hidden_default and spaces.hidden_default():
            space_id = spaces.guide()['target']
        target_life = spaces.is_life(space_id)
        if self.view.space_id != space_id:
            if self.phone and (target_life or not self.phone.keep_spaces):
                self.phone.close()
            web_voice.cancel_room(self, self.view)
        self.open_life()
        if (room := self.open_room(space_id)) is None:
            room = self.view.life_room() if target_life else self.view._work_room()
            if room is None:
                room = self._open_new_room(self.view, space_id)
            elif target_life:
                try:
                    room.switch_space(space_id)
                except SpaceBusy:
                    room = self._open_new_room(room, space_id)
            else:
                with room.life_lock, room.busy_lock:
                    # An explicitly shared room keeps its own net while the desktop looks elsewhere.
                    if room.busy or room.building or room.space_holds or (self.phone and self.phone.shared(room)):
                        room = self._open_new_room(room, space_id)
                    else:
                        room.switch_space(space_id)
        self.view = room
        for other in room.open_rooms():
            if other.in_life() != room.in_life():
                other.sibling = room
        self.view.spaces.set_current(space_id)
        web_guide.give_folder(self, self.view)
        self.news.pop(space_id, None)
        if self.view.in_life():
            self.view.pulse.note('life', time.time(), chat=space_id)
            self.view.life_day_activity()
        return self.view.space()

    def _open_new_room(self, source, space_id):
        room = source.room(space_id)
        self._watch_room(room)
        room.caretaker.start()
        room._relay_recovery_notice()
        return room

    def rooms(self):
        rooms = self.view.open_rooms()
        return (self.view, *(room for room in rooms if room is not self.view)) if self.view in rooms else rooms

    def open_room(self, space):
        return next((r for r in self.rooms() if r.space_id == space and not r.closed), None)

    def room_notice(self, space, text):
        """A delayed settings result belongs to the room the user asked from."""
        with self.space_lock:
            room = self.open_room(space)
            if room and not self.imported:
                room.on_event('notice', {'text': text})
            else:
                self.hub.put('notice', {'text': text, 'kept': True, 'event_space': space})

    def remove_space(self, space_id, *, remove_life=False):
        """Wait until the room can close before switching away or disabling its companion."""
        with self.space_change():
            self._removal(space_id, remove_life=remove_life)
            if self.phone and self.phone.shared(self.open_room(space_id)):
                self.phone.close()
            was_current = self.view.space_id == space_id
            self.removing = self.view.spaces.get(space_id).get('name') or '这个空间'
        holder = self.open_room(space_id)
        try:
            if holder:
                if holder.in_life():
                    holder.stop_peer_chat()
                holder.stop_for_close()
                holder.caretaker.wait_idle(15)
            with self.space_lock:
                self._remove_now(space_id, remove_life=remove_life)
        except Exception:
            if holder and not holder.closed:
                holder._resume_calls()  # the room stays: its relay goes on
            if remove_life:
                with self.space_lock:
                    if any(s['id'] == space_id for s in self.view.spaces.lives()):
                        if was_current and self.view.space_id != space_id:
                            self._show(space_id)
                        else:
                            self.open_life()
            raise
        finally:
            self.removing = None

    def _removal(self, space_id, *, remove_life=False):
        """Why a removal is refused, and where a work room behind the life area moves, from the state as it is now."""
        spaces = self.view.spaces
        space = spaces.get(space_id)
        if remove_life and space.get('kind') != 'life':
            raise ValueError('只能从这里删除陪伴聊天。')
        if self.view.space_id == space_id and not remove_life:
            raise ValueError('先换到别的空间，再删除这个空间。')
        if space_id == 'default':
            raise ValueError('第一个空间不能删除，可以改名。')
        if not remove_life and space.get('life') == 'single' and space['members'][0] in self.view.companions:
            raise ValueError('先在设置里停用她，再删除和她的单聊。')
        rest = [s['id'] for s in spaces.work() if s['id'] != space_id]
        last = next((i for i in [spaces.state.get('last_work')] + rest if i in rest), None)
        if not last and space.get('kind') != 'life':
            raise ValueError('至少要留一个工作空间。')
        for room in self.rooms():
            if room.space_id == space_id:
                with room.busy_lock:
                    if (any(not entry.get('peer_chat') for entry in room.busy.values())
                            or room.building or room.space_holds):
                        raise RuntimeError(BUSY_CLOSING)
        return last

    def _remove_now(self, space_id, *, remove_life=False):
        last = self._removal(space_id, remove_life=remove_life)
        spaces = self.view.spaces
        space = spaces.get(space_id)
        if self.view.space_id == space_id:
            self._show(spaces.last_work(), allow_hidden_default=spaces.guide().get('target') == space_id)
        holder = next((r for r in self.rooms() if r.space_id == space_id), None)
        if holder and not holder.in_life():
            if self.view.sibling is holder and self.open_room(last) is None:
                holder.switch_space(last)
                holder._resume_calls()
                spaces.set_current(self.view.space_id)
            else:
                holder.close_room()
        elif holder:
            target = spaces.last_life(self.view.companions, excluding=space_id, remember=False)
            if target and self.open_room(target) is None:
                holder.switch_space(target)
                spaces.set_current(self.view.space_id)
                holder._resume_calls()
            else:
                holder.close_room()
        member = space['members'][0] if remove_life and space.get('life') == 'single' else None
        with self.view.life_lock:
            life_leftover.settle(self.view, space_id)  # a bookmark still due there is not written into a removed chat
            disabled = member in self.view.companions
            if disabled:
                self.view.plugins.set_state(member, False)
            try:
                if disabled:
                    self.refresh_companions()
                spaces.remove(space_id)
            except Exception:
                if disabled:
                    self.view.plugins.set_state(member, True)
                    self.refresh_companions()
                raise
            self.view.pulse.forget(space_id)
        self.news.pop(space_id, None)
