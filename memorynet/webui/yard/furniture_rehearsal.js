// Independent rehearsal. Draw the actual recipes; never read/write saved layouts or app data.
import * as THREE from 'three';
import { WORLD, createFurnitureGrids, furniturePreviewPalette } from './yard_world.js';
import { ROOMS, roomFrame, makeRooms } from './yard_rooms.js';
import { makeRoomPlacementGate } from './yard_placement.js';
import * as R from './yard_room_things.js';
import { appearancePalette, roomMaterialColors, makeRoomThing, drawRoomKind } from './room_appearance.js';
import { FURNITURE_SPEC as S, furnitureInteraction, roomFurnitureRotation, furniturePose } from './furniture_spec.js';
import { drawnCells, checkFurnitureGeometry } from './furniture_geometry.js';
import { isDecor, decorBlocksWalking } from './yard_room_decor.js';

import { bodyBox, penetration, inspectFrame } from './motion_check.js';
import { play, update, stop, keyboardFinger, fitDeskSeat } from './motion.js';
import { MOTIONS, DESK_TYPING } from './motions_lib.js';
import { softFurnitureBoxes, nearbyFurniture, measureSoftParts, isSoftPart, softToleranceMetres } from './soft_obstacles.js';
import { makeSoftVerdict, judgedForDepth, SOFT_VERDICT } from './soft_verdict.js';

export const BODY_FILES = ['Claude_v5f.bbmodel', 'GPT_priest_sf.bbmodel', 'Codex_v4p_kf.bbmodel', 'DeepSeek_v3p_rf.bbmodel'];
const m = WORLD.metersPerUnit, v = a => new THREE.Vector3(...a);
export function roomFurniture(index, style) {
  const room = { ...ROOMS[index], ...ROOMS[index].phase2 }, frame = roomFrame(WORLD, index), H = WORLD.house;
  const west = H.doors[index] > (H.rooms[index][0] + H.rooms[index][1]) / 2;
  const bed = { x: west ? 0.85 : frame.width - 0.85, z: 2, rot: 90, ...room.bed };
  const desk = room.desk, chair = { x: west ? frame.width - 0.8 : 0.8, z: 2.6, rot: 0, ...room.chair };
  const lamp = { x: bed.x + (west ? 0.98 : -0.98), z: bed.z - 0.7, rot: 0, ...room.lamp };
  const palette = { ...furniturePreviewPalette(), quilt: [room.quilt, 0], quilt2: [room.quilt2, 0],
    curtain: [room.curtain, 0], curtain2: [room.curtain2, 0], previewWall: [room.wall, 0], previewAccent: [room.accent, 0],
    ...appearancePalette(room, index + 1), ...(Array.isArray(style.colors) ? {} : style.colors) };
  const C = roomMaterialColors(Object.fromEntries(Object.keys(palette).map((name, i) => [name, i + 1])), room, index + 1), items = [];
  const thing = (kind, g, at = {}) => makeRoomThing(kind, g, C, at, { room, source: style, bedAccessSide: bed.bedAccessSide || '-z', style: { cover: 'quilt', cover2: 'quilt2' } });
  const add = (id, kind, at, draw, extra = {}) => {
    const grids = createFurnitureGrids(); draw(grids);
    items.push({ id, kind, grids, geometry: { metersPerUnit: m }, at, ...extra });
  };
  const pose = (p, reverse = false) => ({ x: p.x, z: p.z, rotation: reverse ? roomFurnitureRotation(p.rot ?? 0) : (p.rot ?? 0) * Math.PI / 180 });
  const drawStyle = (kind, grids) => drawRoomKind(kind, grids, C, {}, { source: style });
  add('bed', 'bed', pose(bed), g => thing('bed', g), { bedAccessSide: bed.bedAccessSide || '-z' });
  add('lamp', 'lamp', pose(lamp), g => thing('lamp', g));
  if (desk) {
    add('desk', 'desk', pose(desk, true), g => drawStyle('desk', g));
    add('computer', 'computer', pose(desk, true), g => drawStyle('computer', g));
    add('chair', 'chair', pose(chair, true), g => thing('chair', g, { rot: 180 }));
  } else add('chair', 'chair', pose(chair, true), g => thing('chair', g, { rot: 180 }));
  const walkable = [];
  for (const [i, piece] of (room.pieces || []).entries()) {
    const kind = piece.kind === 'nightstand' ? 'lamp' : piece.kind;
    // Decor that blocks walking is furniture here; a rug or a scroll is shown with the fixtures.
    if (isDecor(kind)) { (decorBlocksWalking(kind) ? add : (...a) => walkable.push(a))('extra-' + i, kind, pose(piece), g => thing(kind, g)); continue; }
    if (!['chair', 'bed', 'lamp', 'step'].includes(kind)) throw Error('预览尚不认识这件家具：' + piece.kind);
    add('extra-' + i, kind === 'step' ? undefined : kind, pose(piece, kind === 'chair'), g =>
      kind === 'chair' ? thing('chair', g, { rot: 180 }) : kind === 'bed' ? thing('bed', g) :
      kind === 'lamp' ? thing('lamp', g) : R.makeStoneStep(g, C, {}), { bedAccessSide: piece.bedAccessSide || '-z' });
  }
  const doorZ = Math.floor(H.z1 - 0.5) + 1 - H.wall - H.doorIn - 0.03 / m;
  const doors = [
    { id: 'front', center: [(H.doors[index] - H.rooms[index][0]) * m, (doorZ - H.z0 - H.wall) * m],
      inward: [0, -1], width: H.doorW * m, inset: (H.z1 - H.wall - doorZ) * m, swingDepth: 0 },
    { id: 'balcony', center: [(H.backDoors[index] - H.rooms[index][0]) * m, 0], inward: [0, 1], width: H.doorW * m, slideTravel: R.SLIDER.travel },
  ];
  const lights = items.filter(p => p.kind === 'lamp').length;
  const count = items.length;
  for (const args of walkable) add(...args);
  // Show actual fixture recipes too; movable furniture and its motion obstacles retain their own list.
  add('front-leaf-0', undefined, { x: doors[0].center[0], z: doors[0].center[1], rotation: 0 },
    g => makeRoomThing('door', g, C, {}, { room, source: style, context: { variant: 'pocket', sign: true } }));
  for (const side of [-1, 1]) add('balcony-leaf-' + side, undefined,
    { x: doors[1].center[0], z: 0, rotation: 0 }, g => makeRoomThing('door', g, C, {}, { room, source: style, context: { side, variant: 'slider' } }));
  const curtain = (id, x, z, width, bottom, top, rotation = 0) => add(id, undefined, { x, z, rotation }, g => {
    R.makeCurtainRod(g, C, {}, { width: width / m, top: top / m });
    for (const side of [-1, 1]) R.makeCurtainPanel(g, C, {}, { width: width / m, bottom: bottom / m, top: top / m, side });
  });
  for (const [j, span] of H.backGlass.slice(index * 2, index * 2 + 2).entries())
    curtain('north-curtain-' + j, ((span[0] + span[1]) / 2 - H.rooms[index][0]) * m, 0.06, (span[1] - span[0]) * m, 2 * m, H.doorH * m);
  curtain('balcony-curtain', doors[1].center[0], 0.11, H.doorW * m, 2 * m, H.doorH * m);
  const front = H.frontWins.find(x => x / m > H.rooms[index][0] && x / m < H.rooms[index][1]);
  if (front !== undefined) curtain('front-curtain', front - H.rooms[index][0] * m, frame.depth, 1, 1, 2, Math.PI);
  add('cutaway-west-wall', undefined, { x: 0, z: 0, rotation: 0 }, g => {
    g.G1.box(-0.08 / m, 0, 0, 0, 2.65 / m, frame.depth / m, (_, y) => y * m < 0.9 ? C.previewAccent : C.previewWall);
    // Recolour the structural cells using the same owner callback as the real room.
    for (const kind of ['wall', 'baseboard']) drawRoomKind(kind, g, C, { rot: 270 }, { source: style, grid: g.G1, context: { side: 'west', width: frame.depth }, mask: () => true });
  });
  const fixtures = items.splice(count);
  return { room, index, style, items, fixtures, palette, doors, bounds: [0, 0, frame.width, frame.depth], lights,
    geometry: items.filter(p => p.kind).map(p => ({ id: p.id, ...checkFurnitureGeometry(p.kind, p.grids, { ...p.geometry, bedAccessSide: p.bedAccessSide }) })) };
}
// Placement must rasterize at the real world position, not rotate/translate an origin-rasterized
// display model. Reuse production recipes AND reservations; a pending style stays preview-only.
function previewPlacementGate(preview) {
  const grids = createFurnitureGrids(), items = [], lights = [], scene = new THREE.Scene();
  const C = Object.fromEntries(Object.keys(preview.palette).map((name, i) => [name, i + 1]));
  for (let n = 1; n <= ROOMS.length; n++)
    for (const suffix of ['quilt', 'quilt2', 'curtain', 'curtain2']) C[`room${n}${suffix}`] = C[suffix];
  const split = {
    begin() { for (const [key, g] of Object.entries(grids)) g.target = createFurnitureGrids()[key]; },
    end(id, label, rect, base, extra) {
      const object = new THREE.Group(); object.position.set((rect[0] + rect[2]) / 2, base, (rect[1] + rect[3]) / 2); scene.add(object);
      const p = { id, label, rect, bounds: rect, base, object, grids: Object.values(grids).map(g => g.target), ...extra };
      p.lights = lights.filter(l => !l.prop); p.lights.forEach(l => l.prop = id);
      for (const g of Object.values(grids)) g.target = null;
      items.push(p); return p;
    },
  };
  makeRooms(grids, C, WORLD, lights, split, { phase2: true, onlyRoom: preview.index + 1,
    styles: { [preview.room.style || preview.room.owner]: preview.style } });
  return makeRoomPlacementGate(items, WORLD);
}
export function checkPreviewRoom(preview, bodyWidth = S.bodyWidth) {
  const gate = preview.placementGate ||= previewPlacementGate(preview);
  const result = gate.check({ bodyWidth });
  const placement = result.rooms.find(r => r.room === `room-${preview.index + 1}`) ||
    { ok: false, issues: [{ reason: result.reason, item: result.item }], path: [] };
  return { ...placement, ok: placement.ok && preview.lights <= 4 && preview.geometry.every(g => g.ok),
    lights: { ok: preview.lights <= 4, count: preview.lights, limit: 4 }, geometry: preview.geometry };
}
export function walkingWidth(body) {
  body.reset(); body.person.wrap.updateMatrixWorld(true);
  const boxes = body.parts.filter(p => p.role !== 'accessory').map(bodyBox);
  return (Math.max(...boxes.map(b => b.max.x)) - Math.min(...boxes.map(b => b.min.x))) * m;
}

// Merge only face-adjacent occupied boxes. Their exact union stays unchanged, including holes.
export function mergeFurnitureCells(cells) {
  let boxes = cells.map(b => b.slice());
  for (const axis of [0, 2, 1]) {
    const groups = new Map();
    for (const b of boxes) {
      const key = b.filter((_, i) => i !== axis && i !== axis + 3).map(n => n.toFixed(9)).join(',');
      if (!groups.has(key)) groups.set(key, []); groups.get(key).push(b);
    }
    boxes = [];
    for (const row of groups.values()) {
      row.sort((a, b) => a[axis] - b[axis]); let last;
      for (const b of row) {
        if (last && Math.abs(last[axis + 3] - b[axis]) < 1e-9) last[axis + 3] = b[axis + 3];
        else { last = b.slice(); boxes.push(last); }
      }
    }
  }
  return boxes;
}
export function furnitureBoxes(items, metersPerUnit = m) {
  return items.flatMap(item => {
    const pose = furniturePose(item.at), c = Math.cos(pose.rotation), s = Math.sin(pose.rotation);
    return mergeFurnitureCells(drawnCells(item.grids, item.geometry).cells).map(b => {
      const center = pose.point([0, 1, 2].map(i => (b[i] + b[i + 3]) / 2)).map(n => n / metersPerUnit);
      const q = { name: item.id, c: v(center), axes: [v([c, 0, -s]), v([0, 1, 0]), v([s, 0, c])],
        half: [0, 1, 2].map(i => (b[i + 3] - b[i]) / (2 * metersPerUnit)), min: new THREE.Vector3(), max: new THREE.Vector3() };
      for (const axis of ['x', 'y', 'z']) {
        const extent = q.axes.reduce((sum, a, i) => sum + Math.abs(a[axis]) * q.half[i], 0);
        q.min[axis] = q.c[axis] - extent; q.max[axis] = q.c[axis] + extent;
      }
      return q;
    });
  });
}
export function bindPreviewDesk(body, at, items = []) {
  body.reset();
  const interaction = furnitureInteraction('desk', at, { id: 'preview-desk', metersPerUnit: m });
  const seat = new THREE.Object3D(); seat.position.copy(v(interaction.stand));
  seat.userData.sit = v(interaction.sit).sub(seat.position);
  body.person.chair = seat;
  body.person.deskHands = Object.fromEntries(Object.entries(interaction.hands).map(([k, a]) => [k, v(a)]));
  body.person.wrap.position.copy(seat.position); body.person.wrap.rotation.y = interaction.yaw;
  body.person.wrap.updateMatrixWorld(true);
  const chair = items.find(p => p.id === 'chair');
  if (chair) {
    const bounds = new THREE.Box3();
    const chairBoxes = furnitureBoxes([chair]);
    for (const box of chairBoxes) for (const x of [box.min.x, box.max.x]) for (const y of [box.min.y, box.max.y]) for (const z of [box.min.z, box.max.z])
      bounds.expandByPoint(body.person.wrap.worldToLocal(new THREE.Vector3(x, y, z)));
    const shape = new THREE.Box3();
    for (const part of body.parts.filter(p => p.role !== 'accessory' && p.role !== 'skirt')) { const box = bodyBox(part);
      for (const x of [-1, 1]) for (const y of [-1, 1]) for (const z of [-1, 1]) {
        const p = box.c.clone(); [x, y, z].forEach((sign, i) => p.addScaledVector(box.axes[i], sign * box.half[i]));
        shape.expandByPoint(body.person.wrap.worldToLocal(p));
      } }
    const seatTop = chairBoxes.filter(b => Math.abs(b.max.y - interaction.sit[1]) * m < 0.04 && b.half[0] * 2 * m > 0.2 && b.half[2] * 2 * m > 0.2)
      .reduce((top, b) => Math.max(top, b.max.y), -Infinity);
    if (!Number.isFinite(seatTop)) throw Error('实际椅子没有可测量的座面');
    seat.userData.motionBounds = { min: bounds.min, max: bounds.max, seatTop,
      seatBoxes: chairBoxes.filter(b => Math.abs(b.max.y - seatTop) < 1e-8), bodyHalfWidth: Math.max(Math.abs(shape.min.x), Math.abs(shape.max.x)) };
    fitDeskSeat(body.rig, furnitureBoxes(items), 0.001 / m);
  }
  return interaction;
}
export function checkDeskMotion(body, items, { fps = 60 } = {}) {
  if (![60, 120].includes(fps)) throw Error('打字检查只接受 60 或 120 帧');
  const desk = items.find(p => p.kind === 'desk'), computer = items.find(p => p.kind === 'computer');
  if (!desk || !computer) throw Error('请先画出桌子和电脑再试演');
  const original = { chair: body.person.chair, hands: body.person.deskHands };
  const obstacles = furnitureBoxes(items), hits = new Map(), accessories = new Map(), self = new Map(), contacts = [];
  const actualBoxes = new Map(items.map(p => [p.id, obstacles.filter(b => b.name === p.id)]));
  const floorHits = new Map(), clothHits = new Map(), clothSelf = new Map(); let support;
  const softBoxes = softFurnitureBoxes(items, m), instability = [], timings = [];
  const smoothness = { maxStepMetres: 0, maxTurnDegrees: 0, pushStepMetres: 0, pushTurnDegrees: 0 };
  const verdict = makeSoftVerdict(), softParts = body.parts.filter(isSoftPart);
  // Cuboid names repeat within one bone ("hair/hair"); the index keeps each cuboid its own track.
  const softPoints = () => softParts.map((part, i) => [part.name + '#' + i, bodyBox(part).c.toArray().map(n => n * m)]);
  delete body.person.softObstacles;
  const drawnKeyboard = drawnCells(computer.grids, computer.geometry).cells.filter(b => Math.abs(b[4] - S.computer.keyboard.center[1]) <= S.geometryTolerance);
  const lib = { ...MOTIONS, 桌前打字: DESK_TYPING, 安静站立: { kind: 'words', layer: 'base', len: 1, loop: true, keys: [{ t: 0 }] } };
  const end = DESK_TYPING.len + 1.2, duration = end + DESK_TYPING.len / 1.5 + 0.35;
  try {
    bindPreviewDesk(body, desk.at, items);
    const standingRootY = body.rig.b.AllBody.getWorldPosition(new THREE.Vector3()).y;
    let maximumRootRise = 0;
    support = body.person.chair.userData.motionBounds?.fit;
    play(body.rig, '安静站立', lib, 0); play(body.rig, '桌前打字', lib, 0);
    let stopped = false;
    for (let frame = 0; frame <= Math.ceil(duration * fps); frame++) {
      const seconds = Math.min(duration, frame / fps), phase = seconds < DESK_TYPING.len ? '坐下' : seconds < end ? '打字' : '起身';
      if (!stopped && seconds >= end) { stop(body.rig, end); stopped = true; }
      body.person.words = update(body.rig, seconds, lib) || {}; body.person.wrap.updateMatrixWorld(true);
      if (body.softSim) {
        body.person.furnitureBoxes = nearbyFurniture(body.person, softBoxes, m);
        body.softSim.step(body.person, frame ? 1 / fps : 0, seconds, frame === 0);
      }
      const soft = body.softSim ? body.person.softReport : measureSoftParts(body.person, { metersPerUnit: m, seconds });
      for (const key of Object.keys(smoothness)) smoothness[key] = Math.max(smoothness[key], soft[key]);
      timings.push(soft.ms);
      if (frame > 0 && (soft.maxTurnDegrees > 20 || soft.maxStepMetres > 0.05))
        instability.push({ phase, frame, seconds, turnDegrees: soft.maxTurnDegrees, stepMetres: soft.maxStepMetres });
      maximumRootRise = Math.max(maximumRootRise, (body.rig.b.AllBody.getWorldPosition(new THREE.Vector3()).y - standingRootY) * m);
      const deep = [];
      for (const part of body.parts) {
        const a = bodyBox(part), soft = isSoftPart(part), judged = soft && judgedForDepth(part);
        if (a.min.y * m < -0.001) {
          const key = phase + '|' + part.name, depth = -a.min.y * m, old = floorHits.get(key);
          if (!old || depth > old.depth) floorHits.set(key, { phase, frame, seconds, part: part.name, role: part.role, depth, toleranceMetres: softToleranceMetres(part) });
          if (judged && depth > softToleranceMetres(part)) deep.push({ part: part.name, furniture: '地面', depth, toleranceMetres: softToleranceMetres(part) });
        }
        for (const b of soft ? softBoxes : obstacles) {
          const depth = penetration(a, b) * m;
          if (depth <= 0.001) continue;
          if (judged && depth > softToleranceMetres(part)) deep.push({ part: part.name, furniture: b.name, depth, toleranceMetres: softToleranceMetres(part) });
          const collection = part.role === 'skirt' ? clothHits : part.role === 'accessory' ? accessories : hits;
          const key = [phase, part.name, b.name].join('|'), old = collection.get(key);
          const actualDepth = part.role === 'accessory' ? Math.max(0, ...(actualBoxes.get(b.name) || []).map(box => penetration(a, box) * m)) : undefined;
          if (!old || depth > old.depth) collection.set(key, { phase, frame, seconds, part: part.name, role: part.role, furniture: b.name, depth, toleranceMetres: softToleranceMetres(part),
            actualDepth: actualDepth === undefined ? undefined : Math.max(actualDepth, old?.actualDepth || 0) });
          else if (actualDepth !== undefined) old.actualDepth = Math.max(old.actualDepth, actualDepth);
        }
      }
      verdict.frame(phase, frame, frame ? 1 / fps : 0, softPoints(), deep);
      for (const hit of inspectFrame(body, Math.min(1, 0.02 / m))) {
        const cloth = hit.a === 'skirt' || hit.b === 'skirt';
        if (!cloth && hit.depth <= 1) continue;
        const collection = cloth ? clothSelf : self;
        const key = [phase, hit.part, hit.against].join('|'), old = collection.get(key);
        if (!old || hit.depth > old.depth) collection.set(key, { ...hit, phase, frame, seconds });
      }
      if (phase === '打字') for (const side of ['left', 'right']) {
        const finger = keyboardFinger(body.rig, side), target = body.person.deskHands[side];
        const p = furniturePose(computer.at), dx = finger.x * m - p.x, dz = finger.z * m - p.z;
        const x = dx * Math.cos(p.rotation) - dz * Math.sin(p.rotation), z = dx * Math.sin(p.rotation) + dz * Math.cos(p.rotation);
        const cellContact = drawnKeyboard.some(b => x >= b[0] && x <= b[3] && z >= b[2] && z <= b[5] && Math.abs(finger.y * m - b[4] - p.y) <= 0.01);
        const error = finger.distanceTo(target) * m;
        contacts.push({ frame, side, error, ok: error <= 0.01 && cellContact });
      }
    }
    // Hold still after standing up: whatever still shakes at the end of the hold fails (user, 11-17).
    const hold = Math.round(SOFT_VERDICT.settleSeconds * fps), judgedFrom = hold - Math.round(SOFT_VERDICT.jitterWindowSeconds * fps);
    for (let k = 1; k <= hold; k++) {
      const seconds = duration + k / fps;
      body.person.words = update(body.rig, seconds, lib) || {}; body.person.wrap.updateMatrixWorld(true);
      if (body.softSim) {
        body.person.furnitureBoxes = nearbyFurniture(body.person, softBoxes, m);
        body.softSim.step(body.person, 1 / fps, seconds, false);
      }
      verdict.settle(k, 1 / fps, softPoints(), k > judgedFrom);
    }
    const contact = { ok: contacts.length > 0 && contacts.every(c => c.ok), checks: contacts.length,
      worstError: Math.max(...contacts.map(c => c.error)), failures: contacts.filter(c => !c.ok) };
    const missingRoles = ['hand', 'arm', 'body', 'face', 'leg', 'foot'].filter(role => !body.parts.some(p => p.role === role));
    const collision = { ok: !hits.size && !body.unknown.length && !missingRoles.length, toleranceMetres: 0.001,
      issues: [...hits.values()], unknown: body.unknown, missingRoles };
    const selfCollision = { ok: !self.size, issues: [...self.values()] };
    // Preserve strict geometry while applying the user's numerical review line.
    // A CPU envelope cannot establish whether a GPU-deformed surface is visible.
    const overLimit = h => (h.actualDepth ?? h.depth) > h.toleranceMetres + 1e-9;
    const accessoryIssues = [...accessories.values()].filter(overLimit), clothIssues = [...clothHits.values()].filter(overLimit);
    const partByName = new Map(body.parts.map(p => [p.name, p]));
    const clothSelfGeometry = [...clothSelf.values()].map(h => ({ ...h, depth: h.depth * m, excess: h.excess * m,
      toleranceMetres: Math.max(softToleranceMetres(partByName.get(h.part)), softToleranceMetres(partByName.get(h.against))) }));
    const clothSelfIssues = clothSelfGeometry.filter(overLimit);
    const accessoryCollision = { ok: !accessoryIssues.length, issues: accessoryIssues, rawIssues: [...accessories.values()],
      blockingIssues: accessoryIssues.filter(h => !isSoftPart(partByName.get(h.part))) };
    const clothCollision = { ok: !clothIssues.length && !clothSelfIssues.length, blocking: false,
      issues: clothIssues, selfIssues: clothSelfIssues, rawIssues: [...clothHits.values()], rawSelfIssues: clothSelfGeometry, gpuVerified: false };
    const floorIssues = [...floorHits.values()].filter(overLimit);
    const floor = { ok: !floorIssues.length, issues: floorIssues, rawIssues: [...floorHits.values()], toleranceMetres: 0.001,
      blockingIssues: floorIssues.filter(h => !isSoftPart(partByName.get(h.part))) };
    const visualReview = { ok: null, softMetres: 0.02, tailAndHairTipMetres: 0.03, rule: '以实际画面是否看得见为准；数值通过仍待画面确认' };
    const seatSupport = { ok: !!support?.supported && Math.abs(support.supportGap * m) <= 0.001, gap: support?.supportGap * m };
    const phases = Object.fromEntries(['坐下', '打字', '起身'].map(phase => [phase,
      Object.fromEntries([['legs', ['leg', 'foot']], ['upper', ['body', 'arm', 'hand', 'face']], ['clothes', ['skirt']]].map(([name, roles]) => {
        const issues = [...collision.issues, ...clothCollision.issues].filter(h => h.phase === phase && roles.includes(h.role));
        return [name, { ok: !issues.length, issues }];
      }))]));
    return { ok: contact.ok && collision.ok && selfCollision.ok && !accessoryCollision.blockingIssues.length && !floor.blockingIssues.length && seatSupport.ok,
      body: body.id, fps, frames: Math.ceil(duration * fps) + 1, maximumRootRise,
      contact, collision, selfCollision, accessoryCollision, clothCollision, floor, seatSupport, visualReview, phases, instability, smoothness,
      softVerdict: verdict.result(),
      softTiming: { averageMs: timings.reduce((a, b) => a + b, 0) / timings.length, maximumMs: Math.max(...timings) }, seatOffset: body.rig.seatOffset * m,
      geometry: '硬部位对实际家具和地面保留1毫米线；软部位只报告，2厘米及尾巴和发梢3厘米线继续记录；GPU变形及可见性待真窗口',
      sampling: '逐帧含坐下、打字和起身；不保证帧间连续碰撞' };
  } finally {
    delete body.person.softObstacles;
    body.reset(); body.person.chair = original.chair; body.person.deskHands = original.hands;
  }
}
