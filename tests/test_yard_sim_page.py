"""独立动作碰撞小页面由后台 Edge 执行，发布时随全套测试一起检查。"""
import http.server
import json
import pathlib
import shutil
import tempfile
import threading
import unittest

from memorynet.paths import find_edge
from tests.edge_flags import HEADLESS
from tests.yard_server import handler, report_script, run_page_edge


YARD = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui/yard'


class YardSimPageTests(unittest.TestCase):
    def test_sim_only_page_checks_pass(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行独立动作碰撞检查')
        with tempfile.TemporaryDirectory(prefix='leswi-yard-sim-', ignore_cleanup_errors=True) as folder:
            root = pathlib.Path(folder)
            yard = root / 'yard'
            (yard / 'three').mkdir(parents=True)
            for name in ('yard_sim.js', 'yard_sim.test.js', 'three/three.core.js'):
                shutil.copy2(YARD / name, yard / name)
            page = (YARD / 'test_sim_only.html').read_text(encoding='utf-8')
            page = page.replace('</script>', report_script("document.querySelector('#result').textContent") + '\n</script>')
            (yard / 'test_sim_only.html').write_text(page, encoding='utf-8')
            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler(root, root / 'cache'))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                output = run_page_edge([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                    '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                    f'http://127.0.0.1:{server.server_port}/yard/test_sim_only.html'], 30, server.RequestHandlerClass, label='独立页面检查')
                result = json.loads(output)
                self.assertIs(result.get('ok'), True, result)
                self.assertEqual(result.get('count'), 39, result)
                self.assertFalse(any(p.startswith('/api/yard/') or p in
                    ('/yard/dyn.html', '/yard/yard_world.js', '/yard/yard_worker.js', '/yard/three/three.module.js')
                    for p in server.RequestHandlerClass.requests), '小页面不应加载 3D 院子或缓存')
                self.assertGreater(result.get('frames', 0), 300, result)
                print(f"独立动作碰撞：{result['count']} 项通过，快进 {result['frames']} 帧，页内计算 {result['ms']:.2f} 毫秒")
            finally:
                server.RequestHandlerClass.finished.set()
                server.RequestHandlerClass.release()
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
