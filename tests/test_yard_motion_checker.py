"""Standalone real-body rehearsal; all browser state and reports stay outside the project."""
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


class MotionCheckerTests(unittest.TestCase):
    def test_real_bodies_and_checker_regressions(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法执行逐帧身体检查')
        with tempfile.TemporaryDirectory(prefix='leswi-motion-check-', ignore_cleanup_errors=True) as folder:
            root = pathlib.Path(folder)
            yard = root / 'yard'
            (yard / 'three').mkdir(parents=True)
            (yard / 'codex_sf').mkdir()
            for name in ('motion.js', 'motions_lib.js', 'motion_check.js', 'motion_check_body.js', 'motion_checker.html',
                         'motion_check.test.js', 'cushion_motion.js', 'three/three.core.js', 'three/three.module.js'):
                shutil.copy2(YARD / name, yard / name)
            for path in (YARD / 'codex_sf').glob('*.bbmodel'):
                shutil.copy2(path, yard / 'codex_sf' / path.name)
            page = (YARD / 'test_motion_check.html').read_text(encoding='utf-8')
            page = page.replace('<script type="module">',
                "<script>const wait = new Image(); document.head.append(wait); wait.src='/test-wait';</script>"
                '<script type="module">')
            page = page.rsplit('</script>', 1)[0] + "await fetch('/test-done');\n</script>"
            (yard / 'test_motion_check.html').write_text(page, encoding='utf-8')
            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler(root, root / 'cache'))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                done = run_edge([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                    '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                    '--dump-dom', '--timeout=90000',
                    f'http://127.0.0.1:{server.server_port}/yard/test_motion_check.html'], 100)
                self.assertEqual(done.returncode, 0, done.stderr[-2000:])
                self.assertTrue(server.RequestHandlerClass.finished.is_set(), '逐帧检查未完成')
                match = re.search(r'<pre id="result">([^<]*)</pre>', done.stdout)
                self.assertIsNotNone(match, done.stdout[-2000:])
                result = json.loads(html.unescape(match.group(1)))
                report = os.environ.get('LESWI_MOTION_CHECK_REPORT')
                if report:
                    target = pathlib.Path(report).resolve()
                    project = YARD.parents[2]
                    self.assertFalse(target.is_relative_to(project), '测试报告必须放在项目外')
                    target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
                self.assertTrue(result.get('ok'), result)
                self.assertEqual(len(result['rows']), 32)
                self.assertGreater(result['checks'], 160)
                self.assertFalse(any(p.startswith('/api/') or p.startswith('/yard/dyn.html')
                                     for p in server.RequestHandlerClass.requests))
                for row in result['rows']:
                    print(f"{row['file']} / {row['name']}：{row['frames']} 帧，{row['ms']:.2f} 毫秒，"
                          f"{row['status']}，{len(row['issues'])} 对问题")
            finally:
                server.RequestHandlerClass.finished.set()
                server.RequestHandlerClass.release()
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
