// Run on dyn.html opened with a token and roster a..d (tests/test_yard_sit_page.py). The backend is faked here: nothing
// reaches Leswi. (11-16, GPT's review of members sitting on real seats, three gaps:)
// 1. the last step from the walking cell to the seat's standing point is checked for walls only (user, 11-16: people
//    and furniture are slid past); blocked when she gets there, she waits, then gives the seat up and does not sit.
// 2. the nearest seats are tried on and on, not only the six nearest.
// 3. saved lying down, she is on the same bed again, already lain down -- no walk, no lying down to watch.
// 4. a bed side's last step follows the seats' rule: walls only (user, 11-16).
// 5. (GPT's review of 4) every walking cell in range of a bed side is tried, not only the six nearest.
// 6. (same) E on a bed oneself slides the last step only: within 1 m, walls checked along all of it.
// 7. (user, 11-16) E on a seat oneself, the same.
import * as THREE from 'three';
import { lieSeats } from './yard_bed.js';

export async function runYardSitMoreChecks() {
  const people = window.__people, C = window.__yardCommands, nav = window.__yardNav, W = window.__world, m = window.__YARD.metersPerUnit;
  const checks = [];
  const check = (name, ok) => { checks.push({ name, ok }); if (!ok) throw Error(name); };
  const fetchBefore = window.fetch, pausedBefore = window.__pause;
  window.fetch = async (url) => {
    const u = new URL(url, location.href), ok = (o) => new Response(JSON.stringify(o), { status: 200 });
    if (u.pathname === '/api/yard/session') return ok({ page: 'S2', timeout: 120 });
    if (u.pathname === '/api/yard/poll') return ok({ commands: [], cancel: [], said: [], told: [], desk: [] });
    return ok({ ok: true });
  };
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  const until = async (what, ok, s = 20) => { for (let i = 0; i < s * 20; i++) { if (ok()) return; await sleep(50); } throw Error('timed out: ' + what); };
  const by = (id) => people.find(p => p.member === id);
  const flat = (a, b) => Math.hypot(a.x - b.x, a.z - b.z) * m;
  const stand = (s) => s.getWorldPosition(new THREE.Vector3());
  const put = (p, at) => { p.nav = null; p.pendingAct = undefined; p.stay = true; if (p.roam) p.roam.path = []; p.wrap.position.copy(at); };
  try {
    C.close(); C.connect(); window.__pause = false;
    await until('session opened', () => C.state().page);
    const seats = W.seats, items = W.props.items, a = by('a'), b = by('b'), c = by('c'), d = by('d');
    const r = nav.radius;
    // everyone out of the way while seats are looked at
    [a, b, c, d].forEach(p => { put(p, nav.nodes[0].pos); p.wrap.visible = false; });
    a.wrap.visible = true;

    // 1. a seat whose standing point is off the walking cells: the last step is checked
    let found = null;
    for (const s of seats) {
      if (s.userData.by) continue;
      const cell = nav.nearest(stand(s), false); if (!cell) continue;
      put(a, cell.pos);
      const way = window.__seatWay(a, s);
      if (way?.via) { found = { s, way }; break; }
    }
    check('a seat whose last step leaves the walking cells', !!found);
    const { s, way } = found, own = items.find(i => i.seats?.includes(s));
    check('last step clear with nobody in it', window.__lastStepClear(a, way.via, way.stand, s));
    // (11-16, user: the last step is slid into, people and furniture not checked -- a little brushing is fine.) Someone
    // standing right in it, or a piece moved into it, does not stop it; a wall across it does.
    const mid = way.via.clone().lerp(way.stand, 0.5);
    b.wrap.visible = true; put(b, mid);
    check('someone in the last step does not block it', window.__lastStepClear(a, way.via, way.stand, s));
    check('...and the seat is still offered', !!window.__seatWay(a, s));
    b.wrap.visible = false; put(b, nav.nodes[0].pos);
    const piece = items.find(i => i !== own && !i.noCollision && !i.book && !i.seats?.length && !i.lie && i.bounds[0] < i.bounds[2]);
    const h = r * 0.5, kept = piece.bounds;
    piece.bounds = [mid.x - h, mid.z - h, mid.x + h, mid.z + h];
    let pieceOk;
    try { pieceOk = window.__lastStepClear(a, way.via, way.stand, s); } finally { piece.bounds = kept; }
    check('a piece moved into the last step does not block it: ' + piece.id, pieceOk);
    const standBefore = W.standAt;
    W.standAt = (x, z, rr) => Math.hypot(x - mid.x, z - mid.z) < r ? { ok: false, why: 'wall' } : standBefore(x, z, rr);
    let wallBlocks;
    try { wallBlocks = !window.__lastStepClear(a, way.via, way.stand, s); } finally { W.standAt = standBefore; }
    check('a wall across the last step blocks it', wallBlocks);
    check('...and with the wall gone, the step is clear again', window.__lastStepClear(a, way.via, way.stand, s));
    // the seats at a table -- the long table's dining chairs, the sofa -- can all be taken from their nearest cell
    const atTables = seats.filter(x => /^(dining-chair-\d+|sofa)$/.test(items.find(i => i.seats?.includes(x))?.id));
    const untaken = atTables.filter(x => { const cell = nav.nearest(stand(x), false); if (!cell) return true; put(a, cell.pos); return !window.__seatWay(a, x); })
      .map(x => items.find(i => i.seats?.includes(x))?.id);
    check(`every dining chair and the sofa can be taken (${atTables.length}; not: ${untaken})`, atTables.length >= 9 && !untaken.length);
    const atTable = { st: stand(atTables[0]) };
    put(a, nav.nodes[0].pos);

    // ... and checked again on reaching the cell (yard_sim): blocked there, she waits, then gives up without sitting.
    // (the walk's own arrival keeps a body's width from others, so a body in the step may stop her before the cell:
    //  here the step itself is what says blocked)
    b.wrap.visible = false; put(b, nav.nodes[0].pos);
    let open = false;
    put(a, way.via.clone()); s.userData.by = a; a.chair = s;
    a.nav = { phase: 'walk', act: '坐下', pos: way.via.clone(), yaw: a.wrap.rotation.y, stand: way.stand, via: way.via.clone(),
      face: 0, a2: -1.5 * Math.PI, seat: s, t0: 0, note: '', lastStep: () => open };
    await sleep(1500);
    check('blocked at the cell: she waits there, not stepping in', a.nav?.phase === 'walk' && a.nav.waitAt != null && flat(a.wrap.position, way.via) < 0.05);
    await until('gave up', () => !a.nav, 60);
    check('blocked 5 s: seat given up, not sat', !s.userData.by && a.chair !== s && flat(a.wrap.position, way.via) < 0.05 && a.rig.layers.act?.name !== '坐下');
    // cleared: she steps the last bit and sits
    open = true;
    s.userData.by = a; a.chair = s;
    a.nav = { phase: 'walk', act: '坐下', pos: way.via.clone(), yaw: a.wrap.rotation.y, stand: way.stand, via: way.via.clone(),
      face: 0, a2: -1.5 * Math.PI, seat: s, t0: 0, note: '', lastStep: (from) => open && window.__lastStepClear(a, from || way.via, way.stand, s) };
    await until('sat after clearing', () => a.nav?.phase === 'sit', 10);
    check('clear: she steps over and sits', flat(a.wrap.position, way.stand) < 0.05);
    s.userData.by = null; a.chair = null; put(a, nav.nodes[0].pos);

    // 2. the seats nearest are taken: the next one on is still found (not cut at six)
    // (from beside the seat at a table with the most seats round it)
    put(a, nav.nearest(atTable.st, false).pos);
    const order = seats.map(x => [x, flat(stand(x), a.wrap.position)]).sort((x, y) => x[1] - y[1]).map(x => x[0]);
    const taker = {}, reachable = order.filter(x => window.__seatWay(a, x));
    const lost = order.filter(x => !reachable.includes(x)).map(x => items.find(i => i.seats?.includes(x))?.id);
    check('enough reachable seats to test past six: ' + reachable.length + '/' + seats.length + ' not: ' + lost, reachable.length >= 7);
    const blockedSeats = order.slice(0, order.indexOf(reachable[6]));
    blockedSeats.forEach(x => { x.userData.by = taker; });
    const next = window.__seatNear(a, a.wrap.position, seats, Infinity);
    blockedSeats.forEach(x => { x.userData.by = null; });
    check('seven or more nearer ones taken: the next free reachable one is found', next?.seat === reachable[6]);

    // 3. saved lying down beside a bed: on that bed again, already lain down, from the same side
    put(a, nav.nodes[0].pos);
    const sides = items.filter(i => i.lie).flatMap(i => lieSeats(i.lie.point).map(x => ({ node: i.lie.point, x })))
      .filter(({ x }) => { const w = stand(x); return W.standAt(w.x, w.z, r).ok; });
    check('a bed with a side to stand at', sides.length > 0);
    const { node, x: side } = sides[0], at = stand(side);
    b.wrap.visible = true; put(b, nav.nearest(at, false).pos);
    await sleep(200);
    C.place([{ member: 'b', pos: [at.x, at.z], yaw: 0, stay: true, pose: '躺下', hands: '' }]);
    const L = () => b.rig.layers.act;
    check('saved lying: on the same bed, same side, at once ' + JSON.stringify({ phase: b.nav?.phase, act: L()?.name }),
      b.bed === node && node.userData.by === b && b.chair === side && side.userData.by === b && b.nav?.phase === 'sit'
      && L()?.name === '躺下' && flat(b.wrap.position, at) < 0.05);
    check('saved lying: no fade in', L().w0 === 1);
    if (side.userData.flat) check('saved lying: the flat bed pose is used', L().m.keys.at(-1).全身前后 === -80);
    await sleep(500);
    const yawOf = (o) => new THREE.Euler().setFromQuaternion(o.getWorldQuaternion(new THREE.Quaternion()), 'YXZ').y;
    const dy = Math.abs(Math.atan2(Math.sin(b.wrap.rotation.y - yawOf(side.userData.along)), Math.cos(b.wrap.rotation.y - yawOf(side.userData.along))));
    check('saved lying: turned to the pillow already ' + dy.toFixed(3), dy < 0.05 && flat(b.wrap.position, at) < 0.05);
    check('saved lying: the snapshot keeps it', C.bodies().find(x => x.member === 'b').pose === '躺下');
    // (GPT's 2nd review) the snapshot names the bed and side; opened with that name she goes to that bed, not by place
    const nameOf = (n, x) => items.find(i => i.lie?.point === n).id + '#' + lieSeats(n).indexOf(x);
    check('saved lying: the snapshot names the bed ' + C.bodies().find(x => x.member === 'b').bed, C.bodies().find(x => x.member === 'b').bed === nameOf(node, side));
    // a side already taken by someone else: not put there, she stands
    put(c, nav.nearest(at, false).pos);
    C.place([{ member: 'c', pos: [at.x, at.z], yaw: 0, stay: true, pose: '躺下', hands: '' }]);
    check('the bed taken: the other is not put on it', c.bed !== node && c.nav?.phase !== 'sit');
    const far = sides.find(o => o.node !== node);
    check('another bed to try', !!far);
    // named: on that bed, though the place saved is elsewhere
    d.wrap.visible = true; put(d, nav.nodes[0].pos);
    C.place([{ member: 'd', pos: [d.wrap.position.x, d.wrap.position.z], yaw: 0, stay: true, pose: '躺下', hands: '', bed: nameOf(far.node, far.x) }]);
    check('named bed: on that one, already lain down', d.bed === far.node && d.chair === far.x && d.nav?.phase === 'sit' && flat(d.wrap.position, stand(far.x)) < 0.05);
    // named but no longer there: she stands, not put on whatever bed is at the place saved
    const fat = stand(far.x);
    far.node.userData.by = far.x.userData.by = null; d.bed = d.chair = null; put(d, nav.nearest(fat, false).pos);
    C.place([{ member: 'd', pos: [fat.x, fat.z], yaw: 0, stay: true, pose: '躺下', hands: '', bed: 'room-9-bed#0' }]);
    check('named bed gone: she stands, no other bed taken', !d.bed && d.nav?.phase !== 'sit' && !far.node.userData.by);

    // 4. (11-16, user) a bed side as a seat: furniture or someone at the side does not stop lying down; a wall does.
    //  Going to stand by the bed (no slide) still wants clear floor.
    const { bedSides } = await import('./yard_bed.js');
    [b, c, d].forEach(p => { p.wrap.visible = false; put(p, nav.nodes[0].pos); });
    const freeSide = sides.find(o => !o.node.userData.by && !o.x.userData.by);
    check('a free bed side for the lying checks', !!freeSide);
    const bed4 = freeSide.node, side4 = freeSide.x, at4 = stand(side4);
    put(a, nav.nearest(at4, false).pos);
    const offered = (slide) => bedSides(bed4, a, W, nav, undefined, slide).some(o => o.s === side4);
    check('bed side offered with nothing round it', offered(true) && offered(false));
    const piece4 = items.find(i => !i.noCollision && !i.book && !i.seats?.length && !i.lie && i.bounds[0] < i.bounds[2]), kept4 = piece4.bounds;
    // (the walking cells are not redone here: she starts from the nearest cell still clear of the piece)
    const box4 = [at4.x - r, at4.z - r, at4.x + r, at4.z + r], home4 = a.wrap.position.clone();
    piece4.bounds = box4;
    let withPiece, withPieceGo;
    try {
      put(a, nav.nodes.filter(c => nav.surface(c.pos.x, c.pos.z)).sort((x, y) => flat(x.pos, at4) - flat(y.pos, at4))[0].pos);
      withPiece = offered(true); withPieceGo = offered(false);
    } finally { piece4.bounds = kept4; put(a, home4); }
    check('furniture at the bed side does not stop lying down: ' + piece4.id, withPiece);
    check('...going to stand there still wants clear floor', !withPieceGo);
    b.wrap.visible = true; put(b, at4.clone());
    check('someone at the bed side does not stop lying down', offered(true));
    b.wrap.visible = false; put(b, nav.nodes[0].pos);
    const standBefore4 = W.standAt;
    W.standAt = (x, z, rr) => Math.hypot(x - at4.x, z - at4.z) < r ? { ok: false, why: 'wall' } : standBefore4(x, z, rr);
    let wallSide;
    try { wallSide = offered(true); } finally { W.standAt = standBefore4; }
    check('a wall at the bed side stops it', !wallSide);

    // 5. (GPT's review) every walking cell within the last step is tried, not only the six nearest: with the six
    //  nearest unreachable, a seventh still in range is used.
    put(a, home4);
    const inRange = nav.nodes.filter(c => flat(c.pos, at4) <= 1 && nav.surface(c.pos.x, c.pos.z)).sort((x, y) => flat(x.pos, at4) - flat(y.pos, at4));
    check('seven or more walking cells within 1 m of the bed side: ' + inRange.length, inRange.length >= 7);
    const shut = new Set(inRange.slice(0, 6).map(c => c.pos)), routeBefore = nav.route, clearForBefore = nav.clearFor, clearBefore = nav.clear;
    const cut = (to) => [...shut].some(p => p.distanceTo(to) < 1e-6);
    nav.route = (from, to, ...rest) => cut(to) ? [] : routeBefore.call(nav, from, to, ...rest);
    if (clearForBefore) nav.clearFor = (from, to, p) => !cut(to) && clearForBefore.call(nav, from, to, p);
    nav.clear = (from, to) => !cut(to) && clearBefore.call(nav, from, to);
    let past6;
    try { past6 = bedSides(bed4, a, W, nav, undefined, true).find(o => o.s === side4); }
    finally { nav.route = routeBefore; nav.clear = clearBefore; if (clearForBefore) nav.clearFor = clearForBefore; }
    check('six nearest cells unreachable: a farther one in range is used', !!past6 && !!past6.via && !cut(past6.via) && flat(past6.via, at4) <= 1);

    // 6. (GPT's review) E on a bed oneself: the slide is the last step only -- within 1 m, and walls along all of it.
    const input = window.__yardInput, me = input.position, said = () => document.querySelector('[data-status]')?.textContent || '';
    const meBefore = me.clone(), lieStands = lieSeats(bed4).map(stand);
    const nearCell = inRange.find(c => lieStands.every(w => flat(w, c.pos) >= flat(at4, c.pos)) && flat(c.pos, at4) > 0.1);
    check('a walking cell near the bed side for lying down oneself', !!nearCell);
    try {
      me.copy(nearCell.pos); input.lieDown(bed4);
      check('E within 1 m of the side: lying down starts ' + said(), input.layer === 'seat');
      input.standUp(); check('...and getting up again', input.layer !== 'seat' && !bed4.userData.by);
      const farCell = nav.nodes.filter(c => nav.surface(c.pos.x, c.pos.z) && lieStands.every(w => flat(w, c.pos) > 1.2))
        .sort((x, y) => flat(x.pos, at4) - flat(y.pos, at4))[0];
      me.copy(farCell.pos); input.lieDown(bed4);
      check('E farther than 1 m from every side: no slide there ' + said(), input.layer !== 'seat' && !bed4.userData.by && said().includes('1 米'));
      // a wall across the way to the side (not at either end): not lain down
      me.copy(nearCell.pos);
      const mids = lieStands.map(w => me.clone().lerp(w, 0.5)), thin = 0.03 / m, standBefore6 = W.standAt;
      W.standAt = (x, z, rr) => mids.some(q => Math.hypot(x - q.x, z - q.z) < thin) ? { ok: false, y: 0, why: 'wall' } : standBefore6(x, z, rr);
      try { input.lieDown(bed4); } finally { W.standAt = standBefore6; }
      check('a wall across the slide stops lying down oneself ' + said(), input.layer !== 'seat' && !bed4.userData.by && said().includes('墙'));
    } finally { if (input.layer === 'seat') input.standUp(); me.copy(meBefore); }

    // 7. (11-16, user) E on a seat oneself, as on a bed: within 1 m of where one stands to sit, walls along all of it.
    const seatAt = way.stand, seatFar = nav.nodes.filter(c => nav.surface(c.pos.x, c.pos.z) && flat(c.pos, seatAt) > 1.2)
      .sort((x, y) => flat(x.pos, seatAt) - flat(y.pos, seatAt))[0];
    check('the seat from part 1 is within 1 m of its walking cell: ' + flat(way.via, seatAt).toFixed(2), flat(way.via, seatAt) <= 1);
    try {
      me.copy(way.via); input.sitDown(s);
      check('E within 1 m of the seat: sitting down starts ' + said(), input.layer === 'seat' && s.userData.by);
      input.standUp(); check('...and getting up again', input.layer !== 'seat' && !s.userData.by);
      me.copy(seatFar.pos); input.sitDown(s);
      check('E farther than 1 m from the seat: no slide there ' + said(), input.layer !== 'seat' && !s.userData.by && said().includes('1 米'));
      me.copy(way.via);
      const seatMid = me.clone().lerp(seatAt, 0.5), thin = 0.03 / m, standBefore7 = W.standAt;
      W.standAt = (x, z, rr) => Math.hypot(x - seatMid.x, z - seatMid.z) < thin ? { ok: false, y: 0, why: 'wall' } : standBefore7(x, z, rr);
      try { input.sitDown(s); } finally { W.standAt = standBefore7; }
      check('a wall across the slide stops sitting down oneself ' + said(), input.layer !== 'seat' && !s.userData.by && said().includes('墙'));
    } finally { if (input.layer === 'seat') input.standUp(); me.copy(meBefore); }
    return checks;
  } finally {
    C.close(); window.fetch = fetchBefore; window.__pause = pausedBefore;
    for (const p of people) if (p.member) p.wrap.visible = true;
  }
}
