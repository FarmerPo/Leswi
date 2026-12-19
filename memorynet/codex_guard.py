"""Project shell checks for the native connectors and Codex's pre-execution bridge."""
import json
import os
import pathlib
import re
import secrets
import shlex
import subprocess
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


_LITERAL = r"'[^'‘’\r\n]+'"
_PS_LITERAL = rf"""(?:{_LITERAL}|"[^"\x60$“”\r\n]+")"""
_CONTENT_OPTION = r'(?:-Raw|-Encoding[ \t]+UTF8|-(?:TotalCount|Tail)[ \t]+[0-9]{1,19})'
_PS_READ = re.compile(rf'(?P<tool>Get-Content|Get-Item|Get-ChildItem)'
                      rf'(?P<before>(?:[ \t]+{_CONTENT_OPTION}){{0,3}})'
                      rf'[ \t]+-LiteralPath[ \t]+(?P<path>{_PS_LITERAL})'
                      rf'(?P<after>(?:[ \t]+{_CONTENT_OPTION}){{0,3}})', re.I)
_RG_PATH = rf"(?:{_LITERAL}|(?!-)(?:[A-Za-z]:)?[\w./\\-]+)"
_RG_READ = re.compile(rf"(?i:rg(?:\.exe)?)(?P<flags>(?:[ \t]+(?:--no-config|-n|-i|-F|-e))+)"
                      rf"[ \t]+(?P<pattern>{_LITERAL})(?:[ \t]+--)?(?P<paths>(?:[ \t]+{_RG_PATH})+)")
_UNITTEST = re.compile(r'(?:python(?:\.exe)?|py(?:\.exe)?)[ \t]+(?:-B[ \t]+)?-m[ \t]+unittest'
                       r'(?P<args>(?:[ \t]+(?:-v|tests\.test_[a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)*))+)', re.I)
_PS_UNITTEST = re.compile(rf"""(?:cd[ \t]+(?P<folder>{_LITERAL}|"[^"\r\n]+"|[^ \t;\r\n]+)[ \t]*;[ \t]*)?"""
                          rf'{_UNITTEST.pattern}(?:[ \t]+2>&1[ \t]*\|[ \t]*Select-Object'
                          r'[ \t]+-Last[ \t]+(?P<tail>[1-9][0-9]{0,3}))?', re.I)
_DESKTOP_PATH = r"\[Environment\]::GetFolderPath\('Desktop(?:Directory)?'\)"
_DESKTOP_CHECK = re.compile(
    rf"{_DESKTOP_PATH}|\$(?P<var>[a-z][a-z0-9_]*)\s*=\s*{_DESKTOP_PATH}"
    r"\s*;\s*(?:\$(?P=var)\s*;\s*)?Test-Path\s+\(Join-Path\s+\$(?P=var)\s+'[^'‘’\r\n]+'\)", re.I)
_PATH_CHECK = re.compile(r"(?:Test-Path|Get-Item)\s+-LiteralPath\s+'([^'‘’\r\n]+)'", re.I)
_LOG_MB = r"@\{N='MB';E=\{(?:\[math\]::Round\(\$_\.Length/1MB,1\)|\[int\]\(\$_\.Length/1MB\))\}\}"
_CLAUDE_LOG_LIST = re.compile(
    rf"""Get-ChildItem[ \t]+(?:-LiteralPath[ \t]+)?(?P<quote>['"])(?P<folder>[^'"‘’“”\r\n]+)(?P=quote)
    [ \t]+-Recurse[ \t]+-Filter[ \t]+(?:\*\.jsonl|'\*\.jsonl'|"\*\.jsonl")
    [ \t]*\|[ \t]*Where-Object[ \t]+Length[ \t]+-gt[ \t]+(?P<minimum>[0-9]{{1,8}}(?:MB|GB))
    (?P<sort>[ \t]*\|[ \t]*Sort-Object[ \t]+Length[ \t]+-Descending)?
    [ \t]*\|[ \t]*Select-Object[ \t]+(?:FullName,[ \t]*{_LOG_MB}|{_LOG_MB},[ \t]*FullName)
    (?P<table>[ \t]*\|[ \t]*Format-Table[ \t]+-AutoSize[ \t]+-Wrap)?""", re.I | re.X)


def literal_local_path(value):
    if not isinstance(value, str):
        return None
    path = pathlib.Path(value)
    if (not path.is_absolute() or path.parent == path or any(
            any(c in part for c in ':*?[]\x00\r\n') or part in ('.', '..')
            or (os.name == 'nt' and os.path.isreserved(part)) for part in path.parts[1:])
            or (os.name == 'nt' and not re.fullmatch(r'[a-z]:', path.drive, re.I))):
        return None
    return path


def _project_shell(tool, command, folder):
    if tool == 'Bash':
        return f'cd -- {shlex.quote(folder.as_posix())} && (\n{command}\n)'
    return f'Set-Location -LiteralPath {_ps_quote(folder)} -ErrorAction Stop;\n{command}'


def _ps_quote(word):
    return "'" + re.sub(r"['‘’]", lambda match: match[0] * 2, str(word)) + "'"


def _shell_command(tool, argv, folder=None):
    argv = [pathlib.Path(argv[0]).as_posix(), *argv[1:]]
    if tool == 'Bash':
        return (f'cd -- {shlex.quote(folder.as_posix())} && ' if folder else '') + shlex.join(argv)
    command = '& ' + ' '.join(map(_ps_quote, argv))
    return f'Set-Location -LiteralPath {_ps_quote(folder)} -ErrorAction Stop; {command}' if folder else command


def _claude_log_list(command):
    """Inventory the default Claude transcript folder without running the proposed script."""
    if not (match := _CLAUDE_LOG_LIST.fullmatch(command)):
        return ''
    try:
        projects = pathlib.Path.home().resolve() / '.claude' / 'projects'
        value = match['folder']
        home_relative = (match['quote'] == '"' and
                         re.fullmatch(r'\$env:USERPROFILE[\\/]\.claude[\\/]projects[\\/]?', value, re.I))
        folder = projects if home_relative else literal_local_path(value)
        if not folder or folder.resolve() != projects:
            return ''
    except (OSError, RuntimeError, ValueError):
        return ''
    result = (rf"Microsoft.PowerShell.Management\Get-ChildItem -LiteralPath {_ps_quote(projects)} -File -Recurse -Filter '*.jsonl'"
              rf" | Microsoft.PowerShell.Core\Where-Object Length -gt {match['minimum']}")
    if match['sort']:
        result += r' | Microsoft.PowerShell.Utility\Sort-Object Length -Descending'
    result += r" | Microsoft.PowerShell.Utility\Select-Object FullName, @{N='MB';E={[math]::Round($_.Length/1MB,1)}}"
    if match['table']:
        result += r' | Microsoft.PowerShell.Utility\Format-Table -AutoSize -Wrap'
    return result


def claude_command(tool, inputs, root, *, cwd, attachments, before_change, maximum, stopped, managed=False):
    """Keep known reads read-only and reuse the project gate for commands that can have side effects."""
    from . import gpt_tools

    if not isinstance(command := inputs.get('command'), str) or not (command := command.strip()):
        return '缺少要运行的命令。', ''
    if project_read(command, root, cwd=cwd, attachments=attachments):
        return '', ''
    if tool == 'PowerShell':
        if listing := _claude_log_list(command):
            return ('已停止。', '') if stopped() else ('', listing)
        check = _PATH_CHECK.fullmatch(command)
        if command.casefold() == 'get-location' or _DESKTOP_CHECK.fullmatch(command) or (check and literal_local_path(check[1])):
            return '', ''
    if not root:
        return '请先选择本轮工作的项目。', ''
    if git := gpt_tools.git_read_args(command):
        try:
            argv = gpt_tools.git_read_argv(pathlib.Path(root).resolve(), git)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return (str(exc) if isinstance(exc, ValueError) else 'Git 查询没能启动。'), ''
        return ('已停止。', '') if stopped() else ('', _shell_command(tool, argv))
    if re.fullmatch(r'python(?:\.exe)?[ \t]+(?:--version|-V)', command, re.I):
        python = pathlib.Path(sys.executable)
        if python.name.casefold() == 'pythonw.exe':
            python = python.with_name('python.exe')
        return ('已停止。', '') if stopped() else ('', _shell_command(tool, [str(python), '--version']))
    pattern = _PS_UNITTEST if tool == 'PowerShell' else _UNITTEST
    if (test := pattern.fullmatch(command)) and any(arg.lower().startswith('tests.test_') for arg in test['args'].split()):
        args = test['args'].split()
        folder = pathlib.Path(root).resolve()
        parts = test.groupdict()
        if path := parts.get('folder'):
            requested = pathlib.Path(path.strip("\"'"))
            try:
                if not requested.is_absolute() or requested.resolve() != folder:
                    return '请在本轮选定的项目目录运行测试。验收其他副本时，先在「项目」中添加该副本，再用 run_project_tests 的 project 指定它。', ''
            except (OSError, ValueError, RuntimeError):
                return '无法核对测试所在的项目目录。', ''
        if inputs.get('run_in_background') and not managed:
            return '本次会话无法跟踪后台测试，请在前台运行。', ''
        if reason := before_change():
            return reason, ''
        python = pathlib.Path(sys.executable)
        if python.name.casefold() == 'pythonw.exe':
            python = python.with_name('python.exe')
        run = _shell_command(tool, [str(python), '-B', '-m', 'unittest', *args], folder)
        if tail := parts.get('tail'):
            run += f' 2>&1 | ForEach-Object {{ $_.ToString() }} | Select-Object -Last {tail}; exit $LASTEXITCODE'
        return '', run
    if not maximum():
        return '这条命令无法核对写入范围。查看文件请用只读工具；改名、运行脚本等操作请先申请开工。', ''
    if inputs.get('run_in_background') and not managed:
        return '本次会话无法跟踪后台命令，请在前台运行。', ''
    if reason := before_change():
        return reason, ''
    return '', _project_shell(tool, command, pathlib.Path(root).resolve())


def project_read(command, root, *, cwd=None, attachments=()):
    if not root or not isinstance(command, str):
        return False
    match = _PS_READ.fullmatch(command)
    if match is None:
        query = _RG_READ.fullmatch(command)
        if not query or '--no-config' not in query['flags'].split():
            return False
        flags = query['flags'].split()
        if '-e' in flags[:-1] or ('-e' not in flags and query['pattern'].startswith("'-")):
            return False
        try:
            base = pathlib.Path(root).resolve()
            work = pathlib.Path(cwd) if cwd else None
            for raw in re.findall(_RG_PATH, query['paths']):
                literal = raw.strip("'")
                if literal.startswith('-') or any(c in literal for c in '*?[]'):
                    return False
                path = pathlib.Path(literal)
                if not path.is_absolute():
                    if path.drive or not work or not work.is_absolute() or not work.resolve().is_relative_to(base):
                        return False
                    path = work / path
                if not path.resolve().is_relative_to(base):
                    return False
            return True
        except (OSError, ValueError):
            return False
    content = match['tool'].lower() == 'get-content'
    options = re.findall(_CONTENT_OPTION, (match['before'] + match['after']).lower(), re.I)
    values = {parts[0]: parts[-1] for parts in map(str.split, options)}
    if options and (not content or len(values) != len(options) or len(values.keys() & {'-raw', '-tail', '-totalcount'}) > 1):
        return False
    if int(values.get('-totalcount', '0')) > 2**63 - 1 or int(values.get('-tail', '0')) > 2**31 - 1:
        return False
    try:
        base = pathlib.Path(root).resolve()
        path = pathlib.Path(match['path'][1:-1])
        if any(any(c in part for c in ':*?\x00') for part in path.parts if part != path.anchor):
            return False
        if not path.is_absolute():
            work = pathlib.Path(cwd) if cwd else None
            if not content or path.anchor or not work or not work.is_absolute() or not work.resolve().is_relative_to(base):
                return False
            return (work / path).resolve().is_relative_to(base)
        path = path.resolve()
        return path.is_relative_to(base) or (content and path in attachments)
    except (OSError, ValueError):
        return False


def project_read_approval(params, root, *, cwd=None, attachments=()):
    actions = params.get('commandActions') or []
    if len(actions) != 1 or not project_read(actions[0].get('command'), root,
                                              cwd=params.get('cwd') or cwd, attachments=attachments):
        return False
    action = actions[0]
    rg = bool(_RG_READ.fullmatch(action['command']))
    if action.get('type') == 'read' and not rg and project_read(action['command'], root):
        return True
    # Codex can label a simple PowerShell read with an encoding option as unknown.
    # Only accept it when the whole displayed shell command matches the checked read.
    shell, _, script = (params.get('command') or '').partition(' -Command ')
    reviewable = ('unknown', 'read', 'search') if rg else ('unknown', 'read')
    return (action.get('type') in reviewable
            and bool(re.fullmatch(r'(?:"[^"\r\n]*[\\/](?:pwsh|powershell)\.exe"|(?:pwsh|powershell)\.exe)', shell, re.I))
            and script == json.dumps(action['command'], ensure_ascii=False))


class ShellGate:
    def __init__(self, env):
        token = secrets.token_urlsafe()
        self.active = None
        executable = pathlib.Path(sys.executable)
        if executable.name.casefold() == 'pythonw.exe':
            executable = executable.with_name('python.exe')
        words = [executable.as_posix(), '-B', pathlib.Path(__file__).resolve().as_posix()]
        self.command = subprocess.list2cmdline(words)
        gate = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                active = gate.active
                if self.path != '/' + token or active is None:
                    self.send_error(403)
                    return
                try:
                    length = int(self.headers.get('Content-Length', 0))
                    if not 0 < length <= 100_000:
                        raise ValueError()
                    call = json.loads(self.rfile.read(length))
                    if call.get('tool_name') != 'Bash':
                        raise ValueError()
                    tool = call.get('tool_input') or {}
                    command = tool.get('command')
                    reply = '' if project_read(command, active.project, cwd=tool.get('workdir') or call.get('cwd'),
                                               attachments=active.attachment_paths) else active()
                    if reply and re.match(r'rg(?:\.exe)?[ \t]', str(command or ''), re.I):
                        reply += " 只读搜索可以用 rg --no-config -n '关键词' '项目内文件或目录'。"
                except Exception:
                    reply = 'Leswi 无法核对这条命令的权限。'
                reply = json.dumps(reply).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Length', str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.worker = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .1}, daemon=True)
        self.worker.start()
        env['LESWI_SHELL_GATE'] = f'http://127.0.0.1:{self.server.server_port}/{token}'

    def args(self):
        hook = '{type="command",command=' + json.dumps(self.command) + ',timeout=120}'
        return ['-c', 'hooks.PreToolUse=[{matcher="Bash",hooks=[' + hook + ']}]']

    def declaration(self, result, trusted=False):
        matches = [h for group in result.get('data', []) for h in group.get('hooks', [])
                   if h.get('source') == 'sessionFlags' and h.get('enabled') and h.get('command') == self.command
                   and h.get('matcher') == 'Bash' and h.get('eventName') == 'preToolUse']
        if len(matches) != 1 or trusted and matches[0].get('trustStatus') != 'trusted':
            raise RuntimeError('Codex 的执行检查未启用，本轮已停止。')
        return matches[0]

    def close(self):
        self.active = None
        self.server.shutdown()
        self.server.server_close()
        self.worker.join()


def _request():
    try:
        payload = json.dumps(json.load(sys.stdin)).encode('utf-8')
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                urllib.request.Request(os.environ['LESWI_SHELL_GATE'], data=payload), timeout=112) as response:
            reason = json.load(response)
            if not isinstance(reason, str):
                raise ValueError()
    except Exception:
        reason = 'Leswi 无法核对这条命令的权限。'
    if reason:
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                                'permissionDecisionReason': reason}}))
    else:
        print('{}')


if __name__ == '__main__':
    _request()
