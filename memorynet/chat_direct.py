"""Read private chats straight from the desktop WeChat 4.x that is logged in on this computer.

Read-only towards WeChat: its files are only opened for reading, its process only for reading memory.
Decrypted databases live in a private temporary folder that is removed before this returns.
Nothing here touches the network. The key search follows the public description of WCDB's cipher
config (wcdb-key-tool, dsh-skill-wechat-dump); no code was copied from them.
"""
import contextlib
from collections import deque
import ctypes
import hashlib
import hmac
from itertools import chain
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import struct
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ElementTree

from . import attachments

PAGE = 4096
RESERVE = 80  # 16-byte IV + 64-byte HMAC-SHA512 at the end of every page
SQLITE_HEADER = b'SQLite format 3\x00'
TAG = b'com.Tencent.WCDB.Config.Cipher'
XOR = bytes.fromhex('d2c7442458020000004889442450488b450048844c2448488944254048584c24')
HEX_KEY = re.compile(rb"[xX]'([0-9a-fA-F]{64,192})'")
USER_TOP = 1 << 47
TEMP_PREFIX = 'leswi-wechat-'
FILE_LIMIT = attachments.MAX_FILE_BYTES - 64 * 1024  # one export file, under what the import reader accepts
TOTAL_LIMIT = 20 * 1024 * 1024                      # one batch, the same as choosing files by hand
PREVIEW_LIMIT = 30
SKIP_USERS = {'filehelper', 'weixin', 'fmessage', 'medianote', 'floatbottle', 'newsapp', 'notifymessage',
              'qmessage', 'qqmail', 'tmessage', 'brandsessionholder', 'brandservicesessionholder', 'notification_messages',
              'opencustomerservicemsg', 'qqsafe', 'mphelper', 'exmail_tool', 'lbsapp', 'shakeapp', 'voip', 'voipapp'}
PLACEHOLDER = {3: '[图片]', 34: '[语音]', 43: '[视频]', 47: '[表情]', 42: '[名片]', 48: '[位置]', 50: '[通话]'}
_LOCK = threading.Lock()


class DirectError(ValueError):
    """A reason the user can act on, in their words."""


NO_DATA = '没找到电脑版微信的聊天文件。请确认这台电脑装的是电脑版微信 4.x，并且登录过。'
NOT_RUNNING = '微信没有打开。请先打开电脑版微信并登录，再点一次。'
NO_ACCESS = '打不开微信的进程，读不到聊天记录。可以关掉 Leswi，右键「以管理员身份运行」后再试。'
NO_KEY = ('微信开着，但这一版微信的聊天记录读不出来，可能是微信更新了。告诉我们，等修好再用；'
          '着急的话可以先用导出工具导出，再拖进来。')
NO_MATCH = '微信里没找到和「{who}」的私聊。可以换成备注、昵称或微信号再试。'
NO_CHATS = '微信里没找到私聊记录。'
BROKEN = '读微信聊天记录时出错了，可以再点一次；还不行就告诉我们。'
DAMAGED = ('微信的聊天文件有一处对不上，可能微信正在写入，也可能文件坏了。为了不漏读、读错，这次没有导入；'
           '可以过一会儿再点一次，还不行就告诉我们。')


# ---- Windows: processes, memory, AES ----------------------------------------------------------------------------

def _kernel():
    import ctypes.wintypes as wt
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.OpenProcess.restype = wt.HANDLE
    k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                      ctypes.POINTER(ctypes.c_size_t)]
    k32.ReadProcessMemory.restype = wt.BOOL
    k32.CloseHandle.argtypes = [wt.HANDLE]
    k32.VirtualQueryEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
    k32.VirtualQueryEx.restype = ctypes.c_size_t
    k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.c_void_p]
    k32.K32GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD]
    return k32


class _Region(ctypes.Structure):
    _fields_ = [('base', ctypes.c_void_p), ('alloc_base', ctypes.c_void_p), ('alloc_protect', ctypes.c_uint32),
                ('size', ctypes.c_size_t), ('state', ctypes.c_uint32), ('protect', ctypes.c_uint32),
                ('type', ctypes.c_uint32)]


class _Entry(ctypes.Structure):
    _fields_ = [('size', ctypes.c_uint32), ('usage', ctypes.c_uint32), ('pid', ctypes.c_uint32),
                ('heap', ctypes.c_size_t), ('module', ctypes.c_uint32), ('threads', ctypes.c_uint32),
                ('parent', ctypes.c_uint32), ('priority', ctypes.c_long), ('flags', ctypes.c_uint32),
                ('exe', ctypes.c_wchar * 260)]


class _Counters(ctypes.Structure):
    _fields_ = [('cb', ctypes.c_uint32), ('faults', ctypes.c_uint32)] + [
        (name, ctypes.c_size_t) for name in ('peak_ws', 'ws', 'qpp', 'qp', 'qnpp', 'qnp', 'pagefile', 'peak_pagefile')]


def _processes(k32, name='weixin.exe'):
    """WeChat's processes, the one using the most memory first: that one holds the database keys."""
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        return []
    found = []
    try:
        entry = _Entry(size=ctypes.sizeof(_Entry))
        more = k32.Process32FirstW(snap, ctypes.byref(entry))
        while more:
            if entry.exe.lower() == name:
                found.append(entry.pid)
            more = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)

    def used(pid):
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return 0
        try:
            counters = _Counters(cb=ctypes.sizeof(_Counters))
            return counters.ws if k32.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb) else 0
        finally:
            k32.CloseHandle(handle)

    return sorted(found, key=used, reverse=True)


def _peek(k32, handle, addr, n):
    if not (0x10000 <= addr < USER_TOP) or not 0 < n <= 64 << 20:
        return b''
    buf = ctypes.create_string_buffer(n)
    got = ctypes.c_size_t()
    if k32.ReadProcessMemory(handle, ctypes.c_void_p(addr), buf, n, ctypes.byref(got)):
        return buf.raw[:got.value]
    return b''


def _regions(k32, handle):
    readable = {0x02, 0x04, 0x08, 0x20, 0x40, 0x80}
    out, addr, region = [], 0, _Region()
    while addr < USER_TOP and k32.VirtualQueryEx(handle, ctypes.c_void_p(addr), ctypes.byref(region),
                                                 ctypes.sizeof(region)):
        base = region.base or 0
        if region.state == 0x1000 and region.protect in readable and 0 < region.size < 500 << 20:
            out.append((base, region.size))
        if base + region.size <= addr:
            break
        addr = base + region.size
    return out


def _scan(k32, handle, regions, needles, step=4 << 20):
    hits = {needle: set() for needle in needles}
    pad = max(map(len, needles))
    for base, size in regions:
        for off in range(0, size, step):
            data = _peek(k32, handle, base + off, min(step + pad, size - off))
            for needle in needles:
                i = data.find(needle)
                while i >= 0:
                    hits[needle].add(base + off + i)
                    i = data.find(needle, i + 1)
    return hits


def _blob_keys(blob):
    plain = bytes(b ^ XOR[i % len(XOR)] for i, b in enumerate(blob))
    for match in HEX_KEY.finditer(plain):
        run = match.group(1)
        for start in range(0, len(run) - 63, 32):
            key = bytes.fromhex(run[start:start + 64].decode())
            if len(set(key)) >= 15:
                yield key


def _process_keys(k32, pid):
    """Candidate 32-byte keys from the WCDB cipher configs alive in one process; None if it cannot be opened."""
    handle = k32.OpenProcess(0x0010 | 0x0400, False, pid)  # VM_READ | QUERY_INFORMATION
    if not handle:
        return None
    try:
        regions = _regions(k32, handle)
        tags = _scan(k32, handle, regions, [TAG])[TAG]
        if not tags:
            return []
        refs = _scan(k32, handle, regions, [struct.pack('<QQ', addr, len(TAG)) for addr in sorted(tags)])
        keys = []
        for ref in sorted(addr for hits in refs.values() for addr in hits):
            node = _peek(k32, handle, ref - 0x10, 0x40)
            if len(node) < 0x30:
                continue
            config = struct.unpack_from('<Q', node, 0x28)[0]
            desc = _peek(k32, handle, config + 0x88, 0x18)
            if len(desc) < 0x18:
                continue
            ptr, n = struct.unpack_from('<QQ', desc, 8)
            if 0 < n <= 1024 and len(blob := _peek(k32, handle, ptr, n)) == n:
                keys.extend(key for key in _blob_keys(blob) if key not in keys)
        return keys
    finally:
        k32.CloseHandle(handle)


class _Aes:
    """AES-256-CBC without padding through Windows CNG, so nothing new is installed."""

    def __init__(self, key):
        bcrypt = self._dll = ctypes.WinDLL('bcrypt')
        self._alg, self._key = ctypes.c_void_p(), ctypes.c_void_p()
        self._check(bcrypt.BCryptOpenAlgorithmProvider(ctypes.byref(self._alg), ctypes.c_wchar_p('AES'), None, 0))
        mode = ctypes.create_unicode_buffer('ChainingModeCBC')
        self._check(bcrypt.BCryptSetProperty(self._alg, ctypes.c_wchar_p('ChainingMode'), mode,
                                             ctypes.sizeof(mode), 0))
        secret = ctypes.create_string_buffer(key, len(key))
        self._check(bcrypt.BCryptGenerateSymmetricKey(self._alg, ctypes.byref(self._key), None, 0,
                                                      secret, len(key), 0))

    @staticmethod
    def _check(status):
        if status:
            raise OSError(f'CNG {status & 0xFFFFFFFF:#x}')

    def decrypt(self, data, iv):
        source = ctypes.create_string_buffer(data, len(data))
        target = ctypes.create_string_buffer(len(data))
        vector = ctypes.create_string_buffer(iv, 16)
        done = ctypes.c_ulong()
        self._check(self._dll.BCryptDecrypt(self._key, source, len(data), None, vector, 16, target, len(data),
                                            ctypes.byref(done), 0))
        return target.raw[:done.value]

    def close(self):
        if self._key:
            self._dll.BCryptDestroyKey(self._key)
        if self._alg:
            self._dll.BCryptCloseAlgorithmProvider(self._alg, 0)
        self._key = self._alg = None


# ---- SQLCipher 4 pages and the write-ahead log ------------------------------------------------------------------

def _mac_key(key, salt):
    return hashlib.pbkdf2_hmac('sha512', key, bytes(b ^ 0x3A for b in salt), 2, 32)


def _page_ok(mac_key, page, number):
    start = 16 if number == 1 else 0
    mac = hmac.new(mac_key, page[start:PAGE - 64], hashlib.sha512)
    mac.update(struct.pack('<I', number))
    return hmac.compare_digest(mac.digest(), page[PAGE - 64:])


def key_fits(key, first_page):
    return len(first_page) == PAGE and _page_ok(_mac_key(key, first_page[:16]), first_page, 1)


def _plain_page(aes, page, number):
    start = 16 if number == 1 else 0
    body = aes.decrypt(page[start:PAGE - RESERVE], page[PAGE - RESERVE:PAGE - 64])
    return (SQLITE_HEADER if number == 1 else b'') + body + page[PAGE - RESERVE:]


def _log_sums(data, s0, s1, order):
    words = struct.unpack(f'{order}{len(data) // 4}I', data)
    for i in range(0, len(words), 2):
        s0 = (s0 + words[i] + s1) & 0xFFFFFFFF
        s1 = (s1 + words[i + 1] + s0) & 0xFFFFFFFF
    return s0, s1


def _wal_index(shm, damaged):
    """How far the log is committed, as the running app's shared index (the -shm file) records it.

    Returns (frames, salt, checksum of the last frame, frames already copied into the main file, frames a checkpoint
    has started copying), or None when there is no index yet. Its two header copies disagreeing, a bad checksum, or
    an index that kept changing while it was read (`shm` None), means it is being rewritten right now, which raises
    `damaged` (try again later).
    """
    if shm is None:
        raise DirectError(damaged)
    if len(shm) < 136 or not shm[12]:
        return None
    version, _, _, _, _, _, frames, _, f1, f2, salt, c1, c2 = struct.unpack_from('=3I2BH4I8s2I', shm)
    if shm[:48] != shm[48:96] or version != 3007000 or _log_sums(shm[:40], 0, 0, '=') != (c1, c2):
        raise DirectError(damaged)
    return frames, salt, (f1, f2), struct.unpack_from('=I', shm, 96)[0], struct.unpack_from('=I', shm, 128)[0]


def _wal_frames(wal, damaged=DAMAGED, shm=b''):
    """Pages from the committed part of a write-ahead log, newest last.

    Exactly the frames the app's shared index counts as committed are read, as SQLite itself does: each must be whole
    and pass its checksum, or `damaged` is raised, since it may hold messages already written. Frames after them (a
    write in progress, or what a rolled-back write left behind) are not read. A log that cannot be read, a log without
    an index, or an index whose uncopied frames have no log, also raise `damaged`: which frames count is not known.
    """
    index = _wal_index(shm, damaged)
    if wal is None or (wal and index is None):
        raise DirectError(damaged)
    if not index or not index[0]:
        return {}, 0  # no log, or nothing committed in this round of it yet
    if not wal:
        if index[3] != index[0]:
            # committed messages not (or not known to be) all copied into the main file, and no log holding them
            raise DirectError(damaged)
        return {}, 0
    if len(wal) < 32:
        raise DirectError(damaged)
    magic, _, size, _, salt1, salt2 = struct.unpack_from('>6I', wal, 0)
    if magic not in (0x377F0682, 0x377F0683) or size != PAGE:
        raise DirectError(damaged)
    order = '>' if magic & 1 else '<'
    sums = _log_sums(wal[:24], 0, 0, order)
    if sums != struct.unpack_from('>2I', wal, 24) or index[1] != wal[16:24]:
        raise DirectError(damaged)  # a different salt: the log was restarted after the index was read
    committed, pending, pages, count = {}, {}, 0, 0
    off = 32
    while count < index[0]:
        if len(wal) - off < 24 + PAGE:
            raise DirectError(damaged)
        number, truncate, f1, f2, c1, c2 = struct.unpack_from('>6I', wal, off)
        sums = _log_sums(wal[off + 24:off + 24 + PAGE], *_log_sums(wal[off:off + 8], *sums, order), order)
        if (f1, f2) != (salt1, salt2) or not number or sums != (c1, c2):
            raise DirectError(damaged)
        pending[number] = off + 24
        if truncate:
            committed.update(pending)
            pending, pages = {}, truncate
        off += 24 + PAGE
        count += 1
    if pending or sums != index[2]:
        raise DirectError(damaged)
    return {number: wal[at:at + PAGE] for number, at in committed.items()}, pages


def _read_file(path, size=-1):
    """A file's bytes; b'' when it is not there, None when it is there but cannot be read."""
    try:
        with open(path, 'rb') as handle:
            return handle.read(size)
    except FileNotFoundError:
        return b''
    except OSError:
        return None


def _read_index(source):
    """The index header and its checkpoint record. Bytes 120-127 are skipped: SQLite locks them, and on Windows a
    locked byte cannot be read while a write or a checkpoint is on. Unbuffered, or a read would take in whole blocks.

    Being two reads, both must come from the same state of the index: the header is read again after the checkpoint
    record, and must be unchanged (a restarted log always changes it). If it keeps changing, None (try again later)."""
    try:
        with open(str(source) + '-shm', 'rb', buffering=0) as handle:
            for _ in range(3):
                handle.seek(0)
                head = handle.read(120)
                handle.seek(128)
                tail = handle.read(8)
                handle.seek(0)
                if handle.read(96) == head[:96]:
                    return head + bytes(8) + tail
            return None
    except OSError:
        return b''


def _read_log(source):
    """The -shm index, then the -wal log, in that order: a commit landing in between only adds frames past the index."""
    return _read_index(source), _read_file(str(source) + '-wal')


def _log_kept_still(source, shm, damaged):
    """Called once the main file has been read too. If meanwhile a checkpoint began copying frames newer than the
    index read first into the main file, or the log was restarted, the copy could mix two versions SQLite never had
    together: `damaged` is raised (try again later). Copying frames the index already counted changes nothing."""
    after = _wal_index(_read_index(source), damaged)
    before = _wal_index(shm, damaged) or (after and (0, after[1]))
    if after is None:
        if before:
            raise DirectError(damaged)  # the index went away: the app closed, copying its log in first
        return
    if after[1] != before[1] or after[4] > before[0]:
        raise DirectError(damaged)


def decrypt(source, target, key):
    """Write a plain copy of one WeChat database, with its committed log pages applied. Reads `source` only."""
    shm, wal = _read_log(source)
    with open(source, 'rb') as handle:
        data = handle.read()
    _log_kept_still(source, shm, DAMAGED)
    if not key_fits(key, data[:PAGE]):
        raise DirectError(NO_KEY)
    frames, pages = _wal_frames(wal, DAMAGED, shm)
    count = pages or -(-len(data) // PAGE)  # a part page at the end counts, so it is caught below
    mac_key = _mac_key(key, data[:16])
    aes = _Aes(key)
    try:
        with open(target, 'wb') as out:
            for number in range(1, count + 1):
                page = frames.get(number) or data[(number - 1) * PAGE:number * PAGE]
                # Every page is checked, not only the first: a torn or damaged page would be misread or skipped.
                if len(page) < PAGE or not _page_ok(mac_key, page, number):
                    raise DirectError(DAMAGED)
                out.write(_plain_page(aes, page, number))
    finally:
        aes.close()


# ---- Where WeChat keeps its files -------------------------------------------------------------------------------

def accounts(appdata=None):
    """db_storage folders of the accounts on this computer, most recently used first."""
    config = Path(appdata or os.environ.get('APPDATA', '')) / 'Tencent' / 'xwechat' / 'config'
    roots = []
    with contextlib.suppress(OSError):
        for ini in sorted(config.glob('*.ini')):
            with contextlib.suppress(OSError, UnicodeDecodeError):
                text = ini.read_text(encoding='utf-8').strip().strip('﻿')
                if text and (root := Path(text) / 'xwechat_files') not in roots:
                    roots.append(root)
    found = []
    for root in roots:
        with contextlib.suppress(OSError):
            for folder in root.iterdir():
                storage = folder / 'db_storage'
                if (storage / 'contact' / 'contact.db').is_file() and (storage / 'message').is_dir():
                    found.append(storage)

    def used(storage):
        with contextlib.suppress(OSError):
            return max(path.stat().st_mtime for path in (storage / 'message').glob('message_*.db*'))
        return 0

    return sorted(found, key=used, reverse=True)


def _wanted(storage):
    """The databases a private-chat export needs: contacts and the message shards."""
    message = storage / 'message'
    shards = sorted((path for path in message.glob('message_*.db') if re.fullmatch(r'message_\d+\.db', path.name)),
                    key=lambda path: int(path.stem.split('_')[1]))
    return [storage / 'contact' / 'contact.db', *shards]


def _first_page(path):
    with contextlib.suppress(OSError):
        with open(path, 'rb') as handle:
            return handle.read(PAGE)
    return b''


def _running_keys():
    """Candidate keys per WeChat process, biggest process first; None for a process that cannot be opened."""
    if sys.platform != 'win32':
        raise DirectError(NO_DATA)
    k32 = _kernel()
    pids = _processes(k32)
    if not pids:
        raise DirectError(NOT_RUNNING)
    return (_process_keys(k32, pid) for pid in pids)


def find_keys(storage, *, candidates=None, optional=()):
    """{database path: key} for every database the export needs. Raises DirectError in the user's words.

    Every message shard must open: a history with a silent gap is worse than a clear "cannot read".
    """
    pages = {path: _first_page(path) for path in _wanted(storage)}
    if not pages or any(len(page) != PAGE for page in pages.values()):
        raise DirectError(NO_DATA)
    required = set(pages)
    for path in optional:
        if len(page := _first_page(path)) == PAGE:
            pages[path] = page
    result, opened = {}, False
    for keys in (_running_keys() if candidates is None else candidates):
        if keys is None:
            continue
        opened = True
        for key in keys:
            for path, page in pages.items():
                if path not in result and key_fits(key, page):
                    result[path] = key
        if len(result) == len(pages):
            return result
    if required <= result.keys():
        return result
    raise DirectError(NO_KEY if opened else NO_ACCESS)


# ---- Reading the plain copies -----------------------------------------------------------------------------------

def _text(content, compressed):
    if isinstance(content, bytes):
        if compressed or content[:4] == b'\x28\xb5\x2f\xfd':
            from compression import zstd
            try:
                content = zstd.decompress(content)
            except zstd.ZstdError:
                return ''
        content = content.decode('utf-8', 'replace')
    return content if isinstance(content, str) else ''


def _app_title(content):
    with contextlib.suppress(ElementTree.ParseError, ValueError):
        title = ElementTree.fromstring(content[content.find('<'):]).findtext('.//appmsg/title')
        if title and title.strip():
            return title.strip()
    return ''


def _message(kind, content):
    """What one message says, as text; '' for what the import should leave out."""
    base = kind & 0xFFFFFFFF
    if base == 1:
        return content.strip()
    if base == 49:
        title = _app_title(content)
        return f'[分享] {title}' if title else '[分享]'
    return PLACEHOLDER.get(base, '')


def _contacts(folder):
    with contextlib.closing(sqlite3.connect(folder / 'contact.db')) as db:
        rows = db.execute('SELECT username, remark, nick_name, alias FROM contact').fetchall()
    return {user: {'name': (remark or nick or alias or user).strip() or user, 'alias': alias or '',
                   'remark': remark or '', 'nick': nick or ''} for user, remark, nick, alias in rows if user}


def _private(user):
    return (bool(user) and '@' not in user and not user.startswith('gh_') and user not in SKIP_USERS)


def _shards(folder):
    for path in sorted(folder.glob('message_*.db')):
        if not re.fullmatch(r'message_\d+\.db', path.name):
            continue
        db = sqlite3.connect(path)
        try:
            names = dict(db.execute('SELECT rowid, user_name FROM Name2Id'))
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            yield db, names, tables
        finally:
            db.close()


def _table(user):
    return 'Msg_' + hashlib.md5(user.encode('utf-8')).hexdigest()


def _unnamed_group_titles(folder, rooms):
    names = {room: [] for room in rooms}
    with contextlib.closing(sqlite3.connect(folder / 'contact.db')) as db, contextlib.suppress(sqlite3.Error):
        for room, remark, nick in db.execute(
                'SELECT room.username, member.remark, member.nick_name FROM chat_room AS room '
                'JOIN chatroom_member AS entry ON entry.room_id = room.id '
                'JOIN contact AS member ON member.id = entry.member_id ORDER BY room.id, entry.member_id'):
            if room in names and len(names[room]) < 4:
                if name := (remark or '').strip() or (nick or '').strip():
                    names[room].append(name)
    return {room: ('、'.join(members[:3]) + ('等' if len(members) > 3 else '')) or '未命名群聊'
            for room, members in names.items()}


def chats(folder, people, *, groups=False):
    """{username: (display name, last message time, message count)} in the plain copies."""
    found = {}
    for db, names, tables in _shards(folder):
        for user in set(names.values()):
            if (_private(user) or groups and user and user.endswith('@chatroom')) and (table := _table(user)) in tables:
                last, count = db.execute(f'SELECT MAX(create_time), COUNT(*) FROM "{table}"').fetchone()
                _, before, total = found.get(user, ('', 0, 0))
                name = people.get(user, {}).get('name', user)
                found[user] = (name, max(before, last or 0), total + count)
    found = {user: item for user, item in found.items() if item[2]}
    unnamed = [user for user, (title, _, _) in found.items()
               if user.endswith('@chatroom') and title in (user, user.removesuffix('@chatroom'))]
    if unnamed:
        for user, title in _unnamed_group_titles(folder, unnamed).items():
            _, last, count = found[user]
            found[user] = (title, last, count)
    return found


def pick(found, people, who):
    """The chats matching `who`, most recent first."""
    who = who.strip().casefold()
    order = sorted(found, key=lambda user: found[user][1], reverse=True)
    if who:
        exact = [user for user in order if who in {user.casefold(), *(people.get(user, {}).get(field, '').casefold()
                                                                       for field in ('remark', 'nick', 'alias'))}]
        order = exact or [user for user in order if who in user.casefold() or any(
            who in people.get(user, {}).get(field, '').casefold() for field in ('remark', 'nick', 'alias'))]
    return order


def catalog_rows(found, people, is_group):
    rows = []
    for user in pick(found, people, ''):
        title, last, count = found[user]
        person = people.get(user, {})
        match = ' '.join(person.get(field, '') for field in ('remark', 'nick', 'alias')).strip()
        rows.append({'id': user, 'title': title, 'last': last, 'count': count, 'group': is_group(user), 'match': match})
    return rows


def messages(folder, user, people, owner_folder='', *, media=False):
    """One chat, oldest first. Group rows carry a display name in addition to the private row fields."""
    table, rows = _table(user), []
    group = user.endswith('@chatroom')
    for db, names, tables in _shards(folder):
        if table not in tables:
            continue
        owner = owner_folder
        if group and owner not in names.values():
            owner = re.sub(r'_[0-9a-zA-Z]{4}$', '', owner_folder)
        columns = {col[1] for col in db.execute(f'PRAGMA table_info("{table}")')} if media else ()
        local = 'local_id' if 'local_id' in columns else 'NULL'
        shard = Path(db.execute('PRAGMA database_list').fetchone()[2]).name if media else ''
        for kind, sender, stamp, seq, content, compressed, ident in db.execute(
                f'SELECT local_type, real_sender_id, create_time, sort_seq, message_content, WCDB_CT_message_content, '
                f'{local} FROM "{table}"'):
            account = names.get(sender)
            content = _text(content, compressed == 4)
            if group:
                prefix, sep, rest = content.partition(':\n')
                if sep and prefix and (prefix == account or account in (None, user) and prefix in people):
                    account, content = prefix, rest
                mine = bool(owner and account == owner)
                speaker = '用户' if mine else people.get(account, {}).get('name', account or '未知发言人')
                if account == user:
                    speaker = '未知发言人'
            else:
                mine = account != user
            if text := _message(kind or 0, content):
                row = (stamp or 0, mine, text, speaker) if group else (stamp or 0, mine, text)
                if ident is not None:
                    row += ((user, shard, table, str(ident)),)
                rows.append((seq or 0, row))
    rows.sort(key=lambda item: (item[1][0], item[0]))
    return [row for _, row in rows]


def _line(chat, name, row, kind='wechat'):
    stamp, mine, text, *speaker = row
    item = {'c': chat, 'n': name, 'me': mine, 't': stamp, 'x': text}
    if speaker and isinstance(speaker[-1], tuple):
        item['id'] = '/'.join(speaker.pop())
    if speaker:
        item['s'] = speaker[0]
    if kind != 'wechat':
        item['src'] = kind  # the same line shape, labelled with the app it came from
    return json.dumps(item, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'


def _month(stamp):
    return time.strftime('%Y-%m', time.localtime(stamp)) if stamp else '?'


def _file_parts(user, name, rows, kind):
    part, size = [], 0
    for row in rows:
        length = len(_line(user, name, row, kind)) + 64  # room for the part's longer name
        if part and size + length > FILE_LIMIT:
            yield part
            part, size = [], 0
        part.append(row)
        size += length
    if part:
        yield part


def files_for(user, name, rows, number, kind='wechat'):
    """Cut long chats by time, with each part named by its months."""
    parts = _file_parts(user, name, rows, kind)
    first, second = next(parts, None), next(parts, None)
    if first is None:
        return
    for index, part in enumerate(chain((first,), (second,) if second is not None else (), parts), 1):
        chat, title = user, name
        if second is not None:
            chat = f'{user}#{index}'
            title = f'{name}（{"—".join(dict.fromkeys(_month(part[at][0]) for at in (0, -1)))}）'
        yield f'{kind}-{number}-{index}.jsonl', b''.join(_line(chat, title, row, kind) for row in part)


@contextlib.contextmanager
def plain_folder(prefix=TEMP_PREFIX):
    """A private folder for the plain copies; older ones left by a crash are removed first."""
    base = Path(tempfile.gettempdir())
    for old in base.glob(prefix + '*'):
        shutil.rmtree(old, ignore_errors=True)
    folder = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def catalog_scope(storage):
    return hashlib.sha256(os.fsencode(storage)).hexdigest() if storage is not None else ''


def export(who='', *, storage=None, keys=None, catalog=False, selected=None, scope=None, media=None):
    """[(file name, jsonl bytes)] of the private chats asked for, ready for the import preview.

    Decrypts into a private temporary folder and removes it before returning, also on failure.
    """
    media = None if catalog else media
    with _LOCK:
        if keys is None:
            storage, keys = _open_account(storage, media=media)
        current_scope = catalog_scope(storage)
        if scope is not None and scope != current_scope:
            raise DirectError('当前打开的微信资料已变更，请重新读取会话列表。')
        try:
            with plain_folder() as folder:
                for path, key in keys.items():
                    if media and media.is_wechat_resource(path):
                        media.snapshot_wechat(folder, storage, path, key)
                    else:
                        decrypt(path, folder / path.name, key)
                result = _pick_files(folder, who, catalog=catalog, selected=selected,
                                     owner_folder=Path(storage).parent.name if storage is not None else '',
                                     media=media is not None)
                if media and storage is not None:
                    media.read(result if selected is None else result[0], folder, Path(storage).parent, current_scope)
                return (current_scope, result) if catalog else result
        except (OSError, sqlite3.Error):
            raise DirectError(BROKEN) from None


def _open_account(storage, *, media=None):
    """The account whose databases the running WeChat can open: the one logged in now."""
    tried = [storage] if storage is not None else accounts()
    if not tried:
        raise DirectError(NO_DATA)
    failure = None
    for folder in tried:
        try:
            return folder, find_keys(folder, optional=media.wechat_databases(folder) if media else ())
        except DirectError as exc:
            if str(exc) in (NOT_RUNNING, NO_ACCESS):
                raise
            failure = exc
    raise failure


def _pick_files(folder, who, *, catalog=False, selected=None, owner_folder='', media=False):
    people = _contacts(folder)
    found = chats(folder, people, groups=catalog or selected is not None)
    if catalog:
        return catalog_rows(found, people, lambda user: user.endswith('@chatroom'))
    if not found and selected is None:
        raise DirectError(NO_CHATS)
    return pack(found, people, who, lambda user: messages(folder, user, people, owner_folder, media=media), selected=selected)


def pack(found, people, who, rows_of, kind='wechat', no_match=NO_MATCH, *, selected=None):
    """Keep the newest parts that fit and report every affected selection."""
    picked = pick(found, people, who)[:PREVIEW_LIMIT] if selected is None else selected.keys()
    if not picked:
        raise DirectError(no_match.format(who=who.strip()[:40]))
    files, total, warnings = [], 0, []
    for number, user in enumerate(picked, 1):
        if user not in found:
            warnings.append({'file': selected[user], 'reason': '会话已找不到，请重新读取列表。'})
            continue
        title = found[user][0]
        if total >= TOTAL_LIMIT or len(files) >= PREVIEW_LIMIT:
            warnings.append({'file': title, 'reason': '本批已达到 20 MB 或 30 段上限，这个会话未进入预览。请分批选择。'})
            continue
        parts, size, omitted = deque(), 0, 0
        for filename, data in files_for(user, title, rows_of(user), number, kind):
            if len(data) > min(FILE_LIMIT, TOTAL_LIMIT - total):
                omitted += 1
                continue
            parts.append((filename, data))
            size += len(data)
            while total + size > TOTAL_LIMIT or len(files) + len(parts) > PREVIEW_LIMIT:
                size -= len(parts.popleft()[1])
                omitted += 1
        if omitted or not parts:
            reason = (f'有 {omitted} 段未进入本次预览（每批最多 20 MB、30 段，单段也有大小上限）。可以分批选择会话。'
                      if omitted else '这段会话没有可导入的文字记录。')
            warnings.append({'file': title, 'reason': reason})
        files.extend(parts)
        total += size
    return files if selected is None else (files, warnings)
