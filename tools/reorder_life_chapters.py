"""Offline calendar reordering for one companion chat in a test profile."""
import argparse
from contextlib import closing
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memorynet import chapters
from memorynet.net import MemoryNet
from memorynet.spaces import Spaces

CHAPTER_TABLES = (
    'chapters', 'chapter_rounds', 'chapter_links', 'chapter_light', 'lane_light', 'chapter_index',
    'chapter_overturns', 'chapter_related', 'chapter_vectors', 'life_chapter_days', 'life_chapter_reviewed',
)


def reorder(profile, chat, output):
    profile, output = Path(profile).resolve(), Path(output).resolve()
    if not (profile / 'spaces.json').is_file():
        raise ValueError('请选择带 spaces.json 的已关闭测试数据副本。')
    space = Spaces(profile).get(chat)
    if space.get('kind') != 'life' or space.get('life') not in ('single', 'group'):
        raise ValueError('请选择陪伴单聊或群聊。')
    source = (profile / space['folder']).resolve()
    if not source.is_relative_to(profile) or not (source / 'net.db').is_file() or not (source / 'originals').is_dir():
        raise ValueError('测试数据副本缺少该聊天的数据库或原话目录。')
    if output.is_relative_to(profile):
        raise ValueError('输出目录必须在输入副本之外。')

    wal = source / 'net.db-wal'
    if wal.exists() and wal.stat().st_size:
        raise ValueError('请先关闭测试副本，让数据库保存完再重排。')

    output.mkdir()
    shutil.copy2(source / 'net.db', output / 'net.db')
    shutil.copytree(source / 'originals', output / 'originals')
    if (source / 'container.json').is_file():
        shutil.copy2(source / 'container.json', output / 'container.json')

    with closing(MemoryNet(output)) as copy:
        copy.calendar_chapters = True
        for table in CHAPTER_TABLES:
            if copy.db.execute('SELECT 1 FROM sqlite_master WHERE name=?', (table,)).fetchone():
                copy.db.execute(f'DELETE FROM {table}')
        builder = chapters.Builder(copy, None, None)
        while builder.place_pending(1000):
            pass
        while chapters.index_originals(copy, 1000):
            pass
        return copy.db.execute('SELECT count(*) FROM life_chapter_days').fetchone()[0]


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='取一个已关闭的测试数据副本，只在新目录重排选中的陪伴聊天。')
    parser.add_argument('--profile', required=True, help='测试数据副本根目录')
    parser.add_argument('--chat', required=True, help='陪伴聊天的空间 ID')
    parser.add_argument('--output', required=True, help='尚不存在的独立输出目录')
    arguments = parser.parse_args()
    try:
        count = reorder(arguments.profile, arguments.chat, arguments.output)
    except (KeyError, OSError, ValueError) as exc:
        parser.exit(1, f'{exc}\n')
    print(f'重排完成，共 {count} 章。只写入输出目录，书签暂未生成。')
