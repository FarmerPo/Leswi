"""Watching the AIs for updates, and repairing Leswi when an update breaks it (user decision 2026-10-27).

1. Watch: the version of the Codex and Claude command-line tools, and the model each member last answered with.
2. When something changed: a small health check of the changed member (a short message, and a picture).
3. Broken: on the user's own development computer (Leswi's source is there), another member is sent at once to
   adapt Leswi's source; the change goes through the normal release (all tests on a copy, roll back if the new
   version will not open); the user is told. Not broken: the user is only told. Only what broke is fixed; no
   features are added. Elsewhere (no source): the user is told to wait for an update.
An unchanged first look only records what is there; automatic tool updates use the same health checks.
"""
from concurrent.futures import Future
import json
import os
import pathlib
import re
import struct
import subprocess
import threading
import time
import zlib
from urllib.error import HTTPError
import urllib.request

from . import release
from .accounting import Accounting
from .connectors import child_env, cli_args, resolve
from .paths import ORDINARY, data_dir

CHECK_EVERY = 6 * 3600
APP_UPDATE_REPO = 'FarmerPo/Leswi'
APP_UPDATE_API = 'https://api.github.com/repos'
APP_VERSION = r'[0-9]+\.[0-9]+\.[0-9]+'


class _NoUpdateRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


class AppUpdates:
    """One ordinary-edition release check shared by the timer and any waiting settings requests."""

    def __init__(self, running):
        self.running = running
        self._lock = threading.Lock()
        self._pending = None
        self._available = ('', '')

    @property
    def available(self):
        return self._available[0]

    def download_page(self, version):
        latest, url = self._available
        if not url or latest != version:
            raise ValueError('请重新检查 Leswi 更新。')
        return url

    def start(self):
        with self._lock:
            if self._pending is None:
                self._pending = Future()
                threading.Thread(target=self._run, args=(self._pending,), daemon=True).start()
            return self._pending

    def check(self):
        try:
            return self.start().result(timeout=8)
        except TimeoutError:
            return {'state': 'failed'}

    def _run(self, pending):
        try:
            result = self._check_release()
        except Exception:
            result = {'state': 'failed'}
        with self._lock:
            pending.set_result(result)
            self._pending = None

    def _check_release(self):
        repo = APP_UPDATE_REPO
        if not repo:
            return {'state': 'unconfigured'}
        if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+', repo)
                or repo.split('/')[1] in ('.', '..') or not re.fullmatch(APP_VERSION, self.running)):
            return {'state': 'failed'}
        request = urllib.request.Request(f'{APP_UPDATE_API}/{repo}/releases/latest',
                                         headers={'User-Agent': 'Leswi', 'Accept': 'application/vnd.github+json'})
        opener = urllib.request.build_opener(_NoUpdateRedirect())
        try:
            with opener.open(request, timeout=5) as response:
                raw = response.read(1024 * 1024 + 1)
        except HTTPError as error:
            error.close()
            return {'state': 'failed'}
        data = json.loads(raw) if len(raw) <= 1024 * 1024 else None
        if not isinstance(data, dict) or data.get('draft') is not False or data.get('prerelease') is not False:
            return {'state': 'failed'}
        tag = data.get('tag_name')
        if not isinstance(tag, str) or not re.fullmatch('v?' + APP_VERSION, tag):
            return {'state': 'failed'}
        version = tag.removeprefix('v')
        if release._key(version) <= release._key(self.running):
            self._available = ('', '')
            return {'state': 'current'}
        # The release tag identifies a page in the configured repo. Never use a URL from the response.
        self._available = (version, f'https://github.com/{repo}/releases/tag/{tag}')
        return {'state': 'available', 'version': version}


def schedule_updates(root, watch_once, app_updates):
    def check():
        threading.Thread(target=watch_once, daemon=True).start()
        if app_updates is not None:
            app_updates.start()
        root.after(CHECK_EVERY * 1000, check)
    root.after(30 * 1000, check)


def _png(rgb=(255, 128, 0), size=48):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    row = b'\x00' + bytes(rgb) * size
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(row * size)) + chunk(b'IEND', b''))


ORANGE = _png()


def tool_version(provider, exe=None):
    exe = exe or resolve(provider)
    if not exe:
        return None
    try:
        r = subprocess.run(cli_args(exe, ['--version'], stdin=False), capture_output=True, timeout=60, env=child_env(),
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        found = re.search(r'\d+\.\d+(?:\.\d+)*', r.stdout.decode('utf-8', 'replace'))
        return found.group(0) if found else None
    except Exception:
        return None


def update_codex(connector):
    """Use the official updater only for the standard standalone install we actually launch."""
    from .connectors import _kill
    exe = pathlib.Path(connector.executable()).absolute()
    local = os.environ.get('LOCALAPPDATA')
    if not local or exe != pathlib.Path(local) / 'Programs/OpenAI/Codex/bin/codex.exe' or not exe.parent.is_junction():
        return {'state': 'unsupported'}
    old = tool_version('codex', str(exe))
    if not old:
        raise ValueError('无法读取版本号')
    request = urllib.request.Request('https://api.github.com/repos/openai/codex/releases/latest',
                                     headers={'User-Agent': 'Leswi', 'Accept': 'application/vnd.github+json'})
    with urllib.request.urlopen(request, timeout=30) as response:
        tag = json.load(response)['tag_name']
    if not re.fullmatch(r'rust-v\d+\.\d+\.\d+', tag):
        raise ValueError('无法确认正式版本')
    latest = tag.removeprefix('rust-v')
    if tuple(map(int, old.split('.'))) >= tuple(map(int, latest.split('.'))):
        return {'state': 'current'}
    env = child_env()
    # Do not inherit another CLI launcher's package-manager or installer target.
    for key in list(env):
        if key.startswith(('CODEX_MANAGED_BY_', 'CODEX_INSTALL_')):
            env.pop(key)
    env['CODEX_NON_INTERACTIVE'] = '1'
    env['CODEX_RELEASE'] = latest
    env['CODEX_INSTALL_DIR'] = str(exe.parent)
    proc = subprocess.Popen([str(exe), 'update'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, env=env, cwd=exe.parent,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        code = proc.wait(timeout=600)
    except subprocess.TimeoutExpired:
        _kill(proc)  # The updater starts a child installer; end the whole tree on timeout.
        raise
    new = tool_version('codex', str(exe))
    if code or new != latest:
        raise RuntimeError('更新后版本核对失败')
    return {'state': 'updated', 'old': old, 'new': new}


def dev_source():
    """Leswi's source folder if this is the developer's computer, else None."""
    from .paths import SOURCE
    if release.is_source(SOURCE):
        return pathlib.Path(SOURCE)
    manifest = pathlib.Path(__file__).resolve().parents[1] / 'manifest.json'  # a published version records its source
    try:
        source = pathlib.Path(json.loads(manifest.read_text(encoding='utf-8'))['source'])
        return source if release.is_source(source) else None
    except Exception:
        return None


class Watcher:
    def __init__(self, chat, state_file=None, source=dev_source, publish=release.publish, versions=None):
        self.chat = chat
        self.state_file = pathlib.Path(state_file or data_dir() / 'watch.json')
        self.source, self.publish, self.versions = source, publish, versions

    def _load(self):
        try:
            return json.loads(self.state_file.read_text(encoding='utf-8'))
        except Exception:
            return {}

    def _save(self, state):
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding='utf-8')

    def notice(self, text):
        self.chat.on_event('notice', {'text': text})

    def snapshot(self):
        now = {}
        for m, connector in getattr(self.chat, 'work_members', self.chat.members).items():  # companions borrow these models
            provider = getattr(connector, 'provider', m)
            entry = {}
            if provider in ('codex', 'claude'):
                try:
                    entry['tool'] = (self.versions(provider) if self.versions else
                                     tool_version(provider, connector.executable() if hasattr(connector, 'executable') else None))
                except RuntimeError:
                    entry['tool'] = None
            model = getattr(connector, 'last_model', None)
            if model:
                entry['model'] = model
            now[m] = entry
        return now

    def update_tools(self):
        from .connectors import CLIConnector
        members = getattr(self.chat, 'work_members', self.chat.members)
        codex = {m: c for m, c in members.items() if isinstance(c, CLIConnector) and c.provider == 'codex'}
        if not codex:
            return {}
        all_rooms = getattr(self.chat, 'open_rooms', None)
        rooms = all_rooms() if all_rooms else [r for r in (self.chat, getattr(self.chat, 'sibling', None)) if r]
        if any(r.busy_members() for r in rooms):
            self.notice('成员正在忙，Codex 工具更新留到下次检查，不打断这次对话。')
            return {m: {'state': 'busy'} for m in codex}
        results = {}
        for m, connector in codex.items():
            try:
                result = update_codex(connector)
            except Exception:
                result = {'state': 'failed'}
            results[m] = result
            if result['state'] == 'updated':
                for room in rooms:
                    getattr(room, 'model_options', {}).pop(m, None)
                    efforts = getattr(room, 'home_efforts', {})
                    for key in list(efforts):
                        if key[0] == m:
                            efforts.pop(key, None)
                self.notice(f"Codex 工具已自动更新：{result['old']} → {result['new']}。重新打开模型列表即可查看新选项。")
            elif result['state'] == 'failed':
                self.notice('Codex 工具这次没能确认更新成功，下次检查会重试。')
            elif result['state'] == 'unsupported':
                self.notice('当前使用的 Codex 不是标准独立安装，暂时无法自动更新；没有改动其他安装。')
        return results

    def check(self):
        """One look. Returns {'changes': {member: [(what, old, new)]}, 'broken': {...}, 'fixed': ...}."""
        before, now = self._load(), self.snapshot()
        updates = self.update_tools()
        if any(u['state'] == 'updated' for u in updates.values()):
            # The first automatic update needs a pre-update baseline too.
            for m, entry in now.items():
                before.setdefault(m, entry)
            now = self.snapshot()
        changes = {}
        for m, entry in now.items():
            old = before.get(m, {})
            for what, value in entry.items():
                if value and old.get(what) and old[what] != value:
                    changes.setdefault(m, []).append((what, old[what], value))
        merged = {m: dict(before.get(m, {}), **{k: v for k, v in e.items() if v}) for m, e in now.items()}
        result = {'changes': changes, 'broken': {}, 'fixed': None, 'updates': updates}
        for m, found in changes.items():  # a new model: the handover starts even before her next answer (versions.py)
            for what, _old, new in found:
                if what == 'model' and hasattr(self.chat, 'note_model'):
                    self.chat.note_model(m, new)
        if changes:
            for m in changes:
                failures = self.health(m)
                if failures:
                    result['broken'][m] = failures
            for m in changes:
                if m not in result['broken']:
                    self.notice(f"{self.chat.label(m)} 有更新（" + '，'.join(f"{'工具' if w == 'tool' else '模型'} {a} → {b}" for w, a, b in changes[m])
                                + '），体检正常。')
            if result['broken']:
                result['fixed'] = self.repair(changes, result['broken'])
        self._save(merged)
        return result

    def _send(self, connector, member, kind, prompt, **options):
        try:
            net = getattr(self.chat, 'net', None)
            account = Accounting(net, member, kind) if net is not None else None
        except Exception:
            account = None  # Accounting setup must never block a health check or an emergency repair.
        if account is None:
            return connector.send(prompt, **options)
        return account.send(connector, prompt, **options)

    def health(self, member):
        """A short message and a picture; returns what failed (with the tool's own error), empty when fine."""
        connector, failures = getattr(self.chat, 'work_members', self.chat.members)[member], []
        try:
            if '在' not in self._send(connector, member, 'chat', '这是一次连接检查，只回复两个字：在的'):
                failures.append('短消息：回复不对')
        except Exception as exc:
            failures.append('短消息：' + str(exc)[:800])
        try:
            said = self._send(connector, member, 'chat', '这是一次连接检查。这张图是什么颜色？只回答颜色。', images=[('check.png', ORANGE, 'png')])
            if not re.search('橙|橘|orange', said, re.I):
                failures.append('看图：回答不对（' + said[:60] + '）')
        except Exception as exc:
            failures.append('看图：' + str(exc)[:800])
        return failures

    def repair(self, changes, broken):
        names = '、'.join(self.chat.label(m) for m in broken)
        if ORDINARY:
            self.notice(f'{names} 更新以后连不上了，请等 Leswi 的新版本。')
            return {'ok': False, 'stage': 'disabled'}
        source = self.source()
        if not source:
            self.notice(f'{names} 更新以后连不上了。这台电脑上没有 Leswi 的源码，修不了，请等 Leswi 的新版本。')
            return {'ok': False, 'stage': 'no_source'}
        fixer = next((m for m in ('codex', 'claude') if m in self.chat.members and m not in broken
                      and getattr(self.chat.members[m], 'can_change_files', False)), None)
        if not fixer:
            self.notice(f'{names} 更新以后连不上了，能改代码的成员也都出了问题，这次没法自动修。')
            return {'ok': False, 'stage': 'no_fixer'}
        # User decision 2026-11-02: the repair is held back too while a change round was left half done in the source
        # (its publish would carry the half-written files); the fix would only be rolled back after the tests.
        half = release.unfinished(source=source)
        if half:
            self.notice(f'{names} 更新以后连不上了，但源码里有改到一半的改动，发布被挡着，这次没有自动修：'
                        + release.unfinished_text(half) + '处理完后可以叫成员来修连接。')
            return {'ok': False, 'stage': 'unfinished'}
        self.notice(f'{names} 更新以后连不上了，已经让 {self.chat.label(fixer)} 去改 Leswi 的源码，改好测试通过后会自动发布新版本。')
        details = '\n'.join(f"- {self.chat.label(m)}：" + '，'.join(f"{'命令行工具' if w == 'tool' else '模型'}从 {a} 变成了 {b}" for w, a, b in changes.get(m, []))
                            + '\n  失败的检查：\n' + '\n'.join('    ' + f for f in broken[m]) for m in broken)
        prompt = ('[自动适配] 你在 Leswi（用户的 AI 群聊软件）里。它的源码就是当前文件夹。下面这些成员的工具或模型更新以后，连接检查失败了：\n'
                  + details + '\n'
                  '请只修改 memorynet 里和连接这些工具有关的代码（多半在 connectors.py），让它们重新能用，例如适配新的参数或输出格式。'
                  '不要加新功能，不要改别的部分，界面和提示文字保持中文。'
                  '改完只运行和改动有关的测试（tests 里用到你改的模块的那几个文件，'
                  '例如改了 connectors.py 就运行 python -m unittest tests.test_model_choices tests.test_streaming tests.test_power），'
                  '这些通过就算完成；全部测试（python -m unittest discover -s tests）由发布步骤来跑，不用你跑。'
                  '最后用中文简短报告改了什么、跑了哪些测试和结果。')
        from .checkpoint import Shadow, diff, scan
        shadow = Shadow(source)
        before = shadow.snapshot('自动适配前') if shadow.available else scan(source)
        started = time.time()
        try:
            connector = self.chat.members[fixer]
            report = self._send(connector, fixer, 'build', prompt, project=str(source))
        except Exception as exc:
            # 2026-11-02: what she changed before failing was left half done in the source, and the next publish
            # would carry it. Undone like a repair whose tests failed.
            undone = False
            if shadow.available:
                try:
                    shadow.rollback(before, shadow.snapshot('自动适配中断'))
                    undone = True
                except Exception:
                    pass
            self.notice(f'{self.chat.label(fixer)} 没能改完：{str(exc)[:300]}'
                        + ('。改到一半的代码已经退回。' if undone else ''))
            return {'ok': False, 'stage': 'fixer', 'detail': str(exc)}
        after = shadow.snapshot('自动适配后') if shadow.available else None
        changed = shadow.changes(before, after) if shadow.available else diff(before, scan(source))
        if not any(changed.values()):
            self.notice(f'{self.chat.label(fixer)} 看过了，但没有改任何文件：{report.strip()[:300]}')
            return {'ok': False, 'stage': 'nothing_changed', 'report': report}
        published = self.publish(source=source, note=f'自动适配：{names} 更新后的连接问题（{self.chat.label(fixer)} 修改，用时 {round((time.time() - started) / 60)} 分钟）')
        if published.get('ok'):
            self.notice(f"修好了：{self.chat.label(fixer)} 改了 " + '、'.join(sum(changed.values(), [])[:8])
                        + f"，全部测试通过，新版本 {published['version']} 已准备好，重新打开 Leswi 就换上。")
        else:
            undone = False
            if shadow.available:  # the source must not stay half changed
                try:
                    shadow.rollback(before, after)
                    undone = True
                except Exception:
                    pass
            self.notice(f'{self.chat.label(fixer)} 改了代码，但新版本没有通过测试，没有发布，现在用的版本不受影响。'
                        + ('源码里的这次改动已经退回。' if undone else '源码里的改动还在，需要看一下。'))
        return dict(published, report=report, changed=changed, fixer=fixer)
