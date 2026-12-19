import * as THREE from 'three';
// Run on a fresh dyn.html?anim=idle page:
// (await import('./yard_input.test.js')).runYardInputChecks()
export function runYardInputChecks() {
  const input = window.__yardInput, p = window.__people[0], W = window.__YARD;
  if (p.nav || p.inter) throw new Error('Use a fresh idle page');
  const checks = [], paused = window.__pause, wasActive = input.active;
  const key = (code, down) => dispatchEvent(new KeyboardEvent(down ? 'keydown' : 'keyup', { code, bubbles: true }));
  const check = (name, ok) => { checks.push({ name, ok }); };
  if (!wasActive) document.querySelector('#yard-input [data-mode]').click();
  const original = p.manual.pos.clone(), originalYaw = p.manual.yaw;
  const place = (x, z) => { p.manual.pos.set(x, 0, z); p.wrap.position.copy(p.manual.pos); input.afterPose(); };
  window.__pause = true;
  try {
    check('standing eye height is 1.46 m', Math.abs((__cam.position.y - p.wrap.position.y) * W.metersPerUnit - 1.46) < 1e-6);
    input.afterPose(); const sight = __cam.quaternion.clone(); __controls.update();
    check('orbit update preserves first-person sightline', sight.angleTo(__cam.quaternion) < 1e-6);
    place(0, 120); let start = p.wrap.position.clone();
    key('KeyD', true); __bench(60); key('KeyD', false);
    const straight = start.distanceTo(p.wrap.position) * W.metersPerUnit;
    check('one second on clear ground is 1.25 m', Math.abs(straight - 1.25) < 0.02);
    place(0, 120); start = p.wrap.position.clone();
    key('KeyD', true); key('KeyS', true); __bench(60); key('KeyD', false); key('KeyS', false);
    check('diagonal speed is normalized', Math.abs(start.distanceTo(p.wrap.position) * W.metersPerUnit - straight) < 0.02);
    check('wall uses map footprint', !input.canStand(W.house.x0, W.house.z0));
    check('pond uses map footprint', !input.canStand(W.pond.x, W.pond.z));
    const standAt = __world.standAt;
    let queriedRadius;
    try {
      __world.standAt = (x, z, r) => { queriedRadius = r; return standAt(x, z, r); };
      check('bridge reads map query', input.canStand((W.bridge.a[0] + W.bridge.b[0]) / 2, W.bridge.a[1]) === standAt((W.bridge.a[0] + W.bridge.b[0]) / 2, W.bridge.a[1], 0.2 / W.metersPerUnit).ok);
      check('map query uses 0.2 m body radius', Math.abs(queriedRadius * W.metersPerUnit - 0.2) < 1e-6);
    } finally { __world.standAt = standAt; }
    check('cannot leave fence', !input.canStand(W.fence.right + 1, 0));
    place(0, 120); start = p.wrap.position.clone(); key('KeyW', true); dispatchEvent(new Event('blur')); __bench(20);
    check('window blur releases movement keys', start.distanceTo(p.wrap.position) < 0.01);
    place(1.0 / W.metersPerUnit, -4.4 / W.metersPerUnit); key('KeyA', true); __bench(100); key('KeyA', false);
    check('walking into house wall stops outside it', p.wrap.position.x > W.house.x1 && input.canStand(p.wrap.position.x, p.wrap.position.z));
    place(100, 120); key('KeyD', true); for (let i = 0; i < 400; i++) input.step(0.5); key('KeyD', false); __bench(1);
    check('slow-frame sweep never enters water or leaves yard', input.canStand(p.wrap.position.x, p.wrap.position.z));
    place((W.bridge.a[0] + W.bridge.b[0]) / 2, W.bridge.a[1]);
    let followsHeight = true; key('KeyD', true);
    for (let i = 0; i < 12; i++) { __bench(1); const floor = __world.standAt(p.wrap.position.x, p.wrap.position.z, 0.2 / W.metersPerUnit);
      followsHeight = followsHeight && floor.ok && floor.on === 'bridge' && Math.abs(p.wrap.position.y - floor.y) < 1e-6 &&
        Math.abs((__cam.position.y - floor.y) * W.metersPerUnit - 1.46) < 1e-6; }
    key('KeyD', false); check('walking on bridge follows shared height', followsHeight);
    place((W.deck.in0 + W.deck.in1) / 2, W.deck.z0 - 0.3 / W.metersPerUnit);
    key('KeyS', true); __bench(40); key('KeyS', false);
    check('walk through north entrance onto deck', __world.standAt(p.wrap.position.x, p.wrap.position.z, 0.2 / W.metersPerUnit).on === 'deck');
    place(W.stepping.x0 - 0.3 / W.metersPerUnit, (W.stepping.z0 + W.stepping.z1) / 2);
    key('KeyD', true); __bench(160); key('KeyD', false);
    const stoneEnd = W.stepping.x0 + W.stepping.count * W.stepping.depth + (W.stepping.count - 1) * W.stepping.gap;
    check('cross stepping stones and reach opposite bank', p.wrap.position.x > stoneEnd && input.canStand(p.wrap.position.x, p.wrap.position.z));
  } finally {
    for (const code of ['KeyW', 'KeyA', 'KeyS', 'KeyD']) key(code, false);
    p.manual.pos.copy(original); p.manual.yaw = originalYaw; p.wrap.position.copy(original); input.afterPose();
    if (!wasActive) document.querySelector('#yard-input [data-mode]').click();
    window.__pause = paused;
  }
  if (checks.some(c => !c.ok)) throw new Error(JSON.stringify(checks));
  return checks;
}

// Click through the real scene and menu; no picking or motion APIs are replaced.
export function runYardPersonChecks() {
  const input = window.__yardInput, p = __people[0], q = __people[2], other = __people[3];
  if (q.nav || q.inter || p.nav || p.inter) throw new Error('Use a fresh idle page');
  const paused = __pause, wasActive = input.active, checks = [];
  if (!wasActive) document.querySelector('#yard-input [data-mode]').click();
  const original = p.manual.pos.clone(), originalYaw = p.manual.yaw, prior = q.manual;
  const menu = document.querySelector('#yard-input [data-menu]'), tag = document.getElementById('yard-person-name');
  const check = (name, ok) => checks.push({ name, ok });
  const escape = () => dispatchEvent(new KeyboardEvent('keydown', { code: 'Escape', bubbles: true }));
  const canvas = document.querySelector('canvas'), rect = canvas.getBoundingClientRect();
  const click = point => { const v = point.clone().project(__cam); canvas.dispatchEvent(new MouseEvent('click', {
    button: 0, clientX: rect.left + (v.x + 1) * rect.width / 2, clientY: rect.top + (1 - v.y) * rect.height / 2, bubbles: true,
  })); };
  const chest = () => q.wrap.position.clone().add({ x: 0, y: 30, z: 0 });
  __pause = true;
  try {
    p.manual.pos.set(0, 0, 120); p.wrap.position.copy(p.manual.pos);
    const standing = { pos: original.clone().set(0, 0, 80), yaw: 0, walking: false }; q.manual = standing;
    __bench(1); click(chest());
    check('person stops and turns before menu opens', q.manual !== standing && !menu.childElementCount);
    __bench(24);
    const facing = q.rig.facing.clone().applyAxisAngle(q.rig.facing.clone().set(0, 1, 0), q.wrap.rotation.y);
    const toward = p.wrap.position.clone().sub(q.wrap.position).setY(0).normalize();
    check('person faces the viewer', facing.dot(toward) > 0.999);
    check('name is above the selected person', !tag.hidden && tag.textContent === 'Claude · 3' &&
      Math.abs(parseFloat(tag.style.left) - (q.wrap.position.clone().project(__cam).x + 1) * rect.width / 2) < 15);
    check('menu has only three existing actions and close', [...menu.querySelectorAll('button')].map(b => b.textContent).join(',') === '打招呼,挥手,点头,关闭');
    check('no action starts before choosing', !q.rig.layers.act || q.rig.layers.act.ending);
    escape();
    check('escape closes menu and releases selected person', !menu.childElementCount && tag.hidden && q.manual === standing);
    for (const name of ['打招呼', '挥手', '点头']) {
      click(chest()); __bench(24);
      const beforeOther = other.rig.layers.act, bone = name === '点头' ? q.rig.b.Head : q.rig.b.RightArm;
      const before = bone.quaternion.clone();
      const button = [...menu.querySelectorAll('button')].find(b => b.textContent === name);
      if (!button) throw new Error(`Missing action: ${name}`);
      button.click(); __bench(30);
      check(`${name} plays on selected person only`, q.rig.layers.act?.name === name && other.rig.layers.act === beforeOther && bone.quaternion.angleTo(before) > 0.01);
      __bench(180);
      check(`${name} finishes and releases attention`, q.manual === standing && tag.hidden && !menu.childElementCount);
    }
    click(chest()); __bench(24); menu.querySelector('button:last-child').click();
    check('close button releases selected person', q.manual === standing && tag.hidden);
    p.manual.pos.z = 180; __bench(1); click(chest()); __bench(24);
    check('distant person has no menu or forced turn', q.manual === standing && !menu.childElementCount);
    check('scene interaction controls are absent', !document.querySelector('#yard-input [data-reading], #yard-input [data-book], #yard-input [data-stand]'));
  } finally {
    escape(); q.manual = prior;
    p.manual.pos.copy(original); p.manual.yaw = originalYaw; __bench(1);
    if (!wasActive) document.querySelector('#yard-input [data-mode]').click();
    window.__pause = paused;
  }
  if (checks.some(c => !c.ok)) throw new Error(JSON.stringify(checks));
  return checks;
}

// E interaction, layered Esc, sitting and talk bubbles. Fresh dyn.html?anim=idle&testchair=1:
// (await import('./yard_input.test.js')).runYardInteractChecks()
export function runYardInteractChecks() {
  const input = __yardInput, body = __avatar, people = __people, m = __YARD.metersPerUnit, checks = [];
  const chair = __testSeats?.[0]; if (!chair) throw new Error('Open with ?testchair=1');
  if (people.some(p => p.nav || p.inter) || body.inter) throw new Error('Use a fresh idle page');
  const paused = __pause, wasActive = input.active, saved = people.map(p => ({ manual: p.manual, pos: p.wrap.position.clone(), yaw: p.wrap.rotation.y }));
  const original = body.manual.pos.clone(), originalYaw = body.manual.yaw;
  const check = (name, ok) => checks.push({ name, ok: !!ok });
  const key = (code, opts = {}, target = window) => target.dispatchEvent(new KeyboardEvent('keydown', { code, bubbles: true, cancelable: true, ...opts }));
  const up = code => dispatchEvent(new KeyboardEvent('keyup', { code, bubbles: true }));
  const until = (ok, n = 600) => { for (let i = 0; i < n && !ok(); i++) __bench(1); return ok(); };
  const menu = document.querySelector('#yard-input [data-menu]'), field = document.querySelector('#yard-input [data-say]');
  const floor = (x, z) => __world.standAt(x, z, 0.2 / m).y;
  if (!wasActive) document.querySelector('#yard-input [data-mode]').click();
  __pause = true;
  const said = []; const listen = ev => said.push(ev.detail); addEventListener('yard:say', listen);
  try {
    // ---- the chair: E sits, Esc stands, and the body can walk away from it
    people.forEach((p, j) => { p.manual = { pos: new THREE.Vector3(220 + j * 25, 0, 180), yaw: 0, walking: false }; });
    const stand = chair.getWorldPosition(new THREE.Vector3()), away = stand.clone().sub(chair.localToWorld(chair.userData.sit.clone())).setY(0).normalize();
    body.manual.pos.copy(stand).addScaledVector(away, 1.0 / m); body.manual.pos.y = floor(body.manual.pos.x, body.manual.pos.z); __bench(1);
    input.lookAt(chair.localToWorld(chair.userData.sit.clone())); __bench(1);
    key('KeyE');
    check('E on chair starts sitting', input.layer === 'seat');
    check('reaches the seated pose', until(() => input.seated && body.rig.layers.act?.name === '坐下', 400)); __bench(170);
    check('stays seated facing the chair', input.seated && body.wrap.position.distanceTo(stand) < 0.5 &&
      Math.abs(Math.atan2(Math.sin(body.wrap.rotation.y - chair.rotation.y), Math.cos(body.wrap.rotation.y - chair.rotation.y))) < 0.01);
    check('eye is lower when seated', (__cam.position.y - stand.y) * m < 1.25);
    // Seated, the own body shows; the head and hair are left undrawn (never scaled), so the head never blocks the view.
    check('own body shows seated, head undrawn', body.wrap.visible && input.headHidden &&
      body.byName.Head.getWorldScale(new THREE.Vector3()).x > 0.5);
    {
      input.lookAt(__cam.position.clone().add(new THREE.Vector3(0, -30, 0).addScaledVector(away, 10))); __bench(1);
      const r0 = new THREE.Raycaster(); r0.setFromCamera(new THREE.Vector2(0, 0), __cam);
      check('looking down: no own neck block at the lens', !r0.intersectObject(body.mesh, true).some(h => h.distance * m < 0.1));
    }
    key('KeyW'); __bench(30); up('KeyW');
    check('WASD does not move a seated body', body.wrap.position.distanceTo(stand) < 0.5);
    key('Escape');
    check('Esc stands up (plays sitting back)', until(() => input.layer === 'none', 400) && !body.nav && !chair.userData.by && body.wrap.position.distanceTo(stand) < 0.5);
    input.lookAt(chair.localToWorld(chair.userData.sit.clone())); __bench(1);
    const before = body.wrap.position.clone(); key('KeyS'); __bench(60); up('KeyS');
    check('can walk away from the chair after standing', body.wrap.position.distanceTo(before) * m > 0.5);
    // ---- a person: E opens the keyboard menu, 1 opens talk, typing is safe, Enter sends, reply bubble appears
    const i = 2, q = people[i];
    const spot = body.wrap.position.clone(), side = __world.standAt(spot.x + 1.2 / m, spot.z, 0.2 / m).ok ? 1 : -1;
    q.manual = { pos: spot.clone().add(new THREE.Vector3(side * 1.2 / m, 0, 0)), yaw: 0, walking: false };
    q.manual.pos.y = floor(q.manual.pos.x, q.manual.pos.z);
    __bench(2); input.lookAt(q.wrap.position.clone().add(new THREE.Vector3(0, 30, 0))); __bench(1);
    key('KeyE'); until(() => menu.childElementCount > 0, 200);
    check('E on person opens the six-item menu', [...menu.querySelectorAll('button')].map(b => b.textContent).join(',') === '对话,摸头,摸脸,牵手,抱起,从后面搂住');
    const facing = q.rig.facing.clone().applyAxisAngle(new THREE.Vector3(0, 1, 0), q.wrap.rotation.y).setY(0).normalize();
    check('person turned to face you', facing.dot(body.wrap.position.clone().sub(q.wrap.position).setY(0).normalize()) > 0.99);
    key('ArrowDown'); check('arrow moves the highlight', menu.children[1].classList.contains('pick'));
    key('Digit1'); check('1 opens the talk box with focus', input.layer === 'talk' && document.activeElement === field);
    const at = body.wrap.position.clone();
    key('KeyW', {}, field); key('KeyE', {}, field); key('KeyH', {}, field); __bench(20); up('KeyW');
    check('typing W/E/H in the box does nothing else', body.wrap.position.distanceTo(at) < 0.01 && input.layer === 'talk' && !document.body.classList.contains('yard-ui-hidden'));
    key('Escape', { isComposing: true }, field); key('KeyE', { isComposing: true }, field);
    check('Esc/E during IME composition stay with the input method', input.layer === 'talk');
    field.value = '你好呀'; field.form.requestSubmit();
    check('Enter sends to a fixed member address', said.length === 1 && said[0].to.slot === i + 1 && said[0].to.member === q.member && q.member === JSON.parse(new URLSearchParams(location.search).get('roster'))[i].member && said[0].text === '你好呀');
    __bench(60);
    check('placeholder reply bubble appears over the person', input.bubbles.text(`p${i}`) === '（测试回复）');
    const r = input.bubbles.element(`p${i}`).getBoundingClientRect();
    check('bubble stays inside the view', r.top >= 0 && r.left >= 0 && r.right <= innerWidth && r.bottom <= innerHeight);
    field.blur(); key('KeyH'); check('H hides the bubbles', getComputedStyle(document.getElementById('yard-bubbles')).display === 'none'); key('KeyH');
    field.focus();
    const answer = ev => ev.preventDefault(); addEventListener('yard:say', answer);
    field.value = '第二句'; field.form.requestSubmit(); __bench(60); removeEventListener('yard:say', answer);
    check('a listener that answers suppresses the placeholder', input.bubbles.text(`p${i}`) === '（测试回复）' && said.length === 2);
    check('incoming line by member name shows a bubble', input.receive({ member: q.member }, '我在') && input.bubbles.text(`p${i}`) === '我在');
    key('Escape', {}, field); check('Esc 1: closes the box, back to the menu', input.layer === 'menu' && menu.childElementCount === 6);
    key('Escape'); __bench(2); check('Esc 2: closes the menu and releases the person', input.layer === 'none' && !menu.childElementCount);
    // ---- the menu also runs a touch by number, and Esc then ends it
    key('KeyE'); until(() => menu.childElementCount > 0, 200); key('Digit2'); __bench(10);
    check('2 plays the head touch on that person', q.rig.layers.act?.name === '被摸头' && !menu.childElementCount);
    key('Escape'); __bench(2); check('Esc ends the touch', input.layer === 'none');
  } finally {
    removeEventListener('yard:say', listen);
    for (let n = 0; n < 4 && input.layer !== 'none'; n++) { key('Escape'); __bench(200); }
    for (const c of ['KeyW', 'KeyA', 'KeyS', 'KeyD']) up(c);
    people.forEach((p, k) => { p.manual = saved[k].manual; p.wrap.position.copy(saved[k].pos); p.wrap.rotation.y = saved[k].yaw; });
    body.manual.pos.copy(original); body.manual.yaw = originalYaw; __bench(1);
    if (!wasActive) document.querySelector('#yard-input [data-mode]').click();
    __pause = paused;
  }
  if (checks.some(c => !c.ok)) throw new Error(JSON.stringify(checks.filter(c => !c.ok)));
  return checks;
}

// Real furniture: E sits on a house chair after it is moved and turned, and the walking graph follows each layout.
// The layout service is stubbed in memory, so nothing is written. Fresh dyn.html?anim=idle:
// await (await import('./yard_input.test.js')).runYardPropSeatChecks()
export async function runYardPropSeatChecks() {
  const input = __yardInput, body = __avatar, people = __people, nav = __yardNav, P = __world.props, m = __YARD.metersPerUnit, checks = [];
  if (people.some(p => p.nav || p.inter) || body.inter || input.layer !== 'none') throw new Error('Use a fresh idle page');
  await P.ready;
  const paused = __pause, wasActive = input.active, saved = people.map(p => ({ manual: p.manual, pos: p.wrap.position.clone(), yaw: p.wrap.rotation.y, roam: p.roam }));
  const original = body.manual.pos.clone(), originalYaw = body.manual.yaw, nativeFetch = window.fetch, start = P.snapshot();
  const check = (name, ok) => checks.push({ name, ok: !!ok });
  const key = code => dispatchEvent(new KeyboardEvent('keydown', { code, bubbles: true, cancelable: true }));
  const up = code => dispatchEvent(new KeyboardEvent('keyup', { code, bubbles: true }));
  const until = (ok, n = 600) => { for (let i = 0; i < n && !ok(); i++) __bench(1); return ok(); };
  const chair = P.items.find(p => p.id === 'dining-chair-1'), s = chair.seats[0];
  const seatYaw = s => new THREE.Euler().setFromQuaternion(s.getWorldQuaternion(new THREE.Quaternion()), 'YXZ').y;
  // Walk up from the nearest free spot (a dining chair's front is under the table), aim at the hips, E; then Esc and leave.
  function sitAndLeave(label, s, prop) {
    const stand = s.getWorldPosition(new THREE.Vector3()), hip = s.localToWorld(s.userData.sit.clone());
    const from = nav.nodes.filter(c => input.canStand(c.pos.x, c.pos.z) && Math.hypot(c.pos.x - hip.x, c.pos.z - hip.z) * m > 0.6)
      .sort((a, b) => a.pos.distanceToSquared(hip) - b.pos.distanceToSquared(hip))[0];
    body.manual.pos.copy(from.pos); __bench(1);
    input.lookAt(hip); __bench(1); key('KeyE');
    check(`${label}: E starts sitting`, input.layer === 'seat');
    check(`${label}: reaches the seated pose`, until(() => input.seated && body.rig.layers.act?.name === '坐下', 400)); __bench(170);
    const turn = body.wrap.rotation.y - seatYaw(s);
    check(`${label}: the aimed seat is the one taken`, s.userData.by === body);
    check(`${label}: seated at the seat, facing its way`, body.wrap.position.distanceTo(stand) < 0.5 && Math.abs(Math.atan2(Math.sin(turn), Math.cos(turn))) < 0.01);    check(`${label}: occupied furniture cannot be moved`, !P.begin(prop.id));
    key('Escape');
    check(`${label}: Esc stands up`, until(() => input.layer === 'none', 400) && !s.userData.by);
    check(`${label}: stands somewhere free`, __world.standAt(body.manual.pos.x, body.manual.pos.z, nav.radius).ok);
    const before = body.wrap.position.clone(); let moved = 0;
    for (const code of ['KeyS', 'KeyA', 'KeyD']) { input.lookAt(hip); __bench(1); key(code); __bench(60); up(code); moved = body.wrap.position.distanceTo(before) * m; if (moved > 0.3) break; }
    check(`${label}: can walk away after standing`, moved > 0.3);
  }
  const inFoot = (x, z, r = 0) => { const b = chair.bounds; return x > b[0] - r && x < b[2] + r && z > b[1] - r && z < b[3] + r; };
  let stored = start, rebuilt = 0; const count = () => rebuilt++;
  window.fetch = async (url, options) => {
    if (!String(url).includes('/api/yard/layout')) return nativeFetch(url, options);
    if (options?.method === 'POST') stored = String(url).includes('/reset') ? start : JSON.parse(options.body);
    return new Response(JSON.stringify(stored), { status: 200 });
  };
  if (!wasActive) document.querySelector('#yard-input [data-mode]').click();
  __pause = true;
  try {
    people.forEach((p, j) => { p.manual = { pos: new THREE.Vector3(220 + j * 25, 0, 180), yaw: 0, walking: false }; p.wrap.position.copy(p.manual.pos); });
    __bench(1);
    check('layout loads', await P.load());
    // In place: at the dining table (front under the table), on the sofa (tea table close in front), the armchair.
    for (const [id, i] of [['dining-chair-1', 0], ['sofa', 1], ['armchair-1', 0]]) {
      const prop = P.items.find(p => p.id === id); sitAndLeave(`${id} in place`, prop.seats[i], prop);
    }
    const oldCenter = chair.object.getWorldPosition(new THREE.Vector3());
    addEventListener('yard-layout-changed', count);
    for (const [x, z, rotation] of [[0, 120, 90], [-60, 120, 180]]) {
      check(`move chair to ${x},${z} turned ${rotation}`, P.begin(chair.id) && P.preview(x, z, rotation) && await P.commit());
      check(`${rotation}: graph has no cell inside the new footprint`, !nav.nodes.some(c => inFoot(c.pos.x, c.pos.z, nav.radius * 0.99)));
      check(`${rotation}: graph is consistent`, nav.check().ok);
      sitAndLeave(`moved ${rotation}`, s, chair);
    }
    check('each save rebuilt the graph', rebuilt === 2);
    const shape = () => nav.nodes.map(c => c.id + ':' + c.pos.y.toFixed(4) + ':' + c.links.map(b => b.id).sort((a, b) => a - b).join(',')).join('|');
    const partial = shape(), quick = nav.buildMs; nav.rebuild();
    check('partial rebuild equals a full one', partial === shape());
    check('partial rebuild is quick', quick < 300);
    check('old place is free again', __world.standAt(oldCenter.x, oldCenter.z, 0).ok);
    // A roaming member never steps into the moved chair.
    const p = people[0], b = chair.bounds, mid = new THREE.Vector3((b[0] + b[2]) / 2, 0, (b[1] + b[3]) / 2);
    const near = nav.nearest(mid.clone().add(new THREE.Vector3(1.2 / m, 0, 0)), false);
    p.manual = null; p.wrap.position.copy(near.pos); p.roam = { path: [], next: 0, retry: 0 };
    let inside = 0;
    for (let i = 0; i < 1200; i++) { nav.roam(p, 38, 1 / 60); if (inFoot(p.wrap.position.x, p.wrap.position.z)) inside++; }
    check('roaming never enters the moved chair', inside === 0);
    check('reset restores layout and rebuilds', await P.reset() && rebuilt === 3 && !nav.nodes.some(c => inFoot(c.pos.x, c.pos.z, nav.radius * 0.99)) && nav.check().ok);
  } finally {
    window.fetch = nativeFetch; removeEventListener('yard-layout-changed', count);
    for (let n = 0; n < 4 && input.layer !== 'none'; n++) { key('Escape'); __bench(200); }
    for (const c of ['KeyW', 'KeyA', 'KeyS', 'KeyD']) up(c);
    if (P.moving) P.cancel();
    people.forEach((p, k) => { p.manual = saved[k].manual; p.wrap.position.copy(saved[k].pos); p.wrap.rotation.y = saved[k].yaw; p.roam = saved[k].roam; });
    body.manual.pos.copy(original); body.manual.yaw = originalYaw; __bench(1);
    if (!wasActive) document.querySelector('#yard-input [data-mode]').click();
    __pause = paused;
  }
  if (checks.some(c => !c.ok)) throw new Error(JSON.stringify(checks.filter(c => !c.ok)));
  return checks;
}

export function runYardBridgeCheck() {
  const input = __yardInput, p = __people[0], W = __YARD, m = W.metersPerUnit;
  if (p.nav || p.inter) throw new Error('Use a fresh idle page');
  const wasActive = input.active, paused = __pause, pos = __cam.position.clone(), target = __controls.target.clone();
  if (wasActive) document.querySelector('#yard-input [data-mode]').click();
  // Enter facing north, so D/A take the full east/west span without teleporting along it.
  __cam.position.set(0, 60, 230); __controls.target.set(0, 60, 0); __controls.update();
  document.querySelector('#yard-input [data-mode]').click();
  const original = p.manual.pos.clone(), originalYaw = p.manual.yaw, checks = [], surfaces = new Set();
  const key = (code, down) => dispatchEvent(new KeyboardEvent(down ? 'keydown' : 'keyup', { code, bubbles: true }));
  __pause = true;
  try {
    p.manual.pos.set(W.bridge.a[0] - 0.4 / m, 0, W.bridge.a[1]); __bench(1);
    const start = p.wrap.position.clone(); let safe = true, eye = true;
    for (const code of ['KeyD', 'KeyA']) {
      key(code, true);
      for (let i = 0; i < 140; i++) {
        __bench(1); const at = __world.standAt(p.wrap.position.x, p.wrap.position.z, 0.2 / m);
        safe = safe && at.ok && Math.abs(p.wrap.position.y - at.y) < 1e-6;
        eye = eye && Math.abs((__cam.position.y - at.y) * m - 1.46) < 1e-6;
        surfaces.add(at.on);
      }
      key(code, false);
      checks.push({ name: code === 'KeyD' ? 'walk west bank across entire bridge to landing' : 'walk back across entire bridge to west bank',
        ok: code === 'KeyD' ? p.wrap.position.x > W.bridge.b[0] + 0.2 / m : p.wrap.position.distanceTo(start) * m < 0.01 });
    }
    checks.push({ name: 'all 280 walking frames stay on valid shared surface', ok: safe });
    checks.push({ name: 'eye follows bridge height throughout crossing', ok: eye });
    checks.push({ name: 'route includes bank, bridge and deck landing', ok: ['grass', 'bridge', 'deck'].every(s => surfaces.has(s)) });
  } finally {
    key('KeyD', false); key('KeyA', false); p.manual.pos.copy(original); p.manual.yaw = originalYaw; __bench(1);
    document.querySelector('#yard-input [data-mode]').click();
    __cam.position.copy(pos); __controls.target.copy(target); __controls.update();
    if (wasActive) document.querySelector('#yard-input [data-mode]').click();
    window.__pause = paused;
  }
  if (checks.some(c => !c.ok)) throw new Error(JSON.stringify(checks));
  return checks;
}
