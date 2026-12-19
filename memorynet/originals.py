"""Cold layer: every original message, append-only, in small segments.

Only the index (id -> segment, slot, hash) lives in the database; the text stays on disk in segments, so years of
conversation never have to be read at once. Recently used segments are cached.

Plain since 2026-10-29 (user decision, protect.py): seg-N.mnp. The sealed seg-N.mns of earlier versions are read
when there is no plain one, and left as they were (an older version the user goes back to still reads them).
"""
import collections
import hashlib
import json
import os
import pathlib
import threading

SEGMENT_SIZE = 256


def digest(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


class OriginalStore:
    def __init__(self, folder, protector, cache_segments=8):
        self.folder = pathlib.Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.protector = protector
        self.cache = collections.OrderedDict()
        self.cache_segments = cache_segments
        self.open_segment = None  # (number, list of records) still accepting appends
        self.dirty = False
        self.lock = threading.RLock()

    def path(self, number):
        """Where a segment is written: plain."""
        return self.folder / f'seg-{number:06d}.mnp'

    def sealed_path(self, number):
        return self.folder / f'seg-{number:06d}.mns'

    def exists(self, number):
        return self.path(number).exists() or self.sealed_path(number).exists()

    def numbers(self):
        """Every segment there is, plain or sealed."""
        return sorted({int(p.stem.split('-')[1]) for pattern in ('seg-*.mnp', 'seg-*.mns') for p in self.folder.glob(pattern)})

    def raw(self, number):
        """A segment's records as JSON bytes, from the plain file, else the sealed one."""
        plain = self.path(number)
        return plain.read_bytes() if plain.exists() else self.protector.open(self.sealed_path(number).read_bytes())

    def _load(self, number):
        if self.open_segment and self.open_segment[0] == number:
            return self.open_segment[1]
        if number in self.cache:
            self.cache.move_to_end(number)
            return self.cache[number]
        records = json.loads(self.raw(number))
        self.cache[number] = records
        if len(self.cache) > self.cache_segments:
            self.cache.popitem(last=False)
        return records

    def append(self, next_id, record):
        """Place a record; returns (segment, slot). The caller stores the index row."""
        with self.lock:
            number = (next_id - 1) // SEGMENT_SIZE
            if not self.open_segment or self.open_segment[0] != number:
                self.flush()
                self.open_segment = (number, self._load(number) if self.exists(number) else [])
                self.cache.pop(number, None)
            self.open_segment[1].append(record)
            self.dirty = True
            return number, len(self.open_segment[1]) - 1

    def read(self, segment, slot):
        with self.lock:
            return self._load(segment)[slot]

    def flush(self):
        """Write the open segment. Sealed segments are never rewritten."""
        with self.lock:
            if not (self.open_segment and self.dirty):
                return
            number, records = self.open_segment
            target = self.path(number)
            temp = target.with_suffix('.tmp')
            temp.write_bytes(json.dumps(records, ensure_ascii=False).encode('utf-8'))  # plain (protect.py)
            os.replace(temp, target)
            self.dirty = False
