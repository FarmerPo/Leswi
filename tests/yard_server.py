"""Real yard cache endpoints and real-time browser completion, using disposable data only.

(11-08, user: "为什么一开始不把家园先做在外面"; measured that day: of the members' round time 40-80% went to opening the
yard -- every test file baked the whole yard from nothing, ~30 s on the GPU, several files at once fighting over it.)
The pages of all test processes now share one cache, the same one the app uses (yard_cache: one file per source hash;
a cached shape serves any layout, the page relights only what moved). It lives in LESWI_YARD_TEST_CACHE (a publish sets
a fresh one per run) or else in .test-tmp/yard-cache beside the tests, so a member running one file again does not bake
again unless a yard file changed. The first page to miss claims the bake; the others wait for its file instead of
baking the same yard beside it. Tests about the cache itself, or about a cold start, still pass their own empty folder.
"""
import html
import http.server
import json
import os
import pathlib
import re
import subprocess
import threading
import time
import urllib.parse

from memorynet import yard_cache, yard_layout

CACHE = pathlib.Path(os.environ.get('LESWI_YARD_TEST_CACHE') or pathlib.Path(__file__).resolve().parent.parent / '.test-tmp' / 'yard-cache')
CLAIM_WAIT = 150     # seconds a page waits for another page's bake before baking itself


def _claim(cache, source):
    """True: this page bakes. False: another page is baking; wait for its file (or for the claim to go stale)."""
    claim = cache / ('baking-' + source[:24])
    cache.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            os.close(os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except FileExistsError:
            try:
                if time.time() - claim.stat().st_mtime < CLAIM_WAIT:
                    return False
                claim.unlink()           # a page that claimed and died: take it over
            except FileNotFoundError:
                pass
    return True


def _release(cache, source):
    try:
        (cache / ('baking-' + source[:24])).unlink()
    except (FileNotFoundError, PermissionError):
        pass


def _read(cache, source):
    """yard_cache.read across test processes. (11-13, measured: one process replacing the file while another reads it
    -- a page saving its bake while another page opens -- made 21 of 301 reads raise PermissionError on Windows; the
    handler then dropped the connection, the page found no cache and baked the whole yard itself, 25-50 s more, and its
    test ran out of time. The app has one server, whose lock already keeps its own reads and writes apart.) The
    replace is over in a moment, so the read is simply tried again; it is not a wait for anything slower."""
    for _ in range(100):
        try:
            return yard_cache.read(cache, source)
        except PermissionError:
            time.sleep(0.02)
    return yard_cache.read(cache, source)


def _cached(cache, source, shared, claimed):
    raw = _read(cache, source)
    if raw is not None or not shared:
        return raw
    if _claim(cache, source):
        claimed.add(source)      # released when this page saves, or at the latest when its test ends
        return raw
    claim, end = cache / ('baking-' + source[:24]), time.time() + CLAIM_WAIT
    while time.time() < end and claim.exists():
        time.sleep(0.5)
        raw = _read(cache, source)
        if raw is not None:
            return raw
    return _read(cache, source)    # None: bake here after all


def _save(cache, current, source, key, raw):
    try:
        return yard_cache.save(cache, current, source, key, raw)
    except PermissionError:
        return True      # Windows: another process is reading the file just now; an equally valid copy is there


class Overran(Exception):
    """run_tree's timeout: the tree has been ended; what it wrote, and why ending it failed if it did (None: it went)."""
    def __init__(self, stdout, stderr, cleanup):
        super().__init__(cleanup)
        self.stdout, self.stderr, self.cleanup = stdout, stderr, cleanup


def edge_diagnostic(stdout, stderr):
    """Keep the page's failure and stack even when Edge exits nonzero."""
    failure = re.search(r'<body\b[^>]*>\s*(FAILED[\s\S]*?)</body>', stdout)
    page = html.unescape(failure[1]) if failure else stdout[-2000:]
    return '页面输出：\n' + page + '\nEdge 日志：\n' + stderr[-1000:]


def run_tree(args, timeout, *, finished=None, **kwargs):
    """subprocess.run(args, capture_output=True, encoding='utf-8', errors='replace', timeout=timeout), but at the timeout
    every process the command started goes, raised as Overran. (11-13, GPT's review: taskkill /T by the parent's PID
    finds nothing once the parent has exited, so a child still holding the output pipe stayed on, the second
    communicate timed out too and its TimeoutExpired replaced the page's diagnosis.) On Windows the command starts
    inside a job of its own -- the same one testjobs gives each test command -- so the parent's PID is not needed, and
    closing the job ends whatever is left even should the termination itself fail."""
    kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8', errors='replace')
    tree = None
    if os.name == 'nt':
        from memorynet import testjobs
        tree = testjobs._WinJob()
        proc = testjobs._TreePopen(args, jobs=[tree], **kwargs)
    else:
        proc = subprocess.Popen(args, **kwargs)
    deadline = time.monotonic() + timeout
    completed = False
    try:
        try:
            while True:
                try:
                    stdout, stderr = proc.communicate(timeout=min(0.1, max(0, deadline - time.monotonic())) if finished else timeout)
                    break
                except subprocess.TimeoutExpired:
                    completed = finished is not None and finished.is_set()
                    if completed or time.monotonic() >= deadline:
                        raise
        except subprocess.TimeoutExpired:
            # Ending the tree, the fallback and reading what it wrote are three steps, so a failure in one does not
            # skip the next. (11-13, GPT's review: a failed stop() skipped the read, and Overran came back with empty
            # output though the pipes still held the page's lines.) The timeout is the finding; a failed cleanup is
            # told beside it.
            problems = []
            try:
                tree.stop() if tree else proc.kill()
            except Exception as error:
                problems.append(f'{type(error).__name__}: {error}')
                try:
                    tree.close() if tree else None      # KILL_ON_JOB_CLOSE ends what stop() could not
                except Exception as error:
                    problems.append(f'{type(error).__name__}: {error}')
            stdout = stderr = ''
            try:
                stdout, stderr = proc.communicate(timeout=10)
            except Exception as error:
                problems.append(f'{type(error).__name__}: {error}')
            if not completed:
                raise Overran(stdout or '', stderr or '', '；'.join(problems) or None) from None
            if problems:
                raise AssertionError('页面已回传，结束 Edge 的进程时出错：' + '；'.join(problems)
                                     + '\n' + edge_diagnostic(stdout or '', stderr or ''))
            # A callback, not the browser's deliberate termination code, is the normal end of this page.
            return subprocess.CompletedProcess(proc.args, 0, stdout or '', stderr or '')
        return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)
    finally:
        if tree:
            tree.close()        # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: nothing of the tree outlives this
        if proc.poll() is None:
            proc.kill()


def run_edge(args, timeout):
    """run_tree for one headless Edge with --dump-dom. (11-13: test_yard_load's Edge, done in ~2 s as a rule, once had
    not ended after 30 s in a run of three yard groups side by side -- load, mouse, room_things and the page check are
    the ones that failed so in publishes. subprocess.run then ended only Edge's own process: its renderer and GPU
    processes stayed on, loading the rest of the run, and the failure said nothing but "timed out".) Now the whole
    process tree goes, and the failure carries Edge's own log, so the next one shows where it stopped."""
    began = time.time()
    try:
        return run_tree([args[0], '--enable-logging=stderr', *args[1:]], timeout)
    except Overran as over:
        # (11-13 the last 3000 characters were all Edge's own sign-in and sync lines: keep what concerns the page)
        lines = over.stderr.splitlines()
        page = [line for line in lines if '127.0.0.1' in line or 'CONSOLE' in line or ':ERROR:' in line or ':FATAL:' in line]
        raise AssertionError(f'无界面 Edge {timeout} 秒内没有结束（{time.time() - began:.0f} 秒）。{edge_diagnostic(over.stdout, over.stderr)}\n'
                             + (f'结束 Edge 的进程时出错：{over.cleanup}\n' if over.cleanup else '')
                             + f'Edge 日志里和页面有关的行（{len(page)} 行，共 {len(lines)} 行）：\n' + '\n'.join(page[-40:])
                             + '\nEdge 最后的日志：\n' + '\n'.join(lines[-15:])) from None


# These pages have one deadline: the Python runner's. Readiness has no second, shorter polling ceiling.
WAIT_READY = r'''
const testLoadErrors = [];
addEventListener('error', e => testLoadErrors.push(e.message));
addEventListener('unhandledrejection', e => testLoadErrors.push(String(e.reason)));
window.__waitForYardReady = async () => {
  while (!window.__ready && !testLoadErrors.length) await new Promise(r => setTimeout(r, 50));
  if (!window.__ready) throw Error('页面未就绪：' + testLoadErrors.join('; '));
};
'''


def report_script(result, timing=False):
    """POST the result (including long stacks) instead of putting it in a URL or dumping the DOM."""
    metadata = '''ready: Math.round(window.__readyAt ?? -1), end: Math.round(performance.now()),
      build: window.__world?.info?.build ?? '', light: window.__world?.info?.light ?? '',
      tiles: window.__world?.info?.compute?.tiles ?? '', stage: document.title,'''
    return "await fetch('/test-done', {method:'POST', body:JSON.stringify({" + (metadata if timing else '') + 'result:' + result + '})});'


def page_diagnostic(state, launched, result=None, stdout='', stderr=''):
    marks = state.marks
    since = lambda key: f'{marks[key] - launched:.1f} 秒' if key in marks else '没有'
    return (f'已用 {time.time() - launched:.1f} 秒，退出码 {result.returncode if result else "无（超时）"}；'
            f'页面第一次请求 {since("first")}，准备好 {since("ready")}，回传 {since("done")}，'
            f'缓存应答 {marks.get("cache", "没有请求")}；阶段 {marks.get("page", {}).get("stage", "没有")}\n'
            f'最近请求：{state.requests[-12:]}\n'
            + ('页面输出：\n' + marks['page']['result'] + '\nEdge 日志：\n' + stderr[-1000:]
               if isinstance(marks.get('page', {}).get('result'), str) else edge_diagnostic(stdout, stderr)))


def run_page_edge(args, timeout, state, label='院子页面'):
    """The callback is the sole result channel; stop the browser tree as soon as it arrives."""
    launched = time.time()
    try:
        result = run_tree([args[0], '--enable-logging=stderr', *args[1:]], timeout, finished=state.finished)
    except Overran as over:
        raise AssertionError(f'{label} {timeout} 秒内没有完成：' + page_diagnostic(state, launched, stdout=over.stdout, stderr=over.stderr)
                             + (f'；结束 Edge 的进程时出错：{over.cleanup}' if over.cleanup else '')) from None
    diagnosis = page_diagnostic(state, launched, result, result.stdout, result.stderr)
    if result.returncode != 0 or not isinstance(state.marks.get('page', {}).get('result'), str):
        raise AssertionError(f'{label}未完成，浏览器提前退出\n' + diagnosis)
    return state.marks['page']['result']


def handler(root, cache=None, shared=None):
    """shared: cache is a folder all test processes share (claims and waits for another page's bake); by default only
    when no folder is given, that is CACHE."""
    shared = cache is None if shared is None else shared
    cache = CACHE if cache is None else pathlib.Path(cache)
    claimed = set()

    def release_all():
        for source in list(claimed):
            _release(cache, source)
            claimed.discard(source)
    root = pathlib.Path(root)
    finished = threading.Event()
    requests = []
    marks = {}       # when the page first asked, was ready, was done; how the cache answered; what the page reported

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(root), **kwargs)

        def log_message(self, *args):
            pass

        def reply(self, code, body):
            raw = body if isinstance(body, bytes) else json.dumps(body).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            requests.append(self.path)
            marks.setdefault('first', time.time())
            u = urllib.parse.urlsplit(self.path)
            q = urllib.parse.parse_qs(u.query)
            if u.path == '/test-wait':
                # Legacy dump-DOM pages hold load until their runner ends (success, timeout or early exit).
                # Callback-driven pages do not issue /test-wait at all.
                finished.wait()
                try:
                    return self.reply(200, b'')
                except ConnectionError:
                    # (the browser left before the page finished -- stopped at a timeout, or gone by itself -- and the
                    #  WinError 10053/10054 printed here sat beside those failures in the logs, reading like a cause of
                    #  its own, 11-13; the test reports why the page did not finish)
                    return None
            if u.path == '/test-ready':
                marks['ready'] = time.time()
                return self.reply(200, b'')
            if u.path == '/test-done':
                marks['done'] = time.time()
                marks['page'] = {k: v[0] for k, v in q.items()}
                release_all()
                finished.set()
                return self.reply(200, {})
            if u.path == '/api/yard/layout':
                return self.reply(200, yard_layout.read(root / 'data'))
            if u.path == '/api/yard/cache-key':
                return self.reply(200, yard_cache.identity(root / 'yard', yard_layout.read(root / 'data')))
            if u.path == '/api/yard/cache':
                asked = time.time()
                raw = _cached(cache, q.get('source', [''])[0], shared, claimed)
                marks.setdefault('cache', []).append(('hit' if raw is not None else 'miss', round(time.time() - asked, 1)))
                return self.reply(200 if raw is not None else 404, raw or b'')
            return super().do_GET()

        def do_POST(self):
            requests.append(self.path)
            u = urllib.parse.urlsplit(self.path)
            q = urllib.parse.parse_qs(u.query)
            raw = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            if u.path == '/test-done':
                try:
                    page = json.loads(raw)
                    if not isinstance(page, dict) or not isinstance(page.get('result'), str):
                        raise ValueError('缺少页面结果')
                except (ValueError, UnicodeError):
                    return self.reply(400, {'error': '页面结果格式无效'})
                # Preserve the first receipt. Other /test-done users still use the legacy GET endpoint.
                if 'result' not in marks.get('page', {}):
                    marks['page'], marks['done'] = page, time.time()
                    release_all()
                try:
                    return self.reply(200, {})
                finally:
                    finished.set()
            if u.path == '/api/yard/cache':
                current = yard_cache.identity(root / 'yard', yard_layout.read(root / 'data'))
                saved = _save(cache, current, q['source'][0], q['key'][0], raw)
                if saved and q['source'][0] in claimed:
                    _release(cache, q['source'][0]); claimed.discard(q['source'][0])
                return self.reply(200 if saved else 409, {'saved': saved})
            if u.path == '/api/yard/layout':
                return self.reply(200, yard_layout.save(root / 'data', raw))
            if u.path == '/api/yard/layout/reset':
                return self.reply(200, yard_layout.reset(root / 'data', raw))
            return self.reply(404, {})
    Handler.finished = finished
    Handler.requests = requests
    Handler.marks = marks
    Handler.release = staticmethod(release_all)    # the test's own cleanup, should the browser never reach /test-done
    return Handler

