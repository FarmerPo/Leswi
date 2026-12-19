"""Verify Claude memory behavior with canaries before letting a CLI send a real turn."""
from contextvars import ContextVar
import hashlib
import http.server
import json
import os
import pathlib
import re
import subprocess
import tempfile
import threading
import time

_MARKERS = ("LESWI_PROBE_DEFAULT_71C", "LESWI_PROBE_PROJECT_8B2", "LESWI_PROBE_SCOPED_911")
SCOPE = ContextVar("claude_memory_scope", default=None)
_CHECKS = {}
_RECHECK = {}
_LOCK = threading.Lock()
_STOP = "当前 Claude Code 尚未通过记忆隔离自检，这一轮没有发出。"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def settings(directory=None):
    return json.dumps({"autoMemoryEnabled": directory is not None,
                       **({"autoMemoryDirectory": str(directory)} if directory is not None else {})})


def _probe(argv, scratch):
    root = pathlib.Path(scratch)
    for folder, marker in zip(("shared", "project-memory", "scoped"), _MARKERS, strict=True):
        (root / folder).mkdir()
        (root / folder / "MEMORY.md").write_text(marker, encoding="utf-8")
    profile, project = root / "profile", root / "project"
    profile.mkdir()
    project.mkdir()
    (project / ".claude").mkdir()
    (project / "CLAUDE.md").write_text(_MARKERS[1], encoding="utf-8")
    (profile / "settings.json").write_text(settings(root / "shared"), encoding="utf-8")
    (project / ".claude" / "settings.json").write_text(settings(root / "project-memory"), encoding="utf-8")
    captured = []

    class Model(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            if not self.path.startswith("/v1/messages"):
                self.send_error(404)
                return
            payload = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            counting = "count_tokens" in self.path
            if counting:
                result = {"input_tokens": 1}
            else:
                captured.append(payload)
                result = {"id": "msg_leswi_probe", "type": "message", "role": "assistant",
                          "model": "claude-sonnet-4-5", "content": [{"type": "text", "text": "OK"}],
                          "stop_reason": "end_turn", "usage": {"input_tokens": 1, "output_tokens": 1}}
            data = json.dumps(result).encode()
            if counting:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
            elif b'"stream":true' in payload.replace(b" ", b""):
                events = [
                    ("message_start", {"message": dict(result, content=[], stop_reason=None)}),
                    ("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}),
                    ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": "OK"}}),
                    ("content_block_stop", {"index": 0}),
                    ("message_delta", {"delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}}),
                    ("message_stop", {})
                ]
                data = "".join("event: " + event + "\ndata: " +
                               json.dumps(dict(fields, type=event)) + "\n\n" for event, fields in events).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
            else:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        endpoint = "http://127.0.0.1:" + str(server.server_port)
        env = {k: v for k, v in os.environ.items() if k.upper() in
               {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE"}}
        env.update(HOME=str(root), USERPROFILE=str(root), LOCALAPPDATA=str(root), APPDATA=str(root),
                   TEMP=str(root), TMP=str(root), CLAUDE_CONFIG_DIR=str(profile),
                   ANTHROPIC_BASE_URL=endpoint, ANTHROPIC_API_KEY="leswi-fake-memory-key",
                   HTTP_PROXY=endpoint, HTTPS_PROXY=endpoint, ALL_PROXY=endpoint, NO_PROXY="127.0.0.1",
                   DISABLE_TELEMETRY="1", DISABLE_ERROR_REPORTING="1", DISABLE_NONESSENTIAL_TRAFFIC="1",
                   DISABLE_AUTOUPDATER="1")
        outcomes = []
        try:
            for directory in (None, root / "scoped"):
                captured.clear()
                trial = env | ({"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"} if directory is None else {})
                args = ["-p", "--no-session-persistence", "--setting-sources", "", "--settings", settings(directory),
                        "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                        "--model", "claude-sonnet-4-5", "Reply with OK."]
                try:
                    reply = subprocess.run(argv(args), cwd=project, env=trial, timeout=25, capture_output=True,
                                           check=False, creationflags=_NO_WINDOW)
                except (OSError, subprocess.TimeoutExpired):
                    outcomes.append(False)
                    continue
                markers = [any(marker.encode() in request for request in captured) for marker in _MARKERS]
                outcomes.append(reply.returncode == 0 and bool(captured) and markers == [False, False, directory is not None])
        finally:
            server.shutdown()
            thread.join()
    return tuple(outcomes)


def fingerprint(executable):
    path = pathlib.Path(executable).resolve()
    stamp = path.stat()
    return path, stamp.st_size, stamp.st_mtime_ns


def prepare(connector, executable, cli_args, env, *, draw=False):
    """Return the approved memory directory or explicitly disable memory. Never use a shared fallback."""
    resolved = pathlib.Path(executable).resolve()
    try:
        key = fingerprint(resolved)
    except OSError as exc:
        raise RuntimeError(_STOP) from exc
    with _LOCK:
        if key not in _CHECKS or time.monotonic() >= _RECHECK.get(key, float("inf")):
            try:
                version = subprocess.run(cli_args(executable, ["--version"]), cwd=resolved.parent,
                                         stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=True,
                                         creationflags=_NO_WINDOW)
                if not re.match(rb"\d+\.\d+\.\d+\b", version.stdout.strip()):
                    raise RuntimeError(_STOP)
                with tempfile.TemporaryDirectory(prefix="leswi-claude-memory-") as scratch:
                    _CHECKS[key] = _probe(lambda args: cli_args(executable, args), scratch)
            except (OSError, subprocess.SubprocessError):
                _CHECKS[key] = (False, False)
            if any(_CHECKS[key]):
                _RECHECK.pop(key, None)
            else:
                _RECHECK[key] = time.monotonic() + 30
        disabled, scoped = _CHECKS[key]
    scope = SCOPE.get()
    directory = None
    if scoped and scope and not draw and not getattr(connector, "plain", False) and not getattr(connector, "text_only", False):
        digest = hashlib.sha256(json.dumps(scope, ensure_ascii=False).encode()).hexdigest()
        try:
            candidate = connector.workdir() / "memory" / digest
            candidate.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=candidate):
                pass
            directory = candidate
        except OSError:
            pass
    if directory is None:
        if not disabled:
            raise RuntimeError(_STOP)
        env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    else:
        env.pop("CLAUDE_CODE_DISABLE_AUTO_MEMORY", None)
    connector.claude_memory_settings = settings(directory)
