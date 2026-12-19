// Checks for yard_sense.js. It needs no page state, so it runs from any page of the yard's folder:
// await (await import('./yard_sense.test.js')).runYardSenseChecks()
// On dyn.html (where 'three' resolves) pass the real world too:
// await (await import('./yard_sense.test.js')).runYardSenseChecks((await import('./yard_world.js')).WORLD)
import { createSense, worldOccluders, furnitureOccluders } from './yard_sense.js';

export function runYardSenseChecks(WORLD = null) {
  const checks = [], check = (name, ok) => { checks.push({ name, ok }); if (!ok) throw new Error(name); };
  const m = WORLD ? WORLD.metersPerUnit : 1.6 / 46.96566, u = (v) => v / m;
  // (people placed in metres, facing +x unless told otherwise)
  const at = (id, xm, zm, fwd = [1, 0], look) => ({ id, pos: [u(xm), u(zm)], fwd, ...(look ? { look } : {}) });
  const wall = { box: [u(5), u(-5), u(5.2), u(5)], h: 2.8, sight: true, sound: true };
  const trunk = { circle: [u(3), u(10), u(0.3)], h: 2.5, sight: true, sound: false };
  const bench = { box: [u(2), u(19.5), u(2.5), u(20.5)], h: 0.45, sight: true, sound: true };
  const S = createSense({ metersPerUnit: m, occluders: [wall, trunk, bench] });

  // ---- sight and hearing: distance, the front half, walls, trunks, low things
  check('needs metersPerUnit', (() => { try { createSense({}); return false; } catch { return true; } })());
  const A = at('a', 0, 0);
  check('sees 14 m ahead', S.canSee(at('a', 0, -20), [u(14), u(-20)]));
  check('does not see 16 m ahead', !S.canSee(at('a', 0, -20), [u(16), u(-20)]));
  check('sees at the edge of the front half (side on)', S.canSee(at('a', 0, -20), [u(0), u(-15)]));
  check('does not see behind', !S.canSee(at('a', 0, -20), [u(-2), u(-20)]));
  check('hears behind within 8 m', S.canHear(at('a', 0, -20), [u(-7.5), u(-20)]));
  check('does not hear past 8 m', !S.canHear(at('a', 0, -20), [u(8.5), u(-20)]));
  check('a wall blocks sight', !S.canSee(A, [u(7), 0]));
  check('a wall blocks sound', !S.canHear(A, [u(7), 0]));
  check('round the end of the wall one sees and hears', S.canSee(at('a', 0, 6), [u(7), u(6)]) && S.canHear(at('a', 0, 6), [u(7), u(6)]));
  check('a trunk blocks sight', !S.canSee(at('a', 0, 10), [u(6), u(10)]));
  check('a trunk does not block sound', S.canHear(at('a', 0, 10), [u(6), u(10)]));
  check('under 1.2 m blocks neither', S.canSee(at('a', 0, 20), [u(4), u(20)]) && S.canHear(at('a', 0, 20), [u(4), u(20)]));
  const S2 = createSense({ metersPerUnit: m * 2 });   // (a unit twice as long: 7 "metres" of units are 14 m, 8 are 16 m)
  check('distances follow metersPerUnit', S2.canSee(at('a', 0, 0), [u(7), 0]) && !S2.canSee(at('a', 0, 0), [u(8), 0]));
  check('look overrides the body facing', S.canSee(at('a', 0, -20, [1, 0], [-1, 0]), [u(-2), u(-20)]) && !S.canSee(at('a', 0, -20, [1, 0], [-1, 0]), [u(2), u(-20)]));

  // ---- one event, a view each
  const ppl = [at('teller', 0, -20, [1, 0]), at('front', 3, -20, [-1, 0]), at('back', 3, -20, [1, 0]), at('far', 12, -20, [-1, 0]), at('walled', 7, 0, [-1, 0])];
  const e = S.perceive({ kind: 'say', actor: 'teller', sound: true }, ppl);
  check('the actor gets no view of her own act', !('teller' in e.views));
  check('facing her: saw and heard, knows who', e.views.front.saw && e.views.front.heard && e.views.front.who === 'teller');
  check('back turned: heard a voice she knows, did not see, knows who by the voice', !e.views.back.saw && e.views.back.heard && e.views.back.who === 'teller' && e.views.back.byVoice === true);
  check('seeing the speaker is not "by voice"', !('byVoice' in e.views.front));
  const K = createSense({ metersPerUnit: m, occluders: [wall, trunk, bench], knows: (me, him) => !(me === 'back' && him === 'teller') });
  check('back turned, a stranger\'s voice: heard, no name', K.perceive({ kind: 'say', actor: 'teller' }, ppl).views.back.who === null
    && !('byVoice' in K.perceive({ kind: 'say', actor: 'teller' }, ppl).views.back));
  check('back turned, a footstep (not a voice): heard, no name', S.perceive({ kind: 'act', actor: 'teller' }, ppl).views.back.who === null);
  check('voice: true names the speaker for any kind', S.perceive({ kind: 'act', actor: 'teller', voice: true }, ppl).views.back.who === 'teller');
  check('a voice too far to hear names no one', !('back' in S.perceive({ kind: 'say', actor: 'teller' }, [at('teller', 0, -20), at('back', 9, -20, [1, 0])]).views));
  check('12 m off facing her: saw, did not hear', e.views.far.saw && !e.views.far.heard && e.views.far.who === 'teller');
  check('behind a wall: nothing', !('walled' in S.perceive({ kind: 'say', actor: 'teller', at: [0, 0] }, [...ppl, at('teller2', 0, 0)]).views)
    && !('walled' in S.perceive({ kind: 'say', actor: 'w', at: [0, 0] }, [at('w', 0, 0), at('walled', 7, 0, [-1, 0])]).views));
  check('a silent event is not heard', !('back' in S.perceive({ kind: 'wave', actor: 'teller', sound: false }, ppl).views));
  // ---- heard clearly: a voice within 3 m, no wall between (user 11-07)
  const near = [at('sp', 0, 60), at('n29', 2.9, 60, [1, 0]), at('n31', 3.1, 60, [1, 0]), at('n2', 0, 62, [0, 1])];
  const sv = S.perceive({ kind: 'say', actor: 'sp' }, near).views;
  check('clear: a voice at 2.9 m is heard clearly', sv.n29.heard && sv.n29.clear === true && sv.n2.clear === true);
  check('clear: at 3.1 m only heard', sv.n31.heard && !('clear' in sv.n31));
  check('clear: addressed and voice: true count as a voice', S.perceive({ kind: 'addressed', actor: 'sp', target: 'n29' }, near).views.n29.clear === true
    && S.perceive({ kind: 'act', actor: 'sp', voice: true }, near).views.n29.clear === true);
  check('clear: a footstep within 3 m has no clear', !('clear' in S.perceive({ kind: 'act', actor: 'sp' }, near).views.n29));
  check('clear: a touch has no clear', !('clear' in S.touch('sp', 'n29', near).views.n29));
  const W3 = createSense({ metersPerUnit: m, occluders: [{ box: [u(1), u(59), u(1.2), u(61)], h: 2.8, sight: true, sound: true }] });
  check('clear: a wall within 3 m: not heard clearly', !(W3.perceive({ kind: 'say', actor: 'sp' }, near).views.n29 || {}).clear);
  const T3 = createSense({ metersPerUnit: m, occluders: [{ circle: [u(1.5), u(60), u(0.3)], h: 2.5, sight: true, sound: false }] });
  check('clear: a trunk between does not stop it', T3.perceive({ kind: 'say', actor: 'sp' }, near).views.n29.clear === true);
  check('clear: clearM follows the option', !('clear' in createSense({ metersPerUnit: m, clearM: 2 }).perceive({ kind: 'say', actor: 'sp' }, near).views.n29));

  check('truth kept apart from the views',e.truth.actor === 'teller' && Object.values(e.views).every(v => !('actor' in v)));

  // ---- touch from behind
  const pair = (hisFwd) => [at('toucher', 0, -20, [1, 0]), at('her', 0.5, -20, hisFwd)];
  const behind = S.touch('toucher', 'her', pair([1, 0])).views.her;
  check('touched from behind: felt, from behind, did not see who', behind.felt && behind.fromBehind && behind.unseen && behind.who === null);
  check('her view of it has no name anywhere', !JSON.stringify(behind).includes('toucher'));
  check('touched from behind by one she knows, silently: still no name', S.touch('toucher', 'her', pair([1, 0])).views.her.who === null);
  const faced = S.touch('toucher', 'her', pair([-1, 0])).views.her;
  check('touched while facing: knows who', faced.felt && !faced.fromBehind && !faced.unseen && faced.who === 'toucher');
  const seen = S.touch('toucher', 'her', [...pair([1, 0]), at('watcher', 4, -20, [-1, 0])]);
  check('a bystander who saw it knows who, the one touched still does not', seen.views.watcher.who === 'toucher' && !seen.views.watcher.felt && seen.views.her.who === null);

  // ---- stared at: 3 m, eyes on her, nothing between, over 5 s, the yard's clock
  const stareAt = (dm, look, extra = []) => [at('eyes', 0, 30, [1, 0], look), at('her', dm, 30, [1, 0]), ...extra];
  const run = (Sx, ppl, t0, t1, step = 0.1) => { const got = []; for (let t = t0; t <= t1 + 1e-9; t += step) got.push(...Sx.watch(ppl, t)); return got; };
  let T = createSense({ metersPerUnit: m });
  check('not before 5 s', run(T, stareAt(2), 0, 4.9).length === 0);
  const st = run(T, stareAt(2), 5.0, 5.3);
  check('just after 5 s: one stared event', st.length === 1 && st[0].kind === 'stared' && st[0].truth.actor === 'eyes' && st[0].truth.target === 'her');
  check('her back turned: she is not told who', st[0].views.her === undefined || st[0].views.her.who === null);
  check('one long stare is one event', run(T, stareAt(2), 5.4, 20).length === 0);
  T = createSense({ metersPerUnit: m });
  check('looking away starts over', run(T, stareAt(2), 0, 4) .length === 0 && run(T, stareAt(2, [0, 1]), 4.1, 4.2).length === 0 && run(T, stareAt(2), 4.3, 9.2).length === 0 && run(T, stareAt(2), 9.3, 9.5).length === 1);
  T = createSense({ metersPerUnit: m });
  check('not over 3 m', run(T, stareAt(3.2), 0, 8).length === 0);
  T = createSense({ metersPerUnit: m });
  check('eyes not on her (off by 45 degrees) is not a stare', run(T, stareAt(2, [1, 1]), 0, 8).length === 0);
  T = createSense({ metersPerUnit: m, occluders: [{ box: [u(1), u(29), u(1.2), u(31)], h: 2, sight: true, sound: true }] });
  check('a wall between is not a stare', run(T, stareAt(2), 0, 8).length === 0);
  T = createSense({ metersPerUnit: m });
  check('a jump in the clock (paused or hidden page) starts over', run(T, stareAt(2), 0, 3).length === 0 && run(T, stareAt(2), 10, 12).length === 0 && run(T, stareAt(2), 12.1, 15.3).length === 1);
  T = createSense({ metersPerUnit: m });
  const both = run(T, [at('eyes', 0, 30, [1, 0]), at('her', 2, 30, [-1, 0])], 0, 5.3);
  check('stared at while facing him: both stare, she knows who', both.length === 2 && both.every(x => Object.values(x.views).every(v => v.who !== null)));

  // ---- furniture: where it stands now, tall pieces block sight only, rebuilt on a move
  check('furniture: no footprint or no height is skipped', furnitureOccluders([{ id: 'book', h: 0.2 }, { id: 'x', rect: [0, 0, 1, 1] }, null]).length === 0);
  const shelfAt = (xm) => ({ id: 'bookshelf', rect: [u(xm), u(39), u(xm + 0.4), u(41)], h: 1.9 });
  const F = createSense({ metersPerUnit: m, furniture: [shelfAt(2), { id: 'chair', rect: [u(4), u(39.6), u(4.5), u(40.4)], h: 0.9 }] });
  const viewer = at('v', 0, 40), target = [u(6), u(40)];
  check('furniture: a tall shelf blocks sight', !F.canSee(viewer, [u(3), u(40)]));
  check('furniture: a tall shelf does not block sound', F.canHear(viewer, [u(3), u(40)]));
  check('furniture: a chair under 1.2 m blocks nothing', F.canSee(at('v', 3, 40), target) && F.canHear(at('v', 3, 40), target));
  check('furniture: setFurniture counts only the tall pieces', F.setFurniture([shelfAt(2), { id: 'chair', rect: [u(4), u(39.6), u(4.5), u(40.4)], h: 0.9 }]) === 1);
  F.setFurniture([{ ...shelfAt(2), rect: [u(2), u(42), u(2.4), u(44)] }]);
  check('furniture: after the shelf is moved away the line is clear', F.canSee(viewer, target));
  F.setFurniture([]);
  check('furniture: walls stay when furniture is rebuilt', !createSense({ metersPerUnit: m, occluders: [wall] }).canSee(A, [u(7), 0])
    && (() => { const G = createSense({ metersPerUnit: m, occluders: [wall], furniture: [shelfAt(2)] }); G.setFurniture([]); return !G.canSee(A, [u(7), 0]); })());
  T = createSense({ metersPerUnit: m, furniture: [{ id: 'shelf', rect: [u(1), u(49), u(1.3), u(51)], h: 1.9 }] });
  check('furniture: a tall piece between is not a stare', run(T, [at('eyes', 0, 50, [1, 0]), at('her', 2, 50, [1, 0])], 0, 8).length === 0);

  // ---- the yard's own walls and trees
  // (2026-11-08: the second plan -- four rooms 4.0 x 6.0 m, doors 1.4 m front and back, clear glass either side of
  //  each balcony door, a clear east window in the fourth; the tree moved east of the house)
  const rooms = [[-12.6, -8.6], [-8.4, -4.4], [-4.2, -0.2], [0.0, 4.0]], mids = rooms.map(([a, b]) => (a + b) / 2);
  const fakeW = { metersPerUnit: m, house: { x0: u(-15), x1: u(4.2), z0: u(-10.5), z1: u(-4.1), wall: u(0.2), eave: u(3.05), rooms: rooms.map(r => r.map(u)),
      doors: [u(-11.6), u(-6.4), u(-1.2), u(2.0)], doorW: u(1.4), west: { z1: u(4.6) }, backDoors: mids.map(u),
      backGlass: rooms.flatMap(([a, b], n) => [[a + 0.12, mids[n] - 0.82], [mids[n] + 0.82, b - 0.12]]).map(r => r.map(u)), eastGlass: [[u(-7.6), u(-5.8)]],
      frontWins: [-9.6, -3.0] },
    tree: { x: 194, z: -235, trunkR: 16, fork: 56 }, sakura: [[13.15, -4.0, -1]] };
  for (const [label, W] of [['plan', fakeW], ...(WORLD ? [['WORLD', WORLD]] : [])]) {
    const occ = worldOccluders(W), Y = createSense({ metersPerUnit: W.metersPerUnit, occluders: occ });
    check(label + ': walls block both, trunks block sight only', occ.some(o => o.name === 'wall' && o.sight && o.sound) && occ.filter(o => o.name === 'tree').every(o => o.sight && !o.sound && o.h >= 1.2));
    const inRoom = at('in', -11.1, -6, [0, 1]), gallery = (xm) => at('g', xm, -3.1, [0, -1]);
    check(label + ': from the gallery one sees into a room through its door', Y.canSee(gallery(-11.85), inRoom.pos));
    check(label + ': not through its front wall beside the door', !Y.canSee(gallery(-8.9), [u(-8.9), u(-6)]) && !Y.canHear(gallery(-8.9), [u(-8.9), u(-6)]));
    check(label + ': not from one room into the next', !Y.canSee(at('r', -8, -6, [-1, 0]), [u(-11), u(-6)]));
    check(label + ': through a partition neither', !Y.canHear(at('r', -8, -6, [-1, 0]), [u(-11), u(-6)]));
    // (the back wall: through the glass one sees the balcony and does not hear it; through the open balcony door both)
    const inside = (xm) => at('i', xm, -7.5, [0, -1]), balcony = (xm) => [u(xm), u(-11.3)];
    check(label + ': through the back glass one sees out to the balcony', Y.canSee(inside(-12.0), balcony(-12.0)));
    check(label + ': but does not hear through it', !Y.canHear(inside(-12.0), balcony(-12.0)));
    check(label + ': through the balcony door one sees and hears', Y.canSee(inside(-10.6), balcony(-10.6)) && Y.canHear(inside(-10.6), balcony(-10.6)));
    check(label + ': between the glass and the door is wall', !Y.canSee(inside(-11.36), balcony(-11.36)));
    check(label + ': next-door balconies see and hear each other', Y.canSee(at('b', -9.0, -11.3, [1, 0]), balcony(-8.0)) && Y.canHear(at('b', -9.0, -11.3, [1, 0]), balcony(-8.0)));
    check(label + ': the fourth room sees east through its window, unheard', Y.canSee(at('e', 3.5, -6.7, [1, 0]), [u(5.0), u(-6.7)]) && !Y.canHear(at('e', 3.5, -6.7, [1, 0]), [u(5.0), u(-6.7)]));
    // (2026-11-09: rooms 1 and 3's windows to the covered gallery are clear glass: seen through, not heard; beside them
    //  wall; room 2 and 4 have none. A drawn curtain inside -- a tall piece across the pane -- stops the eye again)
    for (const xm of W.house.frontWins) {
      const room = at('r', xm, -6, [0, 1]), out = [u(xm), u(-3.1)];
      check(label + `: from the gallery one sees through the window at ${xm} m`, Y.canSee(gallery(xm), room.pos) && Y.canSee(room, out));
      check(label + `: but does not hear through the window at ${xm} m`, !Y.canHear(gallery(xm), room.pos));
      check(label + `: just past the window at ${xm} m is wall`, !Y.canSee(gallery(xm + 0.6), [u(xm + 0.6), u(-6)]) && !Y.canSee(gallery(xm - 0.6), [u(xm - 0.6), u(-6)]));
      const drawn = createSense({ metersPerUnit: W.metersPerUnit, occluders: occ,
        furniture: [{ id: 'curtain', rect: [u(xm - 0.62), W.house.z1 - W.house.wall - u(0.12), u(xm + 0.62), W.house.z1 - W.house.wall - u(0.07)], h: 1.22 }] });
      check(label + `: a drawn curtain at ${xm} m hides the room from the gallery`, !drawn.canSee(gallery(xm), room.pos) && !drawn.canSee(room, out));
    }
    check(label + ': rooms 2 and 4 have no window to the gallery', [-6.4 + 1.0, 2.0 + 1.0].every(xm => !Y.canSee(gallery(xm), [u(xm), u(-6)])));
    check(label + ': the big trunk hides who stands right behind it', !Y.canSee(at('a', W.tree.x * m - 3, W.tree.z * m, [1, 0]), [W.tree.x + u(3), W.tree.z]));
  }
  return checks;
}

// On dyn.html, after the yard has loaded: the sense the page made, with the real furniture where it stands now.
// await (await import('./yard_sense.test.js')).runYardSensePageChecks()
export async function runYardSensePageChecks() {
  const checks = [], check = (name, ok) => { checks.push({ name, ok }); if (!ok) throw new Error(name); };
  const S = window.__yardSense;
  check('page: the sense is there', !!S && typeof S.pieces === 'function');
  const { WORLD } = await import('./yard_world.js'), m = WORLD.metersPerUnit;
  const pieces = S.pieces(), tall = pieces.filter(p => p.h >= S.config.lowM);
  const invalid = pieces.filter(p => !Array.isArray(p.rect) || p.rect.length !== 4 || !p.rect.every(Number.isFinite) ||
    p.rect[0] >= p.rect[2] || p.rect[1] >= p.rect[3] || !(p.h > 0 && p.h < 5));
  check('page: every piece has a footprint and a height: ' + JSON.stringify(invalid), pieces.length > 0 && !invalid.length);
  // A pocket leaf has no world footprint once hidden in the wall, but must occlude again when closed.
  const P = window.__world.props, pocket = P.items.find(p => p.shape?.kind === 'pocket');
  check('page: a real pocket door is present', !!pocket);
  const { applyPocketDoor } = await import('./yard_pocket_door.js'), was = pocket.pocketAmount;
  try {
    for (const amount of [0, 0.5, 1, 0]) {
      applyPocketDoor(pocket, amount); P.sync();
      const row = S.pieces().find(p => p.id === pocket.id);
      check('page: pocket footprint presence at ' + amount, amount === 1 ? !row : !!row);
      if (row) {
        check('page: pocket dimensions at ' + amount, row.rect.every(Number.isFinite) && row.rect[0] < row.rect[2] && row.h > 2);
        const [x0,z0,x1,z1] = row.rect, cx = (x0+x1)/2, d = 0.3/m;
        const alone = createSense({metersPerUnit:m,furniture:[row]});
        const eye = {pos:[cx,z0-d],fwd:[0,1]}, target = [cx,z1+d];
        check('page: visible pocket blocks sight and sound at ' + amount, !alone.canSee(eye,target) && !alone.canHear(eye,target));
      }
    }
  } finally { applyPocketDoor(pocket, was); P.sync(); }
  check('page: every non-book piece except a fully hidden pocket is represented', P.items.filter(p => !p.book &&
    !(p.shape?.kind === 'pocket' && p.pocketAmount === 1)).every(p => S.pieces().some(row => row.id === p.id)));
  check('page: some pieces are tall, some low', tall.length > 0 && tall.length < pieces.length);
  check('page: setFurniture counts the tall ones', S.setFurniture(pieces) === tall.length);
  // (each tall piece, across its middle both ways: wherever walls and trees alone leave the line clear -- a shelf against
  //  a wall has one such way -- the piece blocks the sight and leaves the sound as it was)
  const bare = createSense({ metersPerUnit: m, occluders: worldOccluders(WORLD) });
  let eye, to;
  // Fixtures also sit across wall/glass frames; test each fixture's distinct sight/sound flags in isolation.
  for (const t of tall.filter(t => window.__world.props.items.find(p => p.id === t.id)?.fixtureId)) {
    const [x0,z0,x1,z1] = t.rect, cx = (x0+x1)/2, cz = (z0+z1)/2, d = 0.3/m;
    const [from,to] = x1-x0 > z1-z0 ? [[cx,z0-d],[cx,z1+d]] : [[x0-d,cz],[x1+d,cz]];
    const eye = {pos:from,fwd:[to[0]-from[0],to[1]-from[1]]};
    const alone = createSense({metersPerUnit:m,furniture:[t]});
    check('page: ' + t.id + ' sight flag matches its shape', alone.canSee(eye,to) === (t.sight === false));
    check('page: ' + t.id + ' sound flag matches its shape', alone.canHear(eye,to) === !t.sound);
  }
  for (const t of tall.filter(t => !window.__world.props.items.find(p => p.id === t.id)?.fixtureId)) {
    const [x0, z0, x1, z1] = t.rect, cx = (x0 + x1) / 2, cz = (z0 + z1) / 2, d = 0.3 / m;
    const lines = [[[x0 - d, cz], [x1 + d, cz]], [[cx, z0 - d], [cx, z1 + d]]]
      .map(([from, to]) => [{ id: 'e', pos: from, fwd: [to[0] - from[0], to[1] - from[1]] }, to]).filter(([eye, to]) => bare.canSee(eye, to));
    check('page: ' + t.id + ' has a line across it clear of walls', lines.length > 0);
    check('page: ' + t.id + ' blocks the sight across it', lines.every(([eye, to]) => !S.canSee(eye, to)));
    check('page: ' + t.id + ' does not block the sound', lines.every(([eye, to]) => bare.canHear(eye, to) === S.canHear(eye, to)));
    [eye, to] = lines[0];
  }
  S.setFurniture([]);
  const cleared = S.canSee(eye, to);
  window.dispatchEvent(new Event('yard-layout-changed'));
  check('page: the page re-reads the furniture on yard-layout-changed', cleared && !S.canSee(eye, to));
  return checks;
}

// On dyn.html, after the yard has loaded (the layout an isolated copy -- it saves): rooms 1 and 3's clear windows to
// the covered gallery, with their real curtains. Drawn, no one in the gallery sees in; open, one does; the sound stays
// stopped either way. Leaves each curtain as it found it.
// await (await import('./yard_sense.test.js')).runYardSenseFrontWindowChecks()
export async function runYardSenseFrontWindowChecks() {
  const checks = [], check = (name, ok) => { checks.push({ name, ok }); if (!ok) throw new Error(name); };
  const S = window.__yardSense, P = window.__world.props;
  const { WORLD } = await import('./yard_world.js'), m = WORLD.metersPerUnit, H = WORLD.house, u = (v) => v / m;
  check('front windows: two of them', H.frontWins.length === 2);
  for (const xm of H.frontWins) {
    const n = H.rooms.findIndex(([a, b]) => u(xm) > a && u(xm) < b) + 1, id = `room-${n}-front-window`;
    const was = P.snapshot().fixtures.find(f => f.id === id);
    check(`front windows: room ${n} has its curtain`, !!was && was.kind === 'curtain');
    // (off the window's middle by 0.2 m, so the line meets a panel and not the seam where the two meet)
    const eye = { id: 'g', pos: [u(xm + 0.2), H.z1 + u(1.0)], fwd: [0, -1] }, inside = [u(xm + 0.2), H.z1 - H.wall - u(1.5)];
    const look = { id: 'r', pos: inside, fwd: [0, 1] };
    check(`front windows: room ${n}'s curtain draws`, await P.setFixture(id, { open: false }));
    check(`front windows: room ${n} drawn, the gallery does not see in`, !S.canSee(eye, inside) && !S.canSee(look, eye.pos));
    check(`front windows: room ${n} drawn, nothing heard through it`, !S.canHear(eye, inside));
    check(`front windows: room ${n}'s curtain opens`, await P.setFixture(id, { open: true }));
    check(`front windows: room ${n} open, the gallery sees in and is seen`, S.canSee(eye, inside) && S.canSee(look, eye.pos));
    check(`front windows: room ${n} open, still nothing heard through it`, !S.canHear(eye, inside));
    if (!was.open) check(`front windows: room ${n}'s curtain back as it was`, await P.setFixture(id, { open: false }));
  }
  return checks;
}
