// Isolated body commands plus the real navigation and walking code. No model calls, user data or 3D renderer.
import * as THREE from './three/three.module.js';
import { makeRoamNav } from './yard_nav.js';
import { makeYardSim, BODY_R } from './yard_sim.js';
import { makeYardCommands } from './yard_commands.js';

export async function runPositioningChecks() {
  const checks = [], v = (x, z) => new THREE.Vector3(x, 0, z);
  const check = (name, ok) => { if (!ok) throw Error(name); checks.push(name); };
  const m = 1.6 / 46.96566, people = [], actors = [], commands = [], results = [];
  const person = (member, x, z) => {
    const wrap = new THREE.Group(); wrap.position.set(x, 0, z);
    const p = { member, name: member, wrap, stay: true, rig: { facing: { z: -1 }, layers: {} } };
    if (member !== 'user') people.push(p); else p.isPlayer = true;
    actors.push(p); return p;
  };
  const a = person('a', -60, 40), b = person('b', 0, 0), c = person('c', 60, 40), d = person('d', -60, -40);
  const avatar = person('user', 80, -80);
  const W = { metersPerUnit: m, fence: { x0: -100, right: 100, back: -100, front: 100 }, house: { z0: -100 } };
  const built = { standAt: () => ({ ok: true, y: 0, on: 'grass' }) };
  const bakeSteps = async steps => { for (const _ of steps) {} };
  let chairs = [];
  const nav = await makeRoamNav(W, built, [], { actors, chairsBut: () => chairs, bakeSteps });
  const gap = 2 * nav.radius + 0.04 / m;
  const distSegment = (from, to, at) => {
    const delta = to.clone().sub(from).setY(0), len = delta.lengthSq();
    const t = len ? Math.max(0, Math.min(1, at.clone().sub(from).dot(delta) / len)) : 0;
    return from.clone().addScaledVector(delta, t).distanceTo(at);
  };
  check('a person blocks an otherwise clear direct line', nav.clear(a.wrap.position, c.wrap.position)
    && !nav.clearFor(v(-60, 0), v(60, 0), a));
  const route = nav.route(v(-60, 0), v(60, 0), undefined, a);
  check('route shortcuts keep clearance from a bystander', route.length > 2 && route.every((to, i) =>
    distSegment(i ? route[i - 1] : v(-60, 0), to, b.wrap.position) >= gap - 1e-6));
  check('an occupied endpoint is refused, not walked into', nav.route(v(-60, 0), b.wrap.position, undefined, a).length === 0);
  check('a body can walk out of an existing overlap', nav.clearFor(v(0, -5), v(0, -30), a));
  check('a point off the floor graph returns no route', nav.route(v(-60, 0), v(1000, 0), undefined, a).length === 0);
  b.wrap.visible = false;
  check('hidden nonplayers do not block walking', nav.clearFor(v(-60, 0), v(60, 0), a));
  b.isPlayer = true;
  check('hidden user bodies still block walking', !nav.clearFor(v(-60, 0), v(60, 0), a));
  b.isPlayer = false; b.wrap.visible = true;
  chairs = [{ userData: { foot: { min: { x: -4, y: 16 }, max: { x: 4, y: 24 } } } }];
  const chairRoute = nav.route(v(-60, 20), v(60, 20), undefined, a);
  check('chairs also survive path shortcutting', !nav.clearFor(v(-60, 20), v(60, 20), a)
    && chairRoute.length > 2 && chairRoute.every((to, i) => nav.clearFor(i ? chairRoute[i - 1] : v(-60, 20), to, a)));
  check('getting up can leave a chair clearance margin', nav.clearFor(v(-6, 20), v(-25, 20), a));
  chairs = [];
  let time = 0, C;
  const motions = { walk: { rate: 1 }, nod: { layer: 'up', len: 1 } };
  const sim = makeYardSim({ THREE, people, actors, CHAIR: {}, FURN: [], YARD_NAV: nav, WORLD_BUILT: built,
    MOTIONS: motions, WALKBASE: 'walk', libSpeed: () => 25, angLerp: (x, y, k) => x + (y - x) * k,
    qt: () => time, smoothK: x => Math.max(0, Math.min(1, x)), releasePair: () => {},
    yardCommands: { navStep: (...args) => C.navStep(...args) } });
  C = makeYardCommands({ THREE, people, avatar, motions, nav, built, bodyR: BODY_R, metersPerUnit: m,
    walkStep: sim.walkStep, qt: () => time, smoothK: x => Math.max(0, Math.min(1, x)), angLerp: (x, y, k) => x + (y - x) * k,
    fwdOf: p => v(-Math.sin(p.wrap.rotation.y), -Math.cos(p.wrap.rotation.y)), apiUrl: path => path });
  const fetchBefore = window.fetch;
  window.fetch = async (url, options) => {
    const body = JSON.parse(options.body || '{}');
    const answer = url.endsWith('/session') ? { page: 'position-test' }
      : url.endsWith('/poll') ? { commands }
      : url.endsWith('/result') ? (results.push(body), {}) : {};
    return new Response(JSON.stringify(answer));
  };
  const until = async (name, predicate) => {
    for (let i = 0; i < 300; i++) { if (predicate()) return; await new Promise(r => setTimeout(r, 10)); }
    throw Error('timed out: ' + name);
  };
  const submit = (id, member, go) => commands.push({ id, member, go, deadline: Date.now() / 1000 + 300 });
  let frames = 0, closest = Infinity;
  const advance = () => {
    for (let i = 0; i < 9000 && C.state().jobs.length; i++) {
      frames++; time += 1 / 60;
      for (const p of people) if (p.nav) C.navStep(p, time, 1 / 60);
      C.tick();
      for (const p of people) for (const q of actors) if (p !== q) closest = Math.min(closest, p.wrap.position.distanceTo(q.wrap.position));
    }
  };
  // Fast-forwarded simulation frames must also advance the browser's frame-budget clock.
  Object.defineProperty(document.timeline, 'currentTime', { configurable: true, get: () => time * 1000 });
  try {
    submit('left', 'a', '站到b的左边'); submit('right', 'c', 'b的右边'); submit('left-two', 'd', 'b左侧');
    C.connect(); await until('three landings reserved', () => C.state().seen.length === 3);
    const stands = [a, c, d].map(p => p.nav?.stand);
    check('simultaneous commands reserve three distinct landing spaces', stands.every(Boolean)
      && stands.every((p, i) => stands.every((q, j) => i === j || p.distanceTo(q) >= 2 * BODY_R + 2)));
    check('left and right use the named person\'s facing', stands[0].x < 0 && stands[1].x > 0 && stands[2].x < stands[0].x);
    advance(); await until('three results delivered', () => results.length === 3);
    check('three members reach their own chosen sides', results.length === 3 && results.every(r => r.status === 'arrived'));
    check('walking never overlaps another body', closest >= 2 * BODY_R - 1e-6);
    check('arrival does not stop early just because the target person is nearby', [a, c, d].every((p, i) => p.wrap.position.distanceTo(stands[i]) < 0.12));
    check('left/right rotate with the target rather than the camera', (() => {
      b.wrap.rotation.y = Math.PI / 2;
      const found = C.resolve('b的右侧', a); return found?.side === 1 && found.who === b;
    })());
    submit('rotated', 'd', 'b的右侧');
    await until('rotated side delivered', () => C.state().seen.includes('rotated'));
    check('rotated right-hand destination is really behind the old world axis', d.nav?.stand.z < 0 && Math.abs(d.nav.stand.x) <= BODY_R);
    advance(); await until('rotated side delivered its result', () => results.some(r => r.id === 'rotated'));
    check('the rotated side can actually be reached', results.find(r => r.id === 'rotated').status === 'arrived');
    submit('follow', 'd', 'b的左侧');
    await until('moving reference delivered', () => C.state().seen.includes('follow'));
    const oldStand = d.nav.stand.clone(); b.wrap.position.z += 20;
    if (actors.some(p => p !== b && p.wrap.position.distanceTo(b.wrap.position) < 2 * BODY_R)) throw Error('fixture moved its reference into another body');
    time += 1 / 60; C.navStep(d, time, 1 / 60);
    check('a moving reference updates the reserved landing position', !d.nav.stand.equals(oldStand)
      && d.nav.stand.distanceTo(b.wrap.position) >= 2 * BODY_R + 2);
    advance(); await until('moving reference result delivered', () => results.some(r => r.id === 'follow'));
    check('she arrives on the moved person\'s chosen side', results.find(r => r.id === 'follow').status === 'arrived'
      && d.wrap.position.z > b.wrap.position.z && Math.abs(d.wrap.position.x - b.wrap.position.x) <= BODY_R);
    // Named places can be shared without sharing a landing cell.
    submit('lawn-a', 'a', '前面空地'); submit('lawn-c', 'c', '前面空地');
    await until('lawn commands delivered', () => C.state().seen.includes('lawn-c'));
    const shared = [a.nav?.stand, c.nav?.stand];
    check('a named place offers separate nearby landing cells', shared.every(Boolean) && shared[0].distanceTo(shared[1]) >= 2 * BODY_R + 2);
    advance(); await until('lawn results delivered', () => results.filter(r => r.id.startsWith('lawn-')).length === 2);
    check('both members can arrive at the same named place', results.filter(r => r.id.startsWith('lawn-')).every(r => r.status === 'arrived')
      && results.filter(r => r.id.startsWith('lawn-')).length === 2);
    const xy = C.resolve('坐标(1.2, 2.5)', a);
    check('explicit coordinates are in metres', Math.abs(xy.at.x * m - 1.2) < 1e-8 && Math.abs(xy.at.z * m - 2.5) < 1e-8);
    const at = c.wrap.position;
    submit('occupied', 'a', `坐标(${at.x * m},${at.z * m})`);
    await until('occupied coordinate refused', () => results.some(r => r.id === 'occupied'));
    check('an occupied explicit position fails with a reason', results.find(r => r.id === 'occupied').status === 'failed'
      && results.find(r => r.id === 'occupied').text.length > 0);
    submit('outside', 'a', '坐标(500, 500)');
    await until('off-map coordinate refused', () => results.some(r => r.id === 'outside'));
    check('an off-map coordinate is not replaced by a distant cell', results.find(r => r.id === 'outside').status === 'failed');
    submit('coordinate', 'a', '坐标(-1.5,1.8)');
    await until('free coordinate delivered', () => C.state().seen.includes('coordinate'));
    advance(); await until('free coordinate result delivered', () => results.some(r => r.id === 'coordinate'));
    check('a free coordinate is actually reached in metres', results.find(r => r.id === 'coordinate').status === 'arrived'
      && a.wrap.position.distanceTo(v(-1.5 / m, 1.8 / m)) * m <= 0.35);
    return { ok: true, count: checks.length, checks, frames, closest };
  } finally { C.close(); window.fetch = fetchBefore; delete document.timeline.currentTime; }
}
