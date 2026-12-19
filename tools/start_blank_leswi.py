"""Start a separate, persistent first-use profile (option A)."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys

PROFILE_FOLDER = 'Leswi-Blank-A'
PROFILE_SUFFIXES = ('', '-Source', '-FirstScreen')
COMPANION_TEST = PROFILE_FOLDER + '-CompanionTest'
RESET_COMPANION_TEST = 4

# Run in a fresh interpreter: no already-imported module may retain the daily data root.
BOOTSTRAP = r'''
import os
import pathlib
import sys
source, expected, runtime = map(pathlib.Path, sys.argv[1:4])
sys.path.insert(0, str(source))
from memorynet import paths
if (paths.SOURCE.resolve() != source.resolve()
        or paths.APP_DATA.resolve() != expected.resolve()
        or paths.runtime_dir().resolve() != runtime.resolve()):
    raise SystemExit('空白体验的数据路径校验失败，已停止，没有打开日常版。')
from memorynet import web

# Generic title matching could otherwise bring the daily window forward.
# Reopen only the URL obtained from this profile's own instance file.
web.focus_window = lambda *args, **kwargs: False

def no_shared_updates(self, manual=False, space=None):
    if manual:
        text = '空白体验不会更新共用工具或自动修改软件源码。请回到日常版检查更新。'
        if space is None:
            self.hub.put('notice', {'text': text})
        else:
            self.room_notice(space, text)
    return None

web.WebApp.watch_once = no_shared_updates
if '--companion-test' in sys.argv[4:]:
    if '--stress-clock' in sys.argv[4:]:
        from tools import companion_test_clock
        companion_test_clock.install(web, expected)
        if stop_file := os.environ.get('LESWI_STRESS_STOP'):
            stop = pathlib.Path(stop_file)
            original_closing_reason = web.closing_reason
            def stress_closing_reason(*args):
                return '重新打开' if stop.is_file() else original_closing_reason(*args)
            web.closing_reason = stress_closing_reason
    raise SystemExit(web.main(companion_test=True))
raise SystemExit(web.main())
'''


def _no_links(path):
    for part in (path, *path.parents):
        if part.is_symlink() or part.is_junction():
            raise ValueError('空白体验目录含有链接，已停止，避免指向其他数据。')


def make_plan(local, inherited, source=None, *, first_screen=False, companion_test=False, reset=False,
              stress_clock=False, copy_local=None):
    """Use the active installed version, or explicitly preview source with its own profile."""
    local = Path(local).absolute()
    suffix = '-FirstScreen' if first_screen else '-Source' if source else ''
    profile = Path(copy_local or local).absolute() / 'AIWorkbench' / (COMPANION_TEST if companion_test else PROFILE_FOLDER + suffix)
    isolated_local = profile / 'local'
    data = isolated_local / 'AIWorkbench' / 'MemoryNet-new'
    if reset:
        return dict(profile=profile, data=data)
    home = local / 'AIWorkbench' / 'MemoryNet-new' / 'app'
    runtime = home / 'runtime'
    version = '开发源码'
    if source is None:
        try:
            state = json.loads((home / 'current.json').read_text(encoding='utf-8'))
            version = state['current']
        except (OSError, ValueError, KeyError, TypeError):
            version = None
        if not isinstance(version, str) or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version):
            raise ValueError('没有找到已安装的当前版本，不会改用日常启动器或开发源码。')
        source = home / 'versions' / version
    codex, claude, anthropic = (profile / name for name in ('codex', 'claude', 'anthropic'))
    for path in (data, profile / 'temp', codex / 'config.toml', codex / 'auth.json',
                 claude / '.credentials.json', anthropic / 'configs'):
        _no_links(path)
    if not (source / 'memorynet' / 'web.py').is_file():
        raise ValueError(f'没有找到 {version} 的程序文件，不会改用其他版本。')
    if not (runtime / 'vendor').is_dir():
        raise ValueError('没有找到已安装的运行依赖，没有启动。')
    env = dict(inherited)
    for name in ('MEMORYNET_HEALTH', 'LESWI_TK', 'LESWI_STRESS_STOP', 'OPENAI_API_KEY', 'CODEX_API_KEY',
                 'CLAUDE_CODE_OAUTH_TOKEN', 'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_PROFILE',
                 'ANTHROPIC_FEDERATION_RULE_ID', 'CLAUDE_CODE_USE_BEDROCK',
                 'CLAUDE_CODE_USE_VERTEX', 'CLAUDE_CODE_USE_FOUNDRY'):
        env.pop(name, None)
    env.update(LOCALAPPDATA=str(isolated_local), MEMORYNET_RUNTIME=str(runtime),
               CODEX_HOME=str(codex), CLAUDE_CONFIG_DIR=str(claude), ANTHROPIC_CONFIG_DIR=str(anthropic),
               PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1', PYTHONIOENCODING='utf-8',
               TEMP=str(profile / 'temp'), TMP=str(profile / 'temp'), TMPDIR=str(profile / 'temp'))
    # LOCALAPPDATA is redirected, but installed command-line programs stay discoverable.
    cli_dirs = [local / 'Programs' / 'OpenAI' / 'Codex' / 'bin',
                local / 'Microsoft' / 'WinGet' / 'Links']
    env['PATH'] = os.pathsep.join([*(str(p) for p in cli_dirs), env.get('PATH', '')])
    # No launcher here: the first-use guide leaves this flag when it needs Leswi opened again (web_guide.restart).
    env['LESWI_RELAUNCH'] = str(profile / 'relaunch.flag')
    command = [sys.executable, '-I', '-B', '-c', BOOTSTRAP, str(source), str(data), str(runtime)]
    if first_screen:
        command.append('--first-screen')
    if companion_test:
        command.append('--companion-test')
    if stress_clock:
        command.append('--stress-clock')
    return dict(source=source, version=version, runtime=runtime, profile=profile, data=data,
                env=env, command=command)


def _check_closed(instance):
    _no_links(instance)
    uncertain = '无法确认空白体验是否已关闭，已停止。'
    try:
        info = json.loads(instance.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return
    except ValueError:
        raise ValueError(uncertain) from None
    port = info.get('port') if isinstance(info, dict) else None
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError(uncertain)
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=2):
            pass
    except ConnectionRefusedError:
        return
    except OSError:
        raise ValueError(uncertain) from None
    raise ValueError('请先关掉空白体验窗口')


def _profile_size(profile):
    size = 0
    pending = [profile]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.is_junction():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
                else:
                    size += entry.stat(follow_symlinks=False).st_size
    return size


def _reset_profile(local, plan, *, check, yes):
    profile = plan['profile']
    parent = Path(local).absolute() / 'AIWorkbench'
    if profile not in {parent / (PROFILE_FOLDER + suffix) for suffix in PROFILE_SUFFIXES}:
        raise ValueError('路径不是空白体验目录，已停止。')
    _no_links(profile)
    if not profile.exists():
        print('没有可清的体验数据')
        return 0
    if not profile.is_dir():
        raise ValueError('空白体验路径不是文件夹，已停止。')
    instance = plan['data'] / 'window.json'
    if not check:
        _check_closed(instance)
    print(f'将清空：{profile}（{_profile_size(profile):,} 字节）')
    if check:
        return 0
    if not yes:
        try:
            answer = input('输入 yes 确认清空：')
        except EOFError:
            answer = ''
        if answer.strip() != 'yes':
            print('已取消清空。')
            return 0
    _check_closed(instance)
    shutil.rmtree(profile)
    print('已清空，下次打开就是全新体验')
    return 0


@contextlib.contextmanager
def _companion_test_lock(profile, marker=None):
    import msvcrt

    path = profile / (marker or 'runner.lock')
    _no_links(path)
    with path.open('r+b' if marker else 'a+b') as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ValueError('陪伴测试副本已经在运行。') from None
        yield lock


def _reset_companion_test(local, plan):
    expected = Path(local).absolute() / 'AIWorkbench' / COMPANION_TEST / 'local' / 'AIWorkbench' / 'MemoryNet-new'
    data = plan['data']
    _no_links(data)
    if data != expected or data.resolve() != expected:
        raise ValueError('清理只允许在独立的陪伴测试副本内运行。')
    _check_closed(data / 'window.json')
    targets = [path for path in data.iterdir() if path.name.casefold() not in {'accounts', 'window'}]
    for path in targets:
        _no_links(path)
        if path.resolve().parent != expected:
            raise ValueError('测试资料包含跨目录的路径，已停止清理。')
    for path in targets:
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
    print('陪伴测试资料已清理，正在重新打开测试副本。')


def launch(plan, companion_local=None):
    for key in ('TEMP', 'CODEX_HOME', 'CLAUDE_CONFIG_DIR', 'ANTHROPIC_CONFIG_DIR'):
        Path(plan['env'][key]).mkdir(parents=True, exist_ok=True)
    plan['data'].mkdir(parents=True, exist_ok=True)
    try:
        with (Path(plan['env']['CODEX_HOME']) / 'config.toml').open('x', encoding='utf-8') as config:
            config.write('cli_auth_credentials_store = "file"\n')
    except FileExistsError:
        pass
    relaunch = Path(plan['env']['LESWI_RELAUNCH'])
    relaunch.unlink(missing_ok=True)
    reset_pending = plan['profile'] / 'companion-reset.flag'
    if companion_local:
        _no_links(reset_pending)
    stop_path = plan['env'].get('LESWI_STRESS_STOP')
    while not (stop_path and Path(stop_path).is_file()):
        if companion_local and reset_pending.is_file():
            _reset_companion_test(companion_local, plan)
            reset_pending.unlink()
        code = subprocess.call(plan['command'], cwd=plan['profile'], env=plan['env'])
        if stop_path and Path(stop_path).is_file():
            return 0
        if companion_local and code == RESET_COMPANION_TEST:
            reset_pending.touch(exist_ok=False)
            continue
        if not relaunch.is_file():
            return 0 if code == 3 else code  # The published app uses 3 for an already-open instance.
        relaunch.unlink()
        print('按引导重新打开空白体验。')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description='独立空白体验入口；不复制日常数据，不发布新版。')
    parser.add_argument('--check', action='store_true', help='只检查路径，不建目录、不启动窗口')
    parser.add_argument('--source', action='store_true', help='用当前源码和单独的体验资料测试未发布的修改')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--first-screen', action='store_true', help='用当前源码打开独立的新手首屏体验')
    modes.add_argument('--companion-test', action='store_true', help='用独立的资料和登录测试陪伴，可在设置里清理资料')
    parser.add_argument('--reset', action='store_true', help='清空选中的体验资料；加 --check 只查看路径和大小')
    parser.add_argument('--yes', action='store_true', help='配合 --reset 跳过终端确认')
    parser.add_argument('--stress-clock', action='store_true', help='仅在陪伴测试副本中启用快进时钟')
    args = parser.parse_args(argv)
    if args.stress_clock and not (args.source and args.companion_test and not args.reset):
        parser.error('快进时钟只可与 --source --companion-test 一同使用。')
    if args.companion_test and args.reset:
        parser.error('请使用陪伴测试副本设置里的「清除测试资料」。')
    failure = '没有清空' if args.reset else '没有启动'
    local = os.environ.get('LOCALAPPDATA')
    if not local:
        print(f'没有找到 Windows 本地数据目录，{failure}。', file=sys.stderr)
        return 1
    try:
        source = Path(__file__).resolve().parents[1] if args.source or args.first_screen else None
        plan = make_plan(local, os.environ, source, first_screen=args.first_screen,
                         companion_test=args.companion_test, reset=args.reset, stress_clock=args.stress_clock)
        if args.reset:
            return _reset_profile(local, plan, check=args.check, yes=args.yes)
        title = '陪伴测试副本' if args.companion_test else '空白体验'
        print(f'{title}：{plan["version"]}')
        print(f'独立数据：{plan["data"]}')
        if args.companion_test:
            print('再次打开会继续测试。可在「设置 → 记忆和备份」清除测试资料。登录保存在副本的独立目录。')
        else:
            print('再次打开会继续本次体验。要从头开始，用 --reset 清空。命令行登录保存在这份体验的独立目录。')
        if args.check:
            print('路径检查通过；没有创建数据或打开窗口。')
            return 0
        if args.companion_test:
            plan['profile'].mkdir(parents=True, exist_ok=True)
            with _companion_test_lock(plan['profile']):
                return launch(plan, local)
        return launch(plan)
    except (OSError, ValueError) as exc:
        print(f'空白体验{failure}：{exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
