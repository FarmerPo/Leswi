// Movable furniture owns its transform, footprint, seats and shelf slots.
import * as THREE from './three/three.module.js';
import { makePropSeat } from './yard_things.js';
import ROOMS from './rooms/index.js';
import { pocketBounds } from './yard_pocket_door.js';
import { makeRoomPlacementGate } from './yard_placement.js';
import { checkSeatMotion, obstacleBox, bodyObstacle, cushionFacing } from './seat_motion_check.js';
import { MOTIONS } from './motions_lib.js';
import { makePropGroups } from './yard_prop_groups.js';

const overlaps = (a, b) => a[0] < b[2] - 0.01 && a[2] > b[0] + 0.01 && a[1] < b[3] - 0.01 && a[3] > b[1] + 0.01;
const quarter = a => ((Math.round(a / (Math.PI / 2)) % 4 + 4) % 4) * 90;

// A room's saved colours start from its own file (rooms/room-N.js); a save overrides them, reset returns to the file.
export const ROOM_DEFAULTS = ROOMS.map((room, i) =>
  ({ id: `room-${i + 1}`, owner: room.owner, wallColor: room.wall, accentColor: room.accent }));

// State is separate from shapes: bindings update only their own room/window/lamp.
// Applying old layouts restores defaults; unbound fixtures survive until their shapes are attached.
export function makeRoomState() {
  let rooms, fixtures;
  const defaults = new Map(), roomBindings = new Map(), fixtureBindings = new Map();
  const clone = value => structuredClone(value);
  function validate(body) {
    const rs = body.rooms === undefined ? [] : body.rooms, fs = body.fixtures === undefined ? [] : body.fixtures, ids = new Set();
    if (!Array.isArray(rs) || rs.length > 4 || !Array.isArray(fs) || fs.length > 256) throw Error('房间配置不正确');
    const keys = (row, names) => row && Object.keys(row).sort().join(',') === names.split(',').sort().join(',');
    for (const r of rs) {
      if (!keys(r, 'id,owner,wallColor,accentColor') || !ROOM_DEFAULTS.some(d => d.id === r.id) || ids.has(r.id) ||
          !ROOM_DEFAULTS.some(d => d.owner === r.owner) || ![r.wallColor, r.accentColor].every(c => typeof c === 'string' && /^#[\da-f]{6}$/i.test(c))) throw Error('房间配置不正确');
      ids.add(r.id);
    }
    ids.clear();
    for (const f of fs) {
      if (!f || typeof f.id !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(f.id) || ids.has(f.id)) throw Error('互动状态不正确');
      ids.add(f.id);
      if (['door', 'curtain'].includes(f.kind) && keys(f, 'id,kind,open') && typeof f.open === 'boolean') continue;
      if (f.kind === 'lamp' && keys(f, 'id,kind,enabled,brightness') && typeof f.enabled === 'boolean' &&
          typeof f.brightness === 'number' && Number.isFinite(f.brightness) && f.brightness >= 0 && f.brightness <= 1) continue;
      throw Error('互动状态不正确');
    }
  }
  function notify() {
    for (const [id, apply] of roomBindings) apply(clone(rooms.find(r => r.id === id)));
    for (const [id, apply] of fixtureBindings) apply(clone(fixtures.get(id)));
  }
  function apply(body) {
    validate(body);
    for (const f of body.fixtures || []) if (defaults.has(f.id) && defaults.get(f.id).kind !== f.kind) throw Error('互动物件类型不一致');
    rooms = ROOM_DEFAULTS.map(r => clone(body.rooms?.find(s => s.id === r.id) || r));
    fixtures = new Map([...defaults].map(([id, state]) => [id, clone(state)]));
    for (const row of body.fixtures || []) fixtures.set(row.id, clone(row));
    notify();
  }
  const snapshot = () => ({ rooms: clone(rooms), fixtures: clone([...fixtures.values()].sort((a, b) => a.id.localeCompare(b.id))) });
  function bindRoom(id, update) {
    if (!ROOM_DEFAULTS.some(r => r.id === id)) throw Error('房间编号不正确');
    roomBindings.set(id, update); update(clone(rooms.find(r => r.id === id)));
  }
  function bindFixture(state, update) {
    validate({ fixtures: [state] });
    const saved = fixtures.get(state.id);
    if (saved && saved.kind !== state.kind) throw Error('互动物件类型不一致');
    defaults.set(state.id, clone(state)); fixtureBindings.set(state.id, update);
    if (!saved) fixtures.set(state.id, clone(state));
    update(clone(fixtures.get(state.id)));
  }
  apply({});
  return { validate, apply, snapshot, bindRoom, bindFixture };
}

export function makeYardProps({ scene, items, W, FURN, blocks, floorAt, layout, placement }) {
  const m = W.metersPerUnit, grid = 0.1 / m, seats = [], lies = [], byId = new Map(items.map(p => [p.id, p]));
  let moving = null, before = null, busy = false, loaded = false, hud, message, ghost, aimValid = true, suppressClick = false;
  const materials = new Map(), ray = new THREE.Raycaster();
  let statusText = '', followCamera = false, returned = [];
  const shelves = items.filter(p => p.slots);
  const roomState = makeRoomState();
  const moveOwner = {};
  for (const p of items) {
    const o = p.object.position, r = p.rect;
    p.localRect = [r[0] - o.x, r[1] - o.z, r[2] - o.x, r[3] - o.z];
    p.object.userData.propId = p.id; p.seats = [];
    if (p.fixed) p.home = { id: p.id, position: o.toArray(), rotation: 0 };
    if (p.seat) {
      const count = p.seat.points?.length || p.seat.count || 1;
      for (let i = 0; i < count; i++) {
        const point = p.seat.points?.[i];
        const s = point ? new THREE.Object3D() : makePropSeat(p.object, p.localRect, p.seat.facing, p.seat.top, (i - (count - 1) / 2) * 18);
        if (point) {
          s.userData.motion = point.motion;
          s.userData.kind = point.kind;
          s.userData.surfaceHeight = point.surfaceHeight;
          if (point.stands) {
            s.userData.stands = point.stands.map(v => new THREE.Vector3(...v));
            s.userData.anchor = new THREE.Vector3(...point.sit); s.userData.seatYaw = point.yaw;
          }
          s.position.fromArray(point.stand); s.rotation.y = point.yaw || 0; p.object.add(s); p.object.updateMatrixWorld(true);
          s.userData.sit = s.worldToLocal(p.object.localToWorld(new THREE.Vector3(...point.sit)));
          s.userData.boxes = (point.boxes || []).map(([a, b]) => {
            const box = new THREE.Box3();
            for (const x of [a[0], b[0]]) for (const y of [a[1], b[1]]) for (const z of [a[2], b[2]]) box.expandByPoint(s.worldToLocal(p.object.localToWorld(new THREE.Vector3(x, y, z))));
            return [box.min, box.max];
          });
          s.userData.prop = p.object;
        }
        p.seats.push(s); seats.push(s);
      }
    }
    if (p.lie) {
      const node = new THREE.Object3D(); node.position.y = p.lie.seatY; p.object.add(node);
      node.userData.prop = p.object; node.userData.rect = p.localRect;
      node.userData.head = new THREE.Vector3(...(p.lie.headPoint || [p.localRect[2] - 9, p.lie.seatY, 0]));
      node.userData.hip = p.lie.hip ? new THREE.Vector3(...p.lie.hip) : null;
      node.userData.exits = p.lie.exits?.map(v => new THREE.Vector3(...v));
      node.userData.flat = p.lie.flat === true;
      p.lie.point = node; lies.push(node);
    }
    if (!p.book && !p.noCollision) {
      p.foot = { min: new THREE.Vector2(), max: new THREE.Vector2() };
      FURN.push(p.foot);
    }
  }
  for (const shelf of shelves) shelf.slots = shelf.slots.map(a => new THREE.Vector3(...a).sub(shelf.object.position));
  function record(p) {
    if (p.home) return structuredClone(p.home);
    const pos = p.object.getWorldPosition(new THREE.Vector3()), q = p.object.getWorldQuaternion(new THREE.Quaternion());
    return { id: p.id, position: pos.toArray(), rotation: quarter(new THREE.Euler().setFromQuaternion(q, 'YXZ').y) };
  }
  const groups = makePropGroups(items, m);
  groups.sync();
  const snapshot = () => ({ items: items.map(record), ...roomState.snapshot() });
  const initial = snapshot();
  function bounds(p) {
    p.object.updateWorldMatrix(true, true);
    if (p.shape?.kind === 'pocket') return pocketBounds(p);
    const r = p.localRect, corners = [[r[0], r[1]], [r[0], r[3]], [r[2], r[1]], [r[2], r[3]]]
      .map(([x, z]) => p.object.localToWorld(new THREE.Vector3(x, 0, z)));
    return [Math.min(...corners.map(v => v.x)), Math.min(...corners.map(v => v.z)), Math.max(...corners.map(v => v.x)), Math.max(...corners.map(v => v.z))];
  }
  function sync() {
    groups.sync();
    scene.updateMatrixWorld(true);
    for (const p of items) {
      const b = p.bounds = bounds(p);
      if (p.foot) { p.foot.min.set(b[0], b[1]); p.foot.max.set(b[2], b[3]); }
      for (const s of p.seats) s.userData.foot = p.foot;
      if (p.lie) Object.assign(p.lie, { x0: b[0], z0: b[1], x1: b[2], z1: b[3],
        seatY: p.lie.point.getWorldPosition(new THREE.Vector3()).y, head: ['east', 'north', 'west', 'south'][record(p).rotation / 90] });
    }
  }
  function dock(p, shelf, slot) {
    shelf.object.attach(p.object); p.object.position.copy(shelf.slots[slot]); p.object.rotation.set(0, 0, 0); p.slot = slot; p.shelf = shelf.id;
  }
  function apply(body) {
    // Detach all books first so a shelf transform cannot be applied twice.
    for (const p of items) if (p.book) { scene.attach(p.object); p.slot = null; p.shelf = null; }
    for (const row of body.items) {
      const p = byId.get(row.id); if (!p) continue;
      if (p.fixed || groups.locked(p)) continue;
      p.object.position.fromArray(row.position); p.object.rotation.set(0, row.rotation * Math.PI / 180, 0);
    }
    for (const p of items.filter(p => p.book)) for (const shelf of shelves) {
      const pos = p.object.getWorldPosition(new THREE.Vector3());
      const slot = shelf.slots.findIndex(s => shelf.object.localToWorld(s.clone()).distanceTo(pos) < 0.01);
      if (slot >= 0 && !items.some(q => q !== p && q.book && q.shelf === shelf.id && q.slot === slot)) { dock(p, shelf, slot); break; }
    }
    sync();
  }
  const placementGate = makeRoomPlacementGate(items, W, placement?.sources);
  apply(initial);
  // The worker built this exact recipe and ran the same gate before stripping voxel chunks.
  // Reuse only its initial report; restored layouts and every F preview still call check().
  const initialPlacement = placement?.initial ?? placementGate.check();
  if (!initialPlacement.ok) throw Error('初始家具摆放检查失败：' + (initialPlacement.item ? initialPlacement.item + '：' : '') + initialPlacement.reason);
  const occupied = p => groups.members(p).some(q => q.seats.some(s => s.userData.by && s.userData.by !== moveOwner) || q.object.userData.by || q.lie?.point.userData.by);
  const anyOccupied = () => items.some(occupied);
  // except: a piece let through (the seat she is stepping up to), or a test (piece -> true: let through); the rest block.
  function blocked(x, z, r = 0, except = null) {
    const skip = typeof except === 'function' ? except : (p => p === except);
    return items.some(p => {
      if (skip(p) || p.book || p.noCollision || (moving && groups.same(p, moving)) || p.bounds[0] >= p.bounds[2]) return false;
      const b = p.bounds, nx = Math.max(b[0], Math.min(x, b[2])), nz = Math.max(b[1], Math.min(z, b[3]));
      return (x > b[0] && x < b[2] && z > b[1] && z < b[3]) || (nx - x) ** 2 + (nz - z) ** 2 < r * r;
    });
  }
  // Keep doors, gates and both ends of each crossing clear, including room for a body to approach.
  const H = W.house, F = W.fence, B = W.bridge, S = W.stepping, pad = 0.4 / m;
  const reserved = H.doors.map(x => [x - H.doorW / 2, H.z1 - H.wall - H.doorIn - 0.03 / m, x + H.doorW / 2, H.z1 + 1.0 / m]);
  reserved.push([-0.9 / m, F.front - 0.8 / m, 0.9 / m, F.front]);
  if (F.gate) reserved.push([F.gate[0] - pad, F.back, F.gate[1] + pad, F.back + 1.1 / m]);
  // Reserve the sliding leaves' parking spaces as well as the balcony doorway.
  for (const x of H.backDoors || []) reserved.push([x - H.doorW - pad, H.z0 - 1.0 / m, x + H.doorW + pad, H.z0 + H.wall + pad]);
  for (const [x, z] of [B.a, B.b]) reserved.push([x - pad, z - B.w / 2 - pad, x + pad, z + B.w / 2 + pad]);
  const stoneEnd = S.x0 + S.count * S.depth + (S.count - 1) * S.gap;
  for (const x of [S.x0, stoneEnd]) reserved.push([x - pad, S.z0 - pad, x + pad, S.z1 + pad]);
  reserved.push([W.deck.in0 - pad, W.deck.z0 - pad, W.deck.in1 + pad, W.deck.z0 + pad]);
  function reasonPart(p, checkActors) {
    if (occupied(p)) return '有人正在使用，不能搬动';
    if (p.book && p.slot !== null) return '';
    const b = p.bounds;
    if (reserved.some(r => overlaps(b, r))) return '这里会挡住门口或桥口';
    if (blocks.some(r => overlaps(b, r)) || items.some(q => !groups.same(q, p) && !q.noCollision && !(q.book && q.slot !== null) && overlaps(b, q.bounds))) return '这里和其他物件重叠';
    const y = p.object.getWorldPosition(new THREE.Vector3()).y;
    const nx = Math.ceil((b[2] - b[0]) / (0.05 / m)), nz = Math.ceil((b[3] - b[1]) / (0.05 / m));
    for (let iz = 0; iz <= nz; iz++) for (let ix = 0; ix <= nx; ix++) {
      const at = floorAt(b[0] + (b[2] - b[0]) * ix / Math.max(1, nx), b[1] + (b[3] - b[1]) * iz / Math.max(1, nz));
      if (!['grass', 'house', 'deck'].includes(at.on) || Math.abs(at.y - y) > 0.01) return '整个底面需要放在同一块平地上';
    }
    const actors = [...(window.__people || []), ...(window.__avatar ? [window.__avatar] : [])];
    if (checkActors && actors.some(a => (a.wrap.visible || a.isPlayer) && a.wrap.position.x > b[0] - pad && a.wrap.position.x < b[2] + pad && a.wrap.position.z > b[1] - pad && a.wrap.position.z < b[3] + pad)) return '这里有人，请留出位置';
    if (seats.some(s => s.userData.by?.rig && s.userData.clearance?.intersectsBox(new THREE.Box3().setFromObject(p.object))))
      return '这里需要留给坐垫上的人起身，请先让她起身';
    return '';
  }
  function reason(p, checkActors = true, checkRooms = true) {
    for (const part of groups.members(p)) { const why = reasonPart(part, checkActors); if (why) return why; }
    if (checkRooms) { const result = placementGate.check(); if (!result.ok) return result.reason; }
    return '';
  }
  const say = s => { statusText = s; if (message) message.textContent = s; };
  function tint(ok) {
    if (ghost) ghost.color.set(ok ? '#88e77a' : '#ec5353');
  }
  function end() {
    for (const [mesh, material] of materials) mesh.material = material;
    materials.clear(); ghost?.dispose(); ghost = null;
    for (const p of moving ? groups.members(moving) : []) {
      if (p.foot) p.foot.moving = false;
      for (const s of p.seats) if (s.userData.by === moveOwner) s.userData.by = null;
    }
    moving = null; before = null; aimValid = true; followCamera = false; renderPanel();
  }
  // Programmatic moves keep their preview; only the player's F pickup follows the camera.
  function begin(id, fromCamera = false) {
    if (busy) { say('正在保存家具位置，请稍后再试'); return false; }
    if (moving) { say('正在搬动家具，请先放下或取消'); return false; }
    const p = byId.get(id); if (!p) { say('找不到这件家具'); return false; }
    if (p.fixed) { say('这件物品固定在房屋上'); return false; }
    if (groups.locked(p)) { say('配套椅子不能单独搬，请搬动配套的桌子'); return false; }
    if (occupied(p)) { say('有人正在使用，不能搬动'); return false; }
    if (window.__yardInput?.layer && window.__yardInput.layer !== 'none') { say('请先结束当前互动'); return false; }
    before = snapshot(); moving = p; followCamera = fromCamera;
    for (const part of groups.members(p)) for (const s of part.seats) s.userData.by = moveOwner;
    if (p.book) { scene.attach(p.object); p.slot = null; p.shelf = null; }
    ghost = new THREE.MeshBasicMaterial({ color: '#88e77a', transparent: true, opacity: 0.42, depthWrite: false });
    for (const part of groups.members(p)) {
      part.object.traverse(o => { if (o.isMesh) { materials.set(o, o.material); o.material = ghost; } });
      if (part.foot) part.foot.moving = true;
    }
    renderPanel(); say('Q 向左转，E 向右转，左键放下，Esc 取消'); return true;
  }
  function preview(x, z, rotation) {
    if (!moving || busy) return false;
    if (!Number.isFinite(x) || !Number.isFinite(z) || ![0, 90, 180, 270].includes(rotation)) { say('搬动位置或朝向不正确'); return false; }
    const p = moving;
    if (p.book && p.object.parent !== scene) { scene.attach(p.object); p.slot = null; p.shelf = null; }
    const xx = Math.round(x / grid) * grid, zz = Math.round(z / grid) * grid, at = floorAt(xx, zz);
    p.object.position.set(xx, at.y ?? 0, zz); p.object.rotation.set(0, rotation * Math.PI / 180, 0);
    if (p.book) for (const shelf of shelves) {
      const near = shelf.object.getWorldPosition(new THREE.Vector3());
      if (Math.hypot(xx - near.x, zz - near.z) < 0.8 / m) {
        const slot = shelf.slots.findIndex((s, i) => shelf.slotWidths[i] >= p.localRect[3] - p.localRect[1] - 0.01 && !items.some(q => q !== p && q.book && q.shelf === shelf.id && q.slot === i));
        if (slot >= 0) { dock(p, shelf, slot); break; }
        else { sync(); say('书架已经放满'); return false; }
      }
    }
    sync(); const why = reason(p);
    tint(!why);
    say(why || (p.book && p.slot !== null ? '将插进书架空格，左键保存' : '可以放下，左键保存'));
    return !why;
  }
  function cancel() { if (busy || !moving) return false; apply(before); end(); say('已放回搬动前的位置'); return true; }
  function pageToken() {
    // The home's same-origin iframe has no query; the parent carries the existing page capability.
    let token = new URL(location.href).searchParams.get('t');
    if (!token && window.parent !== window) {
      try { if (window.parent.location.origin === location.origin) token = new URL(window.parent.location.href).searchParams.get('t'); } catch {}
    }
    return token;
  }
  async function request(path = '', body) {
    const url = new URL('/api/yard/layout' + path, location.href), token = pageToken();
    if (token) url.searchParams.set('t', token);
    const response = await fetch(url, { cache: 'no-store', ...(body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }) });
    if (!response.ok) throw new Error('布局服务不可用');
    return response.json();
  }
  async function commit() {
    if (busy || !moving) return false;
    const why = aimValid ? reason(moving) : '请将准星对准四米内的平地'; if (why) { say(why); return false; }
    if (!loaded) { say('当前页面无法保存布局，请从软件左下角的“家”打开'); return false; }
    busy = true; renderPanel();
    try { await request('', snapshot()); end(); window.dispatchEvent(new Event('yard-layout-changed')); say('家具位置已保存'); return true; }
    catch { apply(before); end(); say('保存失败，已撤回这次摆放'); return false; }
    finally { busy = false; renderPanel(); }
  }
  // x/z use yard units; return the saved world transform or the placement failure.
  async function move({ id, x, z, rotation } = {}) {
    if (!begin(id)) return { ok: false, id, reason: statusText };
    if (!preview(x, z, rotation) || !await commit()) {
      const why = statusText;
      cancel();
      return { ok: false, id, reason: why };
    }
    return { ok: true, ...record(byId.get(id)) };
  }
  async function saveState(section, id, patch, operator) {
    if (busy || moving || !loaded) { say('请先结束搬动并读取布局'); return false; }
    const prior = snapshot(), next = snapshot(), row = next[section].find(r => r.id === id);
    if (!row) return false;
    if (!patch || typeof patch !== 'object' || Object.keys(patch).some(k => k === 'id' || k === 'kind' || !Object.hasOwn(row, k))) return false;
    Object.assign(row, patch);
    busy = true;
    try {
      const parts = items.filter(p => p.fixtureId === id && p.fixtureKind === 'door' && !p.noCollision);
      const oldBounds = parts.map(p => p.bounds.slice());
      roomState.apply(next);
      const actors = [...(window.__people || []), ...(window.__avatar ? [window.__avatar] : [])];
      if (parts.some((p, i) => {
        const b = p.bounds, old = oldBounds[i];
        // A pocket leaf travels only through its aperture. Hidden wall-side travel is not a collider.
        const r = p.shape.kind === 'pocket' ? p.rect :
          [Math.min(b[0], old[0]), Math.min(b[1], old[1]), Math.max(b[2], old[2]), Math.max(b[3], old[3])];
        if (row.open === prior.fixtures.find(f => f.id === id)?.open) return false;
        return actors.some(a => {
          if (!a.wrap.visible && !a.isPlayer) return false;
          const { x, z } = a.wrap.position;
          if (a !== operator) return x > r[0] - pad && x < r[2] + pad && z > r[1] - pad && z < r[3] + pad;
          return Math.hypot(x - Math.max(r[0], Math.min(x, r[2])), z - Math.max(r[1], Math.min(z, r[3]))) < 0.2 / m;
        });
      })) throw Error('门边有人，请让开后再开关');
      await request('', snapshot());
      await Promise.all(parts.map(p => p.animateFixture?.()));
      window.dispatchEvent(new CustomEvent('yard-state-changed', { detail: { section, id } }));
      say('房间设置已保存'); return true;
    } catch (e) { roomState.apply(prior); say(e.message === '门边有人，请让开后再开关' ? e.message : '保存失败，已恢复原来的设置'); return false; }
    finally { busy = false; }
  }
  async function reset() {
    if (busy || moving) return false;
    if (anyOccupied()) { say('有人正在使用家具，请先起身'); return false; }
    busy = true; renderPanel();
    try { await request('/reset', {}); apply(initial); roomState.apply(initial); loaded = true; window.dispatchEvent(new Event('yard-layout-changed')); say('已恢复初始布局'); return true; }
    catch { say('复原失败，家具位置保持原样'); return false; }
    finally { busy = false; renderPanel(); }
  }
  async function load(body) {
    if (busy || moving || anyOccupied()) return false;
    busy = true; renderPanel();
    try {
      body ??= await request();
      if (!body || !Array.isArray(body.items) || body.items.length > 256) throw new Error('布局不正确');
      roomState.validate(body);
      const seen = new Set();
      for (const row of body.items) {
        if (!row || typeof row.id !== 'string' || seen.has(row.id) || !Array.isArray(row.position) || row.position.length !== 3 ||
            row.position.some(v => typeof v !== 'number' || !Number.isFinite(v) || Math.abs(v) > 10000) || ![0, 90, 180, 270].includes(row.rotation)) throw new Error('布局不正确');
        seen.add(row.id);
      }
      // Child rows from old saves are ignored. A misfit returns its entire locked set, never half a desk.
      const rows = body.items.filter(row => byId.has(row.id) && !groups.locked(byId.get(row.id))), back = [];
      for (;;) {
        apply(initial); apply({ items: rows });
        const changed = row => {
          if (byId.get(row.id).fixed) return false;
          const old = initial.items.find(r => r.id === row.id);
          return row.rotation !== old.rotation || row.position.some((v, i) => Math.abs(v - old.position[i]) > 0.01);
        };
        const roomCheck = placementGate.check();
        // Prefer the actual offending piece. A route failure has no unique culprit: return only
        // changed pieces in that room, one at a time, then recompute the whole route.
        const bad = rows.find(row => changed(row) && reason(byId.get(row.id), false, false)) ||
          (!roomCheck.ok && (rows.find(row => changed(row) && row.id === groups.owner(byId.get(roomCheck.item))?.id) || rows.find(row => {
            if (!changed(row)) return false;
            const [a, b] = H.rooms[(roomCheck.room || 1) - 1], r = byId.get(row.id).bounds;
            const old = initial.items.find(v => v.id === row.id).position;
            return (r[2] > a && r[0] < b && r[3] > H.z0 + H.wall && r[1] < H.z1 - H.wall) ||
              (old[0] > a && old[0] < b && old[2] > H.z0 + H.wall && old[2] < H.z1 - H.wall);
          })));
        if (!bad) { if (!roomCheck.ok) throw Error(roomCheck.reason); break; }
        rows.splice(rows.indexOf(bad), 1); back.push(...groups.members(byId.get(bad.id)).map(p => p.id));
      }
      roomState.apply(body);
      returned = back; loaded = true; window.dispatchEvent(new Event('yard-layout-changed'));
      say(back.length ? `家具位置已读取；${back.map(id => byId.get(id).label || id).join('、')}在原来的位置放不下，已回到初始位置` : '家具位置已读取'); return true;
    } catch { apply(initial); roomState.apply(initial); returned = []; loaded = false; window.dispatchEvent(new Event('yard-layout-changed')); say('未能读取家具位置；当前显示初始布局，尚未覆盖保存'); return false; }
    finally { busy = false; renderPanel(); }
  }
  function renderPanel() {
    if (hud) hud.hidden = !moving;
  }
  function pick(camera) {
    ray.setFromCamera(new THREE.Vector2(0, 0), camera); ray.layers.mask = camera.layers.mask;
    const hit = ray.intersectObjects(scene.children, true).find(h => {
      // The own head/body remains drawable in first person, but must not intercept the furniture ray from its eyes.
      for (let o = h.object; o; o = o.parent) if (!o.visible || (moving && groups.members(moving).some(p => p.object === o)) ||
        (window.__yardInput?.active && o === window.__avatar?.wrap)) return false;
      return true;
    });
    if (!hit || hit.distance * m > 2.2) return null;
    let o = hit.object; while (o && !o.userData.propId) o = o.parent;
    return o ? { prop: byId.get(o.userData.propId), distance: hit.distance } : null;
  }
  function follow(camera) {
    if (!moving || busy || !followCamera) return;
    ray.setFromCamera(new THREE.Vector2(0, 0), camera);
    const max = 4 / m, points = [];
    for (const y of new Set([0, H.floor, ...H.steps.map(s => s.y)])) {
      const point = ray.ray.intersectPlane(new THREE.Plane(new THREE.Vector3(0, 1, 0), -y), new THREE.Vector3());
      if (point && point.distanceTo(ray.ray.origin) <= max && Math.abs((floorAt(point.x, point.z).y ?? 0) - y) < 0.01) points.push(point);
    }
    points.sort((a, b) => a.distanceToSquared(ray.ray.origin) - b.distanceToSquared(ray.ray.origin));
    const point = points[0] || ray.ray.at(max, new THREE.Vector3());
    aimValid = !!points.length;
    const ok = preview(point.x, point.z, record(moving).rotation);
    if (!aimValid) say('请将准星对准四米内的平地');
    tint(aimValid && ok);
  }
  function mount(canvas) {
    // (11-14: the same look as the yard's other hints, yard_input.js TIP_CSS; low in the middle)
    hud = document.createElement('div'); hud.id = 'yard-props'; hud.hidden = true; hud.className = 'yard-tip show';
    hud.style.cssText = 'position:fixed;left:50%;bottom:40px;transform:translateX(-50%);z-index:10;text-align:center';
    hud.innerHTML = '<style>body.yard-ui-hidden #yard-props{display:none!important}#yard-props[hidden]{display:none}</style>' +
      '<div><kbd>Q</kbd>向左转<kbd>E</kbd>向右转<kbd>左键</kbd>放下<kbd>Esc</kbd>取消</div><div role="status"></div>';
    document.body.append(hud); message = hud.querySelector('[role=status]'); message.textContent = statusText;
    window.addEventListener('keydown', ev => {
      if (!moving || ev.isComposing || ev.keyCode === 229 || ev.target.closest?.('input,textarea,select,[contenteditable=true]')) return;
      if (['KeyW', 'KeyA', 'KeyS', 'KeyD'].includes(ev.code)) return;
      ev.preventDefault(); ev.stopImmediatePropagation();
      if (!['KeyQ', 'KeyE', 'Escape'].includes(ev.code) || ev.ctrlKey || ev.altKey || ev.metaKey) return;
      if (ev.repeat || busy) return;
      if (ev.code === 'Escape') { cancel(); return; }
      const pos = moving.object.getWorldPosition(new THREE.Vector3()), rot = record(moving).rotation;
      preview(pos.x, pos.z, (rot + (ev.code === 'KeyQ' ? 270 : 90)) % 360);
      if (!aimValid) tint(false);
    }, true);
    window.addEventListener('blur', () => { if (moving && !busy) cancel(); });
    document.addEventListener('pointerlockchange', () => {
      // The browser can consume Esc while releasing the pointer lock.
      if (moving && !busy && document.pointerLockElement !== canvas) cancel();
    });
    // Pointer lock delivers mouse events; keep pointer input for the unlocked view too.
    for (const type of ['pointerdown', 'mousedown']) canvas.addEventListener(type, ev => {
      if (!moving || ev.button !== 0) return;
      ev.preventDefault(); ev.stopImmediatePropagation();
      suppressClick = true; if (!busy) commit();
    }, true);
    canvas.addEventListener('contextmenu', ev => {
      if (!moving) return;
      ev.preventDefault(); ev.stopImmediatePropagation();
    }, true);
    canvas.addEventListener('click', ev => {
      if (moving || suppressClick) { suppressClick = false; ev.preventDefault(); ev.stopImmediatePropagation(); }
    }, true);
    renderPanel();
  }
  const priorRender = scene.onBeforeRender;
  scene.onBeforeRender = function(renderer, root, camera, ...rest) {
    priorRender?.call(this, renderer, root, camera, ...rest);
    if (!hud) mount(renderer.domElement);
    follow(camera);
  };
  // A page opened outside the home has no capability: show the initial layout without asking (and being refused).
  const ready = layout ? load(layout) : pageToken() ? load() : Promise.resolve(false);
  function checkSeat(person, seat, { face: requestedFace, motions = MOTIONS } = {}) {
    if (!seat.userData.motion) return { ok: true };
    const prop = seat.userData.prop, point = prop.localToWorld(seat.userData.anchor.clone()), H = W.house;
    const span = point.z >= H.z0 + H.wall && point.z <= H.z1 - H.wall && H?.rooms?.find(([a, b]) => point.x >= a && point.x <= b);
    const roomBounds = span && [span[0], H.z0 + H.wall, span[1], H.z1 - H.wall];
    const obstacles = items.filter(p => p.object !== prop && !p.noCollision).map(p =>
      obstacleBox(p.label, new THREE.Box3().setFromObject(p.object)));
    const base = point.clone(); base.y -= seat.userData.surfaceHeight;
    for (const other of [...(window.__people || []), ...(window.__avatar ? [window.__avatar] : [])])
      if (other !== person && (other.wrap.visible || other.isPlayer) && other.wrap.position.distanceTo(base) * m < 3)
        obstacles.push(bodyObstacle(other, other.name || '旁边的人'));
    const originalYaw = new THREE.Euler().setFromQuaternion(prop.getWorldQuaternion(new THREE.Quaternion()), 'YXZ').y + seat.userData.seatYaw;
    const face = requestedFace ?? cushionFacing(base, items, originalYaw, m, roomBounds);
    let failure;
    for (const exit of seat.userData.stands) {
      const stand = prop.localToWorld(exit.clone()).sub(base).applyAxisAngle(new THREE.Vector3(0, 1, 0), face - originalYaw).add(base);
      const trial = new THREE.Object3D(); trial.position.copy(stand); trial.rotation.y = face;
      trial.userData = { ...seat.userData, sit: trial.worldToLocal(point.clone()) };
      const result = checkSeatMotion(person, trial, motions, obstacles, { metersPerUnit: m, bounds: roomBounds });
      if (!result.ok) { failure ||= result; continue; }
      seat.position.copy(prop.worldToLocal(stand)); seat.rotation.y = face - (originalYaw - seat.userData.seatYaw);
      seat.updateWorldMatrix(true, false); seat.userData.sit = seat.worldToLocal(point.clone()); seat.userData.clearance = result.sweep;
      return result;
    }
    return { ok: false, reason: '坐垫的左、右、后都没有安全的坐起位置：' + failure.reason };
  }
  return { initial, items, seats, lies, ready, blocked, bounds, pick, begin, preview, commit, move, cancel, reset, load, snapshot, checkSeat,
    sync, checkPlacement: placementGate.check, initialPlacement,
    placementState: () => ({ initial: structuredClone(initialPlacement), sources: placementGate.snapshot() }),
    bindRoom: roomState.bindRoom, bindFixture: roomState.bindFixture,
    setRoom: (id, patch) => saveState('rooms', id, patch), setFixture: (id, patch, operator = window.__avatar) => saveState('fixtures', id, patch, operator),
    get moving() { return moving?.id || null; }, get busy() { return busy; }, get loaded() { return loaded; }, get returned() { return returned.slice(); } };
}
