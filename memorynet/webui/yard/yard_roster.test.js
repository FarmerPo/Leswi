// Run on an idle dyn.html?roster=[...] page, optionally with perf=codex,gpt. All event requests are intercepted.
export async function runYardRosterChecks() {
  const Q = new URLSearchParams(location.search), roster = JSON.parse(Q.get('roster') || '[]');
  const people = window.__people, input = window.__yardInput, m = window.__YARD.metersPerUnit;
  const checks = [], check = (name, ok) => { checks.push({ name, ok }); if (!ok) throw Error(name); };
  const copies = (Q.get('perf') || '').split(',').slice(0, 2).filter(id => roster.some(r => r.member === id)).length;
  check('one body per roster entry plus explicit performance copies', people.length === roster.length + copies);
  check('roster order, member ids, names and body files match exactly', roster.every((r, i) => {
    const p = people[i]; return p.id === r.member && p.member === r.member && p.name === (r.name ?? r.member) && p.body === r.body;
  }));
  check('performance copies have no member identity', people.slice(roster.length).every(p => !p.member));
  check('player has her own body and user identity', window.__avatar.id === 'user' && !people.includes(window.__avatar));
  if (!roster.length) return checks;
  const fetchBefore = window.fetch, address = location.href, paused = window.__pause, position = input.position.clone();
  const saved = people.map(p => ({ p, pos: p.wrap.position.clone(), yaw: p.wrap.rotation.y }));
  const requests = [];
  window.__pause = true;
  const url = new URL(address); url.searchParams.set('t', 'yard-roster-isolated-test'); history.replaceState(null, '', url);
  window.fetch = async (url, opt) => {
    if (new URL(url, location.href).pathname === '/api/yard/happened') {
      requests.push(JSON.parse(opt.body)); return new Response('{}', { status: 200 });
    }
    throw Error('Unexpected request in isolated roster check');
  };
  try {
    input.position.set(0, 0, 120); people.forEach((p, i) => p.wrap.position.set((30 + i) / m, 0, 120));
    const p = people[0]; p.wrap.position.set(2.9 / m, 0, 120);
    check('ledger request succeeds', await window.__yardHappened.tell({ kind: 'say', text: '近处说话' }));
    let event = requests.at(-1), view = event.perceivers[p.member];
    check('near voice carries clear, familiar actor and player position', view.heard && view.clear && view.who === 'user' && event.place.join() === '0,120');
    check('distant members and performance copies never enter perceiver list', Object.keys(event.perceivers).join() === p.member);
    p.wrap.position.x = 3.1 / m;
    await window.__yardHappened.tell({ kind: 'addressed', target: p.member, text: '远处说话' });
    view = requests.at(-1).perceivers[p.member];
    check('3.1 m voice is heard without clear, addressed member gets toMe', view.heard && !view.clear && view.toMe);
    // Use the real front wall, away from door and window openings.
    const H = window.__YARD.house, x = (H.rooms[0][0] + H.rooms[0][1]) / 2;
    input.position.set(x, 0, H.z1 + 0.5 / m); p.wrap.position.set(x, 0, H.z1 - 0.5 / m);
    await window.__yardHappened.tell({ kind: 'say', text: '隔墙说话' });
    check('wall prevents hearing and clear within 3 m', !requests.at(-1).perceivers[p.member]?.heard && !requests.at(-1).perceivers[p.member]?.clear);
    input.position.set(0, 0, 120); p.wrap.position.set(2 / m, 0, 120);
    dispatchEvent(new CustomEvent('yard:say', { detail: { to: { slot: 1, member: p.member }, text: '对你说' } }));
    event = requests.at(-1);
    check('yard:say uses exact member address and sense views', event.kind === 'addressed' && event.target === p.member && event.perceivers[p.member].clear);
    const rejectedFetch = window.fetch; window.fetch = async () => new Response('{}', { status: 400 });
    check('rejected ledger write reports failure', !(await window.__yardHappened.tell({ kind: 'say', text: '拒收' })));
    window.fetch = rejectedFetch;
    const noToken = new URL(address); noToken.searchParams.delete('t'); history.replaceState(null, '', noToken);
    check('standalone page does not write without a token', !(await window.__yardHappened.tell({ kind: 'say', text: '不写入' })));
    return checks;
  } finally {
    window.fetch = fetchBefore; history.replaceState(null, '', address); window.__pause = paused; input.position.copy(position);
    for (const { p, pos, yaw } of saved) { p.wrap.position.copy(pos); p.wrap.rotation.y = yaw; }
  }
}
