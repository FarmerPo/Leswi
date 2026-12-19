// The same collision graph runs in the worker and supplies walking queries in the view.
import * as THREE from './three/three.module.js';

export async function makeRoamNav(W, built, furniture, { seed, bakeSteps, actors = [], chairsBut = () => [], angLerp = (a, b, t) => a + (b - a) * t } = {}) {
  const m = W.metersPerUnit, step = 0.2 / m, radius = 0.2 / m, F = { ...W.fence, back: Math.min(W.fence.back, W.house.z0 - (W.house.balcony?.depth || 0)) };
  // Anchor rows to the unchanged south boundary: adding depth must not shift every existing outdoor standing point.
  F.back = F.front - Math.ceil((F.front - F.back) / step) * step;
  const nx = Math.ceil((F.right - F.x0) / step) + 1, nz = Math.ceil((F.front - F.back) / step) + 1;
  const cells = [], nodes = [];
  let buildMs = 0, revision = 0;
  function invalidateSegments() { revision++; }
  function surface(x, z) {
    const at = built.standAt(x, z, radius);
    if (!at.ok || furniture.some(f => x > f.min.x - radius && x < f.max.x + radius && z > f.min.y - radius && z < f.max.y + radius)) return null;
    return at;
  }
  function clear(a, b) {
    // Bridge-edge gaps can be narrower than 5 cm; use the same fine query for graph edges and walking.
    const n = Math.max(1, Math.ceil(Math.hypot(b.x - a.x, b.z - a.z) / (0.01 / m)));
    // Reject blocked long segments on the 20 cm scale first. Passing this coarse
    // check never grants clearance: the 1 cm samples still protect thin gaps/rails.
    if (n > 20) for (let i = n; i >= 0; i -= 20) {
      if (!surface(a.x + (b.x - a.x) * i / n, a.z + (b.z - a.z) * i / n)) return false;
    }
    let prev;
    for (let i = 0; i <= n; i++) {
      const at = surface(a.x + (b.x - a.x) * i / n, a.z + (b.z - a.z) * i / n);
      if (!at || (prev !== undefined && Math.abs(at.y - prev) * m > 0.18)) return false;
      prev = at.y;
    }
    return true;
  }
  // Movable furniture changes standAt, so the graph is rebuilt in place (same nodes array) after a layout change.
  // A full build takes seconds; given the changed rectangles [x0, z0, x1, z1] only the cells near them are redone.
  // An edge only samples within one step of its ends, so cells beyond radius + step of a rectangle keep their links.
  function* buildSteps(rects) {
    invalidateSegments();
    const started = performance.now(), redo = new Set(), pad = radius + step;
    if (!rects) { cells.length = 0; cells.length = nx * nz; for (let id = 0; id < nx * nz; id++) redo.add(id); }
    else for (const r of rects) {
      const ix0 = Math.max(0, Math.floor((r[0] - pad - F.x0) / step)), ix1 = Math.min(nx - 1, Math.ceil((r[2] + pad - F.x0) / step));
      const iz0 = Math.max(0, Math.floor((r[1] - pad - F.back) / step)), iz1 = Math.min(nz - 1, Math.ceil((r[3] + pad - F.back) / step));
      for (let z = iz0; z <= iz1; z++) for (let x = ix0; x <= ix1; x++) redo.add(z * nx + x);
    }
    for (const id of redo) { yield;
      const old = cells[id]; if (old) for (const b of old.links) b.links.splice(b.links.indexOf(old), 1);
      const x = id % nx, z = (id - x) / nx, wx = F.x0 + x * step, wz = F.back + z * step, at = surface(wx, wz);
      cells[id] = at ? { id, pos: new THREE.Vector3(wx, at.y, wz), on: at.on, links: [] } : undefined;
    }
    for (const id of redo) { yield;
      const a = cells[id]; if (!a) continue;
      // Each pair once: forward neighbours always, backward ones only when they were not redone themselves.
      for (const [nb, back] of [[id % nx < nx - 1 ? id + 1 : -1, false], [id + nx, false], [id % nx > 0 ? id - 1 : -1, true], [id - nx, true]]) {
        const b = nb >= 0 ? cells[nb] : null;
        if (b && !(back && redo.has(nb)) && clear(a.pos, b.pos)) { a.links.push(b); b.links.push(a); }
      }
    }
    nodes.length = 0; for (const c of cells) if (c) nodes.push(c);
    buildMs = performance.now() - started;
  }
  function build(rects) { for (const batch of buildSteps(rects)) { /* Local collision updates stay immediate. */ } }
  function snapshot() { return nodes.map(c => ({ id: c.id, pos: c.pos.toArray(), on: c.on, links: c.links.map(b => b.id) })); }
  function restore(rows) {
    invalidateSegments();
    cells.length = nx * nz; cells.fill(undefined); nodes.length = 0;
    for (const r of rows) { const c = { id: r.id, pos: new THREE.Vector3(...r.pos), on: r.on, links: r.links }; cells[c.id] = c; nodes.push(c); }
    for (const c of nodes) c.links = c.links.map(id => cells[id]);
  }
  if (seed) restore(seed); else await bakeSteps(buildSteps());
  function nearest(pos, connect = true, occupied, pass = clear) {
    let best = null, distance = connect ? (step * 3) ** 2 : Infinity;
    for (const c of nodes) { const d = (c.pos.x - pos.x) ** 2 + (c.pos.z - pos.z) ** 2;
      if (d < distance && !occupied?.has(c) && (!connect || pass(pos, c.pos))) { best = c; distance = d; } }
    return best;
  }
  // A graph edge, its shortcuts and the final off-grid step all keep the same clearance around live bodies/chairs.
  // A little margin above the graph's 20 cm radius also covers the body's slightly wider skirt collision radius.
  const personalGap = 2 * radius + 0.04 / m;
  const obstacles = p => ({ others: p ? actors.filter(q => q !== p && q !== p.inter?.other && (q.wrap.visible || q.isPlayer)) : [],
    chairs: p ? chairsBut(p).filter(ch => ch !== p.nav?.exitChair) : [] });
  function freeSegment(a, b, { others, chairs }) {
    const dx = b.x - a.x, dz = b.z - a.z, len2 = dx * dx + dz * dz;
    for (const q of others) {
      const x = a.x - q.wrap.position.x, z = a.z - q.wrap.position.z;
      const t = len2 ? Math.max(0, Math.min(1, -(x * dx + z * dz) / len2)) : 0;
      if (Math.hypot(x + dx * t, z + dz * t) < personalGap) {
        if (t === 0 && len2 && x * dx + z * dz >= 0) continue; // Leaving an existing overlap is allowed.
        return false;
      }
    }
    for (const ch of chairs) {
      const f = ch.userData.foot; if (!f) continue;
      const rx = a.x - Math.max(f.min.x, Math.min(f.max.x, a.x)), rz = a.z - Math.max(f.min.y, Math.min(f.max.y, a.z));
      // Up from a seat, her feet can already be inside its clearance margin, but not inside the chair itself.
      if (rx * rx + rz * rz > 1e-9 && Math.hypot(rx, rz) < radius && rx * dx + rz * dz >= 0 && len2) continue;
      let lo = 0, hi = 1;
      for (const [start, delta, min, max] of [[a.x, dx, f.min.x - radius, f.max.x + radius], [a.z, dz, f.min.y - radius, f.max.y + radius]]) {
        if (Math.abs(delta) < 1e-9) { if (start < min || start > max) { hi = -1; break; } }
        else { const t0 = (min - start) / delta, t1 = (max - start) / delta; lo = Math.max(lo, Math.min(t0, t1)); hi = Math.min(hi, Math.max(t0, t1)); }
      }
      if (lo <= hi) return false;
    }
    return true;
  }
  function clearFor(a, b, p) { return clear(a, b) && freeSegment(a, b, obstacles(p)); }
  function route(from, to, kind, p) {
    const obs = obstacles(p), pass = (a, b) => clear(a, b) && freeSegment(a, b, obs);
    if (to && !surface(to.x, to.z)) return [];
    const occupied = new Set(nodes.filter(c => !freeSegment(c.pos, c.pos, obs)));
    const start = nearest(from, true, occupied, pass), end = to && nearest(to, true, occupied, pass);
    if (!start || (to && (!end || !pass(end.pos, to)))) return [];
    const parents = new Map([[start, null]]), queue = [start];
    for (let i = 0; i < queue.length; i++) {
      const c = queue[i]; if (c === end) break;
      for (const b of c.links) if (!parents.has(b) && !occupied.has(b) && freeSegment(c.pos, b.pos, obs)) { parents.set(b, c); queue.push(b); }
    }
    const reachable = queue.filter(c => c.pos.distanceTo(from) > 1 / m), preferred = reachable.filter(c => c.on === kind);
    const choices = preferred.length ? preferred : reachable;
    let c = end || choices[Math.floor(Math.random() * choices.length)];
    if (!c || !parents.has(c)) return [];
    const path = [];
    while (c) { path.push(c.pos); c = parents.get(c); }
    path.reverse(); if (to) path.push(to.clone().setY(surface(to.x, to.z).y));
    // Collapse straight grid runs; every retained segment consists of already checked edges.
    const out = [];
    for (let i = 0; i < path.length; i++) {
      const a = path[i - 1], b = path[i], c = path[i + 1];
      if (a && c && ((a.x === b.x && b.x === c.x) || (a.z === b.z && b.z === c.z))) continue;
      out.push(b.clone());
    }
    // (11-08, user: "寻路路径Z字型": the grid only steps along x or z, so a way across the yard was a staircase. From each
    //  point she now goes straight to the farthest later point she can walk to in a line -- checked with the same fine
    //  query as every edge. The reach doubles (2, 4, 8, ... points ahead, at most SHORTCUT) and stops at the first that is
    //  not clear, so a check costs about twice the way it finds, and a crowded spot gives up early. Measured farthest-first:
    //  up to ~190 ms for one route on the decks, a visible stall.)
    const SHORTCUT = 32, straight = out.length ? [out[0]] : [];
    for (let i = 0; i < out.length - 1;) {
      let best = i + 1;
      for (let reach = 2; ; reach *= 2) {
        const j = Math.min(out.length - 1, i + reach, i + SHORTCUT);
        if (j <= best || !pass(out[i], out[j])) break;
        best = j;
        if (j === out.length - 1 || reach >= SHORTCUT) break;
      }
      straight.push(out[best]); i = best;
    }
    return straight;
  }
  // Walking and roaming share one search per document animation frame, including timer-driven steps.
  // FIFO keeps actor order from starving anyone; the timeline avoids depending on RAF callback order.
  // Keep route() synchronous for command reachability checks; null here means waiting, [] means no route.
  const routeWaiting = new Map();
  let routeUsed = false, routeFrame;
  function routeFor(from, to, kind, p) {
    const frame = document.timeline.currentTime;
    if (frame !== routeFrame) {
      // A member who stopped requesting must not hold the queue head forever.
      for (const [q, last] of routeWaiting) if (last !== routeFrame) routeWaiting.delete(q);
      routeFrame = frame; routeUsed = false;
    }
    routeWaiting.set(p, frame);
    if (routeUsed || routeWaiting.keys().next().value !== p) return null;
    routeWaiting.delete(p); routeUsed = true;
    return route(from, to, kind, p);
  }
  function roam(p, speed, dt) {
    const R = p.roam, pos = p.wrap.position;
    if (speed <= 0 || dt <= 0) return;
    if (R.retry > 0) { R.retry -= dt; return; }
    if (!R.path.length) {
      // Visit different reachable surfaces; a missing/blocked surface simply gives way to the next one.
      const kinds = ['grass', 'bridge', 'deck', 'house', 'stones'];
      const path = routeFor(pos, null, kinds[R.next % kinds.length], p);
      if (path === null) return;
      R.path = path; R.next++;
      if (!R.path.length) { R.retry = 1; return; }
    }
    const goal = R.path[0]; if (!goal) return;
    const dx = goal.x - pos.x, dz = goal.z - pos.z, len = Math.hypot(dx, dz);
    if (len < 0.01) { R.path.shift(); return; }
    const k = Math.min(len, speed * Math.min(dt, 0.05)) / len, next = pos.clone().add(new THREE.Vector3(dx * k, 0, dz * k));
    // People/chairs are dynamic: wait on a narrow bridge, never push someone into the water.
    const blocked = actors.some(q => q !== p && (q.wrap.visible || q.isPlayer) && Math.hypot(next.x - q.wrap.position.x, next.z - q.wrap.position.z) < 2 * radius &&
      Math.hypot(next.x - q.wrap.position.x, next.z - q.wrap.position.z) < Math.hypot(pos.x - q.wrap.position.x, pos.z - q.wrap.position.z)) ||
      chairsBut(p).some(ch => { const f = ch.userData.foot; return f && next.x > f.min.x - radius && next.x < f.max.x + radius && next.z > f.min.y - radius && next.z < f.max.y + radius; });
    if (blocked) {
      R.wait = (R.wait || 0) + dt;
      if (R.wait > 1.5) { R.path = []; R.wait = 0; R.retry = 0.35; } // choose somewhere else, allowing an oncoming person to pass
      return;
    }
    R.wait = 0;
    if (!clear(pos, next)) { R.path = []; R.retry = 0.35; return; }
    next.y = surface(next.x, next.z).y; pos.copy(next);
    p.wrap.rotation.y = angLerp(p.wrap.rotation.y, Math.atan2(dx, dz) - Math.atan2(p.rig.facing.x || 0, p.rig.facing.z), Math.min(1, dt * 4));
    if (k === 1) R.path.shift();
  }
  // A small repeatable check for the graph, independent of animation and rendering.
  function check() {
    const failures = [];
    if (nodes.length && nearest(nodes[0].pos, true, new Set([nodes[0]])) === nodes[0]) failures.push('occupied start');
    for (const a of nodes) {
      if (!surface(a.pos.x, a.pos.z)) failures.push('blocked cell ' + a.id);
      for (const b of a.links) if (a.id < b.id && !clear(a.pos, b.pos)) failures.push('blocked edge ' + a.id + ':' + b.id);
    }
    return { ok: !failures.length, cells: nodes.length, failures };
  }
  return { snapshot, restore, surface, clear, clearFor, nearest, route, routeFor, roam, check, nodes, radius, rebuild: build,
    invalidateSegments, get revision() { return revision; }, get buildMs() { return buildMs; } };
}
