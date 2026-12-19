// All recipes, light rays, graph sampling and disk serialization run off the UI thread.
import * as THREE from './three/three.module.js';
import { makeWorld, WORLD, bakeSteps } from './yard_world.js';
import { makeRoamNav } from './yard_nav.js';
import { encodeCache, decodeCache } from './yard_cache.js';
import { fixtureMatrix } from './yard_rooms.js';

self.window = self;
let world, nav, token, identity, graphedLayout, queue = Promise.resolve(), writing = Promise.resolve();
function url(path, params = {}) {
  const u = new URL('/api/yard/' + path, location.href);
  if (token) u.searchParams.set('t', token);
  for (const [k, v] of Object.entries(params)) u.searchParams.set(k, v);
  return u;
}
async function manifest() {
  const response = await fetch(url('cache-key'), { cache: 'no-store' });
  if (!response.ok) throw Error('院子缓存服务不可用');
  return response.json();
}
function persist() {
  if (!identity?.writable || world.lightingPending || graphedLayout !== world.lighting.layout) return;
  const state = { ...world.exportState(), nav: nav.snapshot() }, at = identity;
  writing = writing.catch(() => {}).then(async () => {
    const raw = await encodeCache(state);
    const response = await fetch(url('cache', { source: at.source, key: at.key }), { method: 'POST', body: raw });
    if (!response.ok && response.status !== 409) throw Error('院子缓存未能保存');
  });
  writing.catch(e => console.warn(e.message));
}
async function layout(body) {
  await world.props.ready;
  if (JSON.stringify(world.props.snapshot()) !== JSON.stringify(body)) await world.props.load(body);
  if (identity) {
    const latest = await manifest();
    // A file change takes effect on the next page; never label old geometry with its new hash.
    if (latest.source !== identity.source) identity = null;
    else identity = { ...latest, writable: matchesSaved(latest.layout) };
  }
}
function matchesSaved(saved) {
  const fixed = new Set(world.props.items.filter(p => p.fixed).map(p => p.id));
  const rows = { items: world.props.initial.items.map(row => fixed.has(row.id) ? row : saved.items.find(r => r.id === row.id) || row) };
  return JSON.stringify(rows.items) === JSON.stringify(world.props.snapshot().items);
}
function changedRects(before, after) {
  const rects = [];
  for (const p of world.props.items) {
    if (p.book || p.noCollision) continue;
    const old = before.items.find(r => r.id === p.id), row = after.items.find(r => r.id === p.id);
    const state = layout => layout.fixtures?.find(f => f.id === p.fixtureId);
    if (JSON.stringify(old) === JSON.stringify(row) && JSON.stringify(state(before)) === JSON.stringify(state(after))) continue;
    for (const [r, body] of [[old, before], [row, after]]) {
      const matrix = p.fixtureId ? fixtureMatrix(p, state(body)?.open).multiply(new THREE.Matrix4().makeTranslation(...p.home.position)) :
        new THREE.Matrix4().makeRotationY(r.rotation * Math.PI / 180).setPosition(...r.position);
      const b = p.localRect, points = [[b[0],b[1]],[b[0],b[3]],[b[2],b[1]],[b[2],b[3]]].map(([x,z]) => new THREE.Vector3(x,0,z).applyMatrix4(matrix));
      rects.push([Math.min(...points.map(p=>p.x)),Math.min(...points.map(p=>p.z)),Math.max(...points.map(p=>p.x)),Math.max(...points.map(p=>p.z))]);
    }
  }
  return rects;
}
async function run(type, data) {
  if (type === 'open') {
    token = data.token;
    let seed, hit = false;
    try {
      identity = await manifest();
      const response = await fetch(url('cache', { source: identity.source }), { cache: 'no-store' });
      if (response.ok) { seed = await decodeCache(await response.arrayBuffer()); hit = true; }
    } catch (e) { console.warn('院子缓存不可用，重新计算：', e.message); }
    world = await makeWorld(new THREE.Scene(), [], { seed, layout: identity?.layout || { items: [] } });
    await world.props.ready;
    if (identity) identity.writable = matchesSaved(identity.layout);
    const furniture = data.furniture.map(f => ({ min: new THREE.Vector2(...f.min), max: new THREE.Vector2(...f.max) }));
    nav = await makeRoamNav(WORLD, world, furniture, { seed: seed?.nav, bakeSteps });
    // The cached shape is reusable across layouts; only the changed neighbourhood needs new rays and edges.
    const layoutChanged = world.lightingPending;
    if (layoutChanged) {
      const rects = changedRects(JSON.parse(world.lighting.layout), world.props.snapshot());
      await world.relight('dusk'); nav.rebuild(rects);
    }
    graphedLayout = JSON.stringify(world.props.snapshot());
    const result = { ...world.exportState(), nav: nav.snapshot(), cacheHit: hit,
      compute: { ...world.info, nav: nav.buildMs, tiles: layoutChanged ? world.lighting.tiles : 0 } };
    if (!hit || world.lightingPending || seed?.lighting.layout !== result.lighting.layout) persist();
    // The same formal placement gate already passed in makeWorld. Forward its initial
    // report and compact occupied extrema so the view can still check saved layouts/F moves.
    // This is postMessage metadata only: persist() above keeps the full, untrusted-on-read recipe.
    result.placement = world.props.placementState();
    // The view needs meshes and collision metadata, not millions of voxel cells.
    result.view = true;
    result.recipe = { ...result.recipe, grids: [], items: result.recipe.items.map(p => ({ ...p, grids: p.grids.map(g => ({ ...g, ch: [] })) })) };
    result.fixedOcclusion = null;
    return result;
  }
  if (type === 'prepare') {
    await world.prepareTimes(); persist();
    return world.geometryState();
  }
  if (type === 'relight') {
    await layout(data.layout);
    await world.relight(data.time);
    persist();
    return world.geometryState(!data.full);
  }
  if (type === 'nav') {
    await layout(data.layout); nav.rebuild(data.rects);
    graphedLayout = JSON.stringify(world.props.snapshot()); persist();
    return nav.snapshot();
  }
  if (type === 'flush') { await writing; return true; }
  throw Error('未知的院子计算');
}
self.onmessage = ({ data: { id, type, data } }) => {
  queue = queue.catch(() => {}).then(async () => {
    try { self.postMessage({ id, value: await run(type, data) }); }
    catch (e) { self.postMessage({ id, error: e.stack || e.message }); }
  });
};
