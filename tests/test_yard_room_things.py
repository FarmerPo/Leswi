"""The bedrooms' things, shapes only: their sizes as drawn in the yard's real grids, and what each returns."""
import functools
import http.server
import pathlib
import shutil
import tempfile
import threading
import unittest

from memorynet.web import find_edge
from tests.edge_flags import HEADLESS
from tests.yard_server import run_edge
from tests import test_yard_first_person

YARD = test_yard_first_person.YARD

SCRIPT = r'''
import { Grid, C, pal, WORLD } from './yard_world.js';
import * as R from './yard_room_things.js';
const check = (ok, message) => { if (!ok) throw Error(message); };
try {
  const m = WORLD.metersPerUnit, U = v => v / m, F0 = WORLD.house.floor;
  check(R.ROOM_M === m, 'room things use the yard scale');
  let threw = false; try { R.makeBed({ G1: new Grid(1, -0.6), G05: new Grid(0.5, 0) }, { ...C }, {}); } catch { threw = true; }
  check(threw, 'a colour not yet registered is named, not drawn as nothing');
  for (const [n, [hex, jit, o]] of Object.entries(R.ROOM_COLORS)) C[n] = pal(n, hex, jit, o);
  check(R.ROOM_THING_COLORS.every(n => C[n]), 'every colour used is registered');
  const grids = () => ({ G1: new Grid(1, -0.6), G05: new Grid(0.5, 0) });
  // (what was drawn, in metres: [x0, y0, z0, x1, y1, z1]; only some colours if asked)
  const ext = (gs, only, above = -1e9) => { const b = [1e9, 1e9, 1e9, -1e9, -1e9, -1e9];
    for (const G of Object.values(gs)) for (const [i, j, k, c] of G.cells()) { if ((only && !only.includes(c)) || G.oy + j * G.s < above) continue;
      const s = G.s, lo = [i * s, G.oy + j * s, k * s], hi = [lo[0] + s, lo[1] + s, lo[2] + s];
      for (let a = 0; a < 3; a++) { b[a] = Math.min(b[a], lo[a]); b[a + 3] = Math.max(b[a + 3], hi[a]); } }
    return b.map(v => v * m); };
  const near = (a, b, tol, what) => check(Math.abs(a - b) <= tol, what + ': ' + a.toFixed(3) + ' m, want ' + b);
  const G1 = 0.035, G05 = 0.02;

  // the bed, straight and turned
  let g = grids(), bed = R.makeBed(g, C, { x: 0, y: F0, z: 0 }), e = ext(g);
  near(e[3] - e[0], 2.0, G1, 'bed length'); near(e[5] - e[2], 1.2, G1, 'bed width'); near(e[4] - F0 * m, 0.95, G1, 'headboard height');
  check(bed.info.head === 'east', 'unturned bed has its head east');
  const lie = bed.extra.lie; near(lie.seatY * m, 0.5, 0.001, 'lying height');
  const pillow = ext(g, [C.sheet, C.cream2]); check(pillow[3] > e[3] - 0.15, 'pillow at the head end');
  const onTop = ext(g, [C.sheet, C.cream2], F0 + U(0.5)); near(lie.headPoint[0] * m, (onTop[0] + onTop[3]) / 2, 0.03, 'headPoint on the pillow'); check(lie.hip[0] < lie.headPoint[0] && lie.hip[2] === 0, 'hip below the head, mid-bed');
  check(lie.hip[1] === lie.seatY && lie.exits.length === 2 && lie.exits.every(p => p[1] === 0 && p[0] === lie.hip[0]), 'an exit each side, beside the hips, on the floor');
  // (the lie points are the Group's: from the footprint's middle; getting up stands at least 0.3 m clear of the bed)
  const clear = (b, p) => Math.max(b.rect[0] - p[0], p[0] - b.rect[2], b.rect[1] - p[1], p[1] - b.rect[3]) * m;
  const atWorld = (b, v) => [(b.rect[0] + b.rect[2]) / 2 + v[0], (b.rect[1] + b.rect[3]) / 2 + v[2]];
  for (const p of lie.exits) check(clear(bed, atWorld(bed, p)) >= 0.3, 'exit clear of the bed');
  g = grids(); const turned = R.makeBed(g, C, { x: 40, y: F0, z: 20, rot: 90 }); e = ext(g);
  near(e[5] - e[2], 2.0, G1, 'turned bed length runs along z'); check(turned.info.head === 'north', 'turned bed reports its head north');
  check(Math.abs((turned.rect[3] - turned.rect[1]) * m - 2.0) < 0.001, 'turned footprint');
  const tl = turned.extra.lie, tp = ext(g, [C.sheet, C.cream2], F0 + U(0.5));
  check(tl.headPoint[2] < tl.hip[2] && Math.abs(tl.headPoint[0]) < 1e-9, 'turned bed: the pillow end north of the hips');
  check((atWorld(turned, tl.headPoint)[1]) * m > tp[2] && atWorld(turned, tl.headPoint)[1] * m < tp[5], 'turned bed: headPoint over the pillow');
  for (const p of tl.exits) check(clear(turned, atWorld(turned, p)) >= 0.3, 'turned exit clear of the bed');

  // the chair, turned half round: faces north, yaw 0 as the seat code means it
  g = grids(); const chair = R.makeRoomChair(g, C, { x: 100, y: F0, z: 50, rot: 180 }); e = ext(g);
  near(e[3] - e[0], 0.46, G1, 'chair width'); near(e[4] - F0 * m, 0.88, G1, 'chair back height');
  check(chair.info.facing[0] === 0 && chair.info.facing[1] === -1, 'chair turned half round faces north');
  const back = ext(g, null, F0 + U(0.5)); check(back[2] > (50 + U(0.15)) * m, 'chair back on the side away from its facing');
  const sp = chair.extra.seat.points[0];
  check(sp.yaw === 0 && sp.stand[2] < -U(0.23) && sp.stand[1] === 0, 'stands in front, to the north');
  near(sp.sit[1] * m, 0.43, 0.001, 'hips at seat height'); check(sp.sit[2] > 0 && sp.sit[2] < U(0.23), 'hips toward the back half');
  check(sp.boxes.length === 2 && sp.boxes[1][0][2] > 0 && sp.boxes[1][0][1] === sp.sit[1], 'boxes: the seat, and the back above it on the south');
  check(sp.boxes.every(([a, b]) => a.every((v, i) => v < b[i])), 'boxes run low corner to high');

  // the stone step outside a door: 1.2 x 0.5 m, 0.42 m high; sits and stands as the chair does
  g = grids(); const step = R.makeStoneStep(g, C, { x: 140, y: F0, z: 60, rot: 0 }); e = ext(g);
  near(e[3] - e[0], 1.2, G1, 'step width'); near(e[5] - e[2], 0.5, G1, 'step depth'); near(e[4] - F0 * m, 0.42, G1, 'step height');
  check(step.info.kind === 'step' && step.info.facing[0] === 0 && step.info.facing[1] === 1, 'unturned step faces south, out of the door');
  const st = step.extra.seat.points[0];
  check(st.stand[1] === 0 && st.stand[2] > U(0.25), 'one stands in front of the stone');
  near(st.sit[1] * m, 0.42, 0.001, 'hips on the stone top'); check(st.sit[2] < 0 && st.sit[2] > -U(0.25), 'hips toward the back half');
  check(st.boxes.length === 1 && st.boxes[0][1][1] === st.sit[1], 'one box, up to the stone top');
  check(clear(step, atWorld(step, st.stand)) >= 0.23, 'the place one stands is clear of the stone');
  check(Math.abs(Math.abs(st.yaw) - Math.PI) < 1e-9, 'sitting faces out of the door (yaw 0 faces north, so south is pi)');
  g = grids(); const stepN = R.makeStoneStep(g, C, { x: 140, y: F0, z: 60, rot: 180 });
  check(stepN.info.facing[1] === -1 && stepN.extra.seat.points[0].yaw === 0, 'turned half round it faces north');

  // the nightstand and lamp
  g = grids(); const lights = [], lamp = R.makeNightstandLamp(g, C, { x: 0, y: F0, z: 0 }, lights); e = ext(g);
  near(e[3] - e[0], 0.45, G1, 'nightstand width'); check(lights.length === 1 && lights[0] === lamp.info.light, 'lamp gives one light');
  const shade = ext(g, [C.lamp]), L = lights[0].p;
  check(L[0] * m > shade[0] && L[0] * m < shade[3] && L[1] * m > shade[1] && L[1] * m < shade[4] && L[2] * m > shade[2] && L[2] * m < shade[5], 'light inside the shade');
  near(L[1] * m - F0 * m, 0.78, 0.001, 'bulb height'); check(shade[1] > F0 * m + 0.55, 'shade above the nightstand top');
  const lp = lamp.info.lamp.p; check(Math.hypot(lp[0] - L[0], lp[1] - (L[1] - F0), lp[2] - L[2]) < 1e-9 && lamp.info.lamp.k === lights[0].k, 'the wick in the Group frame');

  // Full-width front door; framework owns the eastward rail and aperture.
  g = grids(); const leaf = R.makeDoorLeaf(g, C, { x: 300, y: F0, z: 200 }); e = ext(g, [C.plank, C.plank2, C.plankD]);
  near(e[3] - e[0], 1.4, G05, 'single front leaf width'); near(e[4] - F0 * m, 2.28, G05, 'leaf height');
  check(leaf.info.kind === 'pocket' && !('hinge' in leaf.info), 'no inward-opening hinge remains');
  near(leaf.info.open[0] * m, 1.4, 1e-9, 'front leaf moves east one doorway width');
  check(leaf.info.open[1] === 0 && leaf.info.open[2] === 0, 'door cannot swing into room');
  near((leaf.info.aperture[1] - leaf.info.aperture[0]) * m, 1.4, 1e-9, 'doorway unchanged');
  const sign = ext(g, [C.signFace, C.timberD]), I = leaf.info.sign;
  near(sign[3] - sign[0], 0.3, G05, 'sign width'); near(sign[4] - sign[1], 0.2, G05, 'sign height');
  near((sign[1] + sign[4]) / 2 - F0 * m, 1.5, G05, 'sign middle 1.5 m up');
  check(I.normal[1] === 1 && I.w < U(0.3), 'sign reports its blank face');

  // the curtains on a 1.2 m front window: the room side is -z there
  const win = { x: 500, y: F0, z: 120, rot: 180 }, top = U(2.0), bottom = U(1.0);
  g = grids(); const rod = R.makeCurtainRod(g, C, win, { width: U(1.2), top }); e = ext(g);
  check(rod.y > top && e[3] - e[0] > 1.2 + 0.24, 'rod above and past the window');
  const panels = [-1, 1].map(side => { const gs = grids(), p = R.makeCurtainPanel(gs, C, win, { width: U(1.2), top, bottom, side }); return { p, e: ext(gs) }; });
  for (const { p, e } of panels) {
    near(e[3] - e[0], 0.72, G05, 'panel width closed'); check(e[1] < (F0 + bottom) * m - 0.1 && e[4] > (F0 + top) * m + 0.08, 'panel covers the window top to bottom');
    check(e[5] < 120 * m && e[2] > 120 * m - 0.2, 'panel hangs on the room side, near the wall');
    near(Math.hypot(...p.info.along), 1, 1e-9, 'along is a unit direction');
    const open = [p.info.anchor[0] + p.info.along[0] * p.info.width * p.info.openScale];
    near(Math.abs(open[0] - p.info.anchor[0]) * m, 0.16, 0.001, 'opened panel bunches to 0.16 m');
  }
  const [west, east] = [...panels].sort((a, b) => a.e[0] - b.e[0]);
  check(west.e[3] <= east.e[0] + G05 && east.e[0] - west.e[3] < G05 + 0.001, 'the two panels meet in the middle without overlapping');
  check(panels[0].p.info.along[0] !== panels[1].p.info.along[0], 'panels open to opposite sides');
  // (the Group moved and squeezed as `open` says: 0.16 m left, its outer edge still at the window's end)
  for (const { p, e } of panels) {
    const I = p.info, [ox, , oz] = I.closed.position, [nx, , nz] = I.open.position, xs = [p.rect[0], p.rect[2]].map(x => nx + (x - ox) * I.open.scale[0]);
    check(I.open.scale[1] === 1 && I.open.scale[2] === 1 && nz === oz, 'a front window opens along x');
    near((Math.max(...xs) - Math.min(...xs)) * m, 0.16, 0.001, 'opened panel 0.16 m');
    check(xs.some(x => Math.abs(x - I.anchor[0]) < 1e-9), 'opened panel keeps to its outer end');
    near(I.window.width * m, 1.2, 1e-9, 'window width'); check(Math.abs(I.window.axis[0]) === 1 && I.window.center[0] === 500, 'window middle and rail axis');
  }

  // the balcony door, two sliding leaves: closed they meet, open they clear the 1.4 m doorway, on the room side (+z)
  const slid = [-1, 1].map(side => { const gs = grids(), s = R.makeSlidingLeaf(gs, C, { x: 700, y: F0, z: 300 }, { side }); return { s, e: ext(gs) }; });
  for (const { s, e } of slid) {
    near(e[3] - e[0], 0.72, G05, 'slider width'); near(e[4] - F0 * m, 2.28, G05, 'slider height'); check(e[2] >= 300 * m, 'slider on the room side');
    const inner = s.info.side > 0 ? e[0] / m + s.info.open[0] : e[3] / m + s.info.open[0];
    check(Math.abs(inner - 700) >= U(0.7) - 1e-9 && s.info.open[2] === 0, 'open clears the doorway');
    check(s.info.pane.w > U(0.5) && s.info.pane.h > U(2.0) && s.info.pane.normal[1] === 1, 'a glass pane in the frame');
  }
  check(Math.abs(slid[0].e[3] - slid[1].e[0]) < G05, 'closed leaves meet in the middle');
  document.body.textContent = 'YARD_ROOM_THINGS_OK';
} catch (e) { document.body.textContent = 'FAILED: ' + e.stack; }
'''


class YardRoomThingsTests(unittest.TestCase):
    def test_shapes_sizes_and_returns(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行房间家具外形检查')
        with tempfile.TemporaryDirectory(prefix='leswi-yard-room-', ignore_cleanup_errors=True) as folder:
            root = pathlib.Path(folder)
            shutil.copytree(YARD, root, dirs_exist_ok=True)
            world = (YARD / 'yard_world.js').read_text(encoding='utf-8')
            (root / 'yard_world.js').write_text(world + '\nexport { Grid, C, pal };\n', encoding='utf-8')
            (root / 'check.html').write_text('<meta charset="utf-8"><body><script type="module">' + SCRIPT + '</script>', encoding='utf-8')

            class Handler(http.server.SimpleHTTPRequestHandler):
                def log_message(self, *args):
                    pass

            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Handler, directory=str(root)))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                result = run_edge([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                    '--disable-background-networking',
                    '--user-data-dir=' + str(root / 'profile'), '--dump-dom', '--virtual-time-budget=5000',
                    f'http://127.0.0.1:{server.server_port}/check.html'], timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr[-1000:])
                self.assertIn('<body>YARD_ROOM_THINGS_OK</body>', result.stdout, result.stdout[-2000:])
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
