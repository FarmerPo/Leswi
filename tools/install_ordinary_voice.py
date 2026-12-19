"""Activate the verified optional voice runtime after Windows setup downloads it."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile


def install(downloads, target):
    files = json.loads(Path(__file__).with_name('ordinary_voice_files.json').read_text(encoding='utf-8'))
    if any(path.is_symlink() or path.is_junction() for path in (target, *target.parents)):
        raise ValueError('Voice installation path contains a link')
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        pending = Path(folder) / 'runtime'
        engine = pending / 'engine'
        python = pending / 'python'
        bin_dir = engine / 'qwen3_tts_gguf' / 'inference' / 'bin'
        ready = ['python/python.exe', 'engine/qwen3_tts_gguf/inference/__init__.py',
                 'engine/qwen3_tts_gguf/inference/bin/llama.dll']
        for name, (_, digest, size) in files.items():
            path = Path(name)
            downloaded = downloads / path.name
            with downloaded.open('rb') as stream:
                if downloaded.stat().st_size != size or hashlib.file_digest(stream, 'sha256').hexdigest() != digest:
                    raise ValueError(f'Invalid download: {name}')
            if path.parts[0] == 'model-base-small':
                dest = engine / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(downloaded, dest)
                ready.append(f'engine/{name}')
                continue
            with zipfile.ZipFile(downloaded) as archive:
                if name.startswith('python-'):
                    archive.extractall(python)
                elif name == 'qwen-engine.zip':
                    for member in archive.infolist():
                        source = Path(member.filename)
                        relative = Path(*source.parts[1:])
                        if not member.is_dir() and (relative.parts[0] == 'qwen3_tts_gguf' or relative == Path('LICENSE')):
                            dest = engine / relative
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            with archive.open(member) as src, dest.open('wb') as dst:
                                shutil.copyfileobj(src, dst)
                elif name.startswith('llama-'):
                    archive.extractall(bin_dir, [n for n in archive.namelist()
                                                 if Path(n).name == n and n.endswith(('.dll', 'LICENSE-LLVM-OpenMP'))])
                else:
                    archive.extractall(python / 'packages', [n for n in archive.namelist()
                                                            if not Path(n).parts[0].endswith('.data')])

        (python / 'python313._pth').write_text('python313.zip\n.\npackages\n../engine\n', encoding='ascii')
        for name in ('msvcp140.dll', 'vcruntime140.dll', 'vcruntime140_1.dll'):
            shutil.copyfile(Path(sys.executable).with_name(name), python / name)
        subprocess.run([python / 'python.exe', '-B', '-c',
                        'import onnxruntime, soundfile; from qwen3_tts_gguf.inference import TTSEngine, llama; '
                        'assert "CPUExecutionProvider" in onnxruntime.get_available_providers()'],
                       cwd=pending, check=True, timeout=60)
        if not all((pending / name).is_file() for name in ready):
            raise ValueError('Voice runtime is incomplete')
        (pending / 'ready.txt').write_text('\n'.join(ready) + '\n', encoding='ascii')

        previous = Path(folder) / 'previous'
        if target.exists():
            target.rename(previous)
        try:
            os.replace(pending, target)
        except OSError:
            if previous.exists():
                previous.rename(target)
            raise


if __name__ == '__main__':
    install(*(Path(arg) for arg in sys.argv[1:]))
