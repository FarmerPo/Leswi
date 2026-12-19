// Standalone phase-one gate. Nothing is committed or moved here.
// All coordinates are metres in one room frame; rotation is arbitrary radians.
import { FURNITURE_SPEC, furnitureKind, furniturePose } from './furniture_spec.js';
import { drawnCells } from './furniture_geometry.js';
const EPS = 1e-9;
const dot = (a, b) => a[0] * b[0] + a[1] * b[1];
const sub = (a, b) => [a[0] - b[0], a[1] - b[1]];
const cross = (a, b) => a[0] * b[1] - a[1] * b[0];
const rect = r => [[r[0], r[1]], [r[2], r[1]], [r[2], r[3]], [r[0], r[3]]];
const pointSegment2 = (p, a, b) => {
  const d = sub(b, a), len = dot(d, d), t = len ? Math.max(0, Math.min(1, dot(sub(p, a), d) / len)) : 0;
  const v = [p[0] - a[0] - d[0] * t, p[1] - a[1] - d[1] * t]; return dot(v, v);
};
function segmentsCross(a, b, c, d) {
  const ab = sub(b, a), cd = sub(d, c), den = cross(ab, cd);
  if (Math.abs(den) < EPS) return [pointSegment2(a, c, d), pointSegment2(b, c, d), pointSegment2(c, a, b), pointSegment2(d, a, b)].some(v => v < EPS * EPS);
  const ac = sub(c, a), t = cross(ac, cd) / den, u = cross(ac, ab) / den;
  return t >= -EPS && t <= 1 + EPS && u >= -EPS && u <= 1 + EPS;
}
function inside(p, polygon) {
  const signs = polygon.map((a, i) => cross(sub(polygon[(i + 1) % polygon.length], a), sub(p, a)));
  return signs.every(v => v >= -EPS) || signs.every(v => v <= EPS);
}
function segmentClear(a, b, polygon, radius) {
  if (inside(a, polygon) || inside(b, polygon)) return false;
  for (let i = 0; i < polygon.length; i++) {
    const c = polygon[i], d = polygon[(i + 1) % polygon.length];
    if (segmentsCross(a, b, c, d)) return false;
    const distance = Math.min(pointSegment2(a, c, d), pointSegment2(b, c, d), pointSegment2(c, a, b), pointSegment2(d, a, b));
    if (distance <= radius * radius + EPS) return false;
  }
  return true;
}
function polygonsOverlap(a, b) {
  if (a.some(p => inside(p, b)) || b.some(p => inside(p, a))) return true;
  return a.some((p, i) => b.some((q, j) => segmentsCross(p, a[(i + 1) % a.length], q, b[(j + 1) % b.length])));
}
export function placementFootprint(item) {
  if (!item || typeof item.id !== 'string' || !item.id) throw Error('每件家具需要固定编号');
  const { bounds: b } = drawnCells(item.grids, item.geometry), p = furniturePose(item.at);
  let r = [b[0], b[2], b[3], b[5]];
  if (item.kind !== undefined) {
    const c = furnitureKind(item.kind, item).collision;
    r = [Math.min(r[0], c[0]), Math.min(r[1], c[1]), Math.max(r[2], c[2]), Math.max(r[3], c[3])];
  }
  // A conservative oriented rectangle encloses ALL actual cells, including decoration.
  // It may reject a concave style, but cannot invent a walkable hole inside its bounds.
  return { id: item.id, polygon: rect(r).map(([x, z]) => { const q = p.point([x, 0, z]); return [q[0], q[2]]; }) };
}
function doorway(door, radius, bounds) {
  if (!door || typeof door.id !== 'string' || !door.id || !Array.isArray(door.center) || door.center.length !== 2 ||
      !Array.isArray(door.inward) || door.inward.length !== 2 || ![...door.center, ...door.inward, door.width].every(Number.isFinite) ||
      door.width <= radius * 2) throw Error('门的净宽不足或门的位置无效');
  const n = door.inward, length = Math.hypot(...n);
  if (Math.abs(length - 1) > 1e-6 || (Math.abs(n[0]) > EPS && Math.abs(n[1]) > EPS)) throw Error('房门朝向必须垂直于房间边界');
  const [x, z] = door.center, [x0, z0, x1, z1] = bounds, inset = door.inset ?? 0;
  if (!Number.isFinite(inset) || inset < 0 || inset >= Math.min(x1 - x0, z1 - z0) / 2) throw Error('门洞退入距离无效');
  // The existing front doors are recessed. The framework supplies their measured inset.
  const wallX = x - n[0] * inset, wallZ = z - n[1] * inset;
  const correctWall = (n[0] === 1 && Math.abs(wallX - x0) < EPS) || (n[0] === -1 && Math.abs(wallX - x1) < EPS) ||
    (n[1] === 1 && Math.abs(wallZ - z0) < EPS) || (n[1] === -1 && Math.abs(wallZ - z1) < EPS);
  if (!correctWall) throw Error('门必须对应房间边界及实际退入距离，不能在屋内伪造起终点');
  const swing = door.swingDepth ?? 0, travel = door.slideTravel ?? 0, standing = door.standingDepth ?? Math.max(0.80, radius * 2);
  if (![swing, travel, standing].every(Number.isFinite) || swing < 0 || travel < 0 || standing < radius * 2) throw Error('门前站立或开关空间无效');
  const tangent = [-n[1], n[0]], half = door.width / 2 + travel, depth = Math.max(standing, swing + 0.05);
  const point = (a, b) => [x + tangent[0] * a + n[0] * b, z + tangent[1] * a + n[1] * b];
  const polygon = [[-half, -inset], [half, -inset], [half, depth], [-half, depth]].map(v => point(...v));
  if (polygon.some(p => p[0] < x0 - EPS || p[0] > x1 + EPS || p[1] < z0 - EPS || p[1] > z1 + EPS)) throw Error('门前站立或开关空间超出房间');
  return { id: door.id, polygon, anchor: point(0, Math.max(radius + 0.01, standing / 2)) };
}
export function checkRoomPlacement({ bounds, doors, items, bodyWidth = FURNITURE_SPEC.bodyWidth,
  margin = FURNITURE_SPEC.walkingMargin, step = 0.05 } = {}) {
  const fail = (code, reason, extra = {}) => ({ ok: false, draft: true, issues: [{ code, reason, ...extra }], path: [] });
  if (!Array.isArray(bounds) || bounds.length !== 4 || !bounds.every(Number.isFinite) || bounds[0] >= bounds[2] || bounds[1] >= bounds[3] ||
      !Number.isFinite(bodyWidth) || bodyWidth < FURNITURE_SPEC.minimumBodyWidth || !Number.isFinite(margin) || margin < 0.02 ||
      !Number.isFinite(step) || step <= 0 || step > 0.10 || !Array.isArray(items) || !Array.isArray(doors) || doors.length !== 2)
    return fail('input', '房间需要有效边界、前后两扇门、家具清单及足够的身宽');
  const radius = bodyWidth / 2 + margin, [x0, z0, x1, z1] = bounds;
  let obstacles, entries;
  try {
    obstacles = items.map(placementFootprint); entries = doors.map(d => doorway(d, radius, bounds));
    if (new Set(obstacles.map(o => o.id)).size !== obstacles.length || new Set(entries.map(o => o.id)).size !== 2) throw Error('家具或门的固定编号重复');
  } catch (e) { return fail('geometry', e.message); }
  for (const obstacle of obstacles) {
    if (obstacle.polygon.some(p => p[0] < x0 - EPS || p[0] > x1 + EPS || p[1] < z0 - EPS || p[1] > z1 + EPS))
      return fail('outside', '家具或其座位、起身空间超出房间', { item: obstacle.id });
    for (const door of entries) if (polygonsOverlap(obstacle.polygon, door.polygon))
      return fail('door', '家具挡住门前站立或开关空间', { item: obstacle.id, door: door.id });
  }
  const inBounds = p => p[0] >= x0 + radius - EPS && p[0] <= x1 - radius + EPS && p[1] >= z0 + radius - EPS && p[1] <= z1 - radius + EPS;
  const clear = (a, b) => inBounds(a) && inBounds(b) && obstacles.every(o => segmentClear(a, b, o.polygon, radius));
  const [start, end] = entries.map(d => d.anchor);
  if (!clear(start, start) || !clear(end, end)) return fail('door', '门前没有足够身宽的站立空间');
  if (clear(start, end)) return { ok: true, draft: true, issues: [], path: [start, end], bodyWidth, radius, visited: 0 };
  // Grid search proposes routes; exact capsule-vs-polygon tests validate EVERY edge.
  // Four neighbours avoid diagonal corner cutting. Narrow valid routes can be conservatively rejected.
  const nx = Math.floor((x1 - x0 - 2 * radius) / step) + 1, nz = Math.floor((z1 - z0 - 2 * radius) / step) + 1;
  if (nx <= 0 || nz <= 0 || nx * nz > 200000) return fail('budget', '房间过窄或检查网格过大');
  const position = id => [x0 + radius + (id % nx) * step, z0 + radius + Math.floor(id / nx) * step];
  const valid = new Int8Array(nx * nz), parent = new Int32Array(nx * nz).fill(-2), queue = [];
  const isFree = id => { if (!valid[id]) valid[id] = clear(position(id), position(id)) ? 1 : -1; return valid[id] === 1; };
  // Connect to the real (off-grid) doorway anchors; never snap past an obstacle.
  const candidates = p => {
    const ix = Math.floor((p[0] - x0 - radius) / step), iz = Math.floor((p[1] - z0 - radius) / step), ids = [];
    for (let z = iz - 1; z <= iz + 2; z++) for (let x = ix - 1; x <= ix + 2; x++) if (x >= 0 && x < nx && z >= 0 && z < nz) ids.push(z * nx + x);
    return ids.filter(id => isFree(id) && clear(p, position(id)));
  };
  for (const id of candidates(start)) { parent[id] = -1; queue.push(id); }
  const goals = new Set(candidates(end)); let finish = -1;
  for (let head = 0; head < queue.length; head++) {
    const id = queue[head]; if (goals.has(id)) { finish = id; break; }
    const x = id % nx, z = Math.floor(id / nx);
    for (const next of [x > 0 ? id - 1 : -1, x + 1 < nx ? id + 1 : -1, z > 0 ? id - nx : -1, z + 1 < nz ? id + nx : -1]) {
      if (next < 0 || parent[next] !== -2 || !isFree(next) || !clear(position(id), position(next))) continue;
      parent[next] = id; queue.push(next);
    }
  }
  if (finish < 0) return fail('route', '从前门到阳台门没有留出足够身宽的连续通路', { items: obstacles.map(o => o.id), bodyWidth, visited: queue.length });
  const path = [end]; for (let id = finish; id >= 0; id = parent[id]) path.push(position(id)); path.push(start); path.reverse();
  if (path.some((p, i) => i && !clear(path[i - 1], p))) return fail('route', '通路逐段复核未通过');
  return { ok: true, draft: true, issues: [], path, bodyWidth, radius, visited: queue.length };
}
