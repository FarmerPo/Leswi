import * as THREE from 'three';
import { blockBody, visibleMotionParts } from './motion_check_body.js';
import { BODY_FILES, furnitureBoxes } from './furniture_rehearsal.js';
import { bodyBox, penetration, inspectFrame } from './motion_check.js';
import { play, update, stop } from './motion.js';
import { MOTIONS } from './motions_lib.js';
import { furnitureInteraction, furnitureKind } from './furniture_spec.js';
import { makeDecor, decorBlocksWalking, isDecor } from './yard_room_decor.js';
import { makeRoomThing } from './room_appearance.js';
import { WORLD, createFurnitureGrids, furniturePreviewPalette } from './yard_world.js';
import { FURNITURE_STYLES } from './furniture_styles.js';
import ROOMS from './rooms/index.js';
import { makeYardProps } from './yard_props.js';
import { seatAction } from './seat_motion_check.js';

const m = WORLD.metersPerUnit, v = a => new THREE.Vector3(...a);
export function bindCushion(body, at = {}) {
  body.reset();
  const I = furnitureInteraction('cushion', at, { id: 'cushion', metersPerUnit: m });
  const seat = new THREE.Object3D(); seat.position.copy(v(I.stand));
  seat.userData.sit = v(I.sit).sub(seat.position); seat.userData.motion = I.motion; seat.userData.kind = 'cushion'; seat.userData.surfaceHeight = I.seatHeight;
  body.person.rig = body.rig;
  body.person.wrap.position.copy(seat.position); body.person.wrap.rotation.y = I.yaw; body.person.chair = seat;
  return seat;
}
export function rehearseCushion(body, obstacles = [], { fps = 60, at = {} } = {}) {
  bindCushion(body, at);
  const lib = { ...MOTIONS, base: { kind: 'words', layer: 'base', len: 1, loop: true, keys: [{ t: 0 }] } };
  play(body.rig, 'base', lib, 0); play(body.rig, '坐垫正坐', lib, 0);
  const boxes = furnitureBoxes(obstacles), issues = new Map(), bounds = new THREE.Box3();
  const down = 2.4, hold = 0.6, up = down / 1.5, end = down + hold + up;
  const contact = {}, times = new Set([0, down, down + hold, end, end + 0.4]);
  for (let i = 0; i <= Math.ceil((end + 0.4) * fps); i++) times.add(i / fps);
  let stopped = false, floor = Infinity, frames = 0;
  for (const t of [...times].sort((a, b) => a - b)) {
    if (t >= down + hold && !stopped) { stop(body.rig, down + hold); stopped = true; }
    update(body.rig, t, lib); body.person.wrap.updateMatrixWorld(true); frames++;
    const phase = t < down ? '坐下' : t < down + hold ? '坐稳' : '起身';
    for (const hit of inspectFrame(body)) issues.set('self/' + hit.part + '/' + hit.against, { phase, t, ...hit });
    for (const part of body.parts) {
      const box = bodyBox(part); bounds.expandByPoint(box.min); bounds.expandByPoint(box.max);
      floor = Math.min(floor, box.min.y);
      if (box.min.y < -0.001 / m) issues.set('floor/' + part.name, { phase, t, part: part.name, depth: -box.min.y * m });
      for (const obstacle of boxes) if (penetration(box, obstacle) > 0.02 / m)
        issues.set('furniture/' + part.name + '/' + obstacle.name, { phase, t, part: part.name, furniture: obstacle.name, role: part.role });
    }
    if (t === down) {
      contact.hipHeight = (body.person.byName.LeftLeg.getWorldPosition(new THREE.Vector3()).y + body.person.byName.RightLeg.getWorldPosition(new THREE.Vector3()).y) * m / 2;
      contact.foldAngle = body.rig.seizaThighAngle;
      const hipZ = body.person.byName.LeftLeg.getWorldPosition(new THREE.Vector3()).z;
      const knees = body.parts.filter(p => p.role === 'leg').map(bodyBox).filter(b => b.max.z < hipZ - 0.12 / m);
      contact.kneeGap = Math.min(...knees.map(b => b.min.y)) * m - 0.12;
      const hips = body.parts.filter(p => /pygal/i.test(p.name)), feet = body.parts.filter(p => p.role === 'foot');
      const overlapAt = down => Math.max(0, ...hips.flatMap(p => feet.map(q => {
        const a = bodyBox(p), shift = new THREE.Vector3(0, -down / m, 0);
        return penetration({ ...a, c: a.c.clone().add(shift), min: a.min.clone().add(shift), max: a.max.clone().add(shift) }, bodyBox(q)) * m;
      })));
      contact.heelPenetration = overlapAt(0);
      let lo = 0, hi = 0.02;
      for (let i = 0; i < 18; i++) { const down = (lo + hi) / 2; if (overlapAt(down) > 1e-7) hi = down; else lo = down; }
      contact.heelGap = hi;
    }
  }
  return { body: body.id, ok: !issues.size, fps, frames, floor: floor * m, contact,
    sweep: [...bounds.min.toArray(), ...bounds.max.toArray()].map(n => n * m), issues: [...issues.values()] };
}
export async function runFurnitureRehearsalTests() {
  let checks = 0; const check = (ok, why) => { checks++; if (!ok) throw Error(why); };
  const rows = [], C = Object.fromEntries(Object.keys(furniturePreviewPalette()).map((key, i) => [key, i + 1]));
  for (const [i, file] of BODY_FILES.entries()) {
    const body = blockBody(await (await fetch('./codex_sf/' + file)).json(), file);
    check(visibleMotionParts(body.person).length === body.parts.length, 'production and checker retain all visible blocks');
    const source = FURNITURE_STYLES[ROOMS[i].owner], grids = createFurnitureGrids();
    for (const key of Object.keys(ROOMS[i].materials || {})) C[key] ||= Object.keys(C).length + 1;
    makeRoomThing('lowtable', grids, C, {}, { source });
    const table = { id: '小几', grids, geometry: { metersPerUnit: m }, at: { x: 0, z: -0.80 } };
    const before = body.parts.map(p => p.size.toArray());
    const result = rehearseCushion(body, [table]); rows.push(result);
    check(result.ok, file + ': ' + JSON.stringify(result));
    check(Math.abs(result.contact.heelGap) < 0.001, 'hips rest on the actual boot heels');
    check(result.contact.heelPenetration < 0.001, 'actual heel/hip surfaces touch without burying the feet');
    check(Math.abs(result.contact.kneeGap) < 0.001, 'knees rest on the cushion rather than hovering on raised feet');
    check(result.floor >= -0.001, 'every visible block, including skirt and tail, clears the floor');
    check(JSON.stringify(before) === JSON.stringify(body.parts.map(p => p.size.toArray())), 'no scaling or skipped clothing');
    const fine = rehearseCushion(body, [table], { fps: 120 }); rows.push(fine);
    check(fine.ok && fine.frames > result.frames, file + ': 120 fps: ' + JSON.stringify(fine.issues));
    for (const gap of [0.30, 0.50]) {
      const nearTable = { ...table, at: { x: 0, z: -(0.27 + gap + 0.20) } };
      const trial = rehearseCushion(body, [nearTable]);
      check(trial.ok, file + ': table gap ' + gap + ': ' + JSON.stringify(trial.issues));
    }
    const blocker = createFurnitureGrids(); blocker.G1.box(-10, 0, -10, 10, 50, 10, 1);
    const rejected = rehearseCushion(body, [{ id: '挡住的小几', grids: blocker, geometry: { metersPerUnit: m }, at: {} }]);
    check(!rejected.ok && rejected.issues.some(i => i.furniture === '挡住的小几'), 'a real obstacle rejects the motion');
  }
  const point = makeDecor('cushion', { rot: 90 }).extra.seat.points[0];
  check(point.motion === '坐垫正坐' && Math.abs(point.yaw - Math.PI / 2) < 1e-9, 'framework owns posture and rotates the seat');
  check(point.stand[2] > 0 && Math.abs(point.stand[0]) < 1e-9, 'side exit follows the rotated cushion');
  check(furnitureKind('cushion').flat && !decorBlocksWalking('cushion'), 'an unused cushion is flat and walkable like a rug');
  check(furnitureKind('cushion').empty.length === 0, 'placement reserves no seated body or exit space');
  check(point.stands.length === 3, 'left, right and rear exits remain separate candidates');
  check(JSON.stringify(furnitureKind('cushion').collision) === JSON.stringify(furnitureKind('cushion').footprint),
    'the cushion keeps only its own physical footprint');
  check(decorBlocksWalking('lowtable'), 'a low table remains a normal walking obstacle');
  check(makeDecor('cushion', {}).extra.noCollision && makeDecor('rug', {}).extra.noCollision &&
    !makeDecor('lowtable', {}).extra.noCollision, 'decor recipes carry flat collision flags even outside room-piece assembly');
  for (const kind of ['shelf', 'lowtable', 'plant']) check(!makeDecor(kind, {}).extra.seat, kind + ' remains visual only');
  const body = blockBody(await (await fetch('./codex_sf/' + BODY_FILES[2])).json(), 'framework-body');
  body.person.rig = body.rig;
  const scene = new THREE.Scene(), items = [];
  const fixture = (id, size, at, shape, extra = {}) => {
    const object = new THREE.Group(), mesh = new THREE.Mesh(new THREE.BoxGeometry(...size.map(n => n / m)));
    mesh.position.y = size[1] / (2 * m); object.add(mesh); object.position.copy(v(at.map(n => n / m))); scene.add(object);
    const p = { id, label: id, object, base: at[1] / m, rect: [(at[0] - size[0] / 2) / m, (at[2] - size[2] / 2) / m,
      (at[0] + size[0] / 2) / m, (at[2] + size[2] / 2) / m], shape: { kind: shape },
      noCollision: isDecor(shape) && !decorBlocksWalking(shape), ...extra };
    items.push(p); return p;
  };
  const cushion = fixture('坐垫', [0.54, 0.12, 0.54], [0, 0, 0], 'cushion', makeDecor('cushion', {}).extra);
  const rug = fixture('地毯', [1.6, 0.02, 1.2], [0, 0, 0], 'rug');
  const table = fixture('前方小几', [0.8, 0.42, 0.4], [0, 0, -0.8], 'lowtable');
  const left = fixture('左侧挡物', [0.4, 0.35, 0.2], [9.4, 1.25, 0]);
  const right = fixture('右侧挡物', [0.4, 0.35, 0.2], [10.6, 1.25, 0]);
  const rear = fixture('后侧挡物', [0.3, 0.35, 0.4], [10, 1.25, 0.6]);
  const walking = [];
  const props = makeYardProps({ scene, items, W: WORLD, FURN: walking, blocks: [], floorAt: () => ({ on: 'grass', y: 0 }), layout: { items: [] } });
  await props.ready;
  check(!cushion.foot && !rug.foot && walking.length === items.length - 2 && !props.blocked(0, 0, 0.5 / m),
    'stacked cushion and rug register no walking collision');
  check(props.blocked(0, -0.8 / m), 'the low table still blocks walking');
  check(props.begin(cushion.id) && props.preview(0, 0, 0), 'a cushion can be placed on a rug without reserved motion space');
  props.cancel();
  check(props.begin(rug.id) && props.preview(0, 0, 0), 'a rug can also be placed underneath a cushion');
  props.cancel();
  const seat = props.seats[0], before = body.person.wrap.position.clone();
  check(props.checkSeat(body.person, seat).ok && seat.position.x < 0, 'one current body gets a free left exit');
  check(body.person.wrap.position.equals(before) && !body.rig.layers.act, 'a trial restores live body and animation');
  left.object.position.x -= 10 / m;
  check(props.checkSeat(body.person, seat).ok && seat.position.x > 0, 'a blocked left exit selects the right exit');
  right.object.position.x -= 10 / m;
  check(props.checkSeat(body.person, seat).ok && seat.position.z > 0, 'two blocked sides select the rear exit');
  rear.object.position.x -= 10 / m;
  const refused = props.checkSeat(body.person, seat);
  check(!refused.ok && refused.reason.includes('左、右、后') && refused.reason.includes('没有安全'),
    'three blocked exits refuse seating and explain why');
  for (const p of [left, right, rear]) p.object.position.x += 10 / m;
  table.object.position.set(0.8 / m, 0, 0);
  check(props.checkSeat(body.person, seat).ok && Math.abs(seat.rotation.y + Math.PI / 2) < 1e-9, 'the sitter faces a table to the east');
  body.person.seatMotions = { cushion: '我自己的坐法' };
  check(seatAction(body.person, seat) === '我自己的坐法', 'body authors may replace the motion without changing seat ownership');
  return { ok: true, checks, rows };
}

export async function runLiveCushionInputTests() {
  const body = window.__avatar, input = window.__yardInput, scene = body.wrap.parent;
  const frame = n => window.__bench(n, undefined, undefined, false);
  const key = code => dispatchEvent(new KeyboardEvent('keydown', { code, bubbles: true, cancelable: true }));
  const until = (condition, limit = 450) => { for (let i = 0; i < limit && !condition(); i++) frame(1); return condition(); };
  let checks = 0; const check = (ok, name) => { checks++; if (!ok) throw Error(name + ': ' + document.querySelector('#yard-input [data-status]')?.textContent); };
  window.__people.forEach((p, i) => { p.manual = { pos: new THREE.Vector3(210 + i * 25, 0, 180), yaw: 0, walking: false }; });
  const items = [];
  const fixture = (id, size, position, kind, extra = {}) => {
    const object = new THREE.Group(), mesh = new THREE.Mesh(new THREE.BoxGeometry(...size.map(n => n / m)), new THREE.MeshBasicMaterial({ color: 0x527963 }));
    mesh.position.y = size[1] / (2 * m); object.add(mesh); object.position.copy(v(position.map(n => n / m))); scene.add(object);
    const p = { id, label: id, object, base: position[1] / m, rect: [(position[0] - size[0] / 2) / m, (position[2] - size[2] / 2) / m,
      (position[0] + size[0] / 2) / m, (position[2] + size[2] / 2) / m], shape: { kind },
      noCollision: isDecor(kind) && !decorBlocksWalking(kind), ...extra }; items.push(p); return p;
  };
  fixture('坐垫', [0.54, 0.12, 0.54], [0, 0, 0], 'cushion', makeDecor('cushion', {}).extra);
  fixture('小几', [0.8, 0.42, 0.4], [0, 0, -0.8], 'lowtable');
  const obstruction = fixture('挡住原出口的物件', [0.4, 0.35, 0.2], [10, 1.25, 0]);
  const props = makeYardProps({ scene, items, W: WORLD, FURN: [], blocks: [], floorAt: () => ({ on: 'grass', y: 0 }), layout: { items: [] } });
  await props.ready; window.__world.props = props; window.__testSeats.push(...props.seats);
  const direct = props.checkSeat(body, props.seats[0]); check(direct.ok, 'live framework trial: ' + direct.reason);
  // E sits only within the 1 m last step; the seat stands at the left exit, 0.52 m off the cushion.
  body.manual.pos.set(0, 0, 0.7 / m); frame(1);
  document.querySelector('#yard-input [data-mode]').click(); frame(2);
  input.lookAt(new THREE.Vector3(0, 0.12 / m, 0)); frame(1); key('KeyE');
  const startStatus = document.querySelector('#yard-input [data-status]')?.textContent;
  check(until(() => input.seated && body.rig.layers.act?.name === '坐垫正坐'), 'E reaches the registered cushion motion ' +
    JSON.stringify({ startStatus, active: input.active, layer: input.layer, nav: body.nav?.phase, act: body.rig.layers.act?.name, manual: body.manual.pos.toArray(), seat: props.seats[0].getWorldPosition(new THREE.Vector3()).toArray() }));
  frame(160); check(body.rig.seizaActive, 'the production scene retains the checked pose');
  const parts = visibleMotionParts(body);
  const below = parts.map(p => ({ part: p.name, y: bodyBox(p).min.y * m })).filter(p => p.y < -0.001);
  check(!below.length, 'live cloth and tail remain above the stage floor: ' + JSON.stringify(below));
  let renderedFloor = Infinity; const vertex = new THREE.Vector3();
  for (let i = 0; i < body.mesh.geometry.attributes.position.count; i++) {
    body.mesh.getVertexPosition(i, vertex).applyMatrix4(body.mesh.matrixWorld); renderedFloor = Math.min(renderedFloor, vertex.y * m);
  }
  check(renderedFloor >= -0.001, 'actual skinned vertices, including cloth seams, stay above the floor: ' + renderedFloor);
  check(body.mesh.material.userData.capU.uCapR.value.every(n => n === 0), 'GPU cloth correction does not overwrite the checked pose');
  obstruction.object.position.x = -0.60 / m;
  key('KeyE'); check(body.rig.layers.act?.ending, 'E starts getting up');
  check(until(() => input.layer !== 'seat' && !body.nav), 'rise completes and releases the seat');
  check(body.manual.pos.x * m > 0.3, 'getting up rechecks exits and switches from blocked left to free right');
  check(props.seats[0].userData.by == null && !body.chair, 'seat occupancy is released');
  for (const [i, p] of window.__people.entries()) {
    const at = new THREE.Vector3((6 + i * 3) / m, 0, 0), stand = at.clone().add(new THREE.Vector3(-0.6 / m, 0, 0));
    const seat = new THREE.Object3D(); seat.position.copy(stand); seat.userData.boxes = [];
    seat.userData.sit = at.clone().add(new THREE.Vector3(0, 0.12 / m, 0)).sub(stand); scene.add(seat);
    p.chair = seat; p.manual = { pos: stand.clone(), yaw: 0, walking: false };
    p.nav = { phase: 'sit', act: '坐垫正坐', pos: stand.clone(), stand: stand.clone(), yaw: 0, face: 0, a2: 0, t0: 97.6 };
    p.rig.layers.act = { m: MOTIONS.坐垫正坐, name: '坐垫正坐', t0: 97.6, start: 97.3, w0: 1, ending: false };
    window.__pose(p, 100); p.wrap.updateMatrixWorld(true); p.mesh.skeleton.update();
    let low = Infinity;
    for (let j = 0; j < p.mesh.geometry.attributes.position.count; j++) {
      p.mesh.getVertexPosition(j, vertex).applyMatrix4(p.mesh.matrixWorld); low = Math.min(low, vertex.y * m);
    }
    check(low >= -0.001, 'all four native skinned bodies clear the floor, body ' + i + ': ' + low);
  }
  return { ok: true, checks };
}
