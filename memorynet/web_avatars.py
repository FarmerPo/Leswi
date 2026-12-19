"""Custom avatars and the fallback portraits used in the window."""
import mimetypes
from pathlib import Path
import threading
from urllib.parse import quote, urlencode

from . import attachments, characters, private_media

STATIC = Path(__file__).with_name('webui')
_LOCK = threading.RLock()
# User 2026-12-09 ("代码画的还是太丑，用我们现在设置里的那些来表现"): a member without a portrait shows the same
# neutral text badge as her card in the settings (brands.js), not a drawn face. Companions keep their faces.
BADGES = {'gemini': 'GE', 'grok': 'GR', 'kimi': 'KI', 'qwen': 'QW', 'zhipu': '智谱', 'openrouter': 'OR', 'ollama': 'OL'}


def badge(member):
    text = BADGES.get(member)
    head = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" fill="{"#2a2a2d" if text is None else "#ecebe7"}"/>'
    if text is None:  # any other API service: the dark "</>" of "其他 API 服务"
        body = ('<path d="M24 22 14 32l10 10M40 22l10 10-10 10M35.5 18l-7 28" fill="none" stroke="#c9c6bf" '
                'stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>')
    else:
        body = (f'<text x="32" y="33" text-anchor="middle" dominant-baseline="central" fill="#2b2a28" font-weight="600" '
                f'font-size="{24 if text.isascii() else 20}" font-family="Segoe UI, Microsoft YaHei, sans-serif">{text}</text>')
    return f'{head}{body}</svg>'.encode('utf-8')


class Avatars:
    def avatar_url(self, member):
        query = urlencode({'t': self.token, 'v': self.avatar_version.get(member, 0)})
        return f'/api/avatar/{quote(member, safe="")}?{query}'

    def custom_avatar(self, member):
        folder = self.avatar_folder()
        return next((path for kind in ('png', 'jpg') if (path := folder / f'{member}.{kind}').is_file()), None)

    def avatar(self, member):
        for chat in (self.chat, getattr(self.chat, 'sibling', None)):
            if chat is not None:
                whose = (chat.members.get(member) or getattr(chat, 'companions', {}).get(member)
                         or getattr(chat, 'work_members', {}).get(member))
                if whose is not None:
                    break
        else:  # not connected yet, e.g. the first-run login page: still show the bundled portrait
            bundled = STATIC / 'avatars' / f'{member}.png'
            if '/' not in member and '\\' not in member and bundled.is_file():
                return private_media.read(bundled), 'image/png'
            return (badge(member) if member in BADGES else characters.svg(member)), 'image/svg+xml'
        with _LOCK:
            if custom := self.custom_avatar(member):
                return private_media.read(custom), mimetypes.guess_type(custom.name)[0]
        own = getattr(whose, 'avatar', None)
        # Codex 2026-12-09: one added through "其他 API 服务" under a preset's name (id gemini, preset custom) has the
        # dark "</>" of her settings card, not the preset's badge or bundled portrait. Older entries without a preset
        # are read by their id, as the settings card reads them.
        custom = getattr(whose, 'preset', None) == 'custom'
        for file in ([Path(own)] if own else []) + ([] if custom else [STATIC / 'avatars' / f'{member}.png']):
            if file.is_file():
                return private_media.read(file), mimetypes.guess_type(file.name)[0] or 'image/png'
        if custom:
            return badge(None), 'image/svg+xml'
        if member in BADGES or (member not in characters.PRESETS and member in getattr(chat, 'work_members', {})):
            return badge(member), 'image/svg+xml'
        return characters.svg(member, self.colors.get(member, '#3d6fa8')), 'image/svg+xml'

    def set_avatar(self, member, raw):
        if member not in dict(self.chat.work_members, **self.chat.companions):
            raise KeyError('没有这个成员。')
        if len(raw) > 5 * 1024 * 1024:
            raise ValueError('图片超过 5 MB。')
        kind = attachments.image_kind(raw)
        folder = self.avatar_folder()
        with _LOCK:
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f'{member}.{kind}'
            private_media.write(target, raw)
            for old in folder.glob(member + '.*'):
                if old != target:
                    old.unlink()
            return self.avatar_changed(member)

    def reset_avatar(self, member):
        if member not in dict(self.chat.work_members, **self.chat.companions):
            raise KeyError('没有这个成员。')
        with _LOCK:
            for old in self.avatar_folder().glob(member + '.*'):
                old.unlink()
            return self.avatar_changed(member)

    def avatar_changed(self, member):
        self.avatar_version[member] = self.avatar_version.get(member, 0) + 1
        self.hub.put('avatar', {'member': member, 'url': self.avatar_url(member)})
        return {'ok': True}
