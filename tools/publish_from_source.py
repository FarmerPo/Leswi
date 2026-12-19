"""Explicit recovery entry when the installed publisher predates a source fix."""
import argparse
from pathlib import Path
import subprocess
import sys


# A new isolated interpreter must select the sibling source, not an installed cwd,
# PYTHONPATH, user site, or an already-imported memorynet package.
BOOTSTRAP = r'''
import json
from pathlib import Path
import sys
source = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(source))
from memorynet import paths, release
if (paths.SOURCE.resolve() != source
        or Path(release.__file__).resolve() != source / 'memorynet' / 'release.py'):
    raise SystemExit('发布入口路径校验失败，没有发布。')
home = Path(sys.argv[2]).resolve() if sys.argv[2] else paths.app_home()
print('发布代码：' + str(Path(release.__file__).resolve()), flush=True)
print('发布目标：' + str(home), flush=True)
if sys.argv[3] == 'check':
    print('入口路径检查通过；没有运行测试、创建版本或修改已安装软件。', flush=True)
else:
    result = release.publish_apart(source=source, home=home, python=sys.executable,
                                   note='用户确认：从开发源码修复首次发布入口',
                                   wait=int(sys.argv[4]), settle=release.COOLDOWN)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    raise SystemExit(0 if result.get('ok') else 1)
'''


def main(argv=None):
    parser = argparse.ArgumentParser(description='已安装版发布器出错时，从开发源码进入原有发布流程。默认只检查，不发布。')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='只核对入口路径（默认），不写入、不发布')
    mode.add_argument('--publish', action='store_true', help='确认发布：保留发布锁、测试闸和下次启动换版')
    parser.add_argument('--home', help='指定发布目标目录；不填则使用软件默认安装目录')
    parser.add_argument('--wait', type=int, default=0, help='发布锁等待秒数；默认遇到正在发布就退出')
    args = parser.parse_args(argv)
    if args.wait < 0:
        parser.error('等待秒数不能小于零。')
    source = Path(__file__).resolve().parents[1]
    if not (source / 'memorynet' / 'release.py').is_file():
        print('没有找到相邻的开发源码，没有发布。', file=sys.stderr)
        return 1
    home = str(Path(args.home).resolve()) if args.home else ''
    command = [sys.executable, '-I', '-B', '-c', BOOTSTRAP, str(source), home,
               'publish' if args.publish else 'check', str(args.wait)]
    try:
        return subprocess.call(command, cwd=source)
    except OSError as exc:
        print(f'发布入口没有启动：{exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
