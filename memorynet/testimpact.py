"""Conservative file-level selection. Unknown/shared changes always mean the whole suite."""
import hashlib
import pathlib

RULES = 2
FAKE_CLI_USERS = frozenset('''test_groupchat test_build test_attachments test_draw test_layers
 test_streaming test_gpt_tools test_usage_receipts test_worklog'''.split())
# These modules do not supply the yard renderer or its server-side model. New files are unknown.
ORDINARY = frozenset('''attachments chapters characters context drafts extract fileclaims groupchat handoff
hub input inbox login memory_cli memory_tools modes net news originals pipeline progress rounds search
session shell shell_protocol spaces stats tools web web_progress webshell worker writer'''.split())
YARD = frozenset('yard_bodies yard_layout yard_cache yardmotions web_yard'.split())
# These ordinary modules also exercise the yard HTTP/model boundary. Never omit their checks for a yard change.
BRIDGES = frozenset('''test_web test_home test_homecall test_homecall_acceptance test_homenet
 test_home_brake_acceptance test_home_do_and_wait test_home_memory test_home_one_call test_home_pause
 test_home_wake_chain'''.split())
IGNORED = frozenset({'__pycache__'})


def manifest(root):
    """Paths AND content, including additions/removals. No metadata shortcuts or symlink escapes."""
    root = pathlib.Path(root).resolve()
    result = {}
    for part in ('memorynet', 'tests', 'tools'):
        base = root / part
        if part == 'tools' and not base.exists():
            continue  # Tiny fixtures can omit auxiliary tools; real tool bytes are tracked when present.
        if base.is_symlink() or base.is_junction():
            raise ValueError('源码包含目录联接或链接，无法确定指纹。')
        if not base.is_dir():
            raise ValueError('源码或测试目录不完整。')
        for path in sorted(base.rglob('*')):
            rel = path.relative_to(root)
            if any(p in IGNORED for p in rel.parts) or path.suffix in ('.pyc', '.pyo'):
                continue
            if path.is_symlink() or path.is_junction():
                raise ValueError('源码包含目录联接或链接，无法确定指纹。')
            if path.is_file():
                result[rel.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def select(before, after, groups):
    """Return groups and an explainable plan. Neither this result nor its report authorizes publishing."""
    all_groups = list(groups)
    if not isinstance(before, dict) or not before or not isinstance(after, dict):
        return all_groups, {'scope': 'full', 'changed': [], 'reason': '没有可校验的改前清单，全跑。'}
    changed = sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))
    domains = set()
    # Shared CLI fixture only feeds ordinary tests; retain all nine consumers explicitly.
    fixture_changed = 'tests/fake_cli.py' in changed
    for path in changed:
        p = pathlib.PurePosixPath(path)
        # A new/deleted file can introduce/remove dependencies: do not infer its impact.
        if path not in before or path not in after:
            domains.add('shared')
        elif path.startswith('memorynet/webui/yard/'):
            domains.add('yard')
        elif path.startswith('memorynet/webui/') and p.name in {'app.js', 'progress.js', 'index.html', 'style.css', 'i18n.js'}:
            domains.add('ordinary')
        elif len(p.parts) == 2 and p.parts[0] == 'memorynet' and p.suffix == '.py':
            domains.add('ordinary' if p.stem in ORDINARY else 'yard' if p.stem in YARD else 'shared')
        elif path == 'tests/fake_cli.py':
            domains.add('ordinary')
        elif len(p.parts) == 2 and p.parts[0] == 'tests' and p.name.startswith('test_') and p.suffix == '.py':
            domains.add('yard' if p.stem.startswith('test_yard') else 'ordinary')
        else:
            domains.add('shared')
    scope = next(iter(domains)) if len(domains) == 1 and 'shared' not in domains else 'full'
    if not changed:
        scope = 'full'  # No changes is not permission to report a zero-test success.
    if scope == 'full':
        kept = all_groups
    elif scope == 'yard':
        kept = [g for g in all_groups if g[0].startswith('tests.test_yard') or g[0].split('.')[1] in BRIDGES]
    else:
        kept = [g for g in all_groups if not g[0].startswith('tests.test_yard')]
    plan = {'scope': scope, 'changed': changed, 'rules': RULES,
            'dependencies': sorted(FAKE_CLI_USERS) if fixture_changed else [],
            'reason': '未知、共用、混合或无改动：全跑。' if scope == 'full' else
                      '只跑普通组。' if scope == 'ordinary' else '只跑院子组和院子网页接口的边界检查。',
            'omitted': [g for g in all_groups if g not in kept]}
    return kept, plan
