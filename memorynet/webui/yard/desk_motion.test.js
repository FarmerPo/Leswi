import { BODY_FILES, roomFurniture, checkDeskMotion } from './furniture_rehearsal.js';
import { furnitureStyle } from './furniture_styles.js';
import { blockBody } from './motion_check_body.js';

// One real phase-2 room per browser run keeps every body's rejection in the report.
export async function runFurnitureRehearsalTests() {
  let checks = 0;
  const assert = (ok, message) => { checks++; if (!ok) throw Error(message); };
  const room = Number(new URL(import.meta.url).searchParams.get('room'));
  assert(Number.isInteger(room) && room >= 1 && room <= 4, 'choose one of the four real rooms');
  const owner = ['claude', 'gpt', 'codex', 'deepseek'][room - 1];
  const preview = roomFurniture(room - 1, furnitureStyle(owner)), rows = [];
  for (const file of BODY_FILES) {
    const body = blockBody(await (await fetch('./codex_sf/' + file)).json(), file);
    const sizes = body.parts.map(p => p.size.toArray());
    const scales = body.rest.map(p => p.b.scale.toArray());
    const row = checkDeskMotion(body, preview.items);
    assert(row.frames === 454 && row.fps === 60, 'check sit/type/stand including the final frame');
    assert(row.collision.toleranceMetres === 0.001 && row.floor.toleranceMetres === 0.001, 'retain the one-millimetre furniture and floor checks');
    assert(row.visualReview.softMetres === 0.02 && row.visualReview.tailAndHairTipMetres === 0.03 && row.visualReview.ok === null, 'user thresholds never substitute for visible-window review');
    assert(row.accessoryCollision.rawIssues.every(h => h.toleranceMetres >= 0.001) && row.floor.rawIssues.every(h => h.toleranceMetres >= 0.001), 'retain every strict geometric depth with its part-specific review line');
    assert(JSON.stringify(sizes) === JSON.stringify(body.parts.map(p => p.size.toArray())), 'keep every body and clothing cuboid');
    assert(JSON.stringify(scales) === JSON.stringify(body.rest.map(p => p.b.scale.toArray())), 'never scale any body joint');
    assert(row.maximumRootRise <= 1e-9, 'never raise the body above its standing root');
    assert(row.ok === (row.contact.ok && row.collision.ok && row.selfCollision.ok && !row.accessoryCollision.blockingIssues.length && !row.floor.blockingIssues.length && row.seatSupport.ok), 'hard collision, contact and support failures still reject the motion');
    assert(row.clothCollision.blocking === false && row.clothCollision.gpuVerified === false, 'soft geometry is reported for real-window review');
    assert(!row.collision.issues.some(h => h.role === 'skirt') && !row.selfCollision.issues.some(h => h.a === 'skirt' || h.b === 'skirt'), 'cloth has its own report');
    assert(Array.isArray(row.instability), 'record post-constraint frame jumps separately');
    assert(Object.values(row.smoothness).every(Number.isFinite), 'retain measured soft-part jumps for visual review without rejecting the motion');
    assert(row.selfCollision.ok, 'upper arms clear the capelet throughout sit/type/stand');
    assert(body.person.chair === undefined && body.person.deskHands === undefined, 'restore the interaction context');
    rows.push(row);
  }
  const handsAccepted = rows.every(r => r.contact.ok && !r.collision.issues.some(h => h.role === 'hand'));
  return { ok: true, checks, room, owner, rows, handsAccepted,
    motionAccepted: rows.every(r => r.ok), integrated: false };
}
