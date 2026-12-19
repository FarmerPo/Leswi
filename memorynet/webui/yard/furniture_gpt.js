import * as roomShapes from './rooms/room-2-design.js';
// GPT's modern Nordic workstation. Shapes only; interaction and contact planes stay frozen.
import { FURNITURE_SPEC } from './furniture_spec.js';
export const colors = {};

function drawDesk({ box, colors: C, spec: S }) {
  const top = S.desk.top;
  box(-0.60, top - 0.03, -0.30, 0.60, top, 0.30, C.cream2);
  // Recessed oak underside and graphite steel: no decorative bar at knee height.
  box(-0.57, top - 0.048, -0.28, 0.57, top - 0.03, 0.27, C.plank2);
  for (const x of [-0.55, 0.55]) for (const z of [-0.245, 0.08])
    box(x - 0.017, 0, z - 0.017, x + 0.017, top - 0.035, z + 0.017, C.iron);
  box(-0.55, 0.66, -0.27, 0.55, top - 0.04, -0.24, C.iron);
}
function drawComputer({ box, colors: C, spec: S }) {
  const [x0, y0, z0, x1, y1, z1] = S.computer.keyboard.bounds, edge = 0.015;
  box(x0 - edge, y0, z0 - edge, x1 + edge, y1, z1, C.iron);
  box(x0 + 0.01, y1 - 0.008, z0 + 0.01, x1 - 0.01, y1, z1 - 0.01, C.cream2);
  const [sx, sy, sz] = S.desk.screen.position;
  box(-0.12, S.desk.top, -0.24, 0.12, S.desk.top + 0.017, -0.07, C.iron);
  box(-0.017, S.desk.top + 0.017, -0.20, 0.017, sy - 0.08, -0.17, C.iron);
  box(sx - 0.27, sy - 0.18, sz - 0.034, sx + 0.27, sy + 0.18, sz, C.iron);
  // The runtime screen overlay still owns live contents; these are casing inlays only.
  box(sx - 0.245, sy - 0.155, sz - 0.015, sx + 0.245, sy + 0.155, sz, C.plankD);
  box(sx + 0.09, sy - 0.175, sz - 0.015, sx + 0.19, sy - 0.158, sz, C.cream);
  box(sx + 0.22, sy - 0.175, sz - 0.015, sx + 0.24, sy - 0.158, sz, C.cream2);
}

export function draw(kind, args) {
  const fn = { desk: drawDesk, computer: drawComputer, ...roomShapes }[kind];
  if (!fn) return false;
  if (kind === 'chair') { const box = args.box; args = { ...args, box: (x0,y0,z0,x1,y1,z1,c) => box(-x1,y0,-z1,-x0,y1,-z0,c) }; }
  return fn(args) !== false;
}
