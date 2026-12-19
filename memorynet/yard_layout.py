"""User furniture transforms, stored apart from the shared yard source.

An empty items list means use every object's initial transform from the yard.
POST replaces the overrides; it never accepts geometry, filenames or user text.
Optional rooms and fixtures store room colours/ownership and interactive states.
Payload: {"items": [{"id": "chair-1", "position": [x, y, z], "rotation": 90}]}.
Positions use yard units; rotation is degrees about Y. GET/POST /api/yard/layout;
POST /api/yard/layout/reset with {} clears overrides, including after a restart.
"""
import base64
import json
import math
import os
import pathlib
import re
import sqlite3
import tempfile
import threading
import time
import uuid
from contextlib import closing, contextmanager

MAX_BYTES = 64 * 1024
MAX_ITEMS = 256
FILENAME = 'yard-layout.json'
_LOCK = threading.Lock()
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', re.ASCII)
_COLOR = re.compile(r'#[0-9a-fA-F]{6}', re.ASCII)
OWNERS = ('claude', 'gpt', 'codex', 'deepseek')
PHOTO_MAX_BYTES = 40 * 1024 * 1024
_PHOTO_ID = re.compile(r'[0-9a-f]{32}', re.ASCII)


def _validate_states(body):
    rooms = body.get('rooms', [])
    if not isinstance(rooms, list) or len(rooms) > 4:
        raise ValueError('房间配置最多四间。')
    seen = set()
    for room in rooms:
        if (not isinstance(room, dict) or set(room) != {'id', 'owner', 'wallColor', 'accentColor'}
                or room['id'] not in ('room-1', 'room-2', 'room-3', 'room-4')
                or room['id'] in seen or room['owner'] not in OWNERS
                or any(not isinstance(room[k], str) or not _COLOR.fullmatch(room[k])
                       for k in ('wallColor', 'accentColor'))):
            raise ValueError('房间编号、归属或墙色不正确。')
        seen.add(room['id'])
    fixtures = body.get('fixtures', [])
    if not isinstance(fixtures, list) or len(fixtures) > MAX_ITEMS:
        raise ValueError('互动状态最多保存 256 件。')
    seen = set()
    for row in fixtures:
        if (not isinstance(row, dict) or not isinstance(row.get('id'), str)
                or not _ID.fullmatch(row['id']) or row['id'] in seen):
            raise ValueError('互动物件编号不正确或重复。')
        seen.add(row['id'])
        if row.get('kind') in ('door', 'curtain'):
            if set(row) == {'id', 'kind', 'open'} and type(row['open']) is bool:
                continue
        elif row.get('kind') == 'lamp':
            if (set(row) == {'id', 'kind', 'enabled', 'brightness'}
                    and type(row['enabled']) is bool and type(row['brightness']) in (int, float)
                    and 0 <= row['brightness'] <= 1):
                continue
        raise ValueError('门、窗帘或台灯状态不正确。')


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('家具布局含有重复字段。')
        result[key] = value
    return result


def _decode(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError('家具布局太大。')
    try:
        return json.loads(raw.decode('utf-8'), object_pairs_hook=_pairs)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError('家具布局格式不正确。') from exc


def _validate(body):
    if not isinstance(body, dict) or 'items' not in body or set(body) - {'items', 'rooms', 'fixtures'}:
        raise ValueError('布局只接受家具、房间和互动状态。')
    items = body['items']
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ValueError('家具布局最多保存 256 件物品。')
    seen = set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {'id', 'position', 'rotation'}:
            raise ValueError('每件物品只接受编号、位置和朝向。')
        key, pos, rot = item['id'], item['position'], item['rotation']
        if not isinstance(key, str) or not _ID.fullmatch(key) or key in seen:
            raise ValueError('物件编号格式不正确或重复。')
        seen.add(key)
        if not isinstance(pos, list) or len(pos) != 3 or any(
                type(v) not in (int, float) or not -10000 <= v <= 10000 or not math.isfinite(v) for v in pos):
            raise ValueError('位置须为三个有限坐标，范围为 -10000 到 10000。')
        if type(rot) is not int or rot not in (0, 90, 180, 270):
            raise ValueError('朝向须为 0、90、180 或 270 度。')
    _validate_states(body)
    return body


def read(folder):
    with _LOCK:
        try:
            with (folder / FILENAME).open('rb') as stream:
                raw = stream.read(MAX_BYTES + 1)
        except FileNotFoundError:
            return {'items': []}
        return _validate(_decode(raw))


def save(folder, raw):
    body = _validate(_decode(raw))
    data = json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    with _LOCK:
        folder.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=folder,
                                             prefix='yard-layout-', suffix='.tmp', delete=False) as stream:
                temp = stream.name
                stream.write(data)
            os.replace(temp, folder / FILENAME)
        finally:
            if temp and os.path.exists(temp):
                os.unlink(temp)
    return body


def reset(folder, raw):
    if _decode(raw) != {}:
        raise ValueError('复原不接受布局或其他字段。')
    with _LOCK:
        (folder / FILENAME).unlink(missing_ok=True)
    return {'items': []}


@contextmanager
def _photo_db(folder):
    """Plain media and an unencrypted index, separate from furniture and its reset."""
    with _LOCK:
        folder = pathlib.Path(folder) / 'yard-photos'
        folder.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(folder / 'photos.sqlite')) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS photos(id TEXT PRIMARY KEY, created REAL NOT NULL, frame TEXT UNIQUE)')
            yield folder, db


def _photo_record(row, directory):
    key, created, frame = row
    return {'id': key, 'created': created, 'frame': frame,
            'png': f'/api/yard/photos/{key}/png',
            'video': f'/api/yard/photos/{key}/video' if (directory / (key + '.webm')).is_file() else None,
            'image': f'/api/yard/photos/{key}/png', 'taken': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(created))}


def photos(folder):
    """GET /api/yard/photos: saved records and current frame assignments, read again after a restart."""
    with _photo_db(folder) as (directory, db):
        return {'photos': [_photo_record(row, directory) for row in db.execute('SELECT id,created,frame FROM photos ORDER BY created,id')]}


def _photo_body(raw, limit):
    if len(raw) > limit:
        raise ValueError('照片或录像太大。')
    try:
        body = json.loads(raw.decode('utf-8'), object_pairs_hook=_pairs)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError('照片参数格式不正确。') from exc
    if not isinstance(body, dict):
        raise ValueError('照片参数须为 JSON 对象。')
    return body


def _photo_frame(frame):
    if frame is not None and (not isinstance(frame, str) or not _ID.fullmatch(frame)):
        raise ValueError('画框编号不正确。')
    return frame


def _photo_data(value, kind, limit):
    if not isinstance(value, str):
        raise ValueError('照片和录像须为带类型的 Base64 数据。')
    header, comma, encoded = value.partition(',')
    if (not comma or not header.endswith(';base64') or header.split(';', 1)[0] != 'data:' + kind
            or kind == 'image/png' and header != 'data:image/png;base64'):
        raise ValueError('只接受 PNG 照片和 WebM 录像。')
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise ValueError('照片或录像的 Base64 数据不正确。') from exc
    if not data or len(data) > limit:
        raise ValueError('照片或录像为空或太大。')
    if kind == 'image/png':
        if (len(data) < 45 or not data.startswith(b'\x89PNG\r\n\x1a\n') or data[12:16] != b'IHDR'
                or data[-8:] != b'IEND\xaeB`\x82'
                or any(not 0 < int.from_bytes(data[i:i + 4], 'big') <= 8192 for i in (16, 20))):
            raise ValueError('PNG 照片的格式或尺寸不正确。')
    elif not data.startswith(b'\x1a\x45\xdf\xa3'):
        raise ValueError('WebM 录像格式不正确。')
    return data


def save_photo(folder, raw):
    """POST /api/yard/photos: {png (or image): PNG data URL, video?: WebM data URL or null, frame?: slot id}.
    All supplied files must be written before the record or frame changes; a failed write keeps earlier photos intact."""
    body = _photo_body(raw, PHOTO_MAX_BYTES)
    # The parallel page changes used both field names; accept either, storing only one image.
    if ('png' in body) == ('image' in body) or body.keys() - {'png', 'image', 'video', 'frame'}:
        raise ValueError('保存照片须提供 PNG，可另附录像和选择画框。')
    png = _photo_data(body['png'] if 'png' in body else body['image'], 'image/png', 12 * 1024 * 1024)
    video = None if body.get('video') in (None, '') else _photo_data(body['video'], 'video/webm', 16 * 1024 * 1024)
    frame, key, created = _photo_frame(body.get('frame')), uuid.uuid4().hex, time.time()
    with _photo_db(folder) as (directory, db):
        image, movie = directory / (key + '.png'), directory / (key + '.webm')
        try:
            image.write_bytes(png)
            if video is not None:
                movie.write_bytes(video)
            if frame is not None:
                db.execute('UPDATE photos SET frame=NULL WHERE frame=?', (frame,))
            db.execute('INSERT INTO photos VALUES(?,?,?)', (key, created, frame))
            db.commit()
        except BaseException:
            image.unlink(missing_ok=True)
            movie.unlink(missing_ok=True)
            raise
    return _photo_record((key, created, frame), directory)


def hang_photo(folder, raw):
    """POST /api/yard/photos/hang: {id, frame}; null frame takes a photo off the wall, keeping its media."""
    body = _photo_body(raw, MAX_BYTES)
    if set(body) != {'id', 'frame'} or not isinstance(body['id'], str) or not _PHOTO_ID.fullmatch(body['id']):
        raise ValueError('请指定已保存的照片编号和画框。')
    frame = _photo_frame(body['frame'])
    with _photo_db(folder) as (directory, db):
        row = db.execute('SELECT id,created,frame FROM photos WHERE id=?', (body['id'],)).fetchone()
        if row is None:
            raise ValueError('没有这张照片。')
        if frame is not None:
            db.execute('UPDATE photos SET frame=NULL WHERE frame=?', (frame,))
        db.execute('UPDATE photos SET frame=? WHERE id=?', (frame, body['id']))
        return dict(_photo_record((row[0], row[1], frame), directory),
                    photos=[_photo_record(p, directory) for p in db.execute('SELECT id,created,frame FROM photos ORDER BY created,id')])


def photo_media(folder, key, media):
    """Only generated ids and fixed media suffixes reach the filesystem; URLs still require the yard token."""
    if not isinstance(key, str) or not _PHOTO_ID.fullmatch(key) or media not in ('png', 'video'):
        raise ValueError('照片地址不正确。')
    with _photo_db(folder) as (directory, db):
        if not db.execute('SELECT 1 FROM photos WHERE id=?', (key,)).fetchone():
            raise ValueError('没有这张照片。')
        suffix, kind = ('.png', 'image/png') if media == 'png' else ('.webm', 'video/webm')
        if media == 'video' and not (directory / (key + suffix)).is_file():
            raise ValueError('这张照片没有录像。')
        return (directory / (key + suffix)).read_bytes(), kind
