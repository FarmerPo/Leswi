// G2: deterministic walking, collision and seat-action progress, moved from dyn.html.
// No browser, renderer, clock or world import: the page supplies its existing state and math.
export const BODY_R = 6;   // (4.5 first: passing, two heads and skirts still touched -- the skirts are wider than the body)
export function makeYardSim({ THREE, CHAIR, FURN, people, actors, YARD_NAV, WORLD_BUILT,
  MOTIONS, WALKBASE, libSpeed, angLerp, releasePair, qt, smoothK, play, fetchStep, yardCommands,
  metersPerUnit = 1.6 / 46.96566, walkBlocked }) {
// (a step toward a place, round any furniture in the way: if the straight line goes through one, she heads for the corner
//  of it that makes the way shortest -- looked at again every step, so she goes round it corner by corner)
function segHitsBox(a, b, mn, mx) {        // (2D, x/z: does the segment a->b cross the box?)
  let t0 = 0, t1 = 1; const d = [b.x - a.x, b.z - a.z], o = [a.x, a.z], lo = [mn.x, mn.y], hi = [mx.x, mx.y];
  for (let i = 0; i < 2; i++) { if (Math.abs(d[i]) < 1e-9) { if (o[i] < lo[i] || o[i] > hi[i]) return false; continue; }
    let u = (lo[i] - o[i]) / d[i], v = (hi[i] - o[i]) / d[i]; if (u > v) [u, v] = [v, u]; t0 = Math.max(t0, u); t1 = Math.min(t1, v); if (t0 > t1) return false; }
  return true;
}
// (11-05, user: "the chairs aren't in the way-finding yet, are they?" -- they weren't: people walked through them, and the
//  chairs left standing by the round, through those walking it. A chair now says where it stands on the floor: a box
//  round its turned seat, for finding the way round it; its own rectangle, for keeping out of it. Whoever is sitting
//  in it, or going to, doesn't count it.)
function chairFoot(ch) {
  const C = CHAIR, z0 = C.behind, pts = [[-C.w / 2, z0 - C.d / 2], [C.w / 2, z0 - C.d / 2], [-C.w / 2, z0 + C.d / 2], [C.w / 2, z0 + C.d / 2]].map(([x, z]) => ch.localToWorld(new THREE.Vector3(x, 0, z)));
  ch.userData.foot = { min: new THREE.Vector2(Math.min(...pts.map(v => v.x)), Math.min(...pts.map(v => v.z))), max: new THREE.Vector2(Math.max(...pts.map(v => v.x)), Math.max(...pts.map(v => v.z))) };
  ch.userData.rect = { x0: -C.w / 2, x1: C.w / 2, z0: z0 - C.d / 2, z1: z0 + C.d / 2 };
}
const chairsBut = (p) => people.filter(q => q.chair && q.chair.userData.own && q.chair.parent && !(q === p && p.nav && p.nav.act && !p.nav.kind)).map(q => q.chair);
function segEntry(a, b, mn, mx) {        // (2D: where along a->b (0..1) it first enters the box; -1 if it doesn't)
  let t0 = 0, t1 = 1; const d = [b.x - a.x, b.z - a.z], o = [a.x, a.z], lo = [mn.x, mn.y], hi = [mx.x, mx.y];
  for (let i = 0; i < 2; i++) { if (Math.abs(d[i]) < 1e-9) { if (o[i] < lo[i] || o[i] > hi[i]) return -1; continue; }
    let u = (lo[i] - o[i]) / d[i], v = (hi[i] - o[i]) / d[i]; if (u > v) [u, v] = [v, u]; t0 = Math.max(t0, u); t1 = Math.min(t1, v); if (t0 > t1) return -1; }
  return t0;
}
function wayTo(pos, target, p) {
  const M0 = 3.2;                         // (her own half-width, and a little room)
  // (round 5: behind the sofa, going to the shelf, she went for the shelf's corner -- the first thing in the list in her
  //  way -- straight through the sofa, and was put back out of it, again and again. The thing she would meet first is
  //  the one to go round first.)
  let F = null, mn = null, mx = null, tBest = 2;
  for (const G of p ? FURN.concat(chairsBut(p).map(ch => ch.userData.foot)) : FURN) {
    // (a place right at a thing's edge -- a sofa seat -- is inside that room: going there, the room round it shrinks to fit)
    // (round 4 of people with people: and starting right at its edge -- just up from the sofa -- the room shrinks too;
    //  else she counted as inside it, found no corner to go by, went at it straight and was put back, to and fro)
    const gap = Math.max(G.min.x - target.x, target.x - G.max.x, G.min.y - target.z, target.z - G.max.y);
    // (round 6: her place on the round fell inside the box round someone's chair -- going there, every way "went
    //  through" it and she circled its corner. Going to a place inside a thing's box, that thing isn't gone round.)
    if (gap < 0) continue;
    const gapP = Math.max(G.min.x - pos.x, pos.x - G.max.x, G.min.y - pos.z, pos.z - G.max.y), M = Math.max(0, Math.min(M0, gap - 0.4, gapP - 0.4));
    const a = new THREE.Vector2(G.min.x - M, G.min.y - M), b = new THREE.Vector2(G.max.x + M, G.max.y + M), te = segEntry(pos, target, a, b);
    if (te >= 0 && te < tBest) { tBest = te; F = G; mn = a; mx = b; } }
  if (F) {
    // (round 2: one of them went to and fro at a corner -- a corner whose way on to the target still went through the box
    //  was counted as if it didn't. Now the way on from a corner is counted round the box too, by one more corner.)
    let best = null, bl = 1e9; const e = 0.6, C = [];
    for (const cx of [mn.x - e, mx.x + e]) for (const cz of [mn.y - e, mx.y + e]) C.push(new THREE.Vector3(cx, 0, cz));
    const on = (c) => segHitsBox(c, target, mn, mx) ? Math.min(...C.filter(c2 => c2 !== c && !segHitsBox(c, c2, mn, mx) && !segHitsBox(c2, target, mn, mx))
      .map(c2 => c.distanceTo(c2) + c2.distanceTo(target)), 1e8) : c.distanceTo(target);
    for (const c of C) { if (c.distanceTo(pos) < 0.3 || segHitsBox(pos, c, mn, mx)) continue;
      const l = c.distanceTo(pos) + on(c); if (l < bl) { bl = l; best = c; } }
    if (best) return best; }
  return target;
}
function walkStep(p, N, target, dt) {      // (true once she is there)
  if (N.walkFailed) return false;
  // Measure displacement, not distance to the destination: a detour may lead away from it.
  if (!N.walkFrom || N.walkPhase !== N.phase || Math.hypot(N.pos.x - N.walkFrom.x, N.pos.z - N.walkFrom.z) * metersPerUnit >= 0.5
      || Math.hypot(N.pos.x - target.x, N.pos.z - target.z) < 0.12) {
    (N.walkFrom ||= N.pos.clone()).copy(N.pos); N.walkClock = 0; N.walkPhase = N.phase;
  } else N.walkClock += Math.min(dt, 0.1);
  if (N.walkClock >= 5) {
    N.walkFailed = true;
    p.wrap.position.copy(N.pos); p.wrap.rotation.y = N.yaw;
    if (p.inter) { releasePair(p, qt(p)); p.inter = null; }
    if (N.seat?.userData.by === p) N.seat.userData.by = null;
    if (N.book?.userData.by === p && p.held !== N.book) N.book.userData.by = null;
    if (N.spot?.by === p) N.spot.by = null;
    if (p.chair?.userData.own) p.chair.removeFromParent();
    p.chair = null; p.nav = null; p.pendingAct = undefined; p.flowerWait = false; p.stay = true;
    if (p.roam) p.roam.path = [];
    if (p.manual) { p.manual.pos.copy(N.pos); p.manual.yaw = N.yaw; p.manual.walking = false; }
    walkBlocked?.(p, N, '连续 5 秒移动不到半米，可能被人或家具挡住了，已停止走路。');
    return false;
  }
  const v = libSpeed(p.rig, MOTIONS[WALKBASE].clip, MOTIONS[WALKBASE].lib, MOTIONS[WALKBASE].rate);
  if (YARD_NAV) {
    const d = target.clone().sub(N.pos).setY(0), len = d.length();
    let goal = target;
    const clear = (a, b) => YARD_NAV.clearFor ? YARD_NAV.clearFor(a, b, p) : YARD_NAV.clear(a, b);
    N.pathRetry = Math.max(0, (N.pathRetry || 0) - dt);
    N.targetWait = Math.max(0, (N.targetWait || 0) - dt);
    const changed = !N.checkedTarget || N.checkedTarget.distanceToSquared(target) > 1e-12 || N.checkedRevision !== YARD_NAV.revision;
    // A long sightline is only for choosing a shortcut, not for validating the
    // current step. Recheck it every 0.3 s; new targets/maps take effect at once.
    // A person leaving an occupied endpoint can be noticed by a cheap point query.
    const reopened = !N.targetClear && !N.path?.length && N.targetOpen === false && clear(target, target);
    if (changed || N.targetWait <= 1e-9 || reopened) {
      N.targetClear = clear(N.pos, target); N.targetOpen = N.targetClear || clear(target, target);
      (N.checkedTarget ||= target.clone()).copy(target); N.checkedRevision = YARD_NAV.revision; N.targetWait = 0.3;
    }
    if (!N.targetClear) {
      if (N.path?.length && !clear(N.pos, N.path[0])) { N.path = []; N.pathRetry = Math.max(N.pathRetry, 0.35); }
      if (!N.pathTarget || N.pathTarget.distanceToSquared(target) > 1) N.path = [];
      if (!N.path?.length && !N.pathRetry) {
        const path = (YARD_NAV.routeFor || YARD_NAV.route)(N.pos, target, undefined, p);
        if (path === null) return false;
        N.path = path; N.pathTarget = target.clone(); N.pathRetry = 0.35;
        if (!path.length && p.inter) releasePair(p, qt(p));
      }
      if (!N.path?.length) return false;
      goal = N.path[0]; d.copy(goal).sub(N.pos).setY(0);
    } else { N.path = []; }
    const distance = d.length();
    const next = N.pos.clone().addScaledVector(d, distance ? Math.min(1, v * Math.min(dt, 0.05) / distance) : 0);
    if (actors.some(q => q !== p && q !== p.inter?.other && (q.wrap.visible || q.isPlayer) && Math.hypot(next.x - q.wrap.position.x, next.z - q.wrap.position.z) < 2 * BODY_R
      && Math.hypot(next.x - q.wrap.position.x, next.z - q.wrap.position.z) < Math.hypot(N.pos.x - q.wrap.position.x, N.pos.z - q.wrap.position.z))) { N.path = []; N.pathRetry = Math.max(N.pathRetry, 0.35); return false; }
    const floor = YARD_NAV.surface(next.x, next.z);
    if (!floor || !clear(N.pos, next)) { N.path = []; N.pathRetry = Math.max(N.pathRetry, 0.35); return false; }
    next.y = floor.y; N.pos.copy(next);
    if (N.path?.length && N.pos.distanceTo(N.path[0]) < 0.12) { N.path.shift(); N.targetWait = 0; }
    if (len > 0.01) N.yaw = angLerp(N.yaw, Math.atan2(-d.x, -d.z), Math.min(1, dt * 4));
    return len < 0.12;
  }
  const goal = wayTo(N.pos, target, p), d = new THREE.Vector3().subVectors(goal, N.pos); d.y = 0; const L = d.length();
  const Lt = Math.hypot(target.x - N.pos.x, target.z - N.pos.z), ease = Math.max(0.3, Math.min(1, Lt / 2));
  if (Lt < 0.12) { N.pos.copy(target); N.pos.y = WORLD_BUILT ? WORLD_BUILT.standAt(target.x, target.z, BODY_R).y : 0; return true; }
  d.normalize();
  // (11-05, user: "people colliding with people" -- someone in her way, a little ahead, and not past where she is going:
  //  she bears off to the side away from them, more the nearer they are, and is straight again once past)
  const steer = new THREE.Vector3(), minD = 2 * BODY_R + 1, LOOK = 18;   // (round 2: 14 and 1.5 -- two going to the sofa still came within 5)
  for (const q of people) { if (q === p || !q.wrap.visible) continue;
    const rel = new THREE.Vector3(q.wrap.position.x - N.pos.x, 0, q.wrap.position.z - N.pos.z), along = rel.dot(d);
    if (along <= 0 || along > LOOK || along > Lt) continue;
    const lat = rel.addScaledVector(d, -along), ll = lat.length(); if (ll >= minD) continue;
    const side = ll > 1e-3 ? lat.multiplyScalar(-1 / ll) : new THREE.Vector3(-d.z, 0, d.x);
    steer.addScaledVector(side, (minD - ll) / minD * (1 - along / LOOK)); }
  // (round 3: two met head-on in a narrow way and held each other there for good. If she has hardly got on for a while
  //  she gives way: a step to her own right for a moment -- both doing so, they pass, as people do)
  N.wClock = (N.wClock || 0) + dt;
  if (N.wClock > 1.2) { const moved = N.wFrom ? Math.hypot(N.pos.x - N.wFrom.x, N.pos.z - N.wFrom.z) : 9;
    if (moved < 1.0 && Lt > 2) N.yieldT = 1.0; N.wFrom = N.pos.clone(); N.wClock = 0; }
  if (N.yieldT > 0) { N.yieldT -= dt; steer.add(new THREE.Vector3(-d.z, 0, d.x).multiplyScalar(1.2)); }   // (her right, facing along d)
  d.addScaledVector(steer, 3).normalize();
  // (round 6, user: "still twitching" -- walking past someone stopped, she stepped into her room and was pushed back out,
  //  every other frame: her body shook ~0.2 a frame and her hair with it. Now, inside someone's room (or a chair's), the
  //  part of her step that goes toward them is taken out: she slides along, and the push is only a last resort.)
  for (const q of people) { if (q === p || !q.wrap.visible) continue;
    const rx = q.wrap.position.x - N.pos.x, rz = q.wrap.position.z - N.pos.z, dd = Math.hypot(rx, rz);
    if (dd >= 2 * BODY_R + 0.5 || dd < 1e-3 || Math.hypot(target.x - q.wrap.position.x, target.z - q.wrap.position.z) < 2 * BODY_R + 1) continue;
    const ux = rx / dd, uz = rz / dd, into = d.x * ux + d.z * uz; if (into > 0) { d.x -= ux * into; d.z -= uz * into; } }
  if (d.lengthSq() < 1e-6) d.set(-steer.z || 0.001, 0, steer.x || 0); d.normalize();
  // (round 7: at a corner of the way round a piece of furniture she turned 100° and more in one frame -- her body jerked
  //  and her hair with it. The way she walks now turns toward where she should go at most ~200° a second: corners
  //  become short curves. Close to the end she may turn freely, to arrive where she should.)
  if (N.wdir && Lt > 2) { const cur = Math.atan2(N.wdir.x, N.wdir.z), want = Math.atan2(d.x, d.z), lim = 3.5 * dt;
    const da = Math.atan2(Math.sin(want - cur), Math.cos(want - cur)), a = cur + Math.max(-lim, Math.min(lim, da)); d.set(Math.sin(a), 0, Math.cos(a)); }
  N.wdir = d.clone();
  N.pos.addScaledVector(d, Math.min(L, v * ease * dt));
  if (WORLD_BUILT) N.pos.y = WORLD_BUILT.standAt(N.pos.x, N.pos.z, BODY_R).y;
  N.yaw = angLerp(N.yaw, Math.atan2(-d.x, -d.z), Math.min(1, dt * 4));
  return false;
}
// ---- (11-05, user: "people colliding with people") no two stand in one place. Each has a little room round her (BODY_R,
// about her body and the skirt's fall at the knee); a pair closer than that is moved apart -- whoever is sitting, or
// stopped for an action, or turning or reaching at a place, stays put, and the one walking gives way. Walking her round,
// she steps aside of whoever stands on it (round them, not back into them), and drifts back onto the round when past.
// Just arriving at her own place she isn't pushed off it (places at a shelf can be a little closer than that).
function holdsStill(q) {
  if (q.inter && q.inter.stop) return true;                     // (asked to do something together: she stops where she is)
  const N = q.nav; if (N) return !!N.listening || !(N.phase === 'walk' || N.phase === 'walk2');
  const A = q.rig.layers.act; return !!(A && (A.m.skirtFree || A.m.chair || (A.m.kind === 'lib' && A.m.mask !== 'upper')));
}
// ---- (round 5, user: "still twitching" and "the chair feels like it knocks people aside") on the round, being pushed
// once she was in the way and then easing back -- pushed again, eased again -- kept someone standing near a seated one
// rocking (her hair with her), and someone walking was shoved aside at a chair, up to a step a frame. On the round now
// she changes lane instead, like a car: she looks along her way (~26 ahead), and for whoever is stopped there, or a
// chair, she works out how far in (or out) she must be to pass, the nearer the more; and her lane moves toward that
// smoothly. Standing on the round, the same gives her one place to stand, still.
function laneWant(p, R) {
  const a = p.ang, rd = new THREE.Vector3(Math.sin(a), 0, Math.cos(a)), tg = new THREE.Vector3(Math.cos(a), 0, -Math.sin(a)), c0 = rd.clone().multiplyScalar(R);
  let inW = 0, outW = 0;
  const need = (wx, wz, clear) => { const rx = wx - c0.x, rz = wz - c0.z, along = rx * tg.x + rz * tg.z, radial = rx * rd.x + rz * rd.z;
    if (along < -clear || along > 26) return;
    const w = along <= 6 ? 1 : 1 - (along - 6) / 20;
    // (which side to pass: the one nearer the lane she is in -- round 6 of people with people: chosen by which side of the
    //  line it stood, someone right on it flipped the choice mid-pass and she crossed through her)
    const inL = radial - clear, outL = radial + clear, cur = p.lane || 0;
    if (Math.abs(inL - cur) <= Math.abs(outL - cur)) { if (inL < 0) inW = Math.min(inW, inL * w); }
    else { if (outL > 0) outW = Math.max(outW, outL * w); } };
  // (catching up her place, she passes those walking the round more slowly ahead of her the same way)
  for (const q of people) { if (q === p || !q.wrap.visible || !(holdsStill(q) || p.catchAng !== undefined)) continue; need(q.wrap.position.x, q.wrap.position.z, 2 * BODY_R); }
  for (const ch of chairsBut(p)) { const c = ch.localToWorld(new THREE.Vector3(0, 0, CHAIR.behind)); need(c.x, c.z, 9.5); }
  return -inW >= outW ? inW : outW;
}
function keepApart(p, dt) {
  const pos = p.wrap.position, N = p.nav; p.dodge = p.dodge || new THREE.Vector3(); p.dodge.set(0, 0, 0);
  if (!N || YARD_NAV) return;                                     // (on the round: her lane does it -- see laneWant)
  p.nearD = p.nearD || new Map();
  // (where she is allowed to be as close as she is: standing still, or arriving at her own place)
  const record = () => { for (const q of people) { if (q === p) continue; const qp = q.wrap.position, dd = Math.hypot(pos.x - qp.x, pos.z - qp.z);
    if (dd < 2 * BODY_R) p.nearD.set(q, Math.min(p.nearD.get(q) ?? dd, dd)); } };
  if (holdsStill(p)) { record(); return; }
  const goal = N && (N.phase === 'walk' ? N.stand : N.phase === 'walk2' ? N.back : null);
  if (goal && Math.hypot(goal.x - pos.x, goal.z - pos.z) < 1.5) { record(); return; }
  let pushed = false;
  for (const q of people) { if (q === p || !q.wrap.visible) continue;
    const qp = q.wrap.position, dx = pos.x - qp.x, dz = pos.z - qp.z, dd = Math.hypot(dx, dz), minD = 2 * BODY_R;
    if (dd >= minD) continue;
    // (round 2: three got stuck on the way to the shelf -- two walking ones pushed each other exactly as much as they
    //  walked; and a place at the shelf next to someone already there could not be reached. Two on their way to places
    //  only bear off each other (walkStep), never push; and where she is going may be right beside someone.)
    if (goal && Math.hypot(goal.x - qp.x, goal.z - qp.z) < minD + 1) { p.nearD.set(q, Math.min(p.nearD.get(q) ?? dd, dd)); continue; }
    // (two walking: only a gentle nudge apart, a fifth of a full push -- not enough to hold either back)
    const both = N && q.nav && !holdsStill(q);
    const dir = dd > 1e-3 ? new THREE.Vector3(dx / dd, 0, dz / dd) : new THREE.Vector3(1, 0, 0);
    if (!N && p.ang !== undefined) {                                // (on the round: aside -- in or out -- not back)
      const tg = new THREE.Vector3(Math.cos(p.ang), 0, -Math.sin(p.ang)), rd = new THREE.Vector3(Math.sin(p.ang), 0, Math.cos(p.ang));
      if (Math.abs(dir.dot(tg)) > 0.6) dir.copy(rd).multiplyScalar(dx * rd.x + dz * rd.z > 0.5 ? 1 : -1); }
    // (round 4: leaving her place at the shelf between two already there, 8 apart each side, she was pushed from both and
    //  bounced several units a frame, once into the shelf. Two already closer than her room only mayn't come closer still
    //  -- going away is free -- and no push is more than a walking step in a frame)
    let allow = p.nearD.get(q) ?? minD; if (dd > allow) allow = Math.min(minD, dd);   // (moved away: not back closer than that)
    p.nearD.set(q, allow);
    if (dd >= allow) continue;
    const need = Math.min((allow - dd) * (both ? 0.1 : holdsStill(q) ? 0.25 : 0.12), 0.1);   // (round 6: gentle -- the step itself already slides along)
    const c = dir.multiplyScalar(need);
    pos.add(c); if (N) N.pos.add(c); else p.dodge.add(c); pushed = true; }
  // (round 3: bearing off someone, one walked into the sofa's footprint -- and from inside it the way round it fails, so
  //  she went straight through. Inside a piece of furniture she is put back out by its nearest side, a step a frame.)
  for (const F of FURN) {
    if (pos.x <= F.min.x || pos.x >= F.max.x || pos.z <= F.min.y || pos.z >= F.max.y) continue;
    const o = [[pos.x - F.min.x, -1, 0], [F.max.x - pos.x, 1, 0], [pos.z - F.min.y, 0, -1], [F.max.y - pos.z, 0, 1]].sort((u, v) => u[0] - v[0])[0];
    const c = new THREE.Vector3(o[1], 0, o[2]).multiplyScalar(Math.min(o[0] + 0.05, 0.3)); pos.add(c); if (N) N.pos.add(c); else p.dodge.add(c); pushed = true; }
  // (and out of the chairs standing about -- her body kept ~3.5 from a chair's seat, stepping aside of it on the round)
  for (const ch of chairsBut(p)) { const Rc = ch.userData.rect; if (!Rc) continue;
    const L = ch.worldToLocal(pos.clone()), cx = Math.max(Rc.x0, Math.min(Rc.x1, L.x)), cz = Math.max(Rc.z0, Math.min(Rc.z1, L.z));
    const lx = L.x - cx, lz = L.z - cz, dd = Math.hypot(lx, lz), room = 3.5; if (dd >= room) continue;
    // (round 2: going back to her place on the round, right by a chair, the chair kept her off it for good: a chair
    //  beside where she is going doesn't push her)
    if (goal) { const G = ch.worldToLocal(goal.clone()); if (Math.hypot(G.x - Math.max(Rc.x0, Math.min(Rc.x1, G.x)), G.z - Math.max(Rc.z0, Math.min(Rc.z1, G.z))) < room + 1) continue; }
    const near = ch.localToWorld(new THREE.Vector3(cx, 0, cz)), dir = ch.localToWorld(new THREE.Vector3(cx + (dd > 1e-3 ? lx / dd : 0), 0, cz + (dd > 1e-3 ? lz / dd : -1))).sub(near); dir.y = 0; dir.normalize();
    if (!N && p.ang !== undefined) { const tg = new THREE.Vector3(Math.cos(p.ang), 0, -Math.sin(p.ang)), rd = new THREE.Vector3(Math.sin(p.ang), 0, Math.cos(p.ang));
      if (Math.abs(dir.dot(tg)) > 0.6) dir.copy(rd).multiplyScalar(-1); }      // (the chairs stand outside the round: aside inward)
    const c = dir.multiplyScalar(Math.min(room - dd, 0.3)); pos.add(c); if (N) N.pos.add(c); else p.dodge.add(c); pushed = true; }
  if (p.nearD) for (const [q] of p.nearD) { const qp = q.wrap.position; if (Math.hypot(pos.x - qp.x, pos.z - qp.z) >= 2 * BODY_R) p.nearD.delete(q); }
  if (!N && !pushed) p.dodge.multiplyScalar(Math.exp(-dt * 0.8));   // (back onto the round, slowly, once clear)
}

function navStep(p, t, dt) {              // (returns true while it is moving her about)
  // A stopped walk, new command or desk transfer must not leave a bed reserved forever.
  if (p.bed && p.nav?.lie !== p.bed) {
    if (p.bed.userData.by === p) p.bed.userData.by = null;
    for (const s of p.bed.userData.lieSeats || []) if (s.userData.by === p) s.userData.by = null;
    if (p.chair?.userData.lie === p.bed) p.chair = null;
    p.bed = null;
  }
  const N = p.nav; if (!N) return false;
  if (N.kind === 'fetch') return fetchStep(p, t, dt);
  if (N.kind === 'cmd') return yardCommands.navStep(p, t, dt);   // (going where she chose at home: yard_commands.js)
  if (N.phase === 'walk') {
    const d = new THREE.Vector3().subVectors(N.stand, N.pos); d.y = 0; const L = d.length();
    // (round 2, user: "why so fast -- it speeds up all at once, then sits": she sets off gently (~0.8 s to her walking
    //  pace), slows down over the last 4 units, and turns and sits slower too)
    // (only easing to a stop over the last 2 units; round the shelf and the table if they are in the way)
    // (a real seat's standing point may be just off the walking cells, at the chair: she walks to the nearest cell (via),
    //  then steps the last bit over, as the user does sitting down)
    // (11-16, GPT's review: that last bit is checked again here, from where she now stands. Since the user's later rule it
    //  is walls only, not people or furniture -- dyn.html lastStepClear. Blocked, she waits at the cell; still blocked
    //  after 5 s, she gives the seat up and does not sit.)
    if (walkStep(p, N, N.via || N.stand, dt)) {
      if (N.via && N.lastStep && !N.lastStep(N.pos)) {
        N.waitAt ??= t;
        if (t - N.waitAt >= 5) {
          if (N.seat?.userData.by === p) N.seat.userData.by = null;
          if (p.chair === N.seat) p.chair = null;
          p.nav = null; p.stay = true; p.wrap.position.copy(N.pos); p.wrap.rotation.y = N.yaw;
          if (p.manual) { p.manual.pos.copy(N.pos); p.manual.yaw = N.yaw; p.manual.walking = false; }
          walkBlocked?.(p, N, N.lie ? '床边最后一步被挡住了，等了 5 秒还过不去，没有躺下。' : '座位前最后一步被挡住了，等了 5 秒还过不去，没有坐。');
          return false;
        }
      } else { N.t0 = t; N.waitAt = null; if (N.via) { N.phase = 'slide'; N.from = N.pos.clone(); } else { N.phase = 'turn'; N.yaw0 = N.yaw; } }
    }
  } else if (N.phase === 'slide') {
    const k = smoothK((t - N.t0) / 0.5); N.pos.lerpVectors(N.from, N.stand, k);
    if (k >= 1) { N.phase = 'turn'; N.t0 = t; N.yaw0 = N.yaw; }
  } else if (N.phase === 'turn') {
    const k = smoothK((t - N.t0) / 1.4); N.yaw = angLerp(N.yaw0, N.face, k);
    if (k >= 1) {
      N.phase = 'sit'; play(p.rig, N.act, MOTIONS, t);
      if (N.act === '躺下' && p.chair?.userData.flat) {
        // A bed is flat; keep the shared sitting/getting-up keys and replace only this body's final pose.
        // (11-09, user: "改成10度会好些吗 正好有枕头". Lying quite flat the chest's limit stood across the look toward the
        //  feet, and the view slid round it; raised 10°, the head lies on the pillow, 11 cm up, and the legs stay flat
        //  on the bed -- 80 back, legs 10 forward of the body. Measured: a diagonal drag no longer slides.)
        const m = p.rig.layers.act.m;
        p.rig.layers.act.m = { ...m, keys: m.keys.map((key, i) => i === m.keys.length - 1 ?
          { ...key, 全身前后: -80, 左腿前: 10, 右腿前: 10, 左膝弯: 0, 右膝弯: 0, 头点: 0 } : key) };
      }
    }
  } else if (N.phase === 'sit') {
    if (N.lie && p.rig.layers.act?.m?.lie) {
      // Same side-to-pillow turn as first-person lying; reverse it before standing at that side.
      const a = p.rig.layers.act, len = a.m.len;
      const tt = a.ending ? Math.max(0, len - (t - a.endAt) * 1.5) : Math.min(len, t - a.t0);
      N.yaw = angLerp(N.face, N.lieFace, smoothK((tt - 2.4) / (len - 2.4)));
    }
    if (N.lie && !p.rig.layers.act) {
      N.lie.userData.by = null; p.chair.userData.by = null; p.chair = null; p.bed = null; p.nav = null; p.stay = true;
      if (p.manual) { p.manual.pos.copy(N.pos); p.manual.yaw = N.face; p.manual.walking = false; }
      p.wrap.position.copy(N.pos); p.wrap.rotation.y = N.face;
      return true;
    }
    // (up from the sofa: the seat is free again, and she walks back to her place on the round)
    if (!p.rig.layers.act && N.away) { N.seat.userData.by = null; p.chair = null; N.kind = 'fetch'; N.phase = 'walk2'; return fetchStep(p, t, dt); }
    if (!p.rig.layers.act) {   // (up from a real seat, or the floor: the seat is free again)
      if (N.seat?.userData.by === p) N.seat.userData.by = null;
      if (N.seat ? p.chair === N.seat : p.chair?.userData.floor) p.chair = null;
      N.phase = 'back'; N.t0 = t; N.yaw0 = N.yaw;
    }
  } else if (N.phase === 'back') {
    const k = smoothK((t - N.t0) / 1.2), home = Math.PI + N.a2 + Math.PI / 2; N.yaw = angLerp(N.yaw0, home, k);
    if (k >= 1) { p.ang = N.a2; p.nav = null; }
  }
  p.wrap.position.copy(N.pos); p.wrap.rotation.y = N.yaw;
  return true;
}
  return { chairFoot, chairsBut, wayTo, walkStep, holdsStill, laneWant, keepApart, navStep };
}
