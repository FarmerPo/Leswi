"""Read private chats straight from the desktop QQ (QQ NT, 9.9 and later) that is logged in on this computer.

Read-only towards QQ, like chat_direct is towards WeChat: its files are only opened for reading, its process only
for reading memory, and the plain copies live in a private temporary folder removed before this returns.
QQ NT keeps SQLCipher databases behind a 1024-byte header of its own, with SHA1 page checks and a 16-character
passphrase held in memory; this follows the public notes on that layout (QQNT-Export, qq-win-db-key). No code was
copied from them.
"""
import contextlib
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import struct
import sys
import time

from . import chat_direct
from .chat_direct import DirectError

HEADER = 1024  # QQ's own header before the first SQLite page
PAGE = 4096
RESERVE = 48   # 16-byte IV + 20-byte HMAC-SHA1, padded
TEMP_PREFIX = 'leswi-qqdb-'
SEARCH_SECONDS = 90
PASSPHRASE = re.compile(rb'(?<![\x21-\x7e])([\x21-\x7e]{16})\x00')

NO_DATA = '没找到电脑版 QQ 的聊天文件。请确认这台电脑装的是新版电脑 QQ（9.9 以后），并且登录过。'
NOT_RUNNING = 'QQ 没有打开。请先打开电脑版 QQ 并登录，再点一次。'
NO_ACCESS = '打不开 QQ 的进程，读不到聊天记录。可以关掉 Leswi，右键「以管理员身份运行」后再试。'
NO_KEY = ('QQ 开着，但这一版 QQ 的聊天记录读不出来，可能是 QQ 更新了，或者登录的不是这台电脑上存过记录的号。'
          '告诉我们，等修好再用。')
NO_MATCH = 'QQ 里没找到和「{who}」的私聊。可以换成备注、昵称或 QQ 号再试。'
NO_CHATS = 'QQ 里没找到私聊记录。'
BROKEN = '读 QQ 聊天记录时出错了，可以再点一次；还不行就告诉我们。'
DAMAGED = ('QQ 的聊天文件有一处对不上，可能 QQ 正在写入，也可能文件坏了。为了不漏读、读错，这次没有导入；'
           '可以过一会儿再点一次，还不行就告诉我们。')

# Message element kinds inside column 40800; what is left out (quotes, grey system tips) has no entry.
PLACEHOLDER = {2: '[图片]', 3: '[文件]', 4: '[语音]', 5: '[视频]', 6: '[表情]', 11: '[表情]', 16: '[聊天记录]',
               21: '[通话]'}


# ---- pages ------------------------------------------------------------------------------------------------------

def _keys(passphrase, salt):
    key = hashlib.pbkdf2_hmac('sha512', passphrase, salt, 4000, 32)
    return key, hashlib.pbkdf2_hmac('sha512', key, bytes(b ^ 0x3A for b in salt), 2, 32)


def _page_ok(mac_key, page, number):
    start = 16 if number == 1 else 0
    mac = hmac.new(mac_key, page[start:PAGE - RESERVE + 16], hashlib.sha1)
    mac.update(struct.pack('<I', number))
    return hmac.compare_digest(mac.digest(), page[PAGE - RESERVE + 16:PAGE - RESERVE + 36])


def key_fits(passphrase, first_page):
    return len(first_page) == PAGE and _page_ok(_keys(passphrase, first_page[:16])[1], first_page, 1)


def first_page(path):
    with contextlib.suppress(OSError):
        with open(path, 'rb') as handle:
            handle.seek(HEADER)
            return handle.read(PAGE)
    return b''


def decrypt(source, target, passphrase):
    """Write a plain copy of one QQ database, with its committed log pages applied. Reads `source` only."""
    shm, wal = chat_direct._read_log(source)
    with open(source, 'rb') as handle:
        data = handle.read()[HEADER:]
    chat_direct._log_kept_still(source, shm, DAMAGED)
    if not key_fits(passphrase, data[:PAGE]):
        raise DirectError(NO_KEY)
    key, mac_key = _keys(passphrase, data[:16])
    frames, pages = chat_direct._wal_frames(wal, DAMAGED, shm)
    aes = chat_direct._Aes(key)
    try:
        with open(target, 'wb') as out:
            for number in range(1, (pages or -(-len(data) // PAGE)) + 1):  # a part page at the end counts
                page = frames.get(number) or data[(number - 1) * PAGE:number * PAGE]
                # Every page is checked, not only the first: a torn or damaged page would be misread or skipped.
                if len(page) < PAGE or not _page_ok(mac_key, page, number):
                    raise DirectError(DAMAGED)
                start = 16 if number == 1 else 0
                body = aes.decrypt(page[start:PAGE - RESERVE], page[PAGE - RESERVE:PAGE - RESERVE + 16])
                out.write((chat_direct.SQLITE_HEADER if number == 1 else b'') + body + page[PAGE - RESERVE:])
    finally:
        aes.close()


# ---- where QQ keeps its files, and the key --------------------------------------------------------------------

def _documents():
    folders = []
    if sys.platform == 'win32':
        with contextlib.suppress(OSError, ImportError):
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders') as reg:
                folders.append(Path(os.path.expandvars(winreg.QueryValueEx(reg, 'Personal')[0])))
    folders.append(Path(os.path.expanduser('~')) / 'Documents')
    return list(dict.fromkeys(folders))


def accounts(documents=None):
    """nt_db folders of the QQ accounts on this computer, most recently used first."""
    found = []
    for folder in (documents if documents is not None else _documents()):
        with contextlib.suppress(OSError):
            for account in (Path(folder) / 'Tencent Files').iterdir():
                storage = account / 'nt_qq' / 'nt_db'
                if (storage / 'nt_msg.db').is_file() and storage not in found:
                    found.append(storage)

    def used(storage):
        with contextlib.suppress(OSError):
            return max(path.stat().st_mtime for path in storage.glob('nt_msg.db*'))
        return 0

    return sorted(found, key=used, reverse=True)


def _likely(text):
    return re.search(rb'[A-Za-z]', text) and re.search(rb'[0-9]', text) and len(set(text)) >= 8


def _process_candidates(k32, pid, deadline):
    """16-character strings alive in one QQ process; None if it cannot be opened."""
    handle = k32.OpenProcess(0x0010 | 0x0400, False, pid)  # VM_READ | QUERY_INFORMATION
    if not handle:
        return None

    def strings():
        try:
            for base, size in chat_direct._regions(k32, handle):
                for off in range(0, size, 4 << 20):
                    if time.monotonic() > deadline:
                        return
                    data = chat_direct._peek(k32, handle, base + off, min((4 << 20) + 32, size - off))
                    for match in PASSPHRASE.finditer(data):
                        if time.monotonic() > deadline:
                            return  # also checked per string: trying each one costs a key derivation
                        if _likely(match.group(1)):
                            yield match.group(1)
        finally:
            k32.CloseHandle(handle)

    return strings()


def _running_candidates():
    if sys.platform != 'win32':
        raise DirectError(NO_DATA)
    k32 = chat_direct._kernel()
    pids = chat_direct._processes(k32, 'qq.exe')
    if not pids:
        raise DirectError(NOT_RUNNING)
    deadline = time.monotonic() + SEARCH_SECONDS
    return (_process_candidates(k32, pid, deadline) for pid in pids)


def find_key(storages, *, candidates=None):
    """(nt_db folder, passphrase) of the account the running QQ has open. Raises DirectError in the user's words."""
    pages = {storage: page for storage in storages if len(page := first_page(storage / 'nt_msg.db')) == PAGE}
    if not pages:
        raise DirectError(NO_DATA)
    seen, opened = set(), False
    for strings in (_running_candidates() if candidates is None else candidates):
        if strings is None:
            continue
        opened = True
        for text in strings:
            if text in seen:
                continue
            seen.add(text)
            for storage, page in pages.items():
                if key_fits(text, page):
                    return storage, text
    raise DirectError(NO_KEY if opened else NO_ACCESS)


# ---- reading the plain copies -----------------------------------------------------------------------------------

def _varint(data, at):
    value = shift = 0
    while True:
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return value, at


def _fields(data):
    """(field number, value) pairs of one protobuf message; lengths and numbers only, no schema."""
    at = 0
    while at < len(data):
        tag, at = _varint(data, at)
        kind = tag & 7
        if kind == 0:
            value, at = _varint(data, at)
        elif kind == 2:
            size, at = _varint(data, at)
            value, at = data[at:at + size], at + size
        elif kind in (1, 5):
            size = 8 if kind == 1 else 4
            value, at = data[at:at + size], at + size
        else:
            raise ValueError(kind)
        yield tag >> 3, value


def _utf8(value):
    return value.decode('utf-8', 'replace').strip() if isinstance(value, bytes) else ''


def _element(item):
    """What one message element says; '' for what the import leaves out."""
    kind = item.get(45002)
    if kind == 1:
        return _utf8(item.get(45101))
    if kind == 2 and item.get(45003) == 1:
        return '[表情]'  # a picture sent as a sticker
    if kind == 3 and (name := _utf8(item.get(45402))):
        return f'[文件] {name}'
    if kind == 6 and (name := _utf8(item.get(47602)).lstrip('/').strip('[]')):
        return f'[{name}]'
    if kind == 10:
        with contextlib.suppress(ValueError, TypeError, AttributeError):
            prompt = str(json.loads(_utf8(item.get(47901))).get('prompt') or '').strip()
            if prompt:
                return prompt if prompt.startswith('[') else f'[分享] {prompt}'
        return '[分享]'
    if kind == 21 and (said := _utf8(item.get(48153))):
        return f'[通话] {said}'
    return PLACEHOLDER.get(kind, '')


def message_text(blob):
    """The text of one message from its element list (column 40800)."""
    if not isinstance(blob, bytes):
        return ''
    out, placeholder = '', False
    try:
        for number, value in _fields(blob):
            if number != 40800 or not isinstance(value, bytes):
                continue
            item = {}
            for field, inner in _fields(value):
                item.setdefault(field, inner)
            if not (part := _element(item)):
                continue
            boxed = part.startswith('[') and item.get(45002) != 1
            if out and (boxed or placeholder):
                out += ' '
            out, placeholder = out + part, boxed
    except (ValueError, IndexError):
        pass  # keep what was read before the damage
    return out.strip()


def _columns(db, table):
    return {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}


def _people(folder, peers):
    """{peer uid: {'name', 'remark', 'nick', 'alias'}}: alias is the QQ number."""
    found = {uid: {'remark': '', 'nick': '', 'alias': str(uin) if uin else ''} for uid, uin in peers.items()}

    def fill(rows):
        for uid, remark, nick, uin in rows:
            if person := found.get(uid):
                for field, value in (('remark', remark), ('nick', nick)):
                    if not person[field] and isinstance(value, str):
                        person[field] = value.strip()
                if not person['alias'] and isinstance(uin, int) and uin > 0:
                    person['alias'] = str(uin)

    with contextlib.suppress(sqlite3.Error):
        if (profile := folder / 'profile_info.db').is_file():
            with contextlib.closing(sqlite3.connect(profile)) as db:
                if {'1000', '1002', '20002', '20009'} <= _columns(db, 'profile_info_v6'):
                    fill(db.execute('SELECT "1000", "20009", "20002", "1002" FROM profile_info_v6'))
    with contextlib.suppress(sqlite3.Error):
        with contextlib.closing(sqlite3.connect(folder / 'nt_msg.db')) as db:
            if {'40021', '40095', '40093', '40027'} <= _columns(db, 'recent_contact_v3_table'):
                fill(db.execute('SELECT "40021", "40095", "40093", "40027" FROM recent_contact_v3_table'))
    for uid, person in found.items():
        person['name'] = person['remark'] or person['nick'] or person['alias'] or uid
    return found


def _group_names(folder):
    path = folder / 'group_info.db'
    if path.is_file():
        with contextlib.suppress(sqlite3.Error), contextlib.closing(sqlite3.connect(path)) as db:
            columns = _columns(db, 'group_detail_info_ver1')
            if not {'60001', '60007'} <= columns:
                return {}
            remark_column = '"60026"' if '60026' in columns else 'NULL'
            names = {}
            for peer, name, remark in db.execute(
                    f'SELECT "60001", "60007", {remark_column} FROM group_detail_info_ver1'):
                for value in (remark, name):
                    title = value.strip() if isinstance(value, str) else ''
                    if title and not re.fullmatch(r'u_[A-Za-z0-9_-]{22}', title):
                        names[str(peer)] = title
                        break
            return names
    return {}


def _catalog(folder):
    with contextlib.closing(sqlite3.connect(folder / 'nt_msg.db')) as db:
        private = db.execute('SELECT "40021", MAX("40050"), COUNT(*), MAX("40027") FROM c2c_msg_table '
                             'WHERE "40021" != \'\' AND "40020" != \'\' AND length("40800") > 0 '
                             'GROUP BY "40021"').fetchall()
        groups = db.execute('SELECT "40021", MAX("40050"), COUNT(*) FROM group_msg_table '
                            'WHERE "40021" != \'\' AND "40020" != \'\' AND "40013" != 3 AND length("40800") > 0 '
                            'GROUP BY "40021"').fetchall() if _group_table(db) else []
    people = _people(folder, {peer: uin for peer, _, _, uin in private})
    found = {peer: (people[peer]['name'], stamp or 0, count) for peer, stamp, count, _ in private}
    names = _group_names(folder) if groups else {}
    found.update({f'group:{peer}': (names.get(str(peer), f'群聊 {peer}'), stamp or 0, count)
                  for peer, stamp, count in groups})
    return chat_direct.catalog_rows(found, people, _is_group)


def _is_group(peer):
    return peer.startswith('group:')


def _group_table(db):
    columns = _columns(db, 'group_msg_table')
    if columns and not {'40001', '40003', '40013', '40020', '40021', '40033', '40050', '40090', '40093', '40800'} <= columns:
        raise DirectError('这一版 QQ 的群聊格式暂时读不了。可以先用导出的聊天文件导入。')
    return bool(columns)


def _private_rows(db, selected):
    query = 'SELECT "40021", "40020", "40050", "40003", "40001", "40027", "40800" FROM c2c_msg_table'
    if selected is None:
        return db.execute(query)
    peers = [peer for peer in selected if not _is_group(peer)]
    if not peers:
        return ()
    return db.execute(query + ' WHERE "40021" IN (' + ','.join('?' for _ in peers) + ')', peers)


def read(folder, selected=None, *, media=False):
    """Return metadata and decoded rows for the selected chats, or all private chats for the older entry."""
    rows, peers = {}, {}
    with contextlib.closing(sqlite3.connect(folder / 'nt_msg.db')) as db:
        for peer, sender, stamp, seq, ident, uin, blob in _private_rows(db, selected):
            if not peer or not sender:
                continue  # no sender: a grey system tip
            text = message_text(blob)
            if not text and selected is None:
                continue
            items = rows.setdefault(peer, [])
            if text:
                row = (stamp or 0, sender != peer, text)
                if media and ident is not None:
                    row += ((str(peer), 'nt_msg.db', 'c2c_msg_table', str(ident)),)
                items.append((seq or 0, ident or 0, row))
            if isinstance(uin, int) and uin > 0:
                peers[peer] = uin
            else:
                peers.setdefault(peer, 0)
        groups = [peer.removeprefix('group:') for peer in selected or () if _is_group(peer)]
        if groups and _group_table(db):
            slots = ','.join('?' for _ in groups)
            for peer, sender, stamp, seq, ident, direction, card, nick, uin, blob in db.execute(
                    'SELECT "40021", "40020", "40050", "40003", "40001", "40013", "40090", "40093", "40033", "40800" '
                    f'FROM group_msg_table WHERE "40021" IN ({slots})', groups):
                if not sender or direction == 3:
                    continue
                items = rows.setdefault(f'group:{peer}', [])
                if text := message_text(blob):
                    mine = direction in (1, 2)
                    speaker = '用户' if mine else (card or '').strip() or (nick or '').strip() or str(uin or sender)
                    row = (stamp or 0, mine, text, speaker)
                    if media and ident is not None:
                        row += ((f'group:{peer}', 'nt_msg.db', 'group_msg_table', str(ident)),)
                    items.append((seq or 0, ident or 0, row))
    names = _group_names(folder) if groups else {}
    people = _people(folder, peers)
    chats = {}
    for peer, items in rows.items():
        items.sort(key=lambda item: (item[2][0], item[0], item[1]))
        rows[peer] = [row for _, _, row in items]
        if _is_group(peer):
            number = peer.removeprefix('group:')
            name = names.get(number, f'群聊 {number}')
        else:
            name = people[peer]['name']
        chats[peer] = (name, rows[peer][-1][0] if items else 0, len(items))
    return chats, people, rows


def export(who='', *, storage=None, passphrase=None, catalog=False, selected=None, scope=None, media=None):
    """[(file name, jsonl bytes)] of the private chats asked for, ready for the import preview.

    Decrypts into a private temporary folder and removes it before returning, also on failure.
    """
    with chat_direct._LOCK:
        if passphrase is None:
            tried = [storage] if storage is not None else accounts()
            if not tried:
                raise DirectError(NO_DATA)
            storage, passphrase = find_key(tried)
        current_scope = chat_direct.catalog_scope(storage)
        if scope is not None and scope != current_scope:
            raise DirectError('当前打开的 QQ 资料已变更，请重新读取会话列表。')
        try:
            with chat_direct.plain_folder(TEMP_PREFIX) as folder:
                decrypt(storage / 'nt_msg.db', folder / 'nt_msg.db', passphrase)
                profile = storage / 'profile_info.db'
                # Names only: when this file does not open with the same key, chats still come, named by QQ number.
                if key_fits(passphrase, first_page(profile)):
                    decrypt(profile, folder / 'profile_info.db', passphrase)
                if catalog or any(map(_is_group, selected or ())):
                    group_info = storage / 'group_info.db'
                    if key_fits(passphrase, first_page(group_info)):
                        plain_info = folder / group_info.name
                        try:
                            decrypt(group_info, plain_info, passphrase)
                        except (DirectError, OSError):
                            plain_info.unlink(missing_ok=True)
                if catalog:
                    return current_scope, _catalog(folder)
                found, people, rows = read(folder, selected, media=media is not None)
                if not found and selected is None:
                    raise DirectError(NO_CHATS)
                result = chat_direct.pack(found, people, who, rows.get, 'qq', NO_MATCH, selected=selected)
                if media:
                    media.read(result if selected is None else result[0], folder, Path(storage).parent, current_scope)
                return result
        except (OSError, sqlite3.Error):
            raise DirectError(BROKEN) from None
