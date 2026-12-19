"""界面预览：开发目录里的新界面 + 一份真实数据的副本，改完刷新就能看（2026-11-12，用户同意的提速第 3 条）。

- 数据：第一次（或加 --fresh）把 %LOCALAPPDATA%\\AIWorkbench\\MemoryNet-new 复制到临时目录，之后一直用这份副本。
  数据库用 sqlite 的备份接口复制，正在用的 Leswi 不受影响；真数据一个字都不写。
  不复制：账号和登录（accounts、auth-dependencies）、已发布的版本（app）、备份、检查点、窗口配置、插件、MCP 设置。
- 成员：换成替身，不联网、不花额度，回一句「界面预览，不会真的回复」。本地整理模型也换成替身，不占显卡。
- 界面：直接读开发目录 memorynet/webui，改了 html/js/css 按 F5 就能看到；改了 Python 要关掉窗口重开。
- 窗口标题栏写着「界面预览」，免得和真的 Leswi 弄混；页面脚本出错会直接显示在页面上。关掉窗口，预览就结束。

用法：python preview_ui.py [--fresh] [--no-window]
不在 memorynet 包里：它只是开发用的入口，不随版本发布。
"""
import argparse
import hashlib
import json
import os
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

SOURCE = pathlib.Path(__file__).resolve().parent
REAL = pathlib.Path(os.environ.get('LOCALAPPDATA', str(pathlib.Path.home()))) / 'AIWorkbench' / 'MemoryNet-new'
BASE = pathlib.Path(tempfile.gettempdir()) / 'leswi-ui-preview'
COPY = BASE / 'AIWorkbench' / 'MemoryNet-new'  # LOCALAPPDATA points at BASE, so the app finds its data here
STAMP = BASE / 'copied-at.txt'

# Never copied: sign-ins and keys, published versions, backups, checkpoints, the real window's browser profile,
# plugins (a persona plugin starts its own processes), shared MCP settings, and files that only mean "the real one is open".
SKIP = {'accounts', 'auth-dependencies', 'app', 'backups', 'checkpoints', 'window', 'plugins', 'work',
        'mcp.json', 'mcp-tools.json', 'window.json', 'watch.json', 'crash.log', 'restore-pending.json'}
SQLITE = ('.db', '.sqlite')


def snapshot(real=REAL, copy=COPY, skip=SKIP):
    """A consistent copy of the user's data, the real folder only read. -> number of files copied."""
    if copy.exists():
        shutil.rmtree(copy)
    copy.mkdir(parents=True)
    count = 0
    for src in sorted(real.rglob('*')):
        rel = src.relative_to(real)
        if rel.parts[0] in skip or not src.is_file():
            continue
        if src.name.endswith(('-wal', '-shm', '-journal')):
            continue  # folded into the copy by the backup below
        dst = copy / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.suffix in SQLITE:
            source = sqlite3.connect(f'file:{src.as_posix()}?mode=ro', uri=True)
            target = sqlite3.connect(str(dst))
            try:
                source.backup(target)
            finally:
                target.close()
                source.close()
        else:
            shutil.copy2(src, dst)
        count += 1
    return count


class StandIn:
    """A member that never goes online: the preview only shows the window."""
    def __init__(self, label):
        self.label = label

    def send(self, prompt, cancelled=None, **options):
        return '（界面预览：成员不会真的回复。）'

    def status(self):
        return True, '界面预览'


class StandInModels:
    """The local model's stand-in: same vector size as the real one, no GPU, no download."""
    def __init__(self, dim):
        self.dim = dim

    def embed(self, texts, query=False):
        import numpy as np
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, text in enumerate(texts):
            for word in str(text).split():
                out[i, int(hashlib.md5(word.encode('utf-8')).hexdigest(), 16) % self.dim] += 1
        return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-9)

    def chat_json(self, prompt, max_tokens=200):
        return {'种类': '无', '矛盾': False}

    def stop(self):
        pass


def banner(copied_at):
    """The preview mark lives in the window's title bar (nothing on the page is covered). A page error shows on the
    page, so a broken change is seen at once, not as an empty window."""
    # Put right after <head>: it must listen before the page's own scripts run.
    mark = f'界面预览（{copied_at} 的数据副本，成员不会回复）· '
    return ('<script>(function(){var errs=[],m=null,mark=' + json.dumps(mark, ensure_ascii=False) + ';'
            'function title(){if(document.title.indexOf(mark)!==0)document.title=mark+document.title}'
            'setInterval(title,1000);addEventListener("DOMContentLoaded",title);'
            'function add(t){errs.push(t);if(!document.body)return;if(!m){m=document.createElement("div");'
            'm.style.cssText="position:fixed;top:6px;left:50%;transform:translateX(-50%);z-index:99999;pointer-events:none;'
            'background:#fdecea;color:#b42318;border:1px solid #f4b4ae;border-radius:10px;padding:4px 12px;font-size:12px;'
            'max-width:70vw;white-space:pre-wrap";document.body.appendChild(m)}'
            'm.textContent=errs.map(function(t){return "页面出错："+t}).join("\\n")}'
            'addEventListener("error",function(e){add((e.message||"")+" "+(e.filename||"").split("/").pop()+":"+(e.lineno||""))});'
            'addEventListener("unhandledrejection",function(e){add(String(e.reason&&e.reason.stack||e.reason))});'
            'addEventListener("DOMContentLoaded",function(){if(errs.length)add(errs.pop())})})()</script>').encode('utf-8')


def main(argv=None):
    args = argparse.ArgumentParser(description='Leswi 界面预览')
    args.add_argument('--fresh', action='store_true', help='重新复制一份最新的数据')
    args.add_argument('--no-window', action='store_true', help='只开服务，打印地址（截图、自动检查用）')
    args.add_argument('--port', type=int, default=0)
    opts = args.parse_args(argv)

    if opts.fresh or not STAMP.exists() or not COPY.is_dir():
        print('正在复制数据（只读真数据，第一次要等一会儿）…', flush=True)
        started = time.monotonic()
        count = snapshot()
        STAMP.write_text(time.strftime('%m-%d %H:%M'), encoding='utf-8')
        print(f'复制好了：{count} 个文件，用了 {time.monotonic() - started:.0f} 秒。', flush=True)
    copied_at = STAMP.read_text(encoding='utf-8').strip()

    # Before memorynet is imported: its data folder is read from LOCALAPPDATA once, at import.
    runtime = REAL / 'app' / 'runtime'
    os.environ['LOCALAPPDATA'] = str(BASE)
    if runtime.is_dir():
        os.environ.setdefault('MEMORYNET_RUNTIME', str(runtime))  # big shared files, only read
    sys.path.insert(0, str(SOURCE))
    from memorynet import paths, web
    from memorynet.groupchat import GroupChat
    from memorynet.local_model import DIM
    assert paths.data_root() == COPY, paths.data_root()  # never the real data

    mark = banner(copied_at)
    plain = web.handler_base

    def marked(app):
        class Handler(plain(app)):
            def _send(self, code, body, kind='application/json; charset=utf-8', extra=None):
                if isinstance(body, bytes) and kind.startswith('text/html') and b'<head>' in body:
                    body = body.replace(b'<head>', b'<head>' + mark, 1)
                return super()._send(code, body, kind, extra)
        return Handler
    web.handler_base = marked

    chat = GroupChat(members={m: StandIn(m.capitalize() if m != 'gpt' else 'GPT') for m in ('codex', 'claude', 'gpt', 'deepseek')},
                     models=StandInModels(DIM))
    chat.release_home = BASE / 'release'  # a 发布 click in the preview never touches the real app
    chat.start()
    app = web.WebApp(chat)
    app.mark_healthy = lambda: None
    chat.on_event = lambda kind, data: app.on_engine_event(kind, data, chat)
    url = app.serve(opts.port)
    print('预览地址：' + url, flush=True)
    window = None
    try:
        if opts.no_window:
            while True:
                time.sleep(1)
        edge = paths.find_edge()
        if not edge:
            print('没找到 Edge，用上面的地址在浏览器里打开。按 Ctrl+C 结束。', flush=True)
            while True:
                time.sleep(1)
        flags = [f for f in web.EDGE_FLAGS if not f.startswith('--window-size')] + ['--window-size=1280,860']
        window = subprocess.Popen([edge, '--app=' + url, *flags, '--user-data-dir=' + str(BASE / 'window')])
        print('窗口已打开。改了界面按 F5；关掉窗口就结束预览。', flush=True)
        while window.poll() is None:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        if window is not None and window.poll() is None:
            window.terminate()
        app.server.shutdown()
        app.server.server_close()
        chat.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
