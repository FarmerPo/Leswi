import { makeWorld } from './yard_world.js';
import { pageToken } from './yard_cache.js';

export async function openYard(scene, furniture, inputFurniture) {
  const start = performance.now(), worker = new Worker(new URL('./yard_worker.js', import.meta.url), { type: 'module' });
  let next = 0, preparing;
  const pending = new Map();
  worker.onmessage = ({ data }) => {
    const p = pending.get(data.id); if (!p) return;
    pending.delete(data.id); data.error ? p.reject(Error(data.error)) : p.resolve(data.value);
  };
  worker.onerror = e => { for (const p of pending.values()) p.reject(Error(e.message)); pending.clear(); };
  const call = (type, data = {}) => new Promise((resolve, reject) => {
    const id = ++next; pending.set(id, { resolve, reject }); worker.postMessage({ id, type, data });
  });
  addEventListener('pagehide', () => worker.terminate(), { once: true });
  try {
    const seed = await call('open', { token: pageToken(), furniture: inputFurniture.map(f => ({ min: f.min.toArray(), max: f.max.toArray() })) });
    const world = await makeWorld(scene, furniture, { seed });
    const localRelight = world.relight;
    let installing = Promise.resolve(), viewRenderer, viewCamera;
    const install = state => installing = installing.then(() => world.install(state, () => state.lighting.layout === JSON.stringify(world.layout), viewRenderer, viewCamera));
    Object.assign(world.info, { cacheHit: seed.cacheHit, compute: seed.compute, load: Math.round(performance.now() - start) });
    world.navSeed = seed.nav;
    world.rebuildNav = rects => call('nav', { rects, layout: world.layout });
    world.flushCache = () => call('flush');
    world.prepareTimes = (renderer, camera) => {
      if (renderer) { viewRenderer = renderer; viewCamera = camera; }
      if (world.timesReady) return Promise.resolve();
      return preparing ||= call('prepare').then(install);
    };
    world.relight = async time => {
      if (world.timesReady && !world.lightingPending) return localRelight(time);
      if (!world.timesReady && time === world.lighting.time && !world.lightingPending) return world.lighting;
      let state, previous;
      do {
        state = await call('relight', { time, layout: world.layout, full: !world.timesReady });
        if (previous) {
          state.terrain = state.terrain.map((g, i) => g || previous.terrain[i]);
          for (const [id, meshes] of Object.entries(state.furniture)) state.furniture[id] = meshes.map((g, i) => g || previous.furniture[id][i]);
        }
        previous = state;
      } while (state.lighting.layout !== JSON.stringify(world.layout) || !await install(state));
      return world.lighting;
    };
    return world;
  } catch (e) { worker.terminate(); throw e; }
}
