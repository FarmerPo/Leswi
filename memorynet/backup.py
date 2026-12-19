"""Backups of the memory, made by themselves, and one-click restore (user decision 2026-10-29).

Why: each change is on disk as it happens now (net.py), so the old "previous save" copy (net.prev) is gone, and the
caretaker changes many memories at once by itself. A user never backs up by hand and never looks for files: Leswi
keeps a copy before the moments that can change a lot, and the settings list them to go back to.
- Before a new version opens any net for the first time (a new version may change how things are stored): 'upgrade'.
- Before a restore, the state it replaces: 'restore' (choosing the wrong point can be undone too).
What is kept: every space's net (net.db, or the old sealed net.mnc of a net not converted yet) and the list of
spaces. Original messages are only ever added to, never changed: a restored net takes back in what was said after
the copy (net._recover_originals), so a restore undoes memory changes, never words.
Work chapters live in work.db: included in backups, but an existing work record is never replaced on restore.
A restore is applied on the next start, before any net is open.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, nullcontext
import hashlib
import json
import os
import pathlib
import shutil
import sqlite3
import tempfile
import time

from . import life_voice, work_archive

KEEP = {'night': 3, 'upgrade': 2, 'restore': 2}
NAMES = {'night': '旧版整理前', 'upgrade': '升级前', 'restore': '恢复前'}  # 'night': made by versions before 2026-10-31
PENDING = 'restore-pending.json'
SIDE = ('-wal', '-shm', '-journal')
SWITCH = '.memory-switch'
OWN = ('own-work.db', 'own-life.db')  # own.py


def folder(root):
    return pathlib.Path(root) / 'backups'


def _spaces(root):
    from .spaces import Spaces
    return Spaces(root).all()


def check_space(root, sizes):
    # Round up small files and leave room for metadata, journal pages and the undo record.
    need = (16 << 20) + sum((size // 4096 + 1) * 4096 for size in sizes)
    free = shutil.disk_usage(root).free
    if free < need:
        raise OSError(f'磁盘空间不足，需要约 {(need + 1048575) // 1048576} MB，剩余 {free // 1048576} MB。')


def digests(files):
    """Hash every byte. Overlap independent large files, not tiny voice clips or a single stream."""
    def size(value):
        return len(value) if isinstance(value, bytes) else value.stat().st_size

    def digest(name):
        value = files[name]
        if isinstance(value, bytes):
            return name, hashlib.sha256(value).hexdigest()
        with value.open('rb') as stream:
            return name, hashlib.file_digest(stream, 'sha256').hexdigest()

    large = {n for n, v in files.items() if size(v) >= 8 << 20}
    if not large or len(files) == 1:
        return dict(map(digest, files))
    with ThreadPoolExecutor(max_workers=3) as pool:
        pending = pool.map(digest, large)
        result = dict(map(digest, files.keys() - large))
        result.update(pending)
        return result


def relative(name):
    if not isinstance(name, str) or any(not part or part in ('.', '..') or part.endswith((' ', '.'))
            or any(c in part for c in ':\\\x00') or (os.name == 'nt' and os.path.isreserved(part))
            for part in name.split('/')):
        raise ValueError('记忆文件路径不正确。')
    return name


def check_spaces(entries, known=()):
    """Only real space roots may be replaced. Allow an existing nonstandard local layout on restore."""
    seen = set()
    for entry in entries:
        key, folder = relative(entry['id']), relative(entry['folder'])
        if ('/' in key or folder.casefold() in seen or not isinstance(entry['name'], str)
                or (folder not in known and folder not in ('container', 'spaces/' + key, 'life-chats/' + key))):
            raise ValueError('记忆文件里的空间位置不正确。')
        seen.add(folder.casefold())


def _local(root, name):
    path = root
    for part in relative(name).split('/'):
        path = path / part
        if path.is_symlink() or path.is_junction():
            raise ValueError('记忆文件指向了别处。')
    return path


def _payload(root, entries, *, required=False):
    # The same selection drives the estimate, the snapshot and restore. No originals or home ledger here.
    files, spaces = {}, []
    for entry in entries:
        sub = entry['folder']
        src = _local(root, sub)
        if not (src / 'net.db').is_file() and not (src / 'net.mnc').is_file():
            if required:
                raise ValueError('备份缺少空间记忆：' + entry['name'])
            continue
        spaces.append({k: entry[k] for k in ('id', 'name', 'folder')})
        names = ['net.db' if (src / 'net.db').is_file() else 'net.mnc']
        if (src / 'work.db').is_file():
            names.append('work.db')
            if (src / work_archive.FILENAME).is_file():
                names.append(work_archive.FILENAME)
        names.extend('voice-media/' + p.name for p in life_voice.media_files(src))
        for name in names:
            files[sub + '/' + name] = _local(src, name)
    for name in ('spaces.json', 'spaces.mns', *OWN):
        if (root / name).is_file():
            files[name] = _local(root, name)
    return spaces, files


def _snapshot(src, dst, net):
    if src.suffix != '.db':
        shutil.copy2(src, dst)
        return
    # Include WAL contents, never copy the changing side files themselves.
    opened = net is not None and not net.closed
    with (nullcontext(net.db) if opened else closing(sqlite3.connect(src.resolve().as_uri() + '?mode=ro', uri=True))) as db:
        with closing(sqlite3.connect(dst)) as out:
            db.backup(out)


def _estimate(files):
    for src in files.values():
        yield src.stat().st_size
        wal = src.with_name(src.name + '-wal')
        if src.suffix == '.db' and wal.is_file():
            yield wal.stat().st_size


def _checksum(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _read(path, *, legacy=False):
    data = json.loads(path.read_text(encoding='utf8'))
    if not isinstance(data, dict):
        raise ValueError('记忆文件清单格式不正确。')
    if legacy and not {'version', 'files', 'checksum'}.intersection(data):
        return data
    expected = data.pop('checksum', None)
    if expected != _checksum(data):
        raise ValueError('记忆文件清单校验失败。')
    return data


def _write(path, data):
    data['checksum'] = _checksum(data)
    temp = path.with_suffix('.tmp')
    with temp.open('xb') as f:
        f.write(json.dumps(data, ensure_ascii=False).encode('utf8'))
        f.flush()
        os.fsync(f.fileno())
    temp.replace(path)


def make(root, reason, nets=None, note='', *, protect=None):
    """Publish a snapshot only once all spaces, their media and the checksums are present."""
    root = pathlib.Path(root)
    spaces, files = _payload(root, _spaces(root))
    check_space(root, _estimate(files))
    nets = {pathlib.Path(k).resolve(): v for k, v in (nets or {}).items()}
    base = _local(root, 'backups')
    base.mkdir(exist_ok=True)
    if '/' in relative(reason):
        raise ValueError('备份类别不正确。')
    stamp = time.strftime('%Y%m%d-%H%M%S') + '-' + reason
    target = base / stamp
    n = 1
    while target.exists():
        n += 1
        target = base / f'{stamp}-{n}'
    with tempfile.TemporaryDirectory(dir=base, prefix='.making-') as tmp:
        stage = pathlib.Path(tmp)
        for name, src in files.items():
            dst = stage / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            net = nets.get(src.parent.resolve()) if src.name == 'net.db' else None
            with net.lock if net else nullcontext():
                _snapshot(src, dst, net)
        hashes = digests({n: stage / n for n in files})
        _write(stage / 'manifest.json', dict(reason=reason, at=time.strftime('%Y-%m-%d %H:%M:%S'),
                                             note=note, spaces=spaces, version=2, files=hashes))
        stage.rename(target)
    mine = [b for b in all_backups(root) if b['reason'] == reason]
    mine.sort(key=lambda b: b['id'] not in (target.name, protect))
    for old in mine[KEEP.get(reason, 3):]:
        shutil.rmtree(base / old['id'], ignore_errors=True)
    return target.name


def all_backups(root):
    """Newest first: [{'id', 'reason', 'at', 'label', 'spaces'}]."""
    out = []
    base = folder(root)
    for f in base.iterdir() if base.is_dir() else []:
        if f.name.startswith('.') or f.is_symlink() or f.is_junction():
            continue
        try:
            m = _read(f / 'manifest.json', legacy=True)
            label = f"{m['at'][5:16]} {NAMES.get(m['reason'], m['reason'])}" + (f"（{m['note']}）" if m.get('note') else '')
            item = {'id': f.name, 'reason': m['reason'], 'at': m['at'], 'label': label, 'spaces': [s['name'] for s in m['spaces']]}
            out.append((m['at'], f.stat().st_mtime_ns, f.name, item))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return [row[-1] for row in sorted(out, reverse=True)]


def _source(root, backup_id):
    if '/' in relative(backup_id) or backup_id.startswith('.'):
        raise KeyError('没有这个备份。')
    return _local(root, 'backups/' + backup_id + '/manifest.json')


def ask_restore(root, backup_id):
    """The user chose a point to go back to: applied on the next start (no net may be open while files change)."""
    if not _source(pathlib.Path(root), backup_id).is_file():
        raise KeyError('没有这个备份。')
    (pathlib.Path(root) / PENDING).write_text(json.dumps({'id': backup_id}), encoding='utf-8')


def pending_restore(root):
    try:
        return json.loads((pathlib.Path(root) / PENDING).read_text(encoding='utf-8'))['id']
    except (OSError, ValueError, KeyError):
        return None


def cancel_restore(root):
    (pathlib.Path(root) / PENDING).unlink(missing_ok=True)


def check_database(path):
    """Only staged, closed databases. Legacy snapshots lack hashes, so check the SQLite image itself too."""
    from .protect import data_protector
    sealed = path.name == 'net.mnc'
    uri = ':memory:' if sealed else path.resolve().as_uri() + '?mode=ro&immutable=1'
    try:
        with closing(sqlite3.connect(uri, uri=True)) as db:
            if sealed:
                data = bytearray(data_protector().open(path.read_bytes()))
                if data[18:20] == b'\x02\x02':
                    data[18:20] = b'\x01\x01'
                db.deserialize(bytes(data))
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
                raise ValueError('记忆库是空的：' + path.name)
            if path.name in ('net.db', 'net.mnc'):
                db.execute('SELECT id FROM originals LIMIT 0')
            if db.execute('PRAGMA quick_check(1)').fetchone() != ('ok',):
                raise ValueError('记忆库校验失败：' + path.name)
    except sqlite3.Error as exc:
        raise ValueError('记忆库损坏或无法读取：' + path.name) from exc


@contextmanager
def session(root):
    """Cover the gap before window.json exists, including an interrupted restore on a second launch."""
    with _local(root, '.memory-session.lock').open('a+b') as lock:
        try:
            if os.name == 'nt':
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
        else:
            yield True  # close releases the lock even after forced termination


def _clear_switch(tx):
    # Leave the commit marker in place until all replaced files are gone, even if cleanup is interrupted.
    old = _local(tx, 'old')
    if old.exists():
        shutil.rmtree(old)
    shutil.rmtree(tx)


def recover(root):
    """Undo interrupted renames in reverse order. A second interruption during undo is harmless."""
    tx = _local(root, SWITCH)
    try:
        parts = {p.name for p in tx.iterdir()}
    except FileNotFoundError:
        return False
    if parts - {'new', 'old', 'undo.tmp', 'undo.json', 'finished'}:
        raise RuntimeError('恢复目录里有未识别的文件，已暂停打开。')
    journal = _local(tx, 'undo.json')
    undone = 'undo.json' in parts
    if undone:
        plan = _read(journal)
        saved = _local(root, plan['saved'])
        if saved != tx / 'old' and not (saved.parent == root and saved.name.startswith('before-import-')):
            raise ValueError('恢复目录不正确。')
        stage = _local(tx, 'new')
        for name, existed, incoming in reversed(plan['moves']):
            live, old, new = _local(root, name), _local(saved, name), _local(stage, name)
            if existed and not old.exists():
                if not live.exists() or (incoming and not new.exists()):
                    raise RuntimeError('缺少恢复前的文件，已暂停打开。')
                continue
            if incoming and not new.exists():
                live.rename(new)
            if existed:
                old.rename(live)
        journal.rename(tx / 'finished')
    # A crash while staging has not touched live data. Never discard an unaccounted-for original.
    if not undone and 'finished' not in parts and 'old' in parts and any(_local(tx, 'old').iterdir()):
        raise RuntimeError('恢复记录不完整，请保留原文件。')
    _clear_switch(tx)
    return undone


@contextmanager
def staged(root, names, *, keep=False, before_switch=None):
    """Single writer. Stage first, then move whole import roots or selected memory files on the same volume."""
    tx = _local(root, SWITCH)
    tx.mkdir()  # never reuse a previous unresolved switch
    new = tx / 'new'
    saved = root / time.strftime('before-import-%Y%m%d-%H%M%S') if keep else tx / 'old'
    if keep and saved.exists():
        saved = saved.with_name(f'{saved.name}-{time.time_ns()}')
    try:
        new.mkdir()
        yield new, saved
        if before_switch:
            before_switch()
        saved.mkdir()
        moves = []
        for name in sorted(names):
            live = _local(root, name)
            incoming = (new / name).exists()
            existed = live.exists()
            if existed and not keep and not live.is_file():
                raise ValueError('恢复目标不是普通文件，已停止。')
            if existed or incoming:
                live.parent.mkdir(parents=True, exist_ok=True)
                moves.append((name, existed, incoming))
        journal = tx / 'undo.json'
        _write(journal, {'saved': saved.relative_to(root).as_posix(), 'moves': moves})
        for name, existed, incoming in moves:
            if existed:
                (saved / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).rename(saved / name)
            if incoming:
                (new / name).rename(root / name)
        journal.rename(tx / 'finished')  # commit point; never roll back a completed import
    except BaseException:
        recover(root)
        raise
    else:
        try:
            _clear_switch(tx)
        except OSError:
            pass  # committed; retry cleanup on the next start


def restore(root, backup_id):
    """Stage and validate before rotating any backups. Never roll back original segments or existing work."""
    root = pathlib.Path(root)
    index = _source(root, backup_id)
    manifest = _read(index, legacy=True)
    entries = _spaces(root)
    known = {s['folder'] for s in entries}
    check_spaces(manifest['spaces'], known)
    _, files = _payload(index.parent, manifest['spaces'], required=True)
    expected = manifest.get('files')
    if 'version' in manifest and (manifest['version'] != 2 or not isinstance(expected, dict) or set(files) != set(expected)):
        raise ValueError('备份文件清单不完整。')
    selected = {}
    moves = set()
    for name, src in files.items():
        dest = _local(root, name)
        if src.name in ('work.db', work_archive.FILENAME) and (dest.parent / 'work.db').exists():
            continue
        selected[name] = src
        moves.add(name)
        if src.suffix == '.db' or src.name == 'net.mnc':
            db = dest.with_suffix('.db').relative_to(root).as_posix()
            moves.add(db)
            moves.update(db + suffix for suffix in SIDE)
    _, current = _payload(root, entries)
    check_space(root, [*_estimate(current), *(f.stat().st_size for f in selected.values())])
    with staged(root, moves) as (stage, _):
        checked = dict(files)
        for name, src in selected.items():
            dst = stage / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            checked[name] = dst
        if expected is not None and digests(checked) != expected:
            raise ValueError('备份文件校验失败，未替换记忆。')
        for name in selected:
            if checked[name].suffix in ('.db', '.mnc'):
                check_database(checked[name])
        if 'spaces.json' in selected or 'spaces.mns' in selected:
            from .spaces import Spaces
            check_spaces(Spaces(stage).stored(), known)
            moves.add('spaces.json')  # Spaces also converts an old sealed-only index here
        make(root, 'restore', note='恢复到 ' + manifest['at'][5:16] + ' 之前', protect=backup_id)
    return manifest


def on_start(root, version):
    """Before Leswi opens any net: a restore the user asked for, then a backup if this version opens for the first
    time. Refuse to open an unresolved switch. -> what was done, for the chat: {'restored': manifest?, 'upgrade': id?}"""
    root = pathlib.Path(root)
    done = {'interrupted': recover(root)}
    wanted = pending_restore(root)
    if wanted:
        cancel_restore(root)  # once, whatever happens: a broken backup must not block every start
        done['restored'] = restore(root, wanted)
    seen = root / 'backups' / 'last-version.txt'
    try:
        last = seen.read_text(encoding='utf-8').strip()
    except OSError:
        last = ''
    if last != version and any((root / s['folder'] / n).exists() for s in _spaces(root) for n in ('net.db', 'net.mnc')):
        done['upgrade'] = make(root, 'upgrade', note=(f'从 {last} 升级到 {version}' if last else f'打开 {version}'))
    seen.parent.mkdir(parents=True, exist_ok=True)
    seen.write_text(version, encoding='utf-8')
    done['plain'] = unseal_all(root)
    return done


def unseal_all(root):
    """Every space opened once and closed (net.py converts the box and writes what was sealed plain), so a space the
    user never opens does not stay locked to this Windows account either. -> the spaces that could not be opened."""
    from .net import MemoryNet
    root = pathlib.Path(root)
    failed = []
    for space in _spaces(root):
        folder = root / space['folder']
        if not any((folder / n).exists() for n in ('net.db', 'net.mnc')):
            continue  # created, never used
        try:
            net = MemoryNet(folder)
            needed = net._meta('unsealed') != '1'
            net.close()
            if needed:
                failed.append(space['name'])
        except Exception:
            failed.append(space['name'])
    return failed
