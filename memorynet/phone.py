"""The phone's work view. No window URLs, general actions, settings or filesystem paths."""
import base64
import hashlib
import pathlib
import re
import secrets
import tempfile
import time

from . import attachments, build, chapters, lanes, office_preview, progress, web_files
from .notes import hide_internals, visible_part
from .secret_scrub import scrub


def members(chat):
    return [m for m in chat.work_members if m in chat.members and m in chat.enabled and m not in chat.companions]


def context(chat):
    if chat.in_life() or chat.closed:
        raise ValueError('请先打开工作空间。')
    project = chat.project()
    return {'space': chat.space()['name'] or '工作空间',
            'project': chat.find_project(project)['name'] if project else '未选项目',
            'power': [chat.label(m) for m in members(chat) if chat.power_of(m)]}


def _without_file_line(text, files, member):
    # Match the writer's final line against the kept files, before adding gallery entries.
    body, sep, tail = text.rpartition('\n')
    prefix = '（图片：' if member else '（附件：'
    if not files or not sep or not tail.startswith(prefix) or not tail.endswith('）'):
        return text
    names = tail[len(prefix):-1]
    if '帧画面，原文件没有保存）' in names:
        return text
    # The writer does not escape '、' inside a filename. Count ways to reach each
    # next filename offset, rather than guessing a split or backtracking recursively.
    starts = {0: 1}
    matches = 0
    for index, f in enumerate(files, 1):
        if f['index'] != index or (member and not f['image']):
            break
        following = {}
        for start, count in starts.items():
            # Bound work on arbitrary message text to one desktop filename at a time.
            for end in range(start + 1, min(len(names), start + 255) + 1):
                if end < len(names) and names[end] != '、':
                    continue
                name = names[start:end]
                if attachments.safe_name(name) != f['name']:
                    continue
                # safe_name keeps only a suffix. Never absorb an unverified missing file.
                if '、' in name and attachments.safe_name(name.partition('、')[2]) == f['name']:
                    return text
                if end == len(names):
                    # Members may also have deliveries after the pictures; users must match all files.
                    if member or index == len(files):
                        matches += count
                else:
                    following[end + 1] = following.get(end + 1, 0) + count
        if not following:
            break
        starts = following
    return body if matches == 1 else text


def _card_state(chat, mid, member, state, project):
    if state != 'open':
        return state
    # A reply can arrive after the desktop changed projects. No unique execution, no dispatch.
    with chat.net.lock:
        origins = chat.net.db.execute('SELECT member, project FROM executions WHERE reply_id=? LIMIT 2', (mid,)).fetchall()
    return 'open' if len(origins) == 1 and tuple(origins[0]) == (member, project) else 'readonly'


def messages(chat, project=None, lane=''):
    out = []
    for row in reversed(chat.history_page(lane=lane, limit=30, brief=True)):
        if row['session'] == chapters.PRIVATE or row['lane'] != lane:
            continue
        mid, member = row['id'], row['member']
        kept = chat.files_for(mid)
        text = _without_file_line(row['text'], kept, member)
        files = [{'name': f['name'], 'index': f['index']} for f in kept]
        if member:
            text = hide_internals(text)
            files.extend({'name': f"画廊{p['id']}.png", 'gallery': p['id']} for p in chat.gallery.for_reply(mid))
        out.append({'id': mid, 'member': member, 'label': chat.label(member) if member else '你',
                    'text': scrub(text), 'created': row['created'], 'files': files})
        if (card := row.get('question_card')) and member in members(chat):
            state = _card_state(chat, mid, member, card['state'], project)
            out[-1]['card'] = {'state': state, 'questions': [
                {'question': scrub(q['question']), 'multiple': q['multiple'], 'options': list(map(scrub, q['options']))}
                for q in card['questions']]}
    return out


def read_file(chat, body, *, document=False, lane=''):
    mid = body.get('message')
    if type(mid) is not int:
        raise ValueError()
    row = next((r for r in messages(chat, lane=lane) if r['id'] == mid), None)
    key = 'gallery' if 'gallery' in body else 'index'
    index = body.get(key)
    if not row or type(index) is not int or not any(f.get(key) == index for f in row['files']):
        raise ValueError()
    if key == 'gallery':
        if document:
            raise ValueError()
        return chat.gallery.picture(index)
    name, raw = chat.read_file(mid, index)
    suffix = pathlib.Path(name).suffix.lower()
    if document:
        if suffix not in {'.docx', '.pdf'}:
            raise ValueError()
        return raw, suffix
    if suffix in ('.jpg', '.jpeg', '.png'):
        return raw, 'image/png' if attachments.image_kind(raw) == 'png' else 'image/jpeg'
    if suffix in ('.gif', '.webp'):
        return raw, 'image/' + suffix[1:]
    if suffix == '.pdf' and raw.startswith(b'%PDF-'):
        return raw, 'application/pdf'
    if suffix in web_files.TEXT | {'.svg', '.html', '.htm'} and len(raw) <= web_files.PREVIEW_BYTES:
        try:
            raw.decode('utf-8')
            return raw, 'text/plain; charset=utf-8'
        except ValueError:
            pass
    return raw, 'application/octet-stream'


def preview_document(raw, suffix, page):
    if suffix == '.docx':
        return office_preview.document(suffix, raw)
    if suffix != '.pdf' or not raw.startswith(b'%PDF-') or type(page) is not int or not 1 <= page <= 100000:
        raise ValueError()
    with tempfile.TemporaryDirectory(prefix='leswi-phone-pdf-') as folder:
        path = pathlib.Path(folder) / 'document.pdf'
        path.write_bytes(raw)
        total, [(_, image, _)] = attachments.pdf_pages(path, [page], folder)
    return dict(kind='pdf', pages=total, png=base64.b64encode(image).decode('ascii'))


def tasks(chat, lane=''):
    with chat.net.lock:
        rows = chat.net.db.execute('SELECT * FROM executions WHERE ended IS NULL AND project=? ORDER BY started',
                                   (chat.project(),)).fetchall()
    result = []
    for row in rows:
        if row['member'] not in chat.work_members or lanes.run_lane(chat.net, row) != lane:
            continue
        item = progress.view(chat.net, row)
        result.append({'id': item['id'], 'member': item['member'], 'label': chat.label(item['member']),
                       'title': item['title'], 'status': item['phase'] if item['status'] == '进行中' and item['phase'] else item['status'],
                       'detail': scrub(hide_internals(item['said'] or item['activity']))[:350],
                       'seconds': int(item['seconds']), 'stopping': item['stop_deadline'] is not None})
    return sorted(result, key=lambda r: r['label'].casefold())


def reviews(chat):
    out = []
    for rid, run in chat.relay.snapshot()['runs'].items():
        if (run['halted'] or run['project'] != chat.project() or run.get('lane') or run.get('scoped_lane')
                or lanes.lane_of(chat.net, run.get('user_id'))):
            continue
        for i, step in enumerate(run['steps']):
            if step.get('reviewer') == '用户' and step['status'] == '完成' and step.get('review') == '待验收':
                out.append({'run': rid, 'index': i, 'round': step.get('rework', 0), 'label': chat.label(step['member']),
                            'task': scrub(step['what']), 'delivery': scrub(str(step['output'].get('交付') or ''))})
    return out


def upload_items(files):
    if not isinstance(files, list) or not 1 <= len(files) <= 6:
        raise ValueError()
    total, items = 0, []
    for f in files:
        if not isinstance(f, dict) or not isinstance(f.get('name'), str) or not isinstance(f.get('data'), str):
            raise ValueError()
        name = f['name']
        if (not 1 <= len(name) <= 160 or re.search(r'[\x00-\x1f\\/:*?"<>|]', name) or name.startswith('.')
                or pathlib.PureWindowsPath(name).suffix.lower() not in attachments.IMAGES | attachments.TEXT | attachments.DOCUMENTS):
            raise ValueError()
        raw = base64.b64decode(f['data'], validate=True)
        total += len(raw)
        if not raw or total > attachments.MAX_FILE_BYTES:
            raise ValueError()
        items.append((attachments.safe_name(name), raw))
    return items


class Work:
    def __init__(self, app, chat, lane=''):
        self.lane = lane
        self.key = secrets.token_urlsafe(16)
        self.allow_new = False
        self.app, self.chat = app, chat
        self.net, self.space, self.project = chat.net, chat.space_id, chat.project()
        self.power = chat.power_members()
        self.window = secrets.token_hex(16)
        self.sent = {}
        self.last_send = -1
        self.revision = None
        self.refreshed = 0

    def ended(self, *, background=False):
        """Why the desktop no longer shows what this phone was approved for; '' while it still does."""
        chat = self.chat
        current = self.app.open_room(self.space) if background else self.app.view
        if (current is not chat or self.app.imported or chat.closed or chat.net is not self.net
                or chat.space_id != self.space or chat.in_life()):
            return 'space'
        if chat.project() != self.project:
            return 'project'
        return 'power' if chat.power_members() != self.power else ''

    def builds(self):
        # Only a simple project request from the member this device addressed. Unknown card types stay local.
        with self.app.hub.lock:
            origins = {e['data']['id']: self.sent[e['data']['request_id']][0] for e in self.app.hub.recent
                       if e['kind'] == 'user' and e['data'].get('send_window') == self.window
                       and e['data'].get('request_id') in self.sent and e['data'].get('id')}
        cards, waiting = [], False
        for r in list(self.chat.build_requests.values()):
            if r.get('project') != self.project or lanes.lane_of(self.net, r.get('user_id')):
                continue
            if (not self.project or set(r) != {'id', 'member', 'label', 'what', 'text', 'user_id', 'files', 'project'}
                    or origins.get(r['user_id']) != r['member'] or r['member'] not in members(self.chat)):
                waiting = True
                continue
            cards.append({'id': r['id'], 'label': r['label'], 'task': scrub(build.shown_what(r['what'])),
                          'files': r['files'] or []})
        return cards, waiting

    def state(self, body):
        chat = self.chat
        work = tasks(chat, self.lane)
        busy = {t['member'] for t in work}
        roster = [{'id': m, 'label': chat.label(m), 'busy': m in busy} for m in members(chat)]
        with chat.busy_lock:
            cards, waiting = ([], False) if self.lane else self.builds()
        with self.app.hub.lock:
            failed = [e['data']['request_id'] for e in self.app.hub.recent
                      if e['kind'] == 'failed' and e['data'].get('send_window') == self.window]
        result = dict(context(chat), members=roster, tasks=work, waiting=waiting, builds=cards, reviews=[] if self.lane else reviews(chat), failed=failed)
        # Only public drafts of currently visible tasks. Never forward raw events or model traces.
        active = {(t['id'], t['member']) for t in work}
        result['partials'] = []
        if active:
            for d in self.app.stream_state(chat)['partials']:
                if (d.get('lane') or '') != self.lane or (d.get('execution'), d['member']) not in active:
                    continue
                if text := scrub(hide_internals(visible_part(d['text']))):
                    result['partials'].append(dict(id=d['execution'], label=chat.label(d['member']), text=text))
        # The chat is append-only. Refresh late attachments even when no further reply arrives.
        with chat.net.lock:
            newest = chat.net.db.execute("SELECT MAX(id) FROM originals WHERE lane=? AND session!=?",
                                         (self.lane, chapters.PRIVATE)).fetchone()[0]
        now = time.monotonic()
        if self.revision != newest or now - self.refreshed >= 10 or body.get('since') != self.revision or not self.revision:
            result['messages'] = messages(chat, self.project, self.lane)
            self.revision, self.refreshed = newest, now
        result['revision'] = newest
        return result

    def send(self, body, items=()):
        member, text, rid = (body.get(key) for key in ('member', 'text', 'id'))
        if not isinstance(rid, str) or not re.fullmatch(r'[0-9a-f]{32}', rid):
            raise ValueError()
        if items and text == '':
            text = attachments.ALONE
        if not isinstance(text, str) or not 0 < len(text.strip()) <= 6000 or member not in members(self.chat):
            raise ValueError()
        signature = (member, text, tuple((name, hashlib.sha256(raw).digest()) for name, raw in items))
        if rid in self.sent:
            if self.sent[rid] != signature:
                raise ValueError()
            return {'ok': True}
        if any(m != member for m in self.chat.at_members(text)):
            raise ValueError()
        # Never accept a desktop upload handle, draft or project from the device. The send worker
        # captures its own attachment objects synchronously before window_action returns.
        ids = []
        try:
            if items:
                # Upload handles are stamped with the request room, not the foreground window.
                with self.app.request_space(self.space):
                    for name, raw in items:
                        ids.append(self.app.upload(name, raw)['id'])
            with self.chat.pinned(self.project):
                self.app.window_action('send', {'space': self.space, 'lane': self.lane, 'targets': [member], 'talking_to': member,
                                                'text': text, 'request_id': rid, 'send_window': self.window,
                                                'from_phone': True, 'attachments': ids.copy()})
        finally:
            if ids:
                self.app.release_uploads(ids)
        self.sent[rid] = signature
        self.last_send = time.monotonic()
        return {'ok': True}

    def action(self, path, body):
        if path == '/state':
            return self.state(body)
        if path == '/file':
            return read_file(self.chat, body, lane=self.lane)
        if self.lane and path in ('/build', '/review'):
            raise ValueError()
        if path == '/send':
            return self.send(body)
        if path == '/send-files':
            return self.send(body, upload_items(body.get('files')))
        if path == '/answer':
            mid = body.get('id')
            if type(mid) is not int or self.ended(background=True):
                raise ValueError()
            if not any(m['id'] == mid and m.get('card', {}).get('state') == 'open'
                       for m in messages(self.chat, self.project, self.lane)):
                raise ValueError()
            with self.chat.pinned(self.project):
                state = self.chat.answer_question_card(mid, body.get('answers'))
            return {'state': state['state']}
        if path == '/build':
            rid, accept = body.get('id'), body.get('accepted')
            with self.chat.busy_lock:
                if type(accept) is not bool or not any(c['id'] == rid for c in self.builds()[0]):
                    raise ValueError()
                self.chat.answer_build(rid, accept)
            self.chat.on_event('build_answered', {'id': rid, 'cancelled': not accept})
            return {'ok': True}
        if path == '/review':
            with self.chat.busy_lock:
                if not any(all(r[k] == body.get(k) for k in ('run', 'index', 'round')) for r in reviews(self.chat)):
                    raise ValueError()
                return self.chat.answer_user_review(body['run'], body['index'], body.get('accepted'))
        if path == '/stop':
            eid = body.get('id')
            if not any(t['id'] == eid and not t['stopping'] for t in tasks(self.chat, self.lane)):
                raise ValueError()
            self.chat.stop_execution(eid)
            return {'ok': True}
        raise ValueError()
