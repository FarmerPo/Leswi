// GPT's phase-two room: owner shapes, untouched current layout and production walking gate.
import * as THREE from './three/three.module.js';
import { WORLD, createFurnitureGrids, furniturePreviewPalette } from './yard_world.js';
import { makeRooms, roomPalette, roomFrame, ROOMS } from './yard_rooms.js';
import { makeRoomPlacementGate } from './yard_placement.js';
import { drawnCells, checkFurnitureGeometry } from './furniture_geometry.js';
import { drawRoomKind } from './room_appearance.js';
import * as source from './furniture_gpt.js';
import { FURNITURE_SPEC as S, furniturePose } from './furniture_spec.js';

export function runGptRoomTests() {
  let checks = 0;
  const check = (ok, message) => { checks++; if (!ok) throw Error(message); };
  const room = ROOMS[1], C = Object.fromEntries(Object.keys({ ...furniturePreviewPalette(), ...roomPalette(), ...room.materials }).map((k, i) => [k, i + 1]));
  check(room.pieces.length === 0 && room.outside.length === 0, 'current room has no phase-two additions');
  check(room.lamp.x === 3.40 && room.lamp.z === 3.35 && room.lamp.rot === 0, 'current lamp has not moved');
  check(room.phase2.pieces !== room.pieces, 'preview pieces cannot mutate the current layout');
  for (const kind of ['shelf', 'plant', 'rug', 'scroll', 'cushion', 'lowtable', 'door']) {
    const context = kind === 'door' ? { variant: 'pocket', sign: true } : {};
    const records = [];
    check(source.draw(kind, { box: (...a) => records.push(a), colors: C, context, spec: S }) !== false && records.length > 0, kind + ' is owner-drawn, not fallback');
    const grids = createFurnitureGrids();
    drawRoomKind(kind, grids, C, {}, { source, context });
    const geometry = checkFurnitureGeometry(kind, grids, { metersPerUnit: WORLD.metersPerUnit });
    check(geometry.ok, kind + ': ' + JSON.stringify(geometry.issues));
    if (kind === 'door') {
      check(Math.min(...records.map(b => b[0])) === -0.70 && Math.max(...records.map(b => b[3])) === 0.70, 'pocket leaf spans the entire 1.4 m opening');
      const unused = [];
      check(source.draw('door', { box: (...a) => unused.push(a), colors: C, context: { variant: 'slider' } }) === false && !unused.length, 'balcony leaf remains with the common renderer');
    }
  }
  const grids = createFurnitureGrids(), items = [], lights = [];
  const split = {
    begin() { for (const [key, grid] of Object.entries(grids)) grid.target = createFurnitureGrids()[key]; },
    end(id, label, rect, base, extra) {
      const object = new THREE.Group(); object.position.set((rect[0] + rect[2]) / 2, base, (rect[1] + rect[3]) / 2);
      const item = { id, label, rect, bounds: rect, base, object, grids: Object.values(grids).map(g => g.target), ...extra };
      for (const grid of Object.values(grids)) grid.target = null;
      items.push(item); return item;
    },
  };
  makeRooms(grids, C, WORLD, lights, split, { phase2: true, onlyRoom: 2 });
  const extras = items.filter(p => p.id.startsWith('room-2-extra-'));
  check(extras.length === 12, 'all twelve additions reach the production room');
  for (const item of extras) {
    check(!item.fixed, item.id + ' stays movable');
    if (['rug', 'scroll'].includes(item.shape.kind)) check(item.noCollision, item.id + ' does not obstruct walking');
  }
  const solids = items.filter(p => !p.fixed && !p.noCollision).map(p => ({ id: p.id,
    b: drawnCells(p.grids, { metersPerUnit: WORLD.metersPerUnit }).bounds }));
  for (let i = 0; i < solids.length; i++) for (let j = i + 1; j < solids.length; j++) {
    const a = solids[i], b = solids[j];
    check(![0, 2].every(k => Math.min(a.b[k + 3], b.b[k + 3]) - Math.max(a.b[k], b.b[k]) > 1e-9),
      'solid drawing overlap: ' + a.id + '/' + b.id);
  }
  // Do not pass a walking-only gate while leaving the lamp switch inaccessible.
  const lamp = room.phase2.lamp, stand = furniturePose({ x: lamp.x, z: lamp.z, rotation: lamp.rot * Math.PI / 180 }).point(S.lamp.stand);
  const radius = S.bodyWidth / 2 + S.walkingMargin;
  check(stand[0] >= radius && stand[0] <= 4 - radius && stand[2] >= radius && stand[2] <= 6 - radius, 'lamp standing body fits within the room');
  const standWorld = roomFrame(WORLD, 1).at(stand[0], stand[2]), m = WORLD.metersPerUnit;
  for (const solid of solids.filter(p => p.id !== 'room-2-lamp')) {
    const b = solid.b, x = standWorld.x * m, z = standWorld.z * m;
    const dx = Math.max(b[0] - x, 0, x - b[3]), dz = Math.max(b[2] - z, 0, z - b[5]);
    check(Math.hypot(dx, dz) > radius, 'lamp standing space blocked by ' + solid.id);
  }
  const gate = makeRoomPlacementGate(items, WORLD), report = gate.check();
  check(report.ok, JSON.stringify(report));
  const checked = report.rooms.find(r => r.room === 'room-2');
  check(checked.bodyWidth === S.bodyWidth && checked.path.length > 1, 'real clothed width and continuous front-to-balcony route');
  const table = extras.find(p => p.shape.kind === 'lowtable'), original = table.object.position.clone();
  const at = roomFrame(WORLD, 1).at(2, 5.3);
  table.object.position.set(at.x, at.y, at.z);
  check(!gate.check().ok, 'moving the table into the front doorway is rejected');
  table.object.position.copy(original);
  check(gate.check().ok, 'restoring the layout restores passage');
  return { ok: true, checks, additions: extras.length, pathPoints: checked.path.length, integrated: false };
}
