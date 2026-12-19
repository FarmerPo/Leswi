// Run on dyn.html opened with a token and roster a..d (tests/test_yard_commands_page.py). The backend is faked here:
// every request goes to this fake, nothing reaches Leswi. Checks the page side of home_go / home_act: each number runs
// once however often it is polled, results go back with the session's page id, a lost session drops unfinished work.
export async function runYardCommandChecks() {
  const people = window.__people, C = window.__yardCommands, checks = [];
  const check = (name, ok) => { checks.push({ name, ok }); if (!ok) throw Error(name + ' ' + JSON.stringify(fake.results)); };
  const by = (id) => people.find(p => p.member === id);
  const fake = { sessions: 0, page: null, queue: [], results: [], failPoll: false, disconnects: [], tokenless: 0,
    stop: [], stopped: [], stopAnswers: [], goodbyes: [], opened: [] };
  const fetchBefore = window.fetch, pausedBefore = window.__pause;
  window.fetch = async (url, opt = {}) => {
    const u = new URL(url, location.href), body = JSON.parse(opt.body || '{}'), ok = (o) => new Response(JSON.stringify(o), { status: 200 });
    if (!u.searchParams.get('t')) fake.tokenless++;
    if (u.pathname === '/api/yard/session' && fake.failSession) { fake.failSession--; fake.failedSessions = (fake.failedSessions || 0) + 1; return new Response('{}', { status: 503 }); }
    if (u.pathname === '/api/yard/session') { fake.sessions++; fake.opened.push(body); fake.page = 'P' + fake.sessions; return ok({ page: fake.page, timeout: 120 }); }
    if (u.pathname === '/api/yard/poll') {
      fake.polls = (fake.polls || 0) + 1;
      if (body.scene) (fake.scenes = fake.scenes || []).push(body.scene);
      if (fake.hold) { const h = fake.hold; fake.hold = null; h.taken = true; await h.gate; return ok({ commands: h.commands }); }
      if (fake.failPoll || body.page !== fake.page) return new Response('{"error":"院子页面连接已失效，请重新连接。"}', { status: 400 });
      const stop = fake.stop.filter(id => !fake.stopped.includes(id));
      const said = fake.said || [], told = fake.told || []; fake.said = []; fake.told = [];
      return ok({ commands: fake.queue.filter(c => !fake.results.some(r => r.id === c.id) && !fake.stop.includes(c.id)), cancel: stop, said, told });
    }
    if (u.pathname === '/api/yard/happened') { (fake.happened = fake.happened || []).push(body); return ok({ ok: true }); }
    if (u.pathname === '/api/yard/result') { fake.results.push(body); return ok({ id: body.id, status: body.status, accepted: true }); }
    if (u.pathname === '/api/yard/cancelled') { fake.stopped.push(body.id); fake.stopAnswers.push(body); return ok({ id: body.id, cancelled: true }); }
    if (u.pathname === '/api/yard/disconnect') { fake.disconnects.push(body.page); fake.goodbyes.push(body); return ok({ ok: true }); }
    throw Error('unexpected request ' + u.pathname);
  };
  const until = async (what, ok, s = 40) => { for (let i = 0; i < s * 20; i++) { if (ok()) return; await new Promise(r => setTimeout(r, 50)); } throw Error('timed out: ' + what + ' ' + JSON.stringify({ results: fake.results, state: C.state() })); };
  const result = (id) => fake.results.filter(r => r.id === id);
  const later = Date.now() / 1000 + 300;
  const cmd = (id, member, extra) => fake.queue.push({ id, member, status: 'submitted', deadline: later, ...extra });
  try {
    C.close(); C.connect(); window.__pause = false;
    await until('session opened', () => fake.sessions === 1);
    // (11-10, second piece) words to her go to Leswi and no stand-in reply is made up here; what she answers comes with
    // a poll and shows over her head
    const bubbles = () => [...document.querySelectorAll('#yard-bubbles .yard-bubble')].map(e => e.textContent);
    const unanswered = dispatchEvent(new CustomEvent('yard:say', { detail: { to: { member: 'a' }, text: '在干嘛呢' }, cancelable: true }));
    await until('words told to Leswi', () => fake.happened?.length);
    check('words to her are told as addressed to her', fake.happened[0].kind === 'addressed' && fake.happened[0].target === 'a'
      && fake.happened[0].text === '在干嘛呢');
    check('in Leswi no stand-in reply is made up', unanswered === false);
    fake.said = [{ member: 'a', text: '我在这儿呢。' }];
    await until('her answer over her head', () => bubbles().includes('我在这儿呢。'));
    check('her answer shows over her head', bubbles().includes('我在这儿呢。') && !bubbles().includes('（测试回复）'));
    // go to another member: arrives once, beside her, facing her; polled again and again meanwhile
    const a = by('a'), b = by('b');
    cmd('go-1', 'a', { go: 'b' });
    await until('go-1 settled', () => result('go-1').length);
    await new Promise(r => setTimeout(r, 2500));   // (more polls with go-1 still listed would run it again)
    check('go to a member reports arrived once', result('go-1').length === 1 && result('go-1')[0].status === 'arrived');
    check('result carries this session', result('go-1')[0].page === fake.page);
    const gap = Math.hypot(a.wrap.position.x - b.wrap.position.x, a.wrap.position.z - b.wrap.position.z);
    check('she stands beside the one she went to (' + gap.toFixed(1) + ')', gap <= 2 * 6 + 6 && !a.nav);
    check('she stays there, standing, instead of wandering on', a.stay === true && a.rig.layers.base?.name === '待机');
    check('perceivers name members only', Object.keys(result('go-1')[0].perceivers).every(k => by(k) && k !== 'a'));
    // the same motion twice under two numbers: done twice; one number delivered over several polls: done once
    cmd('act-1', 'c', { act: '点头', target: '', expression: 'smile' });
    await until('act-1 settled', () => result('act-1').length);
    check('chosen smile reaches the real block face', by('c').forceExpr === 'smile' && by('c').faceRig?.cur.blush > 0.25);
    cmd('act-2', 'c', { act: '点头', target: 'user', expression: 'shy' });
    await until('act-2 settled', () => result('act-2').length);
    check('each action can choose a different face', by('c').forceExpr === 'shy' && by('c').faceRig?.cur.blush > 0.85);
    await new Promise(r => setTimeout(r, 2500));
    check('act done once per number', result('act-1').length === 1 && result('act-2').length === 1
      && result('act-1')[0].status === 'done' && result('act-2')[0].status === 'done');
    // what cannot be done says why, and is not faked
    cmd('bad-act', 'c', { act: '不存在的动作' }); cmd('bad-go', 'd', { go: '不存在的地方' });
    cmd('move-1', 'd', { move: '椅子', to: '床', turn: 0 }); cmd('nobody', 'zz', { go: 'a' }); cmd('base', 'b', { act: '女走' });
    await until('refusals settled', () => ['bad-act', 'bad-go', 'move-1', 'nobody', 'base'].every(id => result(id).length));
    check('refusals fail with a reason', ['bad-act', 'bad-go', 'move-1', 'nobody', 'base'].every(id => result(id).length === 1 && result(id)[0].status === 'failed' && result(id)[0].text));
    // (11-14, user) two together, 11-05's rule: she who asks goes first and stands asking; the other's own answer decides
    const pc = by('c'), dd = by('d');
    await until('c and d free', () => !pc.nav && !dd.nav && !pc.inter && !dd.inter);
    cmd('pair-1', 'c', { act: '牵手', target: 'd' });
    await until('pair-1 settled', () => result('pair-1').length, 60);
    check('she walks over and waits for the answer', result('pair-1')[0].status === 'done' && /等她自己决定/.test(result('pair-1')[0].text)
      && pc.inter?.phase === 'asked' && dd.inter?.phase === 'consider');
    await new Promise(r => setTimeout(r, 1500));
    check('nobody answers for her', dd.inter?.phase === 'consider' && pc.inter?.phase === 'asked');
    cmd('ans-1', 'd', { act: '接', target: 'c' });
    await until('ans-1 settled', () => result('ans-1').length);
    check('her yes: the two hold hands', result('ans-1')[0].status === 'done' && pc.inter?.phase === 'together'
      && dd.inter?.phase === 'together' && pc.rig.layers.up?.name?.startsWith('牵手'));
    cmd('let-go', 'c', { act: '挥手' });
    await until('let go', () => result('let-go').length && !pc.inter && !dd.inter);
    // (Codex's review: hand in hand, she who asked chooses to go elsewhere -- the two let go and she goes, not refused)
    cmd('pair-1b', 'c', { act: '牵手', target: 'd' });
    await until('pair-1b settled', () => result('pair-1b').length, 60);
    cmd('ans-1b', 'd', { act: '接', target: 'c' });
    await until('ans-1b together', () => result('ans-1b').length && pc.inter?.phase === 'together');
    cmd('leave-1', 'c', { go: 'a' });
    await until('leave-1 settled', () => result('leave-1').length, 60);
    check('together, she may simply walk away: they let go and she goes', result('leave-1')[0].status === 'arrived'
      && !pc.inter && !dd.inter);
    cmd('pair-2', 'c', { act: '拥抱', target: 'd' });
    await until('pair-2 settled', () => result('pair-2').length, 60);
    cmd('ans-2', 'd', { act: '不接', target: 'c' });
    await until('ans-2 settled', () => result('ans-2').length);
    await until('no: both free again', () => !pc.inter && !dd.inter);
    check('her no: a shake of the head, both stay where they are', result('ans-2')[0].status === 'done' && pc.stay && !pc.nav);
    cmd('ans-3', 'b', { act: '接', target: 'a' }); cmd('pair-3', 'b', { act: '牵手', target: 'user' });
    await until('lone answers settled', () => result('ans-3').length && result('pair-3').length);
    check('an answer with nobody asking, or a pair with the user, fails with a reason',
      ['ans-3', 'pair-3'].every(id => result(id)[0].status === 'failed' && result(id)[0].text));
    // the user's invitation: the talk box ticked as one goes to Leswi as kind invite, to whom was ticked
    dispatchEvent(new KeyboardEvent('keydown', { code: 'KeyT', bubbles: true }));
    const box = document.querySelector('[data-talk]');
    await until('talk box open', () => !box.hidden);
    box.querySelector('[data-invite]').click();
    const ticks = [...box.querySelectorAll('[data-invite-who] input')];
    check('everyone ticked at first', ticks.length >= 4 && ticks.every(t => t.checked));
    ticks.find(t => t.value === 'b').click();
    box.querySelector('[data-say]').value = '大家过来拍照了';
    box.dispatchEvent(new Event('submit', { cancelable: true }));
    await until('invitation told', () => fake.happened.some(h => h.kind === 'invite'));
    const inv = fake.happened.find(h => h.kind === 'invite');
    check('invitation goes to whom was ticked, the words as written', inv.text === '大家过来拍照了' && !inv.members.includes('b')
      && inv.members.includes('a'));
    fake.told = ['A回了你的邀请（大家过来拍照了）：来。'];
    await until('answer shown in the yard', () => /A回了你的邀请/.test(document.querySelector('[data-status]').textContent));
    // a newer command for the same member interrupts the one she is doing
    const d = by('d');
    cmd('go-2', 'd', { go: 'a' });
    await until('d walking', () => d.nav?.kind === 'cmd');
    cmd('act-3', 'd', { act: '挥手' });
    await until('go-2 settled', () => result('go-2').length);
    check('superseded walk is interrupted', result('go-2')[0].status === 'interrupted');
    await until('act-3 settled', () => result('act-3').length);
    // the session lost while walking: her walk stops, nothing is reported for it, a new session is opened
    cmd('go-3', 'b', { go: 'd' });
    await until('b walking', () => b.nav?.kind === 'cmd');
    const lostPage = fake.page;
    fake.failPoll = true;
    await until('walk dropped', () => !b.nav);
    fake.failPoll = false;
    await until('new session', () => fake.sessions >= 2, 60);
    await new Promise(r => setTimeout(r, 2500));
    check('lost session: no late result for its work', result('go-3').length === 0);
    check('lost session: the number is not run again on the new session', !(b.nav?.kind === 'cmd'));
    // its work was stopped here, so the next session says so -- as stopped, not as destroyed -- once (GPT's review, 11-09)
    const told = fake.opened.at(-1);
    check('lost session: the next session says the lost page was stopped', told.stopped?.includes(lostPage)
      && told.previous === undefined && told.destroyed === undefined && !told.stopped.includes(fake.page));
    check('lost session: told once, then forgotten', sessionStorage.getItem('leswi-yard-pages-stopped') === null);
    // the session that should tell it fails: the page is kept and told by the session that does open
    const lostAgain = fake.page; let n0 = fake.sessions;
    fake.failSession = 1; fake.failPoll = true;
    await until('dropped again', () => C.state().page === null);
    fake.failPoll = false;
    await until('a session opened after a failed one', () => fake.sessions > n0 && C.state().page, 60);
    check('lost session: told even when the first new session failed', fake.failedSessions === 1
      && fake.opened.at(-1).stopped?.includes(lostAgain) && !fake.opened.at(-1).stopped.includes(lostPage)
      && sessionStorage.getItem('leswi-yard-pages-stopped') === null);
    // settled as not done before her body took it up: the motion handed over is withdrawn and never begins later; one
    // under way is stopped; one asked after it is left alone (GPT's review, 11-09). Frames held still with __pause, as
    // when the yard is not drawing.
    const layersOf = (p) => [p.rig.layers.act, p.rig.layers.up];
    const fresh = (p, w, before) => layersOf(p).find(l => l && l.name.startsWith(w) && !before.includes(l));
    const loseSession = async (what) => {
      const n = fake.sessions; fake.failPoll = true;
      await until(what + ' dropped', () => !C.state().jobs.length);
      fake.failPoll = false; await until(what + ' new session', () => fake.sessions > n, 60);
    };
    const c = by('c'), soon = () => Date.now() / 1000 + 2;
    window.__pause = true; let before = layersOf(c);
    cmd('act-4', 'c', { act: '点头', expression: 'pout' });
    await until('act-4 handed over', () => c.pendingAct === '点头');
    await loseSession('act-4');
    window.__pause = false; await new Promise(r => setTimeout(r, 1500));
    check('lost session: the cancelled expression is restored', c.forceExpr === 'shy');
    check('lost session: the pending motion is withdrawn and never begins', c.pendingAct === undefined && !fresh(c, '点头', before) && !result('act-4').length);
    window.__pause = true; before = layersOf(c);
    cmd('act-5', 'c', { act: '点头', deadline: soon() });
    await until('act-5 handed over', () => c.pendingAct === '点头');
    await until('act-5 expired', () => !C.state().jobs.length);
    window.__pause = false; await new Promise(r => setTimeout(r, 1500));
    check('timed out: the pending motion is withdrawn and never begins', c.pendingAct === undefined && !fresh(c, '点头', before) && !result('act-5').length);
    window.__pause = true; before = layersOf(c);
    cmd('act-6', 'c', { act: '点头', deadline: soon() });
    await until('act-6 handed over', () => c.pendingAct === '点头');
    c.pendingAct = '挥手';   // (asked again after it, as by the yard's own buttons)
    await until('act-6 expired', () => !C.state().jobs.length);
    check('a motion asked after the cancelled one is kept', c.pendingAct === '挥手');
    window.__pause = false;
    await until('the later wave begins', () => fresh(c, '挥手', before));
    before = layersOf(b);
    cmd('act-7', 'b', { act: '挥手' });
    await until('act-7 waving', () => fresh(b, '挥手', before));
    const wave = fresh(b, '挥手', before);
    await loseSession('act-7');
    check('lost session: the motion under way is stopped', wave.ending && wave.endAt - wave.start < 2.4 && !result('act-7').length);
    cmd('act-8', 'b', { act: '点头' });
    await until('act-8 settled', () => result('act-8').length);
    check('the next command after a cancelled one runs to its end', result('act-8')[0].status === 'done');
    // an answer from a connection already closed comes back late: it starts nothing, marks nothing seen, restores no
    // session -- after close() alone, and after close() and a new connection (GPT's review, 11-09)
    const holdPoll = (commands) => { const h = { commands }; h.gate = new Promise(r => { h.open = r; }); fake.hold = h; return h; };
    const sleep = (ms) => new Promise(r => setTimeout(r, ms));
    const untouched = (id, p, before) => !C.state().seen.includes(id) && !C.state().jobs.length && p.pendingAct === undefined
      && !fresh(p, '点头', before) && !result(id).length;
    before = layersOf(c);
    const h1 = holdPoll([{ id: 'late-1', member: 'c', act: '点头', status: 'submitted', deadline: later }]);
    await until('poll held', () => h1.taken);
    let n = fake.sessions; C.close(); const polls = fake.polls;
    h1.open(); await sleep(2000);
    check('closed: a late answer starts nothing', untouched('late-1', c, before));
    check('closed: a late answer restores no session and polls no more', C.state().page === null && fake.sessions === n && fake.polls === polls);
    C.connect();
    await until('reconnected after close', () => fake.sessions > n && C.state().page);
    before = layersOf(c);
    const h2 = holdPoll([{ id: 'late-2', member: 'c', act: '点头', status: 'submitted', deadline: later }]);
    await until('poll held again', () => h2.taken);
    n = fake.sessions; C.close(); C.connect();
    await until('new connection while the old answer hangs', () => fake.sessions > n && C.state().page === fake.page);
    const page2 = fake.page;
    h2.open(); await sleep(2000);
    check('reconnected: the old connection\'s late answer starts nothing', untouched('late-2', c, before));
    check('reconnected: the new session is kept', C.state().page === page2 && fake.sessions === n + 1);
    cmd('act-9', 'c', { act: '点头' });
    await until('act-9 settled', () => result('act-9').length);
    check('an action without expression follows its own motion again', c.forceExpr === null);
    check('reconnected: the new connection runs commands once', result('act-9').length === 1 && result('act-9')[0].status === 'done' && result('act-9')[0].page === page2);
    // asked to stop: the walk stops, the stop is answered once; a number asked to stop before it was taken up never runs;
    // a walk that already arrived is told as arrived before the stop answer
    cmd('go-4', 'a', { go: 'd' });
    await until('a walking', () => a.nav?.kind === 'cmd');
    fake.stop.push('go-4');
    await until('go-4 stop answered', () => fake.stopped.includes('go-4'));
    await sleep(2500);
    check('stopped: the walk stops, the stop is answered once, no result', !a.nav && !result('go-4').length
      && fake.stopAnswers.filter(s => s.id === 'go-4').length === 1 && fake.stopAnswers[0].page === C.state().page);
    fake.stop.push('never'); fake.queue.push({ id: 'never', member: 'c', act: '点头', status: 'submitted', deadline: later });
    await until('never stop answered', () => fake.stopped.includes('never'));
    check('stopped before taken up: it never runs', !result('never').length && C.state().seen.includes('never'));
    // sat down, reading: what the page sends keeps her sitting and reading (Codex's review, 11-10: both came out empty)
    cmd('sit-1', 'd', { act: '坐下' }); cmd('read-1', 'b', { act: '看书' });
    await until('sit-1 and read-1 settled', () => result('sit-1').length && result('read-1').length);
    // (11-16, user: on a real seat near her, or kneeling where she is when there is none -- the act is the one she is in)
    await until('d sat', () => d.nav?.phase === 'sit' && d.rig.layers.act?.name === d.nav.act);
    const satAs = d.nav.act, satOn = d.chair;
    const sent = (id) => C.bodies().find(x => x.member === id);
    check('sat down: on a real seat or the floor, no chair made ' + JSON.stringify({ satAs, floor: !!satOn?.userData.floor }),
      (satOn?.userData.floor ? satAs === '坐垫正坐' && !satOn.parent : satAs === '坐下' && window.__world.seats.includes(satOn)));
    check('sat down: the snapshot keeps her sitting', sent('d').pose === satAs);
    check('reading: the snapshot keeps her reading', sent('b').hands === '看书');
    cmd('go-5', 'a', { go: 'c' });
    await until('a walking to c', () => a.nav?.kind === 'cmd');
    check('walking: the snapshot keeps no pose', sent('a').pose === '' && sent('a').hands === '');
    await until('go-5 settled', () => result('go-5').length);
    // (the fake has go-5 a moment before the page takes it off its outbox -- the page still reads the answer -- so wait
    //  for that too: below, a non-empty outbox has to mean act-10. 11-13 a publish-like run closed in that moment, and
    //  the goodbye carried go-5 instead of act-10.)
    await until('go-5 off the outbox', () => !C.state().outbox);
    // unloading:the goodbye says destroyed and carries what was still waiting to be sent; the tab remembers the page,
    // and the next session names it as the one that was destroyed. A plain close names nothing.
    const unloaded = C.state().page, fakeFetch = window.fetch;
    window.fetch = async (url, opt) => {   // (results cannot get through: they stay in the outbox)
      if (new URL(url, location.href).pathname === '/api/yard/result') return new Response('{}', { status: 503 });
      return fakeFetch(url, opt);
    };
    cmd('act-10', 'c', { act: '点头' });
    await until('act-10 waiting to be sent', () => C.state().outbox > 0);
    C.close(true);
    window.fetch = fakeFetch;
    const bye = fake.goodbyes.at(-1);
    check('unloading: goodbye says destroyed and carries the waiting result', bye.page === unloaded && bye.destroyed === true
      && bye.results.some(r => r.id === 'act-10' && r.status === 'done'));
    check('unloading: the goodbye carries her sitting and reading', bye.bodies?.some(x => x.member === 'd' && x.pose === satAs)
      && bye.bodies.some(x => x.member === 'b' && x.hands === '看书'));
    check('unloading: the tab remembers the page', sessionStorage.getItem('leswi-yard-page-left') === unloaded);
    n = fake.sessions; C.connect();
    await until('session after reload', () => fake.sessions > n && C.state().page);
    check('reloaded: the new session names the destroyed page', fake.opened.at(-1).previous === unloaded && fake.opened.at(-1).destroyed === true);
    check('reloaded: named once only', sessionStorage.getItem('leswi-yard-page-left') === null
      && sessionStorage.getItem('leswi-yard-pages-stopped') === null && !(fake.opened.at(-1).stopped || []).includes(unloaded));
    // opened again from that goodbye: she is already sat where she was, on the same real seat or the floor, the motion at
    // its end -- not walked to a seat -- and reading again without fetching; nothing is run or reported for it
    d.pendingAct = null; b.rig.layers.up && (b.rig.layers.up.ending = true, b.rig.layers.up.endAt = b.lastT);
    await until('d up again', () => !d.nav && !d.rig.layers.act && !b.rig.layers.up);
    const was = bye.bodies.find(x => x.member === 'd'), readWas = bye.bodies.find(x => x.member === 'b');
    const jobsBefore = fake.results.length;
    C.place([was, readWas]);
    const Ad = d.rig.layers.act, here = () => Math.hypot(d.wrap.position.x - was.pos[0], d.wrap.position.z - was.pos[1]);
    check('reopened: she is sitting at once, not walking to a seat ' + JSON.stringify({ phase: d.nav?.phase, act: Ad?.name,
      w0: Ad?.w0, ran: Ad && d.lastT - Ad.t0, off: here() }), d.nav?.phase === 'sit' && Ad?.name === satAs && Ad.w0 === 1
      && d.lastT - Ad.t0 >= 2.4 && here() < 0.5);
    check('reopened: reading at once, no book fetched', b.rig.layers.up?.name === '看书' && b.rig.layers.up.w0 === 1 && !b.nav);
    await sleep(1500);
    const sameSeat = satOn?.userData.floor ? d.chair?.userData.floor && !d.chair.parent : d.chair === satOn && satOn.userData.by === d;
    check('reopened: still sitting, still there, on the same seat (no chair made)', d.nav?.phase === 'sit' && d.rig.layers.act === Ad && !Ad.ending
      && here() < 0.5 && sameSeat && b.rig.layers.up?.name === '看书' && !b.rig.layers.up.ending);
    check('reopened: nothing run or reported for it', !C.state().jobs.length && fake.results.length === jobsBefore);
    // (11-10) the home's places have names; what is where goes with each poll for her waking
    const lawn = C.resolve('前面空地', a), spot = C.resolve('去空地挥手', a);
    check('a named place is found', !!lawn?.at && !!spot?.at && lawn.name === '前面空地' && C.resolve('客厅', a)?.name === '客厅');
    check('a place that is not there is not guessed', C.resolve('月亮上', a) === null);
    // (Codex's review 11-10) a room that is not here is not swapped for her own, nor for anyone's
    const rooms = C.scene().rooms;
    check('a room that is not here is not found ' + JSON.stringify(rooms), rooms.length > 0
      && C.resolve(rooms[0].name, d)?.name === rooms[0].name
      && ['小明的房间', '不存在的房间'].every(w => C.resolve(w, d) === null && C.resolve(w, a) === null));
    check('to the user by plain words', !!C.resolve('我身边', a)?.who && C.resolve('我身边', a).who === C.resolve('user', a).who);
    check('where a named place is, in words', C.where(lawn.at) === '前面空地');
    const now = fake.scenes?.at(-1);
    check('what is where goes with the poll ' + JSON.stringify(now?.people?.[0] || null), !!now && now.places.includes('前面空地')
      && now.people.some(x => x.member === 'd' && x.pose === '坐下' && Array.isArray(x.pos)));
    // (11-10) sat down is not being busy: sent somewhere, she gets up first and goes
    const routeBefore = window.__yardNav.route, riseRoutes = [];
    window.__yardNav.route = (...args) => { const path = routeBefore(...args); riseRoutes.push({ from: args[0].toArray(), to: args[1]?.toArray(), length: path.length,
      foot: d.chair?.userData.foot, player: window.__avatar.wrap.position.toArray(), others: people.map(p => [p.member, p.wrap.position.toArray()]) }); return path; };
    cmd('go-sat', 'd', { go: '前面空地' });
    await until('go-sat settled', () => result('go-sat').length, 30);
    const gone = result('go-sat')[0]; window.__yardNav.route = routeBefore;
    if (gone.status !== 'arrived') throw Error('起身路线：' + JSON.stringify(riseRoutes.slice(-1)));
    check('sat down and sent somewhere: she gets up and arrives ' + JSON.stringify({ status: gone.status, text: gone.text }),
      gone.status === 'arrived' && !d.nav && C.where(d.wrap.position) === '前面空地');
    d.pendingAct = null;
    n = fake.sessions; C.close(); C.connect();
    await until('session after plain close', () => fake.sessions > n && C.state().page);
    check('plain close: goodbye claims nothing, next session names nothing', fake.goodbyes.at(-1).destroyed === undefined
      && fake.opened.at(-1).previous === undefined);
    check('every request carried the token', fake.tokenless === 0);
    C.close();
    check('closing says goodbye with the page id', fake.disconnects.includes(fake.page));
    return checks;
  } finally {
    C.close(); window.fetch = fetchBefore; window.__pause = pausedBefore;
  }
}
