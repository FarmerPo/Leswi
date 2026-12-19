// Open dyn.html?anim=idle&pause=1&t=yard-time-isolated-test, then run this module.
// Layout reads/writes below stay in memory; no user's saved layout is changed.
export async function runYardTimeChecks() {
  if (new URL(location.href).searchParams.get('t') !== 'yard-time-isolated-test') throw new Error('Use the isolated time test page');
  const W = window.__world, P = W.props, clock = window.__yardTime, scene = W.group.parent;
  const checks = [], timings = [], fetchBefore = window.fetch, initial = P.snapshot();
  let stored = structuredClone(initial), writes = 0;
  window.fetch = async (url, options) => {
    if (new URL(url, location.href).pathname === '/api/yard/layout') {
      if (options?.method === 'POST') { stored = JSON.parse(options.body); writes++; }
      return new Response(JSON.stringify(stored));
    }
    return fetchBefore(url, options);
  };
  const check = (name, ok) => { checks.push({ name, ok }); document.title = name; if (!ok) throw Error(name); };
  const settled = async () => {
    const deadline = performance.now() + 120000;
    while (clock.busy && performance.now() < deadline) await new Promise(requestAnimationFrame);
    check('time change finishes', !clock.busy);
    await new Promise(requestAnimationFrame); await new Promise(requestAnimationFrame);
  };
  const set = async time => {
    const result = await clock.set(time);
    await new Promise(requestAnimationFrame); await new Promise(requestAnimationFrame);
    check('switch to ' + time, result.ok && clock.current === time);
    timings.push({ time, ms: result.ms });
    check('active button matches time', document.querySelector('#yard-time button[aria-pressed=true]')?.dataset.time === time);
    return result;
  };
  const terrain = () => W.group.children.filter(o => o.isMesh);
  const colors = () => {
    const arrays = terrain().map(o => o.geometry.attributes.color.array);
    const result = new Float32Array(arrays.reduce((n, a) => n + a.length, 0)); let offset = 0;
    for (const a of arrays) { result.set(a, offset); offset += a.length; } return result;
  };
  const equal = (a, b) => a.length === b.length && a.every((v, i) => v === b[i]);
  // Average the lawn's top faces near a target, independent of merged side-face counts.
  const lawn = (x, z) => {
    let total = 0, n = 0;
    for (const mesh of terrain().filter(o => o.name === 'yard:2')) {
    const g = mesh.geometry, p = g.attributes.position, c = g.attributes.color;
    for (let i = 0; i < p.count; i += 4) {
      if (![0, 1, 2, 3].every(k => p.getY(i + k) === 0)) continue;
      const xx = (p.getX(i) + p.getX(i + 2)) / 2, zz = (p.getZ(i) + p.getZ(i + 2)) / 2;
      if (Math.abs(xx - x) > 7 || Math.abs(zz - z) > 7) continue;
      for (let k = 0; k < 4; k++) { total += c.getX(i + k) + c.getY(i + k) + c.getZ(i + k); n++; }
    }
    }
    if (!n) throw Error('No lawn sample'); return total / n;
  };
  try {
    await P.ready; await settled(); await P.load(); await settled();
    check('initial time stays dusk', clock.current === 'dusk');
    check('unknown time rejected', !(await clock.set('invalid')).ok && clock.current === 'dusk');
    check('begin furniture preview', P.begin('dining-chair-1'));
    check('time change blocked during preview', !(await clock.set('night')).ok && clock.current === 'dusk'); P.cancel();
    const before = P.snapshot(), dusk = colors();
    const geometry = W.group.children[0].geometry;
    await set('dusk'); check('unchanged time reuses geometry', geometry === W.group.children[0].geometry);
    const pending = clock.set('noon');
    const oldMeshes = terrain().map(o => o.geometry);
    const oldFar = scene.children.find(o => o.name === 'yard:far');
    check('time switch retains all terrain geometry', terrain().every((o, i) => o.geometry === oldMeshes[i]));
    const walker = window.__avatar, nav = { pos: walker.wrap.position.clone().set(0, 0, 80), yaw: 0 };
    const from = nav.pos.clone(); window.__walkStep(walker, nav, from.clone().setZ(90), 1 / 60);
    check('locomotion remains usable during time switch', nav.pos.distanceTo(from) > 0);
    check('switching disables all time buttons', [...document.querySelectorAll('#yard-time button')].every(b => b.disabled));
    check('overlapping time request rejected', !(await clock.set('night')).ok);
    const noonResult = await pending;
    await new Promise(requestAnimationFrame); await new Promise(requestAnimationFrame);
    check('noon request completes without rebaking', noonResult.ok && noonResult.tiles === 0 && terrain().every((o, i) => o.geometry === oldMeshes[i])); timings.push({ time: 'noon', ms: noonResult.ms });
    const noon = colors(), lit = lawn(0, 120);
    check('yard colors change at noon', !equal(dusk, noon));
    let disposed = false; const beforeLocal = terrain().map(o => o.geometry);
    terrain().forEach(o => o.geometry.addEventListener('dispose', () => disposed = true));
    check('move and rotate chair on isolated lawn', (await P.move({ id: 'dining-chair-1', x: 0, z: 120, rotation: 90 })).ok);
    await settled();
    check('old geometry released on rebake', disposed);
    check('local rebake keeps distant geometry', terrain().some((o, i) => o.geometry === beforeLocal[i]));
    check('local rebake replaces only part of terrain', W.lighting.tiles > 0 && W.lighting.tiles < terrain().length);
    timings.push({ kind: 'local', ms: W.lighting.ms, tiles: W.lighting.tiles });
    check('new chair position casts a shadow', lawn(0, 120) < lit * 0.9);
    let moved = P.snapshot(); const chair = P.items.find(p => p.id === 'dining-chair-1');
    const seat = chair.seats[0].getWorldPosition(chair.object.position.clone()).toArray();
    await set('night');
    check('night has no sunlight', scene.children.filter(o => o.isDirectionalLight).every(o => o.intensity === 0));
    check('night lawn is darker', lawn(0, 120) < lit * 0.5);
    check('night hides sun and halo', scene.children.find(o => o.name === 'yard:far').children.filter(o => o.isSprite).every(o => !o.visible));
    const lamp = W.dynamicLights.get('floor-lantern');
    check('movable lamp is registered live', !!lamp && lamp.enabled);
    check('move lamp beside isolated chair', (await P.move({ id: 'floor-lantern', x: 15, z: 120, rotation: 90 })).ok); await settled();
    check('lamp follows its actual furniture transform', lamp.object === P.items.find(p => p.id === 'floor-lantern').object && Math.abs(lamp.world.z - 120) < 1); moved = P.snapshot();
    await set('noon');
    check('switching keeps moved layout', JSON.stringify(P.snapshot()) === JSON.stringify(moved));
    check('switching keeps moved seat', equal(seat, chair.seats[0].getWorldPosition(chair.object.position.clone()).toArray()));
    check('moved footprint still blocks walking', !W.standAt(0, 120).ok);
    check('only one far scene remains', scene.children.filter(o => o.name === 'yard:far').length === 1);
    stored = structuredClone(initial); check('load original isolated layout', await P.load()); await settled();
    check('old chair shadow disappears after load', Math.abs(lawn(0, 120) - lit) < 1e-6);
    check('original noon colors restored exactly', equal(noon, colors()));
    await set('dusk');
    check('cached dusk sky reused', scene.children.includes(oldFar));
    check('dusk colors restored exactly', equal(dusk, colors()));
    check('layout unchanged by time controls', JSON.stringify(P.snapshot()) === JSON.stringify(before));
    check('only furniture moves write layout', writes === 2);
    const atomicBefore = terrain().map(o => o.geometry), atomicFar = scene.children.find(o => o.name === 'yard:far');
    check('start local bake with furniture move', (await P.move({ id: 'dining-chair-1', x: 0, z: 120, rotation: 90 })).ok);
    await new Promise(requestAnimationFrame);
    check('second save while local bake is running', clock.busy && (await P.move({ id: 'dining-chair-1', x: 45, z: 120, rotation: 180 })).ok);
    check('neither intermediate layout nor sky is published', terrain().every((o, i) => o.geometry === atomicBefore[i]) && scene.children.includes(atomicFar));
    await settled();
    check('bake finishes at latest committed layout', W.lighting.layout === JSON.stringify(P.snapshot()));
    const patched = colors();
    await set('night'); await set('noon'); await set('dusk');
    check('all time caches retain the latest local patch', equal(patched, colors()));
    check('start a local bake before preview', (await P.move({ id: 'dining-chair-2', x: -45, z: 120, rotation: 90 })).ok);
    await new Promise(requestAnimationFrame);
    check('preview can begin while baking', P.begin('dining-chair-1'));
    check('preview can move while baking', P.preview(0, 150, 270));
    await settled(); P.cancel();
    await new Promise(requestAnimationFrame); await new Promise(requestAnimationFrame);
    const afterCancel = colors(); await set('noon'); await set('night'); await set('dusk');
    check('canceled preview never enters baked lighting', equal(afterCancel, colors()));
    stored = structuredClone(initial); await P.load(); await settled(); await set('dusk');
    check('race checks finish at original layout and colors', equal(dusk, colors()) && JSON.stringify(P.snapshot()) === JSON.stringify(before));
    check('buttons enabled again', [...document.querySelectorAll('#yard-time button')].every(b => !b.disabled));
    return { checks, timings };
  } finally { P.cancel(); window.fetch = fetchBefore; }
}
