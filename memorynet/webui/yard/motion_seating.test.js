import * as style from './furniture_codex.js';
import * as alternate from './furniture_styles/codex_archive.js';
import { blockBody } from './motion_check_body.js';
import { BODY_FILES, roomFurniture, checkPreviewRoom, checkDeskMotion, walkingWidth, bindPreviewDesk } from './furniture_rehearsal.js';
import { WORLD, createFurnitureGrids, furniturePreviewPalette } from './yard_world.js';
import { FURNITURE_SPEC as S } from './furniture_spec.js';
import { checkFurnitureGeometry } from './furniture_geometry.js';
import { play, update } from './motion.js';
import { DESK_TYPING } from './motions_lib.js';
import { makeRoomThing, drawRoomKind } from './room_appearance.js';
import room from './rooms/room-3.js';
import { measureSoftParts } from './soft_obstacles.js';

export async function runFurnitureRehearsalTests() {
  let checks = 0;
  const assert = (ok, message) => { checks++; if (!ok) throw Error(message); };
  const data = await Promise.all(BODY_FILES.map(async file => (await fetch('./codex_sf/' + file)).json()));
  const bodies = data.map((d, i) => blockBody(d, BODY_FILES[i])), items = roomFurniture(2, style).items;
  const bodyChoice = new URL(import.meta.url).searchParams.get('body');
  assert(bodyChoice === null || /^[0-3]$/.test(bodyChoice), 'choose one real body or run all four');
  const widths = bodies.map(walkingWidth), rows = [], rows120 = [], rowsAlternate = [];
  const m = WORLD.metersPerUnit, colors = Object.fromEntries(Object.keys(furniturePreviewPalette()).map((key, i) => [key, i + 1]));
  for (const look of [style, alternate]) {
    assert(checkPreviewRoom(roomFurniture(2, look), Math.max(...widths)).ok, 'both variants fit the real-width room');
    for (const kind of ['desk', 'computer']) for (const origin of [[0, 0, 0], [0.25, 0, -0.25], [0.5, 0, 0.5], [-0.25, 0.25, 0.25], [0.75, -0.25, -0.5]]) {
      const grids = createFurnitureGrids();
      drawRoomKind(kind, grids, colors, { x: origin[0], y: origin[1], z: origin[2] }, { source: look });
      const r = checkFurnitureGeometry(kind, grids, { metersPerUnit: m, origin });
      assert(r.ok, kind + ': five grid offsets: ' + JSON.stringify(r.issues));
    }
  }
  for (const kind of ['bed', 'chair', 'lamp']) for (const origin of [[0, 0, 0], [0.25, 0, -0.25], [0.5, 0, 0.5], [-0.25, 0.25, 0.25], [0.75, -0.25, -0.5]]) {
    const grids = createFurnitureGrids();
    makeRoomThing(kind, grids, colors, { x: origin[0], y: origin[1], z: origin[2], rot: kind === 'chair' ? 180 : 0 },
      { room, contract: true, bedAccessSide: '+z' });
    const result = checkFurnitureGeometry(kind, grids, { metersPerUnit: m, origin, bedAccessSide: '+z' });
    assert(result.ok, 'owner ' + kind + ': five offsets: ' + JSON.stringify(result.issues));
  }
  for (const body of bodyChoice === null ? bodies : [bodies[Number(bodyChoice)]]) {
    assert(body.rig.seatOffset > 0 && Number.isFinite(body.rig.seatOffset), 'thigh underside must be measured');
    assert(!body.unknown.length, 'visible blocks must have a classification');
    assert(body.parts.some(p => p.role === 'accessory'), 'accessories must remain available for furniture checks');
    assert(body.parts.filter(p => /Hair|Ahoge|Cheek_Lock|Tail|Wing|Fluke/i.test(p.name.split('/')[0])).every(p => p.role === 'accessory'), 'hair/tail/wing is not torso or face');
    const before = body.parts.map(p => p.size.toArray());
    const result = checkDeskMotion(body, items);
    assert(result.contact.ok, body.id + ': real fingertips retain keyboard contact');
    assert(result.seatSupport.ok, body.id + ': actual thigh underside must touch the rendered seat');
    assert(result.phases.打字.legs.ok, body.id + ': seated legs/feet must clear furniture');
    assert(Object.values(result.phases).every(phase => phase.legs.ok), body.id + ': new room clears sit/type/stand legs');
    assert(!result.collision.issues.some(h => h.role === 'accessory'), 'accessory collisions have their own report');
    assert(result.ok === (result.contact.ok && result.collision.ok && result.selfCollision.ok && !result.accessoryCollision.blockingIssues.length && !result.floor.blockingIssues.length && result.seatSupport.ok), 'soft reports never mask hard collision, contact or support failure');
    assert(JSON.stringify(body.parts.map(p => p.size.toArray())) === JSON.stringify(before), 'solver never scales body or clothes');
    rows.push(result);
    const fine = checkDeskMotion(body, items, { fps: 120 });
    assert(fine.contact.ok && fine.seatSupport.ok && fine.phases.打字.legs.ok, '120 fps retains real contact and seated leg clearance');
    assert(fine.fps === 120 && fine.frames > result.frames && fine.ok === (fine.contact.ok && fine.collision.ok && fine.selfCollision.ok && !fine.accessoryCollision.blockingIssues.length && !fine.floor.blockingIssues.length && fine.seatSupport.ok), 'finer sampling retains every hard rejection and soft report');
    rows120.push(fine);
    const differentLegs = checkDeskMotion(body, roomFurniture(2, alternate).items);
    assert(differentLegs.contact.ok && differentLegs.seatSupport.ok && differentLegs.phases.打字.legs.ok, 'different desk supports still use actual body geometry and seated leg clearance');
    assert(Object.values(differentLegs.phases).every(phase => phase.legs.ok), body.id + ': feet avoid a different support layout too');
    rowsAlternate.push(differentLegs);
  }
  if (bodyChoice === null || Number(bodyChoice) === 2) {
    // A geometry fixture only: change thickness while keeping every joint at the same height.
    const thick = structuredClone(data[2]);
    const legId = thick.groups.find(g => g.name === 'LeftLeg').uuid;
    const find = nodes => { for (const n of nodes) if (typeof n !== 'string') { if (n.uuid === legId) return n; const child = find(n.children); if (child) return child; } };
    const node = find(thick.outliner), cube = thick.elements.find(e => node.children.includes(e.uuid) && e.visibility !== false && Object.values(e.faces || {}).some(f => f.texture != null));
    assert(!!cube, 'fixture changes an actual thigh block');
    cube.to[2] += 10;
    const changed = blockBody(thick, 'thickness-fixture');
    assert(changed.rig.hipY === bodies[2].rig.hipY && changed.rig.seatOffset > bodies[2].rig.seatOffset, 'support follows actual block thickness, not hip height');
    const body = bodies[2], at = items.find(p => p.kind === 'desk').at;
    bindPreviewDesk(body, at, items);
    const lib = { base: { kind: 'words', layer: 'base', len: 1, loop: true, keys: [{ t: 0 }] }, desk: DESK_TYPING };
    play(body.rig, 'base', lib, 0); play(body.rig, 'desk', lib, 0);
    update(body.rig, DESK_TYPING.len, lib);
    const sizes = body.parts.map(p => p.size.toArray());
    measureSoftParts(body.person, { metersPerUnit: m, seconds: DESK_TYPING.len });
    const first = body.rig.seatCloth.map(p => p.bone.quaternion.toArray());
    assert(JSON.stringify(sizes) === JSON.stringify(body.parts.map(p => p.size.toArray())), 'common constraints retain every real block size');
    update(body.rig, DESK_TYPING.len, lib);
    assert(JSON.stringify(first) === JSON.stringify(body.rig.seatCloth.map(p => p.bone.quaternion.toArray())) && first.length > 0, 'diagnostics never alter or retain a previous pose');
    delete body.person.softObstacles;
    body.reset();
    const shifted = items.map(p => ({ ...p, at: { ...p.at, x: 8 - p.at.z, z: p.at.x, rotation: p.at.rotation - Math.PI / 2 } }));
    const rotated = checkDeskMotion(body, shifted);
    assert(rotated.contact.ok && rotated.seatSupport.ok && rotated.phases.打字.legs.ok, 'seat support and real legs follow a translated/rotated arrangement');
    const blocked = createFurnitureGrids(); blocked.G1.box(0, 0, 3.5 / m, 2 / m, 2 / m, 5 / m, 1);
    const rejected = checkDeskMotion(body, [...items, { id: 'blocked', grids: blocked, geometry: { metersPerUnit: m }, at: {} }]);
    assert(!rejected.ok && rejected.collision.issues.some(h => h.furniture === 'blocked'), 'a real blocking shape must reject the full motion');
  }
  return { ok: true, checks, bodyChoice, widths, rows, rows120, rowsAlternate, motionAccepted: [...rows, ...rows120, ...rowsAlternate].every(r => r.ok), integrated: false };
}
