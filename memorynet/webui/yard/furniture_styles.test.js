import { drawRoomKind } from './room_appearance.js';
// Registry admission: all four delivered styles, real Grid, no full-yard bake or personal layout.
import { WORLD, createFurnitureGrids } from './yard_world.js';
import { ROOM_THING_COLORS } from './yard_room_things.js';
import { FURNITURE_SPEC } from './furniture_spec.js';
import { checkFurnitureGeometry } from './furniture_geometry.js';
import { FURNITURE_STYLES, furnitureStyle, ROOM_PHASE2_ENABLED } from './furniture_styles.js';
import * as claude from './furniture_claude.js';
import * as gpt from './furniture_gpt.js';
import * as codex from './furniture_codex.js';
import * as deepseek from './furniture_deepseek.js';

export function runFurnitureStyleTests() {
  let checks = 0;
  const check = (ok, name) => { checks++; if (!ok) throw Error(name); };
  const m = WORLD.metersPerUnit;
  const colors = Object.fromEntries(ROOM_THING_COLORS.map((name, i) => [name, i + 1]));
  check(!ROOM_PHASE2_ENABLED, 'registration does not enable collective integration');
  check(Object.keys(FURNITURE_STYLES).join() === 'claude,gpt,codex,deepseek', 'all four owners retain their slots');
  let threw = false;
  try { furnitureStyle('unknown-owner'); } catch { threw = true; }
  check(threw, 'unknown owner fails closed');
  for (const [owner, delivered] of Object.entries({ claude, gpt, codex, deepseek })) {
    const style = furnitureStyle(owner);
    check(style === FURNITURE_STYLES[owner] && style.file === `furniture_${owner}.js` && style.ready, owner + ' registered');
    check(style.draw === delivered.draw, owner + ' delivered functions, not substitutes');
    for (const kind of ['desk', 'computer']) {
    // Exercise the identical draw entry used by rehearsal and production.
    const raw = createFurnitureGrids();
    drawRoomKind(kind, raw, colors, {}, { source: style });
    const report = checkFurnitureGeometry(kind, raw, { metersPerUnit: m });
    check(report.ok, owner + ' ' + kind + ' rehearsal: ' + JSON.stringify(report));
    for (const origin of [[0, 0, 0], [0.25, 0, -0.25], [0.5, 0, 0.5], [-0.25, 0.25, 0.25], [0.75, -0.25, -0.5]]) {
      const grids = createFurnitureGrids(), used = [];
      drawRoomKind(kind, grids, colors, { x: origin[0], y: origin[1], z: origin[2] }, { source: { draw(k, args) { return style.draw(k, { ...args, box(...a) { used.push(a[6]); args.box(...a); } }); } } });
       check(used.length > 0 && used.every(c => typeof c === 'function' || (Number.isFinite(c) && c > 0)), owner + ' colours registered (actual cell values validated below)');
      const result = checkFurnitureGeometry(kind, grids, { metersPerUnit: m, origin });
      check(result.ok, owner + ' ' + kind + ' origin ' + origin + ': ' + JSON.stringify(result));
    }
  }
  }
  return { ok: true, checks, owners: Object.keys(FURNITURE_STYLES), geometrySource: 'yard_world.Grid', integrated: false };
}
