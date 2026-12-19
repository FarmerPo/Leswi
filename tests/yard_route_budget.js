import * as THREE from './three/three.module.js';
import { makeRoamNav } from './yard_nav.js';
import { makeYardSim } from './yard_sim.js';

const assert = (ok, message) => { if (!ok) throw Error(message); };
const v = (x = 0, z = 0) => new THREE.Vector3(x, 0, z);
const baseline = new URL(location.href).searchParams.has('baseline');
const nativeFrame = window.requestAnimationFrame.bind(window);
let frameClock = 0;
Object.defineProperty(document.timeline, 'currentTime', { configurable: true, get: () => frameClock });
const nextFrame = () => { frameClock += 1000 / 60; };
const reports = [], checks = [];
function check(ok, name) { assert(ok, name); checks.push(name); }

async function scene() {
  const actors = [];
  const person = (name, x, z) => {
    const wrap = new THREE.Group(); wrap.position.set(x, 0, z);
    const p = { name, wrap, rig: { layers: { act: null }, facing: v(0, 1) },
      roam: { path: [], next: 0, retry: 0 } };
    actors.push(p); return p;
  };
  const seated = person('seated', 0, 0);
  seated.nav = { phase: 'sit', pos: v(), yaw: 0 };
  seated.rig.layers.act = { m: { chair: true } };
  const chair = new THREE.Group(), parent = new THREE.Group(); parent.add(chair);
  chair.userData.own = true; seated.chair = chair;
  const walkers = [person('a', -40, -40), person('b', 40, -40), person('c', 0, 45)];
  const m = 1.6 / 46.96566;
  const W = { metersPerUnit: m, fence: { x0: -15 / m, right: 15 / m, back: -7.5 / m, front: 7.5 / m }, house: { z0: -7.5 / m } };
  const ground = { standAt: () => ({ ok: true, y: 0, on: 'grass' }) };
  const nav = await makeRoamNav(W, ground, [], {
    actors, chairsBut: () => seated.chair?.parent ? [chair] : [], bakeSteps: async steps => { for (const _ of steps) {} }
  });
  const releases = [];
  const sim = makeYardSim({ THREE, CHAIR: { w: 12, d: 12, behind: 0 }, FURN: [], people: actors, actors,
    YARD_NAV: nav, MOTIONS: { walk: {} }, WALKBASE: 'walk', libSpeed: () => 20,
    angLerp: (a, b, k) => a + (b - a) * k, releasePair: p => releases.push(p.name), qt: () => 0 });
  parent.updateMatrixWorld(true); sim.chairFoot(chair);
  walkers.forEach(p => p.nav = { phase: 'walk', pos: p.wrap.position.clone(), yaw: 0, stand: v() });
  return { nav, sim, seated, chair, walkers, releases, ground };
}

async function measure(name, changing) {
  const f = await scene(), frames = [];
  for (let frame = 0; frame < 120; frame++) {
    const row = { frame, routes: [] }; window.__routeFrame = row;
    nextFrame();
    const start = performance.now();
    for (const p of f.walkers) {
      if (changing) p.nav.stand.set(frame % 2 ? 3 : -3, 0, 0);
      f.sim.walkStep(p, p.nav, p.nav.stand, 1 / 60); p.wrap.position.copy(p.nav.pos);
    }
    row.ms = performance.now() - start; frames.push(row);
  }
  check(f.seated.wrap.position.equals(v()), name + ': seated member stays still');
  check(frames.some(r => r.routes.length), name + ': real routes were measured');
  if (!baseline) {
    const f=await scene(),p=f.walkers[0];f.seated.wrap.visible=false;f.chair.removeFromParent();
    let longChecks=0;f.nav.clearFor=(a,b)=>{if(a.distanceTo(b)>10)longChecks++;return true;};
    const target=v(-40,40);
    for(let i=0;i<18;i++){nextFrame();f.sim.walkStep(p,p.nav,target,1/60);p.wrap.position.copy(p.nav.pos);}
    check(longChecks===1,'unchanged terminal sightline is checked once in the first 0.3 seconds');
    nextFrame();f.sim.walkStep(p,p.nav,target,1/60);
    check(longChecks===2,'terminal sightline refreshes at 0.3 seconds');
    target.x+=1;f.sim.walkStep(p,p.nav,target,1/60);
    check(longChecks===3,'a changed target is checked immediately');
    f.nav.invalidateSegments();f.sim.walkStep(p,p.nav,target,1/60);
    check(longChecks===4,'a changed map is checked immediately');
    const corner=await scene(),q=corner.walkers[0],N=q.nav,end=v(-40,40);
    corner.seated.wrap.visible=false;corner.chair.removeFromParent();let shortcutChecks=0;
    corner.nav.clearFor=(a,b)=>{if(b.distanceToSquared(end)<1e-9)shortcutChecks++;return true;};
    Object.assign(N,{path:[N.pos.clone().add(v(0,0.1)),end.clone()],pathTarget:end.clone(),checkedTarget:end.clone(),checkedRevision:corner.nav.revision,targetClear:false,targetOpen:true,targetWait:0.3});
    corner.sim.walkStep(q,N,end,1/60);
    check(N.targetWait===0 && shortcutChecks===0,'reaching a corner expires the old terminal visibility result');
    corner.sim.walkStep(q,N,end,1/60);
    check(shortcutChecks===1 && N.targetClear,'a newly open shortcut is taken on the next step');
    let samples=0;const stand=f.ground.standAt;
    f.ground.standAt=(x,z)=>{samples++;return x>30?{ok:false}:stand(x,z);};
    check(!f.nav.clear(v(-40,-40),v(40,40)) && samples<10,'coarse samples reject a blocked long segment early');
    f.ground.standAt=(x,z)=>Math.abs(x)<0.15?{ok:false}:stand(x,z);
    check(!f.nav.clear(v(-40,-40),v(40,40)),'fine samples still reject a thin obstacle between coarse samples');
  }
  if (!baseline) {
    const f = await scene(), walker = f.walkers[0];
    f.seated.wrap.visible = false; f.chair.removeFromParent();
    const a=v(-40,-40), b=v(-40,40), halfway=v(-40,0);
    check(f.nav.clearFor(a,b,walker) && f.nav.clearFor(halfway,b,walker),'a clear segment remains walkable while advancing');
    f.seated.wrap.visible=true;f.seated.wrap.position.copy(v(-40,20));
    check(!f.nav.clearFor(halfway,b,walker),'segment checks still see live people');
    f.seated.wrap.visible=false;
    const original=f.nav.snapshot();f.nav.restore(original);
    check(f.nav.clearFor(halfway,b,walker),'restoring the graph retains correct segment checks');
  }
  if (!baseline) {
    check(frames.every(r => r.routes.length <= 1), name + ': at most one route per frame');
    for (const p of f.walkers) {
      const calls = frames.flatMap(r => r.routes.filter(c => c.actor === p.name).map(() => r.frame));
      check(calls.length >= 4 && calls.every((x, i) => !i || x - calls[i - 1] >= 21), name + ': retry and fairness ' + p.name);
    }
  }
  f.seated.wrap.visible = false; f.chair.removeFromParent();
  const before = f.walkers.map(p => p.nav.pos.clone());
  for (let frame = 0; frame < 10; frame++) {
    nextFrame(); for (const p of f.walkers) f.sim.walkStep(p, p.nav, p.nav.stand, 1 / 60);
  }
  check(f.walkers.every((p, i) => p.nav.pos.distanceTo(before[i]) > 0.1), name + ': resumes when obstacle leaves');
  reports.push({ name, nodes: f.nav.nodes.length, frames });
}

try {
  await measure('seated-chair-three-walkers', false);
  await measure('moving-blocked-target', true);
  if (!baseline) {
    const f = await scene(), order = [];
    for (let frame = 0; frame < 9; frame++) {
      const row = { frame, routes: [] }; window.__routeFrame = row; nextFrame();
      const p = f.walkers[0]; p.inter = { other: f.seated };
      const released = f.releases.length;
      f.sim.walkStep(p, p.nav, p.nav.stand, 1 / 60);
      for (const q of f.walkers.slice(1)) { q.roam.path = []; f.nav.roam(q, 20, 1 / 60); }
      check(row.routes.length <= 1, 'walk and roam share frame ' + frame);
      order.push(...row.routes.map(c => c.actor));
      if (!row.routes.some(c => c.actor === p.name)) check(f.releases.length === released, 'budget wait does not release pair');
    }
    check(f.walkers.every(p => order.includes(p.name)), 'walk and roam all receive a turn');
    // A stopped queue head must not hold the remaining walkers forever.
    let served = false;
    for (let i = 0; i < 5; i++) { nextFrame(); served ||= f.nav.routeFor(v(-40, -40), v(), undefined, f.walkers[2]) !== null; }
    check(served, 'stopped queue head expires');
    check(Array.isArray(f.nav.route(v(-40, -40), v(), undefined, f.walkers[0])), 'synchronous reachability still returns an array');
    const live = await scene();
    delete document.timeline.currentTime;
    const liveOrder = [];
    for (let frame = 0; frame < 9; frame++) {
      await new Promise(nativeFrame);
      const row = { frame, routes: [] }; window.__routeFrame = row;
      const tick = document.timeline.currentTime;
      for (let pass = 0; pass < 2; pass++) for (const p of live.walkers) live.nav.routeFor(p.nav.pos, v(), undefined, p);
      await new Promise(resolve => setTimeout(resolve, 0));
      if (document.timeline.currentTime === tick) {
        for (const p of live.walkers) live.nav.routeFor(p.nav.pos, v(), undefined, p);
      }
      check(row.routes.length <= 1, 'native animation frame budget ' + frame);
      liveOrder.push(...row.routes.map(c => c.actor));
    }
    check(live.walkers.every(p => liveOrder.includes(p.name)), 'native animation frame fairness');
  }
  document.querySelector('#result').textContent = JSON.stringify({ ok: true, baseline, checks, reports });
} catch (e) {
  document.querySelector('#result').textContent = JSON.stringify({ ok: false, error: e.stack, checks, reports });
}
await fetch('/test-done');
