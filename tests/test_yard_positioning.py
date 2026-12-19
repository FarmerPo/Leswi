"""Real command/navigation/simulation modules on an isolated page; no model or user data."""
import html
import http.server
import json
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


class YardPositioningTests(unittest.TestCase):
    def test_chosen_positions_reservations_and_body_aware_routes(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行站位与避让检查')
        with tempfile.TemporaryDirectory(prefix='leswi-yard-position-', ignore_cleanup_errors=True) as folder:
            root = pathlib.Path(folder)
            yard = root / 'yard'
            (yard / 'three').mkdir(parents=True)
            for name in ('yard_commands.js', 'yard_places.js', 'yard_bed.js', 'yard_nav.js', 'yard_sim.js', 'yard_positioning.test.js',
                         'three/three.module.js', 'three/three.core.js'):
                shutil.copy2(YARD / name, yard / name)
            (yard / 'check.html').write_text('''<!doctype html><meta charset="utf-8"><pre id="result"></pre>
<script type="importmap">{"imports":{"three":"./three/three.module.js"}}</script>
<script>const wait = new Image(); document.head.append(wait); wait.src='/test-wait';</script>
<script type="module">
try {
  const { runPositioningChecks } = await import('./yard_positioning.test.js');
  document.querySelector('#result').textContent = JSON.stringify(await runPositioningChecks());
} catch(e) { document.querySelector('#result').textContent = JSON.stringify({ok:false,error:e.stack}); }
await fetch('/test-done');
</script>''', encoding='utf-8')
            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler(root, root / 'cache'))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                done = run_edge([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                    '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                    '--dump-dom', '--timeout=30000',
                    f'http://127.0.0.1:{server.server_port}/yard/check.html'], 40)
                self.assertEqual(done.returncode, 0, done.stderr[-1000:])
                self.assertTrue(server.RequestHandlerClass.finished.is_set(), '站位检查未完成')
                match = re.search(r'<pre id="result">([^<]*)</pre>', done.stdout)
                self.assertIsNotNone(match, done.stdout[-3000:])
                result = json.loads(html.unescape(match.group(1)))
                self.assertIs(result.get('ok'), True, result)
                self.assertEqual(result['count'], 25, result)
                self.assertGreater(result['frames'], 300, result)
                self.assertGreaterEqual(result['closest'], 12 - 1e-6, result)
                print(f"站位与避让：{result['count']} 项通过，快进 {result['frames']} 帧，最小间距 {result['closest']:.3f}")
            finally:
                server.RequestHandlerClass.finished.set()
                server.RequestHandlerClass.release()
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
