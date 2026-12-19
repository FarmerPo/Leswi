// The live yard and isolated previews share body construction and soft simulation.
import * as THREE from './three/three.module.js';
import { furnitureDirection, springFurniture, measureSoftParts, prepareSoftFurniture, SOFT_GPU_BOXES, SOFT_GPU_DECLARATIONS, SOFT_GPU_PUSH } from './soft_obstacles.js';
export const HIP_H = 24.6;

// Each scene owns its scratch vectors, roster and diagnostics; no app state is read here.
export function makeSoftSim({ metersPerUnit, query = new URLSearchParams(), scene = new THREE.Group(), people = [],
  surface = () => null, physics = () => true, displayFrame = null }) {
const Q = query, D = Math.PI / 180, WORLD = { metersPerUnit }, YARD_NAV = { surface };
let stepFrame = 0;
const getDisplayFrame = () => displayFrame ? displayFrame() : stepFrame;
const stats = { totalBlocks: 0, totalBones: 0, totalJoints: 0 };
const smoothK = x => { x = Math.max(0, Math.min(1, x)); return x * x * (3 - 2 * x); };
const DROP = (n) => /_armor/i.test(n) || ['weapon', 'attack_tx', 'RightForeArm_xz', 'LeftForeArm_xz', 'right_xz2', 'left_xz2', 'wing', 'ztxx', 'beijing', 'dengji'].includes(n) || n === 'wb' || /^(left|right)_ear$/.test(n) || n === 'fashi';
const ORDER = ['east', 'west', 'up', 'down', 'south', 'north'];
// what springs, and how: stiffness (pull back to rest), drag (loss of speed), gravity, which colliders push it
const KINDS = [
  [/_Hair_(Back|Side)_/, { stiff: 1.4, drag: 0.3, grav: 0.25, cols: 'upper' }],
  [/Codex_(Hair_Bob|Bob|Cheek_Lock)/, { stiff: 3.0, drag: 0.3, grav: 0.2, cols: 'upper' }],
  // (tails: not springs -- user: the springing tail was no good; they sway on their own, below)
  // (a long overskirt / train: heavier and slower than a skirt -- it comes after her a moment late, as heavy cloth does)
  [/_Train_P\d+_\d$/, { stiff: 2.0, drag: 0.45, grav: 0.5, cols: 'lower', keepOut: true }],
  [/_(Skirt|Robe|Cape|Train)_(P\d+_\d|\d+)$/, { stiff: 4.0, drag: 0.35, grav: 0.3, cols: 'lower', keepOut: true }],
  // (bow tails: no longer springs -- they hang on the back skirt panel and move with it)
  [/^(left|right)_breast$/, { stiff: 10, drag: 0.2, grav: 0.1, cols: '' }],
  [/_Wing_.*_(Arm|Hand|Finger_\d)$/, { stiff: 6, drag: 0.3, grav: 0.05, cols: '' }],
];
// ---- (user: the skirt panels crack apart when they swing) seams: near a joint, and near the edge it shares with the next
// panel, a block's corners follow both bones, half and half right at the line -- the two sides land on the same spot, so
// nothing opens. Worked out from where each corner sits, so it works for any body; a real opening (GPT's front slit) stays open.
const SEAMRX = /_(Skirt|Robe|Cape|Train)_P\d+_\d+$|_Tail_\d+$|_Hair_(Back|Side)_|Codex_(Hair_Bob|Bob|Cheek_Lock)/;
const PANELRX = /^(.+_(?:Skirt|Robe|Cape|Train))_P(\d+)$/;
// (round 7: with slits at the legs the cloth no longer needs pushing -- YSM bodies have no collisions at all; the legs moving
// the cloth near them, and the slits, are enough. Pushing stays available with legcol=1.)
const FOLLOW = Number(Q.get('follow') ?? 0.5), FOLLOW_W = Number(Q.get('followw') || 40) * Math.PI / 180, fq = new THREE.Quaternion();
// (11-05) cloth pushed out of the legs on the graphics card -- see where the cloth corners are marked; gpupush=0 turns it off
const GPUPUSH = Q.get('gpupush') !== '0';
function clothPushShader(mat, furniture = false) {
  const N12 = [...Array(12).keys()];
  const U = { uCapA: { value: N12.map(() => new THREE.Vector3(0, -999, 0)) }, uCapB: { value: N12.map(() => new THREE.Vector3(0, -999, 0)) },
              uCapR: { value: N12.map(() => 0) },
              uBoxMin: { value: [0, 1].map(() => new THREE.Vector3(9e3, 9e3, 9e3)) }, uBoxMax: { value: [0, 1].map(() => new THREE.Vector3(9e3, 9e3, 9e3)) }, uSofa: { value: 0 }, uSofaW: { value: 0 },   // (a chair's solid parts; a sofa's, and how far she has sat)
              uOthA: { value: [...Array(20).keys()].map(() => new THREE.Vector3(0, -999, 0)) }, uOthB: { value: [...Array(20).keys()].map(() => new THREE.Vector3(0, -999, 0)) },
              uOthR: { value: [...Array(20).keys()].map(() => 0) } };   // (the nearest parts of the others' bodies)
  mat.userData.capU = U;
  Object.assign(U, { uSoftWorld: { value: new THREE.Matrix4() }, uSoftLocal: { value: new THREE.Matrix4() },
    uSoftMin: { value: Array.from({ length: SOFT_GPU_BOXES }, () => new THREE.Vector3()) },
    uSoftMax: { value: Array.from({ length: SOFT_GPU_BOXES }, () => new THREE.Vector3()) },
    uSoftDir: { value: Array.from({ length: SOFT_GPU_BOXES }, () => new THREE.Vector3(0, 1, 0)) },
    uSoftRotation: { value: Array.from({ length: SOFT_GPU_BOXES }, () => new THREE.Vector4(0,0,0,1)) },
    uSoftCenter: { value: Array.from({ length: SOFT_GPU_BOXES }, () => new THREE.Vector3()) },
    uSoftCount: { value: 0 }, uSoftFloor: { value: 0 }, uSoftPushLimit: { value: 0.005 / WORLD.metersPerUnit } });
  // (round 2: the first push moved each corner straight to the leg's surface -- the corners of one block by different
  //  amounts, inner layers past outer ones: the cloth broke to bits. Now the push is smooth and keeps the order: within
  //  twice the leg's reach, a corner moves out by R*(1-x)^2 (x = its distance / twice the reach) -- nearer moves more, but
  //  never past one that was further out, and a block's corners move nearly alike. Less what it would move standing.)
  mat.onBeforeCompile = (sh) => {
    Object.assign(sh.uniforms, U);
    sh.vertexShader = sh.vertexShader
      .replace('#include <common>', (furniture ? SOFT_GPU_DECLARATIONS + '\n' : '') + '#include <common>')
      .replace('#include <common>', '#include <common>\nattribute float clothFlag;\nattribute vec4 softRest0;\nattribute vec4 softRest1;\nattribute vec4 softRest2;\nuniform vec3 uCapA[12];\nuniform vec3 uCapB[12];\nuniform float uCapR[12];\nuniform vec3 uBoxMin[2];\nuniform vec3 uBoxMax[2];\nuniform float uSofa;\nuniform float uSofaW;\nuniform vec3 uOthA[20];\nuniform vec3 uOthB[20];\nuniform float uOthR[20];')
      .replace('#include <skinning_vertex>', `#include <skinning_vertex>
        if (clothFlag > 0.5) {
          for (int i = 0; i < 12; i++) {
            float R = uCapR[i]; if (R <= 0.0) continue;
            float rest = i < 4 ? softRest0[i] : (i < 8 ? softRest1[i - 4] : softRest2[i - 8]);
            vec3 a = uCapA[i], ab = uCapB[i] - a;
            float t = clamp(dot(transformed - a, ab) / max(dot(ab, ab), 1e-6), 0.0, 1.0);
            vec3 c = a + ab * t, d = transformed - c; float dl = length(d), x = dl / (2.0 * R);
            if (x < 1.0) { float m = R * (1.0 - x) * (1.0 - x) - rest;
              if (m > 0.0) transformed += (dl > 1e-4 ? d / dl : vec3(0.0, 0.0, -1.0)) * m; }
          }
          // (11-05, people with people: the same smooth push out of the nearest parts of the others' bodies -- their legs
          //  and trunk -- with nothing to take off, since standing apart they never touch her)
          for (int i = 0; i < 20; i++) {
            float R = uOthR[i]; if (R <= 0.0) continue;
            vec3 a = uOthA[i], ab = uOthB[i] - a;
            float t = clamp(dot(transformed - a, ab) / max(dot(ab, ab), 1e-6), 0.0, 1.0);
            vec3 c = a + ab * t, d = transformed - c; float dl = length(d), x = dl / (2.0 * R);
            if (x < 1.0) { float m = R * (1.0 - x) * (1.0 - x);
              transformed += (dl > 1e-4 ? d / dl : vec3(1.0, 0.0, 0.0)) * m; }
          }
          // (a chair's solid parts: a soft corner inside one goes out by the shortest way -- usually up onto the seat)
          // (11-05, the sofa: a box standing on the floor is never left downward -- a skirt's hem caught in it went down to
          //  the floor and stayed inside, showing out behind the sofa; and wings keep clear of a seat's back only by going
          //  up or behind it, so the back is not tried for them)
          // (round 4: a hem lowered with her below the floor was outside the sofa's box, missed it, and was only then put
          //  back on the floor -- behind the sofa. Onto the floor first, then the boxes.)
          transformed.y = max(transformed.y, 0.08);
          for (int k = 0; k < 2; k++) {
            if (k == 1 && clothFlag > 1.5) continue;
            vec3 mn = uBoxMin[k] - 0.1, mx = uBoxMax[k] + 0.1;
            if (all(greaterThan(transformed, mn)) && all(lessThan(transformed, mx)) && uSofa > 0.5) {
              // (round 3, the sofa: a long skirt sat on is under her and between her and the back -- not out behind. So
              //  what is in the seat goes straight up onto it, and what is in the back goes straight forward, out of it.)
              vec3 q = transformed; if (k == 0) q.y = mx.y; else q.z = mn.z;
              transformed = mix(transformed, q, uSofaW);
            } else if (all(greaterThan(transformed, mn)) && all(lessThan(transformed, mx))) {
              vec3 lo = transformed - mn, hi = mx - transformed; float best = hi.y; vec3 dir = vec3(0.0, 1.0, 0.0);
              if (lo.x < best) { best = lo.x; dir = vec3(-1.0, 0.0, 0.0); } if (hi.x < best) { best = hi.x; dir = vec3(1.0, 0.0, 0.0); }
              if (lo.z < best) { best = lo.z; dir = vec3(0.0, 0.0, -1.0); } if (hi.z < best) { best = hi.z; dir = vec3(0.0, 0.0, 1.0); }
              if (uBoxMin[k].y > 0.05 && lo.y < best) { best = lo.y; dir = vec3(0.0, -1.0, 0.0); }
              transformed += dir * best;
            }
          }
          // (11-17, user: wings take no furniture -- pushed by it, the back of her clothes pulled out of shape)
          ${furniture ? `if (clothFlag < 1.5) {${SOFT_GPU_PUSH}}` : ''}
        }`);
  };
  mat.customProgramCacheKey = () => furniture ? 'clothpush-furniture' : 'clothpush';
}
const LEGCOL = Q.get('legcol') === '1', CLEAR = 0.25, FLOOR = 0.15, CARRY = Number(Q.get('carry') ?? 0.8);        // (how far off the leg the cloth is kept)
const JOINT_BLEND = Number(Q.get('jb') || 0.3), EDGE_BLEND = Number(Q.get('eb') || 0.3), SEAMS = Q.get('seams') !== '0';
function blendSeams(bones, byName, pos, si, sw, slitsByGarment) {
  if (!SEAMS) return;
  const slitSet = new Set(Object.values(slitsByGarment || {}).flat().map(s => s.between.join('|')));
  const W = (b) => new THREE.Vector3().setFromMatrixPosition(b.matrixWorld);
  // chains: bones named <chain>_<n>, each the child of the one before
  const chains = new Map();
  bones.forEach((b, bi) => { const m = /^(.+)_(\d+)$/.exec(b.name); if (!m || !SEAMRX.test(b.name)) return;
    if (!chains.has(m[1])) chains.set(m[1], []); chains.get(m[1]).push({ bi, n: +m[2] }); });
  const ownerChain = new Map();                                    // bone index -> chain
  for (const [name, list] of chains) {
    list.sort((a, b) => a.n - b.n);
    const ok = list.length > 1 && list.every((x, k) => k === 0 || bones[x.bi].parent === bones[list[k - 1].bi]);
    if (!ok) { chains.delete(name); continue; }
    const J = list.map(x => W(bones[x.bi])), dirs = [], lens = [];
    for (let k = 0; k < J.length; k++) {
      if (k + 1 < J.length) { const d = J[k + 1].clone().sub(J[k]); lens.push(Math.max(d.length(), 1e-3)); dirs.push(d.normalize()); }
      else { lens.push(lens[k - 1]); dirs.push(dirs[k - 1].clone()); }
    }
    const ch = { name, idx: list.map(x => x.bi), J, dirs, lens };
    list.forEach(x => ownerChain.set(x.bi, ch));
    chains.set(name, ch);
  }
  // where a point sits along a chain: k + fraction, k the last joint it has passed
  const v = new THREE.Vector3(), tv = new THREE.Vector3();
  const chainU = (ch, p) => { let u = 0;
    for (let k = 0; k < ch.J.length; k++) { const f = tv.subVectors(p, ch.J[k]).dot(ch.dirs[k]) / ch.lens[k]; if (k === 0 || f >= 0) u = k + f; else break; }
    return Math.max(0, u); };
  const along = (ch, p, w, out) => {                              // share w between the one or two pieces at this point
    const n = ch.idx.length, u = chainU(ch, p), j = Math.round(u);
    if (j >= 1 && j <= n - 1 && Math.abs(u - j) < JOINT_BLEND) { const a = 0.5 + 0.5 * (u - j) / JOINT_BLEND; out.push([ch.idx[j], w * a], [ch.idx[j - 1], w * (1 - a)]); }
    else out.push([ch.idx[Math.min(n - 1, Math.max(0, Math.floor(u)))], w]);
  };
  // panels: chains of one skirt sat side by side round her middle; neighbours whose edges meet are stitched
  const ax = byName.UpBody ? W(byName.UpBody) : new THREE.Vector3();
  const angOf = (p) => Math.atan2(p.x - ax.x, p.z - ax.z), wrap = (a) => Math.atan2(Math.sin(a), Math.cos(a));
  const perChainVerts = new Map();
  for (let i = 0; i < si.length / 4; i++) { const ch = ownerChain.get(si[i * 4]); if (ch) { if (!perChainVerts.has(ch)) perChainVerts.set(ch, []); perChainVerts.get(ch).push(i); } }
  const fams = new Map();
  for (const ch of new Set(ownerChain.values())) { const m = PANELRX.exec(ch.name); if (!m) continue;
    const vs = perChainVerts.get(ch) || []; if (!vs.length) continue;
    let sx = 0, sz = 0, r = 0; for (const i of vs) { v.fromArray(pos, i * 3); const a = angOf(v); sx += Math.sin(a); sz += Math.cos(a); r += Math.hypot(v.x - ax.x, v.z - ax.z); }
    const c = Math.atan2(sx, sz); let lo = 0, hi = 0; for (const i of vs) { const a = wrap(angOf(v.fromArray(pos, i * 3)) - c); lo = Math.min(lo, a); hi = Math.max(hi, a); }
    ch.panel = { c, lo: c + lo, hi: c + hi, w: hi - lo, r: r / vs.length, left: null, right: null };
    if (!fams.has(m[1])) fams.set(m[1], []); fams.get(m[1]).push(ch); }
  let stitched = 0, open = 0; const detail = [];
  for (const list of fams.values()) {
    list.sort((a, b) => a.panel.c - b.panel.c);
    for (let k = 0; k < list.length; k++) {
      const A = list[k], B = list[(k + 1) % list.length]; if (A === B) continue;
      const gap = wrap(B.panel.lo - A.panel.hi), rr = (A.panel.r + B.panel.r) / 2;
      detail.push(`${A.name.split('_').slice(1).join('_')}>${B.name.split('_').pop()} c=${(A.panel.c / D).toFixed(0)}/${(B.panel.c / D).toFixed(0)} gap=${(gap * rr).toFixed(2)}`);
      if (gap * rr > 0.8 || wrap(B.panel.c - A.panel.c) <= 0) { open++; continue; }   // (an opening that's really there)
      // (a slit the model asks for -- at her legs, or an opening it has: only the top piece is joined there)
      const slit = slitSet.has(A.name + '|' + B.name) || slitSet.has(B.name + '|' + A.name);
      const seam = { at: A.panel.hi + gap / 2, hw: EDGE_BLEND * Math.min(A.panel.w, B.panel.w), slit };
      A.panel.right = { ...seam, nb: B }; B.panel.left = { ...seam, nb: A }; stitched++;
    }
  }
  for (const [ch, vs] of perChainVerts) for (const i of vs) {
    v.fromArray(pos, i * 3); const parts = [];
    let nb = null, wn = 0;
    if (ch.panel) { const a = angOf(v);
      for (const [s, sign] of [[ch.panel.right, 1], [ch.panel.left, -1]]) if (s) {
        const sd = sign * wrap(s.at - a); let w = Math.max(0, Math.min(1, 0.5 - 0.5 * sd / s.hw));
        if (s.slit) w *= Math.max(0, Math.min(1, (1 - chainU(ch, v)) / 0.3));          // (open below the top piece)
        if (w > wn) { wn = w; nb = s.nb; } } }
    along(ch, v, 1 - wn, parts); if (nb && wn > 0) along(nb, v, wn, parts);
    const m = new Map(); for (const [b, w] of parts) if (w > 1e-4) m.set(b, (m.get(b) || 0) + w);
    const top = [...m].sort((a, b) => b[1] - a[1]).slice(0, 4), tot = top.reduce((s, x) => s + x[1], 0);
    for (let k = 0; k < 4; k++) { si[i * 4 + k] = top[k] ? top[k][0] : 0; sw[i * 4 + k] = top[k] ? top[k][1] / tot : 0; }
  }
  seamInfo.push({ chains: chains.size, stitched, open, detail });
}
const seamInfo = [];
async function load(file, home) {
  // (for comparing: #raw = no seam blending; #free = the cloth isn't pushed by the legs)
  // (#old = neither: as it was before the legs moved the cloth)
  const raw = file.includes('#raw'), old = file.includes('#old'), free = old || file.includes('#free'); file = file.replace(/#.*$/, '');
  const bb = await (await fetch('./codex_sf/' + file)).json(); const RES = bb.resolution;
  const img = new Image(); await new Promise((ok, bad) => { img.onload = ok; img.onerror = bad; img.src = bb.textures[0].source; });
  const tex = new THREE.Texture(img); tex.needsUpdate = true; tex.generateMipmaps = false; tex.magFilter = tex.minFilter = THREE.NearestFilter; tex.colorSpace = THREE.SRGBColorSpace;
  const mat = new THREE.MeshStandardMaterial({ map: tex, roughness: 0.9, alphaTest: 0.5, side: THREE.DoubleSide });
  if (GPUPUSH) clothPushShader(mat);
  const byUuid = new Map(bb.elements.map(e => [e.uuid, e])), groups = new Map(bb.groups.map(g => [g.uuid, g]));
  // ---- the skeleton: one bone per group, at rest
  const bones = [], byName = {};
  const root = new THREE.Bone(); root.name = '__root'; bones.push(root);
  function mk(node, parent, po, hidden) {
    const g = groups.get(node.uuid), o = g.origin || [0, 0, 0], r = g.rotation || [0, 0, 0];
    if (DROP(g.name)) return;
    const b = new THREE.Bone(); b.name = g.name; b.position.set(o[0] - po[0], o[1] - po[1], o[2] - po[2]); b.rotation.set(r[0] * D, r[1] * D, r[2] * D, 'ZYX');
    parent.add(b); bones.push(b); byName[g.name] = byName[g.name] || b;
    const hide = hidden || /underwear/i.test(g.name);
    b.userData.origin = o; b.userData.own = hide ? [] : node.children.filter(c => typeof c === 'string').map(u => byUuid.get(u)).filter(e => e && e.visibility !== false);
    for (const c of node.children) if (typeof c !== 'string') mk(c, b, o, hide);
  }
  for (const n of bb.outliner) if (typeof n !== 'string') mk(n, root, [0, 0, 0], false);
  root.updateMatrixWorld(true);
  // ---- one geometry for the whole person, each block tied to its bone
  const pos = [], nrm = [], uv = [], idx = [], si = [], sw = [];
  bones.forEach((b, bi) => {
    const o = b.userData.origin;
    for (const e of (b.userData.own || [])) {
      const c = [0, 1, 2].map(i => (e.from[i] + e.to[i]) / 2), rr = e.rotation || [0, 0, 0];
      const mm = b.matrixWorld.clone().multiply(new THREE.Matrix4().makeTranslation(e.origin[0] - o[0], e.origin[1] - o[1], e.origin[2] - o[2]))
        .multiply(new THREE.Matrix4().makeRotationFromEuler(new THREE.Euler(rr[0] * D, rr[1] * D, rr[2] * D, 'ZYX'))).multiply(new THREE.Matrix4().makeTranslation(c[0] - e.origin[0], c[1] - e.origin[1], c[2] - e.origin[2]));
      const size = [0, 1, 2].map(i => Math.max(Math.abs(e.to[i] - e.from[i]), 0.001)); const g = new THREE.BoxGeometry(...size); g.applyMatrix4(mm);
      const P = g.attributes.position, N = g.attributes.normal, I = g.index;
      ORDER.forEach((name, f) => {
        const fc = e.faces[name]; if (!fc || fc.texture == null) return;
        const [x1, y1, x2, y2] = fc.uv, r = [x1 / RES.width, 1 - y1 / RES.height, x2 / RES.width, 1 - y2 / RES.height];
        const base = pos.length / 3, corner = [[r[0], r[1]], [r[2], r[1]], [r[0], r[3]], [r[2], r[3]]];
        for (let k = 0; k < 4; k++) { const v = f * 4 + k; pos.push(P.getX(v), P.getY(v), P.getZ(v)); nrm.push(N.getX(v), N.getY(v), N.getZ(v)); uv.push(...corner[k]); si.push(bi, 0, 0, 0); sw.push(1, 0, 0, 0); }
        for (let k = 0; k < 6; k++) idx.push(base + I.getX(f * 6 + k) - f * 4);
      });
      g.dispose(); stats.totalBlocks++;
    }
  });
  const owner = Uint16Array.from({ length: si.length / 4 }, (_, i) => si[i * 4]);   // (who each corner belonged to, for measuring)
  if (!raw) blendSeams(bones, byName, pos, si, sw, bb.leswi_slits);
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3)); geo.setAttribute('normal', new THREE.Float32BufferAttribute(nrm, 3));
  geo.setAttribute('uv', new THREE.Float32BufferAttribute(uv, 2)); geo.setAttribute('skinIndex', new THREE.Uint16BufferAttribute(si, 4));
  geo.setAttribute('skinWeight', new THREE.Float32BufferAttribute(sw, 4)); geo.setIndex(idx);
  const mesh = new THREE.SkinnedMesh(geo, mat); mesh.frustumCulled = false; mesh.userData.owner = owner; mesh.add(root); mesh.updateMatrixWorld(true);
  mesh.bind(new THREE.Skeleton(bones));
  const wrap = new THREE.Group(); wrap.add(mesh); scene.add(wrap);
  stats.totalBones += bones.length;
  // ---- the bones her body animation moves (rest kept, motion added on top)
  const animBones = {};
  for (const n of ['AllBody', 'UpBody', 'UpperBody', 'AllHead', 'Head', 'LeftArm', 'RightArm', 'LeftForeArm', 'RightForeArm', 'LeftLeg', 'RightLeg', 'LeftLowerLeg', 'RightLowerLeg']) {
    const b = byName[n]; if (b) animBones[n] = { b, q: b.quaternion.clone(), p: b.position.clone() };
  }
  // the tail: its own designed curve kept, a wave running from the root to the tip, bigger toward the tip (no collisions)
  // the tail: its own animation, as on the v2.7 page (user: "with ~300 blocks the tail was good") -- every joint sways, each a
  // little later than the one before, the root the most; the axes are worked out for each joint from the way it points, so a
  // joint that hangs down sways sideways too instead of twisting on the spot
  // (the tail is kept straight in the model; the designed curve is a pose stored with it -- bent into it first, and its sway
  // axes worked out from the bent shape)
  const PZ = (bb.leswi_poses && bb.leswi_poses['尾巴原形']) || {};
  if (Q.get('curl') === '1') for (const b of bones) {     // (user: the tail should start straight; the stored curve only on request)
 const pz = PZ[b.name]; if (pz) b.quaternion.multiply(new THREE.Quaternion().setFromEuler(new THREE.Euler(pz[0] * D, pz[1] * D, pz[2] * D, 'ZYX'))); }
  root.updateMatrixWorld(true);
  // (user: a real tail hangs like a J -- the concept art drew a pose) the tail's base pose: from the root it drops down, runs
  // nearly straight down, and its last half curls back and up into the hook; how far it drops is eased off until its lowest
  // point stays above the floor, so long tails (Codex's) don't drag
  const tchain = bones.filter(b => /_Tail_\d+$/.test(b.name));
  if (tchain.length > 2 && Q.get('curl') !== '1') {
    const n = tchain.length, rest = tchain.map(b => b.quaternion.clone());
    const dl = tchain[1].position.clone().normalize();                          // (the straight tail's direction, in its own frame)
    const axis = new THREE.Vector3().crossVectors(dl, new THREE.Vector3(0, 1, 0)).normalize();   // (+ turns lift the far end)
    // (round 2, user: "it needs a curve" -- as the old v2.7 tail: a smooth curve, every joint following it) the J is a heading
    // that turns smoothly along the tail: out and down from the root, steepest a little before the middle, then turning back
    // and up to the tip. Each joint takes the heading at its own middle, so the whole tail bends as one arc.
    const lastLen = tchain[n - 1].position.length();
    const lens = tchain.map((b, i) => i + 1 < n ? tchain[i + 1].position.length() : lastLen), L = lens.reduce((a, b) => a + b, 0);
    const restPitch = Math.asin(Math.max(-1, Math.min(1, -dl.y))) / D;      // (how far below level the straight tail runs)
    // (11-05, user, on DeepSeek's whale tail: "it curls up too much" -- a heavy end doesn't hook up: the heavier the tip is
    //  than the tail before it, the less its hook rises: a light tip curls to 60° above level, one 2.5× as heavy only to
    //  about 10°. Read off the blocks, as for the follow.)
    const isTc = (b) => tchain.includes(b), vol = (e) => Math.abs((e.to[0] - e.from[0]) * (e.to[1] - e.from[1]) * (e.to[2] - e.from[2]));
    const massOf = (b) => { let m = (b.userData.own || []).reduce((a, e) => a + vol(e), 0); for (const c of b.children) if (c.isBone && !isTc(c)) m += massOf(c); return m; };
    const tms = tchain.map(massOf), tlead = tms.slice(0, -1).reduce((a, b) => a + b, 0) / (n - 1);
    const tipH = tlead > 0 ? Math.max(1, (tms[n - 1] + tms[n - 2]) / 2 / tlead) : 1;
    const hook = -60 + 50 * Math.min(1, (tipH - 1) / 1.2);
    const KEYS = [[0, 48], [0.38, 80], [0.68, 30], [1.0, hook]];           // (along the tail -> degrees below level; negative = above)
    const heading = (u, s) => { let i = 0; while (i < KEYS.length - 2 && u > KEYS[i + 1][0]) i++;
      const [u0, a0] = KEYS[i], [u1, a1] = KEYS[i + 1], f = Math.max(0, Math.min(1, (u - u0) / (u1 - u0))), sm = f * f * (3 - 2 * f);
      const v = a0 + (a1 - a0) * sm; return v > 25 ? 25 + (v - 25) * s : v; };          // (s eases off the drop for long tails)
    const tipY = () => { root.updateMatrixWorld(true); let lo = 1e9; const v = new THREE.Vector3();
      for (const b of tchain) lo = Math.min(lo, v.setFromMatrixPosition(b.matrixWorld).y);
      const e = tchain[n - 1].matrixWorld, dir = dl.clone().transformDirection(e); v.setFromMatrixPosition(e).addScaledVector(dir, lastLen); return Math.min(lo, v.y); };
    for (let s = 1; s >= -0.001; s -= 0.1) {
      let acc = 0, prev = restPitch;
      tchain.forEach((b, i) => { const ph = heading((acc + lens[i] / 2) / L, s); acc += lens[i];
        b.quaternion.copy(rest[i]).multiply(new THREE.Quaternion().setFromAxisAngle(axis, (prev - ph) * D)); prev = ph; });
      if (tipY() > 1.5) break;
    }
  }
  root.updateMatrixWorld(true);
  const tail = bones.filter(b => /_Tail_\d+$/.test(b.name)).map((b, i, arr) => {
    const nb = b.children.find(c => /_Tail_\d+$/.test(c.name)) || null;
    const wq = b.getWorldQuaternion(new THREE.Quaternion()), iwq = wq.clone().invert();
    let d = nb ? nb.position.clone() : (i > 0 ? b.position.clone() : new THREE.Vector3(0, -1, 1)); d.normalize();       // (in the joint's own frame)
    const X = new THREE.Vector3(1, 0, 0).applyQuaternion(iwq), Y = new THREE.Vector3(0, 1, 0).applyQuaternion(iwq);
    const side = new THREE.Vector3().crossVectors(d, X); if (side.lengthSq() < 1e-4) side.set(0, 1, 0); side.normalize();
    const lift = new THREE.Vector3().crossVectors(d, Y); if (lift.lengthSq() < 1e-4) lift.set(1, 0, 0); lift.normalize();
    // (turning about d x up moves the joint's far end upward, whichever way it points)
    return { b, q: b.quaternion.clone(), side, lift, d: d.clone() };
  });
  // (user: "DeepSeek's is a whale's tail, so its tip should be heavier" -- not set per member: read off the tail itself.
  //  Each joint weighs as much as its blocks -- its own, and those of anything hung on it that isn't the next joint (a
  //  whale's flukes). A joint carries itself and everything after it; compared with what an even tail would carry there,
  //  that says how heavy its end is. A tail that thins toward the tip stays light and quick; one with a big fluke at the end
  //  swings later and further.)
  {
    const isT = (b) => tail.some(t => t.b === b), vol = (e) => Math.abs((e.to[0] - e.from[0]) * (e.to[1] - e.from[1]) * (e.to[2] - e.from[2]));
    const massOf = (b) => { let m = (b.userData.own || []).reduce((a, e) => a + vol(e), 0);
      for (const c of b.children) if (c.isBone && !isT(c)) m += massOf(c); return m; };
    const ms = tail.map(t => massOf(t.b)), mean = ms.reduce((a, b) => a + b, 0) / Math.max(1, ms.length);
    // ("heavy at the end" = a joint heavier than the tail leading up to it -- a tail thick at the root and thinning out is
    //  light; a fluke is heavy. It is felt a few joints up too, fading by 0.6 per joint.)
    const lead = ms.map((_, j) => j ? ms.slice(0, j).reduce((a, b) => a + b, 0) / j : ms[0]);
    tail.forEach((t, i) => { let h = 1; for (let j = Math.max(1, i); j < ms.length; j++) if (lead[j] > 0) h = Math.max(h, 1 + (ms[j] / lead[j] - 1) * Math.pow(0.6, j - i));
      t.heavy = Math.min(4, h); });
  }
  const wings = bones.filter(b => /_Wing_-?\d+_Root$/.test(b.name)).map(b => ({ b, q: b.quaternion.clone(), s: /_-1_/.test(b.name) ? -1 : 1 }));
  // ---- springs
  const joints = [];
  wrap.updateMatrixWorld(true);
  for (const b of bones) {
    const kind = KINDS.find(([rx]) => rx.test(b.name)); if (!kind) continue;
    const k = kind[1];
    // where the bone's tip is: its springing child if it has one, else the far end of its own blocks
    const child = b.children.find(c => c.isBone && KINDS.some(([rx]) => rx.test(c.name)));
    let tail;
    if (child) tail = child.position.clone();
    else {
      const own = b.userData.own; if (!own || !own.length) continue;
      const o = b.userData.origin, acc = new THREE.Vector3(); let far = 0;
      for (const e of own) { const c = new THREE.Vector3((e.from[0] + e.to[0]) / 2 - o[0], (e.from[1] + e.to[1]) / 2 - o[1], (e.from[2] + e.to[2]) / 2 - o[2]); acc.add(c); far = Math.max(far, c.length()); }
      tail = acc.divideScalar(own.length); if (tail.length() < 0.3) continue;
      tail.setLength(Math.min(far, tail.length() * 1.8));
    }
    const len = tail.length(); if (len < 0.2) continue;
    const j = { b, ...k, minR: 0, len, axis: tail.clone().normalize(), q0: b.quaternion.clone(), cur: new THREE.Vector3(), prev: new THREE.Vector3(), colsAll: k.cols };
    j.fromP = j.axis.clone().applyQuaternion(j.q0);
    joints.push(j);
  }
  stats.totalJoints += joints.length;
  // ---- (user: the cloth gets the collision -- a leg lifts the cloth it runs into) legs as capsules, each as thick as her own
  // leg's blocks measure; cloth checked at several points of every piece, not just its end
  const legCaps = [], bi = new Map(bones.map((b, i) => [b, i])), Wv = new THREE.Vector3();
  const vertsOf = (set) => { const out = []; for (let i = 0; i < owner.length; i++) if (set.has(owner[i])) out.push(new THREE.Vector3().fromArray(pos, i * 3)); return out; };
  const segDist = (p, a, c) => { const ab = tv.subVectors(c, a), t = Math.max(0, Math.min(1, Wv.subVectors(p, a).dot(ab) / Math.max(1e-6, ab.lengthSq()))); return p.distanceTo(Wv.copy(a).addScaledVector(ab, t)); };
  const tv = new THREE.Vector3();
  const pct = (arr, f) => { arr.sort((a, b) => a - b); return arr[Math.floor(f * (arr.length - 1))] || 0; };
  // a leg's thickness: half its width and half its depth across the leg (most of its blocks, not the odd buckle), averaged
  const thick = (vs, a, c) => { const d = new THREE.Vector3().subVectors(c, a).normalize(), u = new THREE.Vector3(1, 0, 0).addScaledVector(d, -d.x).normalize(), w = new THREE.Vector3().crossVectors(d, u);
    const xs = vs.map(v => v.dot(u)), zs = vs.map(v => v.dot(w)); return ((pct(xs, 0.9) - pct(xs, 0.1)) + (pct(zs, 0.9) - pct(zs, 0.1))) / 4; };
  if (!free) for (const s of ['Left', 'Right']) {          // (measured always: the graphics card uses them -- see gpuPush)
    const up = byName[s + 'Leg'], lo = byName[s + 'LowerLeg']; if (!up || !lo) continue;
    const hip = new THREE.Vector3().setFromMatrixPosition(up.matrixWorld), knee = new THREE.Vector3().setFromMatrixPosition(lo.matrixWorld);
    const upV = vertsOf(new Set([bi.get(up)])), loSet = new Set(); lo.traverse(o => { if (bi.has(o)) loSet.add(bi.get(o)); }); const loV = vertsOf(loSet);
    if (!upV.length || !loV.length) continue;
    const minY = Math.min(...loV.map(v => v.y)), shin = loV.filter(v => v.y > minY + 2.5 && v.y < knee.y);
    const rLo = thick(shin.length ? shin : loV, knee, new THREE.Vector3(knee.x, minY, knee.z));
    const foot = new THREE.Vector3(loV.reduce((a, v) => a + v.x, 0) / loV.length, minY + rLo, loV.reduce((a, v) => a + v.z, 0) / loV.length);
    const rUp = thick(upV, hip, knee);
    legCaps.push({ up, lo, footL: foot.clone().applyMatrix4(lo.matrixWorld.clone().invert()), rUp, rLo });
  }
  // ---- (11-05, user: "push the skirt on the graphics card") every corner of her cloth (skirt, robe, cape, train -- and
  //  whatever hangs on them) is marked, with how close it may come to each leg: as close as it is when she stands as made
  //  (never pushed at rest), at most the leg's thickness and a little. Each frame the graphics card moves any cloth corner
  //  that a leg has come too close to straight out from that leg. Only how she looks changes; the cloth's swing (springs)
  //  is untouched, so nothing is flung -- the old way pushed the springs and threw the robe open.
  // ---- (11-05, user: "do it for the hair too; the tail may collide as well -- but it is not itself something others
  //  collide with, or chairs and the like get hard to use") her body as a few capsules, each as thick as her own blocks
  //  there: thighs, shins (above), upper arms, forearms, and her body from waist to neck. These are what her soft parts
  //  keep out of. The tail is never one of them.
  const bodyCaps = [];
  for (const c of legCaps) { bodyCaps.push({ pa: c.up, la: new THREE.Vector3(), pb: c.lo, lb: new THREE.Vector3(), r: c.rUp, kind: 'leg' },
                                          { pa: c.lo, la: new THREE.Vector3(), pb: c.lo, lb: c.footL.clone(), r: c.rLo, kind: 'leg' }); }
  if (!free) {
    const sub = (b, stop) => { const s = new Set(); b.traverse(o => { if (stop && (o === stop || stop.children.includes(o))) return; if (bi.has(o)) s.add(bi.get(o)); }); if (stop) stop.traverse(o => s.delete(bi.get(o))); return s; };
    const wp = (b) => new THREE.Vector3().setFromMatrixPosition(b.matrixWorld);
    for (const s of ['Left', 'Right']) {
      const A = byName[s + 'Arm'], F = byName[s + 'ForeArm'], Hd = byName[s + 'Hand']; if (!A || !F) continue;
      const aV = vertsOf(new Set([bi.get(A)])), fV = vertsOf(sub(F, Hd));
      if (aV.length) bodyCaps.push({ pa: A, la: new THREE.Vector3(), pb: F, lb: new THREE.Vector3(), r: thick(aV, wp(A), wp(F)), kind: 'arm' });
      if (fV.length && Hd) bodyCaps.push({ pa: F, la: new THREE.Vector3(), pb: Hd, lb: new THREE.Vector3(), r: thick(fV, wp(F), wp(Hd)), kind: 'arm' });
    }
    const UB = byName.UpBody, NK = byName.AllHead || byName.Head, CH = byName.UpperBody;
    if (UB && NK && CH) { const cV = vertsOf(new Set([bi.get(CH)])); if (cV.length) bodyCaps.push({ pa: UB, la: new THREE.Vector3(), pb: NK, lb: new THREE.Vector3(), r: thick(cV, wp(UB), wp(NK)), kind: 'body' }); }
  }
  const capEnds = (c, A, B) => { A.copy(c.la).applyMatrix4(c.pa.matrixWorld); B.copy(c.lb).applyMatrix4(c.pb.matrixWorld); };
  // ---- the graphics card's push, now for everything soft: cloth, hair and tail, out of every capsule above.
  //  (each corner remembers how much it would be pushed as she stands as made, so standing nothing moves)
  if (bodyCaps.length && GPUPUSH) {
    const isSoft = new Map(); const SOFTRX = /_(Skirt|Robe|Cape|Train)_|hair|Hair|_Bob|Cheek_Lock|_Tail_\d+$|_Wing_/;   // (wings too -- user: they went into her back walking)
    for (const b of bones) isSoft.set(b, SOFTRX.test(b.name) || (b.parent && isSoft.get(b.parent)) || false);
    const caps0 = bodyCaps.map(c => { const A = new THREE.Vector3(), B = new THREE.Vector3(); capEnds(c, A, B); return [A, B, c.r]; });
    const NC = Math.min(12, caps0.length), n = owner.length, flag = new Float32Array(n), rest = new Float32Array(n * 12), v = new THREE.Vector3();
    for (let i = 0; i < n; i++) {
      // (11-05, the sofa: wings are marked 2 -- on a sofa they rest over its back, not pushed in front of it into her)
      if (!isSoft.get(bones[owner[i]])) continue; flag[i] = /_Wing_/.test(bones[owner[i]].name) || (() => { for (let b = bones[owner[i]]; b; b = b.parent) if (/_Wing_/.test(b.name)) return true; return false; })() ? 2 : 1; v.fromArray(pos, i * 3);
      for (let k = 0; k < NC; k++) { const c = caps0[k], R = c[2] + CLEAR, x = segDist(v, c[0], c[1]) / (2 * R);
        rest[i * 12 + k] = x < 1 ? R * (1 - x) * (1 - x) : 0; }
    }
    geo.setAttribute('clothFlag', new THREE.Float32BufferAttribute(flag, 1));
    for (let q = 0; q < 3; q++) { const a = new Float32Array(n * 4); for (let i = 0; i < n; i++) for (let k = 0; k < 4; k++) a[i * 4 + k] = rest[i * 12 + q * 4 + k];
      geo.setAttribute('softRest' + q, new THREE.Float32BufferAttribute(a, 4)); }
  }
  if (LEGCOL && legCaps.length) for (const j of joints) if (j.keepOut) {
    // a few points on the cloth this bone carries: across the piece (both edges and the middle) at three heights
    const set = new Set([bi.get(j.b)]), inv0 = j.b.matrixWorld.clone().invert();
    const L = vertsOf(set).map(v => v.applyMatrix4(inv0)); if (!L.length) continue;
    const ax = j.axis, perp = (v) => v.clone().addScaledVector(ax, -v.dot(ax));
    const mean = L.reduce((a, v) => a.add(perp(v)), new THREE.Vector3()).divideScalar(L.length);
    let far = null, fd = -1; for (const v of L) { const d = perp(v).distanceTo(mean); if (d > fd) { fd = d; far = v; } }
    const tan = perp(far).sub(mean).normalize();
    const samples = [];
    for (const [lo, hi] of [[0.25, 0.6], [0.6, 0.9], [0.9, 9]]) {
      const bin = L.filter(v => { const f = v.dot(ax) / j.len; return f >= lo && f < hi; }); if (!bin.length) continue;
      const tc = (v) => perp(v).sub(mean).dot(tan);
      let a = bin[0], c = bin[0], m = bin[0]; for (const v of bin) { if (tc(v) < tc(a)) a = v; if (tc(v) > tc(c)) c = v; if (Math.abs(tc(v)) < Math.abs(tc(m))) m = v; }
      samples.push(a, c, m);
    }
    j.samples = samples.map(v => v.clone()); j.hold = 0;
    // (as she was made, the cloth may already sit against her leg there: that much is allowed, only going deeper is pushed)
    const restCaps = [];
    for (const c of legCaps) { const h = new THREE.Vector3().setFromMatrixPosition(c.up.matrixWorld), k = new THREE.Vector3().setFromMatrixPosition(c.lo.matrixWorld), f = c.footL.clone().applyMatrix4(c.lo.matrixWorld);
      restCaps.push([h, k, c.rUp], [k, f, c.rLo]); }
    j.allow = j.samples.map(s => { const w = s.clone().applyMatrix4(j.b.matrixWorld); return restCaps.map(([a, c, r]) => Math.min(r + CLEAR, 0.95 * segDist(w, a, c))); });
  }
  // ---- (as the YSM bodies do: the cloth in front of a leg goes with that leg -- Black Swan's thigh piece hangs on the thigh)
  // each cloth panel near where a leg meets it, in front or behind, turns with that leg when the leg swings its way; the
  // panel's lower pieces then hang less on their own. Nothing to set per body: from where her legs and the panels are.
  const legs = [], ubW = byName.UpBody, ubq0 = new THREE.Quaternion(), axW = new THREE.Vector3();
  if (ubW) { ubW.getWorldQuaternion(ubq0); axW.setFromMatrixPosition(ubW.matrixWorld); }
  if (FOLLOW > 0 && !old) for (const s of ['Left', 'Right']) {
    const up = byName[s + 'Leg'], lo = byName[s + 'LowerLeg']; if (!up || !lo || !ubW) continue;
    const h = new THREE.Vector3().setFromMatrixPosition(up.matrixWorld), k = new THREE.Vector3().setFromMatrixPosition(lo.matrixWorld);
    legs.push({ up, lo, d0: k.sub(h).normalize().applyQuaternion(ubq0.clone().invert()), x: h.x - axW.x });
  }
  if (legs.length) {
    const isJ = new Set(joints.map(j => j.b));
    for (const j of joints) if (j.keepOut && !isJ.has(j.b.parent)) {
      const hd = new THREE.Vector3().setFromMatrixPosition(j.b.matrixWorld), wq = j.b.getWorldQuaternion(new THREE.Quaternion());
      const tl = hd.clone().addScaledVector(j.axis.clone().applyQuaternion(wq), j.len);
      const a = Math.atan2(tl.x - axW.x, tl.z - axW.z);
      // (where a leg meets the panel is worked out at its hem, not at the narrow waist)
      let last = j; for (;;) { const c = joints.find(o => o.b.parent === last.b); if (!c) break; last = c; }
      const lh = new THREE.Vector3().setFromMatrixPosition(last.b.matrixWorld).addScaledVector(last.axis.clone().applyQuaternion(last.b.getWorldQuaternion(new THREE.Quaternion())), last.len);
      const r = Math.max(Math.hypot(tl.x - axW.x, tl.z - axW.z), Math.hypot(lh.x - axW.x, lh.z - axW.z));
      const rOut = new THREE.Vector3(tl.x - axW.x, 0, tl.z - axW.z).normalize().applyQuaternion(ubq0.clone().invert());
      j.follow = [];
      legs.forEach((L, li) => {
        const x = Math.max(-0.9 * r, Math.min(0.9 * r, L.x)), zz = Math.sqrt(r * r - x * x);
        let w = 0; for (const la of [Math.atan2(x, -zz), Math.atan2(x, zz)]) w = Math.max(w, 1 - Math.abs(Math.atan2(Math.sin(a - la), Math.cos(a - la))) / FOLLOW_W);
        if (w > 0) j.follow.push({ li, w, rOut });
      });
      if (!j.follow.length) delete j.follow;
    }
    // the lower pieces of a panel that goes with a leg hang less on their own
    for (const j of joints) if (j.keepOut) { let t = j.b; while (isJ.has(t.parent)) t = t.parent;
      const top = joints.find(o => o.b === t); j.followW = top && top.follow ? Math.max(...top.follow.map(f => f.w)) : 0; }
  }
  const colliderBones = { lower: ['LeftLeg', 'RightLeg', 'LeftLowerLeg', 'RightLowerLeg', 'UpBody'], upper: ['Head', 'UpperBody', 'UpBody'] };
  // ---- (11-05, user: sitting, the skirt was "broken to bits" by the per-corner push -- "the skirt is joined together: a
  //  leg lifts it, and lifts what is round it with it") every cloth panel (each garment's top piece, with all it carries)
  //  is lifted whole: a few points along it are checked against her legs, and the panel is turned outward about its waist
  //  just far enough to clear them; panels next to it (any layer) go up with it, less the further round they are.
  //  How close each point may come to a leg is as close as it is when she stands -- standing, nothing moves.
  const lift = [];
  if (legCaps.length) {
    const isJ = new Set(joints.map(j => j.b)), ax0 = byName.UpBody ? new THREE.Vector3().setFromMatrixPosition(byName.UpBody.matrixWorld) : new THREE.Vector3();
    const caps0 = []; for (const c of legCaps) { const h = new THREE.Vector3().setFromMatrixPosition(c.up.matrixWorld), k = new THREE.Vector3().setFromMatrixPosition(c.lo.matrixWorld), f = c.footL.clone().applyMatrix4(c.lo.matrixWorld);
      caps0.push([h, k, c.rUp], [k, f, c.rLo]); }
    for (const j of joints) if (j.keepOut && !isJ.has(j.b.parent)) {
      const pts = []; let s = j;
      while (s) { for (const f of [0.5, 1.0]) pts.push({ b: s.b, p: s.axis.clone().multiplyScalar(s.len * f) });
        const sb = s.b; s = joints.find(o => o.b.parent === sb); }
      for (const q of pts) { const w = q.p.clone().applyMatrix4(q.b.matrixWorld); q.allow = caps0.map(([a, c, r]) => Math.min(r + CLEAR, 0.95 * segDist(w, a, c))); }
      const tip = pts[pts.length - 1].p.clone().applyMatrix4(pts[pts.length - 1].b.matrixWorld);
      const below = []; { let s2 = joints.find(o => o.b.parent === j.b); while (s2) { below.push(s2.b); const sb = s2.b; s2 = joints.find(o => o.b.parent === sb); } }
      lift.push({ j, pts, below, ang: Math.atan2(tip.x - ax0.x, tip.z - ax0.z), q0: j.b.quaternion.clone(), cur: 0, need: 0 });
    }
  }
  // ---- (11-05) hair: each strand (a chain of springing bones off her head) is lifted whole out of her arms, body and legs,
  //  the strands round about with it -- as the skirt panels are. And the tail keeps out of her body and legs too.
  //  Each checked point may come as close as it is when she stands as made, so standing nothing moves.
  const hairLift = [];
  if (bodyCaps.length) {
    const isJ = new Set(joints.map(j => j.b)), HAIRRX = /hair|Hair|_Bob|Cheek_Lock|_Wing_/;   // (and each wing, lifted whole out of her body like a strand)
    const capsR = bodyCaps.map(c => { const A = new THREE.Vector3(), B = new THREE.Vector3(); capEnds(c, A, B); return [A, B, c.r]; });
    const hc = byName.Head ? new THREE.Vector3().setFromMatrixPosition(byName.Head.matrixWorld) : new THREE.Vector3();
    for (const j of joints) if (!j.keepOut && HAIRRX.test(j.b.name) && !isJ.has(j.b.parent)) {
      const pts = []; let s = j;
      while (s) { for (const f of [0.5, 1.0]) pts.push({ b: s.b, p: s.axis.clone().multiplyScalar(s.len * f) }); const sb = s.b; s = joints.find(o => o.b.parent === sb); }
      for (const q of pts) { const w = q.p.clone().applyMatrix4(q.b.matrixWorld); q.allow = capsR.map(([a, c, r]) => Math.min(r + CLEAR, 0.95 * segDist(w, a, c))); }
      const piv = new THREE.Vector3().setFromMatrixPosition(j.b.matrixWorld);
      hairLift.push({ j, pts, ang: Math.atan2(piv.x - hc.x, piv.z - hc.z), cur: 0, need: 0 });
    }
    for (let i = 0; i < tail.length; i++) {                           // (the tail: each joint's far end)
      const tb = tail[i], len = i + 1 < tail.length ? tail[i + 1].b.position.length() : tb.b.position.length() * 0.8;
      const w = tb.d.clone().multiplyScalar(len).applyMatrix4(tb.b.matrixWorld);
      tb.len = len; tb.allow = capsR.map(([a, c, r], k) => bodyCaps[k].kind === 'arm' ? 0 : Math.min(r + CLEAR, 0.95 * segDist(w, a, c)));
    }
  }
  // ---- (11-05, user: Codex's short puffed skirt showed black through it when she walked -- not the model: each panel was
  //  three short pieces (~2.5 high) swinging apart, opening the folds onto the dark trim beneath. A garment this short
  //  keeps its shape: only its top piece swings, the pieces below go with it whole. Any panel shorter than 8.5 overall.)
  //  ("shorter than 8.5" became: shorter overall than 45% of her hip height -- Codex's puffed skirt is ~10, DeepSeek's ~14)
  { const isJ = new Set(joints.map(j => j.b)), hipH = byName.LeftLeg ? new THREE.Vector3().setFromMatrixPosition(byName.LeftLeg.matrixWorld).y : HIP_H;
    for (const j of joints) if (j.keepOut && !isJ.has(j.b.parent)) {
      const chain = []; let s = j; while (s) { chain.push(s); const sb = s.b; s = joints.find(o => o.b.parent === sb); }
      if (chain.length > 1 && chain.reduce((a, c) => a + c.len, 0) < 0.45 * hipH) for (const c of chain.slice(1)) c.rigid = true;
    } }
  // ---- (11-05, user: "the wings go into her body when they move") a wing flapped as far in as out, and in meant into her
  //  back. Now it flaps from where it was made outward only. Which way is out is measured for each wing: turned a little
  //  each way, the way its blocks end up further from her body is out.
  { const torso = bodyCaps.find(c => c.kind === 'body');
    for (const wg of wings) {
      wg.out = wg.s;
      const set = new Set(); wg.b.traverse(o => { if (bi.has(o)) set.add(bi.get(o)); }); const V = vertsOf(set); if (!V.length || !torso) continue;
      const cen = V.reduce((a, v) => a.add(v), new THREE.Vector3()).divideScalar(V.length);
      const piv = new THREE.Vector3().setFromMatrixPosition(wg.b.matrixWorld), ax = new THREE.Vector3(0, 1, 0).applyQuaternion(wg.b.getWorldQuaternion(new THREE.Quaternion()));
      // (round 3: "out" measured as "further from her middle" picked the way that swept the wing round toward her front --
      //  that is what went into her. Out is now simply back: the way that moves the wing behind her)
      const back = new THREE.Vector3(0, 0, (byName.LeftLeg && new THREE.Vector3().setFromMatrixPosition(byName.LeftLeg.matrixWorld).x < 0) ? 1 : -1);
      const bAt = (ang) => cen.clone().sub(piv).applyAxisAngle(ax, ang).add(piv).dot(back);
      wg.out = bAt(0.3) >= bAt(-0.3) ? 1 : -1;
    } }
  const person = { wrap, mesh, home, animBones, wings, tail, joints, byName, colliderBones, cols: { lower: [], upper: [] }, lift, hairLift, legCapsAll: legCaps, legCaps: LEGCOL ? legCaps : [], gpuCaps: geo.getAttribute('clothFlag') ? bodyCaps : [], bodyCaps, caps: [], legs, legNow: [], t0: Math.random() * 10 };
  if (person.gpuCaps.length) {
    person.bodyMaterial = mat; person.furnitureMaterial = mat.clone();
    clothPushShader(person.furnitureMaterial, true);
  }
  prepareSoftFurniture(person);
  people.push(person);
  return person;
}
function chairBoxes(p) {                  // (the chair's solid parts, as boxes in her own frame -- straight boxes when she sits in it)
  // (round 2 of the sofa, user: "the moment she sits, her clothes are stretched badly" -- the seat was hers from the moment
  //  she set off, so walking and turning, crooked to her, its boxes were huge slanted bounds in her frame and pulled her
  //  skirt along the sofa. A seat's solid parts count only once she is sitting down in it, turned to it.)
  if (!p.chair || !(p.nav && p.nav.phase === 'sit') || !p.chair.userData.boxes?.length) return null;
  // A contract chair already participates through its physical parts, including the occupied seat.
  const owner = p.chair.userData.prop?.userData.propId;
  if (owner && p.furnitureBoxes?.some(b => b.name === owner)) return null;
  p.wrap.updateMatrixWorld(true); p.chair.updateMatrixWorld(true);
  const cache = p.chairBounds ||= { matrix: new THREE.Matrix4(), next: new THREE.Matrix4(), point: new THREE.Vector3(), boxes: [] };
  const M = cache.next.copy(p.wrap.matrixWorld).invert().multiply(p.chair.matrixWorld), source = p.chair.userData.boxes;
  if (cache.source === source && cache.matrix.equals(M)) return cache.boxes;
  cache.source = source; cache.matrix.copy(M); cache.boxes.length = source.length;
  source.forEach(([a, b], i) => {
    const pair = cache.boxes[i] ||= [new THREE.Vector3(), new THREE.Vector3()]; pair[0].set(Infinity, Infinity, Infinity); pair[1].set(-Infinity, -Infinity, -Infinity);
    for (const x of [a.x, b.x]) for (const y of [a.y, b.y]) for (const z of [a.z, b.z]) {
      cache.point.set(x, y, z).applyMatrix4(M); pair[0].min(cache.point); pair[1].max(cache.point);
    }
  });
  return cache.boxes;
}
const TAIL_LIFT = Number(Q.get('lift') || 1), tmpQ = new THREE.Quaternion();
function poseTail(p, dt, t, amp, words) {
  if (p.rig.seizaEnded) for (const tb of p.tail) tb.dir = null;
  if (!p.rig.seizaActive) { // v2.7's numbers, for its 12 joints, shared out over however many joints this tail has
    const n = p.tail.length, k = 12 / Math.max(1, n);
    // (user: the tail twitched in 拍手 / 转圈 / 伸懒腰 -- the sway's speed follows 活跃, and it was sin(t * speed) with t the
    //  whole running time: any change of speed jumped the wave to another place. Now the wave's place is added up frame by
    //  frame, and 活跃 itself eases over ~0.5 s, so the tail only speeds up and slows down.)
    const want = words.活跃 ?? (amp > 1 ? 0.8 : amp ? 0.45 : 0.2), wantLean = (amp > 1 ? 1.0 : amp ? 0.25 : 0) + (words.尾巴翘 || 0) / 30;
    const ease = Math.min(1, dt * 2);
    p.tEnergy = p.tEnergy === undefined ? want : p.tEnergy + (want - p.tEnergy) * ease;
    p.tLean = p.tLean === undefined ? wantLean : p.tLean + (wantLean - p.tLean) * ease;
    const energy = p.tEnergy, lean = p.tLean;
    p.phS = (p.phS ?? t * (1.2 + energy * 3)) + dt * (1.2 + energy * 3);
    p.phL = (p.phL ?? t * (1.4 + energy)) + dt * (1.4 + energy);
    p.tail.forEach((tb, i) => {
      const ii = i * k;                                            // (where this joint sits on v2.7's 12-joint tail)
      const sideA = (i === 0 ? (0.16 + energy * 0.12) : (0.07 + energy * 0.05) * k) * Math.sin(p.phS - ii * 0.45);
      const liftA = (i === 0 ? 0.03 : 0.03 * k) * Math.sin(p.phL - ii * 0.5) + TAIL_LIFT * lean * (i === 0 ? 0.3 : ii < 5 ? 0.07 * k : 0.02 * k);
      tmpQ.setFromAxisAngle(tb.side, sideA); tb.b.quaternion.copy(tb.q).multiply(tmpQ);
      tmpQ.setFromAxisAngle(tb.lift, liftA); tb.b.quaternion.multiply(tmpQ);
    });
  }
  tailFollow(p, dt);
}
const lfW = new THREE.Vector3(), tq1b = new THREE.Quaternion(), tailAim = new THREE.Vector3(), tailUp = new THREE.Vector3(), tailSideQ = new THREE.Quaternion(), tailFix = new THREE.Quaternion(), tailIdentity = new THREE.Quaternion(), tailTipWorld = new THREE.Vector3();
const TAILF = Number(Q.get('tailf') || 1), tq1 = new THREE.Quaternion(), tq2 = new THREE.Quaternion(), tv1 = new THREE.Vector3(), tv2 = new THREE.Vector3();
function tailFollow(p, dt) {
  if (p.rig?.seizaActive) return;
  const n = p.tail.length; if (!n || TAILF === 0) return;
  // (one bad number -- a place without a height, once -- and the spring kept it for good: the tail was gone. Start over.)
  for (const tb of p.tail) if (tb.dir && !(Number.isFinite(tb.dir.x) && Number.isFinite(tb.vel.x))) { for (const t2 of p.tail) t2.dir = null; break; }
  p.tail[0].b.parent.updateWorldMatrix(true, false);
  // (11-05, user: lying on the floor "the tail should come down with gravity too". Her tail's J is shaped for standing;
  //  the more her body tips over, the more each joint leans toward the ground, the tip most. Standing, nothing changes.)
  const up = tv2.set(0, 1, 0).applyQuaternion(p.tail[0].b.parent.getWorldQuaternion(tq1));
  const tilt = Math.max(0, Math.min(1, (1 - up.y) * 1.2));
  p.toFeet = (p.toFeet || new THREE.Vector3()).copy(up).negate();     // (from her hips toward her feet, as she lies now)
  p.chairB = chairBoxes(p);                                           // (a chair's solid parts, in her frame, for the tail)
  p.othC = othersCaps(p);                                             // (the others' legs and trunks near her, for the tail)
  if (p.bodyCaps && p.bodyCaps.length) {                              // (her body's capsules, once this frame, for the tail)
    if (!p.tcA) { p.tcA = p.bodyCaps.map(() => new THREE.Vector3()); p.tcB = p.bodyCaps.map(() => new THREE.Vector3()); }
    p.bodyCaps.forEach((c, k) => { if (c.kind === 'arm') return; p.tcA[k].copy(c.la).applyMatrix4(c.pa.matrixWorld); p.tcB[k].copy(c.lb).applyMatrix4(c.pb.matrixWorld); });
  }
  p.tGrav = p.tGrav === undefined ? tilt : p.tGrav + (tilt - p.tGrav) * Math.min(1, dt * 3);
  // (11-05, the sofa: sitting back against something, the tail can't go straight back -- it came out between her legs.
  //  尾巴侧 (degrees, + = round to her right) turns the whole tail round her body's up, from the root, so it comes out
  //  at her side; eased like the rest)
  const sideW = ((p.words && p.words.尾巴侧) || 0) * D;
  p.tSide = p.tSide === undefined ? sideW : p.tSide + (sideW - p.tSide) * Math.min(1, dt * 2);
  // (round 2, user: "or, sitting down, the tail curls round to her front" -- 尾巴绕 (degrees) turns each joint further
  //  round the same way, more toward the tip, so after leaving her side the tail curls forward, like a cat's round its
  //  feet; and it lies down as it goes, onto what she sits on)
  const curlW = ((p.words && p.words.尾巴绕) || 0) * D;
  p.tCurl = p.tCurl === undefined ? curlW : p.tCurl + (curlW - p.tCurl) * Math.min(1, dt * 2);
  const sgn = -(p.rig.sideX ? p.rig.sideX.右 : 1) * (p.rig.facing && p.rig.facing.z < 0 ? 1 : -1);
  const upAx = tailUp.copy(up), curling = Math.abs(p.tCurl) > 1e-3;
  const sideQ = Math.abs(p.tSide) > 1e-3 || curling ? tailSideQ : null;
  for (let i = 0; i < n; i++) {
    if (sideQ) { const u = i / Math.max(1, n - 1); sideQ.setFromAxisAngle(upAx, sgn * (p.tSide + p.tCurl * u)); }
    const tb = p.tail[i], b = tb.b;
    b.parent.getWorldQuaternion(tq1);                                   // (the parent as it actually is now)
    tq2.copy(tq1).multiply(b.quaternion);                              // (where the animation wants this joint, in the world)
    const aim0 = tailAim.copy(tb.d).applyQuaternion(tq2), aim = tv1.copy(aim0);
    // (round 2b: turning the tail's own shape round her up barely moved it -- that shape points mostly down. Curling, each
    //  joint is given its way instead: level, a little down near the root, at an angle round her from straight behind
    //  (尾巴侧 at the root) growing by 尾巴绕 to the tip -- behind, then her side, then in front)
    // (round 2c: a tail ~35 long, curled at seat height, reached into the next one's seat. So: out at her side, then
    //  straight down beside her to the floor (the steep part), then along the floor round in front of her feet, the way
    //  a cat wraps its tail round its paws)
    // (round 2d: the seat is solid all along, so on it the tail can't go down -- it rode along the seat into the next
    //  place. Only off the seat's front edge can it drop. So: round her hip to beside her thigh in the first quarter
    //  (most of the turn), forward along the seat and down over its edge in the next, then round on the floor)
    // (round 3, user: "the tail is folded" -- the way was in pieces: the turn and the drop changed all at once at two
    //  joints, so the tail broke there. Now both change smoothly along it: the turn fast at first and easing off, the drop
    //  a smooth dip round its first half.)
    if (curling) { const u = i / Math.max(1, n - 1), f = 1 - Math.pow(1 - u, 2.2);
      const phi = p.tSide + p.tCurl * f, wc = Math.min(1, Math.abs(p.tCurl) / (60 * D));
      const sR = p.rig.sideX ? p.rig.sideX.右 : 1, fz = p.rig.facing ? p.rig.facing.z : -1, dy = -0.08 - 1.3 * Math.exp(-Math.pow((u - 0.38) / 0.16, 2));
      const way = lfW.set(Math.sin(phi) * sR, dy, -Math.cos(phi) * fz).normalize().applyQuaternion(p.wrap.getWorldQuaternion(tq1b));
      aim.lerp(way, wc).normalize(); }
    else if (sideQ) aim.applyQuaternion(sideQ);
    // (round 2, user: lying down "the tails don't join the body, and sink into the skirt" -- hanging straight to the
    //  floor, the root turned away from her and the tail went down through her own legs and skirt. Now the root stays
    //  as it grows from her, and the rest lies toward her feet: standing that is straight down, as before; lying, the
    //  tail lies back along her legs, on top of them)
    if (p.tGrav > 0.01 && i > 0) { const u = i / Math.max(1, n - 1);
      aim.addScaledVector(p.toFeet, p.tGrav * (0.4 + 1.2 * u)); aim.y -= p.tGrav * 0.55 * u; aim.normalize(); }   // (and settles onto her legs)
    if (i === 0 || !tb.dir || dt <= 0) {                              // (the root: straight from her body)
      tb.dir = (tb.dir || new THREE.Vector3()).copy(aim); tb.vel = (tb.vel || new THREE.Vector3()).set(0, 0, 0); tb.off = 0;
      const fix0 = tailFix.setFromUnitVectors(aim0, aim);
      b.quaternion.copy(tq1.invert().multiply(fix0.multiply(tq2))); b.updateWorldMatrix(false, false); continue; }
    // (round 2, user: "the tip is too heavy -- the logic can't be a dragon's tail; the root looks odd". A girl's tail is
    //  light and holds itself up -- more a cat's than a dragon's: it moves by itself (the sway), and only a little of her
    //  body's motion is left behind in it. So the root grows straight out of her body (no lag), the rest follow stiffly and
    //  well damped, the tip no looser than the middle, and never more than 12° behind.)
    // (a heavy end -- a whale's fluke -- swings slower and further behind, and overshoots more: f falls with its weight)
    const hv = tb.heavy || 1, f = 5.0 * TAILF / hv, w = 2 * Math.PI * f, z = hv > 1.2 ? 0.55 : 0.8;
    const steps = Math.max(1, Math.ceil(dt / (1 / 240))), h = dt / steps;
    for (let s = 0; s < steps; s++) {
      tv2.copy(aim).sub(tb.dir).multiplyScalar(w * w).addScaledVector(tb.vel, -2 * z * w);
      tb.vel.addScaledVector(tv2, h); tb.dir.addScaledVector(tb.vel, h).normalize();
      tb.vel.addScaledVector(tb.dir, -tb.vel.dot(tb.dir));               // (it only swings; it doesn't stretch)
    }
    const off = tb.dir.angleTo(aim), MAX = Math.min(30, 12 * hv) * D; tb.off = off;
    if (off > MAX) { tq1.setFromUnitVectors(aim, tb.dir); tq1.slerp(tailIdentity, 1 - MAX / off); tb.dir.copy(aim).applyQuaternion(tq1); tb.vel.multiplyScalar(0.5); }   // (at the limit it also loses speed, so it doesn't buzz there)
    // (11-05, user: "the tail may collide too -- but it isn't something others collide with": it keeps out of her body and
    //  legs, as close as it is when she stands at most; nothing else ever keeps out of it)
    if (tb.allow && p.tcA) { const jw = b.getWorldPosition(lfA2);
      for (let k = 0; k < p.tcA.length; k++) { const al = tb.allow[k]; if (!al) continue;
        const tipw = lfV.copy(jw).addScaledVector(tb.dir, tb.len), d = segD(tipw, p.tcA[k], p.tcB[k]);
        if (d < al - 0.2 && d > 1e-4) { lfB2.copy(tipw).sub(lfC).normalize(); tipw.addScaledVector(lfB2, al - d);
          tb.dir.copy(tipw.sub(jw)).normalize(); const vin = tb.vel.dot(lfB2); if (vin < 0) tb.vel.addScaledVector(lfB2, -vin); } } }
    // (11-05, people with people: and out of the others' legs and trunks, the same way -- they never keep out of it)
    if (p.othC && p.othC.length && tb.len) { const jw = b.getWorldPosition(lfA2);
      for (const o of p.othC) { const tipw = lfV.copy(jw).addScaledVector(tb.dir, tb.len), d = segD(tipw, o.A, o.B), al = (o.r + 0.8) * o.w;
        if (d < al && d > 1e-4) { lfB2.copy(tipw).sub(lfC).normalize(); tipw.addScaledVector(lfB2, al - d);
          tb.dir.copy(tipw.sub(jw)).normalize(); const vin = tb.vel.dot(lfB2); if (vin < 0) tb.vel.addScaledVector(lfB2, -vin); } } }
    // The authored tail stays the driver; only contact uses the same bounded spring entry.
    if (p.furnitureBoxes?.length && tb.len) {
      const jw=b.getWorldPosition(lfA2), endpoint=tailTipWorld.copy(jw).addScaledVector(tb.dir,tb.len);
      tb.prev ||= new THREE.Vector3(); tb.prev.copy(endpoint);
      if (springFurniture(p,tb,endpoint,jw,WORLD.metersPerUnit,dt,getDisplayFrame())) {
        tb.dir.copy(endpoint).sub(jw).normalize(); tb.vel.multiplyScalar(0.5);
      }
    }
    // (a chair's solid parts: the tail keeps out of them -- the chair never keeps out of the tail)
    if (p.chairB && tb.len) { const jw = b.getWorldPosition(lfA2), tipL = p.wrap.worldToLocal(lfV.copy(jw).addScaledVector(tb.dir, tb.len));
      for (const [mn, mx] of p.chairB) {
        if (tipL.x > mn.x - 0.3 && tipL.x < mx.x + 0.3 && tipL.y > mn.y - 0.3 && tipL.y < mx.y + 0.3 && tipL.z > mn.z - 0.3 && tipL.z < mx.z + 0.3) {
          const o = [[tipL.x - mn.x + 0.3, 'x', -1], [mx.x + 0.3 - tipL.x, 'x', 1], [tipL.z - mn.z + 0.3, 'z', -1], [mx.z + 0.3 - tipL.z, 'z', 1], [mx.y + 0.3 - tipL.y, 'y', 1]].sort((u, v) => u[0] - v[0])[0];
          tipL[o[1]] += o[2] * o[0]; const tw = p.wrap.localToWorld(tailTipWorld.copy(tipL)); tb.dir.copy(tw.sub(jw)).normalize(); tb.vel.multiplyScalar(0.5);
        } } }
    // (the floor: a joint that would reach below it lies along it instead)
    { const len = i + 1 < n ? p.tail[i + 1].b.position.length() : p.tail[i].b.position.length() * 0.8;
      const jy = b.getWorldPosition(tv2).y, need = (0.5 - jy) / Math.max(0.01, len);
      if (tb.dir.y < need) { const ny = Math.max(-1, Math.min(1, need)), hz = Math.hypot(tb.dir.x, tb.dir.z) || 1, k2 = Math.sqrt(1 - ny * ny) / hz;
        tb.dir.set(tb.dir.x * k2, ny, tb.dir.z * k2); if (tb.vel.y < 0) tb.vel.y = 0; } }
    // (turn the joint so it points where it actually is, then back into its parent's frame)
    const fix = tailFix.setFromUnitVectors(aim0, tb.dir);
    b.parent.getWorldQuaternion(tq1); b.quaternion.copy(tq1.invert().multiply(fix.multiply(tq2)));
    b.updateWorldMatrix(false, false);
  }
}
const head = new THREE.Vector3(), dir = new THREE.Vector3(), next = new THREE.Vector3(), tv = new THREE.Vector3(), pq = new THREE.Quaternion(), inv = new THREE.Quaternion(), qd = new THREE.Quaternion();
function colliders(p) {
  const L = p.cols.lower, U = p.cols.upper;
  const cached = p.colliderCache ||= { points: {}, lower: [], upper: [], caps: [] };
  L.length = 0; U.length = 0; p.caps.length = 0;
  const wp = n => p.byName[n] ? (cached.points[n] ||= new THREE.Vector3()).setFromMatrixPosition(p.byName[n].matrixWorld) : null;
  const ball = (out, pool, point, r) => {
    const c = pool[out.length] ||= { p: new THREE.Vector3(), r };
    c.p.copy(point); c.r = r; out.push(c);
  };
  for (const c of p.legCaps) {
    const k = p.caps.length;
    const thigh = cached.caps[k] ||= { a: new THREE.Vector3(), b: new THREE.Vector3(), r: c.rUp };
    const shin = cached.caps[k + 1] ||= { a: new THREE.Vector3(), b: new THREE.Vector3(), r: c.rLo };
    thigh.a.setFromMatrixPosition(c.up.matrixWorld); thigh.b.setFromMatrixPosition(c.lo.matrixWorld);
    shin.a.copy(thigh.b); shin.b.copy(c.footL).applyMatrix4(c.lo.matrixWorld);
    p.caps.push(thigh, shin);
  }
  if (!p.caps.length) for (const side of ['Left', 'Right']) {
    const h = wp(side + 'Leg'), k = wp(side + 'LowerLeg'); if (!h || !k) continue;
    for (const f of [0.15, 0.5, 0.9]) ball(L, cached.lower, tv.copy(h).lerp(k, f), 1.9);
    const foot = springLeg.copy(k).sub(h).multiplyScalar(0.9).add(k);
    for (const f of [0.35, 0.75]) ball(L, cached.lower, tv.copy(k).lerp(foot, f), 1.5);
  }
  const ub = wp('UpBody'), upb = wp('UpperBody'), hd = wp('Head');
  if (ub) ball(L, cached.lower, ub, 3);
  if (upb) { ball(U, cached.upper, upb, 3); U[U.length - 1].p.y += 3; }
  if (hd) { ball(U, cached.upper, hd, 3.6); U[U.length - 1].p.y += 2.6; }
}

const pm = new THREE.Matrix4(), axisP = new THREE.Vector3(), ubq = new THREE.Quaternion(), dir0 = new THREE.Vector3(), MAXDEV = Number(Q.get('maxdev') || 35) * D, PUSHMAX = Number(Q.get('pushmax') || 15) * D, HANG = Number(Q.get('hang') || 0.5); let ub0 = null;
// a leg in the cloth: find the point of this piece pushed in deepest, and turn the piece about its joint so that point
// comes out of the leg -- always out to her outside, never pushed in toward her middle
const pushOp = new THREE.Vector3(), springHere = new THREE.Vector3(), springMove = new THREE.Vector3(), springLeg = new THREE.Vector3(), springRest = new THREE.Vector3(), springIdentity = new THREE.Quaternion();
const before = new THREE.Vector3(), sw0 = new THREE.Vector3(), cp = new THREE.Vector3(), lo0 = new THREE.Vector3(), ro = new THREE.Vector3(),
  pd = new THREE.Vector3(), la = new THREE.Vector3(), v1 = new THREE.Vector3(), v2 = new THREE.Vector3(), bq = new THREE.Quaternion();
function pushOut(j, p, head) {
  let best = 0;
  const ub = p.byName.UpBody; if (ub) axisP.setFromMatrixPosition(ub.matrixWorld);
  for (let si = 0; si < j.samples.length; si++) {
    sw0.copy(j.samples[si]).applyMatrix4(j.b.matrixWorld);
    for (let ci = 0; ci < p.caps.length; ci++) { const c = p.caps[ci];
      la.subVectors(c.b, c.a); const ll = la.lengthSq(), t = Math.max(0, Math.min(1, cp.subVectors(sw0, c.a).dot(la) / Math.max(1e-6, ll)));
      cp.copy(c.a).addScaledVector(la, t); lo0.subVectors(sw0, cp); const d = lo0.length(), R = j.allow[si][ci]; if (d >= R) continue;
      la.normalize();
      ro.set(sw0.x - axisP.x, 0, sw0.z - axisP.z); if (ro.lengthSq() < 1e-6) ro.set(0, 0, 1); ro.normalize();
      if (d > 1e-4) pd.copy(lo0).divideScalar(d); else pd.copy(ro);
      const dr = pd.dot(ro); if (dr < 0) pd.addScaledVector(ro, -2 * dr);                     // (out, not in)
      pd.addScaledVector(la, -pd.dot(la)); if (pd.lengthSq() < 1e-6) pd.copy(ro); pd.normalize();
      const op = pushOp.copy(lo0).addScaledVector(la, -lo0.dot(la)), b2 = op.dot(pd), c2 = op.lengthSq() - R * R;
      const tt = -b2 + Math.sqrt(Math.max(0, b2 * b2 - c2));
      v1.subVectors(sw0, head); v2.copy(sw0).addScaledVector(pd, tt).sub(head);
      if (v1.lengthSq() < 1e-6) continue;
      const ang = v1.angleTo(v2); if (ang > best) { best = ang; bq.setFromUnitVectors(v1.normalize(), v2.normalize()); }
    }
  }
  if (best < 1e-4) return false;
  if (best > PUSHMAX) bq.slerp(springIdentity, 1 - PUSHMAX / best);  // (eased out over a few frames, not in one jump)
  tv.subVectors(next, head).applyQuaternion(bq); next.copy(head).add(tv); j.hold = 0.4;
  return true;
}
function springs(p, dt, init) {
  if (p.rig?.seizaActive) return;
  if (p.rig?.seizaEnded) { init = true; p.rig.seizaEnded = false; }
  colliders(p);
  // (hair and cloth go along with her when she walks: most of how far her body moved this frame carries them with it, only
  //  the rest makes them swing -- otherwise a walking pace drags them out behind like a gale)
  const here = p.wrap.getWorldPosition(springHere);
  if (!init && p.lastPos && !p.vrm) { const mv = springMove.copy(here).sub(p.lastPos);
    if (mv.lengthSq() >= 25) { for (const j of p.joints) { j.cur.add(mv); j.prev.add(mv); } }   // (she was moved, not walked: all of it goes along)
    else { mv.multiplyScalar(CARRY); for (const j of p.joints) { j.cur.add(mv); j.prev.add(mv); } } }
  p.lastPos = (p.lastPos || new THREE.Vector3()).copy(here);
  ub0 = p.byName.UpBody; if (ub0) ub0.getWorldQuaternion(ubq);
  // (once, after she has been set up: pair each cloth piece with the pieces of other garments just inside it)
  if (!init && p.layersPaired === false) {
    p.layersPaired = true;
    const garment = (j) => j.b.name.replace(/_P\d+_\d+$/, '').replace(/_\d+$/, '');
    const cl = p.joints.filter(j => j.r0 !== undefined);
    for (const j of cl) { const g = garment(j); j.inner = [];
      for (const o of cl) { if (o === j || garment(o) === g) continue;
        const da = Math.abs(Math.atan2(Math.sin(j.a0 - o.a0), Math.cos(j.a0 - o.a0)));
        if (da < 25 * D && Math.abs(j.y0 - o.y0) < 3.0 && o.r0 < j.r0 - 0.1) j.inner.push({ j: o, gap: j.r0 - o.r0 }); }
      if (!j.inner.length) delete j.inner; }
  }
  // (her body's own up, how far she has tipped over, and which way her cloth falls -- see below)
  p.bodyUp = (p.bodyUp || new THREE.Vector3()).set(0, 1, 0); if (p.byName.DownBody) p.bodyUp.applyQuaternion(p.byName.DownBody.getWorldQuaternion(pq));
  p.bodyTilt = Math.max(0, Math.min(1, (1 - p.bodyUp.y) * 1.2));
  p.clothDown = (p.clothDown || new THREE.Vector3()).set(0, -1, 0).lerp(tv.copy(p.bodyUp).negate(), p.bodyTilt * 0.85).normalize();
  p.legs.forEach((L, i) => {                                        // (each leg's swing from how it hangs at rest)
    const h = springLeg.setFromMatrixPosition(L.up.matrixWorld), d = dir.setFromMatrixPosition(L.lo.matrixWorld).sub(h).normalize();
    const d0 = springRest.copy(L.d0).applyQuaternion(ubq);
    const now = p.legNow[i] ||= { q: new THREE.Quaternion(), disp: new THREE.Vector3() };
    now.q.setFromUnitVectors(d0, d); now.disp.copy(d).sub(d0);
  });
  // each springing bone is worked out once, parents before children: its own world matrix is refreshed from its (already
  // moved) parent just before and after -- no re-walking of the whole chain below it each time; one full pass at the end
  for (const j of p.joints) {
    const b = j.b;
    b.updateWorldMatrix(false, false);
    head.setFromMatrixPosition(b.matrixWorld); pm.extractRotation(b.parent.matrixWorld); pq.setFromRotationMatrix(pm);
    dir.copy(j.fromP).applyQuaternion(pq);
    // (cloth: a lower piece doesn't stay rigidly in line with the piece above when that one is pushed out -- it partly
    // hangs the way it hangs on her at rest, so a leg lifts the cloth where it touches and the rest falls back down)
    // (sitting -- on a chair especially -- a panel that went with her thigh still lets its lower pieces hang down over her
    //  knee, or it sticks out like a board)
    if (j.bodyDir && !init && ub0) { tv.copy(j.bodyDir).applyQuaternion(ubq); dir.lerp(tv, Math.max(HANG * (1 - (j.followW || 0)), 0.75 * (p.clothFree || 0))).normalize(); }
    // (a panel in front of / behind a leg turns with the leg when the leg swings toward it)
    if (j.follow && !init) for (const f of j.follow) { const L = p.legNow[f.li]; if (!L) continue;
      tv.copy(f.rOut).applyQuaternion(ubq);
      // (11-05: sitting -- a motion marked skirtFree -- the cloth over her thighs goes all the way with them, so a long
      //  skirt lies over her lap instead of hanging straight down through her legs)
      //  (but the panel turns from her waist, the thigh from her hip: turned as far as the thigh, the panel stood straight
      //  out from her waist like a board. Sitting, it turns at most ~45 degrees -- from the waist down onto her lap -- and
      //  its lower pieces hang from there over her knees)
      const fol = FOLLOW + (1.0 - FOLLOW) * (p.clothFree || 0), la = 2 * Math.acos(Math.min(1, Math.abs(L.q.w)));
      const frac = Math.min(1, f.w * fol, p.clothFree ? (45 * D) / Math.max(1e-3, la) : 1);
      if (L.disp.dot(tv) > 0) { fq.identity().slerp(L.q, frac); dir.applyQuaternion(fq); } }
    // (11-05, user: carried in a princess carry, GPT's long robe stood straight out past her feet like a board. Held up in
    //  the air, her cloth hangs toward the ground -- not along her toward her feet, as it does lying on the floor)
    if (j.keepOut && p.aloft > 0.01) dir.lerp(tv.set(0, -1, 0), 0.85 * p.aloft).normalize();
    dir0.copy(dir);                                                  // (what a leg's push is measured from)
    if (init || !physics() || j.rigid) {
      j.cur.copy(head).addScaledVector(dir, j.len); j.prev.copy(j.cur); b.quaternion.copy(j.q0); b.updateWorldMatrix(false, false);
      if (init && j.keepOut && p.byName.UpBody) { axisP.setFromMatrixPosition(p.byName.UpBody.matrixWorld); j.minR = 0.94 * Math.hypot(j.cur.x - axisP.x, j.cur.z - axisP.z);
        j.r0 = j.minR / 0.94; j.a0 = Math.atan2(j.cur.x - axisP.x, j.cur.z - axisP.z); j.y0 = j.cur.y; p.layersPaired = false;
        if (j.b.parent && p.joints.some(o => o.b === j.b.parent) && ub0) j.bodyDir = dir.clone().applyQuaternion(ubq.clone().invert()); }
      continue; }
    next.copy(j.cur).sub(j.prev).multiplyScalar(1 - j.drag).add(j.cur);
    // (just pushed by a leg: it drifts back slowly instead of snapping back into the leg)
    const soft = j.hold > 0 ? 0.25 : 1; if (j.hold > 0) j.hold -= dt;
    next.addScaledVector(dir, j.len * j.stiff * soft * dt);
    // (11-05, user: Codex lying down, her skirt went through her: cloth has nothing to stop it falling through her body,
    //  so the more she lies over, the more her cloth falls toward her feet -- along her -- rather than straight down)
    if (j.keepOut && p.bodyTilt > 0.01 && !(p.aloft > 0.5)) next.addScaledVector(p.clothDown, j.len * j.grav * dt); else next.y -= j.len * j.grav * dt;
    tv.subVectors(next, head).setLength(j.len); next.copy(head).add(tv);
    const cs = j.cols ? p.cols[j.cols] : null;
    if (cs) for (const c of cs) {
      const d = next.distanceTo(c.p);
      if (d < c.r && head.distanceTo(c.p) > c.r * 0.8) { tv.subVectors(next, c.p).setLength(c.r); next.copy(c.p).add(tv); tv.subVectors(next, head).setLength(j.len); next.copy(head).add(tv); }
    }
    // (the floor: cloth that reaches it stays on it and slides, instead of going through)
    if (j.keepOut && next.y < FLOOR) { next.y = FLOOR; tv.subVectors(next, head); if (tv.length() > 1e-4) { tv.setLength(j.len); next.copy(head).add(tv); if (next.y < FLOOR - 0.01) { next.y = FLOOR; } } }
    // (cloth never swings in closer to her middle than it hangs at rest: an outer layer can't pass into the one under it)
    // (measured round her own middle line -- her body's up, not the world's: lying down, the world's up made this push the
    //  cloth the wrong way)
    if (j.minR && p.byName.UpBody) {
      // (11-05, user: Codex's many layered skirt "goes through itself, front and back": each layer kept off her body, but
      //  nothing kept an outer layer outside the one under it. Now an outer piece also stays outside the inner pieces
      //  paired with it -- same way round her, same height -- by most of the gap it has from them standing)
      let mr = j.minR;
      if (j.inner && Q.get('layers') !== '0') for (const q of j.inner) if (q.j.lastR !== undefined) mr = Math.max(mr, Math.min(j.r0 * 1.8, q.j.lastR + 0.8 * q.gap));
      axisP.setFromMatrixPosition(p.byName.UpBody.matrixWorld); v1.subVectors(next, axisP); const along = v1.dot(p.bodyUp);
      v2.copy(v1).addScaledVector(p.bodyUp, -along); const r = v2.length();
      if (r < mr && r > 1e-4) { next.copy(axisP).addScaledVector(p.bodyUp, along).addScaledVector(v2, mr / r); tv.subVectors(next, head).setLength(j.len); next.copy(head).add(tv); }
      j.lastR = Math.max(r, mr);
    }
    const orient = () => { inv.copy(pq).invert(); tv.subVectors(next, head).normalize().applyQuaternion(inv);
      qd.setFromUnitVectors(j.fromP, tv); b.quaternion.copy(qd).multiply(j.q0); b.updateWorldMatrix(false, false); };
    orient();
    j.prev.copy(j.cur);
    if (j.samples && p.caps.length) {
      before.copy(next);
      if (pushOut(j, p, head)) {
        // (never more than MAXDEV off the way it hangs from the piece above: a hard kick lifts the cloth, it doesn't fling it)
        tv.copy(dir0); const dv = tv.angleTo(v1.subVectors(next, head));
        if (dv > MAXDEV) { bq.setFromUnitVectors(tv.normalize(), v1.normalize()); bq.slerp(springIdentity, 1 - MAXDEV / dv); tv.applyQuaternion(bq); next.copy(head).addScaledVector(tv, j.len); }
        orient();
      }
      j.prev.addScaledVector(tv.subVectors(next, before), 0.7);      // (the push moves it; it doesn't fling it)
    }
    if (j.cols && springFurniture(p, j, next, head, WORLD.metersPerUnit, dt, getDisplayFrame())) orient();
    j.cur.copy(next);
  }
  p.wrap.updateMatrixWorld(true);                                  // (the bones that don't spring, under the ones that do)
}
// (each frame, after the springs: lift the panels her legs have come into -- whole, and their neighbours with them.
//  Only the pose is changed, never the springs' own state, so nothing is flung)
const lfA2 = new THREE.Vector3(), lfB2 = new THREE.Vector3(), liftUp = new THREE.Vector3(0, 1, 0), hairOut = new THREE.Vector3(), hairU = new THREE.Vector3(), hairTarget = new THREE.Vector3(), hairAxis = new THREE.Vector3();
const lfP = [], lfQ = new THREE.Quaternion(), lfQ2 = new THREE.Quaternion(), lfV = new THREE.Vector3(), lfAx = new THREE.Vector3(), lfT = new THREE.Vector3(), lfO = new THREE.Vector3(), lfS = new THREE.Vector3(), lfC = new THREE.Vector3();
const LIFTMAX = 75 * D;
function segD(p, a, c) { lfS.subVectors(c, a); const t = Math.max(0, Math.min(1, lfC.subVectors(p, a).dot(lfS) / Math.max(1e-6, lfS.lengthSq()))); return p.distanceTo(lfC.copy(a).addScaledVector(lfS, t)); }
function liftCloth(p, dt) {
  if (p.rig?.seizaActive) return;
  const P = p.lift; if (!P || !P.length) return;
  // (reused from frame to frame -- no new objects each frame)
  const caps = p.lfCaps || (p.lfCaps = p.legCapsAll.flatMap(() => [[new THREE.Vector3(), new THREE.Vector3()], [new THREE.Vector3(), new THREE.Vector3()]]));
  p.legCapsAll.forEach((c, k) => { caps[k * 2][0].setFromMatrixPosition(c.up.matrixWorld); caps[k * 2][1].setFromMatrixPosition(c.lo.matrixWorld);
    caps[k * 2 + 1][0].copy(caps[k * 2][1]); caps[k * 2 + 1][1].copy(c.footL).applyMatrix4(c.lo.matrixWorld); });
  lfAx.setFromMatrixPosition(p.byName.UpBody.matrixWorld);
  p.lfTick = (p.lfTick || 0) + 1;                                  // (how far each must go: worked out every other frame -- it eases in anyway)
  if (p.lfTick % 2 === 0) for (const L of P) {
    const piv = L.piv || (L.piv = new THREE.Vector3()); piv.setFromMatrixPosition(L.j.b.matrixWorld);
    const pw = L.pw || (L.pw = L.pts.map(() => new THREE.Vector3()));
    L.pts.forEach((q, i) => pw[i].copy(q.p).applyMatrix4(q.b.matrixWorld)); const tip = pw[pw.length - 1];
    const clear = (rot) => pw.every((w, i) => { lfV.copy(w).sub(piv); if (rot) lfV.applyQuaternion(rot); lfV.add(piv);
      return caps.every(([a, c], k) => segD(lfV, a, c) >= L.pts[i].allow[k] - 0.3); });   // (a brush is fine: the shader smooths that)
    L.need = 0;
    if (!clear(null)) {
      lfO.set(tip.x - lfAx.x, 0, tip.z - lfAx.z).normalize(); lfT.crossVectors(lfO, liftUp).normalize();
      // (which way round lifts it outward: try a little, keep the way that moves its foot away from her middle)
      lfQ.setFromAxisAngle(lfT, 0.1); lfV.copy(tip).sub(piv).applyQuaternion(lfQ).add(piv);
      if (Math.hypot(lfV.x - lfAx.x, lfV.z - lfAx.z) < Math.hypot(tip.x - lfAx.x, tip.z - lfAx.z)) lfT.negate();
      L.axis = (L.axis || new THREE.Vector3()).copy(lfT); L.need = LIFTMAX;
      for (let a = 5 * D; a <= LIFTMAX + 1e-6; a += 5 * D) { if (clear(lfQ.setFromAxisAngle(lfT, a))) { L.need = a; break; } }
    } else if (!L.axis) { lfO.set(tip.x - lfAx.x, 0, tip.z - lfAx.z).normalize(); L.axis = new THREE.Vector3().crossVectors(lfO, liftUp).normalize(); }
  }
  // (the panels round about go up with it -- any layer: the same, then 6 and 3 tenths further round)
  for (const L of P) {
    let want = 0;
    for (const M of P) { const d = Math.abs(Math.atan2(Math.sin(L.ang - M.ang), Math.cos(L.ang - M.ang)));
      want = Math.max(want, M.need * (d < 14 * D ? 1 : d < 38 * D ? 0.6 : d < 62 * D ? 0.3 : 0)); }
    L.cur += (want - L.cur) * Math.min(1, dt * 12);
    if (L.cur > 0.002 && L.axis) {
      const b = L.j.b; b.getWorldQuaternion(lfQ2); lfQ.setFromAxisAngle(L.axis, L.cur).multiply(lfQ2);
      b.parent.getWorldQuaternion(lfQ2); b.quaternion.copy(lfQ2.invert().multiply(lfQ)); b.updateMatrixWorld(true);
      // (round 2, user: GPT's robe "sticks up when she sits -- too stiff": the pieces below don't stay lifted with it,
      //  they fall back toward hanging -- cloth lifted over the knee, then down again)
      //  (on a chair a long skirt's front was still a board: the more it is lifted, the more its lower pieces fall back --
      //  up to most of the lift once it is lifted far)
      L.below.forEach((cb, i) => { const f = Math.min(1, L.cur / (50 * D)), back = -L.cur * (i === 0 ? 0.55 + 0.3 * f : 0.3 + 0.2 * f);
        cb.getWorldQuaternion(lfQ2); lfQ.setFromAxisAngle(L.axis, back).multiply(lfQ2);
        cb.parent.getWorldQuaternion(lfQ2); cb.quaternion.copy(lfQ2.invert().multiply(lfQ)); cb.updateMatrixWorld(true); });
    }
  }
}
// (hair, each frame after the springs: a strand her arm or body has come into turns away from it, whole, about where it
//  grows from her head; the strands next to it go a little way with it)
const hcA = [], hcB = [];
const HAIRMAX = 60 * D;
function liftHair(p, dt) {
  if (p.rig?.seizaActive) return;
  const P = p.hairLift;
  if (!P || !P.length) return;
  const C = p.bodyCaps; while (hcA.length < C.length) { hcA.push(new THREE.Vector3()); hcB.push(new THREE.Vector3()); }
  C.forEach((c, k) => { hcA[k].copy(c.la).applyMatrix4(c.pa.matrixWorld); hcB[k].copy(c.lb).applyMatrix4(c.pb.matrixWorld); });
  p.hlTick = (p.hlTick || 0) + 1;
  if (p.hlTick % 2 === 1) for (const L of P) {
    const piv = L.piv || (L.piv = new THREE.Vector3()); piv.setFromMatrixPosition(L.j.b.matrixWorld);
    const pw = L.pw || (L.pw = L.pts.map(() => new THREE.Vector3())); L.pts.forEach((q, i) => pw[i].copy(q.p).applyMatrix4(q.b.matrixWorld));
    // the deepest point: which capsule, and which way out of it
    let worst = 0, out = null, wi = -1;
    pw.forEach((w, i) => C.forEach((c, k) => { const al = L.pts[i].allow[k] - 0.25, d = segD(w, hcA[k], hcB[k]);
      if (al - d > worst) { worst = al - d; wi = i; out = hairOut.copy(w).sub(lfC); } }));     // (lfC: the nearest point on it, from segD)
    L.need = 0;
    if (wi < 0 || out.lengthSq() < 1e-8) continue;
    const u = hairU.copy(pw[wi]).sub(piv); const axis = hairAxis.crossVectors(u, out.normalize());
    if (axis.lengthSq() < 1e-8) continue; axis.normalize(); L.axis = (L.axis || new THREE.Vector3()).copy(axis);
    const clear = (a) => { lfQ.setFromAxisAngle(axis, a); return pw.every((w, i) => { lfV.copy(w).sub(piv).applyQuaternion(lfQ).add(piv);
      return C.every((c, k) => segD(lfV, hcA[k], hcB[k]) >= L.pts[i].allow[k] - 0.25); }); };
    L.need = HAIRMAX; for (let a = 2.5 * D; a <= HAIRMAX + 1e-6; a += 2.5 * D) if (clear(a)) { L.need = a; break; }   // (finer steps: 2.5°, was 5°)
  }
  for (const L of P) {
    let want = L.need, ax = L.axis;
    for (const M of P) { if (M === L || !M.need) continue; const d = Math.abs(Math.atan2(Math.sin(L.ang - M.ang), Math.cos(L.ang - M.ang)));
      const w = d < 20 * D ? 0.6 : d < 40 * D ? 0.3 : 0; if (M.need * w > want) { want = M.need * w; ax = M.axis; } }
    // (11-05, user: "GPT's side locks twitch" -- measured: walking on her own, a lock jumped several units in a frame now
    //  and then. Her side locks hang just where her arms swing; which way a strand turns away was taken over, all at once,
    //  from a neighbour's, and the turn followed fast. Now the way it turns swings round to the new one over ~0.2 s, and
    //  the turn itself eases a little slower.)
    // (round 2: still a jump now and then -- an arm swinging in made the turn wanted leap from 0 to a lot and back, and an
    //  easing toward it starts at full speed. Now it moves like a soft spring: it speeds up and slows down, never jumps.)
    // (round 4: and the way it turned sometimes flipped right round, ~170°, with the strand already turned 5-12°: it swung
    //  from one side to the other in a frame. Which way and how far are one thing now -- a turn, axis times angle -- and
    //  that moves as a soft spring: to turn the other way, it comes back through the middle.)
    { const w = 9, h = Math.min(dt, 0.05);
      L.rv = L.rv || new THREE.Vector3(); L.rvv = L.rvv || new THREE.Vector3();
      const tgt = hairTarget.set(0, 0, 0); if (ax && want > 0) tgt.copy(ax).multiplyScalar(want);
      L.rvv.addScaledVector(tgt.sub(L.rv).multiplyScalar(w * w).addScaledVector(L.rvv, -2 * w), h); L.rv.addScaledVector(L.rvv, h);
      L.cur = L.rv.length(); if (L.cur > 1e-5) L.useAxis = (L.useAxis || new THREE.Vector3()).copy(L.rv).divideScalar(L.cur); }
    if (L.cur > 0.002 && L.useAxis) {
      const b = L.j.b; b.getWorldQuaternion(lfQ2); lfQ.setFromAxisAngle(L.useAxis, L.cur).multiply(lfQ2);
      b.parent.getWorldQuaternion(lfQ2); b.quaternion.copy(lfQ2.invert().multiply(lfQ)); b.updateMatrixWorld(true);
    }
  }
}
// (11-05, people with people: the others' legs and trunks near her, world space)
// (round 2, user: "GPT's two side locks started twitching" -- it took the 8 nearest pieces of anyone's body, and with
//  several people about, which 8 changed from frame to frame as they moved: a piece came in and pushed, went out and
//  didn't. Now it goes by person: the 4 nearest people, all of each one's legs and trunk, and each pushes less the
//  further off she is -- fully within 16, fading to nothing at 24 -- so no one comes in or goes out with a jolt.)
function othersCaps(p) {
  const out = p.otherCaps || (p.otherCaps = []), pool = p.otherCapsPool || (p.otherCapsPool = []), me = p.wrap.position; out.length = 0;
  const near = people.filter(q => q !== p && q.wrap.visible && q.bodyCaps)
    .map(q => ({ q, d: Math.hypot(q.wrap.position.x - me.x, q.wrap.position.z - me.z) })).filter(o => o.d < 24).sort((u, v) => u.d - v.d).slice(0, 4);
  for (const { q, d } of near) { const w = smoothK((24 - d) / 8);
    for (const c of q.bodyCaps) { if (c.kind === 'arm') continue;
      const o = pool[out.length] ||= { A: new THREE.Vector3(), B: new THREE.Vector3() };
      o.A.copy(c.la).applyMatrix4(c.pa.matrixWorld); o.B.copy(c.lb).applyMatrix4(c.pb.matrixWorld); o.r = c.r; o.w = w; out.push(o); } }
  return out;
}
// (each frame: where her body's capsules are now, in her mesh's own space, for the graphics card)
const gpI = new THREE.Matrix4();
function gpuPush(p) {
  if (p.bodyMaterial) p.mesh.material = p.furnitureBoxes?.length ? p.furnitureMaterial : p.bodyMaterial;
  const C = p.gpuCaps, U = p.mesh.material && p.mesh.material.userData.capU; if (!C || !C.length || !U) return;
  gpuFurniture(p, U);
  if (p.rig?.seizaActive) {
    U.uCapR.value.fill(0); U.uOthR.value.fill(0); U.uSofaW.value = 0;
    for (const v of [...U.uBoxMin.value, ...U.uBoxMax.value]) v.set(9e3, 9e3, 9e3);
    return;
  }
  gpI.copy(p.mesh.matrixWorld).invert();
  C.forEach((c, k) => { if (k >= 12) return;
    U.uCapA.value[k].copy(c.la).applyMatrix4(c.pa.matrixWorld).applyMatrix4(gpI); U.uCapB.value[k].copy(c.lb).applyMatrix4(c.pb.matrixWorld).applyMatrix4(gpI);
    U.uCapR.value[k] = c.r + CLEAR; });
  { const O = othersCaps(p); for (let k = 0; k < 20; k++) { const o = O[k];
      if (o) { U.uOthA.value[k].copy(o.A).applyMatrix4(gpI); U.uOthB.value[k].copy(o.B).applyMatrix4(gpI); U.uOthR.value[k] = (o.r + CLEAR) * o.w; } else U.uOthR.value[k] = 0; } }
  const CB = chairBoxes(p); U.uSofa.value = CB && p.chair.userData.solid ? 1 : 0;
  // (and it takes hold as she comes down onto it -- by how far she has sat, not all at once while she still stands)
  U.uSofaW.value = Math.max(0, Math.min(1, (p.words && p.words.坐到程度) || 0));
  for (let k = 0; k < 2; k++) { const bx = CB && CB[k];   // (the chair's boxes: her mesh's space is her wrap's)
    if (bx) { U.uBoxMin.value[k].copy(bx[0]); U.uBoxMax.value[k].copy(bx[1]); } else { U.uBoxMin.value[k].set(9e3, 9e3, 9e3); U.uBoxMax.value[k].set(9e3, 9e3, 9e3); } }
}
function softStep(p, seconds) {
  if (p.vrm) return;
  p.softReport = measureSoftParts(p, { metersPerUnit: WORLD.metersPerUnit, seconds, displayFrame: getDisplayFrame() });
  p.softReport.gpuOverflow = Math.max(0, (p.furnitureBoxes?.length || 0) - SOFT_GPU_BOXES);
}
function gpuFurniture(p, U) {
  const near = p.furnitureBoxes || [];
  U.uSoftCount.value = Math.min(near.length, SOFT_GPU_BOXES);
  if (!near.length) return;
  U.uSoftFloor.value = (YARD_NAV?.surface?.(p.wrap.position.x, p.wrap.position.z)?.y ?? 0) + 0.001 / WORLD.metersPerUnit;
  const changed = !U.uSoftWorld.value.equals(p.mesh.matrixWorld) || p.softGpuBoxes !== near;
  if (changed) {
    p.softGpuBoxes = near;
    U.uSoftWorld.value.copy(p.mesh.matrixWorld); U.uSoftLocal.value.copy(p.mesh.matrixWorld).invert();
  }
  for (let i=0;i<U.uSoftCount.value;i++) {
    const b=near[i];
    if (changed) {
      U.uSoftMin.value[i].set(...b.half.map(n=>-n)); U.uSoftMax.value[i].set(...b.half);
      U.uSoftCenter.value[i].copy(b.c); U.uSoftRotation.value[i].set(b.rotation.x,b.rotation.y,b.rotation.z,b.rotation.w);
    }
    // Directions are contacts, not static furniture transforms.
    U.uSoftDir.value[i].copy(furnitureDirection(p,b,p.wrap.position));
  }
}

// Motion is evaluated by the caller before this pass, just as in the yard.
function step(p, dt, seconds, init = false) {
  stepFrame++;
  const action = p.rig.layers.act;
  p.clothFree = action && action.m.skirtFree ? Math.max(0, Math.min(1, action.w ?? 0)) : 0;
  poseTail(p, dt, seconds, 0, p.words || {});
  p.wrap.updateMatrixWorld(true);
  springs(p, dt, init); liftCloth(p, dt); liftHair(p, dt);
  softStep(p, seconds); gpuPush(p);
}
return { load, poseTail, springs, liftCloth, liftHair, gpuPush, softStep, step, stats, seamInfo };
}
