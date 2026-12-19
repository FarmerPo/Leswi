"""Copy the source of a new version into the public repository github.com/FarmerPo/Leswi.

User decision 2026-12-19: every new version also goes to the public repository. Only the program, its tests
and the build tools go there; the repository keeps its own LICENSE, NOTICE, README and website files, and
nothing here touches them. Internal notes (起点/, scratch/, reports, retired tests, member handover notes)
stay out.

    python tools/sync_opensource.py 0.1.299            # copy, check and commit; shows what changed
    python tools/sync_opensource.py 0.1.299 --push     # the same, then push (this publishes it)
"""
import argparse
import filecmp
import hashlib
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys


TOOLS = Path(__file__).resolve().parent
SOURCE = TOOLS.parent
REPO = SOURCE / 'scratch' / 'opensource-1219' / 'Leswi'
REMOTE = 'https://github.com/FarmerPo/Leswi.git'
FOLDERS = ('memorynet', 'tests', 'tools')
FILES = ('START_MemoryNet.cmd', 'preview_ui.py')
LEFT_OUT = (
    'tests/retired',
    'tools/persona_eval/reports',
    'tools/发布入口修复.md',
    'memorynet/webui/yard/说明',
    'memorynet/webui/yard/院子交接说明（给成员）.md',
    'memorynet/webui/yard/动作检查器试演记录.md',
)
JUNK = ('__pycache__', '.pytest_cache')
JUNK_SUFFIXES = ('.pyc', '.pyo')
# Things that must never be published. The motion data was CC BY-NC and was taken out on 2026-12-19.
FORBIDDEN_NAMES = ('bandai_clips.json',)
SECRETS = (
    re.compile(rb'sk-(?:ant-|proj-)?[A-Za-z0-9_-]{32,}'),
    re.compile(rb'gh[pousr]_[A-Za-z0-9]{36,}'),
    re.compile(rb'github_pat_[A-Za-z0-9_]{40,}'),
    re.compile(rb'AKIA[0-9A-Z]{16}'),
    # A real key has a long body; tests/test_secret_scrub.py carries a short fake one on purpose.
    re.compile(rb'-----BEGIN [A-Z ]*PRIVATE KEY-----\s*[A-Za-z0-9+/=\s]{200,}'),
)
EMAIL = re.compile(rb'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}')
# SHA-256 of the owner's email in lower case, so the address itself is not written into public code.
PRIVATE_EMAILS = {'e5f657ae19cbe9fa9f5eac97af4512bfc0a7b3a28f6679b51a601db6d0ad312a'}


def private_email(data):
    return any(hashlib.sha256(found.lower()).hexdigest() in PRIVATE_EMAILS for found in EMAIL.findall(data))


def left_out(rel):
    text = rel.as_posix()
    if any(part in JUNK for part in rel.parts) or text.endswith(JUNK_SUFFIXES):
        return True
    return any(text == item or text.startswith(item + '/') for item in LEFT_OUT)


def wanted(source=SOURCE):
    found = {}
    for folder in FOLDERS:
        for path in sorted((source / folder).rglob('*')):
            rel = PurePosixPath(path.relative_to(source).as_posix())
            if path.is_file() and not left_out(rel):
                found[rel] = path
    for name in FILES:
        found[PurePosixPath(name)] = source / name
    return found


def check(files):
    problems = []
    for rel, path in files.items():
        if rel.name in FORBIDDEN_NAMES:
            problems.append(f'{rel}: not allowed in the public repository')
            continue
        data = path.read_bytes()
        for pattern in SECRETS:
            if pattern.search(data):
                problems.append(f'{rel}: looks like a key ({pattern.pattern[:24]!r})')
        if private_email(data):
            problems.append(f"{rel}: has the owner's email address")
    return problems


def git(repo, *args, capture=True):
    result = subprocess.run(['git', '-c', 'core.quotepath=false', *args], cwd=repo, text=True,
                            encoding='utf-8', capture_output=capture)
    if result.returncode:
        raise SystemExit(f'git {" ".join(args)} failed:\n{result.stdout}{result.stderr}')
    return result.stdout


def mirror(files, repo):
    copied, removed = [], []
    for rel, path in files.items():
        target = repo / rel
        if target.is_file() and filecmp.cmp(path, target, shallow=False):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        copied.append(rel)
    tracked = git(repo, 'ls-files', '-z', *FOLDERS, *FILES).split('\0')
    for text in filter(None, tracked):
        rel = PurePosixPath(text)
        if rel not in files:
            (repo / rel).unlink(missing_ok=True)
            removed.append(rel)
    for folder in FOLDERS:
        for path in sorted((repo / folder).rglob('*'), reverse=True):
            if path.is_dir() and not any(path.iterdir()):
                path.rmdir()
    return copied, removed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('version', help='the version being published, e.g. 0.1.299')
    parser.add_argument('--repo', type=Path, default=REPO, help='local clone of the public repository')
    parser.add_argument('--push', action='store_true', help='push after committing (publishes the source)')
    args = parser.parse_args(argv)
    if not re.fullmatch(r'\d+\.\d+\.\d+', args.version):
        raise SystemExit(f'not a version: {args.version}')
    repo = args.repo.resolve()
    if not (repo / '.git').exists():
        repo.parent.mkdir(parents=True, exist_ok=True)
        git(repo.parent, 'clone', REMOTE, repo.name)
    if git(repo, 'status', '--porcelain').strip():
        raise SystemExit(f'{repo} has uncommitted changes; look at them first')
    git(repo, 'fetch', 'origin')
    git(repo, 'merge', '--ff-only', 'origin/main')

    files = wanted()
    problems = check(files)
    if problems:
        raise SystemExit('stopped, nothing copied:\n' + '\n'.join(problems))
    copied, removed = mirror(files, repo)
    if not copied and not removed:
        print(f'public repository already has the source of {args.version}; nothing to commit')
        return 0
    git(repo, 'add', '-A', *FOLDERS, *FILES)
    # Same author as the commits already there (FarmerPo with the GitHub no-reply address).
    name, email = git(repo, 'log', '-1', '--format=%an%n%ae').splitlines()
    git(repo, '-c', f'user.name={name}', '-c', f'user.email={email}', 'commit', '-m', f'Leswi {args.version}')
    print(f'committed Leswi {args.version}: {len(copied)} files changed or added, {len(removed)} removed')
    for rel in copied[:40]:
        print('  +', rel)
    for rel in removed[:40]:
        print('  -', rel)
    if args.push:
        git(repo, 'push', 'origin', 'HEAD:main')
        print('pushed to', REMOTE)
    else:
        print('not pushed; run again with --push, or `git push` in', repo)
    return 0


if __name__ == '__main__':
    sys.exit(main())
