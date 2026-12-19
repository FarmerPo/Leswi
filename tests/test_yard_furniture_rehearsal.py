"""Real furniture/body rehearsal; passing the checker tests does not approve a colliding motion."""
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
PAGE = '''<!doctype html><meta charset="utf-8">
<script type="importmap">{"imports":{"three":"./three/three.module.js"}}</script>
<pre id="result"></pre><script>const wait = new Image(); document.head.append(wait); wait.src='/test-wait';</script>
<script type="module">
try {
 const {runFurnitureRehearsalTests} = await import('./furniture_rehearsal.test.js');
 document.querySelector('#result').textContent = JSON.stringify(await runFurnitureRehearsalTests());
} catch(e) { document.querySelector('#result').textContent = JSON.stringify({ok:false,error:e.stack}); }
await fetch('/test-done');
</script>'''


class FurnitureRehearsalTests(unittest.TestCase):
    def _report(self, module="furniture_rehearsal.test.js", report_env="LESWI_FURNITURE_REHEARSAL_REPORT"):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法检查真实身体和家具')
        with tempfile.TemporaryDirectory(prefix='leswi-furniture-rehearsal-', ignore_cleanup_errors=True) as folder:
            root = pathlib.Path(folder)
            yard = root / 'yard'
            # Keep transitive imports and nested assets together, like the other full-yard tests.
            shutil.copytree(YARD, yard)
            (yard / 'rehearsal.html').write_text(PAGE.replace('./furniture_rehearsal.test.js', './' + module), encoding='utf-8')
            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler(root, root / 'cache'))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                result = run_edge([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                    '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                    '--dump-dom', '--timeout=180000',
                    f'http://127.0.0.1:{server.server_port}/yard/rehearsal.html'], 195)
                self.assertEqual(result.returncode, 0, result.stderr[-2000:])
                self.assertTrue(server.RequestHandlerClass.finished.is_set(), '家具动作检查没有完成')
                match = re.search(r'<pre id="result">([^<]*)</pre>', result.stdout)
                self.assertIsNotNone(match, result.stdout[-4000:])
                report = json.loads(html.unescape(match.group(1)))
                if target := os.environ.get(report_env):
                    target = pathlib.Path(target).resolve()
                    self.assertFalse(target.is_relative_to(YARD.parents[2]), '报告必须在项目外')
                    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
                self.assertFalse(any(p.startswith('/api/') for p in server.RequestHandlerClass.requests))
                return report
            finally:
                server.RequestHandlerClass.finished.set()
                server.RequestHandlerClass.release()
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_actual_room_four_bodies_and_independent_contact_collision_results(self):
        report = self._report()
        self.assertTrue(report.get('ok'), report)
        self.assertEqual(len(report['rows']), 4)
        self.assertGreater(report['checks'], 25)
        self.assertTrue(report['placement']['ok'])
        print(f"家具试演检查器：{report['checks']} 条断言；动作验收={report['motionAccepted']}")
        for row in report['rows']:
            print(f"{row['body']}：接触={row['contact']['ok']}；家具穿模={row['collision']['ok']}；自身穿模={row['selfCollision']['ok']}")

    def test_seat_blocks_classification_and_rejected_transitions(self):
        reports = []
        # Longer, bounded transitions retain every 60/120 fps case in separate browser pages.
        for body in range(4):
            with self.subTest(body=body):
                row = self._report(f"motion_seating.test.js?body={body}", f"LESWI_SEATED_MOTION_BODY_{body}_REPORT")
                self.assertTrue(row.get("ok"), row)
                self.assertEqual(row["bodyChoice"], str(body))
                self.assertGreaterEqual(row["checks"], 32)
                for key in ("rows", "rows120", "rowsAlternate"):
                    self.assertEqual(len(row[key]), 1)
                reports.append(row)
        self.assertEqual(len(reports), 4)
        report = {**reports[0], "checks": sum(r["checks"] for r in reports),
                  "motionAccepted": all(r["motionAccepted"] for r in reports)}
        report.pop("bodyChoice")
        for key in ("rows", "rows120", "rowsAlternate"):
            report[key] = [row for r in reports for row in r[key]]
            self.assertEqual(len(report[key]), 4)
        self.assertGreaterEqual(report["checks"], 103)
        if target := os.environ.get("LESWI_SEATED_MOTION_REPORT"):
            target = pathlib.Path(target).resolve()
            self.assertFalse(target.is_relative_to(YARD.parents[2]), '报告必须在项目外')
            target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"座面与归类检查：{report['checks']} 条；动作验收={report['motionAccepted']}")

    def test_four_bodies_at_each_phase2_desk(self):
        for room in range(1, 5):
            with self.subTest(room=room):
                report = self._report(f'desk_motion.test.js?room={room}', f'LESWI_DESK_MOTION_ROOM_{room}_REPORT')
                self.assertTrue(report.get('ok'), report)
                self.assertEqual(len(report['rows']), 4)
                self.assertGreaterEqual(report['checks'], 29)
                summary = []
                for row in report['rows']:
                    rejected = []
                    for key, label in [('collision', '身体碰家具'), ('accessoryCollision', '硬饰物碰家具'),
                                       ('selfCollision', '自身穿模'), ('floor', '穿地')]:
                        issues = row[key].get('blockingIssues', row[key]['issues'])
                        if issues:
                            worst = max(issues, key=lambda h: h['depth'])
                            rejected.append(f"{label}{len(issues)}项，{worst['phase']}：{worst['part']}")
                    if not row['contact']['ok']:
                        rejected.append('手指未接触键盘')
                    if not row['seatSupport']['ok']:
                        rejected.append('座面未支撑')
                    summary.append(row['body'] + '：' + ('；'.join(rejected) or '通过'))
                    summary.append(f"  软部位仅报告：衣物碰家具{len(row['clothCollision']['issues'])}项、自身{len(row['clothCollision']['selfIssues'])}项，"
                                   f"软饰物碰家具{len(row['accessoryCollision']['issues']) - len(row['accessoryCollision']['blockingIssues'])}项，"
                                   f"穿地{len(row['floor']['issues']) - len(row['floor']['blockingIssues'])}项；帧跳变{len(row['instability'])}帧，待真窗口")
                message = f"{room}号房手部验收={report['handsAccepted']}；完整动作验收={report['motionAccepted']}\n" + '\n'.join(summary)
                print(message)
                self.assertTrue(report['handsAccepted'], message)
                self.assertTrue(report['motionAccepted'], message)

    def test_shared_soft_obstacle_constraints(self):
        report = self._report('soft_obstacles.test.js', 'LESWI_SOFT_OBSTACLES_REPORT')
        self.assertTrue(report.get('ok'), report)
        self.assertGreaterEqual(report['checks'], 12)
