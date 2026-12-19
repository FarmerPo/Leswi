// Room decor (2026-11-15, Claude): rug, low shelf, potted plant, hanging scroll, floor cushion, low table.
// The cushion has a framework-owned seat; the other pieces have no interactions. Owners draw them
// through the same draw(kind, ...) entry; a room that does not draw them gets the plain shapes below.
// Specs are metres, origin the footprint centre on the floor, front at +z, back at -z (a shelf's back on the wall).
// Rugs and cushions lie on the floor; scrolls hang on the wall. None blocks walking.
import { place, ROOM_M } from './yard_room_things.js';
import { DECOR_SPEC, furnitureInteraction } from './furniture_spec.js';

const u = v => v / ROOM_M;
export const isDecor = kind => Object.hasOwn(DECOR_SPEC, kind);
export const decorBlocksWalking = kind => !(DECOR_SPEC[kind].flat || DECOR_SPEC[kind].wall);

// Framework-owned footprint and seat; the cells come from drawRoomKind.
export function makeDecor(kind, at) {
  const P = place(at), [x0, z0, x1, z1] = DECOR_SPEC[kind].footprint.map(u);
  const extra = decorBlocksWalking(kind) ? {} : { noCollision: true };
  if (DECOR_SPEC[kind].seat) {
    const point = furnitureInteraction(kind, { rotation: (at.rot || 0) * Math.PI / 180 }, { id: kind, metersPerUnit: ROOM_M });
    extra.seat = { points: [{ stand: point.stand, stands: point.stands, sit: point.sit, yaw: point.yaw,
      motion: point.motion, kind, surfaceHeight: point.seatHeight, boxes: [] }] };
  }
  return { rect: P.rect(x0, z0, x1, z1), base: P.y, extra, info: { kind, facing: P.dir(0, 1) } };
}

// Plain shapes for rooms whose owner has not drawn a kind. Metres, the spec's frame.
const plain = {
  rug({ box, colors: C }) {
    box(-0.8, 0, -0.6, 0.8, 0.017, 0.6, C.cream2);
    box(-0.7, 0, -0.5, 0.7, 0.017, 0.5, C.cream);
  },
  shelf({ box, colors: C }) {
    box(-0.5, 0, -0.15, 0.5, 0.034, 0.15, C.plankD);
    box(-0.5, 0.034, -0.15, 0.5, 0.80, -0.12, C.plank2);
    for (const x of [-0.5, 0.466]) box(x, 0.034, -0.15, x + 0.034, 0.80, 0.15, C.plank2);
    for (const y of [0.034, 0.40, 0.766]) box(-0.466, y, -0.12, 0.466, y + 0.034, 0.15, C.plank);
    for (const [i, x] of [-0.44, -0.40, -0.36, -0.31, 0.10, 0.14, 0.19].entries())
      box(x, 0.068, -0.10, x + 0.034, 0.30 - (i % 3) * 0.02, 0.10, [C.iron, C.cream2, C.plankD][i % 3]);
  },
  plant({ box, colors: C }) {
    box(-0.15, 0, -0.15, 0.15, 0.30, 0.15, C.stoneD);
    box(-0.017, 0.30, -0.017, 0.017, 1.10, 0.017, C.plankD);
    for (const [x, y, z] of [[-0.16, 0.55, 0], [0.12, 0.75, -0.08], [-0.05, 0.95, 0.12], [0.05, 1.15, -0.05]])
      box(x - 0.08, y, z - 0.08, x + 0.08, y + 0.12, z + 0.08, C.moss);
  },
  scroll({ box, colors: C }) {
    box(-0.20, 1.92, -0.04, 0.20, 1.94, 0.00, C.iron);
    box(-0.17, 1.0, -0.04, 0.17, 1.92, -0.02, C.cream);
    box(-0.20, 0.98, -0.04, 0.20, 1.0, -0.017, C.iron);
  },
  cushion({ box, colors: C, style = {} }) {
    box(-0.26, 0, -0.26, 0.26, 0.12, 0.26, C[style.cover] || C.cream2);
  },
  lowtable({ box, colors: C }) {
    box(-0.40, 0.31, -0.20, 0.40, 0.34, 0.20, C.plank);
    for (const x of [-0.37, 0.336]) for (const z of [-0.17, 0.136]) box(x, 0, z, x + 0.034, 0.31, z + 0.034, C.plankD);
  },
};
export function drawDecorPlain(kind, args) { plain[kind](args); }
