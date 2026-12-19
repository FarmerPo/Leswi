// Moon-white / ink-green study. The framework owns all interaction metadata.
import { FURNITURE_SPEC as S } from './furniture_spec.js';
export const colors = {};
function drawDesk({ box: b, colors: C }) {
  const [x0, z0, x1, z1] = S.desk.footprint, h = S.desk.top;
  b(x0, h - 0.034, z0, x1, h - 0.017, z1, C.iron);
  b(x0, h - 0.017, z0, x1, h, z1, C.cream);
  for (const x of [-0.565, 0.531]) for (const z of [-0.255, 0.08])
    b(x, 0, z, x + 0.034, h - 0.034, z + 0.034, C.iron);
  for (const x of [-0.565, 0.531]) b(x, h - 0.068, -0.255, x + 0.034, h - 0.034, 0.114, C.iron);
  // Closed notebook outside the contact patch; paired bookmarks are flush brass inlays.
  b(0.542, h, -0.20, 0.593, h + 0.017, 0.015, C.plank2);
  for (const z of [-0.165, -0.045]) {
    b(0.545, h, z, 0.562, h + 0.017, z + 0.05, C.brass);
    b(0.575, h, z, 0.592, h + 0.017, z + 0.05, C.brass);
    for (const edge of [z, z + 0.033]) {
      b(0.545, h, edge, 0.568, h + 0.017, edge + 0.017, C.brass);
      b(0.569, h, edge, 0.592, h + 0.017, edge + 0.017, C.brass);
    }
  }
}
function drawComputer({ box: b, colors: C }) {
  const [x0, y0, z0, x1, y1, z1] = S.computer.keyboard.bounds;
  b(x0 - 0.015, y0, z0 - 0.015, x1 + 0.015, y1, z1, C.iron);
  for (let x = x0 + 0.015; x < x1 - 0.02; x += 0.04) for (let z = z0 + 0.01; z < z1 - 0.015; z += 0.04)
    b(x, y1 - 0.009, z, x + 0.025, y1, z + 0.025, C.cream);
  b(-0.09, y1 - 0.009, 0.275, 0.09, y1, 0.295, C.plank2);
  const screen = S.computer.surfaces.find(s => s.axis === 2), [a, c, d, e] = screen.span, p = screen.plane;
  b(a - 0.017, c - 0.017, p - 0.034, d + 0.017, e + 0.017, p, C.iron);
  b(a, c, p - 0.017, d, e, p, C.plankD);
  for (const [y, end] of [[1.12, 0.13], [1.08, 0.05], [1.04, 0.15]]) {
    b(-0.19, y, p - 0.01, -0.155, y + 0.017, p + 0.008, C.plank2);
    b(-0.13, y, p - 0.01, end, y + 0.017, p + 0.008, C.cream2);
  }
  b(-0.19, 0.96, p - 0.01, -0.173, 0.987, p + 0.008, C.brass);
  b(-0.017, S.desk.top, p - 0.06, 0.017, c, p - 0.026, C.iron);
  b(-0.12, S.desk.top, p - 0.10, 0.12, S.desk.top + 0.017, p + 0.035, C.iron);
}
function drawBed({ box: b, colors: C, style = {} }) {
  const cover = C[style.cover] || C.cream, edge = C[style.cover2] || C.plank2;
  b(-0.87, 0, -0.46, 0.87, 0.13, 0.46, C.iron);
  b(-0.97, 0.13, -0.585, 0.94, 0.30, 0.585, C.plank2);
  b(-0.97, 0.30, -0.585, 0.91, 0.50, 0.585, cover);
  b(-0.97, 0.32, -0.585, -0.65, 0.50, 0.585, edge);
  for (const z of [-0.585, 0.568]) b(-0.97, 0.31, z, 0.44, 0.50, z + 0.017, edge);
  b(0.45, 0.30, -0.55, 0.91, 0.50, 0.55, C.sheet);
  b(0.50, 0.50, -0.30, 0.84, 0.61, 0.30, C.sheet);
  b(0.54, 0.59, -0.27, 0.80, 0.62, 0.27, C.cream);
  b(0.93, 0.13, -0.585, 1.00, 0.90, 0.585, C.plankD);
  for (const z of [-0.551, 0.017]) b(0.913, 0.48, z, 0.948, 0.88, z + 0.534, C.plank2);
}
// Room recipes face +z; the contract adapter reverses the chair for motion checks.
function drawChair({ box: b, colors: C }) {
  for (const x of [-0.213, 0.179]) for (const z of [-0.213, 0.179])
    b(x, 0, z, x + 0.034, 0.396, z + 0.034, C.iron);
  b(-0.23, 0.396, -0.23, 0.23, 0.413, 0.23, C.iron);
  b(-0.23, 0.413, -0.23, 0.23, 0.43, 0.23, C.plank2);
  for (const x of [-0.213, 0.179]) b(x, 0.413, -0.23, x + 0.034, 0.85, -0.196, C.iron);
  b(-0.23, 0.68, -0.23, 0.23, 0.88, -0.196, C.plankD);
  b(-0.196, 0.697, -0.196, 0.196, 0.863, -0.179, C.plank2);
}
function drawLamp({ box: b, colors: C }) {
  b(-0.18, 0, -0.16, 0.18, 0.10, 0.16, C.iron);
  b(-0.225, 0.10, -0.20, 0.225, 0.533, 0.20, C.plank2);
  b(-0.225, 0.533, -0.20, 0.225, 0.55, 0.20, C.cream);
  b(-0.191, 0.14, 0.191, 0.191, 0.495, 0.208, C.plankD);
  b(-0.174, 0.157, 0.20, 0.174, 0.478, 0.217, C.plank2);
  b(-0.065, 0.43, 0.217, 0.065, 0.447, 0.234, C.brass);
  // The diffuser encloses the framework's actual bulb (-.075,.78,-.05).
  b(-0.145, 0.55, -0.12, -0.005, 0.567, 0.02, C.iron);
  b(-0.092, 0.567, -0.067, -0.058, 0.72, -0.033, C.brass);
  b(-0.195, 0.70, -0.17, 0.045, 0.85, 0.07, C.cream);
  b(-0.178, 0.717, -0.153, 0.028, 0.833, 0.053, C.lamp);
  b(-0.195, 0.70, -0.17, 0.045, 0.717, 0.07, C.iron);
}
function drawBaseboard({ box: b, colors: C, spec }) {
  const w = spec.surface.width;
  // Repaint the old tall dado into the wall; only a quiet 68 mm baseboard remains.
  b(0, 0, 0, w, 0.9, 0.034, C.cream);
  b(0, 0, 0, w, 0.068, 0.034, C.cream2);
}
function drawDoor({ box: b, colors: C }) {
  b(-0.70, 0, -0.06, 0.70, 2.28, 0.025, C.plankD);
  b(-0.666, 0.034, -0.077, 0.666, 2.246, 0.042, C.plank2);
  // Flush inlays and recessed pulls keep both faces inside the locked sliding envelope.
  for (const [z0, z1] of [[-0.094, -0.06], [0.016, 0.05]]) {
    b(-0.52, 0.034, z0, -0.418, 2.246, z1, C.cream);
    b(-0.384, 0.034, z0, -0.35, 2.246, z1, C.brass);
    b(-0.20, 0.88, z0, -0.098, 1.22, z1, C.iron);
    b(-0.183, 0.897, z0, -0.149, 1.203, z1, C.brass);
  }
}
function drawShelf({ box: b, colors: C }) {
  const wood = C.oak || C.cream2;
  b(-0.46, 0, -0.12, 0.46, 0.10, 0.12, C.iron);
  b(-0.50, 0.10, -0.15, 0.50, 0.90, -0.116, C.plankD);
  for (const x of [-0.50, 0.466]) b(x, 0.10, -0.15, x + 0.034, 0.90, 0.15, wood);
  for (const y of [0.10, 0.46, 0.866]) b(-0.50, y, -0.15, 0.50, y + 0.034, 0.15, wood);
  b(-0.017, 0.134, -0.116, 0.017, 0.866, 0.15, wood);
  // Leave two cubbies partly empty; the books remain within the movable shelf.
  for (const [i, x] of [-0.42, -0.33, -0.24, 0.09, 0.18, 0.27].entries()) {
    const y = i < 3 ? 0.134 : 0.494;
    b(x, y, -0.08, x + 0.065, y + 0.24 + (i % 3) * 0.025, 0.10, [C.plank2, C.cream, C.cream2][i % 3]);
    b(x + 0.012, y + 0.05, 0.10, x + 0.05, y + 0.067, 0.117, C.brass);
  }
  b(0.13, 0.134, -0.05, 0.39, 0.19, 0.11, C.cream);
  b(0.13, 0.19, -0.05, 0.39, 0.207, 0.11, C.plank2);
}
function drawPlant({ box: b, colors: C }) {
  const leaf = C.leaf || C.plank2, dark = C.leafD || C.plankD;
  b(-0.14, 0, -0.14, 0.14, 0.04, 0.14, C.iron);
  b(-0.17, 0.04, -0.17, 0.17, 0.31, 0.17, C.cream2);
  b(-0.19, 0.28, -0.19, 0.19, 0.35, 0.19, C.cream);
  b(-0.15, 0.34, -0.15, 0.15, 0.36, 0.15, C.plankD);
  b(-0.025, 0.35, -0.025, 0.025, 1.34, 0.025, C.oak || C.cream2);
  for (const [i, y] of [0.55, 0.79, 1.03, 1.27].entries()) {
    const s = i % 2 ? -1 : 1;
    b(Math.min(0, s * 0.22), y, -0.09, Math.max(0, s * 0.22), y + 0.12, 0.09, leaf);
    b(-0.09, y + 0.10, -0.22, 0.09, y + 0.22, 0.16, dark);
  }
}
function drawRug({ box: b, colors: C }) {
  b(-0.80, 0, -0.60, 0.80, 0.02, 0.60, C.cream2);
  b(-0.73, 0, -0.53, 0.73, 0.02, 0.53, C.plank2);
  b(-0.69, 0, -0.49, 0.69, 0.02, 0.49, C.cream);
  for (const x of [-0.55, 0.50]) b(x, 0, -0.38, x + 0.05, 0.02, 0.38, C.plank2);
}
function drawLowTable({ box: b, colors: C }) {
  const wood = C.oak || C.cream2;
  for (const x of [-0.35, 0.316]) for (const z of [-0.15, 0.116]) b(x, 0, z, x + 0.034, 0.31, z + 0.034, C.iron);
  b(-0.40, 0.31, -0.20, 0.40, 0.36, 0.20, wood);
}
function drawScroll({ box: b, colors: C }) {
  b(-0.25, 0.97, -0.04, 0.25, 2.07, 0, C.oak || C.cream2);
  b(-0.216, 1.004, 0, 0.216, 2.036, 0.017, C.cream);
  // Abstract moon and two quiet mountain silhouettes, all within the frame.
  b(0.06, 1.78, 0.017, 0.16, 1.90, 0.04, C.brass);
  for (const [x, y, w] of [[-0.19, 1.12, 0.14], [-0.14, 1.24, 0.08], [0.02, 1.12, 0.17], [0.07, 1.24, 0.07]])
    b(x, 1.08, 0.017, x + w, y + 0.05, 0.04, C.plank2);
}
export function draw(kind, args) {
  if (kind === 'door') {
    if (args.context?.variant !== 'pocket') return false;
    drawDoor(args); return true;
  }
  const fn = { desk: drawDesk, computer: drawComputer, bed: drawBed, chair: drawChair, lamp: drawLamp, baseboard: drawBaseboard,
    shelf: drawShelf, plant: drawPlant, rug: drawRug, lowtable: drawLowTable, scroll: drawScroll }[kind];
  if (!fn) return false;
  if (kind === 'chair') { const box = args.box; args = { ...args, box: (x0,y0,z0,x1,y1,z1,c) => box(-x1,y0,-z1,-x0,y1,-z0,c) }; }
  fn(args); return true;
}
