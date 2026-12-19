// Isolated placement fixtures plus the real four-room recipes; never a user's saved layout.
import * as THREE from './three/three.module.js';
import { makeYardProps } from './yard_props.js';
import { FURNITURE_SPEC as S } from './furniture_spec.js';

export async function runPropGroupChecks(real, W) {
  let checks = 0;
  const check = (ok, name) => { checks++; if (!ok) throw Error('locked group: ' + name); };
  const near = (a, b) => a.distanceTo(b) < 1e-6;
  const initial = real.snapshot(), m = W.metersPerUnit;
  try {
    for (let i = 1; i <= 4; i++) {
      const desk = real.items.find(p => p.id === `room-${i}-desk`), chair = real.items.find(p => p.id === `room-${i}-chair`);
      check(desk.moveGroup[0].id === chair.id, `room ${i} has an explicit companion`);
      check(!real.begin(chair.id), `room ${i} companion cannot move independently`);
      check(real.begin(desk.id), `room ${i} root can move`);
      check(desk.foot.moving && chair.foot.moving && chair.seats.every(s => s.userData.by), 'both footprints and seats reserved during preview');
      for (const degrees of [0, 90, 180, 270]) {
        check(real.preview(0, 140, degrees), `room ${i} complete set fits on lawn at ${degrees}`);
        const expected = new THREE.Vector3(...S.desk.chairAt).divideScalar(m)
          .applyAxisAngle(new THREE.Vector3(0, 1, 0), desk.placement.rotation + degrees * Math.PI / 180).add(desk.object.position);
        check(near(chair.object.position, expected), `room ${i} chairAt follows translation and ${degrees}`);
        const deskHip = desk.seats[0].localToWorld(desk.seats[0].userData.sit.clone());
        const chairHip = chair.seats[0].localToWorld(chair.seats[0].userData.sit.clone());
        check(near(deskHip, chairHip), `room ${i} seat alignment survives ${degrees}`);
        check(!real.blocked(chair.object.position.x, chair.object.position.z), 'carried companion does not block walking');
      }
      check(real.cancel() && !desk.foot.moving && !chair.foot.moving, 'cancel releases every footprint');
      check(JSON.stringify(real.snapshot()) === JSON.stringify(initial), 'cancel restores both exact transforms');
      chair.seats[0].userData.by = {};
      check(!real.begin(desk.id), 'occupied child locks the whole set');
      chair.seats[0].userData.by = null;
      desk.seats[0].userData.by = {};
      check(!real.begin(desk.id), 'occupied root locks the whole set');
      desk.seats[0].userData.by = null;
    }
    const old = structuredClone(initial);
    for (const r of old.items) if (/^room-\d-chair$/.test(r.id)) { r.position = [0, 0, 200]; r.rotation = 270; }
    check(await real.load(old), 'old layouts with independently moved chairs still load');
    check(JSON.stringify(real.snapshot()) === JSON.stringify(initial), 'old child coordinates and rotation ignored, chairAt wins');
    const bad = structuredClone(initial), root = bad.items.find(r => r.id === 'room-2-desk');
    root.position = [W.house.doors[1], W.house.floor, W.house.z1 - W.house.wall - W.house.doorIn];
    check(await real.load(bad), 'invalid old root can return safely');
    check(real.returned.includes('room-2-desk') && real.returned.includes('room-2-chair'), 'return-to-initial is atomic for the whole set');
    check(JSON.stringify(real.snapshot()) === JSON.stringify(initial), 'return restores both root and companion');
  } finally {
    if (real.moving) real.cancel();
    for (const p of real.items) for (const s of p.seats) s.userData.by = null;
    await real.load(initial);
  }

  // A compact fixture isolates child-only obstructions; production begin/preview/commit/load are unchanged.
  const scene = new THREE.Scene(), blocks = [], props = [];
  const add = (id, x, z, w, d, extra = {}) => {
    const object = new THREE.Group(); object.position.set(x, 0, z); scene.add(object);
    object.add(new THREE.Mesh(new THREE.BoxGeometry(w * 2, 0.2, d * 2), new THREE.MeshBasicMaterial()));
    const p = { id, object, rect: [x - w, z - d, x + w, z + d], ...extra }; props.push(p); return p;
  };
  const desk = add('paired-desk', 0, 0, 0.6, 0.3, { moveGroup: [{ id: 'paired-chair', at: S.desk.chairAt }] });
  const chair = add('paired-chair', 0, 0.62, 0.23, 0.23, { seat: { facing: [0, -1], top: 0.43 } });
  const obstacle = add('loose-obstacle', -10, 0, 0.08, 0.08);
  const F = { metersPerUnit: 1, house: { doors: [20], doorW: 2, z1: 20, wall: 1, doorIn: 1, steps: [], floor: 0 },
    fence: { front: 100, back: -100 }, bridge: { a: [100, 100], b: [110, 100], w: 1 },
    stepping: { x0: 100, z0: 100, z1: 101, count: 1, depth: 1, gap: 0 }, deck: { in0: 100, in1: 101, z0: 100 } };
  let raised = false, fail = false, written = null, writes = 0;
  const fetchBefore = window.fetch, peopleBefore = window.__people, avatarBefore = window.__avatar;
  window.__people = []; window.__avatar = undefined;
  window.fetch = async (url, options) => {
    if (fail) throw Error('isolated write failure');
    written = JSON.parse(options.body); writes++;
    return new Response(JSON.stringify(written));
  };
  let P;
  try {
    P = makeYardProps({ scene, items: props, W: F, FURN: [], blocks,
      floorAt: (x, z) => ({ on: 'grass', y: raised && z > 0.45 ? 1 : 0 }) });
    check(await P.load({ items: [] }), 'fixture loaded without touching disk');
    const start = P.snapshot();
    check(P.begin(desk.id), 'fixture root begins');
    check(desk.object.children[0].material.transparent && chair.object.children[0].material.transparent, 'both meshes become translucent');
    check(P.preview(4, 0, 0), 'child and parent fit together without self-collision');
    blocks.push([3.9, 0.5, 4.1, 0.75]);
    check(!P.preview(4, 0, 0) && !await P.commit() && writes === 0, 'wall under only chair blocks the whole placement and write');
    blocks.length = 0;
    obstacle.object.position.set(4, 0, 0.62); P.sync();
    check(!P.preview(4, 0, 0), 'another piece under only chair blocks the set');
    obstacle.object.position.set(-10, 0, 0); P.sync();
    raised = true;
    check(!P.preview(4, 0, 0), 'uneven floor under only chair blocks the set');
    raised = false;
    window.__people = [{ wrap: { visible: true, position: new THREE.Vector3(4, 0, 1.1) } }];
    check(!P.preview(4, 0, 0), 'a person beside only chair blocks placement');
    window.__people = [];
    check(!P.preview(20, 17.3, 0), 'only chair entering reserved door space blocks the set');
    check(P.preview(4, 0, 90) && await P.commit(), 'complete group can save after rotation');
    check(written.items.some(r => r.id === chair.id && Math.abs(r.position[0] - 4.62) < 1e-6 && r.rotation === 90), 'one save includes derived child coordinates and rotation');
    check(!chair.foot.moving && !desk.foot.moving && !chair.seats[0].userData.by, 'successful save releases the entire group');
    check(!chair.object.children[0].material.transparent && !desk.object.children[0].material.transparent, 'successful save restores both materials');
    const saved = JSON.stringify(P.snapshot());
    fail = true;
    check(P.begin(desk.id) && P.preview(8, 0, 180), 'valid next whole-group preview');
    check(!await P.commit() && JSON.stringify(P.snapshot()) === saved, 'save failure rolls back both transforms atomically');
    fail = false;
    const restored = structuredClone(written);
    restored.items.reverse(); restored.items.find(r => r.id === chair.id).position = [80, 0, 80];
    check(await P.load(restored) && JSON.stringify(P.snapshot()) === saved, 'old child row order and position cannot split the set');
    check(await P.load({ items: [restored.items.find(r => r.id === chair.id)] }), 'child-only old save can load');
    check(JSON.stringify(P.snapshot()) === JSON.stringify(start), 'missing root uses initial root and reconstructs child');
  } finally {
    if (P?.moving) P.cancel();
    window.fetch = fetchBefore; window.__people = peopleBefore; window.__avatar = avatarBefore;
  }
  return checks;
}

// The real F/Q/E/Esc path in an isolated phase-two dyn page, with saves held only in memory.
export async function runDeskGroupInputChecks() {
  const P = __world.props, C = __yardCommands, input = __yardInput, body = __avatar, m = __YARD.metersPerUnit;
  const desk = P.items.find(p => p.id === 'room-2-desk'), chair = P.items.find(p => p.id === 'room-2-chair');
  let checks = 0, stored = P.snapshot(), writes = 0;
  const initial = structuredClone(stored), fetchBefore = window.fetch, paused = __pause;
  const check = (ok, name) => { checks++; if (!ok) throw Error('group input: ' + name); };
  const key = code => dispatchEvent(new KeyboardEvent('keydown', { code, bubbles: true, cancelable: true }));
  const frame = n => __bench(n, undefined, undefined, false);
  C.close(); __pause = true;
  window.fetch = async (url, options) => {
    if (options?.method === 'POST') { stored = JSON.parse(options.body); writes++; }
    return new Response(JSON.stringify(stored));
  };
  try {
    for (const p of __people) { p.nav = null; p.wrap.visible = false; p.stay = true; }
    if (!input.active) document.querySelector('#yard-input [data-mode]').click();
    body.manual.pos.set(200, 0, 150); frame(1);
    check(P.begin(desk.id) && P.preview(0, 140, 0) && await P.commit(), 'place real desk group on flat lawn');
    const placed = JSON.stringify(P.snapshot());
    body.manual.pos.set(0, 0, 140 + 1.5 / m); frame(1);
    input.lookAt(desk.object.position.clone().add(new THREE.Vector3(0, 0.7 / m, 0))); frame(1);
    check(P.pick(__cam)?.prop.id === desk.id, 'crosshair picks real workstation');
    key('KeyF');
    check(P.moving === desk.id && chair.foot.moving && chair.seats[0].userData.by, 'F picks up both desk and companion');
    key('KeyE');
    check(Math.abs(chair.object.rotation.y - desk.object.rotation.y) < 1e-6, 'E rotates both together');
    const hip = p => p.seats[0].localToWorld(p.seats[0].userData.sit.clone());
    check(hip(desk).distanceTo(hip(chair)) * m < 1e-5, 'real seat anchors stay aligned after E');
    key('KeyQ'); key('Escape');
    check(!P.moving && JSON.stringify(P.snapshot()) === placed, 'Q/E/Esc restore exact complete set');
    check(!P.begin(chair.id), 'actual companion cannot be picked up independently');
    check(writes === 1, 'cancel and locked-chair attempt do not save');
    return checks;
  } finally {
    if (P.moving) P.cancel();
    for (const p of __people) { p.wrap.visible = true; for (const s of P.seats) if (s.userData.by === p) s.userData.by = null; }
    stored = initial; await P.load(initial); window.fetch = fetchBefore; __pause = paused;
  }
}
