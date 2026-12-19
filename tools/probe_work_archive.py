"""Build an offline archive trial from a stable copy of work.db."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import zlib

from memorynet import work_archive, worklog_receipts


ARCHIVE_DAYS = 30


def select_chapters(db, when, protected):
    cutoff = (when - timedelta(days=ARCHIVE_DAYS)).astimezone(timezone.utc)
    by_time, by_epoch = cutoff.isoformat(timespec='milliseconds'), cutoff.timestamp()
    # Preserve the whole related chain of unresolved executions in either direction.
    pending = db.execute('''
        WITH RECURSIVE live(id) AS (
            SELECT id FROM executions WHERE ended IS NULL OR status <> '完成'
            UNION SELECT execution FROM progress_inbox WHERE status IN ('排队中','已安排','重新送出','待确认')
            UNION SELECT p.parent FROM executions p JOIN live ON p.id=live.id WHERE p.parent IS NOT NULL
            UNION SELECT e.id FROM executions e JOIN live ON e.parent=live.id
        )
        SELECT DISTINCT e.chapter FROM executions e JOIN live USING(id) WHERE e.chapter IS NOT NULL
    ''')
    protected = set(protected) | {row[0] for row in pending}
    # With implicit SQLite row IDs, keep the high-water chapter for each table.
    for sql in ('SELECT id FROM work_chapters ORDER BY id DESC LIMIT 1',
                'SELECT chapter FROM work_steps ORDER BY id DESC LIMIT 1',
                'SELECT s.chapter FROM work_fragments f JOIN work_steps s ON s.id=f.step ORDER BY f.id DESC LIMIT 1'):
        protected.update(row[0] for row in db.execute(sql))
    return [row[0] for row in db.execute('''
        SELECT c.id FROM work_chapters c
        JOIN work_steps last ON last.id=(SELECT s.id FROM work_steps s
             WHERE s.chapter=c.id AND s.kind='结束' ORDER BY s.id DESC LIMIT 1)
        WHERE c.created < ? AND last.created < ?
          AND json_extract(last.public, '$.状态')='完成'
          AND NOT EXISTS (SELECT 1 FROM work_steps s WHERE s.chapter=c.id AND s.created>=?)
          AND NOT EXISTS (SELECT 1 FROM work_steps s JOIN work_fragments f ON f.step=s.id
                          WHERE s.chapter=c.id AND f.created>=?)
          AND NOT EXISTS (SELECT 1 FROM executions e WHERE e.chapter=c.id AND e.updated>=?)
        ORDER BY c.id
    ''', (by_time, by_time, by_time, by_time, by_epoch)) if row[0] not in protected]


_ROWS = {
    'work_chapters': 'id=?',
    'work_steps': 'chapter=?',
    'work_fragments': 'step IN (SELECT id FROM work_steps WHERE chapter=?)',
}
_CHAPTER_REFS = 'step IN (SELECT id FROM work_steps WHERE chapter=?)'


def _ddl(source, names):
    marks = ','.join('?' for _ in names)
    return source.execute(f'''SELECT sql FROM sqlite_master WHERE sql IS NOT NULL
        AND tbl_name IN ({marks})
        ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'index' THEN 1 ELSE 2 END''', tuple(names))


def _copy_record(source, chapter, archive, pooled, has_receipts):
    with closing(sqlite3.connect(':memory:')) as record:
        tables = dict(_ROWS, work_tool_refs=_CHAPTER_REFS) if has_receipts else _ROWS
        for (ddl,) in _ddl(source, tables):
            record.execute(ddl)
        for table, where in tables.items():
            cursor = source.execute(f'SELECT * FROM {table} WHERE {where}', (chapter,))
            marks = ','.join('?' for _ in cursor.description)
            record.executemany(f'INSERT INTO {table} VALUES({marks})', cursor)
        if has_receipts:
            for (anchors,) in record.execute('SELECT anchors FROM work_tool_refs'):
                for _, ident in worklog_receipts.ANCHOR.iter_unpack(anchors):
                    if ident in pooled:
                        continue
                    row = source.execute('SELECT digest,token FROM work_tool_text WHERE id=?', (ident,)).fetchone()
                    if row is None:
                        raise ValueError('归档章节缺少工具回执的已存内容。')
                    archive.execute('INSERT INTO receipt_text VALUES(?,?,?)',
                                    (ident, row[0], zlib.compress(row[1].encode('utf-8'))))
                    pooled.add(ident)
        return zlib.compress(record.serialize())


def _metadata(source, chapter):
    def text(kind, key, order):
        row = source.execute(
            f'SELECT public FROM work_steps WHERE chapter=? AND kind=? ORDER BY id {order} LIMIT 1',
            (chapter, kind)).fetchone()
        if row is None:
            return ''
        value = json.loads(row[0])
        return str(value.get(key) or '') if isinstance(value, dict) else ''
    title = text('开始', '请求', 'ASC')
    summary = text('结束', '总结', 'DESC')
    if not title:
        task = source.execute('SELECT task FROM executions WHERE chapter=? ORDER BY started LIMIT 1',
                              (chapter,)).fetchone()
        title = task[0] if task else ''
    return ' '.join(title.split()), ' '.join(summary.split())


def encode_receipts(source, output):
    """Write a separate work.db with exact tool text stored by reference."""
    if output.exists():
        raise ValueError('回执去重需要新的输出文件。')
    uri = source.resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(':memory:', uri=True)) as db:
        # The writer resolves unqualified receipt tables in attachment order.
        db.execute('ATTACH DATABASE ? AS worklog', (output.resolve().as_uri(),))
        db.execute('ATTACH DATABASE ? AS original', (uri,))
        schema = db.execute('SELECT type,tbl_name,sql FROM original.sqlite_master WHERE sql IS NOT NULL '
                            "AND tbl_name NOT IN ('work_tool_refs','work_tool_text')").fetchall()
        has_refs = db.execute("SELECT 1 FROM original.sqlite_master WHERE name='work_tool_refs'").fetchone()
        if has_refs and db.execute('SELECT 1 FROM original.work_tool_refs LIMIT 1').fetchone():
            raise ValueError('这个工作库已经使用回执引用。')
        for obj_type in ('table', 'index'):
            for kind, _, ddl in schema:
                if kind == obj_type:
                    db.execute(re.sub(r'^(CREATE (?:UNIQUE )?(?:TABLE|INDEX) )', r'\1worklog.', ddl, count=1))
        db.executescript(worklog_receipts.TABLES)
        with db:
            for kind, table, _ in schema:
                if kind == 'table' and table != 'work_steps':
                    db.execute(f'INSERT INTO worklog."{table}" SELECT * FROM original."{table}"')
            for ident, chapter, created, kind, public, private, image in db.execute('SELECT * FROM original.work_steps ORDER BY id'):
                def insert(shown, own):
                    db.execute('INSERT INTO worklog.work_steps VALUES(?,?,?,?,?,?,?)',
                               (ident, chapter, created, kind, shown, own, image))
                    return ident

                if image:
                    insert(public, private)
                else:
                    worklog_receipts.insert_step(db, kind, public, private, insert)
            for kind, _, ddl in schema:
                if kind == 'trigger':
                    db.execute('CREATE TRIGGER worklog.' + ddl.split(' ', 2)[2])
            if db.execute('PRAGMA worklog.quick_check').fetchone()[0] != 'ok':
                raise ValueError('回执去重后的完整性检查没有通过。')
        unique = db.execute('SELECT count(*) FROM worklog.work_tool_text').fetchone()[0]
        refs = db.execute('SELECT count(*) FROM worklog.work_tool_refs').fetchone()[0]
    return {'unique_literals': unique, 'encoded_receipt_views': refs, 'bytes': output.stat().st_size}


def build(source, target, when, *, protected):
    target.mkdir(exist_ok=False)
    uri = source.resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as old:
        has_receipts = old.execute("SELECT 1 FROM sqlite_master WHERE name='work_tool_refs'").fetchone() is not None
        moved = select_chapters(old, when, protected)
        previous = source.parent / work_archive.FILENAME
        if not moved:
            with closing(sqlite3.connect(target / 'work.db')) as current:
                old.backup(current)
            if previous.is_file():
                shutil.copyfile(previous, target / work_archive.FILENAME)
            return []
        archive_path = target / work_archive.FILENAME
        with closing(sqlite3.connect(archive_path)) as archive:
            if previous.is_file():
                with closing(sqlite3.connect(previous.resolve().as_uri() + '?mode=ro', uri=True)) as saved:
                    saved.backup(archive)
            else:
                archive.executescript(work_archive.SCHEMA)
            archive.execute(worklog_receipts.ARCHIVE_TABLE)
            pooled = {row[0] for row in archive.execute('SELECT id FROM receipt_text')}
            for chapter in moved:
                title, summary = _metadata(old, chapter)
                lookup = (title + '\n' + summary).casefold()
                archive.execute('INSERT INTO records VALUES(?,?,?,?,?)',
                                (chapter, title, summary, lookup, _copy_record(old, chapter, archive, pooled, has_receipts)))
                work_archive.add_to_index(archive, chapter, lookup)
            archive.commit()
            assert archive.execute('PRAGMA quick_check').fetchone()[0] == 'ok'

        with closing(sqlite3.connect(target / 'work.db', uri=True)) as current:
            current.execute('ATTACH DATABASE ? AS prior', (uri,))
            current.execute('ATTACH DATABASE ? AS cold', (archive_path.resolve().as_uri() + '?mode=ro',))
            current.execute('CREATE TEMP TABLE moved(chapter INTEGER PRIMARY KEY)')
            current.executemany('INSERT INTO moved VALUES(?)', [(chapter,) for chapter in moved])
            tables = [row[0] for row in old.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            for (ddl,) in _ddl(old, tables):
                current.execute(ddl)
            remaining = {'work_chapters': 'id NOT IN (SELECT chapter FROM moved)',
                         'work_steps': 'chapter NOT IN (SELECT chapter FROM moved)',
                         'work_fragments': 'step NOT IN (SELECT id FROM prior.work_steps '
                                           'WHERE chapter IN (SELECT chapter FROM moved))',
                         'work_tool_refs': 'step IN (SELECT id FROM prior.work_steps '
                                           'WHERE chapter NOT IN (SELECT chapter FROM moved))',
                         'work_tool_text': 'id NOT IN (SELECT id FROM cold.receipt_text)'}
            for table in tables:
                current.execute(f'INSERT INTO main.{table} SELECT * FROM prior.{table} WHERE {remaining.get(table, "1")}')
            current.commit()
            assert current.execute('PRAGMA main.quick_check').fetchone()[0] == 'ok'
    return moved


def restore_legacy(source, output):
    """Create a self-contained work.db that can be read by a version without archive support."""
    source, output = source.resolve(), output.resolve()
    if output.exists() or output.parent == source.parent:
        raise ValueError('兼容库必须写到另一目录的新文件。')
    with TemporaryDirectory(prefix='leswi-worklog-compat-', dir=output.parent) as scratch:
        staged = Path(scratch) / 'work.db'
        result = _restore_legacy(source, staged)
        os.link(staged, output)
        return result


def _restore_legacy(source, output):
    uri = source.as_uri() + '?mode=ro'
    archive_path = source.parent / work_archive.FILENAME
    with closing(sqlite3.connect(output, uri=True)) as db, db:
        db.execute('ATTACH DATABASE ? AS worklog', (uri,))
        worklog_receipts.attach_archive(db, archive_path)
        db.execute('BEGIN')
        schema = db.execute('SELECT type,tbl_name,sql FROM worklog.sqlite_master WHERE sql IS NOT NULL '
                            "AND tbl_name NOT IN ('work_tool_refs','work_tool_text')").fetchall()
        for obj_type in ('table', 'index'):
            for kind, _, ddl in schema:
                if kind == obj_type:
                    db.execute(ddl)
        for kind, table, _ in schema:
            if kind == 'table':
                db.execute(f'INSERT INTO main."{table}" SELECT * FROM worklog."{table}"')

        if db.execute("SELECT 1 FROM worklog.sqlite_master WHERE name='work_tool_refs'").fetchone():
            for ident, public, private in db.execute('SELECT id,public,private FROM worklog.work_steps WHERE id IN '
                                                     '(SELECT step FROM worklog.work_tool_refs)'):
                db.execute('UPDATE main.work_steps SET public=?,private=? WHERE id=?',
                           (worklog_receipts.read(db, ident, False, public),
                            worklog_receipts.read(db, ident, True, private), ident))

        archived = 0
        if archive_path.is_file():
            with closing(work_archive._index(archive_path)) as index:
                for (chapter,) in index.execute('SELECT id FROM records ORDER BY id'):
                    with work_archive.open_record(source.parent, chapter) as record:
                        if record is None:
                            raise ValueError('兼容库还原期间归档发生变化。')
                        db.executemany('INSERT INTO main.work_chapters VALUES(?,?,?,?,?)',
                                       record.db.execute('SELECT * FROM work_chapters'))
                        for ident, cid, created, kind, public, private, image in record.db.execute('SELECT * FROM work_steps'):
                            db.execute('INSERT INTO main.work_steps VALUES(?,?,?,?,?,?,?)',
                                       (ident, cid, created, kind, worklog_receipts.read(record.db, ident, False, public),
                                        worklog_receipts.read(record.db, ident, True, private), image))
                        db.executemany('INSERT INTO main.work_fragments VALUES(?,?,?,?,?)',
                                       record.db.execute('SELECT * FROM work_fragments ORDER BY id'))
                        archived += 1

        for kind, _, ddl in schema:
            if kind == 'trigger':
                db.execute(ddl)
        if db.execute('PRAGMA main.quick_check').fetchone()[0] != 'ok':
            raise ValueError('兼容库完整性检查没有通过。')
        return {'archived_restored': archived,
                'chapters': db.execute('SELECT count(*) FROM main.work_chapters').fetchone()[0]}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='把归档和回执还原到可用旧版打开的新工作库。')
    parser.add_argument('--source', required=True, type=Path, help='新版 work.db，使用独立稳定副本')
    parser.add_argument('--output', required=True, type=Path, help='另一目录下的兼容 work.db')
    args = parser.parse_args()
    print(json.dumps(restore_legacy(args.source, args.output), ensure_ascii=False))
