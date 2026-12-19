// Shared by the small page and a plain JS runtime. No document, timers or WebGL.
import { makeYardSim } from './yard_sim.js';

export function runYardSimChecks(THREE, makeSim = makeYardSim) {
  const checks = [], trace = []; let frames = 0;
  const v = (x = 0, y = 0, z = 0) => new THREE.Vector3(x, y, z);
  const assert = (ok, message) => { if (!ok) throw Error(message); };
  const near = (a, b) => Math.abs(a - b) < 1e-8;
  const test = (name, fn) => { try { fn(); checks.push(name); } catch (e) { throw Error(name + ': ' + e.message); } };
  function fixture(options = {}) {
    const people = [], actors = [], FURN = [], calls = [];
    const CHAIR = { w: 4, d: 6, behind: 1 };
    const MOTIONS = { walk: { clip: {}, lib: {}, rate: 1 } };
    const sim = makeSim({ THREE, CHAIR, FURN, people, actors, YARD_NAV: null, WORLD_BUILT: null,
      MOTIONS, WALKBASE: 'walk', libSpeed: () => 10,
      angLerp: (a, b, k) => a + Math.atan2(Math.sin(b - a), Math.cos(b - a)) * k,
      smoothK: x => { const k = Math.max(0, Math.min(1, x)); return k * k * (3 - 2 * k); },
      releasePair: (p, t) => calls.push(['release', t]), qt: () => 7,
      play: (rig, act, motions, t) => { calls.push(['play', act, t]); rig.layers.act = { m: { keys: [{ a: 1 }, { a: 2 }] } }; },
      fetchStep: (p, t, dt) => { calls.push(['fetch', t, dt]); return 'fetch-result'; },
      yardCommands: { navStep: (p, t, dt) => { calls.push(['cmd', t, dt]); return 'cmd-result'; } }, ...options });
    const person = (x = 0, z = 0) => {
      const wrap = new THREE.Group(); wrap.position.set(x, 0, z);
      const p = { wrap, rig: { layers: { act: null } }, ang: 0 };
      people.push(p); actors.push(p); return p;
    };
    const walking = (p, x = 40, z = 0) => (p.nav = { phase: 'walk', pos: p.wrap.position.clone(), yaw: 0,
      stand: v(x, 0, z), face: 0.9, act: '坐下', a2: 0.4 });
    const chair = (p, x = 0, z = 0, yaw = 0) => {
      const scene = new THREE.Group(), ch = new THREE.Group(); scene.add(ch);
      ch.position.set(x, 0, z); ch.rotation.y = yaw; ch.userData.own = true;
      scene.updateMatrixWorld(true); sim.chairFoot(ch); p.chair = ch; return ch;
    };
    const step = (p, t, dt = 1 / 60) => { frames++; return sim.navStep(p, t, dt); };
    const snap = p => trace.push([p.nav?.phase ?? null, ...p.wrap.position.toArray(), p.wrap.rotation.y]);
    return { sim, people, actors, FURN, calls, person, walking, chair, step, snap };
  }
  const grid = (extra = {}) => ({ clear: () => true, route: () => [], surface: () => ({ y: 2 }), ...extra });

  test('no navigation leaves body untouched', () => {
    const f = fixture(), p = f.person(3, 4); assert(f.step(p, 99) === false && p.wrap.position.equals(v(3, 0, 4)), 'idle moved');
  });
  test('fetch and command stages keep their callbacks and return values', () => {
    const f = fixture(), p = f.person(); p.nav = { kind: 'fetch' };
    assert(f.step(p, 12, 0.2) === 'fetch-result', 'fetch return'); p.nav.kind = 'cmd';
    assert(f.step(p, 13, 0.3) === 'cmd-result', 'command return');
    assert(JSON.stringify(f.calls) === JSON.stringify([['fetch', 12, 0.2], ['cmd', 13, 0.3]]), 'callback arguments');
  });
  test('fast-forward walk, turn, sit, get up and return', () => {
    const f = fixture(), p = f.person(), n = f.walking(p, 8); let t = 0;
    for (let i = 0; i < 1200 && n.phase === 'walk'; i++) { t += 1 / 60; f.step(p, t); }
    assert(n.phase === 'turn' && near(n.pos.x, 8), 'did not arrive'); f.snap(p);
    f.step(p, n.t0 + 0.7); assert(n.phase === 'turn' && !p.rig.layers.act, 'turned too early');
    f.step(p, n.t0 + 1.401); assert(n.phase === 'sit' && f.calls.length === 1, 'sit missing'); f.snap(p);
    f.step(p, 1000); assert(n.phase === 'sit' && f.calls.length === 1, 'replayed sitting');
    p.rig.layers.act = null; f.step(p, 1001); assert(n.phase === 'back', 'did not get up');
    f.step(p, 1001.6); assert(p.nav && n.phase === 'back', 'return too early');
    f.step(p, 1002.21); assert(p.nav === null && near(p.ang, 0.4), 'did not return to round'); f.snap(p);
  });
  test('flat bed only replaces the final lying key', () => {
    const f = fixture(), p = f.person(); p.chair = { userData: { flat: true } };
    p.nav = { phase: 'turn', t0: 0, yaw0: 0, face: 1, yaw: 0, pos: v(), act: '躺下' };
    f.step(p, 2); const keys = p.rig.layers.act.m.keys;
    assert(keys[0].a === 1 && keys[0]['全身前后'] === undefined, 'changed first key');
    assert(keys[1]['全身前后'] === -80 && keys[1]['左腿前'] === 10 && keys[1]['右膝弯'] === 0, 'flat bed pose');
  });
  test('non-flat lying keeps the original motion keys', () => {
    const f = fixture(), p = f.person(); p.chair = { userData: {} };
    p.nav = { phase: 'turn', t0: 0, yaw0: 0, face: 1, yaw: 0, pos: v(), act: '躺下' };
    f.step(p, 2); assert(p.rig.layers.act.m.keys[1]['全身前后'] === undefined, 'changed lounger');
  });
  test('getting up away from round frees the seat and delegates fetch', () => {
    const f = fixture(), p = f.person(); p.chair = {}; const seat = { userData: { by: p } };
    p.nav = { phase: 'sit', away: true, seat };
    assert(f.step(p, 9) === 'fetch-result' && !seat.userData.by && !p.chair, 'seat not freed');
    assert(p.nav.kind === 'fetch' && p.nav.phase === 'walk2', 'wrong returning stage');
  });
  test('legacy walking distance, yaw and floor height', () => {
    const f = fixture({ WORLD_BUILT: { standAt: () => ({ y: 3 }) } }), p = f.person(), n = f.walking(p);
    f.sim.walkStep(p, n, n.stand, 0.1);
    assert(near(n.pos.x, 1) && near(n.pos.y, 3) && near(n.yaw, -Math.PI / 5), 'walking numbers changed');
  });
  test('legacy arrival snaps target onto floor', () => {
    const f = fixture({ WORLD_BUILT: { standAt: () => ({ y: 4 }) } }), p = f.person(), n = f.walking(p, 0.1);
    assert(f.sim.walkStep(p, n, n.stand, 1 / 60) && n.pos.equals(v(0.1, 4, 0)), 'arrival');
  });
  test('legacy furniture detour fast-forwards around a rectangle', () => {
    const f = fixture(), p = f.person(-10), n = f.walking(p, 10);
    f.FURN.push({ min: new THREE.Vector2(-2, -2), max: new THREE.Vector2(2, 2) });
    let arrived = false;
    for (let i = 0; i < 1800 && !arrived; i++) {
      frames++; arrived = f.sim.walkStep(p, n, n.stand, 1 / 60);
      assert(!(n.pos.x > -2 && n.pos.x < 2 && n.pos.z > -2 && n.pos.z < 2), 'entered furniture');
    }
    assert(arrived, 'did not go round'); trace.push(n.pos.toArray());
  });
  test('legacy walking steers aside from someone ahead', () => {
    const f = fixture(), p = f.person(), n = f.walking(p); f.person(10);
    f.sim.walkStep(p, n, n.stand, 0.1); assert(Math.abs(n.pos.z) > 0.1, 'no steering');
  });
  test('legacy turn speed remains capped per step', () => {
    const f = fixture(), p = f.person(), n = f.walking(p); n.wdir = v(0, 0, 1);
    f.sim.walkStep(p, n, n.stand, 0.01);
    assert(near(Math.atan2(n.wdir.x, n.wdir.z), 0.035), 'turn cap');
  });
  test('legacy stalled walker yields to her right', () => {
    const f = fixture(), p = f.person(), n = f.walking(p); n.wClock = 1.21; n.wFrom = n.pos.clone();
    f.sim.walkStep(p, n, n.stand, 0.01); assert(n.yieldT > 0 && Math.abs(n.pos.z) > 0, 'no yield');
  });
  test('grid walking clamps dt and samples floor', () => {
    const f = fixture({ YARD_NAV: grid() }), p = f.person(), n = f.walking(p);
    f.sim.walkStep(p, n, n.stand, 10); assert(near(n.pos.x, 0.5) && n.pos.y === 2, 'dt/floor');
  });
  test('grid route is reused and invalidated when target moves', () => {
    let routes = 0;
    const nav = grid({ clear: (a, b) => b.x !== 40 && b.x !== 45, route: () => { routes++; return [v(0, 0, 5)]; } });
    const f = fixture({ YARD_NAV: nav }), p = f.person(), n = f.walking(p);
    f.sim.walkStep(p, n, n.stand, 0.01); f.sim.walkStep(p, n, n.stand, 0.01);
    assert(routes === 1 && n.pos.z > 0, 'did not reuse route');
    const before = n.pos.clone();
    n.stand.x = 45; f.sim.walkStep(p, n, n.stand, 0.01);
    assert(routes === 1 && n.pos.equals(before) && !n.path.length, 'target bypassed retry or kept stale route');
    f.sim.walkStep(p, n, n.stand, 0.35); assert(routes === 2, 'new target not routed after retry');
  });
  test('grid route receives the walking member', () => {
    let routed;
    const nav = grid({ clear: () => false, route: (from, to, kind, p) => { routed = p; return [v(0, 0, 5)]; } });
    const f = fixture({ YARD_NAV: nav }), p = f.person(), n = f.walking(p);
    f.sim.walkStep(p, n, n.stand, 0.01); assert(routed === p, 'route lost its actor');
  });
  test('bystanders trigger routing even on a statically clear line', () => {
    let routed;
    const nav = grid({ clearFor: (from, to) => to.x !== 40,
      route: (from, to, kind, p) => { routed = p; return [v(0, 0, 5)]; } });
    const f = fixture({ YARD_NAV: nav }), p = f.person(), n = f.walking(p);
    f.sim.walkStep(p, n, n.stand, 0.01); assert(routed === p && n.pos.z > 0, 'did not detour');
  });
  test('a moving bystander invalidates a cached path segment', () => {
    let routes = 0, blocked = false;
    const nav = grid({ clearFor: (from, to) => to.x !== 40 && (!blocked || to.z !== 5),
      route: () => { routes++; return [routes === 1 ? v(0, 0, 5) : v(-5)]; } });
    const f = fixture({ YARD_NAV: nav }), p = f.person(), n = f.walking(p);
    f.sim.walkStep(p, n, n.stand, 0.01); blocked = true;
    const before = n.pos.clone();
    f.sim.walkStep(p, n, n.stand, 0.01);
    assert(routes === 1 && n.pos.equals(before) && !n.path.length, 'blocked segment bypassed retry or moved');
    f.sim.walkStep(p, n, n.stand, 0.35); assert(routes === 2 && n.pos.x < 0, 'did not reroute after waiting');
  });
  test('unreachable dynamic routes retry at a bounded rate', () => {
    let routes = 0;
    const nav = grid({ clearFor: () => false, route: () => { routes++; return []; } });
    const f = fixture({ YARD_NAV: nav }), p = f.person(), n = f.walking(p);
    for (let i = 0; i < 10; i++) f.sim.walkStep(p, n, n.stand, 0.01);
    assert(routes === 1 && n.pos.equals(v()), 'route recomputed every frame');
  });
  test('waiting for a route slot preserves the paired action and retry eligibility', () => {
    const f = fixture({ YARD_NAV: grid({ clear: () => false, routeFor: () => null }) });
    const p = f.person(), n = f.walking(p); p.inter = {};
    f.sim.walkStep(p, n, n.stand, 0.01);
    assert(!f.calls.length && !n.pathRetry && n.pos.equals(v()), 'waiting treated as unreachable');
  });
  test('clear target and body collision do not erase route cooldown', () => {
    const f = fixture({ YARD_NAV: grid() }), p = f.person(), n = f.walking(p);
    n.pathRetry = 0.3; f.sim.walkStep(p, n, n.stand, 0.01);
    assert(near(n.pathRetry, 0.29), 'clear segment erased retry');
    f.person(5); f.sim.walkStep(p, n, n.stand, 0.01);
    assert(n.pathRetry >= 0.35 && !n.path.length, 'body collision erased retry');
  });
  test('grid consumed waypoints are removed', () => {
    const nav = grid({ clear: (a, b) => b.x !== 40, route: () => [v(0, 0, 0.1)] });
    const f = fixture({ YARD_NAV: nav }), p = f.person(), n = f.walking(p);
    // Waypoint y is the same as the sampled floor, so the original 3D distance check consumes it.
    nav.surface = () => ({ y: 0 }); f.sim.walkStep(p, n, n.stand, 0.01);
    assert(n.path.length === 0, 'waypoint not consumed');
  });
  test('unreachable grid path releases paired action', () => {
    const f = fixture({ YARD_NAV: grid({ clear: () => false }) }), p = f.person(), n = f.walking(p); p.inter = {};
    assert(!f.sim.walkStep(p, n, n.stand, 0.1) && n.pos.equals(v()), 'unreachable moved');
    assert(f.calls[0][0] === 'release' && f.calls[0][1] === 7, 'pair not released');
  });
  test('grid blocks visible people but not hidden nonplayers or paired partner', () => {
    const f = fixture({ YARD_NAV: grid() }), p = f.person(), n = f.walking(p), q = f.person(5);
    f.sim.walkStep(p, n, n.stand, 0.01); assert(n.pos.x === 0, 'walked into person');
    q.wrap.visible = false; f.sim.walkStep(p, n, n.stand, 0.01); assert(n.pos.x > 0, 'hidden person blocked');
    n.pos.set(0, 0, 0); q.isPlayer = true; f.sim.walkStep(p, n, n.stand, 0.01); assert(n.pos.x === 0, 'hidden player ignored');
    p.inter = { other: q }; f.sim.walkStep(p, n, n.stand, 0.01); assert(n.pos.x > 0, 'paired partner blocked');
  });
  test('grid rejects missing floor and clears stale path', () => {
    const f = fixture({ YARD_NAV: grid({ surface: () => null }) }), p = f.person(), n = f.walking(p); n.path = [v(1)];
    f.sim.walkStep(p, n, n.stand, 0.1); assert(n.pos.equals(v()) && n.path.length === 0, 'invalid surface accepted');
  });
  test('all stalled walks stop once, explain why and free their reservations', () => {
    for (const [kind, phase] of [['cmd', 'walk'], [undefined, 'walk'], ['fetch', 'walk'], ['fetch', 'walk2']]) {
      const notices = [], f = fixture({ YARD_NAV: grid({ clear: () => false }), metersPerUnit: 0.1,
        walkBlocked: (p, n, reason) => notices.push(reason) });
      const p = f.person(), n = f.walking(p); Object.assign(n, { kind, phase });
      n.seat = f.chair(p); n.seat.userData.by = p;
      n.book = { userData: { by: p } }; n.spot = { by: p };
      for (let i = 0; i < 320; i++) {
        // Small back-and-forth motion must not keep a blocked walk alive.
        n.pos.z = i % 2 ? 0.2 : -0.2;
        assert(!f.sim.walkStep(p, n, n.stand, 1 / 60), 'stall reported as arrival');
      }
      assert(!p.nav && p.stay && !p.chair, kind + '/' + phase + ' still busy');
      assert(!n.seat.parent && !n.seat.userData.by && !n.book.userData.by && !n.spot.by, 'reservation leaked');
      assert(notices.length === 1 && /5 秒.*半米/.test(notices[0]), 'missing or repeated reason');
    }
  });
  test('moving away on a long detour is progress', () => {
    const f = fixture({ metersPerUnit: 0.1, YARD_NAV: grid({ clearFor: (a, b) => b.x !== 40,
      route: () => [v(-200)] }) }), p = f.person(), n = f.walking(p);
    for (let i = 0; i < 720; i++) f.sim.walkStep(p, n, n.stand, 1 / 60);
    assert(p.nav === n && n.pos.x < -100, 'detour or long walk was abandoned');
  });
  test('route budget waits and body collisions also time out', () => {
    for (const nav of [grid({ clear: () => false, routeFor: () => null }), grid(), grid({ surface: () => null })]) {
      const f = fixture({ YARD_NAV: nav }), p = f.person(), n = f.walking(p); f.person(5);
      for (let i = 0; i < 320; i++) f.sim.walkStep(p, n, n.stand, 1 / 60);
      assert(!p.nav, 'an early return bypassed the watchdog');
    }
  });
  test('a return walk starts a fresh stall window and keeps the held book', () => {
    const f = fixture({ YARD_NAV: grid({ clear: () => false }) }), p = f.person(), n = f.walking(p);
    n.kind = 'fetch'; n.book = p.held = { userData: { by: p } };
    for (let i = 0; i < 240; i++) f.sim.walkStep(p, n, n.stand, 1 / 60);
    n.phase = 'walk2';
    for (let i = 0; i < 240; i++) f.sim.walkStep(p, n, n.stand, 1 / 60);
    assert(p.nav === n, 'outbound stall time carried into return');
    for (let i = 0; i < 80; i++) f.sim.walkStep(p, n, n.stand, 1 / 60);
    assert(!p.nav && n.book.userData.by === p && p.held === n.book, 'return stuck or held book freed');
  });
  test('arrival and idle time never count as being stuck', () => {
    const f = fixture({ YARD_NAV: grid() }), p = f.person(), n = f.walking(p, 0);
    for (let i = 0; i < 400; i++) assert(f.sim.walkStep(p, n, n.stand, 1 / 60), 'arrival lost');
    assert(p.nav === n, 'arrival abandoned');
  });
  test('holdsStill distinguishes moving, turning, paired and full-body motions', () => {
    const f = fixture(), p = f.person(); assert(!f.sim.holdsStill(p), 'idle');
    for (const phase of ['walk', 'walk2']) { p.nav = { phase }; assert(!f.sim.holdsStill(p), phase); }
    for (const phase of ['turn', 'sit', 'back']) { p.nav = { phase }; assert(f.sim.holdsStill(p), phase); }
    p.nav = null; p.inter = { stop: true }; assert(f.sim.holdsStill(p), 'paired stop'); p.inter = null;
    for (const m of [{ skirtFree: true }, { chair: true }, { kind: 'lib', mask: 'all' }]) {
      p.rig.layers.act = { m }; assert(f.sim.holdsStill(p), JSON.stringify(m));
    }
    p.rig.layers.act = { m: { kind: 'lib', mask: 'upper' } }; assert(!f.sim.holdsStill(p), 'upper only');
  });
  test('rotated chair footprint follows its world transform', () => {
    const f = fixture(), p = f.person(), ch = f.chair(p, 20, 30, Math.PI / 2), foot = ch.userData.foot;
    assert(near(foot.min.x, 18) && near(foot.max.x, 24) && near(foot.min.y, 28) && near(foot.max.y, 32), 'foot bounds');
    assert(ch.userData.rect.z0 === -2 && ch.userData.rect.z1 === 4, 'local rectangle');
  });
  test('own destination chair and detached chairs do not block', () => {
    const f = fixture(), p = f.person(); const ch = f.chair(p); assert(f.sim.chairsBut(p).length === 1, 'chair absent');
    p.nav = { act: '坐下' }; assert(f.sim.chairsBut(p).length === 0, 'own seat blocks');
    p.nav.kind = 'cmd'; assert(f.sim.chairsBut(p).length === 1, 'command seat exemption changed');
    ch.removeFromParent(); assert(f.sim.chairsBut(p).length === 0, 'detached chair blocks');
  });
  test('round lane picks the nearer side of stopped people', () => {
    const f = fixture(), p = f.person(), q = f.person(0, 20); q.nav = { phase: 'sit' };
    assert(f.sim.laneWant(p, 20) === -12, 'inward lane'); p.lane = 4;
    assert(f.sim.laneWant(p, 20) === 12, 'outward lane');
    q.wrap.visible = false; assert(f.sim.laneWant(p, 20) === 0, 'hidden blocks lane');
  });
  test('round lane passes chairs and slower walkers only while catching up', () => {
    const f = fixture(), p = f.person(), q = f.person(0, 20); q.nav = { phase: 'walk' };
    assert(f.sim.laneWant(p, 20) === 0, 'walker blocks normal lane'); p.catchAng = 0;
    assert(f.sim.laneWant(p, 20) !== 0, 'catch-up did not pass');
    q.wrap.visible = false; delete p.catchAng; f.chair(q, 0, 19);
    assert(f.sim.laneWant(p, 20) === -9.5, 'chair not avoided');
  });
  test('legacy separation is bounded and synchronizes nav position', () => {
    const f = fixture(), p = f.person(), n = f.walking(p), q = f.person(5); q.nav = { phase: 'sit' };
    for (let i = 0; i < 120; i++) {
      const before = p.wrap.position.clone(); frames++; f.sim.keepApart(p, 1 / 60);
      assert(before.distanceTo(p.wrap.position) <= 0.100000001, 'unbounded push');
      assert(n.pos.equals(p.wrap.position), 'nav/body diverged');
    }
    assert(p.wrap.position.distanceTo(q.wrap.position) > 11.9, 'not separated'); f.snap(p);
    q.wrap.position.x = 100; f.sim.keepApart(p, 1 / 60); assert(!p.nearD.has(q), 'stale proximity record');
  });
  test('standing still and arriving beside someone are not pushed away', () => {
    const f = fixture(), p = f.person(), n = f.walking(p, 1); f.person(5);
    f.sim.keepApart(p, 1 / 60); assert(p.wrap.position.equals(v()), 'arrival moved');
    n.stand.x = 40; n.phase = 'sit'; f.sim.keepApart(p, 1 / 60); assert(p.wrap.position.equals(v()), 'seat moved');
  });
  test('furniture separation exits the nearest rectangle side', () => {
    const f = fixture(), p = f.person(0.9), n = f.walking(p);
    f.FURN.push({ min: new THREE.Vector2(-1, -1), max: new THREE.Vector2(1, 1) });
    f.sim.keepApart(p, 1 / 60); assert(near(p.wrap.position.x, 1.05) && n.pos.equals(p.wrap.position), 'furniture push');
  });
  test('chair separation is bounded and respects a nearby destination', () => {
    const f = fixture(), p = f.person(2.5), n = f.walking(p), q = f.person(100); f.chair(q);
    f.sim.keepApart(p, 1 / 60); assert(near(p.wrap.position.x, 2.8), 'chair push');
    p.wrap.position.set(2.5, 0, 0); n.pos.copy(p.wrap.position); n.stand.set(2.5, 0, 1);
    f.sim.keepApart(p, 1 / 60); assert(near(p.wrap.position.x, 2.5), 'chair at destination pushes');
  });
  test('grid and round movement bypass legacy separation', () => {
    for (const options of [{}, { YARD_NAV: grid() }]) {
      const f = fixture(options), p = f.person(); f.person(1);
      if (options.YARD_NAV) f.walking(p);
      f.sim.keepApart(p, 1 / 60); assert(p.wrap.position.equals(v()), 'wrong separation branch');
    }
  });
  return { ok: true, count: checks.length, checks, frames, trace };
}
