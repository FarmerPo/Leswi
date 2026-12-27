"""The window as a web page (user decision: look like the Codex / Claude apps).

The engine is unchanged. This module serves the page on 127.0.0.1 only, guarded by a random token,
pushes the engine's events to the page (server-sent events) and takes the page's actions.
The page opens in a native WebView2 frame on supported Windows, or in Edge app mode.
A hidden Tk root stays on the main thread for the few native things a page cannot do (folder and file
pickers that return real paths) and for the developer-only memory viewer.
"""
import collections
import json
import mimetypes
import os
import pathlib
import queue
import secrets
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from .memory_http import handler_base

from . import attachments, chapters, lanes, modes, private_media, tray, web_avatars, web_guide, web_import_files, web_inventory, web_login, web_model, web_plugins, web_progress, web_spaces
from . import nohome, prompt_locale
if nohome.PRESENT:
    from . import web_yard
else:
    web_yard = nohome
from .desktop_window import WorkSleepGuard, attention, focus_window
from .life_delivery import voice_failure_text
from .members import BUILT_IN, PRESETS, Registry, connection, follow_status
from .paths import ORDINARY, WINDOW_TITLE, data_dir, find_edge
from .secret_scrub import scrub

STATIC = pathlib.Path(__file__).with_name('webui')
COLORS = {'codex': '#0b7a43', 'claude': '#c2622d', 'gpt': '#1d5fbf'}
DEFAULT_THEME = 'light' if ORDINARY else 'dark'
EXTRA_COLORS = ['#7b3fa0', '#a0522d', '#2f6f8f', '#8a6d00', '#5a5a5a']
FIELDS = [('recent_rounds', '最近聊天：轮数', '每轮带给成员最近几轮的原话（你一句加大家的回答算一轮）。0 = 不带。'),
          ('recent_chars', '最近聊天：总字数上限', '0 = 不限。超出时从最新的往前装，最新一条一定会带上。'),
          ('message_chars', '单条聊天：字数上限', '超过的单条只带开头，并注明可按原话编号取全文。0 = 不截断。'),
          ('memory_chars', '书签：常规字数', '每轮带上的"之前聊过的"（每章一行）最多多少字。'),
          ('memory_chars_max', '书签：最多字数', '这一轮新想起来的章节，可以把它撑到多大。'),
          ('fetch_rounds', '翻记录：每轮次数', '接口连接按回复计数；一次回复调用多个记忆工具只算 1 次。0 = 不让翻。'),
          ('fetch_cli_calls', '翻记录：命令行工具次数', '命令行连接每轮最多调用几次记忆工具，每次调用算 1 次；与接口连接的每轮次数分开。0 = 不让调用。'),
          ('fetch_search', '翻记录：每次搜索', '每次最多搜索几个词。'),
          ('fetch_originals', '翻记录：原话条数', '每个成员每轮最多读几条完整原话。'),
          ('gallery_mb', '画廊：上限（MB）', '画出来的图超过这个大小时，先把最旧的、没收藏的原图缩成缩略图。'),
          ('home_command_timeout', '院子：指令等待秒数', '超过这个时间还没有页面回报就算未完成；页面失去回应也用这个时限。当前为暂定值，可调整。')]


def _status_log(member, raw):
    """What a CLI said when it reported "not logged in" (no secrets in it), so the cause can be found later."""
    try:
        f = data_dir() / 'status.log'
        old = f.read_text(encoding='utf-8').splitlines()[-200:] if f.exists() else []
        line = time.strftime('%Y-%m-%d %H:%M:%S') + f' {member} ' + ' | '.join(str(raw).split('\n'))[:400]
        f.write_text('\n'.join(old + [line]) + '\n', encoding='utf-8')
    except OSError:
        pass


def local_time(stamp):
    import datetime
    try:
        return datetime.datetime.fromisoformat(stamp).astimezone().strftime('%Y-%m-%d %H:%M')
    except (TypeError, ValueError):
        return str(stamp)[:16]


class Hub:
    """Engine events, numbered, kept briefly so a page that reconnects misses nothing."""
    def __init__(self):
        self.lock = threading.Lock()
        self.seq = 0
        self.recent = collections.deque(maxlen=1000)
        self.clients = []
        self.keep = None  # (kind, data) -> None: notices are also kept, so a reload still shows them

    def put(self, kind, data):
        if self.keep and kind == 'notice' and not data.get('kept'):
            try:
                self.keep(kind, data)
            except Exception:
                pass
        with self.lock:
            self.seq += 1
            item = {'seq': self.seq, 'kind': kind, 'data': data}
            self.recent.append(item)
            for q in self.clients:
                q.put(item)

    def subscribe(self, since):
        q = queue.Queue()
        with self.lock:
            for item in self.recent:
                if item['seq'] > since:
                    q.put(item)
            self.clients.append(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            if q in self.clients:
                self.clients.remove(q)










yard_root = web_yard.yard_root
if nohome.PRESENT:
    _yard_perceivers = web_yard._yard_perceivers
    _sensed = web_yard._sensed
home_request = web_yard.home_request


class WebApp(web_spaces.SpaceSwitching, web_yard.YardApp, web_avatars.Avatars):
    @staticmethod
    def home_data_dir():
        return data_dir()

    def open_home(self):
        """The home in a window of its own beside the chat (user 2026-11-10), one only: asked again, the open one comes
        to the front. Its page is the yard itself (no frame around it); closing that window is closing the home."""
        if not nohome.PRESENT:
            return {'ok': False, 'error': '这个版本没有家。'}
        if focus_window(HOME_TITLE):
            return {'ok': True, 'focused': True}
        now = time.monotonic()
        if now - self.home_launched < HOME_OPENING:  # started a moment ago, its window not up yet: not a second one
            return {'ok': True, 'opening': True}
        self.home_launched = now
        roster = urllib.parse.quote(json.dumps(self.yard_roster()['members'], ensure_ascii=False))
        self.launch(f'http://127.0.0.1:{self.server.server_port}/yard/dyn.html?t={self.token}&home=1&roster={roster}')
        return {'ok': True, 'opened': True}


    def __init__(self, chat, root=None, *, companion_test=False):
        self.view, self.root = chat, root  # the room the user is looking at (self.chat)
        if getattr(chat, 'pulse', None) is not None:  # shared by all rooms; a switch moves view before it clears unread
            chat.pulse.looking = lambda: self.view.space_id
        self.hub = Hub()
        self.hub.keep = lambda kind, data: self.keep_event(self.chat, kind, data)
        self.send_context, self.request_context = threading.local(), threading.local()
        self.draft_lock = threading.RLock()
        self.news, self.live_replies = {}, {}  # Background notifications and visible drafts, scoped to their space.
        self.space_lock, self.removing = threading.RLock(), None  # web_spaces: no space change while one is removed
        self.lengths = {}  # space folder -> {original id: characters}, for the statistics page
        self._watch_room(chat)
        self.token = secrets.token_urlsafe(24)
        self.uploads, self.upload_spaces, self.upload_drafts = {}, {}, {}
        self.interjection_sends = {}
        self.login_status, self.status_lock = {}, threading.RLock()  # the lock: taken last, never around space_lock
        self.colors = dict(COLORS)
        extra = iter(EXTRA_COLORS)
        for m in chat.members:
            self.colors.setdefault(m, next(extra, '#5a5a5a'))
        self.avatar_version = {}
        self.drawing = set()  # members whose avatar Codex is drawing right now
        self.watcher = None   # watch.Watcher, started by main()
        self.watching = threading.Lock()
        self.app_updates = None
        if ORDINARY:
            from .version import VERSION
            from .watch import AppUpdates
            self.app_updates = AppUpdates(VERSION)
        self.last_seen = time.monotonic()
        self.opened = False
        self.imported = False
        self.companion_test, self.reset_test = companion_test, False
        self.yard_root = yard_root()
        self.bye_at = None
        self.in_tray = self.tray_shown = False  # in_tray: the main window is closed, Leswi goes on (tray.Keeper)
        self.notification_tray = None
        self.server = None
        self.phone = None
        self.release_failed = None  # the last publish that did not pass, for the upgrade button
        self.upgrading = None  # the version being switched to: main() closes Leswi and the launcher opens it
        self.restarting = False  # the first-use guide can reopen Leswi to apply connection changes (web_guide.restart)
        self._home = None  # home.Home, opened the first time the page asks for the yard
        self._homenet = None  # homenet.Home, for the yard's ledger only; opened at the yard's first event
        self.home_lock = threading.Lock()
        self.attention_lock = threading.RLock()
        self.keep_awake_ac = self.attention_settings()['keep_awake_ac']
        self.home_launched = -HOME_OPENING  # when the home window was last started (monotonic)
        self.yard_said = []  # what members said at home, for the open home window's next poll (over their heads)
        self.launch = open_window
        self.open_first()

    # ----- two rooms: a work space and the life area, open side by side (user decision 2026-10-28) ---------------
    @property
    def chat(self):
        return getattr(getattr(self, 'request_context', None), 'room', self.view)

    def _watch_room(self, room):
        room.on_event = lambda kind, data, r=room: self.on_engine_event(kind, data, r)
        room.confirm_computer_use = self.confirm_computer_use
        room.prompt_english = self.prompt_english
        room.viewed = lambda r=room: self.view is r
        room.prepare_home = (lambda: self.yard_engine()) if nohome.PRESENT else None
        web_plugins.watch_room(self, room)
        room.memory_tool_url = lambda: f'http://127.0.0.1:{self.server.server_port}/api/memory_tool' if self.server else None

    def prompt_english(self):
        language = self.attention_settings()['language']
        if language == 'auto':
            client = getattr(self, '_client_system_language', None)
            return client == 'en' if client else prompt_locale.system_english()
        return language == 'en'

    def anyone_busy(self):
        return bool(getattr(getattr(self, 'chat_imports', None), 'active', None)) or any(
            room.busy_members() or room.building or room.space_holds for room in self.rooms())

    # ----- the upgrade button (user request 2026-10-28) -------------------------------------------------------------
    def busy_with(self):
        """What would be cut off by closing Leswi now; '' when nothing is."""
        rooms = self.rooms()
        names = [r.label(m) for r in rooms for m in r.busy_members()]
        if names:
            return '、'.join(dict.fromkeys(names)) + ' 正在忙'
        if getattr(getattr(self, 'chat_imports', None), 'active', None):
            return '正在整理导入的聊天'
        if self.drawing:
            return '正在画头像'
        return '正在处理空间任务' if any(room.building or room.space_holds for room in rooms) else ''

    def upgrade_info(self, home=None):
        """What the button shows. A member's change to Leswi's source is held (user decision 2026-11-01); the button
        offers 发布新版 for the held changes, and switches to a version once it is ready (tests passed)."""
        if ORDINARY:
            return None
        from . import release
        from .version import VERSION
        home = home or release.app_home()
        try:
            state = release.read_state(home)
        except (OSError, ValueError):
            state = {}

        def newer(v):
            try:
                return tuple(map(int, v.split('.'))) > tuple(map(int, VERSION.split('.')))
            except (AttributeError, ValueError):
                return False
        ready = state.get('pending') if newer(state.get('pending')) else None  # a rollback is older: not an upgrade
        try:  # a publish lock naming nobody, and tickets a crashed test keeper left behind (user 2026-11-13)
            from . import testjobs
            lock = release.lock_state(getattr(self.view, 'release_home', None) or home)
            queue = testjobs.stale_tickets()
        except Exception:
            lock, queue = {'state': 'none', 'can_clear': False, 'why': ''}, []
        try:
            # A lock nobody owns tells nothing about a publish: the panel must offer 解除, not a progress bar that
            # never ends (found 2026-11-13: a cut-off lock showed "正在准备新版本" for good).
            preparing = release.progress(home) if lock['state'] in ('none', 'running') else None
        except Exception:
            preparing = None
        rooms = [r for r in (self.view, getattr(self.view, 'sibling', None)) if r]
        queued = any(getattr(r, 'release_pending', 0) > 0 for r in rooms)  # waiting for files or a quiet source first
        try:  # half-done rounds hold back every publish (user decision 2026-11-02)
            unfinished = self.chat.unfinished_changes()
        except Exception:
            unfinished = []
        held = release.unreleased(home)
        return {'version': VERSION, 'ready': ready, 'preparing': preparing, 'upgrading': self.upgrading,
                'failed': self.release_failed if not preparing and not ready else None,
                'busy': self.busy_with() if ready else '',
                'unreleased': len(held), 'queued': queued, 'unfinished': unfinished,
                'lock': lock, 'test_queue': queue}

    def publish(self):
        """The 发布新版 button: the held changes go out as one version."""
        return self.chat.publish_held()

    def upgrade(self, home=None, restart=None):
        from . import release
        info = self.upgrade_info(home)
        if not info or not info['ready']:
            raise RuntimeError('还没有准备好的新版本。')
        if info['busy']:
            raise RuntimeError(info['busy'] + '，等忙完再升级。')
        (restart or release.restart_after)(os.getpid(), home)
        self.upgrading = info['ready']  # main() sees it, saves everything and closes; the launcher opens the new one
        return {'ok': True, 'version': info['ready']}

    # Drafts are separate from chat records. Sequence tombstones prevent late requests resurrecting sent text.
    def drafts(self):
        try:
            value = json.loads((data_dir() / 'drafts.json').read_text(encoding='utf-8'))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def draft(self, space, text=None, seq=None, clear=False, lane=''):  # each tab its own (user 2026-11-19)
        if not isinstance(space, str) or not space or not isinstance(lane, str):
            raise ValueError('空间不正确。')
        with self.draft_lock:
            all_drafts, space = self.drafts(), space + ('\n' + lane if lane else '')  # the main tab keeps the old key
            old = all_drafts.get(space, {})
            if not isinstance(old, dict) or type(old.get('seq')) is not int or not isinstance(old.get('text'), str):
                old = {'seq': -1, 'text': ''}
            if text is None and not clear:
                return old
            if type(seq) is not int or seq < 0:
                raise ValueError('草稿序号不正确。')
            if clear:
                if old['seq'] != seq:
                    return old
                text = ''
            elif not isinstance(text, str) or seq <= old['seq']:
                return old
            all_drafts[space] = {'seq': seq, 'text': text}
            folder = data_dir()
            folder.mkdir(parents=True, exist_ok=True)
            temp = folder / ('drafts.' + secrets.token_hex(8) + '.tmp')
            try:
                temp.write_text(json.dumps(all_drafts, ensure_ascii=False), encoding='utf-8')
                os.replace(temp, folder / 'drafts.json')
            finally:
                if temp.exists():
                    temp.unlink()
            return all_drafts[space]

    def occupied_lane_names(self, space, open_lanes=()):
        """Names also held by drafts or tabs opened only in the requesting window."""
        if not isinstance(open_lanes, (list, tuple)) or any(not isinstance(name, str) for name in open_lanes):
            raise ValueError('附栏名单不正确。')
        head = space + '\n'
        drafted = {key[len(head):] for key, value in self.drafts().items() if key.startswith(head)
                   and isinstance(value, dict) and isinstance(value.get('text'), str) and value['text'].strip()}
        return drafted | {name for name in open_lanes if name and lanes.clean(name) == name}

    # ----- events --------------------------------------------------------------------------------
    HIDDEN_PASS = {'status', 'avatar', 'restart', 'companion_ping', 'failed', 'renamed'}

    @staticmethod
    def keep_event(room, kind, data):
        """Notices and a member's failure stay in the room's record, so a reload or a switch of space still shows them
        (found 2026-10-29: they only flashed by). Publish results are kept by the room itself (GroupChat._release_done)."""
        if data.get('kept'):
            return
        scope = {'lane': data['lane']} if 'lane' in data else {}
        if kind == 'notice' and data.get('kind') == 'review_feedback':
            room.keep_notice(data.get('text', ''), 'review_feedback', after=data.get('after'))
        elif kind == 'notice':
            room.keep_notice(data.get('text', ''), **scope)
        elif kind == 'error' and data.get('member') and data.get('stopped'):
            room.keep_notice(f"{room.label(data['member'])} {data.get('text', '')}", **scope)
        elif kind == 'error' and data.get('member'):
            room.keep_notice(f"{room.label(data['member'])}{' 这次没能参与讨论' if data.get('joint') else ' 未能回答'}：{data.get('text', '')}", 'error', **scope)
        data['kept'] = True

    @staticmethod
    def log_import_error(action, exc):
        import traceback
        crash_note(f'导入助手操作失败（{action}）：\n' + scrub(''.join(traceback.format_exception(exc))))

    def on_engine_event(self, kind, data, room=None):
        data = json.loads(json.dumps(data, ensure_ascii=False, default=str))
        if kind in ('yard_output', 'yard_reply', 'home_brake', 'home_automation'):
            # Over her head only what she said aloud (home_say, user 2026-11-10); a home round's other words are her
            # thoughts and are not sent here. (yard_reply is still taken from anything that sends one.)
            items = data.get('items', []) if kind == 'yard_output' else [{'say': data.get('text')}] if kind == 'yard_reply' else []
            said = []
            for item in items or []:
                if isinstance(item, dict) and item.get('say'):
                    line = {'member': data.get('member'), 'text': str(item['say'])[:500]}
                    if item.get('expression'):
                        line['expression'] = item['expression']
                    said.append(line)
            if data.get('member') and said:
                with self.home_lock:  # (the home is a window of its own: it takes these with its poll, not the chat's events)
                    self.yard_said = (self.yard_said + said)[-20:]
                    if getattr(self, '_homenet', None) is not None:
                        self._homenet.output_ready.set()
            self.hub.put(kind, data)
            return
        source = room or self.chat
        self.track_reply(source, kind, data)
        try:
            self.keep_event(source, kind, data)
        except Exception:
            pass
        # A file checkpoint can finish inside a live round; a parallel release can leave the member busy.
        intermediate = (kind in ('build_done', 'free') and
                        (data.get('still_busy') or (kind == 'build_done' and data.get('execution'))
                         or data.get('member') in source.busy_members()))
        if (not intermediate and not data.get('home') and not data.get('background_draw')
                and kind in {'reply', 'free', 'build_done', 'error', 'release_done', 'build_request',
                             'switch_request', 'slip_request', 'skill_request', 'call_held', 'call_stopped'}
                and not (kind == 'free' and source.in_life())):
            # Forward attention events even from a room other than the one currently displayed.
            fields = ('member', 'id', 'execution', 'ok', 'stopped', 'version')
            event = {k: data[k] for k in fields if k in data}
            if data.get('attention_execution'): event['execution'] = data['attention_execution']
            event['scope'] = source.space_id
            if kind == 'reply' and (member := data.get('member')):
                event.update(label=source.label(member), avatar=self.avatar_url(member))
            self.hub.put('attention_event', {'kind': kind, 'event': event})
        # An interjection delivered mid-round names its own request; it is not the message that started the round.
        if kind in ('user', 'send_routing') and 'request_id' not in data and getattr(self.send_context, 'request_id', None):
            data.update(request_id=self.send_context.request_id, send_window=getattr(self.send_context, 'window', None))
            if kind == 'user':
                self.send_context.recorded = True
                self.release_uploads(getattr(self.send_context, 'uploads', ()))
            draft = getattr(self.send_context, 'draft', None) if kind == 'user' else None
            if draft:
                try:
                    self.draft(draft['space'], seq=draft['seq'], clear=True, lane=draft.get('lane') or '')
                except OSError:
                    pass  # the message is already recorded; never report it as unsent
        if kind == 'release_done':
            from . import release
            if not data.get('ok'):  # the window shows this event's detail too: its first line must stay
                data['detail'] = release.short_detail(data.get('detail', ''))
            self.release_failed = None if data.get('ok') else {'stage': data.get('stage'), 'detail': data['detail']}
        member = data.get('member') if kind == 'reply' else None
        if member and self.login_status.get(member, (True,))[0] is False and not data.get('error'):
            self.check_members(member)  # she just answered, so she is logged in: the red mark must not stay
        if room is not None and room is not self.view and kind not in self.HIDDEN_PASS:
            if kind == 'reply' and data.get('answer'):
                pass  # her answer in a single chat: the room counts it unread itself (life_delivery._answer_unseen)
            elif not intermediate:
                self._news(room, kind, data)  # the room the user is not looking at: its messages stay in its history
            if kind == 'user' and data.get('request_id'):
                self.hub.put('send_recorded', {'request_id': data['request_id'], 'send_window': data.get('send_window')})
            return
        space = source.space_id
        lanes.tag(source, kind, data)  # which tab of the chat it belongs under
        if kind in ('user', 'reply') and data.get('id'):
            data['files'] = self.files(data['id'], source)
            web_progress.timing(source, data)
            if kind == 'reply' and data.get('member') in source.companions:
                original = source.net.care_original(data['id'])
                if original:
                    if 'prompt_details' in original:
                        data['prompt_details'] = original['prompt_details']
                    if failure := voice_failure_text(original.get('voice_reply')):
                        data['voice_failure'] = failure
        if data.get('gallery') is not None:
            data['gallery'] = [self.picture_info(i, source) for i in data['gallery']]
        if source.space_id == space:
            if kind not in self.HIDDEN_PASS:
                data['event_space'] = space
            self.hub.put(kind, data)

    def _news(self, room, kind, data):
        """A short line about the other room, for the dot on its space and a passing note."""
        who = room.label(data['member']) if data.get('member') else ''
        if kind == 'reply':
            text = f'{who} 回复了'
        elif kind == 'build_done':
            text = f'{who} 改完了项目'
        elif kind == 'release_done':
            text = f"新版本 {data['version']} 已准备好" if data.get('ok') else '这次没有发布新版本'
        elif kind == 'error':
            text = f'{who} 已停止' if data.get('stopped') else f'{who} 没能完成'
        elif kind == 'build_request':
            text = '团队任务有一张卡等你处理' if data.get('team_choice') or data.get('team_plan') else f"{data.get('label', who)} 想动手改项目，等你点头"
        elif kind in web_plugins.CARD_NEWS:
            if kind == 'chat_import_card' and room.space().get('life') == 'single':
                return
            text = web_plugins.CARD_NEWS[kind]
        elif kind == 'switch_request':
            text = f"{data.get('label', who)} 问要不要切到「{data.get('name', '')}」"
        elif kind == 'call_held':  # the card waits in that room (state held_calls); here only who it is for
            text = f"{data.get('from_label', '')} 想交给 {data.get('to_label', '')} 接着做，停在那边等你点"
        else:
            return
        space = room.space()
        self.news[space['id']] = self.news.get(space['id'], 0) + 1
        self.hub.put('space_news', {'id': space['id'], 'name': space['name'], 'text': text, 'count': self.news[space['id']]})

    def picture_info(self, item, chat=None):
        """What the page needs to show one gallery picture."""
        chat = chat or self.chat
        task = chat.gallery.task(item['task'])
        days = max(0, 30 - int((time.time() - item['created']) // 86400))
        space = urllib.parse.quote(chat.space_id, safe='')
        return dict(item, url=f"/api/gallery/{item['id']}?t={self.token}&v={int(item['full'])}{int(item['final'])}&space={space}",
                    subject=task['subject'][:40], days_left=days if item['full'] and not item['favorite'] else None)

    def files(self, original_id, chat=None):
        from .web_files import describe
        return describe(chat or self.chat, original_id, self.token)

    def check_members(self, only=None, waits=(3, 8)):
        def ask(connector):
            try:
                return connector.status()
            except Exception as exc:
                return False, str(exc)[:80]

        def work(m, connector):
            ok, text = ask(connector)
            # Found 2026-10-28: Codex showed "未登录" on every start, yet was logged in a moment later.
            # A "not logged in" is asked again before it is shown, and what the CLI said is kept (status.log).
            for wait in waits if not ok else ():
                raw = getattr(connector, 'last_status_raw', '')
                if raw:
                    _status_log(m, raw)
                time.sleep(wait)
                ok, text = ask(connector)
                if ok:
                    break
            self.record_status(m, ok, text)

        everyone = dict(getattr(self.chat, 'work_members', {}), **self.chat.members)  # also the room not looked at
        companions = getattr(self.chat, 'companions', {})
        for m, connector in list(everyone.items()):  # each on its own: one slow member never holds up the rest
            if (not only or m == only) and m not in companions:
                threading.Thread(target=work, args=(m, connector), daemon=True).start()
        if only in companions and companions[only].base is not None:
            # She is never asked herself: the model she borrows now is, and its answer reaches her through
            # record_status (Codex 12-06: reading its last failure again kept her red after she had answered).
            model = companions[only].persona.model_member
            threading.Thread(target=work, args=(model, everyone.get(model, companions[only].base)), daemon=True).start()
        elif not only or only in companions:
            self.follow_companions(only)  # what her model said, or no model at all

    def refresh_companions(self):
        """The companions built again from their cards, each with her model's status (every caller wants both)."""
        self.chat.refresh_companions()
        self.follow_companions()

    def follow_companions(self, only=None):
        """Each companion's status from what is known of the model she borrows now. Called after the companions are
        built again (switched on, model changed, card edited) so a model checked earlier is not 检查中 for ever and a
        model swapped away is not followed any more (Codex review 12-06). No model to borrow is final at once.
        Under status_lock, like record_status: a late answer of the old model, or the new model's answer just in,
        is written wholly before or wholly after this, never in between (Codex review 12-06, the third)."""
        with self.status_lock:
            for pid, c in list(getattr(self.chat, 'companions', {}).items()):
                if only and pid != only:
                    continue
                if c.base is None:
                    self.record_status(pid, False, '缺少借用的模型')
                elif c.persona.model_member in self.login_status:
                    self.record_status(pid, *c.follow(*self.login_status[c.persona.model_member]))
                elif self.login_status.pop(pid, None) is not None:  # her model still being checked: its answer comes on
                    self.hub.put('status', {'member': pid, 'ok': None, 'text': '检查中…'})

    def record_status(self, m, ok, text):
        """One member's answer to "are you signed in": kept, followed by both rooms, sent to the page."""
        with self.status_lock:
            self.login_status[m] = (bool(ok), str(text)[:40])
            follow_status(self.rooms(), m, ok, self.login_status[m][1])
            self.hub.put('status', {'member': m, 'ok': bool(ok), 'text': str(text)[:40]})
            # A companion is as signed in as the model she borrows, also when only the work room asked it, and again
            # once it is back (Codex 12-06: started in work, the life chat still said 检查中, later still 未登录).
            # The companions are read here, under the lock: one rebuilt for a new model no longer follows the old one.
            for pid, c in list(getattr(self.chat, 'companions', {}).items()):
                if pid != m and c.base is not None and c.persona.model_member == m:
                    self.record_status(pid, *c.follow(ok, text))

    # ----- what the page reads -------------------------------------------------------------------
    def state(self, open_lanes=()):
        from .version import VERSION
        chat = self.chat
        busy = chat.busy_members()
        last = chat.last_build()
        return {
            'version': VERSION, 'dev': chat.developer_mode(), 'mode': chat.mode(), 'home': nohome.PRESENT,
            'window_title': WINDOW_TITLE,
            'file_drag_grip': self.file_drag_grip is not None,
            'modes': [{'id': m, 'label': label, 'hint': modes.MODE_HINTS[m]} for m, label in modes.MODES.items() if m != 'team' or not chat.in_life()],
            'joint_members': chat.joint_members(),
            'discussions': chat.discussion_state(),
            'talking_to': {'member': chat.talking_to, 'label': chat.label(chat.talking_to)} if chat.talking_to else None,
            'lane_talking_to': {n: {'member': m, 'label': chat.label(m)} for n, m in chat.lane_talking().items()},  # each tab its own
            'lanes': lanes.all_lanes(chat.net),
            'lane_titles': lanes.titles(chat.net, self.occupied_lane_names(chat.space_id, open_lanes)),
            'members': [dict(connection(m, c, chat.label(m), self.login_status.get(m)), nicks=chat.names.get(m).get('nicks', []),
                             color=self.colors.get(m, '#3d6fa8'), enabled=m in chat.enabled,
                             avatar=self.avatar_url(m),
                             custom_avatar=self.custom_avatar(m) is not None,
                             can_choose_model=m in chat.work_members and m not in chat.companions and hasattr(c, 'model'),
                             selected_model=getattr(c, 'model', None) or '', effort=getattr(c, 'effort', ''),
                             busy=m in busy, task=busy.get(m, {}).get('task', ''),
                             build_progress=busy.get(m, {}).get('build_progress'))
                        for m, c in chat.members.items()],
            'history_members': self.history_members(),
            'avatar_members': [{'id': m, 'label': chat.label(m),
                                'avatar': self.avatar_url(m),
                                'custom_avatar': self.custom_avatar(m) is not None}
                               for m in dict(chat.work_members, **chat.companions)],
            'spaces': self.space_rows(chat),
            'life': chat.in_life(),
            'companion_test': self.companion_test,
            'power_on': chat.power_on(),  # the one button: maximum permissions for the work members in change rounds
            'life_unread': chat.pulse.unread(),
            'life_wait': chat.life_delivery_status(),
            'group_members': [{'id': m, 'label': chat.label(m)} for m in chat.companions if m in chat.enabled],
            'life_absent': self.life_absent(chat),
            'space': chat.space(), 'project': chat.project(), 'projects': chat.projects(),
            'rollback': bool(last and last['git'] and last['after'] and not last['rolled_back'] and not chat.mixed_with(last)),
            'rollback_blocked': chat.mixed_with(last) if last and last['git'] and last['after'] and not last['rolled_back'] else '',
            'skill_requests': [lanes.card(chat.net, r) for r in chat.skill_request_cards()],
            'build_requests': [lanes.card(chat.net, r) for r in chat.build_request_cards()],
            **web_plugins.room_cards(self, chat),
            'switch_requests': [lanes.card(chat.net, {k: v for k, v in r.items() if k != 'text'}) for r in chat.switch_requests.values()],
            'held_calls': chat.held_call_cards(),  # calls the chain limit stopped: a reload shows the button again
            'progress': chat.progress_state(),
            # a companion's slips for the work group waiting for the user's one 确定, from the meeting book (roadmap 30)
            'slip_requests': chat.slip_requests() if chat.in_life() else [],
            'labels': {'plugin:' + p['id']: p['name'] for p in chat.plugins.all()},  # drawing plugins speak in the chat too
            'tray': self.tray_shown and not self.imported,  # closing the window then keeps Leswi (and every round) going
            **web_guide.state(chat, self),
            **self.stream_state(chat),
        }

    def history_members(self):
        """The side history's speaker list; the page asks again on opening it, a member's first reply adds one."""
        return [{'id': m, 'label': self.chat.label(m)} for m in self.chat.spoken_members()]

    def messages(self, view='all', before=None, limit=60, query='', lane=None):
        out = []  # lane: only that side thread's (the chat under its tab); None: all of them (the side history)
        page = self.chat.search_history(query, view, brief=True) if query else self.chat.history_page(view, before=before, limit=limit, lane=lane, brief=True)
        for item in reversed(page):
            web_progress.timing(self.chat, item)
            item['created'] = local_time(item['created'])
            item['files'] = self.files(item['id'])
            item['gallery'] = [self.picture_info(i) for i in self.chat.gallery.for_reply(item['id'])] if item['member'] else []
            item['label'] = '你' if item['member'] is None else self.chat.label(item['member'])
            if not self.chat.developer_mode():
                item['model'] = ''  # which model version answered: the developer's view only
            out.append(item)
        return out

    def settings(self):
        from . import release
        from .version import VERSION as running
        chat = self.chat
        try:
            state = {} if ORDINARY else release.read_state(release.app_home())
        except Exception:
            state = {}
        registry = Registry(chat.root)

        def newer(v):  # a failure is news only while nothing newer has opened since (0.1.17 stayed shown at 0.1.53)
            try:
                return tuple(map(int, v.split('.'))) > tuple(map(int, running.split('.')))
            except (AttributeError, ValueError):
                return False
        failed = (state.get('failed') or [None])[-1]
        info = {'attention': self.attention_settings(), 'dev': chat.developer_mode(), 'version': running,
                'companion_test': self.companion_test, 'app_updates': self.app_updates is not None,
                'pending': state.get('pending'), 'previous': state.get('previous'),
                'failed': failed if failed and newer(failed.get('version')) else None,
                'presets': [{'id': k, 'label': v['label'], 'hint': v['key_hint'], 'local': bool(v.get('local')),
                             'replaces': v.get('member', '')} for k, v in PRESETS.items()],
                'added': [{'id': i['id'], 'label': i['label'], 'model': i['model'], 'preset': i.get('preset', i['id']),
                           'has_key': registry.keys.load(i['id']) is not None} for i in registry.added()],
                'builtin': [{'id': m, 'label': chat.label(m), 'hidden': m in registry.hidden()} for m in BUILT_IN]}
        everyone = dict(chat.work_members, **chat.companions)
        # every member's, whichever room is shown (Codex 11-22: from the life area the built-in cards were gone)
        info['connections'] = [connection(m, c, chat.label(m), self.login_status.get(m)) for m, c in everyone.items()]
        info['names'] = [{'member': m, 'label': chat.label(m), 'original': getattr(c, 'default_label', chat.label(m)),
                          'nicks': chat.names.get(m).get('nicks', [])} for m, c in everyone.items()]
        info['draw_engine'] = chat.draw_engine()
        try:
            info['watch'] = {'state': json.loads((data_dir() / 'watch.json').read_text(encoding='utf-8')),
                             'repairs': not ORDINARY and self.watcher is not None and self.watcher.source() is not None}
        except Exception:
            info['watch'] = {'state': {}, 'repairs': False}
        # the user's standing agreements, sent to every member every round (chapters.standing; one per line)
        info['standing'] = chapters.standing_list(chat.net)
        if chat.spaces:  # backups made by themselves (backup.py), to go back to
            from . import backup
            info['backups'] = {'items': backup.all_backups(chat.spaces.root), 'pending': backup.pending_restore(chat.spaces.root)}
        info['power'] = [dict(v, member=m, label=chat.label(m)) for m, v in chat.power_members().items()]
        info['joins_work'] = chat.joins_work()
        info['companion_features'] = chat.pulse.features()
        info['companion_web_search'] = chat.pulse.web_search()
        info['companion_reach'] = chat.pulse.reach()
        info['skills'] = web_plugins.skill_listing(chat)
        # the work library is ticked per work space (skills.Skills.set_spaces); the life area keeps its own library
        info['skill_spaces'] = [] if chat.in_life() or not chat.spaces else [{'id': s['id'], 'name': s['name']} for s in chat.spaces.work()]
        info['plugins'] = web_plugins.listing(chat)
        drawers = chat.drawers()
        info['drawers'] = [{'id': d, 'label': chat.label(d)} for d in drawers]
        info['default_drawer'] = drawers[0] if drawers else None
        info['inventory'] = web_inventory.listing(chat, info)
        info['gallery'] = {'usage': chat.gallery.usage(), 'cap': chat.net.setting('gallery_mb'), 'count': len(chat.gallery.all())}
        if info['dev']:
            info['fields'] = [{'key': k, 'label': label, 'hint': hint,
                               'value': self.yard_engine().command_timeout if k == 'home_command_timeout' else chat.net.setting(k)}
                              for k, label, hint in FIELDS if nohome.PRESENT or k != 'home_command_timeout']
            info['stats'] = [dict(r, label=chat.label(r['member'])) for r in chat.stats_summary()]
            info['errors'] = [dict(e, label=chat.label(e['member'])) for e in chat.recent_errors(50)]
            info['misjudges'] = chat.misjudges(50)
            info['caretaker'] = self.caretaker_info()
            from . import versions
            pins = chat.pins.all()
            info['versions'] = [{'member': m, 'label': chat.label(m), 'current': chat.net._meta('model:' + m) or '',
                                 'seen': versions.seen_models(chat.net, m), 'pinned': pins.get(m, ''),
                                 'can_pin': hasattr(c, 'model')}
                                for m, c in chat.members.items()]
        return info

    def attention_settings(self, changes=None):
        """Machine-wide UI preferences, independent of spaces and browser ports (language/theme: 'auto' follows the system)."""
        path = data_dir() / 'attention.json'
        choices = {'language': ('auto', 'zh', 'en'), 'theme': ('dark', 'light', 'auto')}
        problems = {'keep_awake_ac': '防止自动睡眠只能选开或关。',
                    'work_space_order': '工作区顺序必须是不重复的空间列表。', 'language': '界面语言只能选跟随系统、中文或 English。', 'theme': '外观只能选深色、浅色或跟随系统。'}
        with self.attention_lock:
            # life_hidden: the companion area put out of sight (user 2026-12-03); kept here so a new port does not show it again
            settings = {'sound': True, 'popup': True, 'keep_awake_ac': True, 'language': 'auto', 'theme': DEFAULT_THEME, 'life_hidden': False, 'work_space_order': []}
            if ORDINARY:
                try:
                    language = path.with_name('install-language').read_text(encoding='ascii').strip()
                    if language in ('zh', 'en'):
                        settings['language'] = language
                except (OSError, ValueError):
                    pass
            def ok(k, v):
                if k == 'work_space_order':
                    return (isinstance(v, list) and len(v) <= 2000 and all(isinstance(i, str) and 0 < len(i) <= 128 for i in v)
                            and len(set(v)) == len(v))
                return v in choices[k] if k in choices else type(v) is bool
            try:
                saved = json.loads(path.read_text(encoding='utf-8'))
                settings.update({k: saved[k] for k in settings if ok(k, saved.get(k))})
            except (OSError, ValueError, AttributeError, TypeError):
                pass
            if changes is not None:
                for key in settings:
                    if key in changes and not ok(key, changes[key]):
                        raise ValueError(problems.get(key, '提醒开关只能是开或关。'))
                    settings[key] = changes.get(key, settings[key])
                path.parent.mkdir(parents=True, exist_ok=True)
                temp = path.with_suffix('.tmp')
                try:
                    temp.write_text(json.dumps(settings), encoding='utf-8')
                    os.replace(temp, path)
                    self.keep_awake_ac = settings['keep_awake_ac']
                finally:
                    temp.unlink(missing_ok=True)
            return settings

    # ----- what the page does --------------------------------------------------------------------
    def act(self, action, body):
        if action == 'embed_model': return web_model.act(self, body)  # scopes only its room accesses, not SHA-256
        chat = self.chat
        if ORDINARY and action in ('publish', 'upgrade', 'version_rollback', 'release_lock_clear', 'test_queue_clear',
                                   'unfinished_rollback', 'unfinished_resume', 'unfinished_finished'):
            raise RuntimeError('普通版不提供开发版的发布操作。')
        if action == 'reset_companion_test':
            if not self.companion_test or body.get('confirm') is not True:
                raise ValueError('请在陪伴测试副本内确认清理。')
            self.reset_test = self.restarting = True
            return {'ok': True}
        if (done := web_plugins.act(self, action, body)) is not None:
            return done
        if action == 'attention_settings':
            if body.get('system_language') in ('zh', 'en'):
                self._client_system_language = body['system_language']
            changes = {key: value for key, value in body.items() if key not in ('space', 'system_language')}
            return self.attention_settings(changes or None)
        if action == 'attention':
            return attention(self, body)
        # The group board (群待办) and the roadmap (路线图) were removed by the user 2026-11-06: members used them as
        # reasons not to act. Their tables stay in old containers, unread.
        if action == 'member_models':
            return chat.member_models(body['member'])
        if action == 'model_choice':
            chat.set_model_choice(body['member'], body.get('model', ''), body.get('effort', ''), validate=True,
                                  home_effort=body.get('home_effort'))
            return self.state(body.get('open_lanes', ()))
        if action == 'ping':
            executions = []
            for room in (chat, getattr(chat, 'sibling', None)):
                if room is not None:
                    executions.extend({**e, 'attention_scope': room.space_id}
                                      for e in room.progress_state().get('executions', []))
            return {'ok': True, 'phone': bool(self.phone and self.phone.active()), 'upgrade': self.upgrade_info(), 'attention_progress': {'executions': executions},
                    'embed_recheck': bool(getattr(self, 'embed_download', None) and self.embed_download.needs_check()),
                    'app_update': self.app_updates.available if self.app_updates else None}
        if action == 'home_window':
            return self.open_home()
        if action == 'upgrade':
            return self.upgrade()
        if action == 'publish':
            return dict(self.publish(), upgrade=self.upgrade_info())
        if action == 'unfinished_rollback':  # 退回 on a half-done round that holds back the publish
            changed = chat.rollback(int(body['build_id']))
            return {'ok': True, 'count': sum(len(v) for v in changed.values()), 'upgrade': self.upgrade_info()}
        if action == 'unfinished_resume':  # 接着做完: a member who can run the tests finishes it, then the other reviews
            return dict(chat.resume_unfinished(int(body['build_id'])), upgrade=self.upgrade_info())
        if action == 'unfinished_finished':  # 已经做完并审过: the user names who reviewed it, and the block is lifted
            return dict(chat.finish_unfinished_reviewed(int(body['build_id']), body.get('reviewer', '')),
                        upgrade=self.upgrade_info())
        if action == 'release_lock_clear':  # 解除: a publish lock naming nobody never cleared itself (user 2026-11-13)
            from . import release
            result = release.clear_lock(getattr(self.view, 'release_home', None) or release.app_home())
            return dict(result, upgrade=self.upgrade_info())
        if action == 'test_queue_clear':  # 解除: a crashed test keeper's ticket holds every full-suite run
            from . import testjobs
            tickets = body.get('tickets')
            return {'ok': True, 'cleared': testjobs.clear_stale_tickets(names=tickets),
                    'upgrade': self.upgrade_info()}
        if action == 'bye':  # the page is closing; if it does not come back (a reload does), the program ends
            self.bye_at = time.monotonic()
            return {'ok': True}
        if action == 'draft':
            space = body.get('space')
            if not chat.spaces or space not in {s['id'] for s in chat.spaces.all()}:
                raise ValueError('没有这个空间。')
            if 'text' in body:
                return self.draft(space, body['text'], body.get('seq'), lane=body.get('lane') or '')
            return self.draft(space, lane=body.get('lane') or '')
        if action == 'send':
            return self.send_message(chat, body)
        if action == 'stop':
            chat.stop_round(body.get('member') or None)
            return {'ok': True}
        if action in ('progress_stop', 'progress', 'progress_resume', 'progress_interject', 'progress_inbox', 'progress_dismiss', 'progress_queue_cancel',
                      'progress_call_cancel', 'progress_call_take', 'progress_handoff', 'progress_handoff_dismiss', 'progress_user_review'):
            return web_progress.act(chat, action, body, self)
        if action == 'mode':
            chat.set_mode(body['mode'])
            return {'ok': True}
        if action == 'preview':  # "将发给…" above the input box, while typing (routing.preview)
            talking_to = body['talking_to'] if 'talking_to' in body else chat.talking_in(body.get('lane') or '')  # as send does
            return chat.preview(str(body.get('text') or ''), talking_to if talking_to in chat.members else None, body.get('lane') or '')
        if action == 'build_answer':  # the card: a member asked to change the project (groupchat._offer_build)
            chat.answer_build(body['id'], bool(body.get('accept')))
            return {'ok': True}
        if action == 'team_answer':
            chat.answer_team(body['id'], body.get('index'), body.get('custom', ''))
            return {'ok': True}
        if action == 'decision_answer':
            return chat.answer_decision(body.get('id'), body.get('choice'))
        if action == 'question_answer':
            return chat.answer_question_card(body.get('id'), body.get('answers'))
        if action == 'call_resume':  # the card: the chain limit stopped a call, or a 讨论 paused (calls._hold_call)
            chat.resume_call(body.get('id'), body.get('choice') or 'continue', body.get('member'))
            return {'ok': True}
        if action == 'switch_answer':  # the card: a member judged the message is about another project (roadmap 25)
            chat.answer_switch(body['id'], bool(body.get('accept')))
            return {'ok': True, 'project': chat.project(), 'projects': chat.projects()}
        if action == 'slip_answer':  # her card (roadmap 30): 确定 (maybe with the user's edits) or 不送
            if type(body.get('id')) is not int or type(body.get('accept')) is not bool:
                raise ValueError('单子操作不正确。')
            if body.get('slip') is not None and not body.get('accept'):
                raise ValueError('不送的单子不用改。')
            result = chat.answer_slip(body['id'], body['accept'], body.get('slip'))
            return dict(result, ok=True, slips=chat.slip_requests())
        if action == 'standing':  # the user's standing agreements, the whole list written again (one per line)
            if 'texts' in body:
                chapters.set_standing(chat.net, body['texts'])
            return {'items': chapters.standing_list(chat.net)}
        if action == 'dashboard':  # the statistics page: numbers and charts, no chat text (dashboard.py)
            from . import dashboard
            cache = self.lengths.setdefault(str(chat.net.folder), {})
            return dashboard.overview(chat, cache, body.get('span', 'all'))
        if action == 'quota':
            from . import quota
            return quota.overview(chat)
        if action == 'usage_raw':  # developer mode: the newest usage ledger rows as stored (groupchat.recent_usage)
            return {'rows': chat.recent_usage(20)}
        if action == 'member_name':  # the user names a member, with nicknames for calling it (names.py)
            nicks = ([n for n in str(body['nicks']).replace('，', ',').replace('、', ',').split(',')]
                     if 'nicks' in body else chat.names.get(body['member']).get('nicks', []))
            chat.set_name(body['member'], body.get('name', ''), nicks)
            return self.settings()
        if action == 'stop_talking':
            return chat.stop_talking(body.get('lane') or '') or {'ok': True}
        if action in ('close_lane', 'rename_lane'):  # only the tab goes, or its name shown; never a memory (lanes.tab)
            return lanes.tab(chat.net, action, body, self.occupied_lane_names(chat.space_id, body.get('open_lanes', ())))
        if action == 'discussion_members':
            state = chat.select_discussion(body.get('lane') or '', body.get('members'), body.get('since'))
            return {'ok': True, 'joint_members': chat.joint_members(), 'discussion': state}
        if action == 'discussion_exit':
            return {'ok': True, 'mode': chat.leave_discussion(body.get('lane') or '', body.get('since'))}
        if action == 'enable':
            if body.get('on'):
                chat.enabled.add(body['member'])
            else:
                chat.enabled.discard(body['member'])
                chat.stop_talking(member=body['member'])  # unticked: messages no longer go to her in any tab, nor the line
            return {'ok': True}
        if action in ('space', 'welcome'):
            return self.space_action(body) if action == 'space' else web_guide.act(self, chat, body)
        if action == 'project':
            # several projects per space (roadmap 20): add / pick / take off the list; 'choose' still opens a folder
            what = body.get('do')
            if what == 'clear':
                chat.set_project('')
            elif what == 'pick':
                chat.choose_project(body['id'])
            elif what == 'remove':
                chat.remove_project(body['id'])
            elif what == 'add':
                folder = body.get('folder') or self.native('folder', '选择要加进项目清单的文件夹')
                if not folder:
                    return {'ok': False}
                before = {p['id'] for p in chat.projects()}
                entry = chat.add_project(folder, body.get('name'))
                if entry['id'] in before:  # say which one it already is (2026-11-06: the toast did not, so a wrong pick looked odd)
                    return {'ok': True, 'project': chat.project(), 'projects': chat.projects(), 'already': entry['name']}
            else:
                folder = self.native('folder', '选择要让 AI 修改的项目文件夹')
                if not folder:
                    return {'ok': False}
                chat.set_project(folder)
            return {'ok': True, 'project': chat.project(), 'projects': chat.projects()}
        if action == 'builds':  # one project's change list, to pick which change to undo
            return {'ok': True, 'builds': chat.builds_of(body.get('project') and chat.find_project(body['project'])['folder'])}
        if action == 'rollback':
            # a chosen change undoes in its own project; without one, the last change of the project picked now
            last = {'id': int(body['id'])} if body.get('id') else chat.last_build()
            if not last:
                raise RuntimeError('没有可以退回的改动。')
            return {'ok': True, 'count': sum(len(v) for v in chat.rollback(last['id']).values())}
        if action == 'login':
            return web_login.start(self, chat, body)
        if action == 'recheck':  # the refresh beside 成员 (2026-11-22): ask everyone once more; one 2 s retry, as a login just finished may still read as "not logged in"
            return self.check_members(waits=(2,)) or {'ok': True}
        if action == 'dev':
            chat.net.set_setting('dev_mode', int(bool(body.get('on'))))
            return self.settings()
        if action == 'settings':
            for key, value in (body.get('values') or {}).items():
                if key == 'home_command_timeout':
                    if nohome.PRESENT:
                        self.yard_engine().command_timeout = value
                else:
                    chat.net.set_setting(key, int(str(value).strip() or 0))
            return self.settings()
        if action == 'member':
            from .members import fetch_models, try_chat
            registry = Registry(chat.root)
            if body.get('do') in ('add', 'hide', 'custom'):
                web_guide.change_member(self, chat, registry, body)
            elif body.get('do') in ('codex_key', 'codex_unkey'):  # Codex stays her command line, by key or by plan
                codex = chat.work_members.get('codex')  # also from the life area, where the room's own list is hers only
                if not hasattr(codex, 'login_with_key'):
                    raise KeyError('Codex 没有在成员里。')
                if body['do'] == 'codex_key':
                    key = str(body.get('key', '')).strip()
                    try:
                        fetch_models(PRESETS['openai']['base_url'], key)  # checked before Codex keeps it
                    except PermissionError:
                        raise
                    except Exception:
                        raise ValueError('现在连不上 OpenAI，没法确认这个密钥能用，所以没有保存，原来的登录没动。'
                                         '检查一下网络，过一会儿再试。') from None
                    codex.login_with_key(key)
                else:
                    codex.forget_key()
                chat.forget_model_choice('codex')  # the model chosen for one way may not exist on the other
                threading.Thread(target=self.check_members, args=('codex',), daemon=True).start()
            elif body.get('do') == 'key':  # a new key for a member already added
                registry.replace_key(body['id'], body.get('key', ''), models=fetch_models, chat=try_chat)
                self.check_members(body['id'], waits=())  # with her key back she is invited again (Codex 11-22)
            elif body.get('do') == 'remove':
                registry.remove(body['id'])
                chat.forget_model_choice(body['id'])  # GPT or Claude back on sign-in: her old key-way model would not be there
            return self.settings()
        if action == 'version_rollback':
            from . import release
            version = release.roll_back()
            chat.keep_notice(f'用户把 Leswi 退回到了 {version}（下次打开时换上）。', 'notice', (chat.last_build() or {}).get('member') or '')
            return {'ok': True, 'version': version}
        if action == 'export':
            from .portable import export
            path = self.native('save', '导出记忆')
            if not path:
                return {'ok': False}
            counts = export(chat.net, path, body.get('passphrase', ''))
            return {'ok': True, 'path': path, 'counts': counts}
        if action == 'import':
            return self.import_container(body.get('passphrase', ''))
        if action == 'export_all':  # every space and the app-wide things, for another computer
            from .portable import export_all
            if not chat.spaces:
                raise RuntimeError('这个窗口没有空间列表。')
            path = self.native('save', '全部导出')
            if not path:
                return {'ok': False}
            for room in self.rooms():
                if room is not chat:
                    room.net.save()
            manifest = export_all(chat.spaces, chat.net, path, body.get('passphrase', ''))
            return {'ok': True, 'path': path, 'spaces': len(manifest['spaces']),
                    'originals': sum(c['originals'] for c in manifest['counts'].values()),
                    'nodes': sum(c['nodes'] for c in manifest['counts'].values())}
        if action == 'import_all':
            return self.import_everything(body.get('passphrase', ''))
        if action == 'caretaker_use':
            chat.models.switch(body['path'], bool(body.get('gpu')))
            self.hub.put('notice', {'text': f"管家已换成 {pathlib.Path(body['path']).name}（{'显卡' if body.get('gpu') else 'CPU'}），记忆照常，不用重新整理。"})
            return self.settings()
        if action == 'draw_sample_answer':
            chat.answer_draw_sample(body['id'], body.get('picture'), cancel=body.get('cancel') is True)
            return {'ok': True}
        if action == 'skill_answer':  # the user's answer to a member asking to use a skill (drawing)
            if not body.get('accept'):
                chat.answer_skill(body['id'], False)
                return {'ok': True}
            req = chat.skill_request(body['id'])  # only in the space it was asked in

            def work():
                try:
                    chat.answer_skill(body['id'], True, body.get('drawer'))
                except Exception as exc:
                    self.hub.put('failed', {'text': str(exc), 'event_space': chat.space_id})
            # Checked and held in one step: the drawing reads that space's pictures and is kept there (Codex review 2026-11-22).
            chat._space_thread(work, space=req['space'], name='leswi-draw-answer')
            return {'ok': True}
        if action == 'companion_work':  # a companion asked into (or out of) the work group, chat only
            chat.set_joins_work(body['id'], bool(body.get('on')))
            return self.settings()
        if action == 'default_drawer':
            chat.set_default_drawer(body['drawer'])
            return self.settings()
        if action == 'power_all':  # the button in the top bar: every work member at once, never the companion
            return {'ok': True, 'on': chat.set_all_power(bool(body.get('on')))}
        if action == 'power':  # maximum permissions in change rounds (the window asks the user to confirm first)
            chat.set_power(body['member'], bool(body.get('on')))
            return self.settings()
        if action == 'pin_model':
            chat.pin_model(body['member'], body.get('model', ''))
            return self.settings()
        if action == 'compare_models':  # same question, two versions, side by side; nothing recorded
            member, text, models = body['member'], (body.get('text') or '').strip(), body.get('models') or []
            if not text:
                raise ValueError('先写一句要问的话。')

            def work():
                try:
                    chat.on_event('compare_done', {'member': member, 'label': chat.label(member), 'text': text,
                                                   'results': chat.compare_models(member, text, models)})
                except Exception as exc:
                    chat.on_event('notice', {'text': f'版本对比没有完成：{str(exc)[:200]}'})
            chat._space_thread(work, name='leswi-compare')  # held: it reads this space's memories and records usage here
            return {'ok': True}
        if action in ('backup_restore', 'backup_cancel'):  # go back to a backup: applied when Leswi next opens
            from . import backup
            if not chat.spaces:
                raise RuntimeError('这里没有可以恢复的备份。')
            if action == 'backup_restore':
                backup.ask_restore(chat.spaces.root, body['id'])
            else:
                backup.cancel_restore(chat.spaces.root)
            return self.settings()
        if action == 'watch_now':
            threading.Thread(target=self.watch_once, args=(True, chat.space_id), daemon=True).start()
            return {'ok': True}
        if action == 'gallery':
            what, item_id = body.get('do'), int(body.get('id', 0))
            if what == 'final':
                result = chat.finalize_picture(item_id)
                return dict(result, item=self.picture_info(result['item']))
            if what == 'favorite':
                return {'item': self.picture_info(chat.gallery.set_favorite(item_id, body.get('on')))}
            if what == 'reuse':
                raw, mime = chat.gallery.picture(item_id)
                item = chat.gallery.item(item_id)
                return self.upload(item['name'], raw)
            if what == 'save':
                item = chat.gallery.item(item_id)
                raw, mime = chat.gallery.picture(item_id)
                name = pathlib.Path(item['name']).stem + ('.png' if mime == 'image/png' else '.jpg')
                path = self.native('save_as', name)
                if not path:
                    return {'ok': False}
                pathlib.Path(path).write_bytes(raw)
                chat.gallery.mark_saved(item_id, path)
                return {'ok': True, 'path': path}
            if what == 'list':
                return {'items': [self.picture_info(i) for i in chat.gallery.all()], 'usage': chat.gallery.usage(),
                        'cap': chat.net.setting('gallery_mb')}
            if what == 'clean':
                return {'dropped': len(chat.gallery.clean_now()), 'usage': chat.gallery.usage()}
            raise KeyError('不认识的画廊操作。')
        if action == 'reuse':  # "用这张继续": a kept picture or file goes back into the next message
            name, raw = chat.read_file(body['original'], body['index'])
            return self.upload(name, raw)
        if action in ('save_file', 'open_file', 'show_file', 'copy_file'):
            from .web_files import action as file_action
            return file_action(self, action, body)
        if action == 'draw_engine':
            chat.set_draw_engine(body['engine'])
            return self.settings()
        if action == 'gptweb_signin':
            from . import chatgpt_web
            chatgpt_web.sign_in_window()
            return {'ok': True}
        if action == 'avatar_draw':
            member = body['member']
            if member not in dict(chat.work_members, **chat.companions) or member in self.drawing:
                return {'ok': False}
            self.drawing.add(member)

            def work():
                from . import avatar_draw
                from .accounting import Accounting
                chat.on_event('notice', {'text': f'正在让 Codex 给 {chat.label(member)} 画头像，大约一两分钟…'})
                try:
                    self.set_avatar(member, avatar_draw.draw(chat.label(member), body.get('description', ''),
                        account=Accounting(chat.net, 'codex', 'draw')))
                    chat.on_event('notice', {'text': f'{chat.label(member)} 的新头像画好了。'})
                except Exception as exc:
                    chat.on_event('notice', {'text': f'{chat.label(member)} 的头像没画成：{exc}'})
                finally:
                    self.drawing.discard(member)
            chat._space_thread(work, name='leswi-avatar')  # held: its usage goes into chat.net, which a switch would close
            return {'ok': True}
        if action == 'avatar_reset':
            return self.reset_avatar(body['member'])
        raise KeyError('不认识的操作：' + action)

    def avatar_folder(self):
        return data_dir() / 'avatars'

    # ----- the caretaker's model (replaceable) ---------------------------------







    def caretaker_info(self):
        from .local_model import chat_models, vulkan_server
        describe = getattr(self.chat.models, 'describe', None)
        return {'current': describe() if describe else {}, 'gpu_available': vulkan_server() is not None,
                'models': [{'name': m.name, 'path': str(m), 'mb': round(m.stat().st_size / 1048576)} for m in chat_models()],
                'exams': {}, 'running': None}

    def work_room(self):
        """The work room (the life net is never shown to work members)."""
        chat = self.chat.sibling if self.chat.in_life() and self.chat.sibling else self.chat
        return None if chat.in_life() else chat

    def watch_once(self, manual=False, space=None):
        """One look for AI updates (watch.py); never two at the same time."""
        if not self.watcher or not self.watching.acquire(blocking=False):
            return None
        def notice(text):
            if space is None:
                self.hub.put('notice', {'text': text})
            else:
                self.room_notice(space, text)
        try:
            if getattr(getattr(self.watcher, 'chat', None), 'closed', False):
                self.watcher.chat = self.work_room() or self.view
            result = self.watcher.check()
            if manual and not result['changes'] and all(u['state'] == 'current' for u in result.get('updates', {}).values()):
                notice('检查完了，各个 AI 都没有更新。')
            return result
        except Exception as exc:
            notice('检查 AI 更新时出错：' + str(exc)[:200])
        finally:
            self.watching.release()

    def import_container(self, passphrase):
        import datetime
        from . import portable
        path = self.native('open', '导入记忆')
        if not path:
            return {'ok': False}
        portable.read(path, passphrase)  # verify first; a wrong passphrase changes nothing
        if self.anyone_busy():
            raise RuntimeError('还有成员在回答，请等它们都结束再导入。')
        folder = self.chat.net.folder
        self.chat.close()
        self.imported = True
        backup = folder.with_name(folder.name + '.before-import-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S'))
        folder.rename(backup)
        try:
            manifest = portable.install(path, passphrase, folder, self.chat.net.protector)
        except Exception:
            import shutil
            shutil.rmtree(folder, ignore_errors=True)
            backup.rename(folder)
            raise
        self.hub.put('restart', {'text': f"已导入 {manifest['counts']['originals']} 条原话、{manifest['counts']['nodes']} 章。"
                                         f"原来的记忆留在：{backup}。请关闭窗口后重新打开软件。"})
        return {'ok': True}

    # ----- native helpers on the Tk thread -------------------------------------------------------
    def on_tk(self, fn):
        """Run fn on the Tk thread and wait for its result (pickers must run there)."""
        if self.root is None:
            return fn()
        done, box = threading.Event(), {}

        def run():
            try:
                box['value'] = fn()
            except Exception as exc:
                box['error'] = exc
            done.set()
        self.root.after(0, run)
        done.wait()
        if 'error' in box:
            raise box['error']
        return box.get('value')

    def confirm_computer_use(self, gate, name, executable):
        from .settings_view import ask_computer_use
        return self.root is not None and ask_computer_use(self.root, self.on_tk, gate, name, executable)

    def native(self, kind, title):
        from tkinter import filedialog

        def ask():
            if self.root is not None:
                self.root.attributes('-topmost', True)
            try:
                if kind == 'folder':
                    return filedialog.askdirectory(title=title, parent=self.root)
                if kind == 'save_as':
                    suffix = pathlib.Path(title).suffix
                    return filedialog.asksaveasfilename(title='另存为', parent=self.root, initialfile=title, defaultextension=suffix,
                                                        filetypes=[(suffix.lstrip('.').upper() + ' 文件', '*' + suffix), ('所有文件', '*.*')])
                if kind == 'save':
                    return filedialog.asksaveasfilename(title=title, parent=self.root, defaultextension='.mnx',
                                                        initialfile='我的记忆.mnx', filetypes=[('Leswi 记忆导出', '*.mnx')])
                return filedialog.askopenfilename(title=title, parent=self.root, filetypes=[('Leswi 记忆导出', '*.mnx')])
            finally:
                if self.root is not None:
                    self.root.attributes('-topmost', False)
        return self.on_tk(ask) or ''

    # ----- serving ---------------------------------------------------------------------------------
    def serve(self, port=0):
        app = self

        class Handler(handler_base(app)):
            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(url.query, keep_blank_values=True)
                if not url.path.startswith('/api/'):
                    # unquoted: the yard's folders have Chinese names (第三方动作/), which a browser sends encoded
                    name = 'index.html' if url.path in ('/', '') else urllib.parse.unquote(url.path).lstrip('/')
                    if name.startswith('yard/'):
                        return web_yard.page(self, app, name)
                    base = STATIC
                    file = (base / name).resolve()
                    if STATIC.resolve() not in file.parents or not file.is_file():
                        return self._send(404, {'error': '没有这个文件'})
                    if name == 'index.html':
                        if not self._allowed(query):
                            return self._send(403, '请从 Leswi 打开。'.encode('utf-8'), 'text/plain; charset=utf-8')
                        app.opened = True
                        app.in_tray = False  # opened again: from the tray icon, or by starting Leswi once more
                        app.last_seen = time.monotonic()  # (its quiet is counted from now, not from before the tray)
                        app.mark_healthy()
                        theme = app.attention_settings()['theme'].encode('ascii')
                        html = file.read_bytes().replace(b'data-theme="dark"', b'data-theme="' + theme + b'"', 1)
                        return self._send(200, html, 'text/html; charset=utf-8')
                    kind = mimetypes.guess_type(name)[0] or 'application/octet-stream'
                    return self._send(200, file.read_bytes(), kind + ('; charset=utf-8' if kind.startswith('text') or kind.endswith('javascript') else ''))
                if not self._allowed(query) and not self._allowed_download(url.path, query):
                    return self._send(403, {'error': '没有权限'})
                if not home_request(url.path):
                    app.last_seen = time.monotonic()
                try:
                    if url.path == '/api/state' and query.get('alive') == ['1']:
                        return self._send(200, {'ok': True})  # a native picker can be holding the room lock
                    if result := app.window_read(url.path, query):
                        if url.path.startswith('/api/file/') and url.path.endswith('/0'):
                            from .web_files import audio_range
                            return self._send(*audio_range(*result, self.headers.get('Range', '')))
                        return self._send(200, *result)
                    if url.path.startswith('/api/avatar/'):
                        data, kind = app.avatar(urllib.parse.unquote(url.path[len('/api/avatar/'):]))
                        return self._send(200, data, kind)
                    if web_yard.get(self, app, url, query):
                        return
                    if url.path == '/api/events':
                        space = (query.get('space') or [None])[0]
                        with app.request_space(space, discover=space is None) as room:
                            space = room.space_id
                        last = int(self.headers.get('Last-Event-ID') or '0')
                        since = int((query.get('since') or ['0'])[0])
                        window = (query.get('send_window') or [''])[0]
                        send_since = int((query.get('send_since') or [since])[0]) if window else since
                        return self.stream(max(last, since), space, window, max(last, send_since))
                except Exception as exc:
                    return self._send(400, {'error': str(exc)})
                return self._send(404, {'error': '没有这个接口'})

            def stream(self, since, space, window, send_since):
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                q = app.hub.subscribe(min(since, send_since))
                try:
                    while True:
                        try:
                            item = q.get(timeout=10)
                            data = item['data']
                            sender = data.get('send_window')
                            skipped = item['seq'] <= since or data.get('event_space', space) != space
                            if item['kind'] in ('failed', 'send_recorded', 'send_routing') and sender and data.get('request_id'):
                                if sender != window or item['seq'] <= send_since:
                                    continue
                            elif skipped:
                                # A state snapshot can advance past a successful send while its bubble still awaits confirmation.
                                if item['kind'] != 'user' or not sender or sender != window or item['seq'] <= send_since:
                                    continue
                                item = {**item, 'kind': 'send_recorded', 'data': {'request_id': data['request_id']}}
                            if 'send_window' in item['data']:
                                item = {**item, 'data': {k: v for k, v in item['data'].items() if k != 'send_window'}}
                            payload = json.dumps(item, ensure_ascii=False, default=str)
                            self.wfile.write(f"id: {item['seq']}\ndata: {payload}\n\n".encode('utf-8'))
                        except queue.Empty:
                            self.wfile.write(b': keep-alive\n\n')
                        self.wfile.flush()  # not counted as "seen": writes to a closed page can still succeed for a while
                except (ConnectionError, OSError):
                    pass
                finally:
                    app.hub.unsubscribe(q)

            def _post(self):
                url = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(url.query, keep_blank_values=True)
                if not self._allowed(query):
                    return self._send(403, {'error': '没有权限'})
                if not home_request(url.path):
                    app.last_seen = time.monotonic()
                try:
                    length = int(self.headers.get('Content-Length') or 0)
                    if length < 0:
                        raise ValueError()
                except ValueError:
                    self.close_connection = True
                    return self._send(400, {'error': '请求大小不正确。'})
                if url.path == '/api/import-drop':
                    return web_import_files.post_drop(self, app, length, query)
                limit = web_yard.request_limit(url.path)
                if length > limit:
                    self.close_connection = True
                    return self._send(413, {'error': '文件太大。'})
                raw = self.rfile.read(length)
                try:
                    if web_yard.post(self, app, url, query, raw):
                        return
                    if url.path in ('/api/avatar', '/api/upload', '/api/plugins/upload', '/api/companion-photo'):
                        with app.request_space((query.get('space') or [None])[0]) as room:
                            if web_plugins.post(self, app, url, query, raw):
                                return
                            if url.path == '/api/avatar':
                                return self._send(200, app.set_avatar((query.get('member') or [''])[0], raw))
                            if url.path == '/api/companion-photo':
                                return self._send(200, room.photo_album((query.get('member') or [''])[0], upload=raw))
                            return self._send(200, app.upload(urllib.parse.unquote((query.get('name') or ['file'])[0]), raw,
                                                              interjection_draft=(query.get('interjection_draft') or [None])[0]))
                    if url.path.startswith('/api/do/'):
                        body = json.loads(raw.decode('utf-8') or '{}')
                        return self._send(200, app.window_action(url.path[len('/api/do/'):], body))
                except Exception as exc:
                    return self._send(400, {'error': str(exc)})
                return self._send(404, {'error': '没有这个接口'})

        # Notification permission belongs to an origin (including its port). Reuse our last local
        # port across restarts so a one-time Allow remains useful. Never displace another listener.
        automatic_port = not port
        port_file = data_dir() / 'window-port.txt'
        if automatic_port:
            try:
                saved = int(port_file.read_text(encoding='utf-8'))
                port = saved if 1024 <= saved <= 65535 else 0
            except (OSError, ValueError):
                port = 0
        try:
            self.server = QuietServer(('127.0.0.1', port), Handler)
        except OSError:
            if not automatic_port or not port:
                raise
            self.server = QuietServer(('127.0.0.1', 0), Handler)
        if automatic_port:
            try:
                port_file.write_text(str(self.server.server_port), encoding='utf-8')
            except OSError:
                pass
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, name='leswi-web', daemon=True).start()
        return f'http://127.0.0.1:{self.server.server_port}/?t={self.token}'

    def mark_healthy(self):
        """Tell the launcher the window really opened, so a new version can become current."""
        flag = os.environ.get('MEMORYNET_HEALTH')
        if flag:
            try:
                pathlib.Path(flag).write_text('ok', encoding='utf-8')
            except OSError:
                pass


class QuietServer(ThreadingHTTPServer):
    """A page that closes mid-request is normal here, not an error worth a traceback."""
    def handle_error(self, request, client_address):
        import sys
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


HOME_TITLE = '家 · Leswi'  # the home window's title (dyn.html sets it when opened as the home)
HOME_OPENING = 15  # seconds a just-started home window is waited for before another click may start one


def prepare_window_profile(url, theme):
    """Set the notification grant and appearance in our dedicated profile before Edge starts."""
    if os.name != 'nt':
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        if (parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or not parsed.port
                or parsed.username is not None or parsed.password is not None):
            return False
        profile = data_dir() / 'window'
        profile.mkdir(parents=True, exist_ok=True)
        # Edge holds this file without write sharing. Never edit a live profile (e.g. opening the yard).
        with (profile / 'lockfile').open('a+b'):
            path = profile / 'Default' / 'Preferences'
            prefs = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
            notices = prefs.setdefault('profile', {}).setdefault('content_settings', {}).setdefault(
                'exceptions', {}).setdefault('notifications', {})
            origin = f'http://127.0.0.1:{parsed.port},*'
            # An explicit per-origin grant avoids the browser's prompt-dismissal cooldown.
            # Keep every other site and permission untouched; popup/sound switches still gate actual alerts.
            notices[origin] = dict(notices.get(origin, {}), setting=1)
            prefs.setdefault('browser', {}).setdefault('theme', {})['color_scheme2'] = {'auto': 0, 'light': 1, 'dark': 2}[theme]
            from .testproof import atomic
            atomic(path, prefs)
        return True
    except (OSError, ValueError, TypeError, AttributeError):
        return False  # A locked or damaged profile must not prevent the window from opening.


def open_window(url):
    """Edge in app mode with its own profile, so it is its own window and its own process."""
    edge = find_edge()
    if not edge:
        import webbrowser
        webbrowser.open(url)
        return None
    profile = data_dir() / 'window'
    try:
        theme = json.loads((data_dir() / 'attention.json').read_text(encoding='utf-8')).get('theme', DEFAULT_THEME)
    except (OSError, ValueError, AttributeError):
        theme = DEFAULT_THEME
    theme = theme if theme in ('light', 'auto', 'dark') else DEFAULT_THEME
    prepare_window_profile(url, theme)
    dark = ['--force-dark-mode'] if theme == 'dark' else []  # Also works on older Edge or if the profile is unwritable.
    return subprocess.Popen([edge, '--app=' + url] + EDGE_FLAGS + dark + ['--user-data-dir=' + str(profile)])


def open_main_window(url):
    if os.name == 'nt':
        from .window_host import launch
        if window := launch(url, data_dir() / 'window-webview2'):
            return window
    return open_window(url)


# Its own quiet profile: no sign-in to the Windows/Microsoft account, no sync, no first-run or translate prompts.
EDGE_FLAGS = ['--no-first-run', '--no-default-browser-check', '--disable-sync', '--disable-extensions', '--lang=zh-CN',
              '--disable-features=Translate,msImplicitSignin,msEdgeSyncConsent,msSigninPromo,msEdgeWelcomePage,msUndersideButton,'
              'IntensiveWakeUpThrottling,CalculateNativeWinOcclusion',
              '--window-size=1280,860',
              # Found 2026-10-28: Leswi closed by itself while its window sat minimized or behind others. Edge slows
              # timers of background pages to once a minute, so the page's 5-second ping stopped arriving and the
              # watch below took the window for gone. Keep this window's timers running.
              '--disable-background-timer-throttling', '--disable-renderer-backgrounding',
              '--disable-backgrounding-occluded-windows']



QUIET_LIMIT = 120  # seconds without a ping before an opened window counts as gone (a real close says bye first)
OPEN_LIMIT = 90  # seconds for a new window to show up at all
SLEPT = 10  # a watch tick this late means the computer slept; the page could not ping either


def closing_reason(app, now, last_tick):
    """Why Leswi should end now, or None. The window is gone when the page said bye and did not come back
    (a reload does), or has stopped talking to us for a long while (Edge was killed)."""
    if app.upgrading or app.restarting:
        return '升级' if app.upgrading else '重新打开'
    if app.in_tray:  # no window to wait for: only 退出 in the tray's menu (or an upgrade) ends Leswi now
        return None
    if now - last_tick > SLEPT:  # waking from sleep or lock: give the page a fresh chance to ping
        app.last_seen = max(app.last_seen, now)
    quiet = now - app.last_seen
    if app.bye_at is not None and now - app.bye_at > 4 and app.last_seen - app.bye_at < 0.5:
        return '窗口已关闭'
    if app.opened and quiet > QUIET_LIMIT:
        return f'窗口 {round(quiet)} 秒没有回应'
    if not app.opened and quiet > OPEN_LIMIT:
        return f'窗口 {round(quiet)} 秒内没有打开'
    return None


ALREADY_OPEN = 3  # exit code when Leswi is already open; launcher.py has the same number

# Found 2026-10-28: Leswi closed by itself a few times and left nothing behind (launch.log only says whether it
# opened). CRASH_LOG gets Python errors nobody caught, native crashes (faulthandler) and why the window loop ended.
CRASH_LOG = 'crash.log'
CRASH_KEEP = 512 * 1024  # past this size only the newer half is kept when Leswi starts


def crash_note(text):
    try:
        with (data_dir() / CRASH_LOG).open('a', encoding='utf-8') as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{os.getpid()}] {text.rstrip()}\n")
    except OSError:
        pass


def record_crashes(root=None):
    """Turns the crash log on for this process. -> the open file faulthandler writes to (keep it open)."""
    import faulthandler
    import sys
    import traceback
    f = data_dir() / CRASH_LOG
    try:
        if f.stat().st_size > CRASH_KEEP:
            f.write_bytes(f.read_bytes()[-CRASH_KEEP // 2:])
    except OSError:
        pass

    def report(kind, exc_type, exc, tb, thread=None):
        where = f'（线程 {thread.name}）' if thread is not None else ''
        crash_note(f'{kind}{where}：\n' + ''.join(traceback.format_exception(exc_type, exc, tb)))

    old_hook, old_thread_hook = sys.excepthook, threading.excepthook

    def hook(exc_type, exc, tb):
        if not issubclass(exc_type, KeyboardInterrupt):
            report('未处理的错误', exc_type, exc, tb)
        old_hook(exc_type, exc, tb)

    def thread_hook(args):
        if args.exc_type is not SystemExit:
            report('后台出错', args.exc_type, args.exc_value, args.exc_traceback, args.thread)
        old_thread_hook(args)
    sys.excepthook, threading.excepthook = hook, thread_hook
    if root is not None:
        root.report_callback_exception = lambda *e: report('窗口出错', *e)
    try:
        stream = f.open('a', encoding='utf-8')
        faulthandler.enable(stream, all_threads=True)  # native crashes (a C extension, the local model) end up here too
        return stream
    except (OSError, RuntimeError, ValueError):
        return None


def running_window():
    """If Leswi is already open, its address; one container must never be opened twice."""
    lock = data_dir() / 'window.json'
    try:
        info = json.loads(lock.read_text(encoding='utf-8'))
        req = urllib.request.Request(f"http://127.0.0.1:{info['port']}/api/state?alive=1", headers={'X-Leswi-Token': info['token']})
        with urllib.request.urlopen(req, timeout=2):
            return f"http://127.0.0.1:{info['port']}/?t={info['token']}"
    except Exception:
        return None


def main(*, companion_test=False):
    existing = running_window()
    if existing:
        if not focus_window():
            open_main_window(existing)
        # Not a failure: the launcher must not drop a pending version over this (found 2026-10-27).
        return ALREADY_OPEN
    from . import backup
    with backup.session(data_dir()) as acquired:
        if not acquired:
            return ALREADY_OPEN
        return _run(companion_test)


def _run(companion_test):
    import tkinter as tk
    from .groupchat import GroupChat
    from .spaces import Spaces
    root = tk.Tk()
    crash_stream = record_crashes(root)  # noqa: F841 - faulthandler needs the file kept open
    from .version import VERSION
    crash_note(f'打开 {VERSION}')  # an "打开" with no "关闭" before the next one: it ended without saying why
    root.withdraw()
    root.title(WINDOW_TITLE)
    from . import backup
    try:  # before any net is open: a restore the user asked for, a backup when this version opens for the first time
        started = backup.on_start(data_dir(), VERSION)
    except Exception as exc:
        message = '备份或恢复没有做成：' + str(exc)[:300]
        crash_note(message)
        if (data_dir() / backup.SWITCH).exists():
            # Do not let the launcher fall back to an older build that cannot replay the undo record.
            tk.Label(root, text='记忆切换未完成，为避免混用两份资料，本次暂停打开。请关闭占用文件的程序后重试。', padx=20, pady=20).pack()
            root.deiconify()
            root.after(20000, root.destroy)
            root.mainloop()
            return ALREADY_OPEN
        started = {'error': message}
    spaces = Spaces(data_dir(), own_folders=True)
    private_media.restore_legacy_images(spaces.root, spaces.lives(), crash_note)
    chat = GroupChat(spaces=spaces)
    app = WebApp(chat, root, companion_test=companion_test)
    app.enable_file_drag(crash_note)
    if started.get('error'):
        app.hub.put('notice', {'text': started['error']})
    if started.get('interrupted'):
        app.hub.put('notice', {'text': '上次切换记忆时中断了，已恢复切换前的资料。'})
    if started.get('plain'):
        app.hub.put('notice', {'text': '这些空间里以前加密的文件这次没能全部转成明文，下次打开会再试：' + '、'.join(started['plain'])})
    if started.get('restored'):
        app.hub.put('notice', {'text': f"已经恢复到 {started['restored']['at'][5:16]} 时的记忆。恢复之前的样子也备份了，在设置的“恢复记忆”里。"})
    url = app.serve()
    keeper = tray.Keeper(STATIC / 'icon.ico', open_main_window, focus_window, crash_note)
    app.tray_shown = keeper.shown
    app.notification_tray = keeper.tray
    lock = data_dir() / 'window.json'  # (tray: the launcher takes a Leswi with only its icon as one in use)
    lock.write_text(json.dumps({'port': app.server.server_port, 'token': app.token, 'pid': os.getpid(), 'tray': keeper.shown}), encoding='utf-8')
    chat.start()
    app.check_members()
    keeper.windows.append(open_main_window(url))
    work = chat.sibling if chat.in_life() and chat.sibling else chat  # the room with the work members
    work.follow_release()  # a new version still being prepared when Leswi was last closed

    # Rooms can be removed while the window is running; ask it for the rooms that are still open.
    def shrink_pasted():  # pasted pictures past 14 days -> 512 px; off the window thread (one PowerShell run per picture)
        from .web_files import tidy
        tidy(app.view)
        for room in app.rooms():
            try:
                attachments.tidy_images(room.net)
            except Exception:
                pass

    def tidy_gallery():
        try:
            (app.work_room() or app.view).gallery_maintain()
        except Exception:
            pass
        threading.Thread(target=shrink_pasted, daemon=True).start()
        root.after(3600 * 1000, tidy_gallery)  # hourly: 30-day expiry, size cap, reminders, pasted pictures
    root.after(5000, tidy_gallery)
    from .watch import Watcher, schedule_updates
    app.watcher = Watcher(work)
    schedule_updates(root, app.watch_once, app.app_updates)

    def companion_tick():  # the companion may reach out by herself (companion.Pulse decides when)
        def work():
            try:
                app.view.companion_tick()
            except Exception as exc:
                if app.view.developer_mode():
                    app.hub.put('notice', {'text': f'陪伴成员这次没能主动发消息：{str(exc)[:200]}'})
        threading.Thread(target=work, daemon=True).start()
        root.after(5 * 60 * 1000, companion_tick)
    root.after(2 * 60 * 1000, companion_tick)
    threading.Thread(target=app.view.restore_life_deliveries, name='leswi-restore-life-delivery', daemon=True).start()

    ticks = {'last': time.monotonic()}
    sleep_guard = WorkSleepGuard(crash_note)

    def watch():
        sleep_guard.update(app)
        now = time.monotonic()
        if app._homenet is not None:
            try:
                if now - ticks['last'] > SLEPT:
                    app._homenet.slept(time.time())
                app._homenet.expire_commands()
            except Exception as exc:
                crash_note('院子指令检查失败：' + str(exc)[:200])
        try:
            app.view.life_delivery_tick()
        except Exception as exc:
            crash_note('陪伴回复续发失败：' + str(exc)[:200])
        why = closing_reason(app, now, ticks['last'])
        ticks['last'] = now
        if keeper.step(app, now, why, url):  # a closed window only hides Leswi in the tray (tray.after_close)
            root.quit()
            return
        root.after(1000, watch)
    root.after(1000, watch)
    try:
        root.mainloop()
    finally:
        sleep_guard.close()
    if app.phone:
        app.phone.close()
    if app.file_drag_grip:
        app.file_drag_grip.close()
    keeper.closing(lock)
    chat = app.view
    rooms = app.rooms()  # taken before chat.close, which may empty the open-room list
    for room in rooms:
        for m in list(room.members):
            room.stop_round(m)
    if app._homenet is not None:
        app._homenet.stop_keepers()  # before chat.close stops the models her home caretakers share
    try:
        if not app.imported:  # an import already closed and replaced this space's container
            chat.close()
    finally:
        lock.unlink(missing_ok=True)
        if app._homenet is not None:  # Leswi closing closes the home window with it: a pause, as closing the home is
            try:
                app._homenet.leave_home()
            except Exception as exc:
                crash_note('家没有正常停下：' + str(exc)[:200])
        keeper.close_windows()
        app.server.shutdown()
        if app._homenet is not None and not any(r and (r.call_workers or (r.call_worker and r.call_worker.is_alive())) for r in rooms):
            app._homenet.close()
        crash_note('已正常关闭')
    if app.reset_test:
        return 4  # The isolated test launcher clears its data only after this process exits.
