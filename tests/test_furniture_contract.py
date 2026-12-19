"""Phase-one furniture draft, tested with the real Grid in an isolated browser page."""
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
PAGE = '''<!doctype html><meta charset="utf-8"><pre id="result"></pre>
<script>const wait = new Image(); document.head.append(wait); wait.src='/test-wait';</script>
<script type="module">
let result;
try {
  const { runFurnitureContractTests } = await import('./furniture_contract.test.js');
  result = runFurnitureContractTests();
  const { runFurnitureIntegrationTests } = await import('./furniture_integration.test.js');
  result.integration = await runFurnitureIntegrationTests();
} catch (error) { result = {ok: false, error: String(error), stack: error.stack}; }
document.getElementById('result').textContent = JSON.stringify(result);
await fetch('/test-done');
</script>'''


STYLE_PAGE = '''<!doctype html><meta charset="utf-8"><pre id="result"></pre>
<script>const wait = new Image(); document.head.append(wait); wait.src='/test-wait';</script>
<script type="module">
let result;
try {
  const { runFurnitureStyleTests } = await import('./furniture_styles.test.js');
  result = runFurnitureStyleTests();
} catch (error) { result = {ok: false, error: String(error), stack: error.stack}; }
document.getElementById('result').textContent = JSON.stringify(result);
await fetch('/test-done');
</script>'''


class FurnitureContractTests(unittest.TestCase):
    def test_all_registered_styles_use_real_geometry(self):
        report = self._run_page(STYLE_PAGE)
        self.assertGreaterEqual(report['checks'], 99)
        self.assertEqual(report['owners'], ['claude', 'gpt', 'codex', 'deepseek'])
        self.assertEqual(report['geometrySource'], 'yard_world.Grid')
        self.assertFalse(report['integrated'])
        print(f"四人外形登记：{report['checks']} 条断言通过；统一 draw 入口、五种偏移；未统一接入")

    def test_shared_draw_entry_bounds_fallback_and_interactions(self):
        page = STYLE_PAGE.replace('runFurnitureStyleTests', 'runRoomAppearanceTests')
        page = page.replace('./furniture_styles.test.js', './room_appearance.test.js')
        report = self._run_page(page)
        self.assertGreaterEqual(report['checks'], 175)
        print(f"统一绘制接口：{report['checks']} 条断言通过；九种外框、五种偏移、前门/滑门、结构不变")

    def test_front_pocket_motion_collision_controls_and_persistence(self):
        page = STYLE_PAGE.replace("const { runFurnitureStyleTests } = await import('./furniture_styles.test.js');",
            "const { runYardDoorChecks } = await import('./yard_props.test.js');")
        page = page.replace('result = runFurnitureStyleTests();',
            'const rows = await runYardDoorChecks(); result = {ok: rows.every(r => r.ok), checks: rows.length};')
        page = page.replace('<pre id="result">', '<script type="importmap">{"imports":{"three":"./three/three.module.js"}}</script><pre id="result">')
        report = self._run_page(page)
        self.assertGreaterEqual(report['checks'], 60)
        print(f"推拉门动作/碰撞/固定开关/保存失败回滚：{report['checks']} 条断言通过")

    def test_four_room_routes_use_default_clothed_width_without_enabling_pending_styles(self):
        page = STYLE_PAGE.replace('<pre id="result">',
            '<script type="importmap">{"imports":{"three":"./three/three.module.js"}}</script><pre id="result">')
        page = page.replace('runFurnitureStyleTests', 'runFurnitureRoomPlacementTests')
        page = page.replace('./furniture_styles.test.js', './furniture_placement.test.js')
        report = self._run_page(page)
        self.assertEqual(report['scope'], 'placement-only')
        self.assertEqual(len(report['rows']), 4)
        self.assertFalse(report['integrated'])
        print(f"四间房摆放：{report['checks']} 条断言通过（不代表待验外形已获准接入）")

    def test_draft_geometry_interactions_and_continuous_room_passage(self):
        report = self._run_page(PAGE)
        self.assertGreater(report['checks'], 100)
        self.assertEqual(report['geometrySource'], 'yard_world.Grid')
        self.assertFalse(report['integrated'])
        self.assertTrue(report['integration']['ok'], report['integration'])
        self.assertGreater(report['integration']['checks'], 20)
        print(f"家具接线：{report['integration']['checks']} 条断言通过；初始/旧布局/F；未统一接入")
        print(f"家具草案：{report['checks']} 条断言通过；真实 Grid；未接入院子")

    def _run_page(self, page):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法执行家具实际几何检查')
        with tempfile.TemporaryDirectory(prefix='leswi-furniture-contract-', ignore_cleanup_errors=True) as folder:
            root = pathlib.Path(folder)
            yard = root / 'yard'
            yard.mkdir()
            # Copy source only: never load personal layouts, cached scenes or app data.
            # Grid imports these modules but does not build/light the full yard.
            for source in YARD.glob('*.js'):
                shutil.copy2(source, yard / source.name)
            # Grid is private in production; expose that exact class in the disposable copy only.
            world = yard / 'yard_world.js'
            world.write_text(world.read_text(encoding='utf-8') + '\nexport { Grid };\n', encoding='utf-8')
            for name in ('rooms', 'three'):
                (yard / name).mkdir()
                for source in (YARD / name).glob('*.js'):
                    shutil.copy2(source, yard / name / source.name)
            (yard / 'contract.html').write_text(page, encoding='utf-8')
            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler(root, root / 'cache'))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                result = run_edge([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                    '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                    '--dump-dom', '--timeout=60000',
                    f'http://127.0.0.1:{server.server_port}/yard/contract.html'], 75)
                self.assertEqual(result.returncode, 0, result.stderr[-2000:])
                self.assertTrue(server.RequestHandlerClass.finished.is_set(), '家具检查没有完成事件')
                match = re.search(r'<pre id="result">([^<]*)</pre>', result.stdout)
                self.assertIsNotNone(match, result.stdout[-4000:])
                report = json.loads(html.unescape(match.group(1)))
                self.assertTrue(report.get('ok'), report)
                self.assertFalse(any(p.startswith('/api/') for p in server.RequestHandlerClass.requests))
                return report
            finally:
                server.RequestHandlerClass.finished.set()
                server.RequestHandlerClass.release()
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
