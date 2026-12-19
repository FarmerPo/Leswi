"""Read-only access to the prototype's per-space archive.

Only the public title/summary is searched. Each archived chapter retains the
original rows and indexes so the normal reader enforces visibility and paging.
"""
from contextlib import closing, contextmanager
import re
import sqlite3
import threading
from types import SimpleNamespace
import zlib

from . import worklog_receipts


FILENAME = 'work-archive.db'
SCHEMA = '''CREATE TABLE records(
    id INTEGER PRIMARY KEY, title TEXT NOT NULL, summary TEXT NOT NULL,
    lookup TEXT NOT NULL, body BLOB NOT NULL);
    CREATE VIRTUAL TABLE record_search USING fts5(lookup, content='records', content_rowid='id', tokenize='trigram');
    CREATE TABLE short_terms(term TEXT NOT NULL, record INTEGER NOT NULL, PRIMARY KEY(term, record)) WITHOUT ROWID;
'''
WORDS = re.compile(r'[^\W_]+')


def _index(path):
    return sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)


def add_to_index(db, chapter, text):
    db.execute('INSERT INTO record_search(rowid,lookup) VALUES(?,?)', (chapter, text))
    short = {word[i:i + n] for word in WORDS.findall(text)
             for n in (1, 2) for i in range(len(word) - n + 1)}
    db.executemany('INSERT INTO short_terms VALUES(?,?)', ((term, chapter) for term in sorted(short)))


def _search_query(query):
    words = tuple(dict.fromkeys(WORDS.findall(query.casefold())[:8]))
    if not words:
        return None
    long = [word for word in words if len(word) >= 3]
    short = [word for word in words if len(word) < 3]
    sets, args = [], []
    if long:
        sets.append('SELECT rowid FROM record_search WHERE record_search MATCH ?')
        args.append(' AND '.join(f'"{word}"' for word in long))
    for word in short:
        sets.append('SELECT record FROM short_terms WHERE term=?')
        args.append(word)
    candidates = ' INTERSECT '.join(sets)
    return (f'SELECT id,title,summary FROM records WHERE id IN ({candidates}) ORDER BY id DESC LIMIT 3', args)


def search(folder, query):
    path = folder / FILENAME
    statement = _search_query(query)
    if statement is None or not path.is_file():
        return []
    with closing(_index(path)) as db:
        rows = db.execute(*statement).fetchall()
    return [f'归档工作记录 工{number} · {title[:120]}\n{summary[:240]}' for number, title, summary in rows]


@contextmanager
def open_record(folder, chapter):
    path = folder / FILENAME
    row = None
    if path.is_file():
        with closing(_index(path)) as index:
            row = index.execute('SELECT body FROM records WHERE id=?', (chapter,)).fetchone()
    if row is None:
        yield None
        return
    with closing(sqlite3.connect(':memory:', uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("ATTACH ':memory:' AS worklog")
        db.deserialize(zlib.decompress(row[0]), name='worklog')
        worklog_receipts.attach_archive(db, path)
        db.execute('PRAGMA query_only=ON')
        yield SimpleNamespace(db=db, lock=threading.RLock())
