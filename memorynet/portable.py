"""Take the memory to another computer (DESIGN 10 / 14.2).

Everyday data is not encrypted for now (protect.py, user decision 2026-10-29); what was sealed to this Windows account
before is read and travels plain inside the export. The export itself stays encrypted under a passphrase the user
chooses (scrypt + AES-256-GCM, a single .mnx file): it is what leaves the computer. Import checks every file against
the manifest and seals private photos and avatars to the destination Windows account. Without the passphrase
the file cannot be opened, by anyone, including the user: there is no recovery.
"""
import datetime
import hashlib
import io
import json
import os
import pathlib
import zipfile

from . import backup, life_voice, private_media, vendor, work_archive  # noqa: F401  (puts MemoryNet's own vendor folder on the path)
from .protect import default_protector
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b'MNX1'
MIN_PASSPHRASE = 8
_SCRYPT = dict(n=2 ** 15, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32)


def _key(passphrase, salt):
    if len(passphrase) < MIN_PASSPHRASE:
        raise ValueError(f'口令至少 {MIN_PASSPHRASE} 个字符。')
    return hashlib.scrypt(passphrase.encode('utf-8'), salt=salt, **_SCRYPT)


def _space_files(net, prefix='', attachments=False):
    """One space, opened (net.db, originals, gallery index and thumbnails; attachments when asked)."""
    with net.lock:
        files = {prefix + 'net.db': net.snapshot()}  # also flushes the originals still being written
        for f in life_voice.media_files(net.folder):
            files[prefix + 'voice-media/' + f.name] = life_voice.open_media(f)
    from . import worklog
    with net.lock:
        files[prefix + 'work.db'] = worklog.snapshot(net)
        archive = net.folder / work_archive.FILENAME
        if archive.is_file():
            files[prefix + work_archive.FILENAME] = archive.read_bytes()
    for number in net.originals.numbers():  # plain or sealed, whichever this computer has
        files[prefix + f'originals/seg-{number:06d}.json'] = net.originals.raw(number)
    # The gallery's thumbnails and its index travel along (the "framework" of each picture); full images do not.
    gallery = net.folder / 'gallery'
    if (gallery / 'index.mns').exists():
        files[prefix + 'gallery/index.json'] = net.protector.open((gallery / 'index.mns').read_bytes())
        for thumb in sorted(gallery.glob('*.thumb.mna')):
            files[prefix + 'gallery/' + thumb.name] = net.protector.open(thumb.read_bytes())
    if attachments:  # files sent in the chat, stickers among them
        for f in sorted((net.folder / 'attachments').glob('*.mna')):
            files[prefix + 'attachments/' + f.name] = net.protector.open(f.read_bytes())
        for f in (net.folder / 'reference-photos').glob('*'):
            if f.is_file() and (f.name == 'original.txt' or private_media.REFERENCE_PHOTO.fullmatch(f.name)):
                data = f.read_bytes() if f.name == 'original.txt' else private_media.read(f)
                files[prefix + 'reference-photos/' + f.name] = data
    with net.lock:
        counts = {'originals': net.db.execute('SELECT count(*) FROM originals').fetchone()[0],
                  'nodes': net.db.execute('SELECT count(*) FROM chapters').fetchone()[0]}  # 'nodes': kept name, now chapters
    return files, counts


def _seal(files, manifest, target, passphrase):
    key = _key(passphrase, salt := os.urandom(16))
    manifest['files'] = backup.digests(files)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
        z.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False))
    nonce = os.urandom(12)
    sealed = AESGCM(key).encrypt(nonce, stream.getvalue(), MAGIC + salt)
    target = pathlib.Path(target)
    temp = target.with_name(target.name + '.tmp')
    temp.write_bytes(MAGIC + salt + nonce + sealed)
    os.replace(temp, target)


# ----- everything at once (user decision 2026-10-27, for moving to another computer) ---------------------------
# Every space (the life net too) with its attachments and stickers, and the app-wide things that make Leswi feel
# the same: plugins (大肥鱼), her sticker folder, skills, custom avatars, API member entries and pinned versions.
# Never: logins, API keys (accounts/), installed versions, this computer's caretaker model choice or max permissions.
# skills-life: the life area's own skill library (roadmap 29); an older export without it gets one copied from
# 'skills' the first time Leswi opens (groupchat.life_library). meet.json: the slips handed between the areas (meet.py).
ROOT_FOLDERS = ('plugins', 'stickers', 'skills', 'skills-life', 'avatars')
ROOT_FILES = ('members.json', 'pins.json', 'companion.json', 'names.json', 'meet.json')  # names: what the user calls them
OWN_FILES = tuple(name + suffix for name in backup.OWN for suffix in ('', *backup.SIDE))


def export_all(spaces, current_net, target, passphrase):
    """spaces: spaces.Spaces; current_net: the space open right now (its memory may be newer than its file)."""
    from .net import MemoryNet
    files, counts = {}, {}
    # stored(), not all(): the retired shared room still goes along whole (Codex 12-09).
    for space in spaces.stored():
        folder = spaces.root / space['folder']
        prefix = f"spaces/{space['id']}/"
        if folder.resolve() == current_net.folder.resolve():
            got, counts[space['id']] = _space_files(current_net, prefix, attachments=True)
        elif (folder / 'net.db').is_file() or (folder / 'net.mnc').is_file():
            net = MemoryNet(folder, read_only=True)  # read as it is on disk; a copy, never written back
            try:
                got, counts[space['id']] = _space_files(net, prefix, attachments=True)
            finally:
                net.db.close()
        else:
            continue  # created, never used: it travels as an entry in the list only
        files.update(got)
    files['spaces.json'] = json.dumps(spaces.saved_state(), ensure_ascii=False).encode('utf-8')
    root = spaces.root
    persona_avatars = {p for folder in (root / 'plugins').glob('*') if (p := private_media.persona_avatar(folder))}
    for sub in ROOT_FOLDERS:
        for f in sorted((root / sub).rglob('*')) if (root / sub).is_dir() else []:
            if f.is_file() and '__pycache__' not in f.parts and not f.name.startswith('.private-image-'):
                image = f in persona_avatars or (sub == 'avatars' and f.suffix.lower() in private_media.IMAGE_EXTENSIONS)
                files[f'root/{sub}/' + f.relative_to(root / sub).as_posix()] = private_media.read(f) if image else f.read_bytes()
    for name in ROOT_FILES:
        if (root / name).is_file():
            files['root/' + name] = (root / name).read_bytes()
    from . import own
    for life in (False, True):  # her page and notes, which follow her from space to space (own.py)
        data = own.snapshot(root, life)
        if data is not None:
            files['root/' + own.file(root, life).name] = data
    manifest = {'format': 'leswi-all', 'version': 1, 'created': datetime.datetime.now().isoformat(timespec='seconds'),
                'spaces': [{'id': s['id'], 'name': s['name'], 'kind': s.get('kind', 'work')} for s in spaces.stored()], 'counts': counts}
    _seal(files, manifest, target, passphrase)
    return manifest


def install_all(source, passphrase, root, protector, *, before_switch=None):
    """Decrypt once. Do not even close the open rooms until the replacement is ready."""
    manifest, files = read(source, passphrase)
    if manifest.get('format') != 'leswi-all':
        raise ValueError('这个文件是单个空间的导出，请用"导入…"。')
    state = json.loads(files['spaces.json'])
    entries = state['spaces'] + state.get('life_chats', [])
    ids = {s['id'] for s in entries}
    if (not entries or len(entries) != len(ids) or state['current'] not in ids
            or ids != {s['id'] for s in manifest['spaces']} or not set(manifest['counts']) <= ids):
        raise ValueError('导出文件的空间清单不完整。')
    backup.check_spaces(entries)
    for name in files:
        top, _, sub = backup.relative(name).partition('/')
        if top == 'root' and (sub in ROOT_FILES + backup.OWN or sub.partition('/')[0] in ROOT_FOLDERS):
            continue
        if name != 'spaces.json' and not (top == 'spaces' and sub.partition('/')[0] in ids):
            raise ValueError('导出文件含有不支持的位置。')
    root = pathlib.Path(root)
    root.mkdir(parents=True, exist_ok=True)
    backup.check_space(root, map(len, files.values()))
    # A restore requested here must not run against the other computer's data on restart.
    moving = {'spaces', 'life-chats', 'container', 'spaces.mns', 'spaces.json', backup.PENDING,
              *ROOT_FOLDERS, *ROOT_FILES, *OWN_FILES}
    with backup.staged(root, moving, keep=True, before_switch=before_switch) as (stage, saved):
        for space in entries:
            key = space['id']
            prefix = f'spaces/{key}/'
            mine = {n[len(prefix):]: b for n, b in files.items() if n.startswith(prefix)}
            if not mine and key not in manifest['counts']:
                continue  # created but never opened
            if 'net.db' not in mine:
                raise ValueError('导出文件缺少空间记忆。')
            dst = stage / space['folder']
            _install_space(mine, dst, protector)
            for name in ('net.db', 'work.db', work_archive.FILENAME):
                if name in mine:
                    backup.check_database(dst / name)
        (stage / 'spaces.json').write_bytes(files['spaces.json'])
        for name, data in files.items():
            if name.startswith('root/'):
                target = stage / name[5:]
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open('xb') as f:
                    f.write(data)
                if target.parent == stage and target.name in backup.OWN:
                    backup.check_database(target)
    return dict(manifest, backup=str(saved))


def export(net, target, passphrase):
    """Write one passphrase-encrypted file holding this space's memory. Returns what was exported."""
    from . import own
    files, counts = _space_files(net)
    files['net.db'] = own.into_snapshot(net, files['net.db'])  # her page and notes travel with it (own.py)
    _seal(files, {'format': 'memorynet-portable', 'version': 1, 'created': datetime.datetime.now().isoformat(timespec='seconds'),
                  'counts': counts}, target, passphrase)
    return counts


def read(source, passphrase):
    """Decrypt and verify an export; returns (manifest, files). Wrong passphrase and damage look alike."""
    raw = pathlib.Path(source).read_bytes()
    if not raw.startswith(MAGIC):
        raise ValueError('这不是 Leswi 导出的记忆文件。')
    salt, nonce, sealed = raw[4:20], raw[20:32], raw[32:]
    key = _key(passphrase, salt)
    try:
        plain = AESGCM(key).decrypt(nonce, sealed, MAGIC + salt)
    except InvalidTag:
        raise ValueError('口令不对，或者文件已损坏。') from None
    with zipfile.ZipFile(io.BytesIO(plain)) as z:
        manifest = json.loads(z.read('manifest.json'))
        files = {n: z.read(n) for n in manifest['files']}
    if backup.digests(files) != manifest['files']:
        raise ValueError('导出文件内容校验失败。')
    return manifest, files


def install(source, passphrase, folder, protector):
    """Unpack an export into an empty folder."""
    manifest, files = read(source, passphrase)
    if manifest.get('format') == 'leswi-all':
        raise ValueError('这个文件是"全部导出"的，请用"全部导入…"。')
    _install_space(files, folder, protector)
    return manifest


def _install_space(files, folder, protector):
    """Write one space's files into an empty folder using the destination's storage policies."""
    folder = pathlib.Path(folder)
    if folder.exists() and any(folder.iterdir()):
        raise FileExistsError('目标文件夹不是空的，未导入：' + str(folder))
    (folder / 'originals').mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        if name.startswith('originals/'):
            (folder / 'originals' / (pathlib.PurePosixPath(name).stem + '.mnp')).write_bytes(protector.seal(data))
    if 'gallery/index.json' in files:
        (folder / 'gallery').mkdir(exist_ok=True)
        index = json.loads(files['gallery/index.json'])
        for item in index['items'].values():
            item['full'] = False  # only thumbnails came along
        (folder / 'gallery' / 'index.mns').write_bytes(protector.seal(json.dumps(index, ensure_ascii=False).encode('utf-8')))
        for name, data in files.items():
            if name.startswith('gallery/') and name.endswith('.thumb.mna'):
                (folder / 'gallery' / pathlib.PurePosixPath(name).name).write_bytes(protector.seal(data))
    attachments = {n: d for n, d in files.items() if n.startswith('attachments/')}
    if attachments:
        (folder / 'attachments').mkdir(exist_ok=True)
        for name, data in attachments.items():
            (folder / 'attachments' / pathlib.PurePosixPath(name).name).write_bytes(protector.seal(data))
    for name, data in files.items():
        prefix, _, file = name.partition('/')
        if prefix == 'voice-media' and life_voice.media_name(file):
            destination = life_voice.media_folder(folder, create=True) / file
            destination.write_bytes(default_protector().seal(data))
        if prefix == 'reference-photos' and (file == 'original.txt' or private_media.REFERENCE_PHOTO.fullmatch(file)):
            (folder / prefix).mkdir(exist_ok=True)
            (folder / prefix / file).write_bytes(data)
    (folder / 'net.db').write_bytes(files['net.db'])  # the net is a plain database file now (net.py)
    if 'work.db' in files:
        if work_archive.FILENAME in files:
            (folder / work_archive.FILENAME).write_bytes(files[work_archive.FILENAME])
        (folder / 'work.db').write_bytes(files['work.db'])
    (folder / 'container.json').write_text(json.dumps({'format': 'memorynet-container', 'version': 1}), encoding='utf-8')
