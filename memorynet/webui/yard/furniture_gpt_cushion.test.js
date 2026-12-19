// Production room assembly and production seat checks; no personal layouts or caches.
import * as THREE from 'three';
import { WORLD, createFurnitureGrids, furniturePreviewPalette } from './yard_world.js';
import { makeRooms, roomPalette } from './yard_rooms.js';
import { makeYardProps } from './yard_props.js';
import { drawnCells } from './furniture_geometry.js';
import { BODY_FILES } from './furniture_rehearsal.js';
import { blockBody } from './motion_check_body.js';
import ROOM from './rooms/room-2.js';

export async function runFurnitureRehearsalTests() {
  let checks = 0;
  const check = (ok, message) => { checks++; if (!ok) throw Error(message); };
  const m = WORLD.metersPerUnit, grids = createFurnitureGrids(), items = [], scene = new THREE.Scene();
  const C = Object.fromEntries(Object.keys({ ...furniturePreviewPalette(), ...roomPalette() }).map((k, i) => [k, i + 1]));
  const split = {
    begin() { for (const [key, grid] of Object.entries(grids)) grid.target = createFurnitureGrids()[key]; },
    end(id, label, rect, base, extra) {
      const object = new THREE.Group();
      object.position.set((rect[0] + rect[2]) / 2, base, (rect[1] + rect[3]) / 2);
      const targets = Object.values(grids).map(grid => grid.target);
      const b = drawnCells(targets, { metersPerUnit: m }).bounds;
      // checkSeat uses each object's world AABB. Enclose its actual production voxels,
      // not a hand-sized mock: this has exactly the same bounds as a rendered mesh.
      if (b && b.every(Number.isFinite)) {
        const lo = new THREE.Vector3(...b.slice(0, 3)).divideScalar(m);
        const hi = new THREE.Vector3(...b.slice(3)).divideScalar(m);
        const mesh = new THREE.Mesh(new THREE.BoxGeometry(...hi.clone().sub(lo).toArray()));
        mesh.position.copy(lo.add(hi).multiplyScalar(0.5).sub(object.position)); object.add(mesh);
      }
      const item = { id, label, rect, bounds: rect, base, object, grids: targets, ...extra };
      for (const grid of Object.values(grids)) grid.target = null;
      items.push(item); scene.add(object); return item;
    },
  };
  makeRooms(grids, C, WORLD, [], split, { phase2: true, onlyRoom: 2 });
  const props = makeYardProps({ scene, items, W: WORLD, FURN: [], blocks: [],
    floorAt: () => ({ on: 'floor', y: WORLD.house.floor }), layout: { items: [] } });
  await props.ready;
  check(props.initialPlacement.ok, 'production placement: ' + JSON.stringify(props.initialPlacement));
  check(ROOM.pieces.length === 0, 'live room remains unchanged');
  const cushions = items.filter(p => p.shape?.kind === 'cushion');
  const table = items.find(p => p.shape?.kind === 'lowtable');
  check(cushions.length === 2 && Boolean(table), 'two cushions and their low table are present');
  check(!table.noCollision, 'the low table remains a walking obstacle');
  const [a, b] = cushions.map(p => p.rect);
  check(a[2] <= b[0] || b[2] <= a[0] || a[3] <= b[1] || b[3] <= a[1], 'the two cushions do not overlap');
  const rows = [];
  for (const cushion of cushions) {
    check(cushion.noCollision && !cushion.placement && !cushion.foot, 'unused cushions reserve no walking or motion space');
    const a = cushion.rect, b = table.rect;
    const gap = Math.hypot(Math.max(a[0] - b[2], b[0] - a[2], 0), Math.max(a[1] - b[3], b[1] - a[3], 0)) * m;
    check(gap >= 0.30 - 1e-9 && gap <= 0.50 + 1e-9, cushion.id + ' table gap: ' + gap);
    const seat = cushion.seats[0];
    for (const file of BODY_FILES) {
      const response = await fetch('./codex_sf/' + file); check(response.ok, 'body loads: ' + file);
      const body = blockBody(await response.json(), file); body.person.rig = body.rig;
      const before = body.person.wrap.position.clone(), result = props.checkSeat(body.person, seat);
      check(result.ok, cushion.id + '/' + file + ': ' + JSON.stringify(result));
      check(body.person.wrap.position.equals(before) && !body.person.chair && !body.rig.layers.act,
        'seat trial restores the current body and animation');
      const center = cushion.object.localToWorld(seat.userData.anchor.clone());
      const toward = table.object.getWorldPosition(new THREE.Vector3()).sub(center).setY(0).normalize();
      const forward = new THREE.Vector3(0, 0, -1).applyQuaternion(seat.getWorldQuaternion(new THREE.Quaternion()));
      const facingDot = forward.dot(toward);
      check(facingDot > 0.999, cushion.id + '/' + file + ' faces the nearest table');
      rows.push({ cushion: cushion.id, body: file, ok: true, gap, facingDot,
        exit: seat.getWorldPosition(new THREE.Vector3()).sub(center).multiplyScalar(m).toArray(),
        sweep: [result.sweep.min.toArray(), result.sweep.max.toArray()].map(a => a.map(n => n * m)) });
    }
  }
  return { ok: true, checks, rows, scope: 'real-room-current-body-seat-check', integrated: false };
}
