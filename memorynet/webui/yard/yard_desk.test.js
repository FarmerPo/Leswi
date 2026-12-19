// Run on dyn.html opened with a token and roster a..d (tests/test_yard_desk_page.py). The backend is faked here: every
// request goes to this fake, nothing reaches Leswi. (11-15, user) Called by the work group she is at her desk: the
// poll lists her, whoever holds her hand lets go, she is on a seat at once and already sat; touched there she only
// starts, and Leswi is told; the work over, she stays seated till she goes, and then the seat is free again.
import * as THREE from 'three';

export async function runYardDeskChecks() {
  const people = window.__people, C = window.__yardCommands, checks = [];
  const check = (name, ok) => { checks.push({ name, ok }); if (!ok) throw Error(name + ' ' + JSON.stringify(C.state())); };
  const by = (id) => people.find(p => p.member === id);
  const fake = { sessions: 0, page: null, desk: [], happened: [], results: [], queue: [] };
  const fetchBefore = window.fetch, pausedBefore = window.__pause;
  window.fetch = async (url, opt = {}) => {
    const u = new URL(url, location.href), body = JSON.parse(opt.body || '{}'), ok = (o) => new Response(JSON.stringify(o), { status: 200 });
    if (u.pathname === '/api/yard/session') { fake.sessions++; fake.page = 'P' + fake.sessions; return ok({ page: fake.page, timeout: 120 }); }
    if (u.pathname === '/api/yard/poll')
      return ok({ commands: fake.queue.filter(c => !fake.results.some(r => r.id === c.id)), cancel: [], said: [], told: [], desk: fake.desk });
    if (u.pathname === '/api/yard/happened') { fake.happened.push(body); return ok({ ok: true }); }
    if (u.pathname === '/api/yard/result') { fake.results.push(body); return ok({ id: body.id, status: body.status, accepted: true }); }
    if (u.pathname === '/api/yard/disconnect' || u.pathname === '/api/yard/cancelled') return ok({ ok: true });
    throw Error('unexpected request ' + u.pathname);
  };
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  const until = async (what, ok, s = 40) => { for (let i = 0; i < s * 20; i++) { if (ok()) return; await sleep(50); } throw Error('timed out: ' + what + ' ' + JSON.stringify(C.state())); };
  const result = (id) => fake.results.filter(r => r.id === id);
  try {
    C.close(); C.connect(); window.__pause = false;
    await until('session opened', () => C.state().page);
    const a = by('a'), b = by('b');
    // hand in hand first (b asked, a took it): called to work, she lets go
    window.__inter('hand', people.indexOf(b), people.indexOf(a));
    await until('a and b hand in hand', () => a.inter?.phase === 'together' && b.inter?.phase === 'together', 60);
    fake.desk = [{ member: 'a', since: 1 }];
    await until('a listed at her desk', () => a.atDesk && C.state().desks.some(x => x.member === 'a' && x.seated));
    // (b, who asked, walks back to her place as after any letting go: no longer together)
    check('called to work: the hand let go first ' + JSON.stringify({ b: b.inter?.phase }), !a.inter && b.inter?.phase !== 'together');
    // on a seat at once, already sat (the roster here owns no room: the seat is handed over as yard_commands would)
    const item = (window.__world?.props?.items || []).find(i => i.seats?.length && !i.seats[0].userData.by);
    check('a room seat to sit on', !!item);
    const seat = item.seats[0], at = seat.getWorldPosition(seat.position.clone());
    window.__toDesk(a, seat, null);
    await sleep(1000);
    const off = Math.hypot(a.wrap.position.x - at.x, a.wrap.position.z - at.z), L = a.rig.layers.act;
    check('at her desk: on the seat at once, already sat ' + JSON.stringify({ off, phase: a.nav?.phase, act: L?.name }),
      off < 0.5 && a.nav?.phase === 'sit' && L?.name === '坐下' && L.w0 === 1 && !L.ending && a.chair === seat && seat.userData.by === a);
    const before = fake.happened.length;
    dispatchEvent(new CustomEvent('yard:touched', { detail: { member: 'a', what: 'head' } }));
    await until('the touch told to Leswi', () => fake.happened.length > before);
    check('touched at her desk: only a start of her own, and Leswi is told', a.exprFor?.e === 'surprised'
      && fake.happened.at(-1).kind === 'touched' && fake.happened.at(-1).target === 'a');
    fake.desk = [];
    await until('a off the list', () => !a.atDesk && !C.state().desks.length);
    check('the work over: she stays seated till she chooses', a.nav?.phase === 'sit' && a.chair === seat);
    fake.queue.push({ id: 'go-desk', member: 'a', status: 'submitted', deadline: Date.now() / 1000 + 300, go: '前面空地' });
    await until('go-desk settled', () => result('go-desk').length, 30);
    check('up from her desk and gone: the seat is free again ' + JSON.stringify(result('go-desk')[0]),
      result('go-desk')[0].status === 'arrived' && seat.userData.by == null && a.chair !== seat && !a.deskSeat);
    return checks;
  } finally {
    C.close(); window.fetch = fetchBefore; window.__pause = pausedBefore;
  }
}

// (11-16, user) The same, on a page whose rooms are the phase-two four (tests/test_yard_desk_page.py turns the switch on
// in its own copy only): each of the four, in her own room, sits on the seat her desk's spec gives -- the chair standing
// there taken with it -- and her screen is lit; one's work over, only her screen goes dark; up and gone, both seats free.
export async function runYardDeskPhase2Checks() {
  const people = window.__people, C = window.__yardCommands, P = window.__world.props, m = window.__YARD.metersPerUnit, checks = [];
  const check = (name, ok) => { checks.push({ name, ok }); if (!ok) throw Error(name + ' ' + JSON.stringify(C.state())); };
  // (the roster's bodies a..d made the four owners, each in her own room: rooms/room-1..4)
  const owners = { c: ['claude', 1], b: ['gpt', 2], a: ['codex', 3], d: ['deepseek', 4] };
  for (const p of people) { const [id] = owners[p.member]; p.member = id; p.name = id; }
  const fake = { desk: [], results: [], queue: [] };
  const fetchBefore = window.fetch, pausedBefore = window.__pause;
  window.fetch = async (url, opt = {}) => {
    const u = new URL(url, location.href), body = JSON.parse(opt.body || '{}'), ok = (o) => new Response(JSON.stringify(o), { status: 200 });
    if (u.pathname === '/api/yard/session') return ok({ page: 'P2', timeout: 120 });
    if (u.pathname === '/api/yard/poll')
      return ok({ commands: fake.queue.filter(c => !fake.results.some(r => r.id === c.id)), cancel: [], said: [], told: [], desk: fake.desk });
    if (u.pathname === '/api/yard/result') { fake.results.push(body); return ok({ id: body.id, status: body.status, accepted: true }); }
    if (['/api/yard/happened', '/api/yard/disconnect', '/api/yard/cancelled'].includes(u.pathname)) return ok({ ok: true });
    throw Error('unexpected request ' + u.pathname);
  };
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  const until = async (what, ok, s = 40) => { for (let i = 0; i < s * 20; i++) { if (ok()) return; await sleep(50); } throw Error('timed out: ' + what + ' ' + JSON.stringify(C.state())); };
  const W = (o, v) => o.localToWorld(new THREE.Vector3(...v));
  try {
    C.close(); C.connect(); window.__pause = false;
    await until('session opened', () => C.state().page);
    const rooms = people.map(p => {
      const n = owners[Object.keys(owners).find(k => owners[k][0] === p.member)][1];
      const desk = P.items.find(i => i.id === `room-${n}-desk`), chair = P.items.find(i => i.id === `room-${n}-chair`);
      check(`room-${n}: a desk with its own seat, and the chair at it`, !!desk?.desk && desk.seats?.length === 1 && !!chair?.seats?.length);
      check(`room-${n}: the screen is dark before any work`, !desk.screenPane?.visible);
      return { p, n, desk, chair };
    });
    fake.desk = people.map((p, i) => ({ member: p.member, since: i + 1 }));
    await until('all four seated at their desks', () => C.state().desks.length === 4 && C.state().desks.every(x => x.seated));
    await sleep(800);
    for (const { p, n, desk, chair } of rooms) {
      const seat = desk.seats[0], hip = W(seat, seat.userData.sit.toArray()), spec = W(desk.object, desk.desk.sit);
      const off = Math.hypot(p.wrap.position.x - seat.getWorldPosition(new THREE.Vector3()).x, p.wrap.position.z - seat.getWorldPosition(new THREE.Vector3()).z) * m;
      check(`room-${n} ${p.member}: on her desk's own seat, already sat ` + JSON.stringify({ off, act: p.rig.layers.act?.name }),
        p.chair === seat && seat.userData.by === p && p.deskSeat === seat && off < 0.01 && p.nav?.phase === 'sit' && p.rig.layers.act?.name === '坐下');
      check(`room-${n}: the seat is where the desk's spec says ` + (hip.distanceTo(spec) * m).toFixed(4), hip.distanceTo(spec) * m < 0.005);
      check(`room-${n}: the chair standing there is taken with it`, chair.seats.some(s => s.userData.by === p));
      const face = new THREE.Vector3(0, 0, -1).applyAxisAngle(new THREE.Vector3(0, 1, 0), p.wrap.rotation.y);
      const toScreen = W(desk.object, desk.desk.screen.position).sub(p.wrap.position).setY(0).normalize();
      check(`room-${n}: she faces her screen (${face.dot(toScreen).toFixed(3)})`, face.dot(toScreen) > 0.99);
      const pane = desk.screenPane;
      check(`room-${n}: her screen is lit`, !!pane?.visible && pane.parent === desk.object);
      // (in front of every cell the style drew there: nothing of the desk between the sitter's side and the pane)
      const n3 = new THREE.Vector3(0, 0, 1).applyQuaternion(pane.getWorldQuaternion(new THREE.Quaternion()));
      const at = pane.getWorldPosition(new THREE.Vector3()), from = at.clone().addScaledVector(n3, 0.25 / m);
      const hit = new THREE.Raycaster(from, n3.clone().negate(), 0, 0.5 / m).intersectObject(desk.object, true)[0];
      check(`room-${n}: the lit pane lies on the drawn screen face ` + JSON.stringify({ hit: hit && +(hit.distance * m).toFixed(4) }),
        !!hit && hit.distance * m > 0.25 && hit.distance * m < 0.25 + 0.012);
      check(`room-${n}: the pane is the spec's screen ` + (at.distanceTo(W(desk.object, desk.desk.screen.position)) * m).toFixed(3),
        at.distanceTo(W(desk.object, desk.desk.screen.position)) * m < 0.06 && n3.dot(W(desk.object, desk.desk.screen.normal).sub(W(desk.object, [0, 0, 0])).normalize()) > 0.999);
    }
    // one's work over: only her screen goes dark, and she stays seated
    const g = rooms.find(r => r.p.member === 'gpt');
    fake.desk = fake.desk.filter(e => e.member !== 'gpt');
    await until('gpt off the list', () => !g.p.atDesk);
    check('the work over: her screen goes dark, the others stay lit',
      !g.desk.screenPane.visible && rooms.filter(r => r !== g).every(r => r.desk.screenPane.visible));
    check('the work over: she stays seated till she chooses', g.p.nav?.phase === 'sit' && g.p.chair === g.desk.seats[0]);
    fake.queue.push({ id: 'go-p2', member: 'gpt', status: 'submitted', deadline: Date.now() / 1000 + 300, go: '前面空地' });
    await until('go-p2 settled', () => fake.results.some(r => r.id === 'go-p2'), 40);
    const r = fake.results.find(r => r.id === 'go-p2');
    check('up from her desk and gone: its seat and the chair are free again ' + JSON.stringify(r),
      r.status === 'arrived' && g.desk.seats[0].userData.by == null && g.chair.seats.every(s => s.userData.by == null) && !g.p.deskSeat);
    // (11-16, user) Someone else already on the chair at her desk (the user sat down there: yard_input sitDown marks it
    // hers), then her work begins: the desk's seat is not hers either; she stands in her room, still at work, screen lit.
    const other = { name: 'someone else' };
    for (const s of g.chair.seats) s.userData.by = other;
    fake.desk.push({ member: 'gpt', since: 99 });
    await until('gpt at work again', () => C.state().desks.some(x => x.member === 'gpt' && x.seated));
    await sleep(300);
    check('the chair at her desk taken by another: she does not sit at the desk ' + JSON.stringify({ phase: g.p.nav?.phase }),
      g.desk.seats[0].userData.by == null && g.p.chair !== g.desk.seats[0] && !g.p.deskSeat && g.p.nav?.phase !== 'sit');
    check('the chair at her desk taken by another: it stays the other\'s', g.chair.seats.every(s => s.userData.by === other));
    check('the chair at her desk taken by another: she works standing, screen lit', g.p.atDesk && g.desk.screenPane.visible);
    for (const s of g.chair.seats) s.userData.by = null;
    fake.desk = [];
    await until('everyone off the list', () => !C.state().desks.length);
    check('all work over: every screen dark', rooms.every(r => !r.desk.screenPane.visible));
    return checks;
  } finally {
    C.close(); window.fetch = fetchBefore; window.__pause = pausedBefore;
  }
}
