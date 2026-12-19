"""Stage and compile the Windows installer from reviewed inputs only.

Two kinds of the same program (user decision 2026-12-13): `online` fetches the memory search weights during
Setup and keeps them in the data folder, `offline` carries them in the program folder. Both install the same
files and need the weights: nothing here builds a package that starts without them.
"""
import argparse
import base64
import csv
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
import zipfile

if __package__:
    from . import build_runtime_web
else:
    import build_runtime_web


TOOLS = Path(__file__).resolve().parent
SOURCE = TOOLS.parent
MODEL = 'Qwen3-Embedding-0.6B-Q8_0.gguf'
MODEL_SHA = '06507c7b42688469c4e7298b0a1e16deff06caf291cf0a5b278c308249c3e439'
MODEL_BYTES = 639150592
# Qwen's own commit, and the one mirror that is reachable from mainland China: Setup tries them in this
# order and every byte has to match the digest above before the file is kept. memorynet/embed_model.py has
# the same two addresses for the repair download inside the program; check_pinned() holds the two together.
MODEL_COMMIT = '370f27d7550e0def9b39c1f16d3fbaa13aa67728'
MODEL_HOSTS = ('huggingface.co', 'hf-mirror.com')
MODEL_URLS = tuple(f'https://{host}/Qwen/Qwen3-Embedding-0.6B-GGUF/resolve/{MODEL_COMMIT}/{MODEL}'
                   for host in MODEL_HOSTS)
MODEL_FOLDER = r'{localappdata}\AIWorkbench\Leswi\components\embed-v1'
EDITIONS = ('online', 'offline')
RENAMED = {'light': 'online', 'full': 'offline'}  # the names this file used before 2026-12-13
INPUTS = {
    'python-embed.zip': '352e232f25b5120508f11a6dfc1bd9076d3e70c30977d552a63338838c2ae8fb',
    'llama-cpu.zip': 'c4b3b0b60786ffbbf04c04ed0946ad51457c1ab628899127d6e8610263849378',
    'ChineseSimplified.isl': '7d544b9bb1d142cfa11f2e5d3cc8abe2e55f8e066c5124e3772675aa236e1278',
    'apache-2.0.txt': 'cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30',
    'llama-LICENSE.txt': '94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d',
    'tcl-LICENSE.txt': 'c0a69a2bfd757361ec7e6143973b103c90409316b49e9c88db26ad6388e79f16',
    'tk-LICENSE.txt': '2cde822b93ca16ae535c954b7dfe658b4ad10df2a193628d1b358f1765e8b198',
}
CRT = {
    'msvcp140.dll': 'dc1a23807996fa7876a73df67568e1d447e11c100bdcd55bd93c16102b342264',
    'vcruntime140.dll': '79fff492268d30dd8a9b0d36ad40f9fb1128fe9c94f3b1fb5059f31a38584055',
    'vcruntime140_1.dll': '6355ae86da8aa1ae02abd22dec90ef1cf84157eb208312380674dfe056912a47',
}
# Leswi's own code is plain text inside the installer; each file says where it comes from and under what licence
# (user decision 2026-12-19: open source under Apache 2.0, at github.com/FarmerPo/Leswi).
NOTICE = ('Leswi, Copyright 2025-2026 FarmerPo. Licensed under the Apache License, Version 2.0: '
          'https://www.apache.org/licenses/LICENSE-2.0 . Source: https://github.com/FarmerPo/Leswi')


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def plain_file(root, relative):
    path = PurePosixPath(relative)
    if path.is_absolute() or not path.parts or '..' in path.parts or any(c in relative for c in '\\:*?"<>|'):
        raise ValueError(f'清单路径不合法：{relative}')
    file = root.joinpath(*path.parts)
    for part in (file, *file.parents):
        if part.is_symlink() or part.is_junction():
            raise ValueError(f'构建输入含有链接：{part}')
        if part == root:
            break
    if not file.is_file():
        raise ValueError(f'缺少构建文件：{file}')
    return file


def checked(root, relative, expected):
    path = plain_file(root, relative)
    if sha256(path) != expected:
        raise ValueError(f'构建输入的校验值不符：{path}')
    return path


def copy(file, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(file, target)


def from_archive(archive, dest, select):
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as opened:
        for name in opened.namelist():
            if select(name) and name == PurePosixPath(name).name:
                with opened.open(name) as src, (dest / name).open('wb') as dst:
                    shutil.copyfileobj(src, dst)


def shipped_record(file):
    """A pip RECORD without its rows for the command launchers pip puts outside the folder (../../bin). Each
    launcher .exe holds the time it was installed, so the same wheel never gives the same RECORD twice, and none
    of them ships. The pin is over what is left, which is also the RECORD that goes into the package, so a fresh
    pip install on the build machine (GitHub Actions) gives the same bytes as the one on the author's computer."""
    return b''.join(line for line in file.read_bytes().splitlines(True) if not line.startswith(b'../'))


def wheels(root, destination, pins):
    entries, records = {}, {}
    for wheel, digest in pins.items():
        rel = f'{wheel}/RECORD'
        records[rel] = shipped_record(plain_file(root, rel))
        if hashlib.sha256(records[rel]).hexdigest() != digest:
            raise ValueError(f'构建输入的校验值不符：{root / rel}')
        for row, h, _ in csv.reader(records[rel].decode('utf-8').splitlines()):
            parts = PurePosixPath(row).parts
            if (parts and parts[0] in ('..', 'bin')) or '__pycache__' in parts or row == rel:
                continue
            if not h.startswith('sha256=') or entries.setdefault(row, h) != h:
                raise ValueError(f'依赖清单里有未核对或冲突的文件：{row}')
    for rel, digest in sorted(entries.items()):
        hash_hex = base64.urlsafe_b64decode(digest.removeprefix('sha256=') + '=').hex()
        copy(checked(root, rel, hash_hex), destination / rel)
    for rel, data in records.items():
        (destination / rel).parent.mkdir(parents=True, exist_ok=True)
        (destination / rel).write_bytes(data)


def receipt(folder):
    return {p.relative_to(folder).as_posix(): [p.stat().st_size, sha256(p)]
            for p in sorted(folder.rglob('*')) if p.is_file()}


def write_json(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def check_web_assets(webui):
    index = webui / 'index.html'
    pages = [(index, r'''\b(?:src|href)=["']((?!/)[\w./-]+)["']''')]
    pages.extend((script, r'''(?:\bimport\s*(?:\(\s*)?|\bfrom\s+)["'](\.{1,2}/[^"']+)["']''')
                 for script in webui.rglob('*.js'))
    for source, pattern in pages:
        for relative in re.findall(pattern, source.read_text(encoding='utf-8')):
            if not (source.parent / relative).is_file():
                raise ValueError(f'普通版页面缺少 {source.name} 引用的本地文件：{relative}')


def add_notice(file):
    text = file.read_text(encoding='utf-8-sig')
    mark = '#' if file.suffix in ('.py', '.pyw') else '//'
    file.write_text(f'{mark} {NOTICE}\n{text}', encoding='utf-8')


def check_pinned(args):
    """The installer's manifest and the program's own downloader must name the same file. Setup fetches it for
    every online install and the program fetches it again only to repair itself, so a build that disagrees with
    those constants would promise the wrong file. A textual check, which is all a build-time pin can be."""
    text = (SOURCE / 'memorynet/embed_model.py').read_text(encoding='utf-8')
    for value in (MODEL, str(MODEL_BYTES), MODEL_SHA, MODEL_COMMIT,
                  'Qwen/Qwen3-Embedding-0.6B-GGUF/resolve/{COMMIT}/{NAME}'):
        if value not in text:
            raise ValueError(f'程序里的模型下载常量与构建清单不一致：{value}')
    for host in MODEL_HOSTS:
        if f'https://{host}/' not in text:
            raise ValueError(f'程序里的模型下载地址与构建清单不一致：{host}')


def write_model_includes(folder, edition):
    """The defines and the address list the installer compiles with, written from the constants above so the
    Windows setup and the program cannot drift apart."""
    defines = folder / 'model-setup.iss'
    lines = [f'#define ModelBundled {int(edition == "offline")}',
             f'#define ModelName "{MODEL}"',
             f'#define ModelBytes {MODEL_BYTES}',
             f'#define ModelSha256 "{MODEL_SHA}"',
             f'#define ModelFolder "{MODEL_FOLDER}"',
             f'#define ModelSizeMb "{MODEL_BYTES / 10**6:.0f}"']
    defines.write_text('\n'.join(lines) + '\n', encoding='ascii')
    sources = folder / 'model-sources.iss'
    body = [f'  {index}: Result := \'{url}\';' for index, url in enumerate(MODEL_URLS)]
    sources.write_text('\n'.join(['function ModelSourceCount: Integer;', 'begin',
                                  f'  Result := {len(MODEL_URLS)};', 'end;', '',
                                  'function ModelSource(Index: Integer): String;', 'begin',
                                  '  case Index of', *body, '  else', "    Result := '';", '  end;', 'end;', ''])
                        , encoding='ascii')


def stage_sources(source, output, version):
    for rel in source:
        target = {'tools/ordinary_start.pyw': 'Leswi.pyw', 'tools/ordinary_licenses.md': '第三方组件.md'}.get(rel, rel)
        copy(plain_file(SOURCE, rel), output / target)
        if target.endswith(('.py', '.pyw', '.js')):
            add_notice(output / target)
    (output / 'NOTICE.txt').write_text(NOTICE + '\n', encoding='utf-8')
    index = output / 'memorynet/webui/index.html'
    html = index.read_text(encoding='utf-8')
    index.write_text(re.sub(r'^<script type="importmap">[^\n]*/vendor/three/[^\n]*\n', '', html, flags=re.M), encoding='utf-8')
    cards = output / 'memorynet/webui/files.js'
    js = cards.read_text(encoding='utf-8')
    cards.write_text(re.sub(r"\['(?:word|excel|slides)', '[a-z]+\.svg'\]", "['text']", js), encoding='utf-8')
    check_web_assets(index.parent)
    (output / 'memorynet/version.py').write_text(f'VERSION = {version!r}\n', encoding='utf-8')


# Import both entry points without calling main or opening the user's window.
STARTUP_IMPORTS = '''
from pathlib import Path
from memorynet import app, web, paths, nohome
root = Path.cwd().resolve()
if not paths.ORDINARY or paths.SOURCE != root:
    raise RuntimeError('启动模块不是来自待打包的普通版目录')
if any((root / 'memorynet' / (name + '.py')).exists() for name in nohome.PARTS) or (root / 'memorynet/webui/yard').exists():
    raise RuntimeError('普通版中混入了家园文件')
print('startup-ok')
'''


def check_startup(output):
    # The embedded interpreter's ._pth must suffice. Never add the checkout or the shared runtime.
    output = output.resolve()
    python = output / 'python/python.exe'
    with tempfile.TemporaryDirectory(prefix='leswi-import-') as home:
        env = {key: os.environ[key] for key in ('SystemRoot', 'WINDIR') if key in os.environ}
        env.update(LOCALAPPDATA=home, APPDATA=home, USERPROFILE=home, HOME=home, PATH=str(python.parent),
                   TEMP=home, TMP=home, TMPDIR=home, MEMORYNET_RUNTIME=str(output / 'runtime'))
        try:
            result = subprocess.run([str(python), '-I', '-S', '-B', '-X', 'utf8', '-c', STARTUP_IMPORTS],
                                    cwd=output, env=env, capture_output=True, timeout=60, encoding='utf-8', errors='replace')
        except subprocess.TimeoutExpired as exc:
            raise ValueError('普通版启动导入检查超时') from exc
    if result.returncode or 'startup-ok' not in result.stdout.splitlines():
        raise ValueError(f'普通版启动导入检查失败（退出码 {result.returncode}）：\n{result.stderr.strip()}')


def stage(args, output):
    files = json.loads((TOOLS / 'ordinary_files.json').read_text(encoding='utf-8'))
    inputs = {name: checked(args.inputs, name, h) for name, h in INPUTS.items()}
    stage_sources(files['source'], output, args.version)
    python = output / 'python'
    from_archive(inputs['python-embed.zip'], python,
                 lambda rel: rel.endswith(('.exe', '.dll', '.pyd', '.zip')) or rel == 'LICENSE.txt')
    for rel, h in files['tk'].items():
        # The official embed archive ships without Tk. Tcl/Tk 9 embeds its scripts inside the DLLs.
        target = rel.removeprefix('Lib/').removeprefix('DLLs/')
        copy(checked(args.python, rel, h), python / target)
    (python / 'python315._pth').write_text('python315.zip\n.\n..\n', encoding='ascii')

    runtime = output / 'runtime'
    for part, pins in files['wheels'].items():
        wheels(args.runtime / part, runtime / part, pins)
    browser = args.runtime / 'vendor-browser'
    for _, rel in build_runtime_web.browser_files(browser, browser / 'node_modules', build_runtime_web.pins()):
        copy(plain_file(browser, rel), runtime / 'vendor-browser' / rel)
    for part in ('vendor-web', 'vendor-browser'):
        dest = runtime / part
        write_json(dest / 'PARTS.json', {'files': receipt(dest)})

    llama = runtime / 'llama-b10881-cpu'
    llama_files = {'llama-server.exe', 'llama-server-impl.dll', 'llama-common.dll', 'llama.dll', 'mtmd.dll',
                   'ggml.dll', 'ggml-base.dll', 'ggml-rpc.dll', 'libomp.dll', 'LICENSE-LLVM-OpenMP'}
    from_archive(inputs['llama-cpu.zip'], llama,
                 lambda name: name in llama_files or re.fullmatch(r'ggml-cpu-[a-z0-9]+\.dll', name))
    for name, digest in CRT.items():
        crt = checked(args.vc_crt, name, digest)
        copy(crt, llama / name)
        copy(crt, python / name)
    copy(inputs['llama-LICENSE.txt'], llama / 'LICENSE-llama.cpp.txt')
    models = runtime / 'models'
    check_pinned(args)
    if args.edition == 'offline':
        copy(checked(args.runtime, f'models/{MODEL}', MODEL_SHA), models / MODEL)
    else:
        # The online edition ships no weights: Setup fetches the pinned file, and the program can fetch it
        # again only to repair itself (memorynet/embed_model.py). This manifest records what the build expects.
        models.mkdir(parents=True, exist_ok=True)
        write_json(models / 'MODELS.json', {'edition': 'online', 'models': {MODEL: {'bytes': MODEL_BYTES,
                                                                                   'sha256': MODEL_SHA}},
                                            'fetched_by': 'setup', 'repair': 'memorynet/embed_model.py',
                                            'urls': list(MODEL_URLS)})
    for name in ('apache-2.0.txt', 'tcl-LICENSE.txt', 'tk-LICENSE.txt'):
        copy(inputs[name], output / 'licenses' / name)
    copy(plain_file(args.compiler.parent, 'license.txt'), output / 'licenses/inno-LICENSE.txt')


def compile_setup(args):
    output = args.output / '安装目录 Leswi'
    stage(args, output)
    check_startup(output)
    weights = sorted(output.rglob('*.gguf'))
    bundled = output / 'runtime/models' / MODEL
    if args.edition == 'online' and weights:
        raise ValueError(f'在线安装版不在包里带模型权重，却打包了：{weights[0]}')
    if args.edition == 'offline' and [path for path in weights] != [bundled]:
        raise ValueError(f'离线安装版应当只带一份已核对的记忆检索模型，实际是：{weights}')
    files = receipt(output)
    write_json(args.output / 'payload.json', {'edition': args.edition, 'files': files})
    print(f'程序文件 {len(files):,} 个，{sum(item[0] for item in files.values()):,} 字节。', flush=True)
    include, voice_include = (args.output / name for name in ('files.iss', 'voice.iss'))
    installer, model = (args.output / name for name in ('ordinary.iss', 'model-code.iss'))
    with include.open('w', encoding='utf-8-sig') as script:
        for rel in files:
            path = Path(rel)
            script.write(f'Source: "{output / path}"; DestDir: "{{app}}\\{path.parent}"; Flags: ignoreversion\n')
    installer.write_text((TOOLS / 'ordinary.iss').read_text(encoding='utf-8'), encoding='utf-8-sig')
    model.write_text((TOOLS / 'ordinary_model.iss').read_text(encoding='utf-8'), encoding='utf-8-sig')
    write_model_includes(args.output, args.edition)
    voice_files = json.loads((output / 'tools/ordinary_voice_files.json').read_text(encoding='utf-8'))
    with voice_include.open('w', encoding='ascii') as script:
        for name, (url, digest, _) in voice_files.items():
            script.write(f"  VoiceDownload.Add('{url}', '{PurePosixPath(name).name}', '{digest}');\n")
    voice_size = sum(size for _, _, size in voice_files.values()) / 10**9
    subprocess.run([str(args.compiler), '/Qp', f'/O{args.output}', f'/DPackageVersion={args.version}',
                    f'/DPayload={output}', f'/DFileList={include}', f'/DChineseMessages={args.inputs / "ChineseSimplified.isl"}',
                    f'/DVoiceDownloads={voice_include}', f'/DVoiceDownloadSize={voice_size:.2f}',
                    f'/DModelSetup={args.output / "model-setup.iss"}', f'/DModelSources={args.output / "model-sources.iss"}',
                    f'/DModelCode={model}', str(installer)], check=True, cwd=args.output)
    exe = args.output / f'Leswi-Setup-{args.version}-x64.exe'
    if args.edition == 'online':
        exe = exe.rename(exe.with_name(f'Leswi-Setup-{args.version}-online-x64.exe'))
        print('在线安装版安装器已重命名，安装界面里的名称不变。')
    info = [exe.stat().st_size, sha256(exe)]
    write_json(args.output / 'installer.json', {exe.name: info})
    print(f'{exe.name} {info[0]:,} 字节  SHA-256 {info[1]}')


def main():
    parser = argparse.ArgumentParser(description='用已核对的本地文件构建 Leswi 普通版 Windows 安装包。')
    parser.add_argument('--version', required=True, help='安装包版本，例如 0.1.280')
    parser.add_argument('--edition', choices=(*EDITIONS, *RENAMED), default='online',
                        help='online 在线安装版，安装时自动下载记忆检索模型（推荐）；'
                             'offline 离线安装版，模型内置在安装包里。两者装好后的功能完全一致。')
    for flag, desc in [('runtime', '共享运行库目录'), ('python', 'Python 3.15.1 x64 完整安装目录，用于取得 Tk'),
                       ('inputs', '官方压缩包和许可文件目录'), ('vc-crt', '可再分发的 x64 VC++ CRT DLL 目录'),
                       ('compiler', '便携 Inno Setup 的 ISCC.exe'), ('output', '新的构建目录')]:
        parser.add_argument(f'--{flag}', type=lambda value: Path(value).absolute(), required=True, help=desc)
    args = parser.parse_args()
    args.edition = RENAMED.get(args.edition, args.edition)
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', args.version):
        parser.error('版本需是三个用点分隔的数字。')
    try:
        args.output.mkdir(parents=True, exist_ok=False)
        compile_setup(args)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f'安装包构建失败：{exc}\n')


if __name__ == '__main__':
    main()
