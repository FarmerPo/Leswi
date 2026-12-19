// Layout-only regression, also runnable while an owner's redraw is pending geometry admission.
// Drawing a pending candidate here NEVER grants it readiness or enables the yard switch.
import { FURNITURE_SPEC as S } from './furniture_spec.js';
import ROOMS from './rooms/index.js';
import { FURNITURE_STYLES } from './furniture_styles.js';
import { roomFurniture, checkPreviewRoom } from './furniture_rehearsal.js';
import { placementFootprint } from './furniture_placement.js';

export function runFurnitureRoomPlacementTests() {
  let checks = 0;
  const check = (ok, message) => { checks++; if (!ok) throw Error(message); };
  const rows = [];
  for (const [i, owner] of ['claude', 'gpt', 'codex', 'deepseek'].entries()) {
    const preview = roomFurniture(i, FURNITURE_STYLES[owner]);
    // No explicit bodyWidth/standingDepth override: exercise the production defaults.
    const report = checkPreviewRoom(preview);
    check(report.ok, owner + ' route: ' + JSON.stringify(report.issues));
    check(report.bodyWidth === S.bodyWidth && report.radius === S.bodyWidth / 2 + S.walkingMargin,
      owner + ' uses the unrounded clothed-body maximum');
    check(preview.lights <= 4, owner + ' environmental-light budget');
    // Contact/exit reservations may overlap each other, but the actual furniture must not.
    const boxes = preview.items.map(item => {
      const { polygon } = placementFootprint({ ...item, kind: undefined });
      return { item, b: [Math.min(...polygon.map(p => p[0])), Math.min(...polygon.map(p => p[1])),
        Math.max(...polygon.map(p => p[0])), Math.max(...polygon.map(p => p[1]))] };
    });
    for (let a = 0; a < boxes.length; a++) for (let b = a + 1; b < boxes.length; b++) {
      const x = boxes[a], y = boxes[b];
      if ([x.item.kind, y.item.kind].sort().join() === 'computer,desk') continue;
      const overlap = Math.min(x.b[2], y.b[2]) - Math.max(x.b[0], y.b[0]) > 1e-9 &&
        Math.min(x.b[3], y.b[3]) - Math.max(x.b[1], y.b[1]) > 1e-9;
      check(!overlap, owner + ' actual footprints overlap: ' + x.item.id + '/' + y.item.id);
    }
    rows.push({ owner, bodyWidth: report.bodyWidth, radius: report.radius, pathPoints: report.path.length,
      lamps: preview.lights, ready: FURNITURE_STYLES[owner].ready,
      geometryAccepted: preview.geometry.every(g => g.ok) });
  }
  // Reproduce the old false-positive without writing a layout or relaxing wall/exit clearance.
  const room = ROOMS[3].phase2, savedDesk = room.desk, savedChair = room.chair;
  try {
    // A fixed geometry fixture keeps this regression independent of an owner's ongoing redraw.
    const baseStyle = FURNITURE_STYLES.deepseek;
    const oldStyle = { ...baseStyle, draw(kind, args) {
      baseStyle.draw(kind, args);
      if (kind === 'desk') args.box(-0.50, 0.75, -0.315, -0.47, 0.78, -0.30, args.colors.cream2);
      return true;
    } };
    room.desk = { ...savedDesk, x: 3.69 }; room.chair = { ...savedChair, x: 3.07 };
    let rejected = false;
    try { checkPreviewRoom(roomFurniture(3, oldStyle)); } catch (e) { rejected = e.message.includes('超出 furniture_spec 外框'); }
    check(rejected, 'historical overhanging decoration is now rejected at the common draw gate, before placement');
    room.desk = { ...savedDesk, x: 3.72 }; room.chair = { ...savedChair, x: 3.10 };
    const outside = checkPreviewRoom(roomFurniture(3, baseStyle));
    check(!outside.ok && outside.issues[0].code === 'outside' && outside.issues[0].item === 'room-4-desk', 'valid geometry moved outside the room is rejected by the production placement gate');
  } finally { room.desk = savedDesk; room.chair = savedChair; }
  const repaired = roomFurniture(3, FURNITURE_STYLES.deepseek);
  check(checkPreviewRoom(repaired).ok, 'repaired room passes the production gate again');
  const wider = checkPreviewRoom(repaired, 1.05);
  check(wider.ok && wider.bodyWidth === 1.05 && wider.radius === 1.05 / 2 + S.walkingMargin,
    'preview width controls both production door standing space and route clearance');
  return { ok: true, checks, rows, integrated: false, scope: 'placement-only' };
}
