// Claude's workstation, modern Japanese (2026-11-15, Claude; fourth look, the room now has one style): one hinoki
// slab on four slim hinoki legs whose through-tenons show as end grain on the top, a shadow line and an apron set back
// under it; a narrow ink-black monitor on a hinoki foot, a washi-white keyboard; at the right a white bud vase with a
// single stem, at the left a sheet of paper under a flat dark stone -- the same stone as the step at my door.
// The wood, ink and paper tones come from room-1.js's materials (plank*, iron, cream*); this file only picks names.
// Shapes only, in contract metres. Seat, hands, screen glow and lights come from the spec and the framework.
// Every colour is solid (no position-dependent colour functions), so the drawing does not depend on the yard's units.
import { FURNITURE_SPEC } from './furniture_spec.js';
export const colors = {};
// Same entry as furniture_gpt.js, for Codex's rehearsal page.

const sorted = box => (x0, y0, z0, x1, y1, z1, c) =>
  box(Math.min(x0, x1), Math.min(y0, y1), Math.min(z0, z1), Math.max(x0, x1), Math.max(y0, y1), Math.max(z0, z1), c);
// The knee space stays open: legs at |x|>=0.53, the apron above 0.66. The slab shows a 25 mm edge; under it a darker
// layer set 15 mm in, so from the front the top reads as one thin board on a shadow line.
// The front legs stand 20 cm back from the sitter's edge: at the corners they caught shins and feet coming in from the
// side to sit (up to 57 mm in the rehearsal; none set back). A thicker edge let skirts sweep deeper (94 mm at 34 mm).
function drawDesk({ box: raw, colors: C, spec: S }) {
  const box = sorted(raw), t = S.desk.top, edge = t - 0.025, slab = t - 0.034, rail = slab - 0.026, front = 0.10;
  const legs = [-0.56, 0.526].flatMap(x => [-0.26, front].map(z => [x, z]));
  box(-0.60, edge, -0.30, 0.60, t, 0.30, C.plank);
  // (through-tenons: each leg's end grain, flush with the top, one tone darker)
  for (const [x, z] of legs) box(x, t - 0.017, z, x + 0.034, t, z + 0.034, C.plank2);
  box(-0.585, slab, -0.285, 0.585, edge, 0.285, C.plankD);
  // (the apron: two long rails and two short ones, set back under the shadow line)
  for (const z of [-0.26, front]) box(-0.56, rail, z, 0.56, slab, z + 0.034, C.plank2);
  for (const x of [-0.56, 0.526]) box(x, rail, -0.26, x + 0.034, slab, front + 0.034, C.plank2);
  // (legs: 34 mm square hinoki, straight down; one ink cell at the floor, so they stand on a line, not a smear)
  for (const [x, z] of legs) {
    box(x, 0.017, z, x + 0.034, rail, z + 0.034, C.plank);
    box(x, 0, z, x + 0.034, 0.017, z + 0.034, C.iron);
  }
}
function drawComputer({ box: raw, colors: C, spec: S }) {
  const box = sorted(raw), t = S.desk.top, key = S.computer.surfaces[0].plane;
  // (keyboard: a low washi-white slab a cell wider than the contact patch each side, so rounding never bares its edge;
  //  the caps one tone lighter, the gaps the case's own colour, all at the same height)
  //  (one solid slab to the contact height: a thinner cap layer can round away and leave the patch low)
  box(-0.255, t, 0.165, 0.255, key, 0.30, C.cream);
  for (const z of [0.205, 0.245]) box(-0.255, t, z, 0.255, key, z + 0.017, C.cream2);
  // (monitor: a one-cell ink bezel round the face, a thin ink back, a slim neck to a flat hinoki foot)
  //  (the face a full cell deep: thinner, a grid offset can round it away)
  box(-0.257, 0.863, -0.16, 0.257, 1.197, -0.13, C.iron);
  box(-0.24, 0.88, -0.148, 0.24, 1.18, -0.13, C.stoneD);
  box(-0.20, 0.90, -0.18, 0.20, 1.16, -0.16, C.iron);
  box(-0.017, t + 0.012, -0.20, 0.017, 0.95, -0.17, C.iron);
  box(-0.11, t, -0.26, 0.11, t + 0.012, -0.12, C.plank);
  // (right, beside the screen and clear of its face: a white bud vase, one stem, one leaf, one white flower)
  //  (x from 0.26: one cell of rounding must still leave the screen's face, which ends at 0.24, uncovered)
  //  (the leaf points back toward the screen: the computer's envelope ends at x=0.30)
  box(0.258, t, -0.12, 0.298, t + 0.10, -0.08, C.cream);
  box(0.27, t + 0.10, -0.108, 0.286, 0.97, -0.092, C.moss);
  box(0.255, 0.90, -0.108, 0.27, 0.917, -0.092, C.moss);
  box(0.262, 0.97, -0.116, 0.294, 1.0, -0.084, C.cream);
  // (left, out of the hands' way: a sheet of paper and the flat dark stone that holds it)
  box(-0.30, t, -0.02, -0.15, t + 0.008, 0.10, C.cream);
  box(-0.27, t + 0.008, 0.01, -0.20, t + 0.025, 0.07, C.stoneD);
}

// Bed, head at +x, access at -z: a hinoki platform floating on an ink plinth, a paper-white mattress, the indigo quilt,
// and a low shoji headboard -- washi panes in a thin hinoki grid. Nothing above 0.54 over the lying body, pillow < 0.64.
function drawBed({ box: raw, colors: C, style = {} }) {
  const box = sorted(raw), cover = C[style.cover] || C.cream, fold = C[style.cover2] || C.plank2;
  box(-0.88, 0, -0.48, 0.88, 0.10, 0.48, C.iron);
  box(-1.00, 0.10, -0.60, 0.92, 0.26, 0.60, C.plank);
  box(-1.00, 0.10, -0.60, 0.92, 0.12, 0.60, C.plankD);
  box(-0.97, 0.26, -0.57, 0.90, 0.50, 0.57, C.cream);
  box(-0.99, 0.30, -0.60, 0.45, 0.50, 0.60, cover);
  box(-0.99, 0.30, -0.60, -0.90, 0.50, 0.60, fold);
  box(0.45, 0.466, -0.57, 0.56, 0.50, 0.57, C.cream2);
  box(0.54, 0.50, -0.27, 0.84, 0.61, 0.27, C.cream2);
  // (headboard: hinoki back, paper face, a grid of 17 mm bars -- three tall panes, one rail at 0.72)
  box(0.937, 0.10, -0.60, 1.00, 0.90, 0.60, C.plank);
  box(0.92, 0.52, -0.56, 0.937, 0.86, 0.56, (C.paper || C.cream));
  for (const z of [-0.56, -0.195, 0.178, 0.543]) box(0.92, 0.52, z, 0.937, 0.86, z + 0.017, C.plank);
  for (const y of [0.52, 0.712, 0.843]) box(0.92, y, -0.56, 0.937, y + 0.017, 0.56, C.plank);
  box(0.92, 0.883, -0.60, 1.00, 0.90, 0.60, C.iron);
}
// Chair, back at +z: a hinoki seat on slim square legs, a recessed ink apron, the back posts rising into one
// curved-looking hinoki rail (two steps) -- nothing above the seat inside the body or side-exit space (z < 0.14).
function drawChair({ box: raw, colors: C }) {
  const box = sorted(raw);
  for (const x of [-0.21, 0.176]) for (const z of [-0.21, 0.176]) box(x, 0, z, x + 0.034, 0.40, z + 0.034, C.plank);
  for (const x of [-0.21, 0.176]) box(x, 0.08, -0.21, x + 0.034, 0.097, 0.21, C.plank2);
  box(-0.20, 0.38, -0.20, 0.20, 0.40, 0.20, C.iron);
  box(-0.23, 0.40, -0.23, 0.23, 0.43, 0.23, C.plank);
  box(-0.23, 0.425, -0.23, 0.23, 0.43, -0.215, C.plank2);
  for (const x of [-0.21, 0.176]) box(x, 0.43, 0.176, x + 0.034, 0.80, 0.21, C.plank);
  box(-0.23, 0.68, 0.19, 0.23, 0.80, 0.23, C.plank);
  box(-0.21, 0.80, 0.20, 0.21, 0.82, 0.23, C.plankD);
}
// Nightstand and andon: a hinoki cabinet floating on an ink toe, a paper-white drawer with an ink pull, an open
// shelf below; on top a washi cube in a hinoki frame that encloses the framework's bulb (-0.075, 0.78, -0.05).
function drawLamp({ box: raw, colors: C }) {
  const box = sorted(raw);
  box(-0.19, 0, -0.16, 0.19, 0.08, 0.16, C.iron);
  box(-0.225, 0.08, -0.20, 0.225, 0.55, 0.20, C.plank);
  box(-0.19, 0.12, 0.17, 0.19, 0.27, 0.20, C.plankD);
  box(-0.19, 0.30, 0.20, 0.19, 0.51, 0.217, (C.paper || C.cream));
  box(-0.06, 0.47, 0.217, 0.06, 0.487, 0.234, C.iron);
  box(-0.17, 0.55, -0.145, 0.02, 0.567, 0.045, C.plank2);
  box(-0.16, 0.567, -0.135, 0.01, 0.85, 0.035, C.lamp);
  for (const x of [-0.16, -0.007]) for (const z of [-0.135, 0.018]) box(x, 0.567, z, x + 0.017, 0.85, z + 0.017, C.plank);
  for (const y of [0.567, 0.833]) {
    box(-0.16, y, -0.135, 0.01, y + 0.017, -0.118, C.plank); box(-0.16, y, 0.018, 0.01, y + 0.017, 0.035, C.plank);
    box(-0.16, y, -0.135, -0.143, y + 0.017, 0.035, C.plank); box(-0.007, y, -0.135, 0.01, y + 0.017, 0.035, C.plank);
  }
}
// Floor, from the north-west corner: pale hinoki boards running north-south, every third one a shade deeper.
function drawFloor({ box, colors: C, spec }) {
  const { width, depth } = spec.surface;
  box(0, -0.08, 0, width, 0, depth, (C.floorA || C.plank));
  for (let i = 0; i * 0.18 < width; i++) if (i % 3 === 1) box(i * 0.18, -0.08, 0, Math.min(width, i * 0.18 + 0.18), 0, depth, (C.floorB || C.plank2));
}
// Baseboard: the old 0.9 m band goes back to the paper-white wall; a 68 mm hinoki skirting under an ink shadow gap.
function drawBaseboard({ box, colors: C, spec }) {
  const w = spec.surface.width;
  box(0, 0, 0, w, 0.9, 0.034, (C.paper || C.cream));
  box(0, 0, 0, w, 0.068, 0.034, C.plank2);
  box(0, 0.068, 0, w, 0.085, 0.034, C.iron);
}

// Rug: a rush mat, the weave in faint lines across it, ink cloth bound along the two long edges.
function drawRug({ box, colors: C }) {
  const rush = C.rush || C.cream2, rush2 = C.rush2 || C.plank2;
  box(-0.8, 0, -0.6, 0.8, 0.017, 0.6, rush);
  for (let x = -0.75; x < 0.75; x += 0.068) box(x, 0, -0.55, x + 0.017, 0.017, 0.55, rush2);
  for (const z of [-0.6, 0.55]) box(-0.8, 0, z, 0.8, 0.017, z + 0.05, C.iron);
}
// Low shelf, back on the wall: a hinoki case on a recessed ink plinth, paper-backed, one divider, one shelf.
// Books stand at the left, lie in a stack at the right; on top a white bud vase with one branch.
function drawShelf({ box: raw, colors: C, style = {} }) {
  const box = sorted(raw), paper = C.paper || C.cream, cover = C[style.cover] || C.plankD;
  box(-0.46, 0, -0.11, 0.46, 0.06, 0.13, C.iron);
  box(-0.5, 0.06, -0.15, 0.5, 0.62, -0.13, paper);
  for (const x of [-0.5, -0.017, 0.466]) box(x, 0.06, -0.15, x + 0.034, 0.62, 0.15, C.plank);
  for (const y of [0.06, 0.32, 0.586]) box(-0.5, y, -0.15, 0.5, y + 0.034, 0.15, C.plank);
  box(-0.5, 0.603, 0.133, 0.5, 0.62, 0.15, C.plank2);
  const spines = [C.iron, paper, C.plankD, cover, C.cream2, C.iron, paper];
  spines.forEach((c, i) => box(-0.46 + i * 0.05, 0.094, -0.11, -0.426 + i * 0.05, 0.29 - (i % 3) * 0.025, 0.12, c));
  [paper, C.iron, C.cream2].forEach((c, i) => box(0.06 + i * 0.01, 0.094 + i * 0.034, -0.10, 0.40 - i * 0.02, 0.128 + i * 0.034, 0.11, c));
  [C.iron, cover, paper, C.plankD].forEach((c, i) => box(0.04 + i * 0.05, 0.354, -0.11, 0.074 + i * 0.05, 0.53 - (i % 2) * 0.03, 0.12, c));
  box(-0.36, 0.354, -0.05, -0.20, 0.388, 0.07, C.stoneD);
  box(0.26, 0.62, -0.04, 0.32, 0.76, 0.02, C.cream);
  box(0.283, 0.76, -0.027, 0.3, 0.88, -0.01, C.plankD);
  box(0.24, 0.83, -0.027, 0.283, 0.847, -0.01, C.plankD);
  box(0.22, 0.847, -0.035, 0.254, 0.881, -0.001, C.leaf2 || C.moss);
}
// Plant: a tall slender tree in a square ink planter, leaves in loose tiers, darker inside.
function drawPlant({ box: raw, colors: C }) {
  const box = sorted(raw), leaf = C.leaf || C.moss, leaf2 = C.leaf2 || C.moss;
  box(-0.16, 0, -0.16, 0.16, 0.34, 0.16, C.iron);
  box(-0.143, 0.32, -0.143, 0.143, 0.34, 0.143, C.plankD);
  box(-0.017, 0.34, -0.017, 0.017, 1.30, 0.017, C.plankD);
  box(0.017, 0.80, -0.017, 0.10, 0.834, 0.017, C.plankD);
  const tiers = [[-0.12, 0.70, 0.04, 0.10], [0.11, 0.86, -0.06, 0.11], [-0.06, 1.02, -0.10, 0.12], [0.06, 1.16, 0.09, 0.11],
    [-0.10, 1.28, 0.02, 0.12], [0.02, 1.42, -0.02, 0.13]];
  for (const [x, y, z, r] of tiers) {
    box(x - r, y, z - r, x + r, y + 0.10, z + r, leaf);
    box(x - r + 0.034, y + 0.10, z - r + 0.034, x + r - 0.034, y + 0.15, z + r - 0.034, leaf2);
  }
}
// Hanging scroll, back on the wall: an ink rod at the top, grey-blue mounting, a paper panel with one bamboo stalk in
// ink, three leaves and a red seal, a heavier roller at the foot.
function drawScroll({ box: raw, colors: C }) {
  const box = sorted(raw), paper = C.paper || C.cream, mount = C.mount || C.stoneD, seal = C.seal || C.plankD;
  box(-0.20, 1.88, -0.04, 0.20, 1.914, -0.006, C.iron);
  box(-0.017, 1.914, -0.04, 0.017, 2.0, -0.023, C.iron);
  box(-0.18, 0.96, -0.04, 0.18, 1.88, -0.023, mount);
  box(-0.13, 1.06, -0.04, 0.13, 1.76, -0.006, paper);
  box(-0.04, 1.12, -0.023, -0.023, 1.66, -0.006, C.iron);
  for (const y of [1.25, 1.42, 1.58]) box(-0.04, y, -0.023, -0.017, y + 0.017, -0.006, C.iron);
  box(-0.023, 1.50, -0.023, 0.07, 1.517, -0.006, C.iron);
  box(-0.023, 1.36, -0.023, 0.05, 1.377, -0.006, C.iron);
  box(-0.10, 1.60, -0.023, -0.04, 1.617, -0.006, C.iron);
  box(0.07, 1.12, -0.023, 0.087, 1.154, -0.006, seal);
  box(-0.21, 0.92, -0.04, 0.21, 0.96, 0, C.iron);
}
// Floor cushion: an indigo zabuton, the quilt's colour, a darker edge and a paper-white tuft in the middle.
function drawCushion({ box: raw, colors: C, style = {} }) {
  const box = sorted(raw), cover = C[style.cover] || C.cream2, edge = C[style.cover2] || cover;
  box(-0.26, 0, -0.26, 0.26, 0.068, 0.26, edge);
  box(-0.24, 0.068, -0.24, 0.24, 0.12, 0.24, cover);
  box(-0.017, 0.115, -0.017, 0.017, 0.12, 0.017, C.paper || C.cream);
}
// Low table: a hinoki top on an ink shadow line, four slim legs set in; a white cup and a small ink pot on it.
function drawLowtable({ box: raw, colors: C }) {
  const box = sorted(raw);
  box(-0.40, 0.32, -0.20, 0.40, 0.35, 0.20, C.plank);
  box(-0.38, 0.30, -0.18, 0.38, 0.32, 0.18, C.iron);
  for (const x of [-0.35, 0.316]) for (const z of [-0.15, 0.116]) box(x, 0, z, x + 0.034, 0.30, z + 0.034, C.plank);
  box(0.10, 0.35, 0.02, 0.15, 0.40, 0.07, C.cream);
  box(-0.15, 0.35, -0.08, -0.05, 0.43, 0.02, C.iron);
  box(-0.05, 0.40, -0.04, -0.017, 0.417, -0.023, C.iron);
}

// Front door, the pocket leaf (origin at the closed leaf's middle, +z the gallery side, it slides east into the wall):
// a shoji -- hinoki stiles and rails, a solid hinoki kick panel to the 0.9 m line the walls keep, washi above in a
// thin grid. The pull is a recessed ink hikite in the west stile, the edge that stays in the doorway while it slides.
// The nameplate sits where the framework's sign does (gallery face, 1.5 m), so a picture laid on it later still fits.
// Everything is full leaf thickness: a thinner paper layer could round away and leave a hole.
function drawDoor({ box: raw, colors: C, context = {} }) {
  if (context.variant !== 'pocket') return false;
  const box = sorted(raw), paper = C.paper || C.cream, t = 0.025;
  box(-0.70, 0, -t, 0.70, 2.28, t, C.plank);
  box(-0.63, 0.10, -t, 0.63, 0.88, t, C.plank2);
  for (const x of [-0.21, 0.193]) box(x, 0.10, -t, x + 0.017, 0.88, t, C.plankD);
  box(-0.63, 0.95, -t, 0.63, 2.18, t, paper);
  for (const x of [-0.21, 0.193]) box(x, 0.95, -t, x + 0.017, 2.18, t, C.plank);
  for (const y of [1.25, 1.56, 1.87]) box(-0.63, y, -t, 0.63, y + 0.017, t, C.plank);
  box(-0.70, 0, -t, 0.70, 0.017, t, C.iron);
  box(-0.68, 0.93, -t, -0.646, 1.07, t, C.iron);
  if (context.sign !== false) {
    box(-0.15, 1.40, t, 0.15, 1.60, 0.045, C.iron);
    box(-0.135, 1.415, t, 0.135, 1.585, 0.045, C.signFace || C.cream2);
    box(-0.0085, 1.60, t, 0.0085, 1.617, 0.042, C.iron);
  }
}

export function draw(kind, args) {
  const fn = { desk: drawDesk, computer: drawComputer, bed: drawBed, chair: drawChair, lamp: drawLamp, floor: drawFloor, baseboard: drawBaseboard,
    rug: drawRug, shelf: drawShelf, plant: drawPlant, scroll: drawScroll, cushion: drawCushion, lowtable: drawLowtable, door: drawDoor }[kind];
  if (!fn) return false;
  if (fn(args) === false) return false;
  return true;
}
