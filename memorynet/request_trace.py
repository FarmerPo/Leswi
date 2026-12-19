"""Content-free request fingerprints; never retain prompts, schemas, images or credentials."""
import datetime
import hashlib
import json
import threading
import uuid


def fingerprint(value):
    # Preserve array and object order: an ordering change in the actual wire prefix must be visible.
    raw = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return {'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw)}


def parts(payload):
    inputs = payload.get('input', payload.get('messages', []))
    instructions = payload.get('instructions')
    if instructions is None:
        instructions = [item for item in inputs if item.get('role') in ('system', 'developer')]
    return {'tools': fingerprint(payload.get('tools', [])), 'instructions': fingerprint(instructions),
            'inputs': [dict(index=i, **fingerprint(item)) for i, item in enumerate(inputs)]}


def store(db, member, kind, turn, execution, record):
    """A separate metadata table keeps failed attempts too, without inventing a usage receipt."""
    db.execute('CREATE TABLE IF NOT EXISTS usage_request_hashes ('
               'id TEXT PRIMARY KEY, created TEXT NOT NULL, member TEXT NOT NULL, kind TEXT NOT NULL, '
               'turn INTEGER, execution TEXT, protocol TEXT NOT NULL, sequence INTEGER NOT NULL, '
               'hashes TEXT NOT NULL, usage_id INTEGER)')
    key = uuid.uuid4().hex
    db.execute('INSERT INTO usage_request_hashes '
               '(id, created, member, kind, turn, execution, protocol, sequence, hashes) VALUES (?,?,?,?,?,?,?,?,?)',
               (key, datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='microseconds'),
                member, kind, turn, execution, record['protocol'], record['sequence'],
                json.dumps(record['hashes'], ensure_ascii=False, separators=(',', ':'))))
    return key


class Trace:
    def __init__(self, protocol, usage=None, journal=None):
        self.protocol, self.usage, self.journal = protocol, usage, journal
        self.sequence, self.lock = 0, threading.Lock()

    def start(self, payload):
        """Record a prepared request. Only a real receipt links it to a charged request later."""
        if self.usage is None and self.journal is None:
            return self.usage
        with self.lock:
            self.sequence += 1
            record = {'protocol': self.protocol, 'sequence': self.sequence, 'hashes': parts(payload)}
        linked = self.usage
        try:
            factory = getattr(self.usage, 'for_request', None)
            if callable(factory):
                linked = factory(record)
        except Exception:
            pass  # Diagnostics never interrupt an answer or suppress its normal receipt.
        if self.journal is not None:
            try:
                self.journal.append('请求指纹', record)
            except Exception:
                pass
        return linked
