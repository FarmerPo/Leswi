"""Disposable yard computation cache, separate from layouts and memory data."""
import hashlib
import json
import os
import pathlib
import re
import tempfile
import threading

FILENAME = 'yard-cache.bin'
# The extended house includes the visible below-ground slope and all three lighting states.
MAX_BYTES = 160 * 1024 * 1024
_LOCK = threading.Lock()
SOURCES = ('dyn.html', 'yard_world.js', 'yard_props.js', 'yard_lighting.js',
           'yard_things.js', 'yard_nav.js', 'yard_cache.js', 'yard_loader.js', 'yard_prop_groups.js',
           'yard_worker.js', 'yard_rooms.js', 'yard_room_things.js', 'yard_placement.js',
           'room_appearance.js', 'yard_room_decor.js',
           'furniture_spec.js', 'furniture_geometry.js', 'furniture_placement.js',
           'furniture_styles.js',
           'three/three.module.js', 'three/three.core.js')


def sources(root):
    """Every file whose content the baked yard depends on, room files included (each owner edits their own)."""
    names = list(SOURCES)
    rooms = pathlib.Path(root) / 'rooms'
    if rooms.is_dir():
        names.extend('rooms/' + path.name for path in sorted(rooms.glob('*.js')))
    # The registry's literal `file` fields are the admitted owner styles. Do not
    # glob furniture_*.js: previews, rehearsals and undelivered styles do not bake
    # into the yard. Keep the core contract/placement modules in SOURCES above.
    registry = (pathlib.Path(root) / 'furniture_styles.js').read_text(encoding='utf-8')
    registered = re.findall(r'''\bfile\s*:\s*['"](furniture_[A-Za-z0-9_-]+\.js)['"]''', registry)
    names.extend(name for name in sorted(set(registered)) if name not in names)
    return names


def identity(root, layout):
    root = pathlib.Path(root)
    digest = hashlib.sha256()
    for name in sources(root):
        digest.update(name.encode('utf-8'))
        digest.update((root / name).read_bytes())
    source = digest.hexdigest()
    digest.update(json.dumps(layout, sort_keys=True, separators=(',', ':')).encode('utf-8'))
    return {'source': source, 'key': digest.hexdigest(), 'layout': layout}


def read(folder, source):
    with _LOCK:
        try:
            with (folder / FILENAME).open('rb') as stream:
                header = stream.read(192)
                if len(header) != 192 or header[:64] != source.encode('ascii'):
                    return None
                body = stream.read(MAX_BYTES + 1)
        except FileNotFoundError:
            return None
    if len(body) > MAX_BYTES or hashlib.sha256(body).hexdigest().encode('ascii') != header[128:]:
        return None
    return body


def save(folder, current, source, key, raw):
    if source != current['source'] or key != current['key']:
        return False
    if len(raw) > MAX_BYTES or not raw.startswith(b'\x1f\x8b'):
        raise ValueError('院子缓存格式不正确。')
    header = (source + key + hashlib.sha256(raw).hexdigest()).encode('ascii')
    with _LOCK:
        folder.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=folder, prefix='yard-cache-', suffix='.tmp', delete=False) as stream:
                temp = stream.name
                stream.write(header)
                stream.write(raw)
            os.replace(temp, folder / FILENAME)
        finally:
            if temp and os.path.exists(temp):
                os.unlink(temp)
    return True
