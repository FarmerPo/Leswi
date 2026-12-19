// What each one in the yard perceives of a thing that happens: who saw it, who heard it, who felt it.
// Pure: no THREE, no page, no saving, no back end -- it is handed positions and gives back plain objects.
//
// Positions are yard units on the ground plane, [x, z] or {x, z}; distances are turned into metres with
// metersPerUnit (WORLD.metersPerUnit), never hard-coded in units.
// A person: { id, pos, fwd, look? } -- fwd the body's forward on the ground, look where the eyes point (defaults to fwd).
// Who counts as a person is the caller's: anyone with a position and a forward can be passed in.
//
// The rules (decided in the group, 2026-11-07):
//  - sight: in front of the eyes (180 degrees by default), within 15 m, nothing in between that blocks sight;
//  - hearing: within 8 m, nothing in between that blocks sound;
//  - walls block both; clear glass blocks sound only (2026-11-08, user: light and sight through, sound stopped); a tree's trunk blocks sight only (its crown is above eye height); anything under 1.2 m
//    (benches, stones) blocks neither; furniture taller than that blocks sight, never sound, where it stands now;
//  - each one gets only her own share: touched from behind without seeing who did it, her view has no name in it;
//  - a voice she knows tells her who, unseen: heard someone speak (say, addressed, or voice: true) whom she knows
//    (opt knows(listenerId, speakerId); everyone in the yard knows everyone by default), the view names the speaker
//    with byVoice: true; a stranger's voice, a footstep or a touch heard stays nameless;
//  - heard clearly (user 11-07): a voice heard within 3 m with no wall between gives clear: true -- the words
//    themselves; 3 to 8 m is heard only. Footsteps and touches have no such step;
//  - stared at: within 3 m, the eyes on her, nothing in between, for more than 5 s on the yard's own clock;
//    looking away starts it over, one long stare is one event.

const V = (p) => Array.isArray(p) ? { x: p[0], z: p[1] } : { x: p.x, z: p.z };

export const SENSE_DEFAULTS = {
  seeM: 15, hearM: 8, fovDeg: 180,
  clearM: 3,                           // (a voice heard this close, nothing blocking sound between, is heard clearly)
  lowM: 1.2,                           // (an occluder lower than this blocks neither sight nor sound)
  stareM: 3, stareS: 5, gazeDeg: 20,   // (gazeDeg: how far off the line to her the eyes may point and still be "on her")
  maxStepS: 1,                         // (a gap in the clock longer than this -- a paused or hidden page -- starts every stare over)
};

// (does the segment a-b pass through the box? slab test on the open interior, so grazing an edge is not blocking)
function hitsBox(a, b, o) {
  let t0 = 0, t1 = 1;
  const dx = b.x - a.x, dz = b.z - a.z;
  for (const [p, d, lo, hi] of [[a.x, dx, o.x0, o.x1], [a.z, dz, o.z0, o.z1]]) {
    if (Math.abs(d) < 1e-12) { if (p <= lo || p >= hi) return false; continue; }
    let u = (lo - p) / d, v = (hi - p) / d; if (u > v) [u, v] = [v, u];
    t0 = Math.max(t0, u); t1 = Math.min(t1, v); if (t0 >= t1) return false;
  }
  return true;
}
function hitsCircle(a, b, o) {
  const dx = b.x - a.x, dz = b.z - a.z, L = dx * dx + dz * dz;
  const t = L ? Math.max(0, Math.min(1, ((o.x - a.x) * dx + (o.z - a.z) * dz) / L)) : 0;
  return Math.hypot(a.x + dx * t - o.x, a.z + dz * t - o.z) < o.r;
}

// The yard's occluders from WORLD: the house's walls (split at the doorways; the gable's round window counted as
// wall), its clear glass (sight through, sound stopped), the big tree's trunk and the cherry trees'
// trunks. Heights in metres. Extra ones (furniture, hedges) can be appended by the caller in the same shape:
// { box: [x0, z0, x1, z1] | circle: [x, z, r], h, sight, sound }.
export function worldOccluders(W) {
  const m = W.metersPerUnit, H = W.house, T = H.wall, out = [], wallH = H.eave * m;
  // (gaps: [a0, a1] along the wall -- doorways; glass: [a0, a1] -- left out of the wall and given back as glass)
  const wall = (x0, z0, x1, z1, doors = [], glass = []) => {
    const alongX = x1 - x0 >= z1 - z0, a0 = alongX ? x0 : z0, a1 = alongX ? x1 : z1;
    const box = (s, e) => alongX ? [s, z0, e, z1] : [x0, s, x1, e];
    let s = a0;
    for (const [d0, d1] of [...doors, ...glass].sort((p, q) => p[0] - q[0]).concat([[a1, a1]])) {
      if (d0 > s) out.push({ name: 'wall', box: box(s, d0), h: wallH, sight: true, sound: true });
      s = Math.max(s, d1);
    }
    for (const [g0, g1] of glass) out.push({ name: 'glass', box: box(g0, g1), h: wallH, sight: false, sound: true });
  };
  if (H) {
    const span = (c) => [c - H.doorW / 2, c + H.doorW / 2];
    // (2026-11-08: the back wall has a door out to each room's balcony, as wide as the front doors, and clear glass
    //  either side of it; the fourth room a clear window to the east)
    wall(H.x0, H.z0, H.x1, H.z0 + T, (H.backDoors || []).map(span), H.backGlass || []);   // (back)
    wall(H.x0, H.z0 + T, H.x0 + T, H.west.z1);                          // (west, the pictures' wall)
    // (2026-11-09: rooms 1 and 3's windows to the covered gallery are clear glass now -- frontWins, centres in metres,
    //  1.0 m wide as yard_world draws them; their curtains, drawn, block sight as furniture)
    const front = (H.frontWins || []).map(c => [(c - 0.5) / m, (c + 0.5) / m]);
    wall(H.rooms[0][0] - T, H.z1 - T, H.x1, H.z1, (H.doors || []).map(span), front);   // (the rooms' fronts, with their doors)
    for (const r of H.rooms) wall(r[0] - T, H.z0 + T, r[0], H.z1 - T);  // (partitions)
    wall(H.x1 - T, H.z0 + T, H.x1, H.z1 - T, [], H.eastGlass || []);    // (east)
  }
  if (W.tree) out.push({ name: 'tree', circle: [W.tree.x, W.tree.z, W.tree.trunkR], h: W.tree.fork * m, sight: true, sound: false });
  for (const [xm, zm] of W.sakura || []) out.push({ name: 'tree', circle: [xm / m, zm / m, 0.24 / m], h: 2.5, sight: true, sound: false });
  return out;
}

// Movable furniture as occluders, from where each piece actually stands now. pieces: [{ id, rect, h }] -- rect the
// piece's footprint on the ground after its move and turn, [x0, z0, x1, z1] in yard units (props' p.bounds); h its
// height in metres, top above its own floor, measured by the caller from the model's bounding box. Furniture never
// blocks sound; whether it blocks sight is left to the lowM rule (a bookshelf does, a chair or a vase does not).
// Pieces without a footprint or a height (a book on the shelf, say) are skipped.
export function furnitureOccluders(pieces = []) {
  const out = [];
  for (const p of pieces) {
    const r = p && p.rect;
    if (!Array.isArray(r) || r.length !== 4 || !r.every(Number.isFinite) || !Number.isFinite(p.h)) continue;
    out.push({ name: 'furniture', id: p.id ?? null, box: r.slice(), h: p.h, sight: p.sight !== false, sound: p.sound === true });
  }
  return out;
}

const VOICE_KINDS = new Set(['say', 'addressed']);

export function createSense({ metersPerUnit, occluders = [], furniture = [], knows = () => true, ...opt } = {}) {
  if (!(metersPerUnit > 0)) throw new Error('metersPerUnit is required');
  const C = { ...SENSE_DEFAULTS, ...opt }, m = metersPerUnit;
  const prep = (list) => list.filter(o => o.h >= C.lowM).map(o => o.box
    ? { ...o, kind: 'box', x0: Math.min(o.box[0], o.box[2]), z0: Math.min(o.box[1], o.box[3]), x1: Math.max(o.box[0], o.box[2]), z1: Math.max(o.box[1], o.box[3]) }
    : { ...o, kind: 'circle', x: o.circle[0], z: o.circle[1], r: o.circle[2] });
  const fixed = prep(occluders);
  let occ = fixed;
  // Rebuild the furniture part. Call it when a move is committed, a reset or a load is done (the page's
  // 'yard-layout-changed'), not every frame; a move still being previewed is not counted.
  const setFurniture = (pieces) => { occ = fixed.concat(prep(furnitureOccluders(pieces))); return occ.length - fixed.length; };
  setFurniture(furniture);
  const blocked = (a, b, what) => occ.some(o => o[what] && (o.kind === 'box' ? hitsBox(a, b, o) : hitsCircle(a, b, o)));
  const metres = (a, b) => Math.hypot(b.x - a.x, b.z - a.z) * m;
  // (cosine of the angle between where the eyes point and the way to the point; 1 when the point is where one stands)
  const cosTo = (p, at) => { const e = V(p.pos), f = V(p.look || p.fwd), dx = at.x - e.x, dz = at.z - e.z, d = Math.hypot(dx, dz), n = Math.hypot(f.x, f.z);
    return d < 1e-9 || n < 1e-12 ? 1 : (f.x * dx + f.z * dz) / (d * n); };
  const inFront = (p, at) => cosTo(p, at) >= Math.cos(C.fovDeg * Math.PI / 360) - 1e-9;

  const canSee = (p, at) => { at = V(at); const e = V(p.pos); return metres(e, at) <= C.seeM && inFront(p, at) && !blocked(e, at, 'sight'); };
  const canHear = (p, at) => { at = V(at); const e = V(p.pos); return metres(e, at) <= C.hearM && !blocked(e, at, 'sound'); };

  // One thing happening. event: { kind, actor?, target?, at? (defaults to the actor's place), sound? (false: silent), touch? }
  // Returns { kind, truth: { actor, target, at }, views: { [id]: what she perceived } } -- views only for those who
  // perceived something; the actor has none (she knows what she did). A view has a name in it only if she saw the actor
  // or heard the voice of one she knows (then byVoice: true).
  function perceive(event, people) {
    const byId = new Map(people.map(p => [p.id, p])), actor = byId.get(event.actor);
    const at = V(event.at || (actor && actor.pos) || [0, 0]), views = {};
    const touch = event.touch ?? event.kind === 'touch';
    const voice = event.sound !== false && (event.voice ?? VOICE_KINDS.has(event.kind));
    for (const p of people) {
      if (p.id === event.actor || !p.pos || !(p.fwd || p.look)) continue;
      const saw = canSee(p, at), heard = event.sound !== false && canHear(p, at), felt = touch && p.id === event.target;
      if (!saw && !heard && !felt) continue;
      const sawActor = !!actor && canSee(p, actor.pos);
      const byVoice = !sawActor && !!actor && heard && voice && !!knows(p.id, actor.id);
      const v = { kind: event.kind, saw, heard, felt, who: sawActor || byVoice ? actor.id : null };
      if (byVoice) v.byVoice = true;
      // (heard already means no wall between; only walls block sound)
      if (heard && voice && metres(V(p.pos), at) <= C.clearM) v.clear = true;
      if (saw) v.at = [at.x, at.z];
      if (event.target != null) v.toMe = p.id === event.target;
      if (felt && actor) { v.fromBehind = !inFront(p, V(actor.pos)); v.unseen = !sawActor; }   // (unseen: "she did not see who it was"; a known voice may still name him)
      views[p.id] = v;
    }
    return { kind: event.kind, truth: { actor: event.actor ?? null, target: event.target ?? null, at: [at.x, at.z] }, views };
  }
  const touch = (actor, target, people, extra = {}) => perceive({ kind: 'touch', ...extra, actor, target, touch: true }, people);

  // Stares, on the yard's own clock (seconds; pass the yard's time, not the wall clock). Call every frame or so.
  // Returns the stares that just passed stareS, each perceived like any other event (silent).
  const stares = new Map(); let last = null;
  function watch(people, now) {
    if (last != null && (now < last || now - last > C.maxStepS)) stares.clear();
    last = now;
    const out = [], live = new Set();
    for (const a of people) for (const b of people) {
      if (a === b || !a.pos || !(a.look || a.fwd) || !b.pos) continue;
      const pa = V(a.pos), pb = V(b.pos);
      if (metres(pa, pb) > C.stareM || cosTo(a, pb) < Math.cos(C.gazeDeg * Math.PI / 180) || blocked(pa, pb, 'sight')) continue;
      const key = a.id + '\u0000' + b.id; live.add(key);
      let s = stares.get(key); if (!s) stares.set(key, s = { since: now, told: false });
      if (!s.told && now - s.since > C.stareS) {
        s.told = true;
        const e = perceive({ kind: 'stared', actor: a.id, target: b.id, sound: false }, people);
        e.since = s.since; out.push(e);
      }
    }
    for (const k of [...stares.keys()]) if (!live.has(k)) stares.delete(k);
    return out;
  }
  const reset = () => { stares.clear(); last = null; };

  return { perceive, touch, watch, reset, setFurniture, canSee: (p, at) => canSee(p, at), canHear: (p, at) => canHear(p, at), config: C };
}
