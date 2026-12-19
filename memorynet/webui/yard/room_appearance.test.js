// All kinds share the same owner entry and exact drawing-envelope rejection.
import { WORLD, createFurnitureGrids } from './yard_world.js';
import { ROOMS, roomPalette } from './yard_rooms.js';
import * as R from './yard_room_things.js';
import { FURNITURE_SPEC as S, furnitureKind } from './furniture_spec.js';
import { FURNITURE_STYLES } from './furniture_styles.js';
import { drawRoomKind, makeRoomThing, roomMaterialColors } from './room_appearance.js';
import { runPocketDoorTests } from './yard_pocket_door.test.js';
import { checkFurnitureGeometry } from './furniture_geometry.js';

export function runRoomAppearanceTests() {
  let checks = 0;
  const check = (ok, label) => { checks++; if (!ok) throw Error(label); };
  const C = Object.fromEntries([...new Set([...R.ROOM_THING_COLORS, ...Object.keys(roomPalette())])].map((key, i) => [key, i + 1]));
  const m = WORLD.metersPerUnit, origins = [[0,0,0],[0.25,0,-0.25],[0.5,0,0.5],[-0.25,0.25,0.25],[0.75,-0.25,-0.5]];
  for (const [i, original] of ROOMS.entries()) {
    const room = { ...original, ...original.phase2 }, colors = roomMaterialColors(C, room, i + 1), source = FURNITURE_STYLES[room.owner];
    for (const kind of ['bed', 'chair', 'lamp']) for (const origin of origins) {
      const g = createFurnitureGrids(), lights = [];
      const shape = makeRoomThing(kind, g, colors, { x: origin[0], y: origin[1], z: origin[2], rot: kind === 'chair' ? 180 : 0 },
        { room, source, lights, contract: true, bedAccessSide: room.bed?.bedAccessSide || '-z', style: { cover: `room${i + 1}quilt`, cover2: `room${i + 1}quilt2` } });
      const result = checkFurnitureGeometry(kind, g, { metersPerUnit: m, origin, bedAccessSide: room.bed?.bedAccessSide || '-z' });
      check(result.ok, room.owner + ' ' + kind + ' five-offset geometry: ' + JSON.stringify(result));
      check(kind === 'lamp' ? lights.length === 1 && shape.info.lamp.p.length === 3 : kind === 'bed' ? shape.extra.lie.exits.length === 1 : shape.extra.seat.points.length === 1, kind + ' shared interactions retained');
    }
    for (const variant of ['front', 'slider']) for (const side of [-1, 1]) {
      const g = createFurnitureGrids(), at = { x: 0.25, z: -0.25 }, options = { side, sign: true, ...(variant === 'slider' ? { variant } : {}) };
      const shape = makeRoomThing('door', g, colors, at, { room, source, context: options });
      const legacy = (variant === 'slider' ? R.makeSlidingLeaf : R.makeDoorLeaf)({ G05: { box() {} } }, colors, at, options);
      check(JSON.stringify(shape) === JSON.stringify(legacy), room.owner + ' door keeps framework translation, aperture and collision metadata');
      check([...g.G05.cells()].length > 0, 'door single entry actually paints a leaf');
    }
  }
  for (const kind of Object.keys(S).filter(k => S[k]?.envelope)) {
    const b = [...furnitureKind(kind).envelope]; b[3] += 0.001;
    let rejected = false;
    try { drawRoomKind(kind, createFurnitureGrids(), C, {}, { source: { draw(k, { box }) { box(...b, C.iron); } } }); } catch (e) { rejected = e.message.includes('超出 furniture_spec 外框'); }
    check(rejected, kind + ' rejects even a 1 mm author overhang with the identical gate');
  }
  for (const kind of ['bed', 'chair', 'lamp', 'door']) {
    let calls = 0;
    const g = createFurnitureGrids();
    makeRoomThing(kind, g, C, {}, { source: { draw(k) { calls++; check(k === kind, 'fallback requested same kind'); return false; } }, context: { side: 1 } });
    check(calls === 1 && [...g.G05.cells()].length > 0, kind + ' false selects common drawing through same renderer');
  }
  const grid = createFurnitureGrids().G1;
  grid.box(0, -0.6, 0, 10, 1.4, 10, C.plank);
  const cells = () => [...grid.cells()].map(r => r.slice(0, 3).join(',')).sort().join('|'), before = cells();
  drawRoomKind('floor', {}, C, { y: 1.4 }, { grid, context: { width: 1, depth: 1 }, mask: () => true,
    source: { draw(kind, { box, spec }) { box(0, -0.08, 0, spec.surface.width, 0, spec.surface.depth, C.iron); } } });
  check(cells() === before && [...grid.cells()].some(r => r[3] === C.iron), 'floor changes finish but cannot add/remove support');
  let raised = false;
  try { drawRoomKind('floor', {}, C, {}, { grid, context: { width: 1, depth: 1 }, mask: () => true,
    source: { draw(k, { box }) { box(0,-0.08,0,1,0.001,1,C.iron); } } }); } catch { raised = true; }
  check(raised, 'floor refuses even a 1 mm raised surface');
  const wall = createFurnitureGrids().G1; wall.box(0, -0.6, 0, 10, 20, 1, C.plank);
  const wallBefore = [...wall.cells()].map(r => r.slice(0,3).join(',')).sort().join('|');
  drawRoomKind('baseboard', {}, C, {}, { grid: wall, context: { width: 1 }, mask: () => true,
    source: { draw(k, { box }) { box(0,0,0,1,0.6,0.034,C.cream); box(0,0,0,1,0.1,0.034,C.iron); } } });
  check([...wall.cells()].map(r => r.slice(0,3).join(',')).sort().join('|') === wallBefore, 'wall finish cannot fill structural holes');
  check([...wall.cells()].some(r => r[3] === C.iron), 'later surface boxes can overpaint earlier ones');
  for (const draw of [() => true, (k, { box }) => { box(0,0,0,0.01,0.01,0.01,C.iron); return false; }]) {
    let failed = false; try { drawRoomKind('chair', createFurnitureGrids(), C, {}, { source: { draw } }); } catch { failed = true; }
    check(failed, 'empty success or drawn false cannot masquerade as a default fallback');
  }
  const pocket = runPocketDoorTests();
  return { ok: true, checks: checks + pocket.checks, pocket }; 
}
