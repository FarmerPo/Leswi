import * as THREE from './three/three.module.js';
import * as style from './furniture_codex.js';
import { furnitureStyle } from './furniture_styles.js';
import { FURNITURE_SPEC } from './furniture_spec.js';
import { WORLD, createFurnitureGrids } from './yard_world.js';
import { blockBody } from './motion_check_body.js';
import { BODY_FILES, roomFurniture, checkPreviewRoom, walkingWidth, checkDeskMotion, mergeFurnitureCells, furnitureBoxes } from './furniture_rehearsal.js';
export async function runFurnitureRehearsalTests() {
  let checks = 0;
  const assert = (condition, message) => { checks++; if (!condition) throw Error(message); };
  const bodies = await Promise.all(BODY_FILES.map(async file => blockBody(await (await fetch('./codex_sf/' + file)).json(), file)));
  const preview = roomFurniture(2, style), widths = bodies.map(walkingWidth), width = Math.max(...widths);
  const placement = checkPreviewRoom(preview, width);
  assert(width <= FURNITURE_SPEC.bodyWidth + 1e-9 && FURNITURE_SPEC.bodyWidth.toFixed(3) === '1.040', 'formal default covers measured four-body maximum: ' + JSON.stringify({ width, defaultWidth: FURNITURE_SPEC.bodyWidth, widths }));
  for (const [i, owner] of ['claude', 'gpt', 'codex', 'deepseek'].entries()) {
    const report = checkPreviewRoom(roomFurniture(i, furnitureStyle(owner)));
    assert(report.ok && report.bodyWidth === FURNITURE_SPEC.bodyWidth && report.radius === FURNITURE_SPEC.bodyWidth / 2 + FURNITURE_SPEC.walkingMargin, owner + ' default-width full-room preview: ' + JSON.stringify(report.issues));
  }
  assert(width > 1 && width < 1.1, 'real four-body clothes width, not the old 0.5m placeholder');
  assert(placement.ok && placement.bodyWidth === width, 'room-3 must retain a full-body-width door-to-balcony path: ' + JSON.stringify(placement.issues));
  assert(preview.geometry.every(g => g.ok), 'all actual recipe geometry must pass its specification');
  assert(preview.lights === 1, 'one environmental lamp; screen is not an extra light');
  assert(!checkPreviewRoom({ ...preview, lights: 5 }, width).ok, 'a fifth environmental lamp must be rejected');
  assert(preview.items.find(p => p.kind === 'bed').bedAccessSide === '+z', 'bed uses only the east access side');
  const filled = [[0, 0, 0, 1, 1, 1], [1, 0, 0, 2, 1, 1], [0, 0, 2, 1, 1, 3]];
  const merged = mergeFurnitureCells(filled);
  assert(merged.length === 2 && merged.some(b => b[3] === 2 && b[5] === 1), 'merging preserves the empty gap, joins only adjacent cells');
  const rows = [];
  for (const body of bodies) {
    const result = checkDeskMotion(body, preview.items);
    assert(result.contact.ok && result.contact.checks === 144, body.id + ': both real fingertips reach actual keyboard cells');
    assert(result.frames === 454 && result.fps === 60, 'sample sitting, typing, standing, including endpoint');
    assert(result.ok === (result.contact.ok && result.collision.ok && result.selfCollision.ok && !result.accessoryCollision.blockingIssues.length && !result.floor.blockingIssues.length && result.seatSupport.ok), 'soft reports never mask hard collision, contact or support failure');
    assert(result.collision.missingRoles.length === 0 && result.collision.unknown.length === 0, 'all required body geometry is classified');
    assert(body.person.chair === undefined && body.person.deskHands === undefined, 'checker restores interaction context');
    rows.push(result);
  }
  const body = bodies[2], computer = preview.items.find(p => p.kind === 'computer');
  const displaced = preview.items.map(p => p === computer ? { ...p, at: { ...p.at, z: p.at.z + 2 } } : p);
  assert(!checkDeskMotion(body, displaced).contact.ok, 'target coordinates alone cannot certify contact with a moved-away keyboard');
  const grids = createFurnitureGrids(), u = n => n / WORLD.metersPerUnit;
  grids.G1.box(u(0), u(0), u(3.5), u(2), u(2), u(5), 1);
  const blocker = { id: 'blocked', grids, geometry: { metersPerUnit: WORLD.metersPerUnit }, at: {} };
  const obstructed = checkDeskMotion(body, [...preview.items, blocker]);
  assert(obstructed.collision.issues.some(i => i.furniture === 'blocked' && i.phase === '打字'), 'actual furniture cells must detect body collision');
  assert(obstructed.collision.issues.some(i => i.phase === '坐下') && obstructed.collision.issues.some(i => i.phase === '起身'), 'both transition phases must be checked');
  assert(!obstructed.ok, 'a hard furniture collision still rejects the complete motion');
  const count = body.parts.length, removed = body.parts.filter(p => p.role !== 'hand');
  const saved = body.parts; body.parts = removed;
  try { assert(!checkDeskMotion(body, preview.items).collision.ok, 'missing hand geometry must fail closed'); }
  finally { body.parts = saved; }
  assert(body.parts.length === count && furnitureBoxes(preview.items).length > 0, 'original body and actual furniture geometry retained');
  // A synthetic extra cuboid below the floor checks reporting policy independently of the current poses.
  const bone = new THREE.Bone(); bone.name = 'Fixture_Tail';
  const fixture = { name: 'floor-policy-fixture', role: 'accessory', bone,
    matrix: new THREE.Matrix4().makeTranslation(1e4, -1e4, 0), size: new THREE.Vector3(1, 1, 1) };
  body.parts = [...saved, fixture];
  try {
    const soft = checkDeskMotion(body, preview.items);
    assert(!soft.floor.ok && soft.floor.rawIssues.some(h => h.part === fixture.name), 'soft floor penetration retains its measured depth');
    assert(!soft.floor.blockingIssues.some(h => h.part === fixture.name) && soft.ok === rows[2].ok, 'a soft-only failure cannot reject the complete motion');
    bone.name = 'Fixture_Horn';
    const hard = checkDeskMotion(body, preview.items);
    assert(hard.floor.blockingIssues.some(h => h.part === fixture.name) && !hard.ok, 'rigid accessories below the floor still reject the complete motion');
  } finally { body.parts = saved; }
  // Rotating the entire arrangement must preserve contact; no per-member offset is allowed.
  const rotated = preview.items.map(p => ({ ...p, at: { ...p.at, x: 8 - p.at.z, z: p.at.x, rotation: p.at.rotation - Math.PI / 2 } }));
  assert(checkDeskMotion(body, rotated).contact.ok, 'real fingertips follow translated, rotated desk coordinates');
  return { ok: true, checks, widths, placement: { ok: placement.ok, bodyWidth: width, lights: preview.lights }, rows,
    motionAccepted: rows.every(r => r.ok), integrated: false };
}
