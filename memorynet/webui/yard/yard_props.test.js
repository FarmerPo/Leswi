import * as THREE from 'three';
import { makeYardProps } from './yard_props.js';
import { bindRoomFixtures } from './yard_rooms.js';
// Run only on an isolated WebApp/data folder, never on a user's home:
// dyn.html?anim=idle&t=yard-props-isolated-test
// await (await import('./yard_props.test.js')).runYardPropsChecks()
export async function runYardPropsChecks() {
  if (new URL(location.href).searchParams.get('t') !== 'yard-props-isolated-test') throw new Error('Use the isolated furniture test server');
  const P = window.__world.props, W = window.__YARD, m = W.metersPerUnit, checks = [];
  await P.ready;
  const check = (name, ok) => { checks.push({ name, ok }); if (!ok) throw new Error(name); };
  const item = id => P.items.find(p => p.id === id);
  const row = (body, id) => body.items.find(p => p.id === id);
  const near = (a, b) => a.length === b.length && a.every((v, i) => Math.abs(v - b[i]) < 1e-5);
  const same = (a, b) => a.items.every(r => { const s = row(b, r.id); return s && s.rotation === r.rotation && near(s.position, r.position); });
  const read = async () => (await fetch('/api/yard/layout?t=yard-props-isolated-test')).json();
  const paused = window.__pause; window.__pause = true;
  const initial = P.snapshot(), chair = item('dining-chair-1'), shelf = item('bookshelf'), book = item('book-1');
  try {
    check('real HTTP service loads', await P.load());
    check('movable furniture includes chairs, sofa, tables, shelf, books and loungers', ['dining-chair-1', 'sofa', 'tea-table', 'bookshelf', 'book-1', 'lounger-1'].every(id => item(id)));
    check('only id position and quarter rotation are saved', initial.items.every(r => Object.keys(r).sort().join(',') === 'id,position,rotation'));
    const oldSeat = chair.seats[0].getWorldPosition(chair.object.position.clone());
    check('begin moving', P.begin(chair.id));
    check('rotate and snap on flat lawn', P.preview(0, 120, 90));
    const moved = row(P.snapshot(), chair.id);
    check('10 cm grid and 90 degree rotation', moved.rotation === 90 && moved.position.filter((v, i) => i !== 1).every(v => Math.abs(v * m / 0.1 - Math.round(v * m / 0.1)) < 1e-5));
    check('seat follows furniture', chair.seats[0].getWorldPosition(chair.object.position.clone()).distanceTo(oldSeat) > 100);
    check('carried preview does not block walking', __world.standAt(...[moved.position[0], moved.position[2]]).ok);
    const old = row(initial, chair.id).position;
    check('old footprint becomes walkable', __world.standAt(old[0], old[2]).ok);
    check('cancel restores all transforms', P.cancel() && same(initial, P.snapshot()));
    const panel = document.querySelector('#yard-props');
    check('no permanent furniture panel or move buttons', panel.hidden && !panel.querySelector('select,button'));
    check('begin makes only a translucent preview', P.begin(chair.id) && !panel.hidden && chair.object.children.filter(o => o.isMesh).every(o => o.material.transparent && o.material.opacity < 1));
    dispatchEvent(new KeyboardEvent('keydown', { code: 'KeyE', isComposing: true }));
    check('Chinese input composition does not rotate furniture', row(P.snapshot(), chair.id).rotation === 0);
    dispatchEvent(new KeyboardEvent('keydown', { code: 'KeyE' }));
    check('E rotates right without interacting', P.moving === chair.id && row(P.snapshot(), chair.id).rotation === 90 && __yardInput.layer === 'none');
    dispatchEvent(new KeyboardEvent('keydown', { code: 'KeyQ' }));
    check('Q rotates left by 90 degrees', row(P.snapshot(), chair.id).rotation === 0);
    dispatchEvent(new KeyboardEvent('keydown', { code: 'KeyF' }));
    check('F does not rotate or pick a second object while carrying', row(P.snapshot(), chair.id).rotation === 0 && P.moving === chair.id);
    const beforeKeys = P.snapshot();
    for (const code of ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'KeyR', 'Enter']) dispatchEvent(new KeyboardEvent('keydown', { code }));
    check('removed move keys do nothing', P.moving === chair.id && same(beforeKeys, P.snapshot()));
    const viewBefore = __yardInput.active;
    for (const code of ['KeyT', 'KeyP', 'KeyV', 'KeyM']) dispatchEvent(new KeyboardEvent('keydown', { code }));
    check('T, P, V and M open nothing while carrying', P.moving === chair.id && __yardInput.layer === 'none' && __yardInput.active === viewBefore && !window.__yardPhoto?.phase);
    dispatchEvent(new KeyboardEvent('keydown', { code: 'Escape' }));
    check('Escape restores the original layout and material', !P.moving && same(initial, P.snapshot()) && panel.hidden && chair.object.children.filter(o => o.isMesh).every(o => !o.material.transparent));
    P.begin(chair.id); P.preview(0, 120, 0); dispatchEvent(new Event('blur'));
    check('window blur cancels a pending move', !P.moving && same(initial, P.snapshot()));
    chair.seats[0].userData.by = {};
    check('occupied chair cannot move', !P.begin(chair.id));
    check('occupied furniture prevents reset', !(await P.reset()));
    chair.seats[0].userData.by = null;
    for (const [label, x, z] of [['water', W.pond.x, W.pond.z], ['outside', W.fence.right + 20, 0], ['bridge entrance', ...W.bridge.a]]) {
      P.begin(chair.id); check(label + ' rejected', !P.preview(x, z, 0));
      check(label + ' cannot be saved', !(await P.commit())); P.cancel();
    }
    P.begin('sofa'); check('whole footprint cannot straddle floor edge', !P.preview(W.house.x1, W.house.z1 + 10, 0)); P.cancel();
    P.begin(chair.id); const tea = row(initial, 'tea-table').position;
    check('overlap rejected', !P.preview(tea[0], tea[2], 0)); P.cancel();
    const oldLie = item('lounger-1').lie.point.getWorldPosition(chair.object.position.clone());
    P.begin('lounger-1'); P.preview(-90, 140, 90);
    check('lying point and facing follow rotation', item('lounger-1').lie.point.getWorldPosition(chair.object.position.clone()).distanceTo(oldLie) > 100 && item('lounger-1').lie.head === 'north'); P.cancel();
    P.begin(book.id); check('book can leave shelf', P.preview(-80, 120, 0));
    check('real HTTP saves loose book', await P.commit());
    const oldBook = row(P.snapshot(), 'book-2').position;
    P.begin(shelf.id); check('shelf can move on flat lawn', P.preview(-70, 170, 90));
    check('shelf carries docked books', !near(oldBook, row(P.snapshot(), 'book-2').position));
    check('real HTTP saves shelf and books', await P.commit());
    P.begin(book.id); const shelfPos = row(P.snapshot(), shelf.id).position;
    check('book snaps into a vacant shelf slot', P.preview(shelfPos[0], shelfPos[2], 0) && book.slot !== null);
    check('real HTTP saves docked book', await P.commit());
    P.begin(chair.id); P.preview(0, 120, 90); check('real HTTP saves moved chair', await P.commit());
    check('placed footprint blocks walking', !__world.standAt(0, 120).ok);
    const saved = P.snapshot(); check('HTTP reread matches scene', same(saved, await read()));
    check('load reconstructs saved shelf and books', await P.load());
    check('load preserves world transforms', same(saved, P.snapshot()));
    // Force the actual fetch path to fail; no successful-save UI or partial layout is allowed.
    const nativeFetch = window.fetch;
    try {
      window.fetch = async (url, options) => { if (options?.method === 'POST') throw new Error('isolated write failure'); return nativeFetch(url, options); };
      P.begin(chair.id); P.preview(-60, 120, 180);
      check('save failure is reported', !(await P.commit()));
      check('save failure rolls back scene', same(saved, P.snapshot()));
      check('failed reset keeps scene', !(await P.reset()) && same(saved, P.snapshot()));
    } finally { window.fetch = nativeFetch; }
    check('failed write keeps saved file', same(saved, await read()));
    try {
      const misfit = { id: chair.id, position: [W.pond.x, 0, W.pond.z], rotation: 0 };
      const bad = { items: [...saved.items.map(r => r.id === chair.id ? misfit : r), { id: 'removed-piece', position: [0, 0, 0], rotation: 0 }] };
      window.fetch = async () => new Response(JSON.stringify(bad), { status: 200 });
      check('a piece that no longer fits returns alone', await P.load() && P.loaded && P.returned.join() === chair.id);
      check('the misfit piece is back at its initial place', same({ items: [row(initial, chair.id)] }, P.snapshot()));
      check('fitting pieces keep their saved place', same({ items: saved.items.filter(r => r.id !== chair.id) }, P.snapshot()));
      window.fetch = async () => new Response('{"items":"broken"}', { status: 200 });
      check('malformed saved layout is rejected', !(await P.load()) && !P.loaded);
      check('malformed saved layout leaves initial scene intact', same(initial, P.snapshot()));
    } finally { window.fetch = nativeFetch; }
    check('invalid load did not overwrite saved file', same(saved, await read()));
    check('saved valid layout can be read again', await P.load());
    return { checks, savedChair: row(saved, chair.id), savedShelf: row(saved, shelf.id), count: saved.items.length };
  } finally {
    if (P.moving) P.cancel(); chair.seats[0].userData.by = null; window.__pause = paused;
  }
}

// Exercise the input path on a fresh idle page, with layout writes kept in memory.
export async function runYardCarryChecks() {
  const P = __world.props, input = __yardInput, body = __avatar, people = __people, m = __YARD.metersPerUnit, checks = [];
  await P.ready;
  const nativeFetch = window.fetch, paused = __pause, active = input.active, start = P.snapshot();
  const original = body.manual.pos.clone(), yaw = body.manual.yaw;
  const saved = people.map(p => ({ manual: p.manual, pos: p.wrap.position.clone() }));
  let stored = start, writes = 0;
  const check = (name, ok) => { checks.push({ name, ok: !!ok }); if (!ok) throw new Error(name); };
  const key = (code, extra = {}) => dispatchEvent(new KeyboardEvent('keydown', { code, bubbles: true, cancelable: true, ...extra }));
  const frame = n => __bench(n, undefined, undefined, false);
  const row = () => P.snapshot().items.find(p => p.id === 'dining-chair-1');
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const chair = P.items.find(p => p.id === 'dining-chair-1'), canvas = document.querySelector('canvas');
  const mode = document.querySelector('#yard-input [data-mode]');
  window.fetch = async (url, options) => {
    if (!String(url).includes('/api/yard/layout')) return nativeFetch(url, options);
    if (options?.method === 'POST') { writes++; stored = String(url).includes('/reset') ? start : JSON.parse(options.body); }
    return new Response(JSON.stringify(stored), { status: 200 });
  };
  if (!active) mode.click();
  __pause = true;
  try {
    people.forEach((p, i) => { p.manual = { pos: new THREE.Vector3(220 + i * 25, 0, 180), yaw: 0 }; });
    frame(1); await P.load();
    check('prepare loose chair', P.begin(chair.id) && P.preview(0, 120, 0) && await P.commit());
    const placed = P.snapshot(), before = row();
    body.manual.pos.set(0, 0, 120 + 1.5 / m); frame(1);
    input.lookAt(chair.object.getWorldPosition(new THREE.Vector3()).add(new THREE.Vector3(0, 8, 0))); frame(1);
    check('crosshair picks the real nearby chair', P.pick(__cam)?.prop.id === chair.id);
    key('KeyF', { isComposing: true }); check('IME F does not pick up', !P.moving);
    key('KeyF', { ctrlKey: true }); check('modified F does not pick up', !P.moving);
    key('KeyF'); check('F picks up without an E menu', P.moving === chair.id && input.layer === 'none');
    key('KeyE'); check('E rotates and cannot sit', row().rotation === 90 && input.layer === 'none');
    key('KeyE', { repeat: true }); check('held E does not repeat rotation', row().rotation === 90);
    key('KeyQ'); check('Q rotates back', row().rotation === 0);
    const uiHidden = document.body.classList.contains('yard-ui-hidden');
    key('KeyH'); key('Digit1'); key('Enter'); mode.click();
    canvas.dispatchEvent(new MouseEvent('click', { button: 0, bubbles: true }));
    check('other keys, clicks and camera mode cannot interact while carrying', input.active && input.layer === 'none' && P.moving === chair.id && document.body.classList.contains('yard-ui-hidden') === uiHidden);
    const position = body.manual.pos.clone(); key('KeyD'); frame(30); dispatchEvent(new KeyboardEvent('keyup', { code: 'KeyD' }));
    check('WASD keeps working while carrying', body.manual.pos.distanceTo(position) * m > 0.2);
    key('Escape'); check('Esc returns to the previously saved position', !P.moving && same(placed, P.snapshot()));
    P.begin(chair.id); body.manual.pos.fromArray(before.position); frame(1); key('Escape'); frame(1);
    check('cancelling at the original spot does not trap the player in furniture', same(placed, P.snapshot()) && input.canStand(body.manual.pos.x, body.manual.pos.z));
    body.manual.pos.set(0, 0, 120 + 1.5 / m); frame(1);
    // Rendering follows the crosshair and colours the actual mesh, then left-click saves it.
    P.begin(chair.id, true); input.lookAt(new THREE.Vector3(-60, 0, 140)); frame(1); __bench(1);
    check('preview follows the crosshair on the 10 cm grid', Math.abs(row().position[0] + 60) * m < 0.1 && Math.abs(row().position[2] - 140) * m < 0.1);
    const material = chair.object.children.find(o => o.isMesh).material;
    check('valid projection is translucent green', material.transparent && material.opacity < 1 && material.color.getHexString() === '88e77a');
    input.lookAt(new THREE.Vector3(__YARD.pond.x, 0, __YARD.pond.z)); frame(1); __bench(1);
    check('invalid projection is red', material.color.getHexString() === 'ec5353');
    const beforeClick = writes;
    canvas.dispatchEvent(new MouseEvent('pointerdown', { button: 0, bubbles: true }));
    check('invalid left-click cannot save', P.moving === chair.id && writes === beforeClick);
    input.lookAt(new THREE.Vector3(-60, 0, 140)); frame(1); __bench(1);
    canvas.dispatchEvent(new MouseEvent('pointerdown', { button: 0, bubbles: true }));
    canvas.dispatchEvent(new MouseEvent('click', { button: 0, bubbles: true }));
    for (let n = 0; P.busy && n < 30; n++) await new Promise(r => setTimeout(r, 0));
    check('left-click saves, releases the object and never interacts', !P.moving && writes === beforeClick + 1 && input.layer === 'none' && !chair.object.children.find(o => o.isMesh).material.transparent);
    check('saved position differs from the last one', !same(before, row()));
    // Aim at a non-seat piece: restoration stays in E's menu.
    const shelf = P.items.find(p => p.id === 'bookshelf'), centre = shelf.object.getWorldPosition(new THREE.Vector3()).add(new THREE.Vector3(0, 18, 0));
    const from = __yardNav.nodes.filter(c => input.canStand(c.pos.x, c.pos.z)).sort((a,b) => a.pos.distanceToSquared(centre) - b.pos.distanceToSquared(centre))[0];
    body.manual.pos.copy(from.pos); frame(1); input.lookAt(centre); frame(1); key('KeyE');
    check('E offers restoration on furniture', [...document.querySelectorAll('#yard-input [data-menu] button')].some(b => b.textContent === '复原家具布局'));
    key('Escape');
    return checks;
  } finally {
    if (P.moving) P.cancel();
    stored = start; await P.load(); window.fetch = nativeFetch;
    people.forEach((p, i) => { p.manual = saved[i].manual; p.wrap.position.copy(saved[i].pos); });
    body.manual.pos.copy(original); body.manual.yaw = yaw; frame(1);
    if (!active && input.active) mode.click();
    __pause = paused;
  }
}

// The terrace is lower than the main floor; exercise rendering as well as direct placement.
export async function runYardPlacementChecks() {
  const P = __world.props, W = __YARD, m = W.metersPerUnit, checks = [];
  await P.ready;
  const nativeFetch = window.fetch, paused = __pause, active = __yardInput.active;
  const start = P.snapshot(), camera = __cam.position.clone(), target = __controls.target.clone();
  let stored = start, writes = 0, changed = 0;
  const check = (name, ok) => { checks.push({ name, ok: !!ok }); if (!ok) throw new Error(name); };
  const row = id => P.snapshot().items.find(p => p.id === id);
  const count = () => changed++;
  const aim = point => {
    __cam.position.copy(point).add(new THREE.Vector3(1.1 / m, 1.6 / m, 1 / m));
    __controls.target.copy(point); __cam.lookAt(point); __cam.updateMatrixWorld(true); __bench(1);
  };
  window.fetch = async (url, options) => {
    if (!String(url).includes('/api/yard/layout')) return nativeFetch(url, options);
    if (options?.method === 'POST') { stored = JSON.parse(options.body); writes++; }
    return new Response(JSON.stringify(stored), { status: 200 });
  };
  if (active) document.querySelector('#yard-input [data-mode]').click();
  __pause = true;
  try {
    await P.load(); addEventListener('yard-layout-changed', count);
    for (const id of ['armchair-1', 'armchair-2']) {
      const prop = P.items.find(p => p.id === id), original = prop.object.position.clone();
      for (const dx of [0, -0.2 / m]) {
        check(`${id} at ${dx}: pick up for camera placement`, P.begin(id, true));
        aim(original.clone().add(new THREE.Vector3(dx, 0, 0)));
        check(`${id} at ${dx}: projection lands on terrace height`, Math.abs(row(id).position[1] - W.house.low) < 1e-5);
        check(`${id} at ${dx}: projection is green`, prop.object.children.find(o => o.isMesh).material.color.getHexString() === '88e77a');
        const beforeWrites = writes;
        document.querySelector('canvas').dispatchEvent(new MouseEvent('pointerdown', { button: 0, bubbles: true }));
        for (let n = 0; P.busy && n < 30; n++) await new Promise(r => setTimeout(r, 0));
        check(`${id} at ${dx}: left button saves`, !P.moving && writes === beforeWrites + 1);
      }
    }
    check('each left-button save updates navigation and seats', changed === 4);
    const id = 'armchair-1', pos = row(id).position;
    check('member begins through shared API', P.begin(id));
    check('member previews on terrace', P.preview(pos[0], pos[2], 90));
    const planned = JSON.stringify(row(id));
    aim(new THREE.Vector3(W.pond.x, 0, W.pond.z));
    check('camera frames cannot overwrite a member move', JSON.stringify(row(id)) === planned);
    check('member saves without a camera ground target', await P.commit());
    check('member save also updates navigation and seats', changed === 5);
    check('saved terrace layout reloads', await P.load() && row(id).rotation === 90);
    check('member begins another move', P.begin(id));
    check('member cannot place in water', !P.preview(W.pond.x, W.pond.z, 0));
    check('invalid member move cannot save', !(await P.commit()));
    check('cancelling member move restores saved position', P.cancel() && JSON.stringify(row(id)) === planned);
    const result = await P.move({ id, x: pos[0], z: pos[2], rotation: 180 });
    check('complete move request returns the real saved terrace position', result.ok && result.id === id && result.rotation === 180 &&
      JSON.stringify(result.position) === JSON.stringify(row(id).position) && !P.moving);
    return checks;
  } finally {
    if (P.moving) P.cancel();
    removeEventListener('yard-layout-changed', count);
    stored = start; await P.load(); window.fetch = nativeFetch;
    __cam.position.copy(camera); __controls.target.copy(target); __controls.update();
    if (active) document.querySelector('#yard-input [data-mode]').click();
    __pause = paused;
  }
}

// Synthetic move requests use the real placement module and in-memory persistence.
export async function runYardMoveResultChecks() {
  const nativeFetch = window.fetch, checks = [], scene = new THREE.Scene();
  const object = new THREE.Group(); scene.add(object);
  const chair = { id: 'chair-1', object, rect: [-1, -1, 1, 1], seat: { facing: [0, 1], top: 1 } };
  const W = { metersPerUnit: 1, house: { doors: [20], doorW: 2, z1: 20, wall: 1, doorIn: 1, steps: [], floor: 0 },
    fence: { front: 100, back: -100 }, bridge: { a: [100, 100], b: [110, 100], w: 1 },
    stepping: { x0: 100, z0: 100, z1: 101, count: 1, depth: 1, gap: 0 },
    deck: { in0: 100, in1: 101, z0: 100 } };
  let stored = { items: [] }, writes = 0, fail = false, P;
  const check = (name, ok) => { checks.push({ name, ok: !!ok }); if (!ok) throw Error(name); };
  const at = () => JSON.stringify(P.snapshot());
  window.fetch = async (url, options) => {
    if (!String(url).includes('/api/yard/layout')) return nativeFetch(url, options);
    if (fail) return new Response('{}', { status: 500 });
    if (options?.method === 'POST') { stored = JSON.parse(options.body); writes++; }
    return new Response(JSON.stringify(stored));
  };
  try {
    P = makeYardProps({ scene, items: [chair], W, FURN: [], blocks: [],
      floorAt: (x, z) => ({ y: x >= 30 ? 1 : 0, on: 'grass' }) });
    await P.ready;
    const result = await P.move({ id: chair.id, x: 4.04, z: 0, rotation: 90 });
    check('successful request returns the actual snapped position and rotation', result.ok && result.id === chair.id &&
      result.position.join() === '4,0,0' && result.rotation === 90);
    check('success is saved before it is reported and leaves no preview', writes === 1 && !P.moving &&
      JSON.stringify(stored.items[0]) === JSON.stringify({ id: result.id, position: result.position, rotation: result.rotation }));
    const saved = at();
    chair.seats[0].userData.by = {};
    const occupied = await P.move({ id: chair.id, x: 8, z: 0, rotation: 0 });
    chair.seats[0].userData.by = null;
    check('occupied furniture returns a reason without moving', !occupied.ok && occupied.reason.includes('有人正在使用') && at() === saved);
    for (const [name, x, z, reason] of [['door', 20, 20, '挡住门口'], ['step', 30, 0, '同一块平地']]) {
      const rejected = await P.move({ id: chair.id, x, z, rotation: 0 });
      check(name + ' returns the placement reason and cancels its own preview', !rejected.ok && rejected.id === chair.id &&
        rejected.reason.includes(reason) && !P.moving && at() === saved && writes === 1);
    }
    const invalid = await P.move({ id: chair.id, x: NaN, z: 0, rotation: 45 });
    check('invalid coordinates or rotation return a reason', !invalid.ok && invalid.reason.includes('位置或朝向') && !P.moving && at() === saved);
    const missing = await P.move({ id: 'missing', x: 0, z: 0, rotation: 0 });
    check('unknown furniture returns its own reason', !missing.ok && missing.reason.includes('找不到'));
    P.begin(chair.id); P.preview(8, 0, 0); const pending = at();
    const conflict = await P.move({ id: chair.id, x: 12, z: 0, rotation: 0 });
    check('another pending move is preserved', !conflict.ok && conflict.reason.includes('正在搬动') && P.moving === chair.id && at() === pending);
    P.cancel();
    fail = true;
    const failed = await P.move({ id: chair.id, x: 8, z: 0, rotation: 0 });
    check('save failure returns a reason and restores the saved position', !failed.ok && failed.reason.includes('保存失败') && !P.moving && at() === saved && writes === 1);
    await P.load();
    const unloaded = at(), unavailable = await P.move({ id: chair.id, x: 8, z: 0, rotation: 0 });
    check('unavailable layout service cannot report success', !unavailable.ok && unavailable.reason.includes('无法保存') && !P.moving && at() === unloaded && writes === 1);
    return checks;
  } finally {
    if (P?.moving) P.cancel();
    chair.seats[0].userData.by = null; window.fetch = nativeFetch;
  }
}

// Synthetic doors use the real fixture bindings; all saves stay in memory.
export async function runYardDoorChecks() {
  const nativeFetch = window.fetch, people = window.__people, avatar = window.__avatar, checks = [];
  const check = (name, ok) => { checks.push({ name, ok: !!ok }); if (!ok) throw Error(name); };
  const W = { metersPerUnit: 1, house: { doors: [], backDoors: [], steps: [] }, fence: { front: 100, back: -100 },
    bridge: { a: [100, 100], b: [110, 100], w: 1 }, stepping: { x0: 100, z0: 100, z1: 101, count: 1, depth: 1, gap: 0 },
    deck: { in0: 100, in1: 101, z0: 100 } };
  const operator = { wrap: new THREE.Group(), isPlayer: true }, other = { wrap: new THREE.Group() };
  let stored, writes = 0, fail = false;
  window.__avatar = operator; window.__people = [other]; other.wrap.visible = false;
  window.fetch = async (url, options) => {
    if (!String(url).includes('/api/yard/layout')) return nativeFetch(url, options);
    if (fail) throw Error('isolated write failure');
    if (options?.method === 'POST') { stored = JSON.parse(options.body); writes++; }
    return new Response(JSON.stringify(stored));
  };
  try {
    for (const x of [-11.6, -6.4, -1.2, 2]) {
      const scene = new THREE.Scene(), object = new THREE.Group(); scene.add(object);
      const rect = [x - 0.7, -0.025, x + 0.7, 0.025]; object.position.x = x;
      const leaf = { id: 'leaf', object, rect, base: 0, fixed: true, fixtureId: 'front', fixtureKind: 'door',
        shape: { kind: 'pocket', aperture: [x - 0.7, x + 0.7], open: [1.4, 0, 0], height: 2.28 } };
      object.add(new THREE.Mesh(new THREE.BoxGeometry(1.4, 2.28, 0.05), new THREE.MeshBasicMaterial()));
      const feet = [], P = makeYardProps({ scene, items: [leaf], W, FURN: feet, blocks: [], floorAt: () => ({ y: 0, on: 'grass' }), layout: { items: [] } });
      await P.ready; bindRoomFixtures(P, [leaf]); stored = P.snapshot();
      const label = `front at ${x}: `;
      operator.wrap.position.set(x, 0, 0.3);
      for (const open of [false, true]) {
        check(label + 'operator beside track can open and close', await P.setFixture('front', { open }));
        check(label + 'doorway state is saved', stored.fixtures.find(f => f.id === 'front').open === open);
      }
      check(label + 'fully hidden leaf has no ghost collision', !P.blocked(x + 0.9, 0, 0.2) && !P.blocked(x, 0, 0.2) && feet[0].min.x > feet[0].max.x);
      const before = JSON.stringify(P.snapshot()), count = writes;
      operator.wrap.position.set(x, 0, 0);
      check(label + 'closing through operator in aperture is blocked', !await P.setFixture('front', { open: false }));
      check(label + 'blocked close restores state without saving', JSON.stringify(P.snapshot()) === before && writes === count && !object.visible);
      operator.wrap.position.set(x, 0, -0.4);
      other.wrap.position.set(x, 0, 0); other.wrap.visible = true;
      check(label + 'closing through another person in aperture is blocked', !await P.setFixture('front', { open: false }));
      other.wrap.position.set(x + 1.3, 0, 0);
      check(label + 'wall-side hidden travel does not block either person', await P.setFixture('front', { open: false }));
      check(label + 'closed leaf covers doorway but not hidden travel', P.blocked(x, 0, 0.2) && !P.blocked(x + 1.3, 0, 0.2));
      other.wrap.visible = false; operator.wrap.position.set(x, 0, 0);
      check(label + 'opening through operator in aperture is blocked', !await P.setFixture('front', { open: true }));
      operator.wrap.position.set(x, 0, -0.4); fail = true;
      check(label + 'failed save restores closed door', !await P.setFixture('front', { open: true }) &&
        !P.snapshot().fixtures.find(f => f.id === 'front').open && object.visible && P.blocked(x, 0, 0.2));
      fail = false; window.__avatar = other; window.__people = [operator];
      check(label + 'member operator can open from former swing area', await P.setFixture('front', { open: true }, operator));
      operator.wrap.position.set(x, 0, 0);
      check(label + 'member operator in doorway is protected', !await P.setFixture('front', { open: false }, operator));
      window.__avatar = operator; window.__people = [other];
      const camera = new THREE.PerspectiveCamera(); camera.position.set(x - 0.725, 1, 1); camera.lookAt(x - 0.725, 1, 0); camera.updateMatrixWorld(true);
      scene.updateMatrixWorld(true);
      check(label + 'fully hidden door remains selectable on fixed jamb switch', P.pick(camera)?.prop === leaf);
    }
    const scene = new THREE.Scene(), object = new THREE.Group(); object.position.x = 0.35; scene.add(object);
    const slider = { id: 'slider', object, rect: [0, -0.025, 0.7, 0.025], base: 0, fixed: true,
      fixtureId: 'back', fixtureKind: 'door', shape: { kind: 'slider', open: [1.4, 0, 0] } };
    const P = makeYardProps({ scene, items: [slider], W, FURN: [], blocks: [], floorAt: () => ({ y: 0, on: 'grass' }), layout: { items: [] } });
    await P.ready; bindRoomFixtures(P, [slider]); stored = P.snapshot();
    operator.wrap.position.set(0.35, 0, 0.3);
    check('sliding door can close beside operator', await P.setFixture('back', { open: false }));
    check('sliding door can open beside operator', await P.setFixture('back', { open: true }));
    operator.wrap.position.set(1.05, 0, 0);
    check('sliding door blocks operator between endpoints while closing', !await P.setFixture('back', { open: false }));
    operator.wrap.position.z = 0.3;
    check('sliding door closes once operator steps clear', await P.setFixture('back', { open: false }));
    operator.wrap.position.z = 0;
    check('sliding door blocks operator between endpoints while opening', !await P.setFixture('back', { open: true }));
    return checks;
  } finally {
    window.fetch = nativeFetch; window.__people = people; window.__avatar = avatar;
  }
}
