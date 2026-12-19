"""Paths, serialization and cleanup shared by the resumable import stages."""
import base64
import json
import logging
import os
import time
import uuid
import zlib

from . import chat_import, web_import_files


GUIDE_READ_ERRORS = (OSError, ValueError, RuntimeError, TypeError, zlib.error)


def _guide_file(spaces, kind):
    if kind == 'card':
        return spaces.root / 'welcome-card.mns'
    shared = spaces.root / 'welcome-import.mns'
    if kind == 'work':
        separate = spaces.root / 'welcome-work.mns'
        if separate.is_file():
            return separate
        # The old work and life imports shared a file. Keep both while a life import is on hold.
        try:
            record = _read_guide_record(spaces, shared)
        except GUIDE_READ_ERRORS:
            record = {}
        saved_kind = record.get('kind') if isinstance(record, dict) else None
        if saved_kind == 'life':
            return separate
        if record is not None and saved_kind != 'work':
            # Use pending imports to identify an unreadable legacy draft before letting work replace it.
            guide = spaces.state.get('guide') or {}
            drafts = [guide, *(guide.get(key) or {} for key in ('creation', 'kept_life_guide', 'kept_life_creation'))]
            if {draft.get('kind') for draft in drafts if draft.get('pending_import')} != {'work'}:
                return separate
    return shared


def _guide_kinds(spaces):
    return ('card', 'work', 'life') if _guide_file(spaces, 'work') != _guide_file(spaces, 'life') else ('card', 'work')


def _guide_payload_file(spaces, key):
    return spaces.root / f'welcome-input-{uuid.UUID(key).hex}.mns'


def _read_guide_record(spaces, path, *, payload=False):
    try:
        data = spaces.protector.open(path.read_bytes())
    except FileNotFoundError:
        return None

    def decode(value):
        return base64.b64decode(value['$bytes']) if value.keys() == {'$bytes'} else value

    return json.loads(data if payload else zlib.decompress(data), object_hook=decode)


def _guide_bytes(record):
    return json.dumps(record, ensure_ascii=False,
                      default=lambda value: {'$bytes': base64.b64encode(value).decode()}).encode('utf-8')


def _write_guide_payload(spaces, path, stage):
    data = _guide_bytes({key: stage[key] for key in ('files', 'found', 'cards', 'reference', 'wizard_images') if key in stage})
    path.write_bytes(spaces.protector.seal(data))


def _write_guide_record(spaces, kind, record):
    path = _guide_file(spaces, kind)
    temp = path.with_suffix('.tmp')
    try:
        temp.write_bytes(spaces.protector.seal(zlib.compress(_guide_bytes(record))))
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _guide_index(spaces, kind, path=None):
    record = _read_guide_record(spaces, path if path is not None else _guide_file(spaces, kind))
    if record is None:
        return None
    if (not isinstance(record, dict) or not isinstance(record.get('id'), str)
            or record.get('kind') not in (('card',) if kind == 'card' else ('work', 'life'))
            or record.get('state') not in ('ready', 'review', 'waiting', 'failed', 'done', 'handed', 'closed')
            or not isinstance(record.get('cards'), dict)):
        raise ValueError('导入草稿进度无法读取。')
    if 'payload' in record:
        if not isinstance(record['payload'], str):
            raise ValueError('导入草稿资料编号无法读取。')
        _guide_payload_file(spaces, record['payload'])
    return record


def resume_life_guide_drafts(app, spaces, creation):
    """Hand the old welcome drafts to the creation wizard without rewriting their payloads."""
    carry = creation.get('prepared', {}).get('carry')
    with chat_import._manager(app).lock:
        for kind, identifier in (('card', creation.get('pending_card') or carry), ('life', creation.get('pending_import'))):
            if not identifier:
                continue
            try:
                record = _guide_index(spaces, kind)
            except GUIDE_READ_ERRORS:
                continue  # The import window can offer to choose the files again.
            if record and record['id'] == identifier and not record.get('creation'):
                _write_guide_record(spaces, kind, dict(record, creation=True))


def _unlink_guide_file(path):
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logging.getLogger('memorynet.web_import').warning('未能清理导入草稿文件 %s（%s）。', path.name, exc.errno)


def _prune_guide_payloads(spaces, *, temporary=False, retired_sources=()):
    retained, drop_sources = set(), set()
    for kind in _guide_kinds(spaces):
        try:
            record = _guide_index(spaces, kind)
        except GUIDE_READ_ERRORS:
            return  # Another draft may still refer to one of the payloads.
        if record and record.get('payload'):
            retained.add(_guide_payload_file(spaces, record['payload']))
        if record:
            drop_sources.update(record.get('drop_sources', ()))
    for path in spaces.root.glob('welcome-input-*.mns'):
        if path not in retained:
            _unlink_guide_file(path)
    expired = time.time() - chat_import.STAGE_SECONDS
    for path in spaces.root.glob('welcome-drop-*.input'):
        if web_import_files.SOURCE_NAME.fullmatch(path.name) and path.name not in drop_sources:
            try:
                if path.name in retired_sources or path.stat().st_mtime < expired:
                    _unlink_guide_file(path)
            except FileNotFoundError:
                pass
    if temporary:
        for path in spaces.root.glob('welcome-*.tmp'):
            _unlink_guide_file(path)


def clear_guide_drafts(app, spaces, *, creation=False, guide_kind=None):
    manager = chat_import._manager(app)
    with manager.lock:
        scope = 'creation' if creation else 'welcome'
        stages = getattr(manager, 'assistants', {})
        kinds = _guide_kinds(spaces)
        if guide_kind == 'work':
            kinds = ('work',)
        elif guide_kind == 'life' and 'life' in kinds:
            kinds = ('card', 'life')
        for key in [key for key in stages if key[0] == scope and (key[1] in kinds or kinds == ('card', 'work'))]:
            if cancel := stages.pop(key).get('cancel'):
                cancel.set()
        retired = set()
        for kind in kinds:
            path = _guide_file(spaces, kind)
            try:
                record = _guide_index(spaces, kind, path)
            except GUIDE_READ_ERRORS:
                record = None
            if record is None or bool(record.get('creation')) == creation:
                if record:
                    retired.update(record.get('drop_sources', ()))
                _unlink_guide_file(path)
        _prune_guide_payloads(spaces, temporary=True, retired_sources=retired)


def _discard_guide_stage(spaces, stages, kind, carry, scope):
    retired = set()
    sources = ('card', kind) if carry and kind != 'card' else (kind,)
    for item in sources:
        path = _guide_file(spaces, item)
        try:
            record = _guide_index(spaces, item, path)
            if record:
                retired.update(record.get('drop_sources', ()))
        except GUIDE_READ_ERRORS:
            pass
        _unlink_guide_file(path)
    if carry:
        stages.pop((scope, 'card', None), None)
    _prune_guide_payloads(spaces, temporary=True, retired_sources=retired)


def _ready_stage(kind, reply=''):
    return {'id': uuid.uuid4().hex, 'kind': kind, 'until': time.monotonic(), 'state': 'ready',
            'cards': {}, 'found': {}, 'suggested': [], 'warnings': [], 'reply': reply}


def _accept_guide_files(spaces, stage, ready, key, save, temp=None):
    path = _guide_payload_file(spaces, key)
    if temp is None:
        temp = path.with_suffix('.tmp')
        try:
            _write_guide_payload(spaces, temp, ready)
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    else:
        os.replace(temp, path)
    ready.update(payload=key, file_cards=ready['cards'].keys(), saved_state=ready['state'])
    try:
        save(spaces, ready)
    except OSError:
        path.unlink(missing_ok=True)
        raise
    retired = web_import_files.staged_names(spaces, stage.get('files', ()))
    stage.clear()
    stage.update(ready)
    _prune_guide_payloads(spaces, retired_sources=retired)

