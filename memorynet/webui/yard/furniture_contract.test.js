import { Grid, WORLD } from './yard_world.js';
import { FURNITURE_SPEC as S, furnitureKind, furnitureInteraction, furniturePose, roomFurnitureRotation } from './furniture_spec.js';
import * as THREE from './three/three.module.js';
import { makeRoomChair, makeBed, makeNightstandLamp, ROOM_THING_COLORS, BED, CHAIR2, NIGHTSTAND } from './yard_room_things.js';
import { makeYardProps } from './yard_props.js';
import { drawnCells, checkFurnitureGeometry } from './furniture_geometry.js';
import { checkRoomPlacement, placementFootprint } from './furniture_placement.js';
let checks = 0;
const ok = (v, message) => { checks++; if (!v) throw Error(message); };
const near = (a, b, message) => ok(Math.abs(a - b) < 1e-6, message);
const box = (g, a, b, color = 1) => g.G.box(...a, ...b, color);
const grid = () => ({ G: new Grid(0.02) });
const geometry = { metersPerUnit: 1 };
const inspect = (kind, g) => checkFurnitureGeometry(kind, g, geometry);
const has = (r, code) => r.issues.some(i => i.code === code);
function style(kind) {
  const g = grid();
  if (kind === 'desk') {
    box(g, [-0.60, 0.70, -0.30], [0.60, 0.74, 0.30]);
    for (const x of [-0.56, 0.50]) for (const z of [-0.26, 0.20]) box(g, [x, 0, z], [x + 0.06, 0.70, z + 0.06]);
  } else if (kind === 'computer') {
    box(g, [-0.26, 0.74, 0.18], [0.26, 0.76, 0.30]);
    box(g, [-0.26, 0.86, -0.17], [0.26, 1.20, -0.13]);
    box(g, [-0.03, 0.74, -0.22], [0.03, 0.90, -0.18]);
  } else if (kind === 'chair') {
    box(g, [-0.23, 0.40, -0.23], [0.23, 0.43, 0.23]);
    for (const x of [-0.22, 0.16]) for (const z of [-0.22, 0.16]) box(g, [x, 0, z], [x + 0.06, 0.40, z + 0.06]);
    box(g, [-0.23, 0.43, 0.20], [0.23, 0.88, 0.23]);
  } else if (kind === 'bed') {
    box(g, [-1, 0, -0.60], [1, 0.50, 0.60]);
    box(g, [0.94, 0.50, -0.60], [1, 0.95, 0.60]);
    box(g, [0.50, 0.50, -0.30], [0.90, 0.61, 0.30]);
  } else if (kind === 'lamp') {
    box(g, [-0.225, 0, -0.20], [0.225, 0.55, 0.20]);
    box(g, [-0.10, 0.55, -0.07], [-0.05, 0.68, -0.03]);
    box(g, [-0.195, 0.66, -0.17], [0.045, 0.86, 0.07]);
  }
  return g;
}
const shape = (id, x, z, w, d, rotation = 0) => {
  const g = grid(); box(g, [-w / 2, 0, -d / 2], [w / 2, 0.1, d / 2]);
  return { id, grids: g, geometry, at: { x, z, rotation } };
};
const doors = [
  { id: 'front', center: [2, 6], inward: [0, -1], width: 1.4, swingDepth: 0.70 },
  { id: 'balcony', center: [2, 0], inward: [0, 1], width: 1.4, slideTravel: 0.72 },
];
const layout = (items = [], extra = {}) => checkRoomPlacement({ bounds: [0, 0, 4, 6], doors, items, ...extra });
export function runFurnitureContractTests() {
  ok(Object.isFrozen(S.desk.hands.left), 'spec recursively immutable');
  let threw = false; try { S.desk.seat[0] = 100; } catch { threw = true; } ok(threw, 'style cannot rewrite seat');
  for (const kind of ['desk', 'computer', 'chair', 'bed', 'lamp']) {
    const r = inspect(kind, style(kind)); ok(r.ok, kind + ' valid actual Grid: ' + JSON.stringify(r));
    ok(r.cellCount > 0 && r.draft, kind + ' real cells and explicit draft');
    const bad = style(kind), outside = kind === 'bed' ? 1.8 : 0.8;
    box(bad, [outside, 0.8, 0], [outside + 0.1, 0.9, 0.1]);
    bad.rect = [0, 0, 0.01, 0.01]; // Untrusted metadata must not hide geometry.
    // Metadata belongs on the style result, not in the list of drawing grids.
    const hidden = { G: bad.G }; const out = inspect(kind, hidden);
    ok(!out.ok && has(out, 'envelope'), kind + ' decoration measured independently of claimed bounds');
    const empty = inspect(kind, grid()); ok(!empty.ok && has(empty, 'geometry'), kind + ' empty rejected');
  }
  near(S.bed.footprint[2] - S.bed.footprint[0], BED.L, 'bed keeps existing length');
  near(S.bed.footprint[3] - S.bed.footprint[1], BED.W, 'bed keeps existing width');
  near(S.bed.top, BED.top, 'bed keeps existing lying height');
  near(S.chair.footprint[2] - S.chair.footprint[0], CHAIR2.w, 'chair keeps existing seat width');
  near(S.chair.envelope[4], CHAIR2.back, 'chair keeps existing back height');
  near(S.lamp.footprint[2] - S.lamp.footprint[0], NIGHTSTAND.w, 'lamp keeps cabinet width');
  near(S.lamp.top, NIGHTSTAND.h, 'lamp keeps cabinet height');
  near(S.lamp.light.position[1], NIGHTSTAND.bulb, 'lamp keeps bulb height');
  near(S.desk.top, 0.74, 'approved candidate desk top');
  near(S.desk.seat[1], 0.43, 'seat not lifted to hide collisions');
  near(S.desk.seat[2], 0.68, 'approved candidate seat distance');
  near(S.desk.chairAt[2], 0.62, 'chair origin accounts for six-centimetre hip offset');
  const keyboard = S.computer.surfaces[0];
  near(S.computer.keyboard.center[2], 0.24, 'keyboard candidate centre');
  near(keyboard.plane, 0.765, 'keyboard candidate contact height');
  near(keyboard.span[1], 0.18, 'keyboard candidate near extent');
  near(keyboard.span[3], 0.30, 'keyboard candidate far extent');
  for (const hand of Object.values(S.desk.hands)) {
    near(hand[1], keyboard.plane, 'actual fingertip height is keyboard surface');
    near(hand[2], 0.26, 'candidate fingertip z');
    ok(hand[0] >= keyboard.span[0] && hand[0] <= keyboard.span[2] && hand[2] >= keyboard.span[1] && hand[2] <= keyboard.span[3], 'finger target within real keyboard rectangle');
  }
  ok(S.budgets.dynamicLightsPerReceiver === 4 && S.budgets.provisionalDynamicLightsPerRoom === 4, 'light slots separate from provisional room budget');
  ok(S.budgets.reportedTestedAdditionalCellsPerRoom === 32000 && S.budgets.measuredRoomCellLimit === null, 'reported added cells never become claimed total performance limit');
  // +z and -z access must drive geometry, reserved footprint AND interaction together.
  for (const bedAccessSide of ['-z', '+z']) {
    const spec = furnitureKind('bed', { bedAccessSide }), sign = bedAccessSide === '-z' ? -1 : 1;
    ok(Object.isFrozen(spec.empty) && spec.accessSide === bedAccessSide, 'bed variant immutable');
    ok(checkFurnitureGeometry('bed', style('bed'), { ...geometry, bedAccessSide }).ok, 'bed valid with either access side');
    const bad = style('bed');
    box(bad, [-0.10, 0.60, sign < 0 ? -0.6 : 0.4], [0.10, 0.80, sign < 0 ? -0.4 : 0.6]);
    ok(has(checkFurnitureGeometry('bed', bad, { ...geometry, bedAccessSide }), 'clearance'), 'chosen bed sitting side remains empty');
    for (const rotation of [0, Math.PI / 2, Math.PI, -0.37]) {
      const at = { x: 2, y: 0.32, z: 3, rotation }, pose = furniturePose(at);
      const info = furnitureInteraction('bed', at, { id: 'side-bed', bedAccessSide });
      const yard = furnitureInteraction('bed', at, { id: 'side-bed', bedAccessSide, metersPerUnit: WORLD.metersPerUnit });
      ok(info.bedAccessSide === bedAccessSide && info.lie.exits.length === 1, 'never offer the wall-side exit');
      for (const key of ['sit', 'stand']) for (let a = 0; a < 3; a++) {
        near(info[key][a], pose.point(spec[key === 'sit' ? 'seat' : key])[a], 'selected bed interaction transformed');
        near(yard[key][a] * WORLD.metersPerUnit, info[key][a], 'selected bed interaction scaled');
      }
      for (let a = 0; a < 3; a++) {
        near(info.lie.exits[0][a], info.stand[a], 'only exit equals selected stand');
        near(yard.lie.exits[0][a] * WORLD.metersPerUnit, info.stand[a], 'bed exit scaling');
      }
      near(info.yaw, rotation + (sign < 0 ? 0 : Math.PI), 'bed sitting faces chosen access side');
      for (const key of ['hip', 'headPoint']) for (let a = 0; a < 3; a++) near(info.lie[key][a], pose.point(S.bed.lie[key])[a], 'access selection must not flip head or lying body');
    }
  }
  let invalidSide = false;
  try { furnitureInteraction('bed', {}, { id: 'invalid-side', bedAccessSide: 'both' }); } catch { invalidSide = true; }
  ok(invalidSide, 'invalid bed side rejected instead of silently reserving no exit');
  const colors = Object.fromEntries(ROOM_THING_COLORS.map((name, i) => [name, i + 1]));
  for (const [kind, recipe, rot] of [['bed', makeBed, 0], ['chair', makeRoomChair, 180], ['lamp', makeNightstandLamp, 0]]) {
    const gs = { G1: new Grid(1, -0.6), G05: new Grid(0.5) }, floor = WORLD.house.floor;
    const actualPiece = recipe(gs, colors, { x: 0, y: floor, z: 0, rot });
    const report = checkFurnitureGeometry(kind, gs, { metersPerUnit: WORLD.metersPerUnit, origin: [0, floor, 0] });
    ok(report.ok, kind + ' existing production shape fits contract: ' + JSON.stringify(report));
    const info = furnitureInteraction(kind, {}, { id: 'existing-' + kind });
    if (kind === 'bed') {
      for (const key of ['hip', 'headPoint']) for (let a = 0; a < 3; a++) near(info.lie[key][a], actualPiece.extra.lie[key][a] * WORLD.metersPerUnit, 'bed keeps ' + key);
      for (let a = 0; a < 3; a++) {
        near(info.lie.exits[0][a], actualPiece.extra.lie.exits[0][a] * WORLD.metersPerUnit, 'bed keeps selected old exit');
        const other = furnitureInteraction('bed', {}, { id: 'other-bed', bedAccessSide: '+z' });
        near(other.lie.exits[0][a], actualPiece.extra.lie.exits[1][a] * WORLD.metersPerUnit, 'bed alternative keeps other old exit');
      }
    } else if (kind === 'chair') {
      for (let a = 0; a < 3; a++) near(info.sit[a], actualPiece.extra.seat.points[0].sit[a] * WORLD.metersPerUnit, 'chair keeps hip point');
    } else for (let a = 0; a < 3; a++) near(info.light.position[a], actualPiece.info.lamp.p[a] * WORLD.metersPerUnit, 'lamp keeps wick position');
  }
  // The recipe faces +z with its back at -z; the spec faces -z with its back at +z.
  // Test both voxel sizes AND the coarse-grid y origin from the reported failure.
  for (const [name, factory] of [
    ['yard', () => ({ G1: new Grid(1, -0.6), G05: new Grid(0.5) })],
    ['unshifted-yard', () => ({ G1: new Grid(1), G05: new Grid(0.5) })],
    ['true-2cm', () => ({ G1: new Grid(0.02 / WORLD.metersPerUnit), G05: new Grid(0.02 / WORLD.metersPerUnit) })],
  ]) {
    for (const rot of [0, 180]) {
      const grids = factory(); makeRoomChair(grids, colors, { rot });
      const report = checkFurnitureGeometry('chair', grids, { metersPerUnit: WORLD.metersPerUnit });
      if (rot === 180) ok(report.ok, name + ': correct contract orientation passes: ' + JSON.stringify(report));
      else {
        ok(!report.ok && report.issues.filter(i => i.code === 'clearance').length === 2, name + ': unconverted recipe faces the wrong way');
        if (name === 'unshifted-yard') {
          near(report.issues[0].cell[1], 13 * WORLD.metersPerUnit, 'reported 0.443 m hit is a yard voxel, not a 2 cm voxel');
          near(report.issues[1].cell[1], 14 * WORLD.metersPerUnit, 'reported 0.477 m hit is the next coarse yard voxel');
        }
      }
    }
  }
  for (const [kind, a, b] of [
    ['chair', [0.40, 0.10, -0.10], [0.50, 0.30, 0.10]],
    ['bed', [0, 0.70, 0], [0.10, 0.90, 0.10]],
    ['bed', [0, 0.10, -1.10], [0.10, 0.30, -1.00]],
    ['bed', [0.60, 0.70, 0], [0.70, 0.90, 0.10]],
    ['lamp', [0, 0.10, 0.40], [0.10, 0.30, 0.50]],
  ]) {
    const bad = style(kind); box(bad, a, b);
    ok(has(inspect(kind, bad), 'clearance'), kind + ' occupied interaction space rejected');
  }
  for (const kind of ['bed', 'lamp']) {
    const hollow = style(kind), surface = S[kind].surfaces[0], [x0, z0, x1, z1] = surface.span;
    for (const [i, j, k] of [...hollow.G.cells()]) {
      const x = (i + 0.5) * hollow.G.s, z = (k + 0.5) * hollow.G.s;
      if (x > x0 && x < x1 && z > z0 && z < z1) hollow.G.set(i, j, k, 0);
    }
    ok(has(inspect(kind, hollow), 'surface'), kind + ' missing real support surface rejected');
  }
  let g = style('desk'); box(g, [-0.1, 0.2, 0.10], [0.1, 0.4, 0.20]);
  ok(has(inspect('desk', g), 'clearance'), 'drawer invading knees rejected');
  g = style('chair'); box(g, [-0.10, 0.60, 0], [0.10, 0.8, 0.1]);
  ok(has(inspect('chair', g), 'clearance'), 'decoration invading torso rejected');
  g = style('computer'); box(g, [-0.1, 0.82, 0.1], [0.1, 0.9, 0.2]);
  ok(has(inspect('computer', g), 'clearance'), 'keyboard air kept clear');
  g = style('desk'); box(g, [-0.13, 0.69, -0.13], [0.13, 0.76, 0.13], 0);
  // Grid.box skips colour zero; erase actual occupied cells with Grid.set instead.
  for (const [i, j, k] of [...g.G.cells()]) if (Math.abs((i + 0.5) * g.G.s) < 0.13 && Math.abs((k + 0.5) * g.G.s) < 0.13 && j * g.G.s > 0.68) g.G.set(i, j, k, 0);
  ok(has(inspect('desk', g), 'surface'), 'hollow desktop rejected by real contact patches');
  g = style('desk');
  for (const [i, j, k] of [...g.G.cells()]) if (i === 0 && k === 0 && j * g.G.s > 0.68) g.G.set(i, j, k, 0);
  ok(has(inspect('desk', g), 'surface'), 'single-cell contact hole rejected without sparse sampling');
  g = style('computer'); box(g, [-0.02, 0.9, 0.20], [0.02, 1.0, 0.24]);
  ok(has(inspect('computer', g), 'surface'), 'good keyboard hidden under decoration is not accepted');
  ok(has(inspect('computer', { G: { s: 1, oy: 0, cells: function* () { yield [NaN, 0, 0, 1]; } } }), 'geometry'), 'nonfinite source rejected');
  ok(has(inspect('desk', { box: [0, 0, 0, 1, 1, 1] }), 'geometry'), 'author boxes cannot stand in for actual geometry');
  const actual = new Grid(0.5, -0.6), m = WORLD.metersPerUnit;
  actual.box(10, 20, 30, 12, 22, 32, 1);
  const captured = drawnCells({ actual }, { metersPerUnit: m, origin: [10, 20, 30] });
  ok(captured.cells.length > 0 && Math.abs(captured.bounds[0]) <= 0.5 * m, 'yard scale and offset captured');
  for (const rotation of [0, Math.PI / 2, Math.PI / 4, -0.37]) {
    const info = furnitureInteraction('desk', { x: 2, y: 0.32, z: 3, rotation, sit: [99, 99, 99] }, { id: 'room-2-desk', screenId: 'room-2-screen' });
    near(info.sit[0], 2 + Math.sin(rotation) * S.desk.seat[2], 'seat follows desk rotation');
    near(info.sit[1], 0.75, 'seat height includes floor');
    near(info.yaw, rotation, 'facing follows desk');
    ok(info.screenId === 'room-2-screen' && info.ownerId === 'room-2-desk', 'stable ownership and screen ID');
    near(info.hands.left[0], 2 + Math.cos(rotation) * -0.16 + Math.sin(rotation) * 0.26, 'hand target transformed');
    const inYard = furnitureInteraction('desk', { x: 2, z: 3, rotation }, { id: 'room-2-desk', metersPerUnit: m });
    near(inYard.sit[0] * m, info.sit[0], 'explicit conversion to yard units');
    ok(Object.isFrozen(info.sit) && info.draft, 'returned interaction cannot be overwritten');
  }
  for (const rotation of [0, Math.PI / 2, Math.PI, Math.PI * 1.5, -0.37]) {
    const at = { x: 2, y: 0.32, z: 3, rotation }, pose = furniturePose(at), m = WORLD.metersPerUnit;
    for (const kind of ['chair', 'bed', 'lamp']) {
      const info = furnitureInteraction(kind, at, { id: 'transform-' + kind });
      const yard = furnitureInteraction(kind, at, { id: 'transform-' + kind, metersPerUnit: m });
      const expected = pose.point(S[kind].stand);
      for (let a = 0; a < 3; a++) { near(info.stand[a], expected[a], kind + ' stand transformed'); near(yard.stand[a] * m, expected[a], kind + ' stand scales'); }
      ok(Object.isFrozen(info.stand), kind + ' stand immutable');
      if (kind === 'bed') {
        for (const key of ['hip', 'headPoint']) for (let a = 0; a < 3; a++) {
          near(info.lie[key][a], pose.point(S.bed.lie[key])[a], 'bed ' + key + ' transformed');
          near(yard.lie[key][a] * m, info.lie[key][a], 'bed ' + key + ' scaled');
        }
        for (let a = 0; a < 3; a++) near(info.lie.exits[0][a], pose.point(S.bed.lie.exits[0])[a], 'selected bed exit transformed');
        near(yard.lie.seatY * m, S.bed.top, 'bed surface height remains floor-relative');
        ok(Object.isFrozen(info.lie.exits[0]) && info.lie.flat, 'bed lying contract immutable');
      }
      if (kind === 'lamp') {
        // yaw=0 faces -z: from the switch stand, face the cabinet even after rotation.
        const cabinet = pose.point([0, 0, 0]);
        const dx = cabinet[0] - info.stand[0], dz = cabinet[2] - info.stand[2], distance = Math.hypot(dx, dz);
        near(-Math.sin(info.yaw), dx / distance, 'lamp stand faces cabinet x');
        near(-Math.cos(info.yaw), dz / distance, 'lamp stand faces cabinet z');
        near(yard.yaw, info.yaw, 'lamp facing is independent of unit scale');
        ok(!('sit' in info) && !('lie' in info), 'lamp must not invent sitting or lying');
        for (let a = 0; a < 3; a++) { near(info.light.position[a], pose.point(S.lamp.light.position)[a], 'wick transformed'); near(yard.light.position[a] * m, info.light.position[a], 'wick scales'); }
        near(yard.light.radius * m, S.lamp.light.radius, 'light radius scales');
        ok(Object.isFrozen(info.light.color), 'light color immutable');
      }
    }
    // Exercise the real contract's desk+chair composition for every tested heading.
    const origin = pose.point(S.desk.chairAt), chair = furnitureInteraction('chair',
      { x: origin[0], y: origin[1], z: origin[2], rotation }, { id: 'combined-chair' });
    const deskSeat = furnitureInteraction('desk', at, { id: 'combined-desk' });
    const scaledChair = furnitureInteraction('chair', { x: origin[0], y: origin[1], z: origin[2], rotation }, { id: 'scaled-chair', metersPerUnit: m });
    for (let a = 0; a < 3; a++) {
      near(chair.sit[a], deskSeat.sit[a], 'chair hip equals desk seat under rotation/translation');
      near(scaledChair.sit[a] * m, deskSeat.sit[a], 'chair/desk alignment survives yard scaling');
    }
    const dx = chair.stand[0] - at.x, dz = chair.stand[2] - at.z;
    const local = [Math.cos(rotation) * dx - Math.sin(rotation) * dz, Math.sin(rotation) * dx + Math.cos(rotation) * dz];
    const radius = S.bodyWidth / 2 + S.walkingMargin, d = S.desk.footprint;
    const distance = Math.hypot(Math.max(d[0] - local[0], 0, local[0] - d[2]), Math.max(d[1] - local[1], 0, local[1] - d[3]));
    ok(distance > 0, 'chair stand centre is outside the desk');
    ok(distance < radius, 'walking body does NOT certify sit/stand clearance; collective switch must stay off');
    const localStand = S.chair.stand, c = S.chair.footprint;
    ok(localStand[0] - c[2] > 0, 'side stand centre clears chair seat and back');
    ok(localStand[0] - c[2] < radius, 'full clothed-body side exit remains pending motion calibration');
  }
  // Compare with the production chair recipe AND production prop-seat binding, not a copied yaw formula.
  for (const rot of [0, 90, 180, 270]) {
    const grids = { G1: new Grid(1), G05: new Grid(0.5) };
    const chair = makeRoomChair(grids, { plank2: 1, timberD: 2, cream: 3 }, { rot });
    const scene = new THREE.Scene(), object = new THREE.Group(); scene.add(object);
    const props = makeYardProps({ scene, items: [{ id: 'orientation-chair', object, rect: chair.rect, seat: chair.extra.seat }],
      W: WORLD, FURN: [], blocks: [], floorAt: () => ({ y: 0 }) });
    const seat = props.seats[0];
    // Same effective heading as yard_input.seatFace: current point seats use their world quaternion.
    const face = seat.userData.face ?? new THREE.Euler().setFromQuaternion(seat.getWorldQuaternion(new THREE.Quaternion()), 'YXZ').y;
    const rotation = roomFurnitureRotation(rot);
    const info = furnitureInteraction('desk', { rotation }, { id: 'orientation-desk' });
    const angleError = yaw => Math.atan2(Math.sin(yaw - face), Math.cos(yaw - face));
    near(angleError(info.yaw), 0, 'room rot ' + rot + ': desk yaw equals actual yard chair heading');
    const companion = furnitureInteraction('chair', { rotation }, { id: 'orientation-companion' });
    near(angleError(companion.yaw), 0, 'spec chair shares desk heading without a second half-turn');
    const forward = new THREE.Vector3(0, 0, -1).applyAxisAngle(new THREE.Vector3(0, 1, 0), face);
    const towardScreen = new THREE.Vector3(...info.screen.position).sub(new THREE.Vector3(...info.sit));
    ok(forward.dot(towardScreen) > 0, 'room rot ' + rot + ': sitter looks towards screen');
    const towardHands = new THREE.Vector3(...info.hands.left).sub(new THREE.Vector3(...info.sit));
    ok(forward.dot(towardHands) > 0, 'room rot ' + rot + ': hands are in front of sitter');
  }
  threw = false; try { roomFurnitureRotation(NaN); } catch { threw = true; } ok(threw, 'invalid room facing rejected');
  threw = false; try { furnitureInteraction('desk', {}, { id: 'bad id' }); } catch { threw = true; } ok(threw, 'reject unstable ID');
  ok(layout().ok && layout().bodyWidth === S.bodyWidth && layout().radius === S.bodyWidth / 2 + S.walkingMargin, 'formal walking default uses measured width and 2cm margin');
  ok(!layout([], { doors: doors.map(d => ({ ...d, standingDepth: 0.80 })) }).ok, 'old 80cm standing pocket cannot fit measured body');
  ok(!layout([shape('standing-pocket', 2, 0.95, 0.1, 0.1)]).ok, 'balcony standing depth grows with clothed body');
  const narrow = [shape('narrow', 2, 3, 2.4, 0.12)];
  ok(layout(narrow, { bodyWidth: 0.50 }).ok && !layout(narrow).ok, 'half-metre fixture can pass a gap that must reject the real default body');
  const recessed = [{ ...doors[0], center: [2, 5.55], inset: 0.45 }, doors[1]];
  ok(layout([], { doors: recessed }).ok, 'existing recessed front door can be represented');
  ok(!layout([shape('door-pocket', 2, 5.8, 0.2, 0.1)], { doors: recessed }).ok, 'recessed door pocket cannot be blocked');
  let r = layout([shape('bed', 0.65, 2.9, 1.2, 2)]); ok(r.ok, 'bed beside passage accepted');
  r = layout([shape('block', 2, 5.45, 0.4, 0.2)]);
  ok(!r.ok && has(r, 'door') && r.issues[0].item === 'block' && r.issues[0].door === 'front', 'door refusal names item and door');
  r = layout([shape('slider-parking', 0.7, 0.35, 0.2, 0.2)]);
  ok(!r.ok && has(r, 'door'), 'sliding leaf parking kept clear');
  for (const [angle, width] of [[0, 3.6], [Math.PI / 12, 3.6], [-Math.PI / 12, 3.6], [Math.PI / 4, 4.7]]) {
    r = layout([shape('crosswise', 2, 3, width, 0.12, angle)]);
    ok(!r.ok && has(r, 'route'), 'rotated barrier must block passage at ' + angle + ': ' + JSON.stringify(r.issues));
  }
  r = layout([shape('detour', 2, 3, 1.4, 0.6, Math.PI / 5)]);
  ok(r.ok && r.path.length > 2 && r.visited > 0, 'search finds a continuous detour, not only straight line');
  // Independent dense sampling of the returned path against an expanded OBB.
  const obstacle = placementFootprint(shape('detour', 2, 3, 1.4, 0.6, Math.PI / 5));
  ok(obstacle.polygon.length === 4, 'arbitrary angle preserves oriented rectangle');
  for (let i = 1; i < r.path.length; i++) {
    const a = r.path[i - 1], b = r.path[i];
    for (let k = 0; k <= 5; k++) {
      const x = a[0] + (b[0] - a[0]) * k / 5 - 2, z = a[1] + (b[1] - a[1]) * k / 5 - 3, t = Math.PI / 5;
      const lx = Math.cos(t) * x - Math.sin(t) * z, lz = Math.sin(t) * x + Math.cos(t) * z;
      const dx = Math.max(0, Math.abs(lx) - 0.7), dz = Math.max(0, Math.abs(lz) - 0.3);
      ok(Math.hypot(dx, dz) >= r.radius - 1e-6, 'returned edge keeps actual body clearance');
    }
  }
  const desk = { id: 'desk', kind: 'desk', grids: style('desk'), geometry, at: { x: 0.65, z: 3 } };
  ok(layout([desk]).ok, 'desk with reserved seat and getting-up space accepted');
  r = layout([{ ...desk, at: { x: 0.65, z: 4.7 } }]);
  ok(!r.ok && has(r, 'outside'), 'seat/stand space included even when chair absent');
  for (const [kind, at] of [['chair', { x: 3.40, z: 3 }], ['bed', { x: 0.90, z: 3, rotation: Math.PI / 2 }], ['lamp', { x: 0.5, z: 5.3 }]]) {
    const item = { id: 'reserved-' + kind, kind, grids: style(kind), geometry, at };
    ok(layout([{ ...item, kind: undefined }]).ok, kind + ' actual geometry alone fits');
    const reserved = layout([item]);
    ok(!reserved.ok && has(reserved, 'outside'), kind + ' standing clearance cannot extend outside room');
  }
  for (const [bedAccessSide, x] of [['+z', 0.62], ['-z', 3.38]]) {
    const bed = { id: 'wall-bed', kind: 'bed', bedAccessSide, grids: style('bed'), geometry, at: { x, z: 3, rotation: Math.PI / 2 } };
    ok(layout([bed]).ok, 'bed can be against wall with one access side: ' + bedAccessSide);
    const wrong = layout([{ ...bed, bedAccessSide: bedAccessSide === '-z' ? '+z' : '-z' }]);
    ok(!wrong.ok && has(wrong, 'outside'), 'wall cannot be chosen as the access side');
  }
  const invalidBed = layout([{ id: 'invalid-bed', kind: 'bed', bedAccessSide: 'none', grids: style('bed'), geometry }]);
  ok(!invalidBed.ok && has(invalidBed, 'geometry'), 'placement rejects invalid bed side');
  r = layout([shape('wide', 2, 3, 3.4, 0.12)], { bodyWidth: 0.70 });
  ok(!r.ok && has(r, 'route'), 'larger body is not silently shrunk');
  ok(!layout([], { bodyWidth: 0.1 }).ok, 'too small claimed body rejected');
  ok(!layout([], { margin: 0 }).ok, 'margin cannot be removed');
  ok(!layout([], { doors: [{ ...doors[0], center: [2, 4] }, doors[1]] }).ok, 'interior fake door rejected');
  ok(!layout([shape('same', 1, 3, 0.1, 0.1), shape('same', 3, 3, 0.1, 0.1)]).ok, 'duplicate item IDs rejected');
  ok(!layout([shape('outside', -0.1, 3, 0.5, 0.5)]).ok, 'outside-room furniture rejected');
  return { ok: true, checks, status: S.status, geometrySource: 'yard_world.Grid', integrated: false };
}
