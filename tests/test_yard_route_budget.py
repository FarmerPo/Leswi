"""Use the real graph and simulation to measure crowded walking without rendering or user data."""
import html
import http.server
import json
import os
import pathlib
import re
import shutil
import tempfile
import threading
import unittest

from memorynet.paths import find_edge
from tests.edge_flags import HEADLESS
from tests.yard_server import handler, run_edge

YARD = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui/yard'


class YardRouteBudgetTests(unittest.TestCase):
    def test_crowded_routes(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法测量寻路')
        with tempfile.TemporaryDirectory(prefix='leswi-route-budget-') as folder:
            root = pathlib.Path(folder)
            (root / 'three').mkdir()
            for name in ('yard_sim.js', 'three/three.module.js', 'three/three.core.js'):
                shutil.copy2(YARD / name, root / name)
            nav = (YARD / 'yard_nav.js').read_text(encoding='utf-8')
            self.assertEqual(nav.count('function route(from, to, kind, p) {'), 1)
            nav = nav.replace('function route(from, to, kind, p) {', 'function computeRoute(from, to, kind, p) {')
            anchor = '  function roam(p, speed, dt) {'
            self.assertEqual(nav.count(anchor), 1)
            nav = nav.replace(anchor, '''  function route(from, to, kind, p) {
    const start = performance.now();
    try { return computeRoute(from, to, kind, p); }
    finally { window.__routeFrame?.routes.push({actor: p?.name, ms: performance.now() - start}); }
  }
''' + anchor)
            (root / 'yard_nav.js').write_text(nav, encoding='utf-8')
            shutil.copy2(pathlib.Path(__file__).with_name('yard_route_budget.js'), root / 'scenario.js')
            (root / 'index.html').write_text('''<!doctype html><meta charset="utf-8"><pre id="result"></pre>
<script>const wait = new Image(); document.head.append(wait); wait.src='/test-wait';</script>
<script type="module" src="scenario.js"></script>''', encoding='utf-8')
            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler(root, root / 'cache'))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                query = '?baseline' if os.environ.get('YARD_ROUTE_BASELINE') else ''
                done = run_edge([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                    '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                    '--dump-dom', '--timeout=60000', f'http://127.0.0.1:{server.server_port}/index.html{query}'], 75)
                self.assertEqual(done.returncode, 0, done.stderr[-1000:])
                self.assertTrue(server.RequestHandlerClass.finished.is_set(), '寻路测量未完成')
                match = re.search(r'<pre id="result">([^<]*)</pre>', done.stdout)
                self.assertIsNotNone(match, done.stdout[-2000:])
                result = json.loads(html.unescape(match.group(1)))
                if report := os.environ.get('YARD_ROUTE_REPORT'):
                    pathlib.Path(report).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
                self.assertIs(result.get('ok'), True, result.get('error'))
                for report in result['reports']:
                    frames = report['frames']
                    times = sorted(r['ms'] for r in frames)
                    routes = [c['ms'] for r in frames for c in r['routes']]
                    print(report['name'], json.dumps({'routes': len(routes), 'maxRoutesPerFrame': max(len(r['routes']) for r in frames),
                        'frameMeanMs': sum(times) / len(times), 'frameP95Ms': times[int(len(times) * .95)],
                        'frameMaxMs': max(times), 'routeMaxMs': max(routes)}, ensure_ascii=False))
            finally:
                server.RequestHandlerClass.finished.set()
                server.shutdown()
                server.server_close()
                server.RequestHandlerClass.release()
                thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
