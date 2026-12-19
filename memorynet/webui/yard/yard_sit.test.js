// Run on dyn.html opened with a token and roster a..d (tests/test_yard_sit_page.py). The backend is faked here: nothing
// reaches Leswi. (11-16, user: "找个地方坐" made a chair out of nothing on the lawn, and it stayed after she left.)
// She sits on a real seat only: the one where she said, else the nearest free one she can walk to; none near, she
// kneels where she is. No chair is ever added to the yard -- asked, getting up, or opened again from an old save.
import * as THREE from 'three';

export async function runYardSitChecks() {
  const people = window.__people, C = window.__yardCommands, nav = window.__yardNav, W = window.__world, m = window.__YARD.metersPerUnit;
  const checks = [];
  const fake = { queue: [], results: [] };
  const check = (name, ok) => { checks.push({ name, ok }); if (!ok) throw Error(name + ' ' + JSON.stringify(fake.results)); };
  const fetchBefore = window.fetch, pausedBefore = window.__pause;
  window.fetch = async (url, opt = {}) => {
    const u = new URL(url, location.href), body = JSON.parse(opt.body || '{}'), ok = (o) => new Response(JSON.stringify(o), { status: 200 });
    if (u.pathname === '/api/yard/session') return ok({ page: 'S1', timeout: 120 });
    if (u.pathname === '/api/yard/poll')
      return ok({ commands: fake.queue.filter(c => !fake.results.some(r => r.id === c.id)), cancel: [], said: [], told: [], desk: [] });
    if (u.pathname === '/api/yard/result') { fake.results.push(body); return ok({ id: body.id, status: body.status, accepted: true }); }
    if (['/api/yard/happened', '/api/yard/disconnect', '/api/yard/cancelled'].includes(u.pathname)) return ok({ ok: true });
    throw Error('unexpected request ' + u.pathname);
  };
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  const until = async (what, ok, s = 40) => { for (let i = 0; i < s * 20; i++) { if (ok()) return; await sleep(50); } throw Error('timed out: ' + what + ' ' + JSON.stringify({ results: fake.results, state: C.state() })); };
  const result = (id) => fake.results.find(r => r.id === id);
  const later = () => Date.now() / 1000 + 300;
  const cmd = (id, member, extra) => fake.queue.push({ id, member, status: 'submitted', deadline: later(), ...extra });
  const by = (id) => people.find(p => p.member === id);
  const flat = (a, b) => Math.hypot(a.x - b.x, a.z - b.z) * m;
  // (a chair made for her would be a new child of the scene: count what hangs there)
  const sceneRoot = by('a').wrap.parent, count = () => sceneRoot.children.length;
  const put = (p, at) => { p.nav = null; p.pendingAct = undefined; p.stay = true; if (p.roam) p.roam.path = [];
    p.wrap.position.copy(at); };
  const upAndFree = async (p, id) => {   // (sent off a few metres: she gets up first and goes; the seat is free again)
    const from = nav.nearest(p.wrap.position, false).pos;   // (seated she may be just off the walking cells)
    const to = (nav.nodes || []).map(c => c.pos).find(c => { const d = flat(c, p.wrap.position); return d >= 1.5 && d <= 5
      && (nav.clear(from, c) || nav.route(from, c, undefined, p)?.length) && people.every(q => q === p || flat(q.wrap.position, c) > 1.5); });
    cmd(id, p.member, { go: `${(to.x * m).toFixed(3)},${(to.z * m).toFixed(3)}` });
    await until(id + ' settled', () => result(id), 40);
  };
  try {
    C.close(); C.connect(); window.__pause = false;
    await until('session opened', () => C.state().page);
    const seats = W.seats, items = W.props.items;
    const stand = (s) => s.getWorldPosition(new THREE.Vector3());
    const cellNear = (at, lo, hi) => (nav.nodes || []).map(c => c.pos).find(c => { const d = flat(c, at); return d >= lo && d <= hi; });
    // a seat with a walking cell beside it, and a spot ~2 m from it to start from
    const seat0 = seats.find(s => !s.userData.by && nav.nearest(stand(s), false) && flat(nav.nearest(stand(s), false).pos, stand(s)) <= 1
      && cellNear(stand(s), 1.5, 2.5));
    check('a real seat with a walking cell beside it', !!seat0);
    const before = count();

    // 1. no place said, a seat near: she walks over and sits on it -- a real seat, nothing added to the yard
    const a = by('a');
    put(a, cellNear(stand(seat0), 1.5, 2.5));
    const nearest = (p) => seats.filter(s => !s.userData.by).map(s => [s, flat(stand(s), p.wrap.position)]).sort((x, y) => x[1] - y[1])[0];
    const [want] = nearest(a);
    cmd('sit-near', 'a', { act: '坐下' });
    await until('sit-near done', () => result('sit-near'), 40);
    await until('a seated', () => a.nav?.phase === 'sit' && a.rig.layers.act?.name === a.nav.act, 20);
    check('nothing said: on a real seat near her ' + JSON.stringify({ r: result('sit-near'), act: a.nav.act, same: a.chair === want }),
      result('sit-near').status === 'done' && seats.includes(a.chair) && a.chair.userData.by === a && flat(a.wrap.position, stand(a.chair)) < 0.1);
    check('nothing said: the result says where she sat', /坐在了/.test(result('sit-near').text));
    check('sitting: no chair added to the yard', count() === before);
    const satOn = a.chair;
    await upAndFree(a, 'up-near');
    check('up and gone: the seat is free again, no chair left behind ' + JSON.stringify(result('up-near')),
      result('up-near').status === 'arrived' && !satOn.userData.by && a.chair !== satOn && count() === before);

    // 2. no seat within reach: she kneels where she is, on the floor -- nothing added
    const far = (nav.nodes || []).map(c => c.pos).find(c => seats.every(s => flat(stand(s), c) > 8)
      && people.every(q => flat(q.wrap.position, c) > 1.5));
    check('a spot with no seat near', !!far);
    const b = by('b'); put(b, far);
    cmd('sit-none', 'b', { act: '坐下' });
    await until('sit-none done', () => result('sit-none'), 20);
    await until('b kneeling', () => b.nav?.phase === 'sit' && b.rig.layers.act?.name === '坐垫正坐', 10);
    check('no seat near: kneels where she is ' + JSON.stringify(result('sit-none')), result('sit-none').status === 'done'
      && /就地跪坐/.test(result('sit-none').text) && flat(b.wrap.position, far) < 0.05 && b.chair?.userData.floor && !b.chair.parent);
    check('kneeling: no chair added to the yard', count() === before);
    // opened again from where she was: kneeling there again, still nothing added
    const kneelWas = C.bodies().find(x => x.member === 'b');
    check('kneeling: the snapshot keeps it', kneelWas.pose === '坐垫正坐');
    await upAndFree(b, 'up-none');
    check('up from the floor: gone, nothing left behind', result('up-none').status === 'arrived' && !b.chair && count() === before);

    // 3. a place said: she walks to that piece's own seat and sits there
    const piece = items.find(i => i.seats?.length && i.seats.some(s => !s.userData.by && s !== satOn) && i.label);
    check('a piece with a seat to name', !!piece);
    const c = by('c'); put(c, cellNear(stand(piece.seats[0]), 2, 6) || c.wrap.position.clone());
    cmd('sit-named', 'c', { act: '坐下', target: piece.id });
    await until('sit-named done', () => result('sit-named'), 40);
    check('a place said: on that piece\'s own seat ' + JSON.stringify({ r: result('sit-named'), piece: piece.id }),
      result('sit-named').status === 'done' && piece.seats.includes(c.chair) && c.chair.userData.by === c);
    check('a place said: no chair added', count() === before);
    await upAndFree(c, 'up-named');

    // 4. a place said with no seat there, or not there at all: not done, told why, nothing made, she does not sit
    const d = by('d'); put(d, far);
    cmd('sit-moon', 'd', { act: '坐下', target: '月亮上' });
    cmd('sit-lawn', 'd', { act: '坐下', target: '前面空地' });
    await until('sit-moon and sit-lawn', () => result('sit-moon') && result('sit-lawn'), 20);
    check('a place not there: not sat, told why ' + JSON.stringify(result('sit-moon')),
      result('sit-moon').status !== 'done' && /没有坐/.test(result('sit-moon').text));
    const lawnSeat = C.resolve('前面空地', d) && window.__seatAt(d, C.resolve('前面空地', d));
    check('a place with no free seat: not sat there, told why ' + JSON.stringify(result('sit-lawn')),
      lawnSeat ? result('sit-lawn').status === 'done' : result('sit-lawn').status === 'failed' && /没有空着/.test(result('sit-lawn').text));
    check('refused sitting: no chair made', count() === before);
    d.pendingAct = null; await sleep(300);

    // 5. an old save: sat down on the lawn where a chair was once made for her -- no chair is set down again
    const e = by('a'); put(e, far);
    await sleep(300);
    C.place([{ member: 'a', pos: [far.x, far.z], yaw: 0, stay: true, pose: '坐下', hands: '' }]);
    await sleep(500);
    check('old save on the lawn: no chair put back, she stands ' + JSON.stringify({ phase: e.nav?.phase, act: e.rig.layers.act?.name }),
      count() === before && !e.chair && e.nav?.phase !== 'sit');
    // ... while one saved on a real seat is on that seat again
    const s1 = seats.find(s => !s.userData.by && nav.nearest(stand(s), false));
    put(e, nav.nearest(stand(s1), false).pos);
    C.place([{ member: 'a', pos: [stand(s1).x, stand(s1).z], yaw: 0, stay: true, pose: '坐下', hands: '' }]);
    await sleep(500);
    check('saved on a real seat: on it again ' + JSON.stringify({ phase: e.nav?.phase }),
      e.chair === s1 && s1.userData.by === e && e.nav?.phase === 'sit' && count() === before);
    await upAndFree(e, 'up-saved');
    check('up from it: free again', !s1.userData.by && count() === before);
    return checks;
  } finally {
    C.close(); window.fetch = fetchBefore; window.__pause = pausedBefore;
  }
}
