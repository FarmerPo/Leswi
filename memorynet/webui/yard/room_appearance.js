// One owner drawing entry, one spec envelope gate, one renderer. Metadata remains in public recipes.
import * as R from './yard_room_things.js';
import { FURNITURE_SPEC as S, furnitureKind } from './furniture_spec.js';
import { checkDrawingBox } from './furniture_geometry.js';
import { furnitureStyle } from './furniture_styles.js';
import { isDecor, makeDecor, drawDecorPlain } from './yard_room_decor.js';

export function appearancePalette(room, n) {
  const out = {};
  for (const [name, value] of Object.entries(room.materials || {})) {
    if (!/^[a-z][a-z0-9_]*$/i.test(name) || !/^#[0-9a-f]{6}$/i.test(value)) throw Error('房间材质需要名字和 #rrggbb 颜色：' + name);
    out[`room${n}material_${name}`] = [value, 0.012];
  }
  return out;
}
export function roomMaterialColors(C, room, n) {
  return { ...C, ...Object.fromEntries(Object.keys(room.materials || {}).map(k => [k, C[`room${n}material_${k}`] ?? C[k]])) };
}
const empty = () => ({ G1: { box() {} }, G05: { box() {} } });
function recipe(kind, grids, C, at, options) {
  if (kind === 'bed') return R.makeBed(grids, C, at, { ...options.style, bedAccessSide: options.bedAccessSide });
  if (kind === 'chair') return R.makeRoomChair(grids, C, at, { contract: options.contract });
  if (kind === 'desk') return R.makeWorkstation(grids, C, at, { owner: options.room?.owner, id: options.id });
  if (kind === 'lamp') return R.makeNightstandLamp(grids, C, at, options.lights);
  if (isDecor(kind)) return makeDecor(kind, at);
  return options.context?.variant === 'slider' ? R.makeSlidingLeaf(grids, C, at, options.context) : R.makeDoorLeaf(grids, C, at, options.context);
}
// Capture existing common recipes into the same metre-valued box path, not a second owner API.
function commonDraw(kind, { box, colors: C, context, style }) {
  if (['floor', 'wall', 'baseboard'].includes(kind)) return false;
  if (isDecor(kind)) { drawDecorPlain(kind, { box, colors: C, style }); return true; }
  const unit = R.ROOM_M, side = context.side || 1, shift = kind === 'door' && context.variant === 'slider' ? side * R.SLIDER.w / 2 : 0;
  const capture = { box(x0, y0, z0, x1, y1, z1, color) {
    let b = [x0 * unit - shift, y0 * unit, z0 * unit, x1 * unit - shift, y1 * unit, z1 * unit];
    if (kind === 'chair') { b = [-b[3], b[1], -b[5], -b[0], b[4], -b[2]]; if (b[4] > 0.43 && b[4] < 0.46) b[4] = 0.43; }
    const col = typeof color === 'function' ? (x, y, z, ...indices) => color((kind === 'chair' ? -x : x + shift) / unit, y / unit, (kind === 'chair' ? -z : z) / unit, ...indices) : color;
    box(...b, col);
  } };
  if (kind === 'desk') { box(-0.6, 0.71, -0.3, 0.6, 0.74, 0.3, C.plank2); for (const x of [-0.55, 0.55]) for (const z of [-0.25, 0.1]) box(x - 0.017, 0, z - 0.017, x + 0.017, 0.71, z + 0.017, C.iron); }
  else if (kind === 'computer') { box(-0.25, 0.74, 0.165, 0.25, 0.765, 0.3, C.cream); box(-0.26, 0.86, -0.17, 0.26, 1.2, -0.13, C.iron); }
  else recipe(kind, { G1: capture, G05: capture }, C, {}, { style, context });
  return true;
}
export function drawRoomKind(kind, grids, C, at = {}, options = {}) {
  const { source, context = {}, style = {}, mask, grid = grids.G05 } = options;
  const spec = furnitureKind(kind, context), P = R.place(at), records = [];
  const args = { colors: C, spec: Object.freeze({ ...S, [kind]: spec, surface: Object.freeze({ width: spec.envelope[3], depth: spec.envelope[5], height: spec.envelope[4], ...context, envelope: spec.envelope }) }), context: Object.freeze({ ...context }), style,
    box(...a) { checkDrawingBox(kind, a.slice(0, 6), a[6], context); records.push(a); } };
  const result = source?.draw(kind, args);
  if (result === false && records.length) throw Error(kind + ' 返回未绘制却留下了实体');
  if (!records.length) {
    if (result !== false && source) throw Error(kind + ' 没有绘制实体，未实现的种类须返回 false');
    if (!commonDraw(kind, args)) {
      const color = C[kind]; if (color) args.box(...spec.envelope, color); else return false;
    }
  }
  const allowed = new Map(), u = v => v / R.ROOM_M;
  for (const record of records) {
    const b = record.slice(0, 6), color = record[6];
    if (!mask) {
      // Contact patches touching a primitive edge need the neighbouring voxel, not author padding outside the envelope.
      for (const surface of spec.surfaces) if (Math.abs(b[surface.axis + 3] - surface.plane) < 1e-9) {
        const axes = [0, 1, 2].filter(a => a !== surface.axis);
        axes.forEach((axis, j) => { if (Math.abs(b[axis] - surface.span[j]) < 1e-9) b[axis] -= grid.s * R.ROOM_M / 2;
          if (Math.abs(b[axis + 3] - surface.span[j + 2]) < 1e-9) b[axis + 3] += grid.s * R.ROOM_M / 2; });
      }
      P.box(grid, ...b.map(u), typeof color === 'function' ? (x, y, z, ...ijk) => { const value = color(x * R.ROOM_M, y * R.ROOM_M, z * R.ROOM_M, ...ijk); if (!Number.isFinite(value) || value < 0) throw Error(kind + ' 颜色函数返回无效值'); return value; } : color);
    } else {
      const writes = [];
      P.box({ box(x0, y0, z0, x1, y1, z1) {
        const [ia, ib] = grid.r(x0, x1), [ja, jb] = grid.r(y0, y1, grid.oy), [ka, kb] = grid.r(z0, z1);
        for (let i = ia; i <= ib; i++) for (let j = ja; j <= jb; j++) for (let k = ka; k <= kb; k++) {
          const key = `${i},${j},${k}`, x = (i + 0.5) * grid.s, y = grid.oy + (j + 0.5) * grid.s, z = (k + 0.5) * grid.s;
          if (!allowed.has(key)) allowed.set(key, Boolean(grid.get(i, j, k) && mask(grid.get(i, j, k), x, y, z)));
          if (allowed.get(key)) { const [lx, lz] = P.local(x, z); writes.push([i, j, k, typeof color === 'function' ? color(lx * R.ROOM_M, (y - P.y) * R.ROOM_M, lz * R.ROOM_M, i, j, k) : color]); }
        }
      } }, ...b.map(u), color);
      for (const row of writes) { if (!Number.isFinite(row[3]) || row[3] < 0) throw Error(kind + ' 颜色函数返回无效值'); if (row[3]) grid.set(...row); }
    }
  }
  return true;
}
export function makeRoomThing(kind, grids, C, at, options = {}) {
  const room = options.room || {}, source = options.source || (room.owner ? furnitureStyle(room.style || room.owner) : null);
  const shape = recipe(kind, empty(), C, at, options), transform = { ...at, rot: (at.rot || 0) + (['chair', 'desk'].includes(kind) ? 180 : 0) };
  if (kind === 'door' && options.context?.variant === 'slider') { const P = R.place(at), [x, z] = P.world((options.context.side || 1) * R.SLIDER.w / R.ROOM_M / 2, 0); transform.x = x; transform.z = z; }
  for (const part of kind === 'desk' ? ['desk', 'computer'] : [kind]) drawRoomKind(part, grids, C, transform, { ...options, source });
  return shape;
}
export function drawRoomSurfaces(grids, C, W, rooms, linen, dado) {
  const H = W.house, m = W.metersPerUnit;
  H.rooms.forEach(([a, b], i) => {
    const room = rooms[i], source = furnitureStyle(room.style || room.owner), colors = roomMaterialColors(C, room, i + 1), z0 = H.z0 + H.wall, z1 = H.z1 - H.wall;
    const width = (b - a) * m, depth = (z1 - z0) * m, painted = new Set();
    drawRoomKind('floor', grids, colors, { x: a, y: H.floor, z: z0 }, { source, grid: grids.G2F, context: { width, depth },
      mask: (_, x, y, z) => x >= a && x <= b && z >= z0 && z <= z1 && y <= H.floor });
    for (const [side, x, z, rot, w] of [['north', b, z0, 180, width], ['east', b, z1, 90, depth], ['south', a, z1, 0, width], ['west', a, z0, 270, depth]])
      for (const kind of ['wall', 'baseboard']) drawRoomKind(kind, grids, colors, { x, y: H.floor, z, rot }, { source, grid: grids.G1, context: { width: w, side },
        mask: (old, x, y, z) => { const key = `${x},${y},${z}`; const own = old === linen[i + 1] || old === dado[i + 1] || painted.has(key); if (own) painted.add(key); return own && y >= H.floor && y <= H.floor + furnitureKind(kind).envelope[4] / m; } });
  });
}
