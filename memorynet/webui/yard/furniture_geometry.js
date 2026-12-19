// Inspect actual occupied Grid cells, not a recipe's returned rect/boxes/userData.
// The current yard's furniture renderer consumes these same cells. Mesh-only styles
// must get a geometry adapter before admission; an unsupported source fails closed.
import { FURNITURE_SPEC, furnitureKind } from './furniture_spec.js';
const finite = a => Array.isArray(a) && a.every(Number.isFinite);
const intersects = (a, b) => [0, 1, 2].every(i => a[i] < b[i + 3] - 1e-9 && a[i + 3] > b[i] + 1e-9);
export function drawnCells(grids, { metersPerUnit, origin = [0, 0, 0] } = {}) {
  if (!Number.isFinite(metersPerUnit) || metersPerUnit <= 0 || !finite(origin) || origin.length !== 3) throw Error('实际几何的比例或原点无效');
  if (!grids || typeof grids !== 'object' || !Object.keys(grids).length) throw Error('缺少实际绘制的方块网格');
  const cells = [], bounds = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
  for (const g of Object.values(grids)) {
    if (!g || typeof g.cells !== 'function' || !Number.isFinite(g.s) || g.s <= 0 || !Number.isFinite(g.oy)) throw Error('仅接受实际绘制的方块网格，不能用作者填的碰撞盒代替');
    for (const row of g.cells()) {
      const [i, j, k, color] = row;
      if (![i, j, k].every(Number.isInteger) || !Number.isFinite(color)) throw Error('绘制网格含无效方块');
      if (!color) continue;
      const lo = [i * g.s, g.oy + j * g.s, k * g.s].map((v, a) => (v - origin[a]) * metersPerUnit);
      const b = [...lo, ...lo.map(v => v + g.s * metersPerUnit)];
      if (!finite(b)) throw Error('绘制网格含无效方块');
      cells.push(b);
      for (let a = 0; a < 3; a++) { bounds[a] = Math.min(bounds[a], b[a]); bounds[a + 3] = Math.max(bounds[a + 3], b[a + 3]); }
      if (cells.length > 250000) throw Error('家具方块过多，请拆分或简化后检查');
    }
  }
  if (!cells.length) throw Error('家具没有画出任何实体');
  return { cells, bounds };
}
// Exact rectangle-union coverage of every required contact patch, not point sampling.
// This is a static voxel-shape gate, not proof of body-animation safety.
function missingSurface(cells, surface, tolerance) {
  const a = surface.axis, axes = [0, 1, 2].filter(v => v !== a), r = surface.span, patches = [];
  for (const b of cells) {
    const p = [Math.max(r[0], b[axes[0]]), Math.max(r[1], b[axes[1]]),
      Math.min(r[2], b[axes[0] + 3]), Math.min(r[3], b[axes[1] + 3])];
    if (p[2] - p[0] <= 1e-9 || p[3] - p[1] <= 1e-9) continue;
    // A higher object obscures contact even if a good surface lies beneath it.
    if (b[a + 3] > surface.plane + tolerance + 1e-9) return [p[0], p[1]];
    if (b[a + 3] >= surface.plane - tolerance - 1e-9) patches.push(p);
  }
  const xs = [...new Set([r[0], r[2], ...patches.flatMap(p => [p[0], p[2]])])].sort((a, b) => a - b);
  for (let i = 1; i < xs.length; i++) {
    if (xs[i] - xs[i - 1] <= 1e-9) continue;
    const x = (xs[i] + xs[i - 1]) / 2;
    const spans = patches.filter(p => p[0] <= x && p[2] >= x).map(p => [p[1], p[3]]).sort((a, b) => a[0] - b[0]);
    let covered = r[1];
    for (const [lo, hi] of spans) { if (lo > covered + 1e-9) break; covered = Math.max(covered, hi); }
    if (covered < r[3] - 1e-9) return [x, covered];
  }
  return null;
}
export function checkFurnitureGeometry(kind, grids, options) {
  const spec = furnitureKind(kind, options), issues = [];
  let geometry;
  try { geometry = drawnCells(grids, options); }
  catch (e) { return { ok: false, draft: true, issues: [{ code: 'geometry', reason: e.message }] }; }
  const { bounds, cells } = geometry, tolerance = FURNITURE_SPEC.geometryTolerance;
  if ([0, 1, 2].some(i => bounds[i] < spec.envelope[i] - tolerance - 1e-9 || bounds[i + 3] > spec.envelope[i + 3] + tolerance + 1e-9))
    issues.push({ code: 'envelope', reason: spec.label + '实际画出的外形超出规格', bounds });
  for (const zone of spec.empty) {
    const hit = cells.find(b => intersects(b, zone.box));
    if (hit) issues.push({ code: 'clearance', reason: '外形侵入' + zone.label, zone: zone.label, cell: hit });
  }
  for (const surface of spec.surfaces) {
    const missing = missingSurface(cells, surface, tolerance);
    if (missing) issues.push({ code: 'surface', reason: surface.label + '缺少实体接触面或高度不符', surface: surface.label, at: missing });
  }
  return { ok: issues.length === 0, draft: true, version: FURNITURE_SPEC.version, bounds, cellCount: cells.length, issues };
}

export function checkDrawingBox(kind, box, color, options = {}) {
  const { envelope, label } = furnitureKind(kind, options);
  if (!finite(box) || box.length !== 6 || ![0, 1, 2].every(i => box[i] < box[i + 3]) ||
    !(typeof color === 'function' || Number.isFinite(color) && color > 0)) throw Error(label + ' 绘制了无效方块或颜色');
  if ([0, 1, 2].some(i => box[i] < envelope[i] - 1e-9 || box[i + 3] > envelope[i + 3] + 1e-9))
    throw Error(label + ' 绘制超出 furniture_spec 外框：' + JSON.stringify(box));
}
