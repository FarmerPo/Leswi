"""Fetch everything tools/build_ordinary.py needs onto a clean Windows machine (GitHub Actions), each from its
official address and each checked against a digest written here or in the build's own pins.

User decision 2026-12-19: the installer is built by CI from the public source, so it can be code-signed. This
script only downloads, checks and lays out; build_ordinary.py checks every file again before it stages one.

    python tools/fetch_build_inputs.py <empty work folder> [--model]

The folder gets inputs/, python/ (the full Python 3.15.1, for Tk and for pip), runtime/ (vendor, vendor-mcp,
vendor-web, vendor-browser and, with --model, models/), crt/ and inno/ (portable Inno Setup 6.7.4), then the
command line for build_ordinary.py is printed. Python packages are installed by pip 26.2.2 from PyPI at the
versions ordinary_files.json names; their RECORD (minus pip's launcher rows) must match the pins there.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import struct
import subprocess
import sys
import tarfile
import urllib.request
import zipfile

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import build_ordinary as build  # noqa: E402
import build_runtime_web  # noqa: E402

# The addresses and digests the 2026-12-09 and 2026-12-16 rebuilds were made from (起点/普通用户版.md).
INPUT_URLS = {
    'python-embed.zip': 'https://www.python.org/ftp/python/3.15.1/python-3.15.1-embed-amd64.zip',
    'llama-cpu.zip': 'https://github.com/ggml-org/llama.cpp/releases/download/b10881/llama-b10881-bin-win-cpu-x64.zip',
    'ChineseSimplified.isl': 'https://raw.githubusercontent.com/jrsoftware/issrc/is-6_7_4/Files/Languages/Unofficial/ChineseSimplified.isl',
    'apache-2.0.txt': 'https://www.apache.org/licenses/LICENSE-2.0.txt',
    'llama-LICENSE.txt': 'https://raw.githubusercontent.com/ggml-org/llama.cpp/b10881/LICENSE',
    'tcl-LICENSE.txt': 'https://raw.githubusercontent.com/tcltk/tcl/core-9-0-4/license.terms',
    'tk-LICENSE.txt': 'https://raw.githubusercontent.com/tcltk/tk/core-9-0-4/license.terms',
}
TOOLS_FILES = {
    'python.zip': ('https://www.python.org/ftp/python/3.15.1/python-3.15.1-amd64.zip',
                   'cc1448e5dc0e1c5782396ededcaea11dd3966175751ae67857629d1dca20aff5'),
    'pip.whl': ('https://files.pythonhosted.org/packages/3f/06/3e4420302363fbb71be3c7f35ce042f54bfca330e3e66b3a2e3c4cca579f/pip-26.2.2-py3-none-any.whl',
                'fd7f4dfa8190e014013b9f08f3e973f4e4c26ffd179a204895533a7254813a70'),
    'node.zip': ('https://nodejs.org/dist/v24.22.2/node-v24.22.2-win-x64.zip',
                 'ca1bff5d8ead13c9f2ea404a176db46bd430704d5b5113734049fa365e7799e2'),
    'innosetup.exe': ('https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/innosetup-6.7.4.exe',
                      'a549929319f9120716677c685535ca4671e4b937b5fdc87e2585f32d8eb30e8c'),
    'VC_redist.x64.exe': ('https://download.visualstudio.microsoft.com/download/pr/98bcc84f-0a9c-417c-a681-d88411dbb90f/7ACA0477C32519E54D888102ECF02495C8C05F83D61858A73BF75958DDC29835/VC_redist.x64.exe',
                          '7aca0477c32519e54d888102ecf02495c8c05f83d61858a73bf75958ddc29835'),
}
NPM = {
    '@playwright/mcp': ('https://registry.npmjs.org/@playwright/mcp/-/mcp-0.0.84.tgz',
                        '4e749bdc5a19138fed51cf0f51e43dca265c1bfc0fc388220fc70756aac60c26'),
    'playwright': ('https://registry.npmjs.org/playwright/-/playwright-1.65.0-alpha-2026-10-30.tgz',
                   '0d140b937c384637321d1c90b63794b1f1739b82966b66038077c1493ab9bc2f'),
    'playwright-core': ('https://registry.npmjs.org/playwright-core/-/playwright-core-1.65.0-alpha-2026-10-30.tgz',
                        '6f46fa60a6ee52221ebe612a03329f8b233d20158ad37f6b240dd087f4a0f4f9'),
}
INNO = {'ISCC.exe': 'f02fa0e5f237b47d7ed1edae9b991866ec94fe02af61eb6a73e94f92fe8e0604',
        'license.txt': '2e5346868c2a18434489824e11d65c3031620f792fefc415d05f19cd441abf5c'}
# What each runtime part was installed from: one pip request per folder, so REQUESTED lands where it did before.
PIP_REQUESTS = {'vendor': ['numpy', 'cryptography'], 'vendor-mcp': ['mcp'], 'ddg': ['duckduckgo-mcp-server']}


def fetch(url, digest, target):
    if target.is_file() and build.sha256(target) == digest:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    print(f'下载 {url}', flush=True)
    with urllib.request.urlopen(url, timeout=120) as response, target.open('wb') as out:
        while chunk := response.read(1 << 20):
            out.write(chunk)
    if build.sha256(target) != digest:
        target.unlink()
        raise ValueError(f'下载的文件和钉住的校验值不符：{url}')
    return target


def pins():
    """{distribution name: version} for every package ordinary_files.json pins, as pip constraints."""
    wheels = json.loads((TOOLS / 'ordinary_files.json').read_text(encoding='utf-8'))['wheels']
    out = {}
    for part in wheels.values():
        for dist in part:
            name, version = re.fullmatch(r'(.+)-([^-]+)\.dist-info', dist).groups()
            out[name.replace('_', '-').lower()] = version
    return out


def pip_install(python, pip, constraints, target, requests):
    pinned = pins()
    subprocess.run([str(python), str(pip / 'pip'), 'install', '--disable-pip-version-check', '--no-input',
                    '--only-binary=:all:', '--no-cache-dir', '-c', str(constraints), '--target', str(target),
                    *(f'{name}=={pinned[name]}' for name in requests)], check=True)


def carve_cabinets(data):
    """The cabinet files inside a WiX bundle or one of its payloads, found by their header."""
    for match in re.finditer(b'MSCF\0\0\0\0', data):
        start = match.start()
        length, reserved, first = struct.unpack_from('<III', data, start + 8)
        if not reserved and 36 <= first < length <= len(data) - start and data[start + 25] == 1:
            yield data[start:start + length]


def crt(redist, work, dest):
    """The three app-local CRT files build_ordinary pins, out of Microsoft's VC++ redistributable (two cabinet
    layers deep), matched by digest."""
    wanted = {digest: name for name, digest in build.CRT.items()}
    queue, found, n = [redist.read_bytes()], {}, 0
    while queue and len(found) < len(wanted):
        for cab in carve_cabinets(queue.pop()):
            n += 1
            cab_file, out = work / f'{n}.cab', work / str(n)
            out.mkdir(parents=True)
            cab_file.write_bytes(cab)
            subprocess.run(['expand.exe', str(cab_file), '-F:*', str(out)], check=True, capture_output=True)
            for file in out.rglob('*'):
                if file.is_file():
                    if (digest := build.sha256(file)) in wanted:
                        found[wanted[digest]] = file
                    else:
                        queue.append(file.read_bytes())
    if missing := set(build.CRT) - set(found):
        raise ValueError(f'VC++ 运行库安装包里没找到钉住的文件：{sorted(missing)}')
    dest.mkdir(parents=True)
    for name, file in found.items():
        (dest / name).write_bytes(file.read_bytes())


def browser(downloads, node_zip, dest):
    """node.exe and the three npm packages, unpacked as npm would lay them out, then checked file by file against
    runtime_web_pins.json by build_runtime_web."""
    staging = downloads / 'browser'
    with zipfile.ZipFile(node_zip) as opened:
        for name in opened.namelist():
            leaf = PurePosixPath(name)
            if len(leaf.parts) == 2 and leaf.name in ('node.exe', 'LICENSE'):
                (staging / 'node').mkdir(parents=True, exist_ok=True)
                (staging / 'node' / leaf.name).write_bytes(opened.read(name))
    for module, (url, digest) in NPM.items():
        archive = fetch(url, digest, downloads / f'{module.replace("/", "_")}.tgz')
        with tarfile.open(archive) as opened:
            for member in opened.getmembers():
                parts = PurePosixPath(member.name).parts
                if not member.isfile() or parts[0] != 'package' or '..' in parts:
                    continue
                target = staging / 'node_modules' / module / Path(*parts[1:])
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(opened.extractfile(member).read())
    build_runtime_web.browser(staging / 'node', staging / 'node_modules', dest)


def main():
    parser = argparse.ArgumentParser(description='下载并核对构建 Leswi 普通版安装包要用的全部输入。')
    parser.add_argument('work', type=lambda value: Path(value).absolute(), help='空的工作目录')
    parser.add_argument('--model', action='store_true', help='也下载记忆检索模型（离线安装版要用）')
    args = parser.parse_args()
    work = args.work
    downloads = work / 'downloads'
    got = {name: fetch(url, digest, downloads / name) for name, (url, digest) in TOOLS_FILES.items()}
    for name, url in INPUT_URLS.items():
        fetch(url, build.INPUTS[name], work / 'inputs' / name)

    python_home = work / 'python'
    with zipfile.ZipFile(got['python.zip']) as opened:
        opened.extractall(python_home)
    python = python_home / 'python.exe'
    for rel, digest in json.loads((TOOLS / 'ordinary_files.json').read_text(encoding='utf-8'))['tk'].items():
        build.checked(python_home, rel, digest)

    pip = downloads / 'pip.whl'
    constraints = downloads / 'constraints.txt'
    constraints.write_text(''.join(f'{n}=={v}\n' for n, v in sorted(pins().items())), encoding='ascii')
    runtime = work / 'runtime'
    for part, requests in PIP_REQUESTS.items():
        pip_install(python, pip, constraints, (downloads if part == 'ddg' else runtime) / part, requests)
    build_runtime_web.web(downloads / 'ddg', runtime / 'vendor-mcp', runtime / 'vendor-web')
    browser(downloads, got['node.zip'], runtime / 'vendor-browser')
    if args.model:
        fetch(build.MODEL_URLS[0], build.MODEL_SHA, runtime / 'models' / build.MODEL)

    crt(got['VC_redist.x64.exe'], downloads / 'crt', work / 'crt')
    inno = work / 'inno'
    subprocess.run([str(got['innosetup.exe']), '/PORTABLE=1', '/CURRENTUSER', '/VERYSILENT', '/SUPPRESSMSGBOXES',
                    '/NOICONS', '/NORESTART', '/SP-', f'/DIR={inno}', f'/LOG={downloads / "inno.log"}'], check=True)
    for name, digest in INNO.items():
        build.checked(inno, name, digest)

    print('输入已备齐并核对。构建：')
    print(f'{python} -B tools/build_ordinary.py --version <版本> --runtime {runtime} --python {python_home} '
          f'--inputs {work / "inputs"} --vc-crt {work / "crt"} --compiler {inno / "ISCC.exe"} --output <新目录>')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f'构建输入准备失败：{exc}')
