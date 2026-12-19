// Real-operation adapter: raw voxel bounds + trusted contract reservations -> continuous room gate.
// No personal data or writes. Initial build, restore and F-placement use the SAME check().
import { drawnCells } from './furniture_geometry.js';
import { checkRoomPlacement } from './furniture_placement.js';
import { furnitureKind, furniturePose } from './furniture_spec.js';

// Retain only actual occupied cells which attain an extremum. Their enclosing rectangle is
// EXACTLY the full voxel rectangle used by placementFootprint; this avoids rescanning 30k cells per frame.
function extremalGrids(grids) {
  const selected = [], extremes = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
  for (const g of Object.values(grids)) for (const row of g.cells()) {
    if (!row[3]) continue;
    const lo = [row[0] * g.s, g.oy + row[1] * g.s, row[2] * g.s];
    for (let a = 0; a < 3; a++) for (const upper of [false, true]) {
      const i = a + (upper ? 3 : 0), v = lo[a] + (upper ? g.s : 0);
      if (upper ? v > extremes[i] : v < extremes[i]) { extremes[i] = v; selected[i] = { g, row: row.slice() }; }
    }
  }
  return selected.filter(Boolean).map(({ g, row }) => ({ s: g.s, oy: g.oy, *cells() { yield row; } }));
}
// These two guard voxels are NOT author geometry. They conservatively encode the framework's
// seat/exit reservation, transformed from the frozen contract, rounded outwards by <= 1 mm.
function reservationGrid(p, m) {
  const { kind, rotation = 0, bedAccessSide = '-z', origin } = p.placement;
  const spec = furnitureKind(kind, { bedAccessSide }), [x0, z0, x1, z1] = spec.collision;
  const pose = furniturePose({ rotation }), corners = [[x0, z0], [x1, z0], [x0, z1], [x1, z1]]
    .map(([x, z]) => pose.point([x, 0, z]));
  const s = 0.001 / m, lo = [Math.min(...corners.map(v => v[0])) / m + origin[0],
    Math.min(...corners.map(v => v[2])) / m + origin[2]],
    hi = [Math.max(...corners.map(v => v[0])) / m + origin[0], Math.max(...corners.map(v => v[2])) / m + origin[2]];
  return { s, oy: origin[1], *cells() {
    yield [Math.floor((lo[0] + 1e-8) / s), 0, Math.floor((lo[1] + 1e-8) / s), 1];
    yield [Math.ceil((hi[0] - 1e-8) / s) - 1, 0, Math.ceil((hi[1] - 1e-8) / s) - 1, 1];
  } };
}
export function makeRoomPlacementGate(items, W, cachedSources) {
  const H = W.house, m = W.metersPerUnit;
  // Isolated non-room unit fixtures do not pretend to be a complete yard.
  if (!H?.rooms || (!cachedSources && !items.some(p => p.grids))) return { check: () => ({ ok: true, rooms: [] }), snapshot: () => null };
  const sources = new Map();
  for (const p of items) {
    if (p.fixed || p.book || p.noCollision) continue;
    // Only the worker-to-view path supplies these framework-owned, already checked sources.
    // Keep the very same occupied extrema + contract reservations for later load/F checks.
    if (cachedSources) {
      const source = cachedSources[p.id];
      sources.set(p, !source ? { error: '家具缺少正式摆放检查来源：' + p.id } : source.error ? { error: source.error } : {
        geometry: structuredClone(source.geometry),
        grids: source.grids.map(g => ({ s: g.s, oy: g.oy, *cells() { yield* g.rows; } })),
      });
      continue;
    }
    const origin = p.object.position.toArray(), geometry = { metersPerUnit: m, origin };
    if (!p.grids) { sources.set(p, { error: '家具缺少实际方块，不能检查摆放：' + p.id }); continue; }
    try {
      drawnCells(p.grids, geometry); // Fail closed on malformed or empty actual sources.
      const grids = extremalGrids(p.grids);
      if (p.placement) grids.push(reservationGrid(p, m));
      sources.set(p, { grids, geometry });
    } catch (e) { sources.set(p, { error: e.message }); }
  }
  function check({ bodyWidth } = {}) {
    const reports = [], z0 = H.z0 + H.wall;
    for (let i = 0; i < H.rooms.length; i++) {
      const [a, b] = H.rooms[i], width = (b - a) * m, depth = (H.z1 - H.wall - z0) * m;
      const rows = []; let lamps = 0;
      for (const p of items) {
        if (p.fixed || p.book || p.noCollision) continue;
        const box = p.bounds;
        if (!box || box[2] <= a || box[0] >= b || box[3] <= z0 || box[1] >= H.z1 - H.wall) continue;
        const source = sources.get(p);
        if (!source || source.error) return { ok: false, reason: source?.error || '家具没有几何来源', item: p.id, rooms: reports };
        const pos = p.object.getWorldPosition(p.object.position.clone());
        if (Math.abs(pos.y - H.floor) * m > 0.02) return { ok: false, reason: '房间家具必须站在地板上', item: p.id, rooms: reports };
        rows.push({ id: p.id, ...source, at: { x: (pos.x - a) * m, z: (pos.z - z0) * m, rotation: p.object.rotation.y } });
        // Count installed illuminating emitters, even if temporarily off. Screen paint is not a light.
        lamps += p.lights?.length || (p.shape?.kind === 'lamp' ? 1 : 0);
      }
      if (lamps > 4) return { ok: false, reason: `room-${i + 1} 最多 4 盏照明灯（台灯也算），当前 ${lamps} 盏`, rooms: reports };
      const doorZ = Math.floor(H.z1 - 0.5) + 1 - H.wall - H.doorIn - 0.03 / m;
      const result = checkRoomPlacement({ bounds: [0, 0, width, depth], items: rows, bodyWidth, doors: [
        { id: 'front', center: [(H.doors[i] - a) * m, (doorZ - z0) * m], inward: [0, -1], width: H.doorW * m,
          inset: (H.z1 - H.wall - doorZ) * m, swingDepth: 0 },
        { id: 'back', center: [(H.backDoors[i] - a) * m, 0], inward: [0, 1], width: H.doorW * m, slideTravel: 0.72 },
      ] });
      reports.push({ room: `room-${i + 1}`, lamps, ...result });
      if (!result.ok) return { ok: false, reason: `room-${i + 1}：${result.issues[0].reason}`, item: result.issues[0].item,
        room: i + 1, rooms: reports };
    }
    return { ok: true, rooms: reports };
  }
  // Plain data for postMessage only; never put a trust flag into disk recipes or saved layouts.
  const snapshot = () => Object.fromEntries([...sources].map(([p, source]) => [p.id, source.error ? { error: source.error } : {
    geometry: structuredClone(source.geometry),
    grids: source.grids.map(g => ({ s: g.s, oy: g.oy, rows: [...g.cells()].map(row => row.slice()) })),
  }]));
  return { check, snapshot };
}
