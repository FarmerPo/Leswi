"""Put web search and the browser into Leswi's runtime folder (本体清单 B2, user 2026-12-06: both ship with Leswi,
the browser installed with it rather than downloaded on first use).

runtime/vendor-web      the DuckDuckGo search plugin and what it needs beyond runtime/vendor-mcp (the MCP SDK is
                        shared, not shipped twice). Started by builtin_plugins/search with Leswi's own Python.
runtime/vendor-browser  node.exe and @playwright/mcp with playwright and playwright-core. Started by
                        builtin_plugins/playwright; the browser itself is the Edge every Windows has.

What each should hold comes from a list that does not depend on what a folder happens to have (Codex review
2026-12-06): for search the RECORD pip wrote, file and sha256; for the browser runtime_web_pins.json next to this
script, every file of node and of each module at its version with its sha256 (written once from the copy that was
matched byte for byte against npm's packages and nodejs.org's SHASUMS256). Nothing is downloaded and nothing is
run: node.exe is only hashed. A file that is missing or different stops it before any file list is written.
Another node or module version means a new pins file, made and reviewed on purpose.

Usage:
    python tools/build_runtime_web.py --ddg <pip --target folder with duckduckgo-mcp-server>
        --node <node folder with node.exe> --modules <node_modules with @playwright/mcp> [--runtime <runtime folder>]
    python tools/build_runtime_web.py --check [--runtime <runtime folder>]
        checks the two folders already in the runtime the same way and, when whole, writes their file lists again
Files are hard-linked where possible. Running it again leaves files that are already the same.
"""
import argparse
import base64
import filecmp
import hashlib
import json
import os
import pathlib
import shutil
import sys

BROWSER_MODULES = ('@playwright/mcp', 'playwright', 'playwright-core')
PINS = pathlib.Path(__file__).with_name('runtime_web_pins.json')


def _put(src, dest):
    if dest.is_file() and filecmp.cmp(src, dest, shallow=False):
        return 0
    dest.unlink(missing_ok=True)  # one left from an older build: replaced, never listed as the new one
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dest)
    except OSError:
        shutil.copy2(src, dest)
    return 1


def _record(dist):
    """{file: urlsafe-base64 sha256 or ''} a pip-installed package wrote (its RECORD), relative to the --target folder."""
    record = dist / 'RECORD'
    if not record.is_file():
        raise SystemExit(f'{dist.name} 没有 RECORD，不能确定它装了哪些文件。')
    out = {}
    for line in record.read_text(encoding='utf-8').splitlines():
        rel, digest, _ = (line.rsplit(',', 2) + ['', ''])[:3]
        rel = rel.strip('"')
        if rel and not rel.startswith('..') and '__pycache__' not in rel:
            out[rel] = digest.removeprefix('sha256=') if digest.startswith('sha256=') else ''
    return out


def _record_problems(folder, wanted):
    """Files of a RECORD that are missing from folder or whose sha256 is not the one recorded."""
    bad = []
    for rel, digest in wanted.items():
        p = folder / rel
        if not p.is_file():
            bad.append(f'缺了 {rel}')
        elif digest and base64.urlsafe_b64encode(hashlib.sha256(p.read_bytes()).digest()).rstrip(b'=').decode() != digest:
            bad.append(f'{rel} 和安装记录不一样')
    return bad


def web(ddg, shared, dest):
    """The packages in ddg that the shared MCP SDK folder does not already carry (same dist-info name = same version).
    Every file their RECORD names must be there with the recorded sha256: otherwise the build stops."""
    have = {d.name for d in shared.glob('*.dist-info')}
    extra = sorted(d for d in ddg.glob('*.dist-info') if d.name not in have)
    if not any(d.name.startswith('duckduckgo_mcp_server-') for d in extra):
        raise SystemExit(f'{ddg} 里没有 duckduckgo_mcp_server。')
    wanted = {rel: h for dist in extra for rel, h in _record(dist).items()}
    if bad := _record_problems(ddg, wanted):
        raise SystemExit(f'{ddg} 有 {len(bad)} 个文件不对，比如{bad[0]}，重新 pip install 再来。')
    copied = sum(_put(ddg / rel, dest / rel) for rel in wanted)
    return [d.name for d in extra], copied, list(wanted)


def _sha256(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def pins(path=None):
    try:
        data = json.loads(pathlib.Path(path or PINS).read_text(encoding='utf-8'))
        node, modules = data['node'], data['modules']
        if not (node and set(modules) == set(BROWSER_MODULES) and all(m['files'] for m in modules.values())):
            raise ValueError
        return data
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise SystemExit(f'{path or PINS} 没有或写坏了，不能确定浏览器组件该有哪些文件。')


def browser_files(node, modules, pinned):
    """[(source file, relative path in vendor-browser)] for every pinned file, after each matched its sha256 (and
    each module's package.json its pinned version); SystemExit naming the first that does not."""
    out = []
    for rel, digest in pinned['node'].items():  # node.exe first: hashed here, never started before it matches
        src = node / rel
        if not src.is_file() or _sha256(src) != digest:
            raise SystemExit(f'{src} 缺了或和核对过的那份不一样。')
        out.append((src, rel))
    for module, pin in pinned['modules'].items():
        try:
            version = json.loads((modules / module / 'package.json').read_text(encoding='utf-8'))['version']
        except (OSError, ValueError, KeyError):
            raise SystemExit(f'{modules} 里没有 {module}。')
        if version != pin['version']:
            raise SystemExit(f'{module} 是 {version}，核对过的是 {pin["version"]}；换版本要先换 {PINS.name}。')
        for rel, digest in pin['files'].items():
            src = modules / module / rel
            if '..' in pathlib.PurePosixPath(rel).parts or not src.is_file() or _sha256(src) != digest:
                raise SystemExit(f'{module}/{rel} 缺了或和核对过的 {version} 不一样。')
            out.append((src, f'node_modules/{module}/{rel}'))
    return out


def browser(node, modules, dest, pinned=None):
    """node.exe and the three modules, every file the pins name, checked before any is put in dest."""
    files = browser_files(node, modules, pinned or pins())
    return sum(_put(src, dest / rel) for src, rel in files), [rel for _, rel in files]


def check(runtime, pinned=None):
    """{part: files it should hold} for the two folders already in runtime, each checked against the same lists the
    build uses; SystemExit naming what is off."""
    web_dir, browser_dir = runtime / 'vendor-web', runtime / 'vendor-browser'
    shared = {d.name for d in (runtime / 'vendor-mcp').glob('*.dist-info')}
    dists = sorted(d for d in web_dir.glob('*.dist-info') if d.name not in shared)
    if not any(d.name.startswith('duckduckgo_mcp_server-') for d in dists):
        raise SystemExit(f'{web_dir} 里没有 duckduckgo_mcp_server。')
    web_files = {rel: h for dist in dists for rel, h in _record(dist).items()}
    if bad := _record_problems(web_dir, web_files):
        raise SystemExit(f'vendor-web 有 {len(bad)} 个文件不对，比如{bad[0]}。')
    files = browser_files(browser_dir, browser_dir / 'node_modules', pinned or pins())
    return {'vendor-web': list(web_files), 'vendor-browser': [rel for _, rel in files]}


def main(argv=None):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
    from memorynet.paths import runtime_dir
    a = argparse.ArgumentParser()
    a.add_argument('--ddg', type=pathlib.Path)
    a.add_argument('--node', type=pathlib.Path)
    a.add_argument('--modules', type=pathlib.Path)
    a.add_argument('--runtime', type=pathlib.Path, default=None)
    a.add_argument('--check', action='store_true')
    args = a.parse_args(argv)
    runtime = args.runtime or runtime_dir()
    from memorynet.release import write_parts
    if args.check:
        lists = check(runtime)
    else:
        if not (args.ddg and args.node and args.modules):
            a.error('要给 --ddg、--node、--modules，或者用 --check')
        shared = runtime / 'vendor-mcp'
        if not shared.is_dir():
            raise SystemExit(f'{runtime} 里没有 vendor-mcp。')
        names, n, web_files = web(args.ddg, shared, runtime / 'vendor-web')
        print(f'vendor-web: {len(names)} 个包，新放 {n} 个文件：' + ', '.join(names))
        n, browser_files = browser(args.node, args.modules, runtime / 'vendor-browser')
        print(f'vendor-browser: 新放 {n} 个文件')
        lists = {'vendor-web': web_files, 'vendor-browser': browser_files}
    # the file list a publish checks them against (release.runtime_problem): what they should have, not what landed
    for part, wanted in lists.items():
        try:
            print(f'{part}: 清单记了 {write_parts(runtime / part, wanted)} 个文件')
        except ValueError as e:
            raise SystemExit(str(e))


if __name__ == '__main__':
    main()
