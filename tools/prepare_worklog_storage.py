"""Prepare one space's storage in a separate, durable output directory."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

from tools import compress_worklog, probe_work_archive


def main():
    parser = argparse.ArgumentParser(description='离线准备压缩、回执去重和30天归档的工作记录。')
    parser.add_argument('--source', required=True, type=Path, help='原始 work.db，只读')
    parser.add_argument('--output', required=True, type=Path, help='新目录，持续保留结果和中间件')
    parser.add_argument('--bookmark-space', type=Path, help='副本的聊天和笔记所在的空间目录')
    parser.add_argument('--protected', type=int, nargs='*', default=(), help='已认可基准的工作记录编号')
    parser.add_argument('--as-of', type=datetime.fromisoformat, help='带时区的归档计算时间，默认现在')
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    when = args.as_of or datetime.now(timezone.utc)
    if when.utcoffset() is None or output.is_relative_to(source.parent):
        parser.error('需要带时区的时间，输出应在源空间之外。')
    if (source.parent / probe_work_archive.work_archive.FILENAME).exists():
        parser.error('原始工作库已经归档。再次归档应从新版工作库直接准备，不重压。')
    output.mkdir(parents=True, exist_ok=False)
    compact = output / 'compacted.db'
    original_size = source.stat().st_size
    result = compress_worklog.compress(source, compact, bookmark_space=args.bookmark_space)
    (output / 'compression.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    if result['mismatch']:
        raise SystemExit('逐章核对未通过。保留中间件供排查。')
    print(f"压缩和逐章核对完成：{result['chapters']} 章", flush=True)
    encoded = output / 'receipts.db'
    dedup = probe_work_archive.encode_receipts(compact, encoded)
    print(f"回执去重完成：{dedup['encoded_receipt_views']} 份引用", flush=True)
    ready = output / 'ready'
    archived = probe_work_archive.build(encoded, ready, when, protected=args.protected)
    report = {'chapters': result['chapters'], 'archived_chapters': len(archived),
              'as_of': when.isoformat(), 'protected': sorted(set(args.protected)),
              'source_bytes': original_size, 'compacted_bytes': compact.stat().st_size,
              'receipt_bytes': dedup['bytes'], 'ready_bytes': sum(path.stat().st_size for path in ready.iterdir())}
    (output / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
