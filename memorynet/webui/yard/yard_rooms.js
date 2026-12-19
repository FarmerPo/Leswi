// Place the room recipes once; fixture state owns their transforms thereafter.
import * as THREE from './three/three.module.js';
import * as R from './yard_room_things.js';
import ROOMS from './rooms/index.js';
import { applyPocketDoor, bindPocketControl, animatePocketDoor } from './yard_pocket_door.js';
import { ROOM_PHASE2_ENABLED } from './furniture_styles.js';
import { appearancePalette, roomMaterialColors, makeRoomThing } from './room_appearance.js';
import { DECOR_SPEC, FURNITURE_SPEC } from './furniture_spec.js';
import { isDecor, decorBlocksWalking } from './yard_room_decor.js';

// The four room files, west to east: room-1 Claude, room-2 GPT, room-3 Codex, room-4 DeepSeek. Each owner edits only
// their own file (see rooms/README.md): its colours, where the bed/chair/lamp stand, extra pieces, what stands outside
// the door. The shared recipes, the walls and the collisions are not theirs to change.
export { ROOMS };

// Each room's furniture colours go into the palette under fixed names, in a fixed order: one room file can change
// without touching another room's furniture, and the cache restores the same palette.
export function roomPalette() {
  const out = {};
  ROOMS.forEach((room, i) => { const n = i + 1;
    out[`room${n}quilt`] = [room.quilt ?? '#9fb4d8', 0.03]; out[`room${n}quilt2`] = [room.quilt2 ?? '#86a0cb', 0.03];
    out[`room${n}curtain`] = [room.curtain ?? '#dcc6a6', 0.025]; out[`room${n}curtain2`] = [room.curtain2 ?? '#c8ae8a', 0.025];
    Object.assign(out, appearancePalette(room, n)); });
  return out;
}

// A room's own frame, in metres: 0,0 at its north-west inner corner, x east to the room's width, z south to its depth,
// y from the floor. Clear size is 4 x 6 m. Saved furniture poses remain world coordinates in yard_props.
// What a room file says is measured here; this turns it into yard units.
export function roomFrame(W, i) {
  const H = W.house, [a, b] = H.rooms[i], u = v => v / W.metersPerUnit, z0 = H.z0 + H.wall;
  return { x0: a, z0, width: (b - a) * W.metersPerUnit, depth: (H.z1 - H.wall - z0) * W.metersPerUnit,
    at: (x = 0, z = 0, rot = 0) => ({ x: a + u(x), y: H.floor, z: z0 + u(z), rot }) };
}

// Extra pieces a room file may ask for; the kinds the recipes know so far.
const PIECES = { chair: 'chair', nightstand: 'lamp', lamp: 'lamp', bed: 'bed', step: 'step',
  ...Object.fromEntries(Object.keys(DECOR_SPEC).map(k => [k, k])) };

export function makeRooms(grids, C, W, lights, split, { phase2 = ROOM_PHASE2_ENABLED, onlyRoom = null, styles = {} } = {}) {
  const H = W.house, u = v => v / W.metersPerUnit, y = H.floor;
  const add = (id, label, draw, extra = {}) => {
    split.begin(); const shape = draw();
    return split.end(id, label, shape.rect, shape.base, { ...shape.extra, ...extra, shape: shape.info });
  };
  const curtain = (style, id, at, width, bottom, top) => {
    R.makeCurtainRod(grids, style.colors || C, at, { width, top });
    for (const side of [-1, 1]) add(id + (side < 0 ? '-left' : '-right'), '窗帘',
      () => R.makeCurtainPanel(grids, style.colors || C, at, { width, bottom, top, side, cloth: style.cloth, cloth2: style.cloth2 }),
      { fixed: true, noCollision: true, fixtureId: id, fixtureKind: 'curtain' });
  };
  const labels = { chair: '椅子', nightstand: '床头柜和台灯', lamp: '床头柜和台灯', bed: '床', step: '石阶',
    ...Object.fromEntries(Object.entries(DECOR_SPEC).map(([k, s]) => [k, s.label])) };
  H.rooms.forEach(([a, b], i) => {
    const n = i + 1;
    if (onlyRoom !== null && onlyRoom !== n) return;
    const original = ROOMS[i];
    if (phase2 && !original.phase2) throw Error(`room-${n} 尚未交齐第二阶段布局`);
    const room = phase2 ? { ...original, ...original.phase2 } : original;
    const frame = roomFrame(W, i), id = `room-${n}`, mid = (a + b) / 2;
    const style = { cover: `room${n}quilt`, cover2: `room${n}quilt2`, cloth: `room${n}curtain`, cloth2: `room${n}curtain2` };
    const roomC = roomMaterialColors(C, room, n); style.colors = roomC;
    const thing = (kind, at, extra = {}) => makeRoomThing(kind, grids, roomC, at, { room, lights, contract: phase2, style, source: styles[room.style || room.owner], ...extra });
    const draw = { bed: at => thing('bed', at), chair: at => thing('chair', at),
      nightstand: at => thing('lamp', at), lamp: at => thing('lamp', at), step: at => R.makeStoneStep(grids, roomC, at),
      ...Object.fromEntries(Object.keys(DECOR_SPEC).map(k => [k, at => thing(k, at)])) };
    // Beds run north-south along the side farther from the front door. A room file may move them, in its own frame.
    const west = H.doors[i] > mid;
    const bed = { x: west ? 0.85 : frame.width - 0.85, z: 2.0, rot: 90, ...room.bed };
    const chair = { x: west ? frame.width - 0.8 : 0.8, z: 2.6, rot: 0, ...room.chair };
    const lamp = { x: bed.x + (west ? 0.98 : -0.98), z: bed.z - 0.7, rot: 0, ...room.lamp };
    const contract = (kind, pose) => phase2 ? { placement: { kind,
      rotation: ((pose.rot || 0) + (kind === 'chair' || kind === 'desk' ? 180 : 0)) * Math.PI / 180,
      bedAccessSide: pose.bedAccessSide ?? '-z', origin: [frame.at(pose.x, pose.z).x, y, frame.at(pose.x, pose.z).z] } } : {};
    add(id + '-bed', '床', () => thing('bed', frame.at(bed.x, bed.z, bed.rot),
      phase2 ? { bedAccessSide: bed.bedAccessSide ?? '-z' } : {}), contract('bed', bed));
    add(id + '-chair', '椅子', () => thing('chair', frame.at(chair.x, chair.z, chair.rot)), contract('chair', chair));
    add(id + '-lamp', '床头柜和台灯', () => thing('lamp', frame.at(lamp.x, lamp.z, lamp.rot)), contract('lamp', lamp));
    if (phase2) {
      if (!room.desk) throw Error(`room-${n} 缺少桌子位置`);
      const desk = room.desk;
      // One locked set: companions use the desk's contract frame, not independently saved chair coordinates.
      add(id + '-desk', '桌子和电脑', () => thing('desk', frame.at(desk.x, desk.z, desk.rot), { id: id + '-desk' }),
        { ...contract('desk', desk), moveGroup: [{ id: id + '-chair', at: FURNITURE_SPEC.desk.chairAt }] });
    }
    const z = Math.floor(H.z1 - 0.5) + 1 - H.wall - H.doorIn - u(0.03);
    add(id + '-front-0', '房门', () => thing('door', { x: H.doors[i], y, z }, { context: { variant: 'pocket', sign: true } }),
      { fixed: true, fixtureId: id + '-front', fixtureKind: 'door', controlZ: H.z1 + u(0.02) });
    for (const side of [-1, 1]) add(id + '-back-' + side, '阳台门',
      () => thing('door', { x: H.backDoors[i], y, z: H.z0 + H.wall }, { context: { side, variant: 'slider' } }),
      { fixed: true, fixtureId: id + '-back', fixtureKind: 'door', clearGlass: true });
    for (const [j, span] of H.backGlass.slice(i * 2, i * 2 + 2).entries())
      curtain(style, id + (j ? '-north-east' : '-north-west'),
        { x: (span[0] + span[1]) / 2, y, z: H.z0 + H.wall + u(0.06) }, span[1] - span[0], 2, H.doorH);
    // The glazed balcony door needs cloth too, otherwise closing the side windows leaves the room visible.
    curtain(style, id + '-back-curtain', { x: H.backDoors[i], y, z: H.z0 + H.wall + u(0.11) }, H.doorW, 2, H.doorH);
    const front = H.frontWins.find(x => u(x) > a && u(x) < b);
    if (front !== undefined) curtain(style, id + '-front-window',
      { x: u(front), y, z: H.z1 - H.wall, rot: 180 }, u(1), u(1), u(2));
    // What the room's own file asks for, in its own frame; the room's door and balcony stay as they were.
    for (const [k, piece] of (room.pieces || []).entries()) {
      const kind = PIECES[piece.kind];
      if (!kind) { console.warn(`room-${n}: 不认识的家具 ${piece.kind}，跳过`); continue; }
      const pose = { x: 0, z: 0, rot: 0, ...piece };
      const at = frame.at(pose.x, pose.z, pose.rot);
      add(`${id}-extra-${k + 1}`, labels[kind], () => kind === 'bed' && phase2
        ? thing('bed', at, { bedAccessSide: pose.bedAccessSide ?? '-z' }) : draw[kind](at),
        kind === 'step' ? {} : isDecor(kind) && !decorBlocksWalking(kind) ? { noCollision: true } : contract(kind, pose));
    }
    // Outside the door (the covered gallery): same frame, z runs on past the room's depth.
    for (const [k, piece] of (room.outside || []).entries()) {
      const kind = PIECES[piece.kind];
      if (!kind) { console.warn(`room-${n}: 不明白放在门外的是什么 ${piece.kind}，跳过`); continue; }
      add(`${id}-out-${k + 1}`, labels[kind], () => draw[kind](frame.at(piece.x ?? 0, piece.z ?? 0, piece.rot ?? 0)));
    }
  });
  // Two panes in the east wall share one curtain and one state.
  const east = H.eastGlass;
  curtain({ cloth: 'room4curtain', cloth2: 'room4curtain2' }, 'room-4-east-window',
    { x: H.x1 - H.wall, y, z: (east[0][0] + east.at(-1)[1]) / 2, rot: 270 }, east.at(-1)[1] - east[0][0], u(0.6), u(2.25));
}

// Matrix from the recipe's original world coordinates to its current fixture pose.
export function fixtureMatrix(item, open = true) {
  const I = item.shape, M = new THREE.Matrix4();
  if (!item.fixtureId) return M;
  if (['slider', 'pocket'].includes(I.kind) && open) return M.makeTranslation(...I.open);
  if (I.kind === 'curtain' && open) {
    const a = I.closed.position, b = I.open;
    return M.makeTranslation(...b.position).multiply(new THREE.Matrix4().makeScale(...b.scale))
      .multiply(new THREE.Matrix4().makeTranslation(-a[0], -a[1], -a[2]));
  }
  return M;
}

export function bindRoomFixtures(props, items, makeGlass) {
  for (const p of items) if (p.shape?.kind === 'pocket') { bindPocketControl(p); p.animateFixture = () => animatePocketDoor(p, props.sync); }
  for (const p of items) if (p.clearGlass) {
    const I = p.shape.pane, [x, y, z] = I.center;
    const glass = makeGlass([{ alongX: true, a0: x - I.w / 2, a1: x + I.w / 2, y0: y - I.h / 2, y1: y + I.h / 2, c: z }]);
    p.object.add(glass);
    // Glass is an interaction surface too, while remaining visually transparent.
    glass.children[0].raycast = THREE.Mesh.prototype.raycast;
  }
  for (const id of new Set(items.filter(p => p.fixtureId).map(p => p.fixtureId))) {
    const parts = items.filter(p => p.fixtureId === id);
    props.bindFixture({ id, kind: parts[0].fixtureKind, open: true }, state => {
      for (const p of parts) {
        const origin = new THREE.Vector3((p.rect[0] + p.rect[2]) / 2, p.base, (p.rect[1] + p.rect[3]) / 2);
        fixtureMatrix(p, state.open).multiply(new THREE.Matrix4().makeTranslation(...origin))
          .decompose(p.object.position, p.object.quaternion, p.object.scale);
        if (p.shape.kind === 'pocket') { p.pocketPrevious = p.pocketAmount; applyPocketDoor(p, state.open ? 1 : 0); }
      }
      props.sync();
    });
  }
}
