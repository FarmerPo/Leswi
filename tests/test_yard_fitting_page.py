"""Fitting page (user, 11-17): one body file on the real springs gets a pass/fail by the soft-part line."""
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
HOLD = "<script>const wait = new Image(); document.head.append(wait); wait.src='/test-wait';</script>"
DONE = ("<script>const done = setInterval(() => { if (document.body.dataset.fittingDone) "
        "{ clearInterval(done); fetch('/test-done'); } }, 200);</script>")


class FittingPageTests(unittest.TestCase):
    def _open(self, query):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法打开试衣页')
        with tempfile.TemporaryDirectory(prefix='leswi-fitting-', ignore_cleanup_errors=True) as folder:
            root = pathlib.Path(folder)
            yard = root / 'yard'
            shutil.copytree(YARD, yard)
            page = (yard / 'fitting.html').read_text(encoding='utf-8')
            (yard / 'fitting.html').write_text(page.replace('<aside>', HOLD + '<aside>').replace('</html>', DONE + '</html>'),
                                               encoding='utf-8')
            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler(root, root / 'cache'))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                done = run_edge([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                    '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                    '--dump-dom', '--timeout=150000',
                    f'http://127.0.0.1:{server.server_port}/yard/fitting.html?{query}'], 165)
                self.assertEqual(done.returncode, 0, done.stderr[-2000:])
                self.assertTrue(server.RequestHandlerClass.finished.is_set(), '试衣页没有做完')
                self.assertFalse(any(p.startswith('/api/') for p in server.RequestHandlerClass.requests))
                match = re.search(r'<pre id="report" hidden="">([^<]*)</pre>', done.stdout)
                self.assertIsNotNone(match, done.stdout[-3000:])
                return json.loads(html.unescape(match.group(1)))
            finally:
                server.RequestHandlerClass.finished.set()
                server.RequestHandlerClass.release()
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_judges_a_body_by_the_soft_line(self):
        report = self._open('body=GPT_priest_sf.bbmodel&judge=1')
        self.assertTrue(report['ok'], report)
        self.assertEqual(report['body'], 'GPT_priest_sf.bbmodel')
        self.assertGreater(report['softParts'], 0)
        self.assertGreater(report['furnitureShapes'], 0)
        verdict = report['softVerdict']
        self.assertEqual(set(verdict['phases']), {'坐下', '打字', '起身'})
        self.assertGreater(verdict['settleFrames'], 0)
        # The page's verdict is the shared one, whatever today's springs make of this body.
        self.assertEqual(verdict['ok'], verdict['deepOk'] and not verdict['brokenCount'] and not verdict['jitter'])
        self.assertIn('过', report['summary'].splitlines()[0])
        print(report['summary'])

    def test_refuses_a_body_outside_the_bodies_folder(self):
        report = self._open('body=..%2Fsecret.bbmodel')
        self.assertFalse(report['ok'])
        self.assertIn('codex_sf', report['error'])


if __name__ == '__main__':
    unittest.main()
