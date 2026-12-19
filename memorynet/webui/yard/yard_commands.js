// What a member chose at home (homecall.py: home_go, home_act, home_move) carried out by her body here, and the outcome
// sent back (web.py yard_command). The backend numbers each command; this page runs a number once only, and a page
// whose session is gone drops its unfinished work -- the backend has already settled it (interrupted when this page
// unloaded or was reloaded, unknown when only the connection was lost or the deadline passed). A lost session's work is
// stopped here, and the next session says so: the result stays unknown, but the member is no longer held up by it.
// (11-09, user: "只做走过去、做动作、回报这一条链" -- moving furniture is refused with its reason, not faked.)
import { PLACES, placeAt, placeNamed, placePoint } from './yard_places.js';
import { bedSides, bedKey } from './yard_bed.js';

const POLL_MS = 1000, BACKOFF_MAX_MS = 30000;
const RISE_S = 8;                     // (sat or lain down and sent somewhere: she gets up first, in at most this long)

export function makeYardCommands(d) {
  const { THREE, people, avatar, motions, nav, built, house, bodyR, walkStep, angLerp, smoothK, qt, sense, fwdOf, apiUrl, stop, stopUp, settle, hear, told } = d;
  // (11-14, user) The 11-05 motions for two, started by a member with another member (homegather.PAIRS): she goes first,
  // the other's own AI answers 接 or 不接 (dyn.html startInter, ai).
  const PAIRS = { 牵手: 'hand', 拥抱: 'hug', 亲吻: 'kiss', 后背抱: 'back', 公主抱: 'carry', 抱腰转: 'spin' };
  const ANSWERS = { 接: 'yes', 不接: 'no' };
  const mpu = d.metersPerUnit || 1;   // (metres per unit: the places are in metres)
  const jobs = new Map();           // member -> the job her body is doing now
  const seen = new Set();           // command ids taken up on this page: never run twice
  const outbox = [];                // results not yet delivered (kept and retried until the backend answers)
  const stopping = new Set();       // commands the backend asked to stop, stopped here, the answer not yet delivered
  let page = null, wait = POLL_MS, timer = null, stopped = false;
  // The page this tab ran before a reload (written as it unloaded): its work died with it, so the new session says so and
  // the backend settles it as interrupted rather than unknown. Kept until a session has been opened with it.
  const LEFT = 'leswi-yard-page-left';
  const left = () => { try { return sessionStorage.getItem(LEFT); } catch { return null; } };
  // Pages whose session was lost while this tab ran them: their work was stopped here (lose), so the next session says
  // so and the backend no longer holds the members up -- their results stay unknown. Kept in the tab until a session
  // has been opened with them, so a reload before reconnecting still tells it.
  const STOPPED = 'leswi-yard-pages-stopped';
  const lost = () => { try { const l = JSON.parse(sessionStorage.getItem(STOPPED) || '[]'); return Array.isArray(l) ? l : []; } catch { return []; } };
  const keepLost = (l) => { try { l.length ? sessionStorage.setItem(STOPPED, JSON.stringify(l.slice(-20))) : sessionStorage.removeItem(STOPPED); } catch {} };
  let gen = 0;                      // the connection's generation: bumped whenever a session is closed or lost, so an
                                    // answer that comes back after that belongs to a dead connection and is thrown away
  const facing = (from, to) => Math.atan2(-(to.x - from.x), -(to.z - from.z));
  const flat = (a, b) => Math.hypot(a.x - b.x, a.z - b.z);
  const lower = (s) => String(s || '').trim().toLowerCase();

  // The rooms, west to east, with their owners and the names they go by here ("Claude的房间").
  function roomList() {
    const rooms = built?.props?.snapshot?.().rooms || [];
    return rooms.map((r, i) => {
      const owner = people.find(q => q.member && [q.member, q.name].some(n => lower(n) === lower(r.owner)));
      return { ...r, span: house?.rooms?.[i], person: owner, name: `${owner?.name || r.owner}的房间` };
    });
  }
  // A place named in words: a member (id or name), the user, a room by its owner (or hers, said plainly: "回房间"),
  // a piece of furniture by its name, or one of the home's named places (yard_places.js).
  function resolve(to, self) {
    const w = lower(to); if (!w) return null;
    // These are explicit body destinations, never words guessed from the user's speech.
    const side = /^(?:站到|走到|到)?(.+?)(?:的)?(左|右)(?:边|侧)$/.exec(w);
    if (side) { const base = resolve(side[1], self); return base?.who ? { ...base, side: side[2] === '左' ? -1 : 1 } : null; }
    const xy = /^(?:坐标)?[（(]?\s*(-?\d+(?:\.\d+)?)\s*[,，]\s*(-?\d+(?:\.\d+)?)\s*[）)]?$/.exec(w);
    if (xy) return { at: new THREE.Vector3(Number(xy[1]) / mpu, 0, Number(xy[2]) / mpu), room: true, exact: true };
    if (['user', '用户', '你', '我', '我身边', '我这儿', '我这里', '我旁边', '用户身边', '用户旁边', '你身边'].includes(w)) return { who: avatar };
    const q = people.find(q => q.member && q !== self && (lower(q.member) === w || lower(q.name) === w
      || [`${lower(q.member)}身边`, `${lower(q.name)}身边`, `${lower(q.member)}旁边`, `${lower(q.name)}旁边`].includes(w)));
    if (q) return { who: q };
    const known = (s) => w.includes(lower(s));
    const rooms = roomList();
    const named = rooms.find(r => r.span && (known(r.owner) || (r.person && known(r.person.name))));
    // (no owner named: "房间", "回房间", "我的房间" -- hers. Someone else's room that is not here ("小明的房间") is not
    // swapped for hers: it is not found, and she is told so -- Codex's review 11-10)
    const plain = /^(回到?|去|进|到)?(我的?|自己的?)?房间?里?$/.test(w);
    const room = /房/.test(w) && (named || (plain && self && rooms.find(r => r.span && r.person === self)));
    if (room) return { at: new THREE.Vector3((room.span[0] + room.span[1]) / 2, 0, (house.z0 + house.z1) / 2), room: true, name: room.name };
    if (/房间/.test(w)) return null;
    const items = (built?.props?.items || []).filter(i => i.object && !i.book);
    const exact = items.filter(i => lower(i.id) === w || lower(i.label) === w), loose = items.filter(i => i.label && known(i.label));
    const from = self?.wrap.position || new THREE.Vector3();
    const near = (list) => list.map(i => {
      // Baked bed vertices already contain their room coordinates; the movable group's origin is not its centre.
      const node = i.lie?.point, rect = node?.userData.rect;
      const at = rect ? node.userData.prop.localToWorld(new THREE.Vector3((rect[0] + rect[2]) / 2, node.position.y, (rect[1] + rect[3]) / 2))
        : i.object.getWorldPosition(new THREE.Vector3());
      return { i, at };
    }).sort((a, b) => flat(a.at, from) - flat(b.at, from))[0];
    if (exact.length) { const pick = near(exact); return { at: pick.at, thing: pick.i }; }
    const spot = placeNamed(w);
    if (spot) { const [x, z] = placePoint(spot); return { at: new THREE.Vector3(x / mpu, 0, z / mpu), room: true, name: spot.name }; }
    const pick = near(loose);
    return pick ? { at: pick.at, thing: pick.i } : null;
  }
  // Where a point is, in words: a room by its owner, her balcony, a named place, or just the yard.
  function where(pos, rooms = roomList()) {
    const room = house && rooms.find(r => r.span && pos.x >= r.span[0] && pos.x <= r.span[1]);
    if (room && pos.z >= house.z0 && pos.z <= house.z1) return room.name;
    if (room && pos.z < house.z0) return room.name.replace(/房间$/, '阳台');
    return placeAt(pos.x * mpu, pos.z * mpu)?.name || '院子里';
  }
  // What the home looks like now, for the backend to tell her when she wakes (homenet keep_scene): the places' and
  // rooms' names, who is where in what held pose, the things and where they stand. Positions in metres.
  function scene() {
    const m = (v) => [Math.round(v.x * mpu * 10) / 10, Math.round(v.z * mpu * 10) / 10];
    const items = (built?.props?.items || []).filter(i => i.object && i.label && !i.book).slice(0, 120);
    const rooms = roomList(), present = people.filter(p => p.member);
    const audible = p => present.filter(q => q !== p && sense.canHear({ pos: q.wrap.position }, p.wrap.position)).map(q => q.member);
    return {
      places: PLACES.map(p => p.name),
      rooms: rooms.filter(r => r.span).map(r => ({ owner: r.owner, name: r.name })),
      user: avatar?.wrap ? { where: where(avatar.wrap.position, rooms), pos: m(avatar.wrap.position) } : null,
      people: present.map(p => ({ member: p.member, where: where(p.wrap.position, rooms), pose: pose(p) || hands(p),
        ...(sense?.canHear ? { audible: audible(p) } : {}),
        walking: !!(p.nav && !p.nav.listening && /walk/.test(p.nav.phase || '')), pos: m(p.wrap.position) })),
      things: items.map(i => ({ label: i.label, where: where(i.object.getWorldPosition(new THREE.Vector3()), rooms) })),
    };
  }
  // Reserve landing space as soon as a command starts. A second arrival must not pick the same cell even while the
  // first body is still walking. Left/right are relative to the named person's facing, not the camera.
  function standFor(place, p) {
    const gap = 2 * bodyR + 2;
    const free = at => ![...people, avatar].some(q => q && q !== p && q.wrap && (q.wrap.visible || q === avatar)
      && flat(at, q.wrap.position) < gap) && ![...jobs.values()].some(j => j.p !== p && j.stand && flat(at, j.stand) < gap);
    if (place.who) {
      const c = place.who.wrap.position, dir = new THREE.Vector3(p.wrap.position.x - c.x, 0, p.wrap.position.z - c.z);
      if (place.side) { const f = fwdOf(place.who); dir.set(-f.z * place.side, 0, f.x * place.side); }
      if (dir.lengthSq() < 1e-6) dir.copy(fwdOf(place.who)); dir.normalize();
      for (let slot = 1; slot <= 6; slot++) {
        const goal = c.clone().addScaledVector(dir, gap * slot), cell = nav.nearest(goal, false);
        if (cell && flat(cell.pos, goal) <= bodyR && free(cell.pos)) return cell.pos.clone();
      }
      return null;
    }
    if (place.thing?.lie) return bedSides(place.thing.lie.point, p, built, nav, free)[0]?.stand.clone() || null;
    const cell = nav.nearest(place.at, false);
    if (!cell || flat(cell.pos, place.at) * mpu > (place.exact ? 0.35 : 1.5)) return null;
    if (free(cell.pos)) return cell.pos.clone();
    if (place.exact) return null; // An occupied coordinate is refused, not silently replaced with another destination.
    const choices = (nav.nodes || []).filter(c => flat(c.pos, place.at) * mpu <= 1.5 && free(c.pos));
    choices.sort((a, b) => flat(a.pos, place.at) - flat(b.pos, place.at));
    return choices[0]?.pos.clone() || null;
  }

  const perceivers = (p) => {
    if (!sense) return {};
    const listeners = people.filter(q => q.member).map(q => ({ id: q.member, pos: q.wrap.position, fwd: fwdOf(q) }));
    return sense.perceive({ kind: 'act', actor: p.member, at: [p.wrap.position.x, p.wrap.position.z] }, listeners).views || {};
  };
  function finish(job, status, text = '') {
    if (job.over) return; job.over = true;
    if (jobs.get(job.member) === job) jobs.delete(job.member);
    const p = job.p;
    if (p && p.nav && p.nav.job === job) p.nav = null;
    if (status === 'failed' || status === 'interrupted' || job.kind === 'gesture') cancel(job);
    outbox.push({ id: job.id, status, text, perceivers: p ? perceivers(p) : {} });
    flush();
  }
  // Dropped without a word: the backend has settled it already (timeout, or this page's session is gone).
  function drop(job) { job.over = true; jobs.delete(job.member); if (job.p?.nav?.job === job) job.p.nav = null; cancel(job); }
  // Settled as not done, so her body does not go on with it: what this command handed over and still owns is taken back --
  // the motion asked but not yet begun, the walk to a seat it set off, the motion still playing. Anything asked after it
  // is left alone (11-09, GPT's review: a nod cancelled while pending still began once the yard drew again).
  function cancel(job) {
    const p = job.p; if (!p || !job.asked) return;
    if (p.commandFace === job) {
      if (p.forceExpr === job.expression) p.forceExpr = job.faceBefore;
      p.commandFace = null;
    }
    if (job.kind === 'gesture') {
      if (p.rig.layers.gesture === job.layer) p.rig.layers.gesture = null;
      return;
    }
    if (!job.taken) { if (p.pendingAct === job.want) p.pendingAct = undefined; return; }
    if (p.pendingAct !== undefined) return;   // (something newer is already asked: it takes over by itself)
    if (job.nav && p.nav === job.nav) { p.pendingAct = null; return; }   // (dyn.html pose: the yard's own "stop", the seat let go)
    const l = job.layer;
    if (l &&p.rig.layers[job.slot] === l && !l.ending) (job.slot === 'act' ? stop : stopUp)?.(p.rig, qt(p));
  }
  // Past its deadline: the backend has settled it as not done. Checked before the bodies are posed each frame as well,
  // so a pending motion is withdrawn before it can begin.
  function expire() {
    const now = Date.now() / 1000;
    for (const job of [...jobs.values()]) if (job.deadline && now > job.deadline) drop(job);
  }

  function start(c) {
    const p = people.find(q => q.member && q.member === c.member), job = { id: c.id, member: c.member, p, c, deadline: c.deadline };
    if (!p) return finish(job, 'failed', '她现在不在院子里。');
    const before = jobs.get(c.member);
    if (before) finish(before, 'interrupted', '她换了一件事做。');
    jobs.set(c.member, job);
    if (!nav) return finish(job, 'failed', '院子还没有准备好。');
    if ('move' in c) return finish(job, 'failed', '院子现在还不能替成员搬家具，这次没有搬。');
    if ('go' in c) {
      const place = resolve(c.go, p);
      if (!place) return finish(job, 'failed', `院子里找不到“${c.go}”。`);
      const stand = standFor(place, p);
      if (!stand) return finish(job, 'failed', `“${c.go}”那里没有能站的地方。`);
      // (asking someone, being asked, or already together, and going elsewhere instead: that is her answer -- the two let
      //  go first. Being set down, or the spin, is not cut short: it ends, then she goes)
      if (p.inter && p.inter.ai && !['down', 'spin'].includes(p.inter.phase)) d.releasePair?.(p, qt(p));
      if (p.inter && !p.inter.ai) return finish(job, 'failed', '她正和别人在一起，先分开才能走开。');
      job.place = place; job.kind = 'go'; job.stand = stand;
      job.anchor = place.who?.wrap.position.clone();
      if (p.inter) { job.parting = qt(p); return; }
      // (11-10: sat or lain down is not being busy -- sent somewhere, she gets up first, then goes)
      if (p.nav && p.nav.kind !== 'cmd' && p.nav.phase === 'sit') { job.rising = qt(p); p.pendingAct = null; return; }
      if (p.nav && p.nav.kind !== 'cmd') return finish(job, 'failed', '她正忙着别的事，没有走。');
      walk(job);
      return;
    }
    if ('act' in c && ANSWERS[c.act]) {   // (her answer to the one standing beside her, asking)
      const I = p.inter, other = I && I.other;
      if (!I || !I.ai || I.role !== 'recv' || I.phase !== 'consider' || (c.target && other?.member !== c.target))
        return finish(job, 'failed', '跟前没有在等她回答的人，对方可能已经走开了。');
      I.answer = ANSWERS[c.act]; job.kind = 'answer'; job.other = other;
      return;
    }
    if ('act' in c && PAIRS[c.act] && c.target) {   // (she goes first; the other decides once she is there)
      const q = resolve(c.target, p)?.who;
      if (!q || q === avatar || !q.member) return finish(job, 'failed', `“${c.target}”不是家里的成员，这个动作要两个人。`);
      if (p.inter || q.inter) return finish(job, 'failed', '她们当中有人正和别人在一起。');
      if (p.nav || q.nav) return finish(job, 'failed', `${q.name || q.member}或她自己正忙着（走路、坐着或拿东西），没有过去。`);
      if (!d.startInter?.(PAIRS[c.act], p, q, qt(p), true)) return finish(job, 'failed', '那里站不下两个人，没有过去。');
      job.kind = 'pair'; job.other = q;
      return;
    }
    if ('act' in c) {
      const M = c.act === '自创' && Array.isArray(c.keys) && c.keys.length
        ? { kind: 'words', keys: c.keys, len: Math.max(0.4, c.keys.at(-1).t) } : motions[c.act];
      if (!M) return finish(job, 'failed', '院子里没有这个动作。');
      if (c.act === '自创') {
        if (p.inter || p.atDesk || (p.nav && p.nav.phase !== 'sit')) return finish(job, 'failed', '当前互动还没结束，暂时做不了这个动作。');
        // Unspecified joints start at rest until their first authored key.
        const rest = { t: 0 };
        for (const frame of c.keys) for (const name of Object.keys(frame)) rest[name] = 0;
        M.keys = c.keys[0].t === 0 ? [{ ...rest, ...c.keys[0] }, ...c.keys.slice(1)] : [rest, ...c.keys];
        job.gesture = M;
      }
      if (M.layer === 'base') return finish(job, 'failed', '这是平时站着走着的样子，不是一个动作。');
      job.kind = 'act'; job.note = ''; p.sitPlan = null;
      const place = c.target ? resolve(c.target, p) : null;
      // (11-16, user) To sit where she said: a free real seat there, walked to (dyn.html startSit). None: not done, and
      // she is told why -- no chair is made for her, and she is not sent to sit somewhere else instead.
      if (M.chair && !M.lie && c.target) {
        if (!place) return finish(job, 'failed', `院子里找不到“${c.target}”，没有坐。`);
        const way = d.seatAt?.(p, place);
        if (!way) return finish(job, 'failed', `“${c.target}”那里没有空着、走得过去的座位，没有坐。`);
        p.sitPlan = { seat: way.seat };
        return ask(job);
      }
      job.note = c.target && !place ? `没找到“${c.target}”，没有转身。` : '';
      if (place && !p.inter && !p.nav) {
        p.nav = { kind: 'cmd', job, phase: 'turn', pos: p.wrap.position.clone(), yaw: p.wrap.rotation.y, yaw0: p.wrap.rotation.y,
          face: place.who || place.at, t0: qt(p) };
      } else ask(job);
      return;
    }
    finish(job, 'failed', '这个指令看不懂。');
  }
  function walk(job) {
    const p = job.p, place = job.place;
    if (job.rising !== undefined && nav.route && !nav.clear?.(p.wrap.position, job.stand) && !nav.route(p.wrap.position, job.stand, undefined, p).length) {
      // (up from a seat she stands where the chair was, off the walking cells: onto the nearest one first, if it is close)
      const cell = nav.nearest(p.wrap.position, false);
      if (cell && flat(cell.pos, p.wrap.position) * mpu <= 1) p.wrap.position.copy(cell.pos);
    }
    // A just-vacated chair's rotated bounding box may contain her feet. Step forward out of her own seat first;
    // only this short departure ignores that chair. The rest of the walk still goes around it and everyone else's.
    const exitChair = job.rising !== undefined && p.chair?.userData.own ? p.chair : null;
    let stand = job.stand;
    if (exitChair) {
      const forward = p.wrap.position.clone().addScaledVector(fwdOf(p), 2 * bodyR + (nav.radius || bodyR));
      const cell = nav.nearest(forward, false);
      if (!cell || flat(cell.pos, forward) > bodyR) return finish(job, 'failed', '椅子前面没有能站的地方，没能走开。');
      stand = cell.pos.clone();
    }
    job.rising = undefined;
    p.pendingAct = undefined;
    p.nav = { kind: 'cmd', job, phase: 'walk', pos: p.wrap.position.clone(), yaw: p.wrap.rotation.y, stand, exitChair,
      face: exitChair || place.room ? null : place.who || place.at };
  }
  function ask(job) {
    const p = job.p, L = p.rig.layers;
    job.asked = true; job.before = { act: L.act, up: L.up, nav: p.nav }; job.at = qt(p); job.want = job.c.act;
    // Use the faceBlocks/VRM override already consumed by the renderer. Keep a chosen face after a held action is
    // acknowledged; the next act without expression goes back to its motion. Cancellation only undoes our own choice.
    job.faceBefore = p.forceExpr; job.expression = job.c.expression || null;
    p.forceExpr = job.expression; p.commandFace = job;
    if (job.gesture) {
      job.kind = 'gesture';
      L.gesture = job.layer = { m: job.gesture, start: job.at };
      return;
    }
    p.pendingAct = job.want;
  }

  // The walking and turning of a command (dyn.html navStep hands p.nav of kind 'cmd' here).
  function navStep(p, t, dt) {
    const N = p.nav, job = N.job;
    if (job.kind === 'go' && job.anchor && !N.exitChair && flat(job.anchor, job.place.who.wrap.position) > bodyR) {
      const stand = standFor(job.place, p);
      if (!stand) { finish(job, 'failed', '她要站的位置被占住了，没能走到。'); return true; }
      job.anchor.copy(job.place.who.wrap.position); job.stand = N.stand = stand;
      N.path = []; N.pathRetry = 0; N.phase = 'walk';
    }
    const target = N.face && (N.face.wrap ? N.face.wrap.position : N.face);
    if (N.phase === 'walk') {
      const reached = walkStep(p, N, N.stand, dt);
      if (p.nav !== N) return true;
      const there = flat(N.pos, N.stand) < 0.12;
      if (reached || there) {
        if (N.exitChair) { p.wrap.position.copy(N.pos); p.wrap.rotation.y = N.yaw; p.nav = null; walk(job); return true; }
        if (target) { N.phase = 'turn'; N.t0 = t; N.yaw0 = N.yaw; } else { p.nav = null; arrived(job); }
      }
    } else if (N.phase === 'turn') {
      const k = smoothK((t - N.t0) / 0.8); N.yaw = angLerp(N.yaw0, facing(N.pos, target), k);
      if (k >= 1) { p.nav = null; if (job.kind === 'act') ask(job); else arrived(job); }
    }
    p.wrap.position.copy(N.pos); p.wrap.rotation.y = N.yaw;
    return true;
  }
  function arrived(job) {
    if (job.p.roam) job.p.roam.path = [];
    job.p.stay = true;   // (dyn.html pose: she stands where she chose to go instead of wandering on)
    finish(job, 'arrived');
  }
  function walkFailed(p, N, reason) {
    const job = jobs.get(p.member);
    if (job && (N.job === job || job.nav === N || job.kind === 'pair')) finish(job, 'failed', reason);
  }

  // (11-15, user) Called by the work group, she is at her desk (homenet.to_desk): whoever holds her or holds her hand
  // lets go first, then she is on the seat in her own room at once -- no walk there. Seated once per stretch (its
  // 'since'); a page opened in the middle of one seats her too. When it is over she stays seated: what next is hers.
  const desks = new Map();          // member -> { since, p, parting, seated, desk }
  // (11-16, user) Her seat is the one her desk's spec gives (the desk item's own seat, yard_room_things makeWorkstation),
  // not a chair's: the chair standing there is taken with it, so nobody else sits on it. A room without a desk (the
  // current layout, till the phase-two switch) still seats her on a chair of hers. Her desk is taken (the user sat
  // there): she stands in the middle of her room, still at work.
  function deskSeat(p) {
    const room = roomList().find(r => r.span && r.person === p);
    if (!room) return { seat: null, at: null, desk: null, also: [] };
    const inside = (v) => v.x >= room.span[0] && v.x <= room.span[1] && v.z >= house.z0 && v.z <= house.z1;
    const items = (built?.props?.items || []).filter(i => i.object && inside(i.object.getWorldPosition(new THREE.Vector3())));
    const free = (s) => s && (!s.userData.by || s.userData.by === p);
    const hip = (s) => s.localToWorld(s.userData.sit.clone());
    const desk = items.find(i => i.desk && i.seats?.length) || null;
    // (the chair under the desk's seat: its hip point within 10 cm of the desk's; someone else on it, the desk's
    // seat is taken too, and she stands)
    const under = desk ? items.filter(i => i !== desk).flatMap(i => i.seats || [])
      .filter(s => hip(s).distanceTo(hip(desk.seats[0])) * mpu < 0.1) : [];
    const seat = desk ? (free(desk.seats[0]) && under.every(free) ? desk.seats[0] : null)
      : items.flatMap(i => i.seats || []).find(free) || null;
    const also = seat && desk ? under : [];
    const middle = nav?.nearest(new THREE.Vector3((room.span[0] + room.span[1]) / 2, 0, (house.z0 + house.z1) / 2), false);
    return { seat, at: middle ? middle.pos.clone() : null, desk, also };
  }
  function deskList(list) {
    const now = new Map((Array.isArray(list) ? list : []).filter(e => e && typeof e.member === 'string').map(e => [e.member, e.since]));
    // (the work over: her screen goes dark; she stays seated, what next is hers)
    for (const [m, s] of desks) if (now.get(m) !== s.since) { desks.delete(m); s.p.atDesk = false; if (s.desk) d.deskScreen?.(s.desk, false); }
    for (const [m, since] of now) {
      if (desks.has(m)) continue;
      const p = people.find(q => q.member === m);
      if (p) { desks.set(m, { since, p }); p.atDesk = true; }
    }
  }
  function deskStep() {
    for (const s of desks.values()) {
      if (s.seated) continue;
      const p = s.p;
      if (p.inter && s.parting === undefined) { d.releasePair?.(p, qt(p)); s.parting = qt(p); }
      if (p.inter && qt(p) - s.parting <= RISE_S) continue;   // (being set down, the turning: it ends first)
      const { seat, at, desk, also } = deskSeat(p);
      if (!seat && !at) { s.seated = true; continue; }   // (no room of hers here: she stays where she is)
      d.toDesk?.(p, seat, at); s.seated = true;
      if (seat) { for (const c of also) c.userData.by = p; p.deskAlso = also; }
      // (her work begins: her desk's screen lights up, seated there or not)
      if (desk) { s.desk = desk; d.deskScreen?.(desk, true); }
    }
    // (up from the desk's seat and gone, it is free again, and the chair under it)
    for (const p of people) if (p.deskSeat && (!p.nav || p.nav.desk !== p.deskSeat)) {
      if (p.deskSeat.userData.by === p) p.deskSeat.userData.by = null;
      for (const c of p.deskAlso || []) if (c.userData.by === p) c.userData.by = null;
      if (p.chair === p.deskSeat) p.chair = null;
      p.deskSeat = null; p.deskAlso = null;
    }
  }

  // Each frame: how each asked action is going. Done once it has played through (a held or repeating one: once it is
  // under way); interrupted if something else took its place; failed if it never began.
  function tick() {
    expire();
    deskStep();
    for (const job of [...jobs.values()]) {
      if (job.parting !== undefined) {   // (letting go of the other first: once the two are apart, she goes)
        const p = job.p;
        if (p.inter) { if (qt(p) - job.parting > RISE_S) finish(job, 'failed', '还没和对方分开，没有走。'); continue; }
        job.parting = undefined;
        if (p.nav && p.nav.kind !== 'cmd' && p.nav.phase === 'sit') { job.rising = qt(p); p.pendingAct = null; continue; }
        if (p.nav) { finish(job, 'failed', '她正忙着别的事，没有走。'); continue; }
        walk(job);
        continue;
      }
      if (job.rising !== undefined) {   // (getting up from a seat first: once she stands, she goes)
        if (!job.p.nav) walk(job);
        else if (qt(job.p) - job.rising > RISE_S) finish(job, 'failed', '没能从座位上起来，没有走。');
        continue;
      }
      if (job.kind === 'pair') {   // (done once she stands beside her asking: the other's answer is hers, told apart)
        const I = job.p.inter, name = job.other.name || job.other.member;
        if (!I || I.other !== job.other) finish(job, 'failed', `没走到${name}跟前就分开了。`);
        else if (I.phase === 'asked') finish(job, 'done', `走到了${name}跟前，等她自己决定接不接。`);
        else if (['together', 'lift', 'carry', 'spin'].includes(I.phase)) finish(job, 'done', `${name}已经接了。`);
        continue;
      }
      if (job.kind === 'answer') {
        const I = job.p.inter;
        if (job.c.act === '不接') { if (!I || I.phase !== 'consider') finish(job, 'done', '摇了摇头，没接。'); }
        else if (I && I.other === job.other && !['consider', 'wait'].includes(I.phase)) finish(job, 'done', '接了，两个人在一起了。');
        else if (!I || I.other !== job.other) finish(job, 'failed', '还没在一起，对方就走开了。');
        continue;
      }
      if (job.kind === 'go' && job.p.nav?.job !== job && !job.over) { finish(job, 'interrupted', '走到半路被叫去做别的了。'); continue; }
      if (job.kind === 'gesture') {
        if (job.p.inter || job.p.atDesk || job.p.rig.layers.gesture !== job.layer) finish(job, 'interrupted', '动作被打断了。');
        else if (qt(job.p) - job.at >= job.gesture.len + 0.3) finish(job, 'done', job.note);
        continue;
      }
      if (job.kind === 'act' && !job.asked && job.p.nav?.job !== job) { finish(job, 'interrupted', '转身时被叫去做别的了。'); continue; }
      if (job.kind !== 'act') continue;
      const p = job.p, L = p.rig.layers, T = qt(p), M = motions[job.want];
      if (p.pendingAct === job.want) { if (T - job.at > 3) finish(job, 'failed', '这个动作现在做不了。'); continue; }
      if (p.pendingAct !== undefined) { finish(job, 'interrupted', '她换了一件事做。'); continue; }
      // (taken up by the body this frame: a walk to a seat or a shelf it set off is this command's too)
      if (!job.taken) { job.taken = true; job.nav = p.nav && p.nav !== job.before.nav ? p.nav : null; if (job.nav?.note) job.note = job.nav.note + job.note; }
      if (!job.layer) {
        const named = (l) => l && l !== job.before.act && l !== job.before.up && (l.name === job.want || l.name.startsWith(job.want) || l.name === p.nav?.act);
        job.layer = [L.act, L.up].find(named) || null;
        if (job.layer) job.slot = job.layer === L.act ? 'act' : 'up';
        else if (!p.nav && T - job.at > 1) finish(job, 'failed', '这个动作现在做不了。');
        continue;
      }
      const l = job.layer, ran = T - l.start, still = L[job.slot] === l;
      const lasting = M.hold || M.loop || l.m.hold || l.m.loop || /_Loop$/.test(l.m.clip || '');
      // (motion.js marks a played-through motion as ending in the same frame; a library clip's length is not known here,
      //  so its ending counts as played through)
      const len = l.m.len ?? (lasting ? 3 : Infinity), reach = lasting ? Math.min(len, 3) : len;
      if (still && (ran >= reach - 1e-6 || (l.ending && l.m.len === undefined && !lasting))) finish(job, 'done', (lasting ? '她会一直保持这样，直到做别的。' : '') + job.note);
      else if (still && l.ending) finish(job, 'interrupted', '动作做到一半停下了。');
      else if (!still) {
        if (L[job.slot] && L[job.slot].name !== l.m.then) finish(job, 'interrupted', '动作被别的动作接替了。');
        else finish(job, 'done', job.note);
      }
    }
  }

  // ---- the connection: one session per open page; poll about once a second (the backend's heartbeat as well)
  async function post(path, body) {
    const r = await window.fetch(apiUrl('/api/yard/' + path), { method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const answer = await r.json().catch(() => ({}));
    if (!r.ok) { const e = Error(answer.error || String(r.status)); e.status = r.status; throw e; }
    return answer;
  }
  let flushing = -1;   // (the generation sending now: a send hung on an old connection does not hold up the new one)
  async function flush() {
    if (flushing === gen || !page) return;
    const g = flushing = gen;
    try {
      while (outbox.length && page && g === gen) {
        const sent = outbox[0];
        try {
          if (sent.stopped) { await post('cancelled', { page, id: sent.id }); stopping.delete(sent.id); }
          else await post('result', { page, ...sent });
        }
        catch (e) { if (e.status !== 400) break; }   // (400: settled or not this page's -- nothing to retry)
        if (g !== gen) break;   // (the outbox was emptied meanwhile: what is in it now is not what was sent)
        if (outbox[0] === sent) outbox.shift();
      }
    } finally { if (flushing === g) flushing = -1; }
  }
  function lose() {   // the session is gone: unfinished work stops, the backend has already said so
    const was = page;
    gen++; page = null; outbox.length = 0; stopping.clear();
    for (const job of [...jobs.values()]) drop(job);
    if (was && !lost().includes(was)) keepLost([...lost(), was]);   // (stopped by this tab: told at the next session)
  }
  // Stop what the backend asked to stop, then say so -- after any result of it already waiting, so a walk that did
  // arrive is told as arrived. A number never taken up here is marked seen: it can never start later.
  function stopAsked(ids) {
    for (const id of ids) {
      if (typeof id !== 'string' || stopping.has(id)) continue;
      stopping.add(id); seen.add(id);
      for (const job of jobs.values()) if (job.id === id) drop(job);
      outbox.push({ id, stopped: true });
    }
    if (stopping.size) flush();
  }
  // One poll at a time. Every answer is checked against the generation it was asked under: after close(), or close()
  // and connect() again, a late answer from the old connection must not start a motion, mark a number seen or restore
  // a session (11-09, GPT's review: a nod polled before close() still began after it).
  let busy = -1;      // the generation whose round is waiting on an answer now
  async function round() {
    timer = null; if (stopped || !apiUrl('/')) return;
    const g = gen, live = () => g === gen && !stopped;
    let next = 0;
    expire();   // (also while the yard draws nothing)
    busy = g;
    try {
      const waitForOutput = !!page;
      if (!page) {
        const was = left(), told = lost().filter(p => p !== was);
        const opened = await post('session', { ...(was ? { previous: was, destroyed: true } : {}), ...(told.length ? { stopped: told } : {}) });
        if (was && left() === was) try { sessionStorage.removeItem(LEFT); } catch {}
        if (told.length || lost().includes(was)) keepLost(lost().filter(p => !told.includes(p) && p !== was));
        if (!live()) return;
        page = opened.page;
        if (!placed) { placed = true; place(opened.bodies); }
      }
      let now = null; try { now = scene(); } catch {}   // (what is where: a broken part of it never stops the poll)
      const { commands = [], cancel = [], said = [], told: lines = [], desk = [], waited } =
        await post('poll', { page, wait: waitForOutput, bodies: bodies(), ...(now ? { scene: now } : {}) });
      if (!live()) return;
      if (Array.isArray(cancel)) stopAsked(cancel);
      deskList(desk);   // (after the stops: what her body was doing has been let go of)
      // What doing something together tells the user: who answered her invitation, who came (homegather).
      if (Array.isArray(lines) && lines.length) told?.(lines.filter(l => typeof l === 'string'));
      // What she said at home, over her head (her words are already kept in her net; the page only shows them).
      if (Array.isArray(said)) for (const s of said) if (s && typeof s.member === 'string' && typeof s.text === 'string') hear?.(s.member, s.text, s.expression);
      for (const c of commands) if (c && typeof c.id === 'string' && !seen.has(c.id)) { seen.add(c.id); start(c); }
      await flush();
      if (!live()) return;
      wait = POLL_MS;
      next = waited || !waitForOutput ? 0 : POLL_MS;   // Older hosts still answer immediately.
    } catch (e) {
      if (!live()) return;
      lose(); wait = next = Math.min(BACKOFF_MAX_MS, wait * 2);
    } finally {
      if (busy === g) busy = -1;
      if (!stopped && !timer && busy === -1) timer = setTimeout(round, next);   // (an old round: only if no loop runs now)
    }
  }
  // Where each one stands goes with every poll, so the home, closed, keeps her where she stopped (homenet keep_bodies);
  // opened again, she starts there -- once per page, before anyone moves -- and what next is hers to choose.
  let placed = false;
  // A held motion she is in -- standing, sat down, lain down, reading -- kept by name and taken up again where she is,
  // already settled (dyn.html settle): not the walk to a seat or the fetching of a book that got her there. Mid-way to a
  // seat she is in nothing yet. (11-10, Codex's review: sitting, lying and reading were dropped from the snapshot.)
  const held = (name) => { const M = motions[name]; return !!M && !!(M.hold || M.loop) && !M.fetch && M.layer !== 'base'; };
  const settled = (p) => !p.nav || p.nav.phase === 'sit';
  const pose = (p) => { const l = p.rig?.layers?.act; return l && !l.ending && settled(p) && held(l.name) && motions[l.name].layer !== 'up' ? l.name : ''; };
  // (the hands' layer: only reading -- the other held ones there are two together, not hers to take up alone)
  const hands = (p) => { const l = p.rig?.layers?.up; return l && !l.ending && settled(p) && held(l.name) && motions[l.name].book ? l.name : ''; };
  // (lain down: which bed and side, by name -- yard_bed bedKey -- so she is opened on that one, not one moved to its place)
  const bedOf = (p) => pose(p) && p.nav?.lie ? bedKey(built, p.nav.lie, p.nav.seat) : '';
  const bodies = () => people.filter(p => p.member).map(p => ({ member: p.member, pos: [p.wrap.position.x, p.wrap.position.z],
    yaw: p.wrap.rotation.y, stay: !!p.stay, pose: pose(p), hands: hands(p), bed: bedOf(p) }));
  function place(list) {
    if (!Array.isArray(list) || !nav) return;
    for (const b of list) {
      const p = people.find(q => q.member && q.member === b?.member);
      if (!p || p.nav || p.inter || !Array.isArray(b.pos)) continue;
      const at = new THREE.Vector3(+b.pos[0], 0, +b.pos[1]), cell = nav.nearest(at, false);
      if (!cell) continue;
      // (just where she was, if there is floor there and the way on is close by -- sat down in front of a seat she is off
      //  the walking cells, and put on the nearest one her chair stood 2.6 away from where she sat; else the nearest cell)
      const floor = nav.surface?.(at.x, at.z);
      if (floor && flat(at, cell.pos) <= bodyR) p.wrap.position.set(at.x, floor.y, at.z); else p.wrap.position.copy(cell.pos);
      p.wrap.rotation.y = Number.isFinite(+b.yaw) ? +b.yaw : 0;
      if (p.roam) p.roam.path = [];
      p.stay = b.stay === true;
      const act = typeof b.pose === 'string' && held(b.pose) ? b.pose : '', up = typeof b.hands === 'string' && held(b.hands) ? b.hands : '';
      if (act || up) settle?.(p, act, up, at, typeof b.bed === 'string' ? b.bed : '');   // (as she was, not an action going on: nothing is reported for it)
    }
  }
  // (a hung answer from an old connection does not hold up the new one; one of this generation already waiting does)
  function connect() { stopped = false; if (!timer && busy !== gen) timer = setTimeout(round, 0); }
  // close(true): this page is unloading, so its work is gone with it -- the results it still holds go with the goodbye,
  // and the next page in this tab names it. close() alone: the connection ends, whether the work stopped is not claimed.
  function close(unloading = false) {
    stopped = true; if (timer) clearTimeout(timer); timer = null;
    const was = page, results = outbox.filter(r => !r.stopped), last = bodies();   // (where each one stands as it closes)
    lose();
    if (!was || !apiUrl('/')) return;
    if (unloading) try { sessionStorage.setItem(LEFT, was); } catch {}
    const body = unloading ? { page: was, destroyed: true, results, bodies: last } : { page: was };
    try { window.fetch(apiUrl('/api/yard/disconnect'), { method: 'POST', keepalive: true, body: JSON.stringify(body) }); } catch {}
  }
  return { navStep, walkFailed, tick, expire, connect, close, resolve, place, bodies, scene, where, deskList, deskSeat, state: () => ({ page, jobs: [...jobs.values()].map(j => ({ id: j.id, member: j.member, kind: j.kind })), seen: [...seen], outbox: outbox.length,
    desks: [...desks.entries()].map(([member, s]) => ({ member, since: s.since, seated: !!s.seated })) }) };
}
