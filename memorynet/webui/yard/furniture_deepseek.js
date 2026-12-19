// DeepSeek's fourth room. One style for the whole room: mid-century modern (American west coast and
// Danish, 1950s-60s). Warm white walls, a walnut dado to 0.9 m, pale oak boards on the floor, black
// iron legs on the desk, walnut on the bed, the chair and the nightstand, and brass as the only metal
// that shines. The mustard quilt is the room's one large colour; the east window's morning is the one
// light. Nothing here is a plank, a groove or a joint that a 1950s workshop would not have cut.
//
// Since GPT's single entry (2026-11-15 evening) every piece this room shows is drawn here through
// draw(kind, …): desk, computer, bed, chair, lamp (the nightstand and its lamp), floor, baseboard,
// and since the room was still half empty, the six flat-and-low decor kinds: rug, shelf, plant,
// scroll, cushion and low table (2026-11-15 late). Those six carry no seat, no light, no state --
// they are drawn only, and the rug and the scroll do not block walking at all.
// The front door came last: once GPT had turned it into a leaf that slides east into the wall, its
// envelope stopped moving and the leaf could be drawn here too (draw('door'), context.variant
// 'pocket'). The balcony door is still the common slider and this file returns false for it.
//
// Contract: shapes only, in metres. The framework owns the seat, the lying point, the hands, the
// screen point, the bulb, the clearances and the lamp count; this file hands in box(), colours and the
// frozen spec. Anything outside the spec envelope is refused by the framework, not clipped here.
import { FURNITURE_SPEC } from './furniture_spec.js';
export const colors = {};

const CELL = 0.017034;                        // one G05 cell in metres (0.5 yard unit)
const FLOOR = 0.068135;                       // one G2F cell in metres (2 yard units): the floor is coarse


// ---- what is on the glass, in cells from its top-left corner: mostly dark, a tab strip, one caret
function glass(x, y, C) {
  const row = Math.round((y - 0.897) / CELL), col = Math.round((x + 0.222) / CELL);
  if (row === 0) return col >= 0 && col <= 6 ? C.stone2 : C.iron;     // a tab strip, not a title bar
  if (row === 2 && col >= 0 && col <= 1) return C.moss;              // the caret, where the typing goes
  const lines = [[3, 3, 14], [5, 3, 8], [7, 3, 17], [9, 3, 11], [11, 3, 6], [13, 3, 13], [15, 4, 9]];
  for (const [r, c0, c1] of lines) if (row === r && col >= c0 && col <= c1) return C.stoneD;
  return C.iron;
}

// The back strip is the only place a tall thing may stand: rounding a box to cells pushes its far
// edge out by up to half a cell, and the contact patch ends at z = -0.24. Everything on the top
// therefore starts at z = -0.30 and stops at -0.275 (0.035 m of room before the patch edge).
const BACK = -0.275;
function drawDeskShape({ box, colors: C, spec: S }) {
  const t = S.desk.top;                        // 0.74: the height every piece and the sitter agree on
  const under = t - 0.034;                     // the plate: two cells, 34 mm, white sheet on a walnut band
  // 1. The top: one pale sheet all the way across, a walnut band round the edge and one cell of
  //    walnut underneath. From the chair it is a wooden edge carrying a white top, which is how a
  //    1950s laminated desk is built - and it keeps the top from reading as a plastic slab.
  box(-0.60, under, -0.30, 0.60, t, 0.30, (x, y, z) => {
    if (y < t - 0.017) return C.timberD;                                  // the band, seen from a chair
    if (Math.abs(x) > 0.583 || Math.abs(z) > 0.283) return C.timberD;     // the same band, from above
    return C.sheet;                                                       // one sheet, no joints
  });
  // 2. A small brass plate let into the front band, in line with the pull below it: the one bright
  //    point on the top, and the mark that says whose desk this is.
  box(0.437, under, 0.283, 0.478, t - 0.017, 0.30, C.brass);
  // 3. Four legs, 34 mm square at the top tapering to 18 mm at the floor, splaying 15 mm outward and
  //    15 mm farther south/north. The taper is drawn cell by cell: a plain box would make a scaffold
  //    post out of a desk leg. A brass glide on the bottom cell is the only warm thing down there.
  for (const sx of [-1, 1]) for (const sz of [-1, 1]) {
    const x0 = sx > 0 ? 0.535 : -0.592, x1 = sx > 0 ? 0.592 : -0.535;
    const z0 = sz > 0 ? 0.235 : -0.292, z1 = sz > 0 ? 0.292 : -0.235;
    box(x0, 0, z0, x1, under, z1, (x, y, z) => {
      const p = (under - y) / under;                       // 0 at the plate, 1 at the floor
      const cx = sx * (0.555 + 0.015 * p), cz = sz * (0.255 + 0.015 * p), h = 0.017 - 0.008 * p;
      if (Math.abs(x - cx) > h || Math.abs(z - cz) > h) return 0;
      return y < 0.014 ? C.brass : C.iron;
    });
  }
  // 4. One low stretcher at the back carrying the cable. Nothing crosses in front of the knees.
  box(-0.570, 0.095, -0.278, 0.570, 0.129, -0.236, C.iron);
  // 5. One walnut drawer on the right, clear of the knees, a lighter cell along its top edge and a
  //    brass bar pull - not a knob, and not a second colour.
  box(0.36, 0.60, -0.20, 0.53, under, 0.20, (x, y) => (y > under - 0.017 ? C.plankD : C.timberD));
  box(0.40, 0.655, 0.20, 0.50, 0.674, 0.224, C.brass);
  // 6. On the back strip: a stone-grey pot with moss, an open notebook, a white mug with a brass rim,
  //    a brass pen, and the cable down behind the screen. Nothing stands proud of the contact patch.
  box(-0.36, t, -0.30, -0.30, t + 0.017, BACK, (x, y) => (y > t + 0.009 ? C.cream2 : C.stoneD));  // pot
  // (the moss spills over the pot's own left edge and no further: 6 mm past z = -0.30 was the whole
  //  reason this file was refused by the common gate, and the gate is right to refuse it)
  box(-0.365, t + 0.017, -0.30, -0.295, t + 0.034, BACK + 0.001, C.moss);
  box(-0.24, t, -0.30, -0.10, t + 0.017, BACK, (x, y, z) =>
    (x < -0.222 ? C.timberD : C.cream));                                                        // notebook, spine left
  box(0.02, t, -0.30, 0.08, t + 0.034, BACK, (x, y) => (y > t + 0.026 ? C.brass : C.sheet));     // mug, brass rim
  box(0.10, t, -0.30, 0.17, t + 0.017, BACK + 0.017, C.brass);                                   // pen
  box(0.235, t, -0.30, 0.259, t + 0.017, BACK + 0.017, C.iron);                                  // cable, flat
  box(0.235, t + 0.017, -0.30, 0.259, t + 0.034, -0.26, C.iron);                                 // cable, up to the screen
}

function drawComputerShape({ box, colors: C, spec: S }) {
  const t = S.desk.top, key = S.computer.surfaces[0].plane;
  // A flat foot and a two-cell neck: the screen stands up without a wooden stand under it.
  box(-0.10, t, -0.225, 0.10, t + 0.017, -0.145, C.iron);
  box(-0.017, t + 0.017, -0.205, 0.017, 0.90, -0.16, C.iron);
  // The screen: one graphite body, and a front layer that is a one-cell bezel around the glass -
  // 17 mm all round, which is what makes it look current rather than like a CRT.
  // Drawn to the cell edges of the contract's screen rectangle, not to its rounded metres: the grid
  // rounds out, so a body asked for at 0.24 m stops a cell short of 0.24 m and leaves a corner open.
  box(-0.25, 0.87, -0.185, 0.25, 1.21, -0.13, C.iron);
  box(-0.25, 0.87, -0.15, 0.25, 1.21, -0.13, (x, y) => {
    if (Math.abs(x) > 0.225 || y < 0.895 || y > 1.19) return C.iron;   // the bezel, one cell
    return glass(x, y, C);
  });
  // One small power light in the bezel's lower right, brass - the second and last warm mark.
  box(0.20, 0.876, -0.152, 0.216, 0.892, -0.13, C.brass);
  // The keyboard: a graphite case one cell proud of the contact patch all round, pale caps with
  // graphite gaps. Caps and gaps are both solid at the agreed height, so no grid offset can open a
  // hole in the contact patch.
  box(-0.285, t, 0.15, 0.285, key, 0.30, (x, y, z) => {
    if (y < t + 0.010) return C.iron;                   // the case under the caps
    if (z < 0.17 || z > 0.30) return C.iron;            // the case's rim
    const qx = Math.round(x / CELL), qz = Math.round((z - 0.15) / CELL);
    if (qz < 2) return C.iron;                          // a slim function row
    return qx % 3 === 2 ? C.iron : C.sheet;             // pale caps, graphite gaps
  });
}


// ---- the bed: long axis x, head at +x, lying at 0.50 m. A walnut band on four tapered walnut legs,
// a white mattress, the mustard quilt from the foot to x = 0.30 with a turned-back sheet past it, one
// pillow, one slim headboard with a single brass line, a low footboard. The quilt hangs a hand's
// width down both sides, but never above 0.54 m: that band is where the sitter's feet go.
function drawBedShape({ box, colors: C, spec: S, style = {} }) {
  const quilt = C[style.cover] || C.cream2, edge = C[style.cover2] || C.plankD, sheet = C.sheet || C.cream;
  // (four legs, 34 mm at the frame tapering to 17 mm on the floor, splayed 8 mm outward)
  for (const sx of [-1, 1]) for (const sz of [-1, 1]) {
    const x0 = sx > 0 ? 0.862 : -0.938, x1 = sx > 0 ? 0.938 : -0.862;
    const z0 = sz > 0 ? 0.482 : -0.558, z1 = sz > 0 ? 0.558 : -0.482;
    box(x0, 0, z0, x1, 0.13, z1, (x, y, z) => {
      const p = (0.13 - y) / 0.13;                        // 0 under the frame, 1 on the floor
      const cx = sx * (0.90 - 0.008 * p), cz = sz * (0.52 - 0.008 * p), h = 0.017 - 0.008 * p;
      if (Math.abs(x - cx) > h || Math.abs(z - cz) > h) return 0;
      return C.timberD;
    });
  }
  // (the frame: one walnut band, a darker cell along its bottom edge so it sits on a shadow)
  box(-0.97, 0.13, -0.585, 0.97, 0.30, 0.585, (x, y) => (y < 0.164 ? C.timberD : C.plank2));
  // (mattress and quilt in one mass: white ticking, then the quilt over the top and down the sides)
  box(-0.97, 0.30, -0.585, 0.93, 0.50, 0.585, (x, y, z) => {
    if (x > 0.30) return y < 0.483 ? C.cream : sheet;               // the turned-back sheet
    if (Math.abs(z) > 0.551 || x < -0.936) return edge;             // the quilt's drop, one tone deeper
    return y < 0.483 ? edge : quilt;
  });
  // (one pillow, soft-edged; headboard and a low footboard, the headboard's top edge one brass line)
  box(0.50, 0.50, -0.30, 0.84, 0.60, 0.30, (x, y) => (y > 0.575 ? C.cream2 : sheet));
  box(0.94, 0.10, -0.585, 1.00, 0.90, 0.585, (x, y) => (y > 0.857 ? C.plankD : C.plank2));
  box(0.922, 0.83, -0.585, 0.94, 0.857, 0.585, C.brass);
  box(-1.00, 0.13, -0.585, -0.97, 0.45, 0.585, C.plankD);
}


// ---- the chair: 0.46 x 0.46 m, seat 0.43 m, back at +z. Walnut throughout, four legs tapering from
// 34 mm to 17 mm, an open gap above the seat (a slab back would be a bench, not a chair), one wide
// walnut panel with a lighter top rail. The gap is also what keeps the sitter's body space clear.
function drawChairShape({ box, colors: C, spec: S }) {
  for (const sx of [-1, 1]) for (const sz of [-1, 1]) {
    const x0 = sx > 0 ? 0.190 : -0.230, x1 = sx > 0 ? 0.230 : -0.190;
    const z0 = sz > 0 ? 0.190 : -0.230, z1 = sz > 0 ? 0.230 : -0.190;
    box(x0, 0, z0, x1, 0.396, z1, (x, y, z) => {
      const p = (0.396 - y) / 0.396;                      // 0 under the seat, 1 on the floor
      const cx = sx * (0.196 - 0.006 * p), cz = sz * (0.196 - 0.006 * p), h = 0.017 - 0.007 * p;
      if (Math.abs(x - cx) > h || Math.abs(z - cz) > h) return 0;
      return y < 0.017 ? C.timberD : C.plankD;
    });
  }
  // (the seat: a walnut band, then the top board the sitter touches - one sheet, no slats)
  box(-0.23, 0.396, -0.23, 0.23, 0.413, 0.23, C.plankD);
  box(-0.23, 0.413, -0.23, 0.23, 0.43, 0.23, (x, y, z) => (z < -0.19 ? C.plank : C.plank2));
  // (the back: two posts, then one wide panel above the gap, its top edge a lighter cell)
  for (const sx of [-1, 1]) {
    const x0 = sx > 0 ? 0.190 : -0.230, x1 = sx > 0 ? 0.230 : -0.190;
    box(x0, 0.413, 0.190, x1, 0.88, 0.230, C.plankD);
  }
  box(-0.230, 0.66, 0.196, 0.230, 0.86, 0.230, (x, y) => (y > 0.843 ? C.plank2 : C.plankD));
}


// ---- the nightstand and its lamp: 0.45 x 0.40 m, cabinet 0.55 m, front at +z. Walnut carcass on four
// tapered legs, a pale top over a shadow line, one drawer with a brass bar, and a warm drum shade
// standing on a brass stem around the bulb the framework keeps at (-0.075, 0.78, -0.05).
function drawLampShape({ box, colors: C, spec: S }) {
  for (const sx of [-1, 1]) for (const sz of [-1, 1]) {
    const x0 = sx > 0 ? 0.150 : -0.210, x1 = sx > 0 ? 0.210 : -0.150;
    const z0 = sz > 0 ? 0.120 : -0.180, z1 = sz > 0 ? 0.180 : -0.120;
    box(x0, 0, z0, x1, 0.10, z1, (x, y, z) => {
      const p = (0.10 - y) / 0.10;
      const cx = sx * (0.185 - 0.006 * p), cz = sz * (0.155 - 0.006 * p), h = 0.017 - 0.007 * p;
      if (Math.abs(x - cx) > h || Math.abs(z - cz) > h) return 0;
      return y < 0.017 ? C.timberD : C.plankD;
    });
  }
  box(-0.225, 0.10, -0.20, 0.225, 0.533, 0.20, C.plank2);              // the carcass
  box(-0.20, 0.30, 0.20, 0.185, 0.48, 0.217, C.plankD);                // the drawer face
  box(-0.02, 0.375, 0.217, 0.05, 0.405, 0.234, C.brass);               // a brass bar, not a knob
  box(-0.235, 0.533, -0.21, 0.235, 0.55, 0.21, (x, y) => (y < 0.545 ? C.plankD : C.cream2));  // the top
  box(-0.14, 0.55, -0.115, -0.01, 0.567, 0.015, C.timberD);            // the lamp's foot
  box(-0.092, 0.567, -0.067, -0.058, 0.70, -0.033, C.brass);           // the stem
  box(-0.20, 0.70, -0.18, 0.05, 0.85, 0.07, (x, y, z) => {
    const p = (0.85 - y) / 0.15;                                       // 0 at the top, 1 at the rim
    const r = 0.048 + 0.072 * p, d = Math.hypot(x + 0.075, z + 0.05);
    if (d > r) return 0;                                               // outside the drum
    return d > r - 0.017 ? C.cream : C.lamp;                           // a pale shell over a warm inside
  });
}


// ---- the floor: pale oak boards running east-west, a darker joint between them and a butt joint
// every 1.9 m, staggered three ways so no four boards end in a line. The floor grid is 68 mm, so a
// board is four cells and the joint one: any finer and the pattern is noise.
function drawFloorShape({ box, colors: C, spec: S }) {
  const W = S.surface.width, D = S.surface.depth, plank = FLOOR * 4, run = FLOOR * 28;
  box(0, -0.08, 0, W, 0, D, (x, y, z) => {
    const row = Math.floor(z / plank);
    if (z - row * plank < FLOOR) return C.floor2;                      // the joint along a board
    if ((x + (row % 3) * FLOOR * 9) % run < FLOOR) return C.floor2;    // a butt joint, staggered
    return (row * 3 + Math.floor(x / run)) % 11 === 4 ? C.floorB : C.floor;
  });
}

// ---- the baseboard: the 0.9 m walnut dado this room is built on. A shadowed plinth at the floor, a
// vertical board every 34 cm, a lighter top rail under the plaster. It only repaints the room's own
// wall course; the framework's mask refuses everything else, so no hole is filled and no structure moves.
function drawBaseboardShape({ box, colors: C, spec: S }) {
  const w = S.surface.width;
  box(0, 0, 0, w, 0.9, 0.034, (x, y) => {
    if (y < 0.068) return C.timberD;                      // the plinth
    if (y > 0.866) return C.plank;                        // the top rail
    return x % 0.34 < 0.034 ? C.plankD : C.plank2;        // boards and their joints
  });
}


// ---- the six decor kinds. Same room, same rules: no plank that a 1950s workshop would not cut, the
// same walnut and the same one mustard, and brass only where something is touched or hung. None of
// them has a seat, a light or a switch; the rug lies on the floor and the scroll hangs on a wall, so
// neither of those two takes walking space, and the other four take only their own footprint.

// The rug: a flat wool rug, cream field, a walnut binding all round, one ink line and the room's
// mustard as a band down the middle -- the quilt's colour, so the floor and the bed agree.
function drawRugShape({ box, colors: C, style = {} }) {
  const mustard = C[style.cover] || C.plank2;
  box(-0.80, 0, -0.60, 0.80, 0.017, 0.60, (x, y, z) => {
    const ax = Math.abs(x), az = Math.abs(z);
    if (ax > 0.783 || az > 0.583) return C.timberD;      // the binding, one cell
    if (ax > 0.749 || az > 0.549) return C.cream2;       // a deeper welt inside it
    if (az > 0.412) return C.cream;                      // the field
    if (az > 0.395) return C.timberD;                    // one ink line
    if (az > 0.115) return C.cream;                      // the field again
    if (az > 0.098) return C.timberD;                    // the second ink line
    return mustard;                                      // the band down the middle
  });
}

// A shelf of books: widths, heights and spine colours cycle through fixed patterns, with a gap now
// and then where a book has been taken out. Nothing here is random, so the same shelf comes back.
function shelfBooks(box, C, y, { from = -0.44, to = 0.44, tall = 0.26 } = {}) {
  const fills = [C.iron, C.cream2, C.plankD, C.moss, C.timberD, C.brass];
  let x = from;
  for (let i = 0; x < to - 0.03; i++) {
    const w = [0.034, 0.05, 0.034, 0.017][i % 4];
    if (i % 7 === 6) { x += w + 0.02; continue; }                     // the gap
    const h = tall * [1, 0.9, 0.82, 0.96, 0.74][i % 5];
    box(x, y, -0.10, Math.min(to, x + w), y + h, 0.06, fills[i % fills.length]);
    x += w + 0.004;
  }
}

// The low bookcase on the west wall: a shadowed plinth, walnut sides and back, a lighter top rail and
// two boards carrying books. 1.0 m wide, 0.9 m high, 0.3 m deep, its back at -z.
function drawShelfShape({ box, colors: C }) {
  box(-0.50, 0, -0.15, 0.50, 0.034, 0.15, C.timberD);                 // the plinth, set in shadow
  box(-0.466, 0.034, -0.15, 0.466, 0.866, -0.116, C.plankD);          // the back board
  for (const sx of [-1, 1])                                            // the two sides
    box(sx > 0 ? 0.466 : -0.50, 0.034, -0.15, sx > 0 ? 0.50 : -0.466, 0.866, 0.15, C.plank2);
  for (const y of [0.32, 0.60]) box(-0.466, y, -0.116, 0.466, y + 0.025, 0.15, C.plank);   // two boards
  box(-0.50, 0.866, -0.15, 0.50, 0.90, 0.15, (x, y) => (y > 0.883 ? C.plank : C.plankD));  // top, lighter edge
  shelfBooks(box, C, 0.034);                                          // bottom shelf
  shelfBooks(box, C, 0.345, { from: -0.42, to: 0.20, tall: 0.23 });    // middle shelf, fewer books
  shelfBooks(box, C, 0.625, { from: -0.30, to: 0.36, tall: 0.22 });    // top shelf
}

// The plant: a stoneware pot, a woody trunk and big rubber-plant leaves on thin stems. Round corners
// are cut cell by cell; nothing reaches past the pot's own 0.25 m.
function drawPlantShape({ box, colors: C }) {
  const leafA = C.leaf || C.moss, leafB = C.leaf2 || C.moss;
  box(-0.14, 0, -0.14, 0.14, 0.30, 0.14, (x, y, z) => {
    const r = 0.10 + 0.04 * (y / 0.30), d = Math.hypot(x, z);
    if (d > r) return 0;
    if (y > 0.255) return C.stone;                                    // the rim
    return d > r - 0.017 ? C.stoneD : C.plank2;                       // the body, a shade in from the rim
  });
  box(-0.11, 0.255, -0.11, 0.11, 0.28, 0.11, (x, y, z) => (Math.hypot(x, z) < 0.098 ? C.timberD : 0));  // soil
  box(-0.017, 0.28, -0.017, 0.017, 1.42, 0.017, C.timberD);           // the trunk
  // (leaves: height, how far out, which way, and which of the two greens)
  const leaves = [[0.58, 0.21, 1, 0], [0.66, 0.19, -1, 1], [0.80, 0.22, 1, 1], [0.88, 0.18, -1, 0],
    [0.96, 0.20, 1, 0], [1.06, 0.17, -1, 1], [1.16, 0.21, 1, 1], [1.28, 0.18, -1, 0],
    [1.38, 0.19, 1, 0], [1.48, 0.15, -1, 1]];
  for (const [y, reach, dir, tone] of leaves) {
    const x0 = dir > 0 ? 0.01 : -0.01 - reach, x1 = dir > 0 ? 0.01 + reach : -0.01;
    box(x0, y, -0.09, x1, y + 0.017, 0.09, (x, z) => {
      const cx = dir * reach / 2, rx = reach / 2 + 0.02, rz = 0.085;
      return ((x - cx) / rx) ** 2 + (z / rz) ** 2 > 1 ? 0 : (tone ? leafB : leafA);
    });
  }
  box(-0.05, 0.98, -0.06, 0.05, 1.0, 0.16, (x, z) => (Math.hypot(x * 0.7, z / 1.6) < 0.11 ? leafA : 0));  // one to the front
}

// The hanging scroll: a brass rod, walnut ends, cream paper with one drifting ink stroke and a small
// brass seal. It hangs on the wall course, so it never stands on the floor and never blocks walking.
function drawScrollShape({ box, colors: C }) {
  box(-0.25, 2.03, -0.02, 0.25, 2.06, 0.02, C.brass);                 // the hanging rod
  for (const sx of [-1, 1])                                            // its walnut ends
    box(sx > 0 ? 0.216 : -0.25, 1.99, -0.03, sx > 0 ? 0.25 : -0.216, 2.06, 0.03, C.plankD);
  box(-0.20, 0.97, -0.02, 0.20, 2.03, 0.0, (x, y) => {
    const mid = 0.02 * Math.sin((y - 0.97) * 2.4), w = 0.008 + 0.014 * Math.sin((y - 0.97) * 3.1);
    if (y > 1.02 && y < 1.055 && x > 0.10 && x < 0.135) return C.brass;                 // the seal
    if (y > 1.10 && y < 1.92 && Math.abs(x - mid) < w) return C.iron;                   // the stroke
    if (y > 1.44 && y < 1.475 && x > mid - 0.02 && x < mid + 0.12) return C.iron;       // and its branch
    return C.cream;
  });
  box(-0.22, 0.94, -0.025, 0.22, 0.97, 0.025, C.plankD);              // the bottom rod
  for (const sx of [-1, 1]) box(sx > 0 ? 0.22 : -0.25, 0.93, -0.03, sx > 0 ? 0.25 : -0.22, 0.98, 0.03, C.plank2);
}

// The floor cushion: mustard like the quilt, a cream welt round the seam and a small button in the
// middle. Three layers so the top reads as a soft square, not a box.
function drawCushionShape({ box, colors: C, style = {} }) {
  const cover = C[style.cover] || C.plank2, welt = C.cream2;
  box(-0.27, 0, -0.27, 0.27, 0.068, 0.27, (x, y, z) => (Math.abs(x) > 0.253 || Math.abs(z) > 0.253 ? welt : cover));
  box(-0.27, 0.068, -0.27, 0.27, 0.102, 0.27, (x, y, z) =>
    (Math.hypot(x, z) > 0.355 ? 0 : (Math.abs(x) > 0.253 || Math.abs(z) > 0.253 ? welt : cover)));
  box(-0.27, 0.102, -0.27, 0.27, 0.12, 0.27, (x, y, z) => {
    if (Math.hypot(x, z) > 0.25) return 0;
    return Math.hypot(x, z) < 0.03 ? welt : cover;
  });
}

// The low table by the reading corner: a walnut top with a darker edge, a set-back apron, and the same
// tapered legs and brass glides as the desk, so it belongs to the same room.
function drawLowtableShape({ box, colors: C }) {
  box(-0.40, 0.395, -0.20, 0.40, 0.42, 0.20, (x, y, z) => {          // the top
    if (Math.abs(x) > 0.383 || Math.abs(z) > 0.183) return C.timberD;  // its edge, seen from above
    return Math.abs(x) > 0.33 || Math.abs(z) > 0.14 ? C.plank : C.plank2;   // a lighter field inside
  });
  box(-0.36, 0.34, -0.16, 0.36, 0.395, 0.16, C.plankD);              // the apron
  for (const sx of [-1, 1]) for (const sz of [-1, 1]) {
    const x0 = sx > 0 ? 0.32 : -0.372, x1 = sx > 0 ? 0.372 : -0.32;
    const z0 = sz > 0 ? 0.12 : -0.172, z1 = sz > 0 ? 0.172 : -0.12;
    box(x0, 0, z0, x1, 0.395, z1, (x, y, z) => {
      const p = (0.395 - y) / 0.395;                                 // 0 under the top, 1 on the floor
      const cx = sx * (0.346 - 0.012 * p), cz = sz * (0.146 - 0.012 * p), h = 0.017 - 0.008 * p;
      if (Math.abs(x - cx) > h || Math.abs(z - cz) > h) return 0;
      return y < 0.014 ? C.brass : C.timberD;
    });
  }
}


// ---- the front door: the pocket leaf. Origin at the closed leaf's middle, +z the gallery side; the
// rail, the eastward travel and the aperture clipping belong to yard_pocket_door.js, so this draws the
// leaf only -- one 1.4 m slab, four boards 0.35 m wide, the same joint language as the dado.
// Walnut throughout: a deeper kick rail and head rail, the dado's top line carried straight across at
// 0.9 m so the wall course and the door are one thing, one brass bar pull on each face at the leading
// edge (the west edge, the one that stays in the doorway while the leaf slides away), and the name
// board on the gallery face exactly where the framework's sign sits at 1.5 m -- drawn here so the
// board is the room's cream and walnut rather than the common recipe's colours.
// Nothing projects past 0.045 m, so the leaf stays inside its envelope while it travels.
function drawDoorShape({ box, colors: C, context = {} }) {
  if (context.variant !== 'pocket') return false;
  const t = 0.025, joint = 0.0085;                       // the slab's face, and half a cell per joint
  box(-0.70, 0, -t, 0.70, 2.28, t, (x, y) => {
    if (y < 0.136) return C.plankD;                      // the kick rail
    if (y > 2.144) return C.plankD;                      // the head rail
    if (y > 0.883 && y < 0.900) return C.timberD;        // the dado line, carried across the door
    if (Math.abs(x) > 0.666) return C.plank2;            // the stiles, a shade deeper
    if (Math.abs(x) < joint || Math.abs(Math.abs(x) - 0.35) < joint) return C.timberD;   // four boards
    return C.plank;
  });
  // (one shadow plate and one brass bar on each face, at the leading edge: the hand goes here)
  for (const f of [-1, 1]) {
    const [za, zb] = f < 0 ? [-0.030, -t] : [t, 0.030];
    box(-0.665, 0.915, za, -0.585, 1.085, zb, C.timberD);
    const [pa, pb] = f < 0 ? [-0.045, -0.028] : [0.028, 0.045];
    box(-0.645, 0.940, pa, -0.605, 1.060, pb, C.brass);
  }
  if (context.sign !== false) {
    box(-0.16, 1.39, t, 0.16, 1.61, 0.045, (x, y) =>       // the name board, a walnut rim on cream
      (Math.abs(x) > 0.145 || y < 1.405 || y > 1.595 ? C.timberD : C.signFace));
    box(-0.017, 1.61, t, 0.017, 1.634, 0.042, C.brass);   // and the nail it hangs from
  }
}


export function draw(kind, args) {
  const fn = { desk: drawDeskShape, computer: drawComputerShape, bed: drawBedShape,
    chair: drawChairShape, lamp: drawLampShape, floor: drawFloorShape,
    baseboard: drawBaseboardShape, rug: drawRugShape, shelf: drawShelfShape, plant: drawPlantShape,
    scroll: drawScrollShape, cushion: drawCushionShape, lowtable: drawLowtableShape,
    door: drawDoorShape }[kind];
  if (!fn) return false;                       // wall stays with the common recipe; the balcony slider too
  if (fn(args) === false) return false;         // a variant this room does not draw (the slider)
  return true;
}
