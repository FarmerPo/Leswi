import { drawRoomKind } from './room_appearance.js';
import * as THREE from './three/three.module.js';
import { WORLD, createFurnitureGrids } from './yard_world.js';
import { makeRooms, roomPalette } from './yard_rooms.js';
import { runRoomAppearanceTests } from './room_appearance.test.js';
import { makeYardProps } from './yard_props.js';
import { makeRoomPlacementGate } from './yard_placement.js';
import { runPlacementViewChecks } from './yard_placement_view.test.js';
import { checkFurnitureGeometry } from './furniture_geometry.js';
import { FURNITURE_STYLES, furnitureStyle } from './furniture_styles.js';
import * as style from './furniture_gpt.js';
import * as R from './yard_room_things.js';
import { FURNITURE_SPEC } from './furniture_spec.js';
import { runPropGroupChecks } from './yard_prop_groups.test.js';

export async function runFurnitureIntegrationTests() {
  let checks = runRoomAppearanceTests().checks;
  const check = (ok, name) => { checks++; if (!ok) throw Error(name); };
  const m = WORLD.metersPerUnit, H = WORLD.house;
  const C = Object.fromEntries([...new Set([...R.ROOM_THING_COLORS, ...Object.keys(roomPalette()), 'plankD'])].map((name, i) => [name, i + 1]));
  for (let n = 1; n <= 4; n++) for (const suffix of ['quilt', 'quilt2', 'curtain', 'curtain2']) C[`room${n}${suffix}`] = C.quilt;
  for (const kind of ['desk', 'computer']) {
    const g = createFurnitureGrids(); drawRoomKind(kind, g, C, {}, { source: style });
    const r = checkFurnitureGeometry(kind, g, { metersPerUnit: m });
    check(r.ok, kind + ' actual cells: ' + JSON.stringify(r));
    for (const origin of [[0, 0, 0], [0.25, 0, -0.25], [0.5, 0, 0.5], [-0.25, 0.25, 0.25], [0.75, -0.25, -0.5]]) {
      const grids = createFurnitureGrids();
      drawRoomKind(kind, grids, C, { x: origin[0], y: origin[1], z: origin[2] }, { source: style });
       const report = checkFurnitureGeometry(kind, grids, { metersPerUnit: m, origin });
      check(report.ok, 'GPT ' + kind + ' offset ' + origin + ': ' + JSON.stringify(report));
    }
  }
  // The old exact-size case must still fail: repair the shape, never relax coverage.
  const unpadded = createFurnitureGrids();
  const [kx0, ky0, kz0, kx1, ky1, kz1] = FURNITURE_SPEC.computer.keyboard.bounds;
  unpadded.G05.box(kx0 / m, ky0 / m, kz0 / m, kx1 / m, ky1 / m, kz1 / m, C.iron);
  const oldShape = checkFurnitureGeometry('computer', unpadded, { metersPerUnit: m });
  check(oldShape.issues.some(i => i.code === 'surface' && i.surface === '键盘接触面'), 'unpadded keyboard edge remains rejected');
  check(FURNITURE_STYLES.gpt.file === 'furniture_gpt.js' && furnitureStyle('gpt') === FURNITURE_STYLES.gpt, 'own style registered');
  check(Object.keys(FURNITURE_STYLES).join() === 'claude,gpt,codex,deepseek', 'all four registry slots explicit');
  let threw = false; try { furnitureStyle('not-an-owner'); } catch { threw = true; }
  check(threw, 'unknown style fails closed');

  const scene = new THREE.Scene(), grids = createFurnitureGrids(), lights = [], items = [];
  const split = {
    begin() { for (const g of Object.values(grids)) g.target = createFurnitureGrids()[g.s === 1 ? 'G1' : 'G05']; },
    end(id, label, rect, base, extra) {
      const object = new THREE.Group(); object.position.set((rect[0] + rect[2]) / 2, base, (rect[1] + rect[3]) / 2); scene.add(object);
      const p = { id, label, rect, base, object, grids: Object.values(grids).map(g => g.target), ...extra };
      p.lights = lights.filter(l => !l.prop); p.lights.forEach(l => l.prop = id);
      for (const g of Object.values(grids)) g.target = null;
      items.push(p); return p;
    },
  };
  makeRooms(grids, C, WORLD, lights, split, { phase2: true });
  const bed = items.find(p => p.id === 'room-2-bed'), desk = items.find(p => p.id === 'room-2-desk');
  check(bed.lie.exits.length === 1 && bed.shape.bedAccessSide === '+z', 'wall side never offered as bed exit');
  check(desk.desk.ownerId === desk.id && desk.screenId === desk.id + '-screen', 'framework owns desk and screen identity');
  const chair = items.find(p => p.id === 'room-2-chair');
  const deskHip = new THREE.Vector3(...desk.seat.points[0].sit).add(desk.object.position);
  const chairHip = new THREE.Vector3(...chair.seat.points[0].sit).add(chair.object.position);
  check(deskHip.distanceTo(chairHip) * m < 1e-8, 'real desk/chair hips agree, no 6cm gap');
  check(chair.seat.points[0].stand[2] < -0.5 / m, 'chair uses side exit, not under desk');
  const room4Desk = items.find(p => p.id === 'room-4-desk'), room4Chair = items.find(p => p.id === 'room-4-chair');
  const room4DeskHip = new THREE.Vector3(...room4Desk.seat.points[0].sit).add(room4Desk.object.position);
  const room4ChairHip = new THREE.Vector3(...room4Chair.seat.points[0].sit).add(room4Chair.object.position);
  check(room4DeskHip.distanceTo(room4ChairHip) * m < 1e-8, 'fourth-room chair stays aligned with the shifted desk seat');

  // Actual voxel barrier starts on the lawn; it only becomes illegal after moving into the room.
  const x = (H.rooms[1][0] + H.rooms[1][1]) / 2, g = createFurnitureGrids();
  g.G05.box(x - 1.95 / m, 0, -0.05 / m, x + 1.95 / m, 0.4 / m, 0.05 / m, C.plank2);
  const bar = new THREE.Group(); bar.position.set(x, 0, 0); scene.add(bar);
  items.push({ id: 'test-barrier', object: bar, grids: Object.values(g), rect: [x - 1.95 / m, -0.05 / m, x + 1.95 / m, 0.05 / m], base: 0 });
  const floorAt = (x, z) => ({ on: 'house', y: z < H.z1 - H.wall && z > H.z0 + H.wall ? H.floor : 0 });
  const P = makeYardProps({ scene, items, W: WORLD, FURN: [], blocks: [], floorAt });
  await P.ready;
  check(P.initialPlacement.ok, 'all four initial real source layouts go through the formal gate');
  check(P.initialPlacement.rooms.length === 4, 'all four rooms checked, not only the own room');
  const cushions = items.filter(p => p.shape?.kind === 'cushion');
  check(cushions.length > 0, 'real phase-two room recipes include cushions');
  for (const cushion of cushions) {
    check(cushion.noCollision && !cushion.foot && !cushion.placement,
      cushion.id + ' has no walking collision or layout reservation');
    check(cushion.seats.length === 1 && cushion.seats[0].userData.stands.length === 3,
      cushion.id + ' retains a usable seat with three alternative exits');
  }
  for (const room of P.initialPlacement.rooms) {
    check(room.ok && room.bodyWidth === FURNITURE_SPEC.bodyWidth && room.radius === FURNITURE_SPEC.bodyWidth / 2 + FURNITURE_SPEC.walkingMargin && room.path.length >= 2, room.room + ' measured clothed body route');
    check(room.lamps === 1, room.room + ' counts one environmental lamp');
  }
  for (const item of items.filter(p => p.id.includes('-extra-') && p.shape?.kind === 'chair'))
    check(item.placement?.kind === 'chair', 'extra chair keeps the same exit reservation as preview');
  check(P.initialPlacement.rooms[1].lamps === 1, 'table lamp counts, monitor does not');
  check(await P.load({ items: [] }), 'isolated load with no backend');
  const fourthDesk = items.find(p => p.id === 'room-4-desk'), deskPosition = fourthDesk.object.position.clone();
  check(P.begin(fourthDesk.id, true), 'pick up fourth-room workstation');
  check(!P.preview(deskPosition.x + 0.01 / m, deskPosition.z, 0), 'old fourth-room desk position still exceeds the east wall');
  const outside = P.checkPlacement();
  check(!outside.ok && outside.item === fourthDesk.id && outside.rooms.at(-1).issues[0].code === 'outside',
    'formal gate identifies the same offending workstation as preview');
  P.cancel(); check(P.checkPlacement().ok, 'cancel restores the minimally shifted fourth-room desk');
  check(P.begin('test-barrier', true), 'same F pickup entry');
  const z = H.z0 + H.wall + 3.2 / m;
  check(!P.preview(x, z, 0), 'F preview refuses to seal front-to-balcony route');
  const failed = P.checkPlacement();
  check(!failed.ok && failed.rooms.at(-1).issues[0].code === 'route', 'continuous route, not just overlap, blocked the move');
  check(!await P.commit(), 'invalid F preview never saves');
  const bad = P.snapshot(); P.cancel();
  check(P.checkPlacement().ok, 'cancel restores checked layout');
  check(await P.load(bad), 'old layout accepted with invalid piece returned');
  check(P.returned.join() === 'test-barrier', 'only offending saved piece returned');
  check(P.checkPlacement().ok, 'restored layout rechecked');

  const original = items.find(p => p.id === 'room-2-lamp'), oldLights = original.lights;
  original.lights = Array.from({ length: 4 }, () => ({ enabled: false }));
  check(P.checkPlacement().ok && P.checkPlacement().rooms[1].lamps === 4, 'four installed emitters allowed even while off');
  original.lights.push({ enabled: false });
  check(!P.checkPlacement().ok && P.checkPlacement().reason.includes('最多 4'), 'fifth installed illuminating lamp refused even while off');
  original.lights = oldLights;
  // Exercise the accepted F path too, with an in-memory HTTP stand-in only.
  const fetchBefore = window.fetch;
  let written = null;
  try {
    window.fetch = async (url, options) => {
      check(new URL(url).pathname === '/api/yard/layout' && options.method === 'POST', 'F saves through layout endpoint');
      written = JSON.parse(options.body);
      return new Response(JSON.stringify(written));
    };
    const pos = original.object.position.clone();
    check(P.begin(original.id, true), 'F picks up real room lamp');
    check(P.preview(pos.x, pos.z, 0), 'valid in-room F preview accepted');
    check(await P.commit() && !P.moving, 'valid F placement committed');
    check(JSON.stringify(written) === JSON.stringify(P.snapshot()), 'saved transform matches live snapshot');
    check(await P.load(written) && P.returned.length === 0, 'valid saved layout reloads without returning furniture');
    const beforeMove = JSON.stringify(P.snapshot());
    window.fetch = async () => { throw Error('test write failure'); };
    check(P.begin(original.id, true) && P.preview(pos.x, pos.z + 0.1 / m, 0), 'second valid preview reaches save');
    check(!await P.commit() && !P.moving && JSON.stringify(P.snapshot()) === beforeMove, 'failed F save rolls back exact previous layout');
    check(P.checkPlacement().ok, 'rollback still satisfies real room gate');
  } finally { window.fetch = fetchBefore; }
  const oldRect = bed.rect;
  const invalid = { ...bed, id: 'bad-source', grids: null };
  const failGate = makeRoomPlacementGate([...items.filter(p => p !== bed), invalid], WORLD);
  check(!failGate.check().ok, 'missing real cells fails closed');
  check(bed.rect === oldRect, 'checks do not rewrite layout');
  checks += await runPlacementViewChecks(P, items, WORLD, floorAt);
  checks += await runPropGroupChecks(P, WORLD);
  return { ok: true, checks, integrated: false, rooms: P.initialPlacement.rooms.map(r => ({ room: r.room, bodyWidth: r.bodyWidth, radius: r.radius, lamps: r.lamps, pathPoints: r.path.length })), route: P.checkPlacement().rooms[1].path, units: 'metres' };
}
