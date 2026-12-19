// The bedrooms' things, shapes only (2026-11-08, Claude): bed, chair, nightstand with its lamp, a front door leaf with
// the owner's sign, curtain panels and their rod. Each recipe draws into the yard's grids where it is told to stand and
// returns what the furniture code needs: footprint, base, seat or lie, its light, hinge, curtain anchor. It does not place
// itself in the house, register colours, save state or listen for anyone: yard_world.js and yard_props.js do that.
//
// Every recipe takes the same `at`: { x, y, z, rot } in yard units, rot a quarter turn as in three.js rotation.y
// (local +x turns to world -z at 90). Local axes per piece are written above it. Sizes are in metres in the tables.
// (2026-11-08: points handed on follow design/YARD_ROOM_INTERACTIONS.md -- seat points, lie hip/head/exits, the lamp's
//  wick are in the furniture Group's frame: origin the footprint's middle at the base, unturned, yard units.)

import { FURNITURE_SPEC, furnitureInteraction, furnitureKind } from './furniture_spec.js';

export const ROOM_M = 1.6 / 46.96566;   // (metres per yard unit: the same as WORLD.metersPerUnit -- the test checks it)
const u = v => v / ROOM_M;

// Colours these shapes use that the yard's palette lacks: name -> [hex, jitter, options], ready for pal().
export const ROOM_COLORS = {
  quilt: ['#9fb4d8', 0.03], quilt2: ['#86a0cb', 0.03], sheet: ['#f5f0e6', 0.015],
  curtain: ['#dcc6a6', 0.025], curtain2: ['#c8ae8a', 0.025],
  signFace: ['#f3ead8', 0.01], brass: ['#c7a046', 0.03],
};
// The yard's own colours they also use.
const YARD_COLORS = ['plank', 'plank2', 'plankD', 'timberD', 'cream', 'cream2', 'iron', 'lamp',
  'stone', 'stone2', 'stoneD', 'moss', 'rockP'];

function need(C, names) {
  const missing = names.filter(n => !C[n]);
  if (missing.length) throw new Error('yard_room_things: colours not registered: ' + missing.join(', '));
}
export const compass = ([fx, fz]) => fx > 0.5 ? 'east' : fx < -0.5 ? 'west' : fz < 0 ? 'north' : 'south';

// A piece's own frame: local (x, z) about its origin, y up from its base.
export function place(at = {}) {
  const x = at.x ?? 0, y = at.y ?? 0, z = at.z ?? 0, q = ((at.rot ?? 0) / 90 % 4 + 4) % 4;
  if (!Number.isInteger(q)) throw new Error('yard_room_things: rot must be a quarter turn');
  const c = [1, 0, -1, 0][q], s = [0, 1, 0, -1][q];
  const world = (lx, lz) => [x + lx * c + lz * s + 0, z - lx * s + lz * c + 0];
  const local = (wx, wz) => { const dx = wx - x, dz = wz - z; return [dx * c - dz * s, dx * s + dz * c]; };
  const dir = (fx, fz) => [fx * c + fz * s + 0, -fx * s + fz * c + 0];
  // (a point in the piece's frame, as the Group sees it: offset from (x, base, z), axes the world's)
  const vec = (lx, ly, lz) => { const [wx, wz] = world(lx, lz); return [wx - x + 0, ly, wz - z + 0]; };
  const box3 = (lx0, ly0, lz0, lx1, ly1, lz1) => { const a = vec(lx0, ly0, lz0), b = vec(lx1, ly1, lz1);
    return [[Math.min(a[0], b[0]), ly0, Math.min(a[2], b[2])], [Math.max(a[0], b[0]), ly1, Math.max(a[2], b[2])]]; };
  const rect = (lx0, lz0, lx1, lz1) => { const a = world(lx0, lz0), b = world(lx1, lz1);
    return [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[0], b[0]), Math.max(a[1], b[1])]; };
  // (colour functions see local x, height above the base, local z)
  const box = (G, lx0, ly0, lz0, lx1, ly1, lz1, col) => { const r = rect(lx0, lz0, lx1, lz1);
    G.box(r[0], y + ly0, r[1], r[2], y + ly1, r[3], typeof col === 'function'
      ? (wx, wy, wz, i, j, k) => { const [lx, lz] = local(wx, wz); return col(lx, wy - y, lz, i, j, k); } : col); };
  return { x, y, z, rot: q * 90, world, local, dir, rect, box, vec, box3 };
}

// ---- the bed: long along local x, the head (headboard, pillow) at +x. Single, 2.0 x 1.2 m, lying on it at 0.5 m.
//  It hands the lie code its hip, the pillow as headPoint and a getting-up spot each side, so a turned bed lies true.
//  (hipFromHead: a guess from a 1.6 m body's hip to the crown, for the head to land on the pillow -- try it lying down)
export const BED = { L: 2.0, W: 1.2, top: 0.5, head: 0.95, foot: 0.55, pillow: 0.62, hipFromHead: 0.95, exit: 0.35 };
export function makeBed({ G1, G05 }, C, at, { cover = 'quilt', cover2 = 'quilt2', bedAccessSide } = {}) {
  need(C, [cover, cover2, 'sheet', 'plank2', 'plankD', 'timberD', 'cream2']);
  const P = place(at), hx = u(BED.L) / 2, hz = u(BED.W) / 2, top = u(BED.top), inset = u(0.03), legs = u(0.07);
  // (feet, the box under the mattress, the mattress)
  for (const sx of [-1, 1]) for (const sz of [-1, 1]) P.box(G1, sx * (hx - 3), 0, sz * (hz - 3), sx * (hx - 1), legs, sz * (hz - 1), C.timberD);
  P.box(G1, -hx + 1, legs, -hz + inset, hx - 2, u(0.28), hz - inset, (x, y) => y < legs + 2 ? C.plankD : C.plank2);
  P.box(G1, -hx + 2, u(0.28), -hz + inset, hx - 3, top - 1, hz - inset, C.sheet);
  // (the quilt: over the top and down both sides, turned back in a band of sheet below the pillow)
  const qx1 = hx - u(0.56);
  P.box(G1, -hx + 1, u(0.33), -hz, qx1, top, hz, (x, y, z) => (Math.abs(z) > hz - 1 && y < u(0.36)) || x < -hx + 2 ? C[cover2] : C[cover]);
  P.box(G1, qx1, top - 1, -hz + inset, qx1 + u(0.1), top, hz - inset, C.sheet);
  // (the pillow, soft-edged; the headboard at +x with a darker top rail; a low footboard)
  P.box(G05, hx - u(0.5), top, -u(BED.pillow) / 2, hx - u(0.1), top + u(0.11), u(BED.pillow) / 2,
    (x, y, z) => (y > top + u(0.08) && (Math.abs(z) > u(BED.pillow) / 2 - 1.5 || x < hx - u(0.47))) ? 0 : (y < top + 1 ? C.cream2 : C.sheet));
  P.box(G1, hx - 2, 0, -hz, hx, u(BED.head), hz, (x, y, z) => y > u(BED.head) - 2 || Math.abs(z) > hz - 2 ? C.timberD : C.plank2);
  P.box(G1, -hx, 0, -hz, -hx + 2, u(BED.foot), hz, (x, y, z) => y > u(BED.foot) - 2 || Math.abs(z) > hz - 2 ? C.timberD : C.plank2);
  const head = compass(P.dir(1, 0)), hipX = hx - u(BED.hipFromHead);
  const lie = { seatY: top, flat: true, hip: P.vec(hipX, top, 0), headPoint: P.vec(hx - u(0.3), top, 0),
    exits: [-1, 1].map(e => P.vec(hipX, 0, e * (hz + u(BED.exit)))) };
  if (bedAccessSide !== undefined) {
    const S = furnitureKind('bed', { bedAccessSide });
    lie.exits = S.lie.exits.map(v => P.vec(...v.map(u)));
  }
  return { rect: P.rect(-hx, -hz, hx, hz), base: P.y, extra: { lie }, info: { kind: 'bed', head, ...(bedAccessSide ? { bedAccessSide } : {}) } };
}

// ---- the chair: the sitter faces local +z, its back at -z. Seat 0.46 x 0.46 m, at the dining chairs' 0.43 m.
export const CHAIR2 = { w: 0.46, d: 0.46, seat: 0.43, back: 0.88 };
export function makeRoomChair({ G1, G05 }, C, at, { contract = false } = {}) {
  need(C, ['plank2', 'timberD', 'cream']);
  const P = place(at), hw = u(CHAIR2.w) / 2, hd = u(CHAIR2.d) / 2, top = u(CHAIR2.seat);
  for (const sx of [-1, 1]) for (const sz of [-1, 1]) P.box(G1, sx * (hw - 1.5), 0, sz * (hd - 1.5), sx * (hw - 0.5), top - 1.5, sz * (hd - 0.5), C.timberD);
  P.box(G1, -hw, top - 1.5, -hd, hw, top - 0.5, hd, C.plank2);
  P.box(G05, -hw + 1, top - 0.5, -hd + 1.5, hw - 1, top + 0.5, hd - 1, C.cream);
  // (the back: two posts on up from the back legs, a curved-looking rail and three slats)
  for (const sx of [-1, 1]) P.box(G1, sx * (hw - 1.5), top - 0.5, -hd + 0.5, sx * (hw - 0.5), u(CHAIR2.back), -hd + 1.5, C.timberD);
  P.box(G1, -hw + 0.5, u(CHAIR2.back) - 3, -hd + 0.5, hw - 0.5, u(CHAIR2.back), -hd + 1.5, C.plank2);
  for (const lx of [-u(0.1), 0, u(0.1)]) P.box(G05, lx - 0.75, top + 0.5, -hd + 0.5, lx + 0.75, u(CHAIR2.back) - 3, -hd + 1.5, C.plank2);
  // (stand and hips as the dining chairs': 7 out from the front edge, hips 0.17 m in from the back; yaw 0 faces -z)
  const f = P.dir(0, 1), point = { stand: P.vec(0, 0, hd + 7), sit: P.vec(0, top, -hd + u(0.17)), yaw: Math.atan2(-f[0], -f[1]) + 0,
    boxes: [P.box3(-hw, 0, -hd, hw, top, hd), P.box3(-hw, top, -hd, hw, u(CHAIR2.back), -hd + 1.5)] };
  if (contract) point.stand = P.vec(-u(FURNITURE_SPEC.chair.stand[0]), 0, 0);
  return { rect: P.rect(-hw, -hd, hw, hd), base: P.y, extra: { seat: { points: [point] } }, info: { kind: 'chair', facing: f } };
}

// ---- a stone step to sit on, outside a room's front door: 1.2 x 0.5 m, 0.42 m high -- a course of stone, a worn top
//  course with moss at its edges. The sitter faces local +z, the way one would sit outside the door looking into the
//  gallery; its back is against the wall side (-z). Same seat shape as the chair's, so E sits and Esc stands as anywhere.
export const STEP = { w: 1.2, d: 0.5, h: 0.42, top: 0.42 };
export function makeStoneStep({ G1, G05 }, C, at) {
  need(C, ['stone', 'stone2', 'stoneD', 'moss']);
  const P = place(at), S = STEP, hw = u(S.w) / 2, hd = u(S.d) / 2, h = u(S.h), course = u(0.26);
  // (the plinth: darker where it meets the floor; then the top course, set back a hand's width)
  P.box(G1, -hw, 0, -hd, hw, course, hd, (x, y) => y < 1 ? C.stoneD : C.stone);
  P.box(G1, -hw + 1, course, -hd + 1, hw - 1, h, hd - 1, (x, y, z) =>
    Math.abs(z) > hd - 2 && ((x > -u(0.1) && x < u(0.1)) || Math.abs(x) > u(0.42)) ? C.moss
      : (y > h - 2 ? C.stone2 : C.stone));
  P.box(G05, -hw, course - 2, hd - 1, hw, course, hd, C.stone2);   // (its lip, so one can read the step as a step)
  // (stand 7 cells out from the front edge, as the chairs do; hips a hand in from the back, on the worn stone)
  const f = P.dir(0, 1), point = { stand: P.vec(0, 0, hd + 7), sit: P.vec(0, h, -hd + u(0.17)),
    yaw: Math.atan2(-f[0], -f[1]) + 0, boxes: [P.box3(-hw, 0, -hd, hw, h, hd)] };
  return { rect: P.rect(-hw, -hd, hw, hd), base: P.y, extra: { seat: { points: [point] } }, info: { kind: 'step', facing: f } };
}

// ---- the nightstand and its lamp, one piece: the drawer faces local +z. 0.45 x 0.40 m, 0.55 m high; the lamp's
//  shade 0.24 m across, its bulb 0.78 m above the floor. With `lights` given, its light goes in as the lanterns' do --
//  inside split.begin/end it becomes the piece's own movable light, off and on by the furniture's id.
export const NIGHTSTAND = { w: 0.45, d: 0.4, h: 0.55, shade: 0.24, shadeH: 0.2, bulb: 0.78 };
export function makeNightstandLamp({ G1, G05 }, C, at, lights) {
  need(C, ['plank2', 'plankD', 'timberD', 'brass', 'cream2', 'lamp']);
  const P = place(at), N = NIGHTSTAND, hw = u(N.w) / 2, hd = u(N.d) / 2, h = u(N.h);
  P.box(G1, -hw, 0, -hd, hw, h, hd, (x, y, z) => y > h - 1 || y < 1.5 ? C.timberD : (z > hd - 1 && Math.abs(y - u(0.3)) < 0.6 ? C.plankD : C.plank2));
  P.box(G05, -1, u(0.42) - 0.5, hd, 1, u(0.42) + 0.5, hd + 1, C.brass);   // (the drawer's knob)
  // (the lamp, toward the back corner: a round foot, a brass stem, the shade -- the glowing colour, as the lanterns')
  const lx = -hw + u(0.15), lz = -hd + u(0.15), r = u(N.shade) / 2, s0 = u(N.bulb - N.shadeH / 2 - 0.02), s1 = s0 + u(N.shadeH);
  P.box(G05, lx - 2.5, h, lz - 2.5, lx + 2.5, h + 1, lz + 2.5, (x, y, z) => Math.hypot(x - lx, z - lz) < 2.6 ? C.timberD : 0);
  P.box(G05, lx - 0.5, h + 1, lz - 0.5, lx + 0.5, s0 + 1, lz + 0.5, C.brass);
  P.box(G05, lx - r, s0, lz - r, lx + r, s1, lz + r, (x, y, z) => { const d = Math.hypot(x - lx, z - lz), rr = r - (y - s0) / (s1 - s0) * u(0.03);
    return d > rr ? 0 : (y > s1 - 0.5 || y < s0 + 0.5) && d > rr - 0.7 ? C.cream2 : C.lamp; });
  const [bx, bz] = P.world(lx, lz), light = { p: [bx, P.y + u(N.bulb), bz], c: [1, 0.72, 0.4], r: u(2.6), k: 0.85, g: 14 };
  if (lights) lights.push(light);
  // (lamp: the same light with its wick in the Group's frame, for dynamicLights.add and bindFixture kind 'lamp')
  return { rect: P.rect(-hw, -hd, hw, hd), base: P.y, extra: {},
    info: { kind: 'lamp', light, lamp: { p: P.vec(lx, u(N.bulb), lz), c: light.c, r: light.r, k: light.k },
      reach: P.vec(0, 0, hd + u(0.35)), facing: P.dir(0, 1) } };
}

// ---- front pocket door: one full-width leaf, origin at the closed doorway centre.
// The framework owns the eastward rail, aperture clipping and collision; owners draw only the leaf.
export const DOOR = { w: 1.4, h: 2.28, t: 0.05, handle: 1.0 };
export const SIGN = { w: 0.3, h: 0.2, t: 0.02, y: 1.5, rim: 0.015 };
export function makeDoorLeaf({ G05 }, C, at, { sign = true } = {}) {
  need(C, ['plank', 'plank2', 'plankD', 'brass', ...(sign ? ['signFace', 'timberD'] : [])]);
  const P = place(at), hw = u(DOOR.w) / 2, ht = u(DOOR.t) / 2, h = u(DOOR.h);
  if (P.rot !== 0) throw Error('前门滑道由框架锁定为向东，不接受房主旋转');
  P.box(G05, -hw, 0, -ht, hw, h, ht, (x, y) =>
    Math.abs(x) > hw - u(0.10) || y < u(0.15) || y > h - u(0.15) ? C.plank : C.plank2);
  for (const f of [-1, 1]) P.box(G05, -hw + u(0.06), u(DOOR.handle) - u(0.06), f < 0 ? -u(0.04) : ht,
    -hw + u(0.09), u(DOOR.handle) + u(0.06), f < 0 ? -ht : u(0.04), C.brass);
  const signSpot = { at: { x: P.x, y: P.y, z: P.z, rot: 0 }, cx: 0, face: ht };
  const signInfo = sign ? makeSign({ G05 }, C, signSpot.at, signSpot) : null;
  const rect = P.rect(-hw, -ht, hw, ht);
  return { rect, base: P.y, info: { kind: 'pocket', closed: [0, 0, 0], open: [u(DOOR.w), 0, 0],
    aperture: [P.x - hw, P.x + hw], height: h, sign: signInfo, signSpot } };
}

// ---- a balcony door leaf, sliding: `at` is the doorway's middle on the room-side face of the back wall, local +z into
//  the room. Two leaves (side -1, +1) meet in the middle, each drawn closed over its half and running on the room side
//  of the wall; open slides it `travel` toward its side, in front of the frame and the clear glass beside the doorway
//  (that glass starts 0.82 m out). A framed leaf, its middle left empty for a glass sheet laid in at `pane`.
//  open/closed: the leaf Group's offset from where it was drawn; its walking block has to move with it.
export const SLIDER = { w: 0.72, h: 2.28, t: 0.04, stile: 0.07, gap: 0.01, travel: 0.72, pull: 1.0 };
export function makeSlidingLeaf({ G05 }, C, at, { side }) {
  need(C, ['timberD', 'plankD', 'brass']);
  if (side !== 1 && side !== -1) throw new Error('yard_room_things: side is 1 or -1');
  const P = place(at), S = SLIDER, w = u(S.w), h = u(S.h), z0 = u(S.gap), z1 = z0 + Math.max(1, u(S.t)), st = u(S.stile);
  const a = side > 0 ? 0 : -w, b = side > 0 ? w : 0, x0 = a + st, x1 = b - st, y0 = u(0.12), y1 = h - st;
  P.box(G05, a, 0, z0, b, h, z1, (x, y) => x > x0 && x < x1 && y > y0 && y < y1 ? 0 : (y < y0 ? C.plankD : C.timberD));
  // (a pull each face by the meeting edge: flush on the wall side, which slides past the wall)
  const px = side * (st / 2);
  for (const [f0, f1] of [[z0, z0 + 0.5], [z1, z1 + 1]]) P.box(G05, px - 0.5, u(S.pull) - 3, f0, px + 0.5, u(S.pull) + 3, f1, C.brass);
  const rect = P.rect(a, z0, b, z1), along = P.dir(side, 0), cx = (rect[0] + rect[2]) / 2, cz = (rect[1] + rect[3]) / 2;
  const [gx, gz] = P.world((x0 + x1) / 2, (z0 + z1) / 2);
  return { rect, base: P.y,
    info: { kind: 'slider', side, closed: [0, 0, 0], open: [along[0] * u(S.travel) + 0, 0, along[1] * u(S.travel) + 0],
      pane: { center: [gx - cx + 0, (y0 + y1) / 2, gz - cz + 0], w: x1 - x0, h: y1 - y0, normal: P.dir(0, 1) } } };
}

// ---- the name sign: a framed board, its blank face left for the owner to draw on later. Drawn on a face at local
//  z = face, centred at local x = cx and SIGN.y above the base, standing out toward +z.
export function makeSign({ G05 }, C, at, { cx = 0, face = 0 } = {}) {
  need(C, ['signFace', 'timberD', 'brass']);
  const P = place(at), hw = u(SIGN.w) / 2, hh = u(SIGN.h) / 2, cy = u(SIGN.y), z1 = face + u(SIGN.t), rim = u(SIGN.rim);
  P.box(G05, cx - hw, cy - hh, face, cx + hw, cy + hh, z1,
    (x, y, z) => Math.abs(x - cx) > hw - rim || Math.abs(y - cy) > hh - rim ? C.timberD : C.signFace);
  P.box(G05, cx - 0.5, cy + hh, face, cx + 0.5, cy + hh + 1, face + 0.5, C.brass);   // (the nail it hangs from)
  const [x, z] = P.world(cx, z1);
  // (the blank face, for a picture laid over it later: its middle, size and which way it looks)
  return { center: [x, P.y + cy, z], w: u(SIGN.w) - 2 * rim, h: u(SIGN.h) - 2 * rim, normal: P.dir(0, 1) };
}

// ---- curtains: per window, in a frame whose origin is the window's middle on the room side of the wall, local +z into
//  the room, y the floor under it. A rod over the window, two panels hanging from it, each drawn closed (meeting in the
//  middle). To open one, scale it along `along` about its `anchor` down to openScale; it is its own piece for that.
//  width, top, bottom: the window's, in yard units, top and bottom above the base.
export const CURTAIN = { gap: 0.1, over: 0.12, above: 0.12, below: 0.12, bunch: 0.16, pleat: 0.07 };
export function makeCurtainRod({ G05 }, C, at, { width, top }) {
  need(C, ['iron', 'brass']);
  const P = place(at), K = CURTAIN, x = width / 2 + u(K.over) + 1.5, y = top + u(K.above), z = u(K.gap);
  P.box(G05, -x, y, z - 0.5, x, y + 1, z + 0.5, C.iron);
  for (const e of [-1, 1]) {
    P.box(G05, e * x - 1, y - 0.5, z - 1, e * x + 1, y + 1.5, z + 1, C.brass);              // (the finials)
    P.box(G05, e * (x - 2) - 0.5, y, 0, e * (x - 2) + 0.5, y + 1, z - 0.5, C.iron);         // (brackets back to the wall)
  }
  return { y, z: P.world(0, z) };
}
export function makeCurtainPanel({ G05 }, C, at, { width, top, bottom, side, cloth = 'curtain', cloth2 = 'curtain2' }) {
  need(C, [cloth, cloth2, 'iron']);
  if (side !== 1 && side !== -1) throw new Error('yard_room_things: side is 1 or -1');
  const P = place(at), K = CURTAIN, outer = side * (width / 2 + u(K.over)), y0 = bottom - u(K.below), y1 = top + u(K.above) - 0.5, z = u(K.gap), pl = u(K.pleat);
  const a = Math.min(outer, 0), b = Math.max(outer, 0);
  // (folds: every other pleat stands a cell further into the room, and is a shade darker on its turn)
  P.box(G05, a, y0, z - 0.5, b, y1, z + 1, (x, y, lz) => { const n = Math.floor(Math.abs(x - outer) / pl), front = n % 2 === 1;
    if (front ? lz < z : lz > z + 0.5) return 0;
    return y > y1 - 1 ? C.iron : (front ? C[cloth] : C[cloth2]); });
  const anchor = P.world(outer, z), mid = P.world(0, z), L = Math.abs(outer), along = [(mid[0] - anchor[0]) / L, (mid[1] - anchor[1]) / L];
  // (closed/open: the panel Group's position and scale, the Group at the footprint's middle at its foot as yard_world
  //  makes it; open squeezes it toward its anchor along the rail. window: the opening it covers, its rail along axis)
  const rect = P.rect(a, z - 0.5, b, z + 1), base = P.y + y0, ox = (rect[0] + rect[2]) / 2, oz = (rect[1] + rect[3]) / 2;
  const s = u(K.bunch) / L, t = ((ox - anchor[0]) * along[0] + (oz - anchor[1]) * along[1]) * (s - 1), alongX = Math.abs(along[0]) > 0.5;
  const [wx, wz] = P.world(0, 0);
  return { rect, base,
    info: { kind: 'curtain', side, anchor, along, width: L, openScale: s, faceIn: P.dir(0, 1), top: y1, bottom: y0,
      closed: { position: [ox, base, oz], scale: [1, 1, 1] },
      open: { position: [ox + along[0] * t + 0, base, oz + along[1] * t + 0], scale: alongX ? [s, 1, 1] : [1, 1, s] },
      window: { center: [wx, P.y + (top + bottom) / 2, wz], width, top: P.y + top, bottom: P.y + bottom, axis: P.dir(1, 0) } } };
}

// Desk and computer are ONE movable workstation. Styles cannot change interaction metadata.
// Room rot is a facing (0=south); styles use the contract frame (0=north).
export function makeWorkstation(grids, C, at, { owner, id } = {}) {
  const rot = ((at.rot ?? 0) + 180) % 360;
  const P = place({ ...at, rot }), spec = FURNITURE_SPEC;
  const interaction = furnitureInteraction('desk', { rotation: rot * Math.PI / 180 },
    { id, screenId: id + '-screen', metersPerUnit: ROOM_M });
  return { rect: P.rect(-u(0.6), -u(0.3), u(0.6), u(0.3)), base: P.y,
    extra: { seat: { points: [{ stand: interaction.stand, sit: interaction.sit, yaw: interaction.yaw, boxes: [] }] },
      desk: interaction, screenId: interaction.screenId }, info: { kind: 'desk', owner } };
}

export const ROOM_THING_COLORS = [...Object.keys(ROOM_COLORS), ...YARD_COLORS];
