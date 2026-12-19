"""The gallery: drawn pictures, kept apart from the memory net (user decisions 2026-10-27).

- The memory net holds only text: what was drawn, what the user asked to change, the final description,
  and the gallery number. Pictures live here, so drawing a lot never makes the memory net large.
- Every picture keeps its full image for 30 days; the user is reminded a few days before; then the full
  image is deleted and a small thumbnail stays for good (text + thumbnail are enough to redraw it later).
- Favourites keep their full image. A size cap deletes the oldest full images first when drawing heavily.
- Versions of one drawing are one task ("画一条龙" ... ten changes ... 定稿).
Everything here is written with the same protector as the conversation: plain since 2026-10-29 (protect.py).
"""
import json
import os
import pathlib
import subprocess
import tempfile
import threading
import time

KEEP_DAYS = 30
REMIND_DAYS = 3
TASK_IDLE = 2 * 3600  # a drawing task left alone this long is finished; the next drawing starts a new one
THUMB_SIDE = 192

_THUMB_SCRIPT = r'''
Add-Type -AssemblyName System.Drawing
$src = [System.Drawing.Image]::FromFile($args[0])
$scale = [Math]::Min(1.0, {side} / [Math]::Max($src.Width, $src.Height))
$w = [Math]::Max(1, [int]($src.Width * $scale)); $h = [Math]::Max(1, [int]($src.Height * $scale))
$dst = New-Object System.Drawing.Bitmap $w, $h
$g = [System.Drawing.Graphics]::FromImage($dst)
$g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
$g.Clear([System.Drawing.Color]::White); $g.DrawImage($src, 0, 0, $w, $h)
$codec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' }
$p = New-Object System.Drawing.Imaging.EncoderParameters 1
$p.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter ([System.Drawing.Imaging.Encoder]::Quality), 82L
$dst.Save($args[1], $codec, $p); $g.Dispose(); $dst.Dispose(); $src.Dispose()
'''


def make_thumbnail(raw, side=THUMB_SIDE):
    """A small JPEG of a picture (long side at most `side` px), with Windows' own image library (nothing to install)."""
    with tempfile.TemporaryDirectory(prefix='thumb-') as tmp:
        src, dst, script = (pathlib.Path(tmp) / n for n in ('in.img', 'out.jpg', 'thumb.ps1'))
        src.write_bytes(raw)
        script.write_text(_THUMB_SCRIPT.replace('{side}', str(int(side))), encoding='utf-8')
        flags = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
        subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(script), str(src), str(dst)],
                       capture_output=True, timeout=60, **flags)
        if not dst.is_file():
            raise RuntimeError('缩略图没有做成。')
        return dst.read_bytes()


class Gallery:
    def __init__(self, folder, protector, thumbnailer=make_thumbnail, clock=time.time):
        self.folder = pathlib.Path(folder)
        self.protector, self.thumbnailer, self.clock = protector, thumbnailer, clock
        self.lock = threading.RLock()
        self.index_file = self.folder / 'index.mns'
        self.state = self._load()

    # ----- storage ---------------------------------------------------------------------------------
    def _load(self):
        if self.index_file.exists():
            return json.loads(self.protector.open(self.index_file.read_bytes()).decode('utf-8'))
        return {'next': 1, 'items': {}, 'tasks': {}}

    def _save(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        temp = self.index_file.with_suffix('.tmp')
        temp.write_bytes(self.protector.seal(json.dumps(self.state, ensure_ascii=False).encode('utf-8')))
        os.replace(temp, self.index_file)

    def _full(self, item_id):
        return self.folder / f'{item_id}.mna'

    def _thumb(self, item_id):
        return self.folder / f'{item_id}.thumb.mna'

    def item(self, item_id):
        with self.lock:
            found = self.state['items'].get(str(item_id))
            if not found:
                raise KeyError('画廊里没有这张图。')
            return dict(found)

    def task(self, task_id):
        with self.lock:
            return dict(self.state['tasks'][str(task_id)])

    # ----- drawing tasks ---------------------------------------------------------------------------
    def open_task(self):
        """The drawing still being worked on (not finalised, touched recently), or None."""
        with self.lock:
            now = self.clock()
            tasks = [t for t in self.state['tasks'].values() if t['open'] and now - t['last'] < TASK_IDLE]
            return dict(max(tasks, key=lambda t: t['last'])) if tasks else None

    def close_open(self):
        """The user said this was not meant as drawing: the open task ends here."""
        with self.lock:
            for t in self.state['tasks'].values():
                t['open'] = False
            self._save()

    def start_task(self, subject, user_id, text):
        with self.lock:
            task_id = self.state['next']
            self.state['next'] += 1
            self.state['tasks'][str(task_id)] = {'id': task_id, 'subject': subject[:80], 'created': self.clock(), 'last': self.clock(),
                                                 'open': True, 'final': None, 'node': None, 'requests': [[user_id, text[:300]]]}
            self._save()
            return task_id

    def add_request(self, task_id, user_id, text):
        with self.lock:
            task = self.state['tasks'][str(task_id)]
            task['requests'].append([user_id, text[:300]])
            task['last'] = self.clock()
            self._save()

    def add(self, task_id, reply_id, pictures, description=''):
        """New versions of a task: the full image kept for 30 days, a thumbnail for good."""
        added = []
        for name, raw in pictures:
            try:
                thumb = self.thumbnailer(raw)
            except Exception:
                thumb = None  # without a thumbnail the full image is simply kept until it expires
            with self.lock:
                item_id = self.state['next']
                self.state['next'] += 1
                task = self.state['tasks'][str(task_id)]
                version = 1 + sum(1 for i in self.state['items'].values() if i['task'] == task_id)
                self.folder.mkdir(parents=True, exist_ok=True)
                self._full(item_id).write_bytes(self.protector.seal(raw))
                if thumb:
                    self._thumb(item_id).write_bytes(self.protector.seal(thumb))
                item = {'id': item_id, 'task': task_id, 'version': version, 'reply': reply_id, 'name': name, 'created': self.clock(),
                        'full': True, 'thumb': bool(thumb), 'size': len(raw), 'favorite': False, 'final': False, 'saved_to': '',
                        'reminded': False, 'description': description[:400]}
                self.state['items'][str(item_id)] = item
                task['last'] = self.clock()
                self._save()
                added.append(dict(item))
        return added

    def for_reply(self, reply_id):
        with self.lock:
            return sorted((dict(i) for i in self.state['items'].values() if i['reply'] == int(reply_id)), key=lambda i: i['id'])

    def link_reply(self, ids, reply_id, description):
        with self.lock:
            items = [self.state['items'][str(key)] for key in ids]
            for item in items:
                item.update(reply=reply_id, description=description[:400])
            self._save()
            return [dict(item) for item in items]

    def all(self):
        with self.lock:
            return sorted((dict(i) for i in self.state['items'].values()), key=lambda i: -i['id'])

    def picture(self, item_id, prefer='full'):
        """(bytes, mime) of the full image, or the thumbnail once the full one is gone."""
        item = self.item(item_id)
        if prefer == 'full' and item['full'] and self._full(item_id).exists():
            raw = self.protector.open(self._full(item_id).read_bytes())
            return raw, 'image/png' if raw[:4] == b'\x89PNG' else 'image/jpeg'
        if self._thumb(item_id).exists():
            return self.protector.open(self._thumb(item_id).read_bytes()), 'image/jpeg'
        raise KeyError('这张图已经清理了。')

    # ----- the user's choices -----------------------------------------------------------------------
    def set_favorite(self, item_id, on):
        with self.lock:
            self.state['items'][str(item_id)]['favorite'] = bool(on)
            self._save()
            return self.item(item_id)

    def finalize(self, item_id):
        """This version is the one: the task is finished (another version can still be chosen later)."""
        with self.lock:
            item = self.state['items'][str(item_id)]
            for other in self.state['items'].values():
                if other['task'] == item['task']:
                    other['final'] = other['id'] == item['id']
            task = self.state['tasks'][str(item['task'])]
            task['final'], task['open'], task['last'] = item['id'], False, self.clock()
            self._save()
            return dict(item), dict(task)

    def set_task_summary(self, task_id, text):
        """定稿: what was asked, in order, and how it was finally drawn; kept with the drawing, not in the memory
        (2026-10-31: the old card net that held it is gone). Finding a drawing by description reads it."""
        with self.lock:
            self.state['tasks'][str(task_id)]['summary'] = str(text)
            self._save()

    def mark_saved(self, item_id, path):
        with self.lock:
            self.state['items'][str(item_id)]['saved_to'] = str(path)
            self._save()

    # ----- keeping it small -------------------------------------------------------------------------
    def usage(self):
        return sum(f.stat().st_size for f in self.folder.glob('*.mna')) if self.folder.is_dir() else 0

    def _drop_full(self, item):
        self._full(item['id']).unlink(missing_ok=True)
        item['full'] = False

    def maintain(self, cap_bytes=None):
        """Expire full images after 30 days, enforce the size cap, and list what needs a reminder."""
        now, expired, reminders = self.clock(), [], []
        with self.lock:
            items = sorted(self.state['items'].values(), key=lambda i: i['created'])
            for item in items:
                if not item['full'] or item['favorite']:
                    continue
                age = (now - item['created']) / 86400
                if age >= KEEP_DAYS:
                    self._drop_full(item)
                    expired.append(item['id'])
                elif age >= KEEP_DAYS - REMIND_DAYS and not item['reminded']:
                    item['reminded'] = True
                    reminders.append(dict(item))
            if cap_bytes:
                total = self.usage()
                # drafts first, then finished pictures; favourites never
                for item in sorted((i for i in items if i['full'] and not i['favorite']), key=lambda i: (i['final'], i['created'])):
                    if total <= cap_bytes:
                        break
                    total -= self._full(item['id']).stat().st_size if self._full(item['id']).exists() else 0
                    self._drop_full(item)
                    expired.append(item['id'])
            if expired or reminders:
                self._save()
        return {'expired': expired, 'reminders': reminders}

    def clean_now(self):
        """The settings button: drop the full image of everything that is neither a favourite nor final."""
        with self.lock:
            dropped = [i['id'] for i in self.state['items'].values() if i['full'] and not i['favorite'] and not i['final']]
            for item_id in dropped:
                self._drop_full(self.state['items'][str(item_id)])
            self._save()
            return dropped
