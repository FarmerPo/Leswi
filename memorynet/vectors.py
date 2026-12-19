"""Semantic vectors for nodes: stored as float16 in the net's database, searched in memory with numpy.

Only the caretaker (slow path) writes or searches here.
"""
import threading

from .vendor import np


# These tables supply the text for the derived index. An old database can still use the lexical index while it fills in.
DOCUMENTS = {
    'self_notes': ('id', "title||' '||body"),
    'work_import_lines': ('id', 'text'),
    'work_import_chapters': ('first_id', "title||' '||covered||' '||decided||' '||pending"),
    'external_memory': ('id', "title||' '||body"),
    'life_experiences': ('id', "title||' '||progress||' '||result||' '||feeling"),
}


def has_documents(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='search_document_vectors'").fetchone() is not None


def document_join(table, alias):
    key, _ = DOCUMENTS[table]
    return f" JOIN search_document_vectors v ON v.kind='{table}' AND v.node={alias}.{key}"


def backfill_documents(store, table, models, batch=12):
    key, words = DOCUMENTS[table]
    with store.lock:
        if getattr(store, '_retired', False):
            return 0
        db = store.db
        if not db.execute('SELECT 1 FROM sqlite_master WHERE name=?', (table,)).fetchone():
            return 0
        db.execute('CREATE TABLE IF NOT EXISTS search_document_vectors(kind TEXT,node INTEGER,vec BLOB NOT NULL,PRIMARY KEY(kind,node))')
        if table == 'self_notes':  # Deleting the newest note can immediately reuse its row ID.
            db.execute("CREATE TRIGGER IF NOT EXISTS self_notes_forget_vector AFTER DELETE ON self_notes BEGIN "
                       "DELETE FROM search_document_vectors WHERE kind='self_notes' AND node=OLD.id; END")
        rows = db.execute(f"SELECT {key},coalesce({words},'') FROM {table} WHERE {key} NOT IN "
                          f'(SELECT node FROM search_document_vectors WHERE kind=?) ORDER BY {key} DESC LIMIT ?',
                          (table, batch)).fetchall()
    if not rows:
        return 0
    vectors = models.embed([word[:800] or ' ' for _, word in rows])
    with store.lock:
        if getattr(store, '_retired', False):
            return 0
        store.db.executemany(f'INSERT OR IGNORE INTO search_document_vectors SELECT ?,{key},? FROM {table} '
                             f"WHERE {key}=? AND coalesce({words},'')=?",
                             [(table, vec.astype(np.float16).tobytes(), node, word) for (node, word), vec in zip(rows, vectors)])
    return len(rows)


def document_hits(rows, vector, limit, *, minimum=0.50, weights=None):
    """Rows have already passed the caller's scope check. Return their IDs in similarity order."""
    if vector is None:
        return []
    usable = [(key, blob) for key, blob in rows if blob and len(blob) == len(vector) * 2]
    if not usable:
        return []
    ids, blobs = zip(*usable)
    matrix = np.frombuffer(b''.join(blobs), dtype=np.float16).reshape(len(ids), len(vector)).astype(np.float32)
    scores = matrix @ vector
    eligible = np.flatnonzero(scores >= minimum)
    rank = scores[eligible]
    if weights is not None:
        rank *= [weights[ids[i]] for i in eligible]
    return [ids[eligible[i]] for i in np.argsort(-rank, kind='stable')[:limit]]


def stored_hits(net, table, vector, limit):
    """Search a net that has no active caretaker without opening an index for writing."""
    with net.lock:
        if not net.db.execute('SELECT 1 FROM sqlite_master WHERE name=?', (table,)).fetchone():
            return []
        return document_hits(net.db.execute(f'SELECT node,vec FROM {table}'), vector, limit)


class VectorIndex:
    """One table of vectors: original_vectors for original messages, chapter_vectors for chapters."""
    def __init__(self, db, lock, table='original_vectors'):
        if table not in ('original_vectors', 'chapter_vectors'):
            raise ValueError(table)
        self.db, self.db_lock, self.table = db, lock, table
        self.lock = threading.Lock()
        with self.db_lock:
            self.db.execute(f'CREATE TABLE IF NOT EXISTS {table}(node INTEGER PRIMARY KEY, vec BLOB NOT NULL)')
            rows = self.db.execute(f'SELECT node, vec FROM {table}').fetchall()
        self.count = len(rows)
        self._ids = np.array([r[0] for r in rows], dtype=np.int64)
        self._matrix = (np.stack([np.frombuffer(r[1], dtype=np.float16).astype(np.float32) for r in rows])
                        if rows else np.zeros((0, 0), dtype=np.float32))
        self.pos = {int(n): i for i, n in enumerate(self._ids)}

    # Storage grows by doubling, so adding one node does not copy the whole matrix.
    @property
    def ids(self):
        return self._ids[:self.count]

    @property
    def matrix(self):
        return self._matrix[:self.count]

    def has(self, node):
        return int(node) in self.pos

    def put(self, node, vec):
        vec = np.asarray(vec, dtype=np.float32)
        with self.db_lock:
            self.db.execute(f'INSERT INTO {self.table} VALUES(?,?) ON CONFLICT(node) DO UPDATE SET vec=excluded.vec',
                            (int(node), vec.astype(np.float16).tobytes()))
        with self.lock:
            if int(node) in self.pos:
                self._matrix[self.pos[int(node)]] = vec
                return
            if self.count == len(self._ids):
                grow = max(64, self.count)
                matrix = np.zeros((self.count + grow, len(vec)), dtype=np.float32)
                matrix[:self.count] = self._matrix[:self.count] if self.count else matrix[:0]
                self._matrix = matrix
                self._ids = np.concatenate([self._ids[:self.count], np.zeros(grow, dtype=np.int64)])
            self._matrix[self.count] = vec
            self._ids[self.count] = int(node)
            self.pos[int(node)] = self.count
            self.count += 1

    def search(self, vec, k=10, exclude=(), *, minimum=None):
        """Highest cosine similarity first (vectors are normalized)."""
        with self.lock:
            if not self.count or self.matrix.shape[1] != len(vec):
                return []
            scores = self.matrix @ np.asarray(vec, dtype=np.float32)
            take = min(len(scores), k + len(exclude))
            top = np.argpartition(-scores, take - 1)[:take]
            ranked = top[np.argsort(-scores[top])]
            skip = {int(e) for e in exclude}
            return [(int(self.ids[i]), float(scores[i])) for i in ranked
                    if int(self.ids[i]) not in skip and (minimum is None or scores[i] >= minimum)][:k]
