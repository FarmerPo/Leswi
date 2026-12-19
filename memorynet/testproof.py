"""Content-addressed full-suite receipts. Failure to establish identity is always a cache miss."""
import hashlib
import datetime
import shutil
import json
import os
import pathlib
import platform
import subprocess
import sys
import tempfile
import time

from . import testimpact

SCHEMA = 2
RETRIED = '第一次没过、单独重跑后通过（多半是同时跑太挤，值得留意）：'
# Verified runs deliberately drop every other inherited variable (including credentials).
ENV_KEYS = '''SYSTEMROOT WINDIR COMSPEC PATHEXT PATH PROGRAMFILES PROGRAMFILES(X86) PROGRAMW6432
COMMONPROGRAMFILES COMMONPROGRAMFILES(X86) USERPROFILE HOMEDRIVE HOMEPATH APPDATA LOCALAPPDATA
TEMP TMP TMPDIR PROCESSOR_ARCHITECTURE NUMBER_OF_PROCESSORS LANG LC_ALL TZ SESSIONNAME
USERNAME MEMORYNET_RUNTIME'''.split()
# USERNAME (2026-11-13): getpass.getuser() reads it on Windows (there is no pwd module to fall back on), and the drawing
# prompt names the user with it; without it a verified run failed every drawing test with "No username set".


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def environment(runtime=None):
    from .paths import app_home
    found = {k: os.environ[k] for k in ENV_KEYS if k in os.environ}
    found.update(MEMORYNET_RUNTIME=str(pathlib.Path(runtime or os.environ.get('MEMORYNET_RUNTIME') or (app_home() / 'runtime')).resolve()), PYTHONDONTWRITEBYTECODE='1',
                 PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    return found


def tree(root):
    root = pathlib.Path(root)
    if not root.is_dir():
        raise ValueError('缺少运行依赖：' + str(root))
    result = {}
    for p in sorted(root.rglob('*')):
        rel = p.relative_to(root)
        if '__pycache__' in rel.parts or p.suffix in ('.pyc', '.pyo'):
            continue
        if p.is_symlink() or p.is_junction():
            raise ValueError('依赖中有未展开的链接，不能复用。')
        if p.is_file():
            h = hashlib.sha256()
            before_stat = p.stat()
            with p.open('rb') as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    h.update(block)
            after_stat = p.stat()
            if (before_stat.st_ino, before_stat.st_size, before_stat.st_mtime_ns, before_stat.st_ctime_ns) != (after_stat.st_ino, after_stat.st_size, after_stat.st_mtime_ns, after_stat.st_ctime_ns):
                raise ValueError('依赖在读取过程中变化，不能复用。')
            result[rel.as_posix()] = h.hexdigest()
    return result


def machine():
    if os.name != 'nt':
        raise ValueError('尚未登记这个系统的图形环境，正常跑全套但不复用。')
    # Driver version, GPU, OS build and CPU identity affect headless 3D tests.
    script = ('[Console]::OutputEncoding=[Text.Encoding]::UTF8; '
              '@{gpu=@(Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion,PNPDeviceID); '
              'os=@(Get-CimInstance Win32_OperatingSystem | Select-Object Version,BuildNumber); '
              'cpu=@(Get-CimInstance Win32_Processor | Select-Object Name,NumberOfLogicalProcessors)} | ConvertTo-Json -Depth 5 -Compress')
    r = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', script],
                       capture_output=True, timeout=30, creationflags=0x08000000)
    if r.returncode or not r.stdout.strip() or r.stderr.strip():
        raise ValueError('无法确认图形环境。')
    result = json.loads(r.stdout.decode('utf-8-sig'))
    if not result.get('gpu') or not result.get('os') or not result.get('cpu'):
        raise ValueError('图形环境信息不完整。')
    return result


def fingerprint(root, env=None, import_paths=None):
    """Hash actual dependency bytes, not versions/mtime alone. Read no user profiles or auth files."""
    from .paths import find_edge
    root = pathlib.Path(root)
    # Tiny release fixtures are not this project's full suite. Run them normally, but never mint a reusable full-suite receipt.
    required = ('test_testrun.py', 'test_release.py', 'test_web.py', 'edge_flags.py')
    if not all((root / 'tests' / name).is_file() for name in required):
        raise ValueError('缺少本项目的完整测试基础设施，不能复用全套结果。')
    env = dict(env or environment())
    runtime = pathlib.Path(env['MEMORYNET_RUNTIME']).resolve()
    exe = pathlib.Path(sys.executable).resolve()
    allowed = [root.resolve(), (pathlib.Path(sys.base_prefix) / 'Lib').resolve(),
               (pathlib.Path(sys.base_prefix) / 'DLLs').resolve(), runtime]
    for entry in (sys.path if import_paths is None else import_paths):
        path = pathlib.Path(entry or os.getcwd()).resolve()
        covered = path == exe.parent or any(path == p or p in path.parents for p in allowed)
        covered = covered or (path.parent == exe.parent and path.suffix == '.zip')
        if not covered:
            raise ValueError('存在尚未登记的 Python 导入路径，不能复用。')
    deps = {}
    for name in ('vendor', 'vendor-mcp', 'vendor-web', 'vendor-browser', 'models'):
        path = runtime / name
        deps[name] = tree(path) if path.is_dir() else None
    if not deps['vendor']:
        raise ValueError('无法确认 Python 运行依赖。')
    exe = pathlib.Path(sys.executable).resolve()
    python = {'executable': str(exe), 'version': sys.version, 'prefix': sys.prefix,
              'files': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in exe.parent.glob('*')
                        if p.is_file() and p.suffix.lower() in ('.dll', '.exe', '.zip', '.pth', '._pth', '.cfg')},
              'lib': tree(pathlib.Path(sys.base_prefix) / 'Lib'),
              'dlls': tree(pathlib.Path(sys.base_prefix) / 'DLLs')}
    edge = find_edge()
    if not edge:
        raise ValueError('无法确认 Edge。')
    edge = pathlib.Path(edge).resolve()
    browser = {'path': str(edge), 'files': tree(edge.parent)}
    tools = {}
    for name in ('cmd', 'powershell', 'node', 'git', 'rg', 'tar'):
        found = shutil.which(name, path=env.get('PATH'))
        if found:
            binary = pathlib.Path(found).resolve()
            system32 = pathlib.Path(env.get('SYSTEMROOT', 'C:/Windows')) / 'System32'
            # OS shared DLLs are represented by the OS build and driver identity, not repeatedly scanned per tool.
            dlls = [] if binary.parent == system32 else binary.parent.glob('*.dll')
            tools[name] = {'path': str(binary), 'sha256': hashlib.sha256(binary.read_bytes()).hexdigest(),
                           'dlls': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in dlls}}
        else:
            tools[name] = None
    return {'schema': SCHEMA, 'source': testimpact.manifest(root), 'python': python,
            'dependencies': {'path': str(runtime), 'files': deps}, 'browser': browser,
            'machine': machine(), 'platform': platform.platform(), 'env': env, 'tools': tools,
            'date': datetime.date.today().isoformat(), 'timezone': list(time.tzname),
            'rules': testimpact.RULES}


def atomic(path, value):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='proof-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(value, f, ensure_ascii=False, indent=1)
        # Windows readers briefly deny replacement (member activity is read by another process every second).
        # Keep the complete old record until the replacement succeeds; persistent permission errors still surface.
        for attempt in range(51):
            try:
                os.replace(temp, path)
                break
            except PermissionError:
                if attempt == 50:
                    raise
                time.sleep(0.02)
    finally:
        pathlib.Path(temp).unlink(missing_ok=True)


def incomplete_reason(report):
    """Final retries count, but never hide missing/duplicate executions or changed skip counts."""
    try:
        if report['scope'] != 'full' or not report['ok'] or not report['discovered']:
            return '不是通过的完整全套，或发现清单为空'
        failed = [i for i in report['discovered'] if i.startswith('unittest.loader._FailedTest.')]
        if failed:
            return '发现清单存在导入失败占位：' + '、'.join(failed)
        # Keep retry history in the report, but compare only each group's final attempt.
        final = {}
        for attempt in report['attempts']:
            final[tuple(attempt['names'])] = attempt
        if set(final) != {tuple(g) for g in report['groups']}:
            return '最后一次执行的分组与发现的分组不一致'
        ids = []
        for names, entry in final.items():
            detail = entry['detail']
            group = ' '.join(names)
            if not entry['ok'] or not detail:
                return group + '：最后一次未通过，或缺少实际执行清单'
            if entry['counts']['ran'] != len(detail['ids']):
                return f"{group}：摘要项数 {entry['counts']['ran']} 与实际执行 {len(detail['ids'])} 项不一致"
            if len(detail['skipped']) != entry['counts'].get('skipped', 0):
                return group + '：跳过项数与实际跳过清单不一致'
            ids.extend(detail['ids'])
        expected = ['tests.' + i if not i.startswith('tests.') else i for i in report['discovered']]
        if sorted(ids) != sorted(expected) or len(ids) != len(set(ids)):
            return '实际执行身份与发现清单不同，或有重复执行的身份'
        return ''
    except (KeyError, TypeError, ValueError):
        return '全套报告缺少完整的执行身份字段'


def complete(report):
    """Require discovered identities == executed identities, every final group passing, original skips/retries kept."""
    return not incomplete_reason(report)


def save(store, identity, report, output):
    if not complete(report):
        return None
    key = digest(identity)
    payload = {'schema': SCHEMA, 'identity': identity, 'report': report, 'output': output,
               'created': time.time(), 'key': key}
    payload['checksum'] = digest(payload)
    atomic(pathlib.Path(store) / (key + '.json'), payload)
    prune(store)
    return key


def prune(store, keep=5):
    """Bound the receipt cache on each successful save; leave other files and directories alone."""
    try:
        records = []
        for path in pathlib.Path(store).glob('*.json'):
            if (len(path.stem) == 64 and all(c in '0123456789abcdef' for c in path.stem)
                    and not path.is_symlink() and path.is_file()):
                records.append((path.stat().st_mtime_ns, path.name, path))
        for _, _, path in sorted(records, reverse=True)[max(1, keep):]:
            path.unlink(missing_ok=True)
    except OSError:
        pass  # Housekeeping cannot invalidate a passing suite or authorize a failed one.


def load(store, identity):
    try:
        key = digest(identity)
        value = json.loads((pathlib.Path(store) / (key + '.json')).read_text(encoding='utf-8'))
        if not isinstance(value, dict):
            return None
        checksum = value.pop('checksum')
        if checksum != digest(value) or value['schema'] != SCHEMA or value['key'] != key:
            return None
        if value['identity'] != identity or not complete(value['report']):
            return None
        if not isinstance(value['output'], str):
            return None
        return value
    except (OSError, ValueError, KeyError, TypeError):
        return None


def verified(root, store, *, runner, write=print, report_path=None, reuse=True, reuse_only=False):
    """Run ONLY in the normalized environment. An incomplete fingerprint never changes the full-suite fallback."""
    before = None
    started = time.perf_counter()
    write('正在核对源码和运行环境的内容指纹……')
    try:
        before = fingerprint(root)
    except Exception as error:
        write('无法完整确认测试指纹，本次不复用：' + str(error))
    fingerprint_seconds = time.perf_counter() - started
    write(f'指纹核对用时：{fingerprint_seconds:.1f} 秒。')
    if before is not None and reuse:
        old = load(store, before)
        if old:
            # Recheck source after the dependency scan; dependency bytes were actually read, never metadata-cached.
            try:
                stable = testimpact.manifest(root) == before['source'] and environment() == before['env']
            except Exception:
                stable = False
            if stable:
                write('源码、测试、Python 和运行环境完全一致，复用完整全套结果（保留原跳过和重跑记录）。')
                write(old['output'])
                report = dict(old['report'], reused=True, proof=old['key'], lookup_seconds=time.perf_counter()-started)
                if report_path:
                    atomic(report_path, report)
                return True
    if reuse_only:
        return None
    report, lines = {}, []
    def emit(text):
        lines.append(text)
        write(text)
    ok = runner(root, write=emit, report=report)
    report['fingerprint_seconds'] = fingerprint_seconds
    report['reused'] = False
    if before is not None and ok:
        final_started = time.perf_counter()
        try:
            after = fingerprint(root)
            if before == after:
                report['proof'] = save(store, before, report, '\n'.join(lines))
                if report['proof']:
                    write('已保存可供发布复用的完整全套结果。')
                else:
                    report['nonreusable_reason'] = incomplete_reason(report)
                    write('测试通过，但不保存复用记录：' + report['nonreusable_reason'])
            else:
                report['nonreusable_reason'] = '测试期间源码或环境变化'
                write('测试期间源码或环境变化，不保存可复用结果。')
        except Exception as error:
            write('测试通过，但无法完整确认结束时指纹，不保存复用结果：' + str(error))
        report['final_fingerprint_seconds'] = time.perf_counter() - final_started
    report['seconds_with_identity'] = time.perf_counter() - started
    if report_path:
        atomic(report_path, report)
    return ok
