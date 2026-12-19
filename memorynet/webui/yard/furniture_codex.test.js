// Exercise Codex's complete layout through the production drawing and placement gates.
import * as THREE from './three/three.module.js';
import { WORLD, createFurnitureGrids, furniturePreviewPalette } from './yard_world.js';
import { makeRooms, roomPalette, roomFrame, ROOMS } from './yard_rooms.js';
import { makeRoomPlacementGate } from './yard_placement.js';
import { drawnCells, checkFurnitureGeometry } from './furniture_geometry.js';
import { drawRoomKind } from './room_appearance.js';
import * as source from './furniture_codex.js';
import { FURNITURE_SPEC as S, furniturePose, roomFurnitureRotation } from './furniture_spec.js';

export function runCodexRoomTests() {
  let checks = 0;
  const check = (ok, message) => { checks++; if (!ok) throw Error(message); };
  const C = Object.fromEntries(Object.keys({ ...furniturePreviewPalette(), ...roomPalette() }).map((k, i) => [k, i + 1]));
  for (const kind of ['shelf', 'plant', 'rug', 'lowtable', 'scroll']) {
    const grids = createFurnitureGrids();
    drawRoomKind(kind, grids, C, {}, { source });
    const geometry = checkFurnitureGeometry(kind, grids, { metersPerUnit: WORLD.metersPerUnit });
    check(geometry.ok, kind + ': ' + JSON.stringify(geometry.issues));
  }
  const doorGrids = createFurnitureGrids();
  check(drawRoomKind('door', doorGrids, C, {}, { source, context: { variant: 'pocket' } }), 'owner draws the pocket leaf');
  check(checkFurnitureGeometry('door', doorGrids, { metersPerUnit: WORLD.metersPerUnit }).ok, 'pocket leaf stays inside the door envelope');
  const boxes = [];
  check(source.draw('door', { box: (...b) => boxes.push(b), colors: C, context: { variant: 'slider' } }) === false && !boxes.length,
    'balcony leaves retain the shared slider drawing');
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
  makeRooms(grids, C, WORLD, lights, split, { phase2: true, onlyRoom: 3 });
  const door = items.find(p => p.id === 'room-3-front-0');
  check(door.fixed && door.shape.kind === 'pocket' && door.shape.open[0] > 0, 'custom leaf retains the eastward locked pocket mechanism');
  const doorColors = new Set(door.grids.flatMap(g => [...g.cells()].map(row => row[3])));
  for (const material of ['cream', 'brass', 'iron']) check(doorColors.has(C['room3material_' + material] ?? C[material]),
    'door detail survives world-grid rasterization: ' + material + ': ' + [...doorColors]);
  const extras = items.filter(p => p.id.startsWith('room-3-extra-'));
  check(extras.length === 7, 'all seven additions reach the real room');
  for (const item of extras) check(!item.fixed, item.id + ' must remain movable');
  for (const kind of ['rug', 'scroll']) check(extras.find(p => p.shape.kind === kind).noCollision, kind + ' is walk-through');
  const solids = items.filter(p => !p.fixed && !p.noCollision).map(p => ({ id: p.id,
    b: drawnCells(p.grids, { metersPerUnit: WORLD.metersPerUnit }).bounds }));
  for (let i = 0; i < solids.length; i++) for (let j = i + 1; j < solids.length; j++) {
    const a = solids[i], b = solids[j];
    check(![0, 2].every(k => Math.min(a.b[k + 3], b.b[k + 3]) - Math.max(a.b[k], b.b[k]) > 1e-9),
      'actual furniture overlaps: ' + a.id + '/' + b.id);
  }
  const reading = ROOMS[2].phase2.pieces.find(p => p.kind === 'chair');
  const stand = furniturePose({ x: reading.x, z: reading.z, rotation: roomFurnitureRotation(reading.rot) }).point(S.chair.stand);
  const frame = roomFrame(WORLD, 2), atStand = frame.at(stand[0], stand[2]), m = WORLD.metersPerUnit;
  for (const solid of solids.filter(p => p.id !== 'room-3-extra-5')) {
    const [x, z] = [atStand.x * m, atStand.z * m], b = solid.b;
    const dx = Math.max(b[0] - x, 0, x - b[3]), dz = Math.max(b[2] - z, 0, z - b[5]);
    check(Math.hypot(dx, dz) > S.bodyWidth / 2 + S.walkingMargin, 'reading chair exit blocked by ' + solid.id);
  }
  const gate = makeRoomPlacementGate(items, WORLD), report = gate.check();
  check(report.ok, JSON.stringify(report));
  const room = report.rooms.find(r => r.room === 'room-3');
  check(room.bodyWidth === S.bodyWidth && room.path.length > 1, 'real clothed width and continuous front-to-balcony route');
  const table = extras.find(p => p.shape.kind === 'lowtable'), original = table.object.position.clone();
  const at = roomFrame(WORLD, 2).at(3, 5.3);
  table.object.position.set(at.x, at.y, at.z);
  check(!gate.check().ok, 'moving the low table into the front doorway is rejected');
  table.object.position.copy(original);
  check(gate.check().ok, 'restoring the reviewed layout restores passage');
  return { ok: true, checks, additions: extras.length, pathPoints: room.path.length, integrated: false };
}
