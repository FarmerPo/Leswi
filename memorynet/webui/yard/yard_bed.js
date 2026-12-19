// Beds share their own side seats between first-person input, member actions and go commands.
import * as THREE from 'three';

export function lieSeats(node) {
  if (node.userData.lieSeats) return node.userData.lieSeats;
  const prop = node.userData.prop, [x0, z0, x1, z1] = node.userData.rect, top = node.position.y;
  const hip = node.userData.hip?.clone() || new THREE.Vector3(x1 - 18, top, (z0 + z1) / 2);
  const head = node.userData.head || new THREE.Vector3(x1 - 9, top, (z0 + z1) / 2);
  const along = new THREE.Object3D(); along.rotation.y = Math.atan2(head.x - hip.x, head.z - hip.z); prop.add(along);
  const exits = node.userData.exits || [new THREE.Vector3(hip.x, 0, z0 - 7), new THREE.Vector3(hip.x, 0, z1 + 7)];
  node.userData.lieSeats = exits.map(exit => {
    const s = new THREE.Object3D(); s.rotation.y = Math.atan2(hip.x - exit.x, hip.z - exit.z); s.position.copy(exit);
    prop.add(s); prop.updateMatrixWorld(true);
    s.userData.sit = s.worldToLocal(prop.localToWorld(hip.clone()));
    const corners = [[x0, z0], [x0, z1], [x1, z0], [x1, z1]].map(([x, z]) => s.worldToLocal(prop.localToWorld(new THREE.Vector3(x, 0, z))));
    s.userData.boxes = [[new THREE.Vector3(Math.min(...corners.map(p => p.x)), 0, Math.min(...corners.map(p => p.z))),
      new THREE.Vector3(Math.max(...corners.map(p => p.x)), top, Math.max(...corners.map(p => p.z)))]];
    s.userData.lie = node; s.userData.along = along; s.userData.prop = prop; s.userData.flat = node.userData.flat;
    return s;
  });
  return node.userData.lieSeats;
}
const yawOf = s => new THREE.Euler().setFromQuaternion(s.getWorldQuaternion(new THREE.Quaternion()), 'YXZ').y;

// (11-16, user: "a little brushing is fine as long as it does not show") The last step to a seat or a bed side, under
// LAST_STEP_M off the walking cells, is slid into with the sitting or lying -- people and furniture are not checked.
// Only what no one passes through: walls, rails, water, the floor's edge, and a rise of more than 0.18 m.
export const LAST_STEP_M = 1;
export function stepClear(built, a, b, r) {
  const m = built.W.metersPerUnit, dx = b.x - a.x, dz = b.z - a.z, n = Math.max(1, Math.ceil(Math.hypot(dx, dz) / (0.01 / m)));
  let prev;
  for (let i = 0; i <= n; i++) {
    const at = built.standAt(a.x + dx * i / n, a.z + dz * i / n, r);
    if (!at.ok && at.why !== 'furniture') return false;
    if (prev !== undefined && Math.abs(at.y - prev) * m > 0.18) return false;
    prev = at.y;
  }
  return true;
}

// A clear point alone is not enough: it must connect to the actor without crossing the bed or a wall.
// Only exits actually supplied by the bed are considered, including a single access side after moving/turning.
// slide (lying down): like a seat, the side may stand among furniture; she walks to its nearest cell (via) and slides
// the last step over, walls only (stepClear). Without it (going to stand by the bed) the side must be clear floor.
export function bedSides(node, p, built, nav, free = () => true, slide = false) {
  if (node.userData.by && node.userData.by !== p) return [];
  const from = p.wrap.position, m = built.W.metersPerUnit;
  return lieSeats(node).map(s => {
    const stand = s.getWorldPosition(new THREE.Vector3()), at = built.standAt(stand.x, stand.z, nav.radius);
    if (!(at.ok || (slide && at.why === 'furniture')) || !free(stand) || (s.userData.by && s.userData.by !== p)) return null;
    stand.y = at.y;
    const walk = to => { const clear = nav.clearFor ? nav.clearFor(from, to, p) : nav.clear(from, to);
      const path = clear ? [to] : nav.route(from, to, undefined, p);
      if (!path.length) return null;
      let length = 0, last = from;
      for (const v of path) { length += last.distanceTo(v); last = v; }
      return length; };
    if (!slide) { const length = walk(stand); return length == null ? null : { s, stand, via: null, length }; }
    // (the nearest cell within LAST_STEP_M she can walk to, trying every one in range nearest first (GPT's review:
    //  not just the first few): someone standing on the nearest one only moves her to the next; from there the step
    //  over is walls only. A cell under a piece just moved, before the walking cells are redone, is not one.)
    const cells = nav.nodes.map(c => ({ c, d: Math.hypot(c.pos.x - stand.x, c.pos.z - stand.z) }))
      .filter(o => o.d * m <= LAST_STEP_M && (!nav.surface || nav.surface(o.c.pos.x, o.c.pos.z))).sort((a, b) => a.d - b.d);
    for (const { c, d } of cells) {
      const via = c.pos.clone();
      if (!stepClear(built, via, stand, nav.radius)) continue;
      const length = walk(via);
      if (length != null) return { s, stand, via, length: length + d };
    }
    return null;
  }).filter(Boolean).sort((a, b) => a.length - b.length);
}

// (11-16, GPT's second review) Which bed and which of its sides she lies on, by name ("room-1-bed#0"), kept with her
// place: opened again she is on that same bed, not on whichever bed now stands where it stood.
export function bedKey(built, node, s) {
  const i = node && built?.props?.items.find(i => i.lie?.point === node), k = i ? lieSeats(node).indexOf(s) : -1;
  return k >= 0 ? `${i.id}#${k}` : '';
}

// (11-16, user) Saved lying down, she was at the side of a bed she lay down from (startMemberLie's stand): that free side
// is found again for the page's settle, which puts her back on that bed already lain down -- no walk, no lying down again.
// key (bedKey): that bed and side by name, wherever it stands now; gone or taken, none. No key (a save from before
// beds were named): the free side within 0.3 m of where she was.
export function lieSideAt(built, p, at, metersPerUnit, key = '') {
  const free = o => !o.userData.by || o.userData.by === p;
  const found = (node, s) => { const w = s.getWorldPosition(new THREE.Vector3()), floor = built.standAt(w.x, w.z, 0);
    return { node, s, stand: new THREE.Vector3(w.x, floor.y ?? 0, w.z), face: yawOf(s), lieFace: yawOf(s.userData.along) }; };
  if (key) {
    const [id, k] = [key.slice(0, key.lastIndexOf('#')), +key.slice(key.lastIndexOf('#') + 1)];
    const node = built?.props?.items.find(i => i.id === id)?.lie?.point, s = node && lieSeats(node)[k];
    return s && free(node) && free(s) ? found(node, s) : null;
  }
  for (const i of built?.props?.items || []) {
    const node = i.lie?.point;
    if (!node || !free(node)) continue;
    for (const s of lieSeats(node)) {
      const w = s.getWorldPosition(new THREE.Vector3());
      if (free(s) && Math.hypot(w.x - at.x, w.z - at.z) * metersPerUnit < 0.3) return found(node, s);
    }
  }
  return null;
}

export function startMemberLie(p, name, t, built, nav, say) {
  const props = built?.props;
  if (!props || !nav) { say('这里没有能躺下的床。'); return false; }
  const rooms = props.snapshot().rooms || [], key = s => String(s || '').toLowerCase();
  const own = rooms.findIndex(r => [p.member, p.name].some(s => key(s) === key(r.owner)));
  const beds = props.items.filter(i => i.lie && (own < 0 || i.id === `room-${own + 1}-bed`));
  const choices = beds.flatMap(i => bedSides(i.lie.point, p, built, nav, undefined, true).map(side => ({ ...side, node: i.lie.point })));
  choices.sort((a, b) => a.length - b.length);
  if (!choices.length) { say('走不到床边：床边被墙挡住，或者路不通。'); return false; }
  const { node, s, stand, via } = choices[0], face = yawOf(s);
  if (p.chair?.userData.own) p.chair.removeFromParent();
  node.userData.by = s.userData.by = p; p.chair = s; p.bed = node;
  p.nav = { phase: 'walk', act: name, pos: p.wrap.position.clone(), yaw: p.wrap.rotation.y, stand, via, face,
    lie: node, seat: s, lieFace: yawOf(s.userData.along), a2: face - 1.5 * Math.PI, t0: t,
    // (checked again on reaching the cell, as a seat's last step: yard_sim waits, then gives up)
    lastStep: via ? (from) => stepClear(built, from || via, stand, nav.radius) : null };
  return true;
}
