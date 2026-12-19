// Worker/view regression: checked initial report is reused, but later formal gates stay live.
import * as THREE from './three/three.module.js';
import { makeYardProps } from './yard_props.js';
import { makeRoomPlacementGate } from './yard_placement.js';

export async function runPlacementViewChecks(P, items, W, floorAt) {
  let checks = 0;
  const check = (ok, name) => { checks++; if (!ok) throw Error('worker/view: ' + name); };
  // Exactly the plain data sent through postMessage; no Grid functions or voxel chunks.
  const placement = structuredClone(P.placementState()), baseline = P.snapshot();
  check(placement.initial.ok && placement.initial.rooms.length === 4, 'worker supplies four checked rooms');
  for (const [id, source] of Object.entries(placement.sources)) {
    check(!source.error, id + ' has checked geometry');
    check(source.grids.reduce((n, g) => n + g.rows.length, 0) <= 8,
      id + ' sends at most six actual extrema and two contract guard cells');
  }
  const scene = new THREE.Scene();
  const viewItems = items.map(p => {
    const { point, ...lie } = p.lie || {};
    const q = { id: p.id, label: p.label, rect: p.rect.slice(), base: p.base,
      fixed: p.fixed, book: p.book, noCollision: p.noCollision,
      shape: structuredClone(p.shape), placement: structuredClone(p.placement), moveGroup: structuredClone(p.moveGroup),
      seat: structuredClone(p.seat), lie: p.lie ? structuredClone(lie) : undefined,
      lights: structuredClone(p.lights), grids: p.grids.map(g => ({ s: g.s, oy: g.oy, *cells() {} })),
      object: new THREE.Group() };
    q.object.position.set((p.rect[0] + p.rect[2]) / 2, p.base, (p.rect[1] + p.rect[3]) / 2);
    scene.add(q.object);
    return q;
  });
  const V = makeYardProps({ scene, items: viewItems, W, FURN: [], blocks: [], floorAt,
    layout: { items: [] }, placement });
  await V.ready;
  check(V.initialPlacement === placement.initial, 'view reuses the initial report instead of checking empty chunks');
  check(V.loaded, 'view loads with all original voxel chunks absent');
  function difference(a, b, path = 'report') {
    if (JSON.stringify(a) === JSON.stringify(b)) return '';
    if (a && b && typeof a === 'object' && typeof b === 'object') {
      for (const key of new Set([...Object.keys(a), ...Object.keys(b)])) {
        const delta = difference(a[key], b[key], path + '.' + key); if (delta) return delta;
      }
    }
    return path + ': view=' + JSON.stringify(a) + ' full=' + JSON.stringify(b);
  }
  const equivalent = () => {
    const delta = difference(V.checkPlacement(), P.checkPlacement());
    check(!delta, 'full source and compact source formal reports match: ' + delta);
  };
  check(await V.load(baseline), 'view restores the worker layout including prior snapped moves');
  equivalent();
  check(await V.load({ items: [] }), 'empty saved layout still loads');
  check(await V.load(baseline), 'view reloads the same worker layout');
  const desk = viewItems.find(p => p.id === 'room-4-desk'), at = desk.object.position.clone(), m = W.metersPerUnit;
  check(V.begin(desk.id), 'view can pick up a room workstation');
  check(!V.preview(at.x + 0.01 / m, at.z, 0), 'view refuses the same east-wall overrun');
  check(!V.checkPlacement().ok && V.checkPlacement().item === desk.id, 'view identifies the offending workstation');
  check(V.cancel() && V.checkPlacement().ok, 'cancel restores the checked room');
  const H = W.house, x = (H.rooms[1][0] + H.rooms[1][1]) / 2;
  check(V.begin('test-barrier'), 'view can pick up the actual voxel barrier');
  check(!V.preview(x, H.z0 + H.wall + 3.2 / m, 0), 'view refuses to seal the room route');
  check(V.checkPlacement().rooms.at(-1).issues[0].code === 'route', 'route check was not replaced by overlap-only checks');
  const bad = V.snapshot();
  check(!await V.commit(), 'invalid view placement cannot be saved');
  V.cancel();
  check(await V.load(bad) && V.returned.join() === 'test-barrier', 'bad saved layout returns only the obstructing piece');
  check(V.checkPlacement().ok, 'restored view layout satisfies the formal gate');
  // Exercise translation and all quarter turns with precisely the same compact sources.
  const original = items.find(p => p.id === 'test-barrier'), mirror = viewItems.find(p => p.id === original.id);
  const before = original.object.position.clone();
  try {
    for (const degrees of [0, 90, 180, 270]) {
      original.object.position.set(x, H.floor, H.z0 + H.wall + 3.2 / m);
      original.object.rotation.y = degrees * Math.PI / 180;
      mirror.object.position.copy(original.object.position); mirror.object.rotation.copy(original.object.rotation);
      P.sync(); V.sync(); equivalent();
    }
  } finally {
    original.object.position.copy(before); original.object.rotation.set(0, 0, 0);
    mirror.object.position.copy(before); mirror.object.rotation.set(0, 0, 0);
    P.sync(); V.sync();
  }
  const missing = structuredClone(placement.sources); delete missing['room-2-bed'];
  check(!makeRoomPlacementGate(viewItems, W, missing).check().ok, 'missing compact source fails closed');
  const absent = makeRoomPlacementGate(viewItems, W).check();
  check(!absent.ok && absent.reason.includes('没有画出任何实体'), 'empty original chunks without worker metadata still fail');
  equivalent();
  const legacy = viewItems.map(p => ({ ...p, grids: undefined }));
  const disabled = makeRoomPlacementGate(legacy, W).snapshot();
  check(disabled === null, 'legacy layout has no formal voxel gate to transfer');
  check(makeRoomPlacementGate(legacy, W, disabled).check().ok, 'legacy view does not invent a gate from empty metadata');
  return checks;
}
